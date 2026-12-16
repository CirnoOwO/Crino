use super::{AgyJsonResponse, truncate_err};
use crate::runtime::StreamChunk;
use crate::runtime::common::{
    is_cancelled,
    process::{drain_stderr, finish_stderr, terminate_child, wait_child_status},
    wait_cancelled,
};
use serde_json::Value;
use std::collections::HashSet;
use std::path::Path;
use std::time::{Duration, Instant, SystemTime};
use tokio::io::{AsyncBufReadExt, BufReader as TokioBufReader};
use tokio::process::Command;
use tokio::sync::{mpsc, watch};
use tokio::time::MissedTickBehavior;

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct StreamIdleInfo {
    pub(super) elapsed_secs: u64,
    pub(super) conversation_id: Option<String>,
    pub(super) user_input_persisted: bool,
    pub(super) saw_any_work_step: bool,
}

#[derive(Debug)]
pub(super) enum AskExecError {
    Cancelled,
    StreamIdleTimeout(StreamIdleInfo),
    Failed(String),
}

#[derive(Debug, Default)]
struct StreamWatchState {
    conversation_id: Option<String>,
    user_input_persisted: bool,
    saw_any_work_step: bool,
    active_non_llm_steps: HashSet<u64>,
    current_response_step: Option<u64>,
    emitted_any_text: bool,
    final_result: Option<AgyJsonResponse>,
}

impl StreamWatchState {
    #[cfg(test)]
    fn ingest_line(&mut self, line: &str) -> bool {
        self.ingest_line_with_stream(line, None)
    }

    fn ingest_line_with_stream(
        &mut self,
        line: &str,
        stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
    ) -> bool {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            return false;
        }
        let Ok(mut v) = serde_json::from_str::<Value>(trimmed) else {
            return false;
        };
        if let Some(cid) = v
            .get("conversation_id")
            .and_then(|x| x.as_str())
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            self.conversation_id = Some(cid.to_string());
        }

        match v.get("event").and_then(|e| e.as_str()) {
            Some("init") => true,
            Some("step_update") => {
                if let Some(su) = v.get("step_update") {
                    if let Some(cid) = su
                        .get("conversation_id")
                        .and_then(|x| x.as_str())
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                    {
                        self.conversation_id = Some(cid.to_string());
                    }
                    let step_index = su.get("step_index").and_then(|x| x.as_u64());
                    let state = su
                        .get("state")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .trim()
                        .to_ascii_uppercase();
                    let step_type = su
                        .get("step_type")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .trim()
                        .to_ascii_lowercase();

                    match step_type.as_str() {
                        "user_input" => {
                            if matches!(state.as_str(), "DONE" | "COMPLETED") {
                                self.user_input_persisted = true;
                            }
                        }
                        "system_message" => {}
                        "agent_response" => {
                            let delta = su
                                .get("text_delta")
                                .and_then(|x| x.as_str())
                                .filter(|s| !s.is_empty());
                            if let Some(chunk) = delta {
                                self.saw_any_work_step = true;
                                if let Some(tx) = stream_tx {
                                    if step_index.is_some()
                                        && self.current_response_step.is_some()
                                        && self.current_response_step != step_index
                                        && self.emitted_any_text
                                    {
                                        let _ = tx.send(StreamChunk::Reset);
                                        self.emitted_any_text = false;
                                    }
                                    if step_index.is_some() {
                                        self.current_response_step = step_index;
                                    }
                                    let _ = tx.send(StreamChunk::Delta(chunk.to_string()));
                                    self.emitted_any_text = true;
                                }
                            } else if matches!(state.as_str(), "DONE" | "COMPLETED") {
                                self.saw_any_work_step = true;
                            }
                        }
                        other if !other.is_empty() => {
                            // Tool calls, shell commands, subagents, workflows, compaction, etc.
                            self.saw_any_work_step = true;
                            if self.emitted_any_text {
                                if let Some(tx) = stream_tx {
                                    let _ = tx.send(StreamChunk::Reset);
                                }
                                self.emitted_any_text = false;
                                self.current_response_step = None;
                            }
                            if let Some(idx) = step_index {
                                if matches!(
                                    state.as_str(),
                                    "DONE"
                                        | "COMPLETED"
                                        | "ERROR"
                                        | "FAILED"
                                        | "CANCELLED"
                                        | "CANCELED"
                                        | "DENIED"
                                        | "SKIPPED"
                                ) {
                                    self.active_non_llm_steps.remove(&idx);
                                } else if matches!(
                                    state.as_str(),
                                    "ACTIVE" | "RUNNING" | "WAITING" | "PENDING" | "IN_PROGRESS"
                                ) {
                                    self.active_non_llm_steps.insert(idx);
                                }
                            }
                        }
                        _ => {}
                    }
                }
                true
            }
            Some("result") => self.record_result(v["result"].take()),
            Some(_) => true,
            None => v.get("status").is_some() && self.record_result(v),
        }
    }

    fn record_result(&mut self, value: Value) -> bool {
        let Ok(mut result) = serde_json::from_value::<AgyJsonResponse>(value) else {
            return false;
        };
        // Some CLI versions report the conversation ID only in the init event.
        if result
            .conversation_id
            .as_deref()
            .is_none_or(|id| id.trim().is_empty())
        {
            result.conversation_id.clone_from(&self.conversation_id);
        } else {
            self.conversation_id.clone_from(&result.conversation_id);
        }
        self.final_result = Some(result);
        true
    }

    fn is_paused_for_tool(&self) -> bool {
        !self.active_non_llm_steps.is_empty()
    }
}

