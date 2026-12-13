use crate::core::config::AppConfig;
use crate::runtime::agy::{is_cancelled, run_command_cancellable, sanitize_cli_arg, wait_cancelled};
use crate::runtime::http_client::build_http_client;
use crate::runtime::llm_http::{
    claude_messages_url, openai_chat_completions_url, parse_claude_response_text,
    parse_openai_response_text,
};
use crate::runtime::AgyError;
use serde::Deserialize;
use serde_json::Value;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use tokio::process::Command;
use tokio::sync::watch;

const TRANSCRIPT_TAIL_BYTES: u64 = 65_536;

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

fn truncate_chars(s: &str, max_chars: usize) -> String {
    let compact = s.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut out: String = compact.chars().take(max_chars).collect();
    if compact.chars().count() > max_chars {
        out.push_str("...");
    }
    out
}

fn strip_user_request_wrapper(raw: &str) -> String {
    let s = raw
        .trim()
        .strip_prefix("<USER_REQUEST>")
        .unwrap_or(raw)
        .trim();
    let s = s.strip_suffix("</USER_REQUEST>").unwrap_or(s).trim();
    if let Some(pos) = s.rfind("用户消息：") {
        let after = s[pos + "用户消息：".len()..].trim();
        // Skip bracketed runtime hints at the start of the user message block
        let cleaned: Vec<&str> = after
            .lines()
            .filter(|l| {
                let t = l.trim();
                !t.is_empty()
                    && !t.starts_with("[阶段进度汇报：")
                    && !t.starts_with("[风格提醒：")
            })
            .collect();
        if !cleaned.is_empty() {
            return cleaned.join(" ");
        }
    }
    s.to_string()
}

pub fn transcript_path_for_conversation(
    conversation_id: &str,
    full_access: bool,
    guest_home: Option<&Path>,
) -> Option<PathBuf> {
    let cid = conversation_id.trim();
    if cid.is_empty()
        || !cid
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    {
        return None;
    }
    let home = if full_access {
        std::env::var_os("HOME").map(PathBuf::from)?
    } else if let Some(gh) = guest_home {
        gh.to_path_buf()
    } else {
        std::env::var_os("HOME").map(PathBuf::from)?
    };
    Some(
        home.join(".gemini/antigravity-cli/brain")
            .join(cid)
            .join(".system_generated/logs/transcript.jsonl"),
    )
}

pub fn parse_transcript_lines(raw_text: &str, max_items: usize, max_chars: usize) -> Option<String> {
    let mut items: Vec<String> = Vec::new();
    for line in raw_text.lines().rev() {
        let trimmed = line.trim();
        if trimmed.is_empty() || !trimmed.starts_with('{') {
            continue;
        }
        let Ok(obj) = serde_json::from_str::<Value>(trimmed) else {
            continue;
        };
        let kind = obj.get("type").and_then(Value::as_str).unwrap_or("");
        let maybe_line = match kind {
            "USER_INPUT" => obj.get("content").and_then(Value::as_str).map(|c| {
                let body = strip_user_request_wrapper(c);
                format!("[用户] {}", truncate_chars(&body, 180))
            }),
            "PLANNER_RESPONSE" => {
                if let Some(resp) = obj
                    .get("response")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                {
                    Some(format!("[助手回复] {}", truncate_chars(resp, 180)))
                } else if let Some(calls) = obj.get("tool_calls").and_then(Value::as_array) {
                    let names: Vec<String> = calls
                        .iter()
                        .filter_map(|c| {
                            let name = c.get("name").and_then(Value::as_str)?;
                            let summary = c
                                .get("args")
                                .and_then(|a| a.get("toolSummary"))
                                .and_then(Value::as_str);
                            if let Some(s) = summary {
                                Some(format!("{name}({s})"))
                            } else {
                                Some(name.to_string())
                            }
                        })
                        .take(3)
                        .collect();
                    let think = obj
                        .get("thinking")
                        .and_then(Value::as_str)
                        .map(|t| truncate_chars(t, 110));
                    if !names.is_empty() {
                        match think {
                            Some(t) if !t.is_empty() => {
                                Some(format!("[执行工具: {}] {}", names.join(", "), t))
                            }
                            _ => Some(format!("[执行工具: {}]", names.join(", "))),
                        }
                    } else {
                        think
                            .filter(|t| !t.is_empty())
                            .map(|t| format!("[思考中] {t}"))
                    }
                } else {
                    obj.get("thinking")
                        .and_then(Value::as_str)
                        .map(|t| truncate_chars(t, 140))
                        .filter(|t| !t.is_empty())
                        .map(|t| format!("[思考中] {t}"))
                }
            }
            "CHECKPOINT" => obj
                .get("content")
                .and_then(Value::as_str)
                .map(|c| format!("[上下文压缩摘要] {}", truncate_chars(c, 220))),
            _ => None,
        };

        if let Some(entry) = maybe_line {
            items.push(entry);
            if items.len() >= max_items {
                break;
            }
        }
    }

    if items.is_empty() {
        return None;
    }
    items.reverse();
    let mut joined = String::new();
    for item in items {
        if joined.chars().count() + item.chars().count() + 1 > max_chars {
            break;
        }
        if !joined.is_empty() {
            joined.push('\n');
        }
        joined.push_str(&item);
    }
    if joined.is_empty() {
        None
    } else {
        Some(joined)
    }
}

