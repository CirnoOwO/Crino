//! Bidirectional, newline-delimited JSON-RPC over child stdio.
use super::{
    guest_policy::GuestPolicy,
    is_cancelled,
    process::{apply_runtime_env, drain_stderr, finish_stderr, terminate_child},
    truncate_diag, wait_cancelled,
};
use crate::core::config::AppConfig;
use crate::runtime::{AgentError, AgentRequest};
use serde_json::{Value, json};
use std::path::Path;
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};
use tokio::sync::watch;
use tokio::task::JoinHandle;

/// Return the protocol-specific result and whether approval was denied.
pub type RequestHandler = fn(&str, &Value, &GuestPolicy) -> Option<(Value, bool)>;

pub enum RpcEvent {
    Response(Value),
    Notification { method: String, params: Value },
    RequestHandled { denied: bool },
    Unrelated,
}

#[derive(Debug)]
pub enum RpcReadError {
    Cancelled,
    Timeout,
    Io(String),
}

/// Newline-delimited JSON-RPC 2.0 child process over stdio.
pub struct StdioRpcProcess {
    label: String,
    child: Child,
    pid: Option<u32>,
    stdin: Option<ChildStdin>,
    stdout_lines: Lines<BufReader<ChildStdout>>,
    stderr_task: Option<JoinHandle<Vec<u8>>>,
    next_id: u64,
}

impl Drop for StdioRpcProcess {
    fn drop(&mut self) {
        if let Some(task) = self.stderr_task.take() {
            task.abort();
        }
    }
}