fn is_heavy_reasoning_model(model: Option<&str>) -> bool {
    let Some(m) = model.map(str::trim).filter(|s| !s.is_empty()) else {
        return false;
    };
    let lower = m.to_ascii_lowercase();
    ["high", "xhigh", "max", "opus"]
        .iter()
        .any(|kw| lower.contains(kw))
}

pub(super) fn compute_stream_idle_budget(
    base_secs: u64,
    model: Option<&str>,
    attempt: usize,
) -> u64 {
    if base_secs == 0 {
        return 0;
    }
    let first = if is_heavy_reasoning_model(model) {
        base_secs.max(120)
    } else {
        base_secs
    };
    match attempt {
        0 => first,
        1 => first.saturating_mul(2).max(120),
        // Final fallback attempt disables idle watchdog so genuinely long silent thinking can finish.
        _ => 0,
    }
}

const STREAM_IDLE_CONTINUATION_PROMPT: &str = "[系统提示：刚才上游流式连接空闲超时，系统已自动重连。上一条用户消息及已完成的步骤均已保留在当前对话中，请直接承接上下文继续完成回复，不要重复已执行的写操作或重新复述开场白。]";

pub(super) fn plan_stream_idle_retry(
    info: &StreamIdleInfo,
    current_conv_id: Option<&str>,
    current_prompt: &str,
) -> (Option<String>, String, &'static str) {
    if !info.user_input_persisted {
        return (
            current_conv_id.map(str::to_string),
            current_prompt.to_string(),
            "before_user_input",
        );
    }
    if current_conv_id.is_none() && !info.saw_any_work_step {
        // Fresh conversation stalled before any work step completed: start cleanly without orphaned turn.
        return (None, current_prompt.to_string(), "fresh_new_conv");
    }
    if let Some(cid) = info
        .conversation_id
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| current_conv_id.filter(|s| !s.trim().is_empty()))
    {
        return (
            Some(cid.to_string()),
            STREAM_IDLE_CONTINUATION_PROMPT.to_string(),
            "resume_continuation",
        );
    }
    (None, current_prompt.to_string(), "fallback_fresh")
}

fn file_activity_signature(path: &Path) -> Option<(u64, SystemTime)> {
    let meta = std::fs::metadata(path).ok()?;
    let mtime = meta.modified().ok()?;
    Some((meta.len(), mtime))
}

