use crate::core::config::AppConfig;
use crate::runtime::common::http_client::build_http_client;
use crate::runtime::common::{
    is_cancelled,
    process::{apply_runtime_env, run_command_cancellable, sanitize_cli_arg},
    truncate_diag as truncate_chars, wait_cancelled,
};
use crate::runtime::endpoint::claude_acp::ClaudeAcpRunner;
use crate::runtime::endpoint::codex_app_server::CodexAppServerRunner;
use crate::runtime::endpoint::llm_http::{
    claude_messages_url, openai_chat_completions_url, parse_claude_response_text,
    parse_openai_response_text,
};
use crate::runtime::{AgentError, RuntimeBackend};
use serde::Deserialize;
use serde_json::Value;
use std::process::Stdio;
use tokio::process::Command;
use tokio::sync::watch;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RouteAction {
    /// Wait for the active turn to finish, then handle this message on the main session.
    Queue,
    /// Stop the active turn immediately and handle this message on the same main session.
    Interrupt,
    /// Spawn a temporary side-branch with a live snapshot of the active turn to answer now,
    /// without blocking or mutating the active main session.
    ForkSide,
    /// Detach the active turn to finish quietly in the background, and start a fresh main
    /// session seeded with context to take over the foreground conversation immediately.
    ForkTakeover,
}

impl RouteAction {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Queue => "queue",
            Self::Interrupt => "interrupt",
            Self::ForkSide => "fork_side",
            Self::ForkTakeover => "fork_takeover",
        }
    }

    pub fn from_label(raw: &str) -> Option<Self> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "queue" | "wait" => Some(Self::Queue),
            "interrupt" | "stop" | "cancel" | "abort" => Some(Self::Interrupt),
            "fork_side" | "side" | "byw" | "fork_byw" | "observe" | "ob" => Some(Self::ForkSide),
            "fork_takeover" | "takeover" | "fork_main" | "detach" => Some(Self::ForkTakeover),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RouteDecision {
    pub action: RouteAction,
    pub reason: String,
}

#[derive(Debug, Clone)]
pub struct RouterInput {
    pub is_group: bool,
    pub active_sender_label: String,
    pub incoming_sender_label: String,
    pub is_same_sender: bool,
    pub elapsed_secs: u64,
    pub active_prompt_preview: String,
    pub latest_progress: Option<String>,
    pub transcript_summary: Option<String>,
    pub incoming_prompt: String,
    pub incoming_quotes_preview: Option<String>,
}

pub fn build_router_prompt(input: &RouterInput) -> String {
    let chat_type = if input.is_group { "群聊" } else { "私聊" };
    let sender_rel = if input.is_same_sender {
        "同一位发言人"
    } else {
        "群里的另一位成员"
    };
    let progress_line = input
        .latest_progress
        .as_deref()
        .unwrap_or("（暂无阶段进度汇报）");
    let transcript_block = input
        .transcript_summary
        .as_deref()
        .unwrap_or("（暂无实时步骤摘要）");
    let quote_line = input
        .incoming_quotes_preview
        .as_deref()
        .map(|q| format!("\n新消息引用的内容：{q}"))
        .unwrap_or_default();

    format!(
        "你是聊天机器人的并发消息调度路由器。当前会话里【上一轮任务还在运行中】，此时收到了一条新消息。请只根据下面的信息，在 4 种策略中选出最合理的一个，并且【只输出一行纯 JSON，不要任何解释或代码块】：\n\
        {{\"action\":\"queue|interrupt|fork_side|fork_takeover\",\"reason\":\"简短中文原因\"}}\n\n\
        4 种策略的定义与优先级：\n\
        1. interrupt（截断上一轮并把上下文合并重跑）：【同一位发言人】的优先选项！适合：对方要求停止/取消/重做、纠偏方向、给正在进行的任务补充条件，或者刚发了图片（如原任务摘要显示「[图片]」）/刚聊了一句又紧接着补充想法和追问。系统会自动把被截断轮次的原文字和图片合并进新的一轮，只统一回复一次，避免刷屏。\n\
        2. queue（排队等待并自动合并）：适合主任务已经运行较久且在做关键写操作/即将出结果（不值得打断重来），而新消息是不紧急的后续请求或补充感叹；同一发言人排队期间的多条消息会自动合并成一次回复。\n\
        3. fork_side（开临时旁支立刻回复，不打断主任务）：必须严格克制！仅适合两类场景：(a) 主任务明显是耗时较长的独立重活（如编译、部署、多步排障、轮回等），对方中途顺嘴催问进度（如「做到哪了」「好了没」）或问一个明确完全无关的短问题；(b) 群聊里【另一位成员】插话。绝对不要对同一位发言人刚发图/闲聊后的连续补话开 fork_side！\n\
        4. fork_takeover（旧任务退居后台静默跑完，新开主会话立刻接管前台）：极少使用；仅适合对方明确表示「旧任务放后台自己跑，现在切去开另一件独立主线」。\n\n\
        【当前运行中的主任务】\n\
        - 场景：{chat_type}\n\
        - 发起人：{}\n\
        - 已耗时：{} 秒\n\
        - 原任务摘要：{}\n\
        - 最新进度：{progress_line}\n\
        - 最近执行轨迹：\n{transcript_block}\n\n\
        【刚收到的新消息】\n\
        - 发言人：{}（{sender_rel}）{quote_line}\n\
        - 消息内容：{}\n\n\
        请只输出一行纯 JSON：",
        input.active_sender_label,
        input.elapsed_secs,
        truncate_chars(&input.active_prompt_preview, 220),
        input.incoming_sender_label,
        truncate_chars(&input.incoming_prompt, 320),
    )
}

