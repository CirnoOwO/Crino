use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};
static CONV_SEQ: AtomicU64 = AtomicU64::new(1);
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StoredMessage {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct StoredConversation {
    messages: Vec<StoredMessage>,
}

pub(super) fn generate_conversation_id(prefix: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let seq = CONV_SEQ.fetch_add(1, Ordering::Relaxed);
    format!("{prefix}-{:x}-{seq}", nanos)
}

pub(super) fn is_valid_conv_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 80
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

pub(super) fn load_history(dir: &Path, conv_id: &str) -> Vec<StoredMessage> {
    if !is_valid_conv_id(conv_id) {
        return Vec::new();
    }
    let path = dir.join(format!("{conv_id}.json"));
    fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<StoredConversation>(&s).ok())
        .map(|c| c.messages)
        .unwrap_or_default()
}

pub(super) fn save_history(
    dir: &Path,
    conv_id: &str,
    messages: &[StoredMessage],
    max_messages: usize,
) {
    if !is_valid_conv_id(conv_id) {
        return;
    }
    if fs::create_dir_all(dir).is_err() {
        return;
    }

    #[derive(Serialize)]
    struct History<'a> {
        messages: &'a [StoredMessage],
    }
    let stored = History {
        messages: history_window(messages, max_messages),
    };
    if let Ok(json) = serde_json::to_string(&stored) {
        let path = dir.join(format!("{conv_id}.json"));
        let tmp = dir.join(format!("{conv_id}.{}.tmp", std::process::id()));
        if fs::write(&tmp, json).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

pub(super) fn history_window(messages: &[StoredMessage], max_messages: usize) -> &[StoredMessage] {
    let recent = &messages[messages.len().saturating_sub(max_messages.max(2))..];
    let start = recent
        .iter()
        .position(|m| m.role == "user")
        .unwrap_or(recent.len());
    &recent[start..]
}
/// Normalize history so roles strictly alternate `user` / `assistant` (merging consecutive
/// messages of the same role), which Anthropic's Messages API enforces.
pub(super) fn normalize_alternating_messages(messages: &[StoredMessage]) -> Vec<StoredMessage> {
    let mut out: Vec<StoredMessage> = Vec::with_capacity(messages.len());
    for msg in messages {
        let role = if msg.role == "assistant" {
            "assistant"
        } else {
            "user"
        };
        let content = msg.content.trim();
        if content.is_empty() {
            continue;
        }
        if let Some(last) = out.last_mut()
            && last.role == role
        {
            last.content.push_str("\n\n");
            last.content.push_str(content);
            continue;
        }
        out.push(StoredMessage {
            role: role.to_string(),
            content: content.to_string(),
        });
    }
    while out.first().is_some_and(|m| m.role != "user") {
        out.remove(0);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn normalizes_alternating_history_and_persists_with_window() {
        let msgs = vec![
            StoredMessage {
                role: "assistant".into(),
                content: "stale".into(),
            },
            StoredMessage {
                role: "user".into(),
                content: "hi".into(),
            },
            StoredMessage {
                role: "user".into(),
                content: "there".into(),
            },
            StoredMessage {
                role: "assistant".into(),
                content: "hello".into(),
            },
        ];
        let norm = normalize_alternating_messages(&msgs);
        assert_eq!(norm.len(), 2);
        assert_eq!(norm[0].role, "user");
        assert_eq!(norm[0].content, "hi\n\nthere");
        assert_eq!(norm[1].role, "assistant");

        let dir = std::env::temp_dir().join(format!(
            "madoka-http-sess-{}",
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let many = vec![
            StoredMessage {
                role: "user".into(),
                content: "u1".into(),
            },
            StoredMessage {
                role: "assistant".into(),
                content: "a1".into(),
            },
            StoredMessage {
                role: "user".into(),
                content: "u2".into(),
            },
            StoredMessage {
                role: "assistant".into(),
                content: "a2".into(),
            },
        ];
        save_history(&dir, "test-conv-1", &many, 3);
        let reloaded = load_history(&dir, "test-conv-1");
        assert_eq!(reloaded.len(), 2);
        assert_eq!(reloaded[0].role, "user");
        assert_eq!(reloaded[0].content, "u2");
        let _ = fs::remove_dir_all(&dir);
    }
}
