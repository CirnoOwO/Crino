//! Shared per-turn state. Each protocol still owns its handshake and completion events.
use super::{compose_runtime_prompt, guest_policy::GuestPolicy, resolve_success_response};
use crate::core::config::AppConfig;
use crate::runtime::{AgentError, AgentRequest, StreamChunk};
use std::path::Path;
use std::time::{Duration, Instant};
use tokio::sync::mpsc::UnboundedSender;

#[derive(Clone, Copy)]
pub enum TurnInput<'a> {
    Chat(&'a AgentRequest<'a>),
    Router(&'a str),
}

impl<'a> TurnInput<'a> {
    pub fn request(self) -> Option<&'a AgentRequest<'a>> {
        match self {
            Self::Chat(req) => Some(req),
            Self::Router(_) => None,
        }
    }
}

pub struct RpcTurn<'a> {
    cfg: &'a AppConfig,
    input: TurnInput<'a>,
    pub cwd: &'a Path,
    pub conversation_id: Option<&'a str>,
    pub model: Option<&'a str>,
    pub media_dir: Option<&'a Path>,
    pub policy: GuestPolicy,
    pub stream_tx: Option<&'a UnboundedSender<StreamChunk>>,
    timeout_secs: u64,
    idle_secs: u64,
}

impl<'a> RpcTurn<'a> {
    pub fn new(
        cfg: &'a AppConfig,
        input: TurnInput<'a>,
        model: Option<&'a str>,
        timeout_secs: u64,
        idle_secs: Option<u64>,
    ) -> Self {
        let req = input.request();
        let (timeout_secs, idle_secs) = match input {
            TurnInput::Chat(_) => (
                if timeout_secs == 0 {
                    cfg.timeout_secs
                } else {
                    timeout_secs
                },
                idle_secs.unwrap_or(cfg.stream_idle_timeout_secs),
            ),
            TurnInput::Router(_) => {
                let timeout = cfg.router_timeout_secs.max(5);
                (timeout, timeout)
            }
        };
        let override_model = match input {
            TurnInput::Chat(req) => req.model,
            TurnInput::Router(_) => Some(cfg.router_model.as_str()),
        };
        Self {
            cfg,
            input,
            cwd: super::process::resolve_ask_cwd(
                req.is_some_and(|r| r.is_owner),
                &cfg.owner_cwd,
                &cfg.guest_cwd,
            ),
            conversation_id: req
                .and_then(|r| r.conversation_id)
                .map(str::trim)
                .filter(|s| !s.is_empty()),
            model: override_model
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .or(model),
            media_dir: req.and_then(|r| r.media_dir),
            policy: match input {
                TurnInput::Chat(req) => GuestPolicy::from_request(cfg, req),
                TurnInput::Router(_) => GuestPolicy::deny_all(cfg),
            },
            stream_tx: req.and_then(|r| r.stream_tx.as_ref()),
            timeout_secs,
            idle_secs,
        }
    }

    pub fn prompt(&self, new_session: bool) -> (String, Option<String>) {
        match self.input {
            TurnInput::Chat(req) => compose_runtime_prompt(self.cfg, req, new_session, false),
            TurnInput::Router(prompt) => (prompt.to_owned(), None),
        }
    }

    pub fn overall_deadline(&self) -> Option<Instant> {
        (self.timeout_secs > 0).then(|| Instant::now() + Duration::from_secs(self.timeout_secs))
    }

    pub fn read_deadline(
        &self,
        overall: Option<Instant>,
        last_activity: Instant,
        tool_active: bool,
    ) -> Option<Instant> {
        if tool_active || self.idle_secs == 0 {
            return overall;
        }
        let idle = last_activity + Duration::from_secs(self.idle_secs);
        Some(overall.map_or(idle, |end| end.min(idle)))
    }

    pub fn timeout_error(&self, label: &str, overall: Option<Instant>) -> AgentError {
        if overall.is_some_and(|end| Instant::now() >= end) {
            AgentError::Failed(format!("{label} 响应超时（>{}s）", self.timeout_secs))
        } else {
            AgentError::Failed(format!("{label} 流式响应空闲超时（>{}s）", self.idle_secs))
        }
    }
}

#[derive(Default, Debug)]
pub struct TurnText {
    current: String,
    fallback: Option<String>,
    pub had_denied_action: bool,
}

impl TurnText {
    pub fn push(&mut self, text: &str, tx: Option<&UnboundedSender<StreamChunk>>) {
        if text.is_empty() {
            return;
        }
        self.current.push_str(text);
        if let Some(tx) = tx {
            let _ = tx.send(StreamChunk::Delta(text.to_owned()));
        }
    }

    /// A tool or new item ends the draft. Repeated tool updates need only one reset.
    pub fn boundary(&mut self, tx: Option<&UnboundedSender<StreamChunk>>) {
        if self.current.is_empty() {
            return;
        }
        let prev = std::mem::take(&mut self.current);
        if !prev.trim().is_empty() {
            self.fallback = Some(prev);
        }
        if let Some(tx) = tx {
            let _ = tx.send(StreamChunk::Reset);
        }
    }

    pub fn finish(&self) -> String {
        let text = if self.current.trim().is_empty() {
            self.fallback.as_deref()
        } else {
            Some(self.current.as_str())
        };
        resolve_success_response(text, self.had_denied_action)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::config::test_app_config;
    use crate::runtime::RuntimeBackend;

    #[test]
    fn endpoint_model_precedes_global_but_router_and_chat_overrides_win() {
        let mut cfg = test_app_config();
        cfg.default_model = Some("global".into());
        cfg.codex.model = Some(" codex ".into());
        cfg.claude_acp.model = Some("sonnet".into());
        cfg.router_model = "router".into();
        assert_eq!(
            cfg.runtime_model(RuntimeBackend::CodexAppServer),
            Some("codex")
        );
        assert_eq!(cfg.runtime_model(RuntimeBackend::AgyAcp), Some("global"));
        assert_eq!(cfg.runtime_model(RuntimeBackend::OpenAiApi), Some("global"));
        let default = cfg.runtime_model(RuntimeBackend::ClaudeAcp);
        assert_eq!(default, Some("sonnet"));
        let route = RpcTurn::new(&cfg, TurnInput::Router("route"), default, 0, None);
        assert_eq!(route.model, Some("router"));
        assert!(route.policy.deny_all);
        assert_eq!(route.prompt(true), ("route".into(), None));
        let req = AgentRequest {
            model: Some("opus"),
            ..Default::default()
        };
        let chat = RpcTurn::new(&cfg, TurnInput::Chat(&req), default, 0, Some(5));
        assert_eq!(chat.model, Some("opus"));
        let now = Instant::now();
        assert_eq!(
            chat.read_deadline(None, now, false),
            Some(now + Duration::from_secs(5))
        );
        assert_eq!(chat.read_deadline(None, now, true), None);
        assert_eq!(chat.read_deadline(Some(now), now, true), Some(now));
    }
}