#[derive(Debug, Deserialize)]
struct RawRouteJson {
    action: Option<String>,
    reason: Option<String>,
}

pub fn parse_route_decision(raw: &str) -> Option<RouteDecision> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    // Strip optional ```json ... ``` fences
    let unfenced = if let Some(rest) = trimmed.strip_prefix("```") {
        let rest = rest.trim_start_matches(|c: char| c.is_ascii_alphabetic() || c == ' ');
        rest.trim_end_matches("```").trim()
    } else {
        trimmed
    };

    // Try direct parse, then scan for the first {...} JSON object slice
    let parsed = serde_json::from_str::<RawRouteJson>(unfenced)
        .ok()
        .or_else(|| {
            let start = unfenced.find('{')?;
            let end = unfenced.rfind('}')?;
            if end > start {
                serde_json::from_str::<RawRouteJson>(&unfenced[start..=end]).ok()
            } else {
                None
            }
        })?;

    let action_str = parsed.action.as_deref()?;
    let action = RouteAction::from_label(action_str)?;
    let reason = parsed
        .reason
        .map(|s| truncate_chars(&s, 120))
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| action.as_str().to_string());
    Some(RouteDecision { action, reason })
}

#[derive(Debug, Deserialize)]
struct AgyRouterEnvelope {
    status: Option<String>,
    response: Option<String>,
    structured_output: Option<Value>,
}

/// One router per channel configuration. Non-HTTP routes never create a client.
#[derive(Default)]
pub struct Router {
    http: std::sync::OnceLock<Result<reqwest::Client, String>>,
}

