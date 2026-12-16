//! Infrastructure shared by multiple runtime endpoints.
pub mod guest_policy;
pub mod http_client;
pub mod media;
pub mod process;
pub mod rpc_stdio;
pub mod rpc_turn;

use crate::core::config::AppConfig;
use crate::core::persona::{compose_prompt, load_memory_block, load_text_file_cached};
use crate::runtime::AgentRequest;
use tokio::sync::watch;

pub fn is_cancelled(rx: &watch::Receiver<bool>) -> bool {
    *rx.borrow()
}

pub async fn wait_cancelled(rx: &mut watch::Receiver<bool>) {
    if *rx.borrow() {
        return;
    }
    while rx.changed().await.is_ok() {
        if *rx.borrow() {
            return;
        }
    }
    std::future::pending::<()>().await;
}

pub fn compose_runtime_prompt(
    cfg: &AppConfig,
    req: &AgentRequest<'_>,
    is_new_session: bool,
    compacted: bool,
) -> (String, Option<String>) {
    let soul_text = cfg.soul_path.as_deref().and_then(load_text_file_cached);
    let soul_light_text = cfg
        .soul_light_path
        .as_deref()
        .and_then(load_text_file_cached);
    let memory_text = load_memory_block(cfg.memory_dir.as_deref(), req.uses_owner_storage());
    compose_prompt(
        req.prompt,
        soul_text.as_deref(),
        soul_light_text.as_deref(),
        memory_text.as_deref(),
        is_new_session,
        compacted,
        req.last_soul_hash,
        req.turns_since_soul,
        cfg.soul_refresh_turns,
    )
}

pub fn resolve_success_response(response: Option<&str>, has_denied_actions: bool) -> String {
    if let Some(trimmed) = response.map(str::trim).filter(|s| !s.is_empty()) {
        return trimmed.to_string();
    }
    if has_denied_actions {
        "唔，这个操作超出了当前会话的权限范围，我这边没法执行哦".to_string()
    } else {
        "（空回复）".to_string()
    }
}

pub fn truncate_diag(s: &str, max_chars: usize) -> String {
    let mut out = String::new();
    let mut remaining = max_chars;
    for word in s.split_whitespace() {
        if !out.is_empty() {
            if remaining == 0 {
                out.push_str("...");
                break;
            }
            out.push(' ');
            remaining -= 1;
        }
        for ch in word.chars() {
            if remaining == 0 {
                out.push_str("...");
                return out;
            }
            out.push(ch);
            remaining -= 1;
        }
    }
    out
}