pub fn read_transcript_snapshot(
    conversation_id: Option<&str>,
    full_access: bool,
    guest_home: Option<&Path>,
    max_items: usize,
    max_chars: usize,
) -> Option<String> {
    let cid = conversation_id?;
    let path = transcript_path_for_conversation(cid, full_access, guest_home)?;
    let mut file = File::open(&path).ok()?;
    let len = file.metadata().ok()?.len();
    if len == 0 {
        return None;
    }
    let start = len.saturating_sub(TRANSCRIPT_TAIL_BYTES);
    if start > 0 {
        let _ = file.seek(SeekFrom::Start(start));
    }
    let mut buf = Vec::with_capacity((len - start) as usize);
    file.read_to_end(&mut buf).ok()?;
    let mut text = String::from_utf8_lossy(&buf).into_owned();
    if start > 0 {
        // Drop the potentially truncated first partial line after seeking into the middle
        if let Some(nl) = text.find('\n') {
            text = text[nl + 1..].to_string();
        }
    }
    parse_transcript_lines(&text, max_items, max_chars)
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
    let parsed = serde_json::from_str::<RawRouteJson>(unfenced).ok().or_else(|| {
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

pub async fn decide_route(
    cfg: &AppConfig,
    input: &RouterInput,
    mut cancel_rx: watch::Receiver<bool>,
) -> Result<RouteDecision, AgyError> {
    if is_cancelled(&cancel_rx) {
        return Err(AgyError::Cancelled);
    }
    let prompt = build_router_prompt(input);
    let backend = cfg.router_backend.trim().to_ascii_lowercase();
    match backend.as_str() {
        "openai_http" | "openai_api" | "openai" | "http" => {
            decide_via_openai_http(cfg, &prompt, &mut cancel_rx).await
        }
        "claude" | "claude_api" | "anthropic" | "anthropic_api" => {
            decide_via_claude_http(cfg, &prompt, &mut cancel_rx).await
        }
        _ => decide_via_agy(cfg, &prompt, &mut cancel_rx).await,
    }
}

const ROUTER_LOCKED_SETTINGS: &str = r#"{"agentMode":"","toolPermission":"request-review","permissions":{"allow":[],"deny":["write_file(*)","command(*)","read_file(*)","read_url(*)","execute_url(*)","download_url(*)","mcp(*)"]}}"#;

async fn decide_via_agy(
    cfg: &AppConfig,
    prompt: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<RouteDecision, AgyError> {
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

    if !cfg.proxy_url.is_empty() {
        cmd.env("HTTP_PROXY", &cfg.proxy_url);
        cmd.env("HTTPS_PROXY", &cfg.proxy_url);
        cmd.env("NO_PROXY", "localhost,127.0.0.1,100.64.0.0/10,192.168.0.0/16");
    }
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
        .ok_or_else(|| AgyError::Failed("路由 agy 未返回 JSON".to_string()))?;

    let envp: AgyRouterEnvelope = serde_json::from_str(json_line)
        .map_err(|e| AgyError::Failed(format!("解析路由 agy JSON 失败: {e}")))?;

    if envp.status.as_deref() != Some("SUCCESS") {
        return Err(AgyError::Failed("路由 agy 返回非 SUCCESS".to_string()));
    }

    if let Some(so) = envp.structured_output {
        if let Some(dec) = parse_route_decision(&so.to_string()) {
            return Ok(dec);
        }
    }
    let resp = envp.response.unwrap_or_default();
    parse_route_decision(&resp)
        .ok_or_else(|| AgyError::Failed(format!("无法解析路由结果: {}", truncate_chars(&resp, 120))))
}

async fn decide_via_openai_http(
    cfg: &AppConfig,
    prompt: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<RouteDecision, AgyError> {
    let url = cfg
        .router_api_url
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string)
        .unwrap_or_else(|| openai_chat_completions_url(&cfg.openai.api_base));
    let key = cfg
        .router_api_key
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| {
            let k = cfg.openai.api_key.trim();
            (!k.is_empty()).then_some(k)
        });

    let body = serde_json::json!({
        "model": cfg.router_model,
        "temperature": 0.0,
        "max_tokens": 120,
        "response_format": { "type": "json_object" },
        "messages": [
            { "role": "user", "content": prompt }
        ]
    });

    let timeout = cfg.router_timeout_secs.max(3);
    let client = build_http_client(&cfg.proxy_url, timeout).map_err(AgyError::Failed)?;

    if is_cancelled(cancel_rx) {
        return Err(AgyError::Cancelled);
    }

    let mut req = client.post(&url).json(&body);
    if let Some(k) = key {
        req = req.bearer_auth(k);
    }

    let resp = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => return Err(AgyError::Cancelled),
        res = req.send() => res.map_err(|e| AgyError::Failed(format!("路由 HTTP 请求失败: {e}")))?,
    };
    let status = resp.status();
    let text = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => return Err(AgyError::Cancelled),
        res = resp.text() => res.unwrap_or_default(),
    };
    if !status.is_success() {
        return Err(AgyError::Failed(format!(
            "路由 OpenAI HTTP {}: {}",
            status.as_u16(),
            truncate_chars(&text, 120)
        )));
    }

    let content = parse_openai_response_text(&text)
        .map_err(|e| AgyError::Failed(format!("解析路由 HTTP JSON 失败: {e}")))?;

    parse_route_decision(&content)
        .ok_or_else(|| AgyError::Failed(format!("无法解析路由 HTTP 输出: {}", truncate_chars(&content, 120))))
}

async fn decide_via_claude_http(
    cfg: &AppConfig,
    prompt: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<RouteDecision, AgyError> {
    let url = cfg
        .router_api_url
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string)
        .unwrap_or_else(|| claude_messages_url(&cfg.claude.api_base));
    let key = cfg
        .router_api_key
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| {
            let k = cfg.claude.api_key.trim();
            (!k.is_empty()).then_some(k)
        })
        .ok_or_else(|| AgyError::Failed("未配置 router_api_key 或 [claude].api_key".to_string()))?;

    let body = serde_json::json!({
        "model": cfg.router_model,
        "max_tokens": 120,
        "temperature": 0.0,
        "messages": [
            { "role": "user", "content": prompt }
        ]
    });

    let timeout = cfg.router_timeout_secs.max(3);
    let client = build_http_client(&cfg.proxy_url, timeout).map_err(AgyError::Failed)?;

    if is_cancelled(cancel_rx) {
        return Err(AgyError::Cancelled);
    }

    let req = client
        .post(&url)
        .header("x-api-key", key)
        .header("anthropic-version", &cfg.claude.api_version)
        .json(&body);

    let resp = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => return Err(AgyError::Cancelled),
        res = req.send() => res.map_err(|e| AgyError::Failed(format!("路由 Claude HTTP 请求失败: {e}")))?,
    };
    let status = resp.status();
    let text = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => return Err(AgyError::Cancelled),
        res = resp.text() => res.unwrap_or_default(),
    };
    if !status.is_success() {
        return Err(AgyError::Failed(format!(
            "路由 Claude HTTP {}: {}",
            status.as_u16(),
            truncate_chars(&text, 120)
        )));
    }

    let content = parse_claude_response_text(&text)
        .map_err(|e| AgyError::Failed(format!("解析路由 Claude JSON 失败: {e}")))?;

    parse_route_decision(&content).ok_or_else(|| {
        AgyError::Failed(format!(
            "无法解析路由 Claude 输出: {}",
            truncate_chars(&content, 120)
        ))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_route_decisions_cleanly() {
        let d1 = parse_route_decision(r#"{"action":"fork_side","reason":"对方在问进展"}"#).unwrap();
        assert_eq!(d1.action, RouteAction::ForkSide);
        assert_eq!(d1.reason, "对方在问进展");

        let d2 = parse_route_decision("```json\n{\"action\":\"interrupt\",\"reason\":\"要求停止\"}\n```").unwrap();
        assert_eq!(d2.action, RouteAction::Interrupt);

        let d3 = parse_route_decision("分析如下：{\"action\":\"fork_takeover\",\"reason\":\"切换新主线\"} 完毕").unwrap();
        assert_eq!(d3.action, RouteAction::ForkTakeover);

        let d4 = parse_route_decision(r#"{"action":"queue","reason":"不紧急"}"#).unwrap();
        assert_eq!(d4.action, RouteAction::Queue);

        assert!(parse_route_decision(r#"{"action":"unknown_xyz"}"#).is_none());
        assert!(parse_route_decision("not json at all").is_none());
    }

    #[test]
    fn parses_transcript_jsonl_summary() {
        let sample = concat!(
            r#"{"step_index":1,"type":"USER_INPUT","content":"<USER_REQUEST>\n<soul_light>\n保持温和自然口语交流\n</soul_light>\n\n用户消息：\n[阶段进度汇报：测试]\n帮我写一个哥德巴赫证明\n</USER_REQUEST>"}"#,
            "\n",
            r#"{"step_index":2,"type":"PLANNER_RESPONSE","thinking":"准备跑 Python 模拟筛法","tool_calls":[{"name":"run_command","args":{"toolSummary":"Run sieve simulation"}}]}"#,
            "\n",
            r#"{"step_index":3,"type":"GENERIC","content":"ignored raw tool output"}"#,
            "\n",
            r#"{"step_index":4,"type":"PLANNER_RESPONSE","response":"已经提交并通过啦"}"#,
            "\n"
        );
        let summary = parse_transcript_lines(sample, 8, 2000).unwrap();
        assert!(summary.contains("[用户] 帮我写一个哥德巴赫证明"));
        assert!(!summary.contains("soul_light"));
        assert!(summary.contains("run_command(Run sieve simulation)"));
        assert!(summary.contains("[助手回复] 已经提交并通过啦"));
        assert!(!summary.contains("ignored raw tool output"));
    }

    #[test]
    fn validates_conversation_id_for_transcript_path() {
        assert!(transcript_path_for_conversation("../etc/passwd", true, None).is_none());
        assert!(transcript_path_for_conversation("", true, None).is_none());
        let p = transcript_path_for_conversation(
            "11111111-2222-3333-4444-555555555555",
            false,
            Some(Path::new("/tmp/fake_guest")),
        )
        .unwrap();
        assert_eq!(
            p,
            PathBuf::from("/tmp/fake_guest/.gemini/antigravity-cli/brain/11111111-2222-3333-4444-555555555555/.system_generated/logs/transcript.jsonl")
        );
    }
}