pub(super) async fn run_ask_command_streaming(
    cmd: &mut Command,
    overall_timeout_secs: u64,
    idle_timeout_secs: u64,
    progress_file: Option<&Path>,
    stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<AgyJsonResponse, AskExecError> {
    if is_cancelled(cancel_rx) {
        return Err(AskExecError::Cancelled);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| AskExecError::Failed(format!("调用 agy 失败: {e}")))?;
    let pid = child.id();

    let stdout_pipe = child
        .stdout
        .take()
        .ok_or_else(|| AskExecError::Failed("无法获取 agy stdout 管道".to_string()))?;
    let stderr_task = drain_stderr(
        child
            .stderr
            .take()
            .ok_or_else(|| AskExecError::Failed("无法获取 agy stderr 管道".to_string()))?,
    );

    let mut stdout_lines = TokioBufReader::new(stdout_pipe).lines();
    let mut watch_state = StreamWatchState::default();
    let mut raw_stdout_tail = String::new();
    let mut last_activity = Instant::now();
    let mut last_progress_sig = progress_file.and_then(file_activity_signature);
    let overall_deadline = if overall_timeout_secs > 0 {
        Some(Instant::now() + Duration::from_secs(overall_timeout_secs))
    } else {
        None
    };
    let mut tick = tokio::time::interval(Duration::from_secs(2));
    tick.set_missed_tick_behavior(MissedTickBehavior::Delay);

    loop {
        tokio::select! {
            biased;
            _ = wait_cancelled(cancel_rx) => {
                terminate_child(&mut child, pid).await;
                stderr_task.abort();
                return Err(AskExecError::Cancelled);
            }
            line_res = stdout_lines.next_line() => {
                match line_res {
                    Ok(Some(line)) => {
                        if !line.trim().is_empty() {
                            if raw_stdout_tail.len() > 8192 {
                                raw_stdout_tail.clear();
                            }
                            raw_stdout_tail.push_str(&line);
                            raw_stdout_tail.push('\n');
                        }
                        if watch_state.ingest_line_with_stream(&line, stream_tx) {
                            last_activity = Instant::now();
                        }
                    }
                    Ok(None) => break,
                    Err(_) => break,
                }
            }
            _ = tick.tick() => {
                if let Some(deadline) = overall_deadline
                    && Instant::now() >= deadline {
                        terminate_child(&mut child, pid).await;
                        stderr_task.abort();
                        return Err(AskExecError::Failed(format!(
                            "Antigravity 响应超时（>{}s）",
                            overall_timeout_secs
                        )));
                    }
                if idle_timeout_secs > 0 && watch_state.final_result.is_none() {
                    if watch_state.is_paused_for_tool() {
                        // Active tool / subagent / compaction step: keep watchdog paused & fresh.
                        last_activity = Instant::now();
                    } else {
                        if let Some(pf) = progress_file {
                            let sig = file_activity_signature(pf);
                            if sig.is_some() && sig != last_progress_sig {
                                last_progress_sig = sig;
                                last_activity = Instant::now();
                            }
                        }
                        let elapsed = last_activity.elapsed().as_secs();
                        if elapsed >= idle_timeout_secs {
                            terminate_child(&mut child, pid).await;
                            stderr_task.abort();
                            return Err(AskExecError::StreamIdleTimeout(StreamIdleInfo {
                                elapsed_secs: elapsed,
                                conversation_id: watch_state.conversation_id.clone(),
                                user_input_persisted: watch_state.user_input_persisted,
                                saw_any_work_step: watch_state.saw_any_work_step,
                            }));
                        }
                    }
                }
            }
        }
    }

    let remaining_wait = if let Some(deadline) = overall_deadline {
        let now = Instant::now();
        if now >= deadline {
            1
        } else {
            (deadline - now).as_secs().max(1)
        }
    } else if watch_state.final_result.is_some() {
        15
    } else {
        0
    };

    let status = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => {
            terminate_child(&mut child, pid).await;
            stderr_task.abort();
            return Err(AskExecError::Cancelled);
        }
        res = wait_child_status(&mut child, remaining_wait) => {
            match res {
                Ok(Ok(status)) => status,
                Ok(Err(e)) => {
                    terminate_child(&mut child, pid).await;
                    stderr_task.abort();
                    return Err(AskExecError::Failed(format!("调用 agy 失败: {e}")));
                }
                Err(()) => {
                    terminate_child(&mut child, pid).await;
                    stderr_task.abort();
                    if let Some(parsed) = watch_state.final_result {
                        return validate_parsed_response(parsed);
                    }
                    return Err(AskExecError::Failed(format!(
                        "Antigravity 响应超时（>{}s）",
                        overall_timeout_secs
                    )));
                }
            }
        }
    };

    // A descendant can still hold the stderr pipe after the CLI has exited.
    // Successful results need no diagnostics and must not wait for that pipe.
    let stderr_bytes = if watch_state.final_result.is_some() {
        stderr_task.abort();
        Vec::new()
    } else {
        finish_stderr(Some(stderr_task)).await
    };
    if is_cancelled(cancel_rx) {
        return Err(AskExecError::Cancelled);
    }

    let parsed = match watch_state.final_result {
        Some(p) => p,
        None => {
            let stderr = String::from_utf8_lossy(&stderr_bytes);
            return Err(AskExecError::Failed(format!(
                "agy 未返回 JSON（code={:?}）: {}",
                status.code(),
                truncate_err(if stderr.trim().is_empty() {
                    &raw_stdout_tail
                } else {
                    &stderr
                })
            )));
        }
    };

    validate_parsed_response(parsed)
}