impl Router {
    pub async fn decide(
        &self,
        cfg: &AppConfig,
        input: &RouterInput,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> Result<RouteDecision, AgentError> {
        if is_cancelled(&cancel_rx) {
            return Err(AgentError::Cancelled);
        }
        let backend = RuntimeBackend::parse(&cfg.router_backend).map_err(AgentError::Failed)?;
        let prompt = build_router_prompt(input);
        let content = match backend {
            RuntimeBackend::OpenAiApi | RuntimeBackend::ClaudeApi => {
                let client = self
                    .http
                    .get_or_init(|| {
                        build_http_client(&cfg.proxy_url, cfg.router_timeout_secs.max(3))
                    })
                    .as_ref()
                    .map_err(|err| AgentError::Failed(err.clone()))?;
                route_http(client, cfg, backend, &prompt, &mut cancel_rx).await?
            }
            RuntimeBackend::AgyAcp => return decide_via_agy(cfg, &prompt, &mut cancel_rx).await,
            RuntimeBackend::CodexAppServer | RuntimeBackend::ClaudeAcp => {
                // The router budget covers startup and handshake as well as inference.
                let timeout = cfg.router_timeout_secs.max(5);
                tokio::time::timeout(std::time::Duration::from_secs(timeout), async {
                    if backend == RuntimeBackend::CodexAppServer {
                        CodexAppServerRunner::run_router_prompt(cfg, &prompt, &mut cancel_rx).await
                    } else {
                        ClaudeAcpRunner::run_router_prompt(cfg, &prompt, &mut cancel_rx).await
                    }
                })
                .await
                .map_err(|_| {
                    AgentError::Failed(format!("路由 {} 超时（>{timeout}s）", backend.as_str()))
                })??
            }
        };
        parse_route_decision(&content).ok_or_else(|| {
            AgentError::Failed(format!(
                "无法解析路由 {} 输出: {}",
                backend.as_str(),
                truncate_chars(&content, 120)
            ))
        })
    }
}

const ROUTER_LOCKED_SETTINGS: &str = r#"{"agentMode":"","toolPermission":"request-review","permissions":{"allow":[],"deny":["write_file(*)","command(*)","read_file(*)","read_url(*)","execute_url(*)","download_url(*)","mcp(*)"]}}"#;

async fn decide_via_agy(
    cfg: &AppConfig,
    prompt: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<RouteDecision, AgentError> {
    let mut cmd = Command::new(&cfg.agy_bin);
    cmd.arg("-p")
        .arg(sanitize_cli_arg(prompt).as_ref())
        .arg("--model")
        .arg(sanitize_cli_arg(&cfg.router_model).as_ref())
        .arg("--disable-slash-commands")
        .arg("--output-format")
        .arg("json")
        .arg("--settings")
        .arg(ROUTER_LOCKED_SETTINGS)
        .current_dir(&cfg.guest_cwd)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true);

    apply_runtime_env(&mut cmd, cfg, None);
    if let Some(ref gh) = cfg.guest_home {
        cmd.env("HOME", gh);
    }
    cmd.env_remove("SSH_CONNECTION");
    cmd.env_remove("SSH_CLIENT");
    cmd.env_remove("SSH_TTY");

    let timeout = cfg.router_timeout_secs.max(5);
    let output = run_command_cancellable(
        &mut cmd,
        timeout,
        "启动路由 agy 失败",
        format!("路由 agy 超时（>{timeout}s）"),
        cancel_rx,
    )
    .await?;

    let stdout = String::from_utf8_lossy(&output.stdout);
    let json_line = stdout
        .lines()
        .rev()
        .find(|l| l.trim_start().starts_with('{'))
        .ok_or_else(|| AgentError::Failed("路由 agy 未返回 JSON".to_string()))?;

    let envp: AgyRouterEnvelope = serde_json::from_str(json_line)
        .map_err(|e| AgentError::Failed(format!("解析路由 agy JSON 失败: {e}")))?;

    if envp.status.as_deref() != Some("SUCCESS") {
        return Err(AgentError::Failed("路由 agy 返回非 SUCCESS".to_string()));
    }

    if let Some(so) = envp.structured_output
        && let Some(dec) = parse_route_decision(&so.to_string())
    {
        return Ok(dec);
    }
    let resp = envp.response.unwrap_or_default();
    parse_route_decision(&resp).ok_or_else(|| {
        AgentError::Failed(format!("无法解析路由结果: {}", truncate_chars(&resp, 120)))
    })
}

async fn route_http(
    client: &reqwest::Client,
    cfg: &AppConfig,
    backend: RuntimeBackend,
    prompt: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<String, AgentError> {
    let claude = backend == RuntimeBackend::ClaudeApi;
    let url = cfg
        .router_api_url
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| {
            if claude {
                claude_messages_url(&cfg.claude.api_base)
            } else {
                openai_chat_completions_url(&cfg.openai.api_base)
            }
        });
    let key = cfg
        .router_api_key
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            if claude {
                cfg.claude.api_key.trim()
            } else {
                cfg.openai.api_key.trim()
            }
        });
    let mut body = serde_json::json!({
        "model": cfg.router_model,
        "temperature": 0.0,
        "max_tokens": 120,
        "messages": [{ "role": "user", "content": prompt }]
    });
    let mut req = client.post(url);
    if claude {
        if key.is_empty() {
            return Err(AgentError::Failed(
                "未配置 router_api_key 或 [claude].api_key".to_string(),
            ));
        }
        req = req
            .header("x-api-key", key)
            .header("anthropic-version", &cfg.claude.api_version);
    } else {
        body["response_format"] = serde_json::json!({"type":"json_object"});
        if !key.is_empty() {
            req = req.bearer_auth(key);
        }
    }
    let (status, text) = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => return Err(AgentError::Cancelled),
        result = async {
            let resp = req.json(&body).send().await?;
            Ok::<_,reqwest::Error>((resp.status(),resp.text().await?))
        } => result.map_err(|e| AgentError::Failed(format!("路由 HTTP 请求失败: {e}")))?,
    };
    if !status.is_success() {
        return Err(AgentError::Failed(format!(
            "路由 {} HTTP {}: {}",
            backend.as_str(),
            status.as_u16(),
            truncate_chars(&text, 120)
        )));
    }
    if claude {
        parse_claude_response_text(&text)
    } else {
        parse_openai_response_text(&text)
    }
    .map_err(|e| AgentError::Failed(format!("解析路由 HTTP JSON 失败: {e}")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_route_decisions_cleanly() {
        let d1 = parse_route_decision(r#"{"action":"fork_side","reason":"对方在问进展"}"#).unwrap();
        assert_eq!(d1.action, RouteAction::ForkSide);
        assert_eq!(d1.reason, "对方在问进展");

        let d2 = parse_route_decision(
            "```json\n{\"action\":\"interrupt\",\"reason\":\"要求停止\"}\n```",
        )
        .unwrap();
        assert_eq!(d2.action, RouteAction::Interrupt);

        let d3 = parse_route_decision(
            "分析如下：{\"action\":\"fork_takeover\",\"reason\":\"切换新主线\"} 完毕",
        )
        .unwrap();
        assert_eq!(d3.action, RouteAction::ForkTakeover);

        let d4 = parse_route_decision(r#"{"action":"queue","reason":"不紧急"}"#).unwrap();
        assert_eq!(d4.action, RouteAction::Queue);

        assert!(parse_route_decision(r#"{"action":"unknown_xyz"}"#).is_none());
        assert!(parse_route_decision("not json at all").is_none());
    }
}