impl StdioRpcProcess {
    pub fn spawn(
        cfg: &AppConfig,
        req: Option<&AgentRequest<'_>>,
        cwd: &Path,
        bin: &str,
        args: &[String],
        label: &str,
    ) -> Result<Self, AgentError> {
        let mut cmd = Command::new(bin);
        cmd.args(args).current_dir(cwd);
        apply_runtime_env(&mut cmd, cfg, req);
        let label = label.to_owned();
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        let mut child = cmd
            .spawn()
            .map_err(|e| AgentError::Failed(format!("启动 {label} 失败: {e}")))?;
        let pid = child.id();
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| AgentError::Failed(format!("无法获取 {label} stdin 管道")))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| AgentError::Failed(format!("无法获取 {label} stdout 管道")))?;
        let stderr_task = child.stderr.take().map(drain_stderr);

        Ok(Self {
            label,
            child,
            pid,
            stdin: Some(stdin),
            stdout_lines: BufReader::new(stdout).lines(),
            stderr_task,
            next_id: 1,
        })
    }

    async fn write_json(&mut self, msg: &Value) -> Result<(), AgentError> {
        let Some(stdin) = self.stdin.as_mut() else {
            return Err(AgentError::Failed(format!("{} stdin 已关闭", self.label)));
        };
        let mut line = serde_json::to_string(msg)
            .map_err(|e| AgentError::Failed(format!("序列化 {} JSON-RPC 失败: {e}", self.label)))?;
        line.push('\n');
        stdin
            .write_all(line.as_bytes())
            .await
            .map_err(|e| AgentError::Failed(format!("写入 {} stdin 失败: {e}", self.label)))?;
        stdin
            .flush()
            .await
            .map_err(|e| AgentError::Failed(format!("刷新 {} stdin 失败: {e}", self.label)))?;
        Ok(())
    }

    pub async fn send_request(&mut self, method: &str, params: Value) -> Result<u64, AgentError> {
        let id = self.next_id;
        self.next_id = self.next_id.saturating_add(1);
        let mut payload = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": method,
        });
        payload["params"] = params;
        self.write_json(&payload).await?;
        Ok(id)
    }

    pub async fn send_notification(
        &mut self,
        method: &str,
        params: Value,
    ) -> Result<(), AgentError> {
        let mut payload = json!({
            "jsonrpc": "2.0",
            "method": method,
        });
        payload["params"] = params;
        self.write_json(&payload).await
    }

    async fn send_response(&mut self, id: &Value, result: Value) -> Result<(), AgentError> {
        let payload = json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": result,
        });
        self.write_json(&payload).await
    }

    async fn send_error_response(
        &mut self,
        id: &Value,
        code: i64,
        message: &str,
    ) -> Result<(), AgentError> {
        let payload = json!({
            "jsonrpc": "2.0",
            "id": id,
            "error": {
                "code": code,
                "message": message,
            }
        });
        self.write_json(&payload).await
    }

    /// Reads the next JSON object line from stdout, skipping empty or non-JSON diagnostic lines.
    pub async fn next_message(
        &mut self,
        deadline: Option<Instant>,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<Option<Value>, RpcReadError> {
        loop {
            if is_cancelled(cancel_rx) {
                return Err(RpcReadError::Cancelled);
            }
            let next_line = match deadline {
                Some(dl) => {
                    let now = Instant::now();
                    if now >= dl {
                        return Err(RpcReadError::Timeout);
                    }
                    let rem = dl - now;
                    tokio::select! {
                        biased;
                        _ = wait_cancelled(cancel_rx) => return Err(RpcReadError::Cancelled),
                        res = tokio::time::timeout(rem, self.stdout_lines.next_line()) => {
                            match res {
                                Ok(line_res) => line_res,
                                Err(_) => return Err(RpcReadError::Timeout),
                            }
                        }
                    }
                }
                None => {
                    tokio::select! {
                        biased;
                        _ = wait_cancelled(cancel_rx) => return Err(RpcReadError::Cancelled),
                        line_res = self.stdout_lines.next_line() => line_res,
                    }
                }
            };

            match next_line {
                Ok(Some(line)) => {
                    let trimmed = line.trim();
                    if trimmed.is_empty() || !trimmed.starts_with('{') {
                        continue;
                    }
                    if let Ok(val) = serde_json::from_str::<Value>(trimmed)
                        && val.is_object()
                    {
                        return Ok(Some(val));
                    }
                }
                Ok(None) => return Ok(None),
                Err(e) => return Err(RpcReadError::Io(e.to_string())),
            }
        }
    }

    /// An incoming request can carry the same ID as our pending request.
    /// Classify by `method` first, then correlate responses by numeric or string ID.
    pub async fn dispatch(
        &mut self,
        mut msg: Value,
        expected_id: u64,
        handler: Option<(&GuestPolicy, RequestHandler)>,
    ) -> Result<RpcEvent, AgentError> {
        if let Some(Value::String(method)) = msg.get_mut("method").map(Value::take) {
            let params = msg["params"].take();
            let Some(id) = msg.get("id") else {
                return Ok(RpcEvent::Notification { method, params });
            };
            let denied = match handler.and_then(|(policy, f)| f(&method, &params, policy)) {
                Some((result, denied)) => {
                    self.send_response(id, result).await?;
                    denied
                }
                None => {
                    self.send_error_response(id, -32601, "Method not supported")
                        .await?;
                    false
                }
            };
            return Ok(RpcEvent::RequestHandled { denied });
        }
        if !json_id_matches(&msg["id"], expected_id) {
            return Ok(RpcEvent::Unrelated);
        }
        if let Some(err) = msg.get("error") {
            return Err(AgentError::Failed(format!(
                "{}: {}",
                self.label,
                format_rpc_error(err)
            )));
        }
        Ok(RpcEvent::Response(msg["result"].take()))
    }

    /// While awaiting setup, service reverse requests but discard notifications
    /// (notably historical messages replayed by session/load).
    pub async fn wait_for_response(
        &mut self,
        expected_id: u64,
        deadline: Option<Instant>,
        cancel_rx: &mut watch::Receiver<bool>,
        handler: Option<(&GuestPolicy, RequestHandler)>,
    ) -> Result<Value, AgentError> {
        loop {
            let msg = match self.next_message(deadline, cancel_rx).await {
                Ok(Some(msg)) => msg,
                Ok(None) => return Err(self.disconnected().await),
                Err(RpcReadError::Cancelled) => return Err(AgentError::Cancelled),
                Err(RpcReadError::Timeout) => {
                    return Err(AgentError::Failed(format!("{} 请求超时", self.label)));
                }
                Err(RpcReadError::Io(err)) => {
                    return Err(AgentError::Failed(format!(
                        "读取 {} 输出失败: {err}",
                        self.label
                    )));
                }
            };
            if let RpcEvent::Response(result) = self.dispatch(msg, expected_id, handler).await? {
                return Ok(result);
            }
        }
    }

    pub async fn disconnected(&mut self) -> AgentError {
        let bytes = finish_stderr(self.stderr_task.take()).await;
        let stderr = truncate_diag(String::from_utf8_lossy(&bytes).trim(), 320);
        let detail = if stderr.is_empty() {
            "进程提前退出"
        } else {
            &stderr
        };
        AgentError::Failed(format!("{} 连接中断: {detail}", self.label))
    }
    pub async fn shutdown(&mut self) {
        // Close stdin first to signal EOF cleanly.
        self.stdin.take();
        if tokio::time::timeout(Duration::from_millis(600), self.child.wait())
            .await
            .is_ok()
        {
            return;
        }

        terminate_child(&mut self.child, self.pid).await;
    }
}

fn json_id_matches(val: &Value, expected: u64) -> bool {
    if val.as_u64() == Some(expected) {
        return true;
    }
    val.as_str()
        .and_then(|s| s.parse::<u64>().ok())
        .is_some_and(|n| n == expected)
}

fn format_rpc_error(err: &Value) -> String {
    let code = err.get("code").and_then(Value::as_i64);
    let msg = err
        .get("message")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("unknown JSON-RPC error");
    match code {
        Some(c) => format!("RPC error {c}: {}", truncate_diag(msg, 240)),
        None => truncate_diag(msg, 240),
    }
}