fn validate_parsed_response(parsed: AgyJsonResponse) -> Result<AgyJsonResponse, AskExecError> {
    if parsed.status.as_deref() != Some("SUCCESS") {
        let err_msg = parsed
            .error
            .or(parsed.response)
            .unwrap_or_else(|| "未知错误".to_string());
        return Err(AskExecError::Failed(format!(
            "agy 执行失败: {}",
            truncate_err(&err_msg)
        )));
    }
    Ok(parsed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Stdio;
    #[test]
    fn stream_watch_state_tracks_tools_resume_and_result() {
        let mut st = StreamWatchState::default();
        assert!(
            st.ingest_line(r#"{"event":"init","conversation_id":"conv-1","init":{"model":"m"}}"#)
        );
        assert_eq!(st.conversation_id.as_deref(), Some("conv-1"));
        assert!(!st.user_input_persisted);
        assert!(!st.is_paused_for_tool());

        // Resumed turn user_input + system_message do NOT count as work steps or pause timer
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"conversation_id":"conv-1","step_index":2,"state":"DONE","step_type":"user_input"}}"#));
        assert!(st.user_input_persisted);
        assert!(!st.saw_any_work_step);
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"conversation_id":"conv-1","step_index":3,"state":"DONE","step_type":"system_message"}}"#));
        assert!(!st.saw_any_work_step);
        assert!(!st.is_paused_for_tool());

        // Parallel tools pause watchdog until ALL finish
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":4,"state":"ACTIVE","step_type":"tool","tool_name":"run_command"}}"#));
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":5,"state":"ACTIVE","step_type":"tool","tool_name":"search_web"}}"#));
        assert!(st.saw_any_work_step);
        assert!(st.is_paused_for_tool());

        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":4,"state":"DONE","step_type":"tool","tool_name":"run_command"}}"#));
        assert!(st.is_paused_for_tool(), "step 5 is still active");

        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":5,"state":"DONE","step_type":"tool","tool_name":"search_web"}}"#));
        assert!(!st.is_paused_for_tool(), "all tools finished");

        // Final result unwraps nested result object
        assert!(st.ingest_line(r#"{"event":"result","result":{"conversation_id":"conv-1","status":"SUCCESS","response":"搞定啦"}}"#));
        let res = st.final_result.expect("result should be parsed");
        assert_eq!(res.status.as_deref(), Some("SUCCESS"));
        assert_eq!(res.response.as_deref(), Some("搞定啦"));
    }

    #[test]
    fn final_result_keeps_the_init_id_unless_a_new_id_is_reported() {
        let mut st = StreamWatchState::default();
        assert!(st.ingest_line(r#"{"event":"init","conversation_id":"original"}"#));
        assert!(st.ingest_line(r#"{"event":"result","result":{"status":"SUCCESS"}}"#));
        assert_eq!(
            st.final_result.take().unwrap().conversation_id.as_deref(),
            Some("original")
        );
        assert!(st.ingest_line(r#"{"status":"SUCCESS","conversation_id":"new"}"#));
        assert_eq!(
            st.final_result.unwrap().conversation_id.as_deref(),
            Some("new")
        );
    }

    #[test]
    fn stream_idle_budget_and_retry_plan_prevent_false_kills_and_duplicates() {
        // Normal model: 60s -> 120s -> disabled
        assert_eq!(compute_stream_idle_budget(60, None, 0), 60);
        assert_eq!(
            compute_stream_idle_budget(60, Some("gemini-4-hydrogen-medium"), 0),
            60
        );
        assert_eq!(compute_stream_idle_budget(60, None, 1), 120);
        assert_eq!(compute_stream_idle_budget(60, None, 2), 0);

        // Heavy reasoning models get 120s initial grace floor -> 240s -> disabled
        assert_eq!(
            compute_stream_idle_budget(60, Some("Gemini 4 Neon (High)"), 0),
            120
        );
        assert_eq!(
            compute_stream_idle_budget(60, Some("Gemini 4 Neon (High)"), 1),
            240
        );
        assert_eq!(
            compute_stream_idle_budget(60, Some("Gemini 4 Neon (High)"), 2),
            0
        );

        // 0 disables watchdog entirely
        assert_eq!(compute_stream_idle_budget(0, None, 0), 0);

        // Retry plan: before user_input -> exact same conv & prompt
        let before_ui = StreamIdleInfo {
            elapsed_secs: 60,
            conversation_id: Some("c1".into()),
            user_input_persisted: false,
            saw_any_work_step: false,
        };
        assert_eq!(
            plan_stream_idle_retry(&before_ui, Some("c1"), "orig"),
            (Some("c1".into()), "orig".into(), "before_user_input")
        );

        // Fresh new conv stalled before any work -> start clean (None) with orig prompt
        let fresh_stall = StreamIdleInfo {
            elapsed_secs: 60,
            conversation_id: Some("orphan".into()),
            user_input_persisted: true,
            saw_any_work_step: false,
        };
        assert_eq!(
            plan_stream_idle_retry(&fresh_stall, None, "orig"),
            (None, "orig".into(), "fresh_new_conv")
        );

        // Existing conv or mid-turn after tools -> resume with continuation prompt (no duplicate tools/user msg)
        let mid_turn = StreamIdleInfo {
            elapsed_secs: 60,
            conversation_id: Some("c2".into()),
            user_input_persisted: true,
            saw_any_work_step: true,
        };
        let (cid, prompt, mode) = plan_stream_idle_retry(&mid_turn, Some("c2"), "orig");
        assert_eq!(cid.as_deref(), Some("c2"));
        assert_eq!(mode, "resume_continuation");
        assert!(prompt.contains("自动重连"));
    }

    #[tokio::test]
    async fn stream_watchdog_pauses_during_active_tools_and_fires_on_true_stall() {
        let (_tx, mut cancel_rx) = watch::channel(false);

        // 1. Active tool runs 4s while idle_timeout is 2s -> MUST NOT false-kill!
        let mut tool_cmd = Command::new("/bin/sh");
        tool_cmd
            .arg("-c")
            .arg(
                r#"printf '%s\n' '{"event":"init","conversation_id":"t-conv"}'
printf '%s\n' '{"event":"step_update","step_update":{"step_index":0,"state":"DONE","step_type":"user_input"}}'
printf '%s\n' '{"event":"step_update","step_update":{"step_index":1,"state":"ACTIVE","step_type":"tool","tool_name":"run_command"}}'
sleep 4
printf '%s\n' '{"event":"step_update","step_update":{"step_index":1,"state":"DONE","step_type":"tool","tool_name":"run_command"}}'
printf '%s\n' '{"event":"result","result":{"conversation_id":"t-conv","status":"SUCCESS","response":"tool-ok"}}'"#,
            )
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        let ok_res = run_ask_command_streaming(&mut tool_cmd, 0, 2, None, None, &mut cancel_rx)
            .await
            .expect("active tool should pause idle watchdog and succeed");
        assert_eq!(ok_res.response.as_deref(), Some("tool-ok"));

        // 2. True silent stall after user_input DONE with idle_timeout=2s -> MUST fire quickly!
        let mut stall_cmd = Command::new("/bin/sh");
        stall_cmd
            .arg("-c")
            .arg(
                r#"printf '%s\n' '{"event":"init","conversation_id":"s-conv"}'
printf '%s\n' '{"event":"step_update","step_update":{"step_index":0,"state":"DONE","step_type":"user_input"}}'
sleep 20"#,
            )
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        let started = Instant::now();
        let err = run_ask_command_streaming(&mut stall_cmd, 0, 2, None, None, &mut cancel_rx)
            .await
            .expect_err("silent stall should trigger StreamIdleTimeout");
        assert!(started.elapsed() < Duration::from_secs(8));
        match err {
            AskExecError::StreamIdleTimeout(info) => {
                assert_eq!(info.conversation_id.as_deref(), Some("s-conv"));
                assert!(info.user_input_persisted);
                assert!(!info.saw_any_work_step);
            }
            other => panic!("expected StreamIdleTimeout, got {other:?}"),
        }
    }

    #[test]
    fn stream_watch_forwards_deltas_and_resets_on_tool_step() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut st = StreamWatchState::default();
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"先帮你"}}"#,
            Some(&tx),
        ));
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"查一下"}}"#,
            Some(&tx),
        ));
        // Intermediate tool call resets obsolete pre-tool narration.
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":3,"state":"ACTIVE","step_type":"tool","tool_name":"read_file"}}"#,
            Some(&tx),
        ));
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":4,"state":"ACTIVE","step_type":"agent_response","text_delta":"查到了"}}"#,
            Some(&tx),
        ));

        let mut events = Vec::new();
        while let Ok(ev) = rx.try_recv() {
            events.push(ev);
        }
        assert_eq!(
            events,
            vec![
                StreamChunk::Delta("先帮你".into()),
                StreamChunk::Delta("查一下".into()),
                StreamChunk::Reset,
                StreamChunk::Delta("查到了".into()),
            ]
        );
    }
}
