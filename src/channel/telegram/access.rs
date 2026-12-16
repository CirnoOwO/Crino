//! Default-deny Telegram whitelist & owner-approval persistence store.
//!
//! Stores approved/denied users & group chats plus pending approval requests in
//! `<state_dir>/telegram_access.json`. Automatically reloads on external edits
//! (such as approvals issued via `scripts/channels/telegram/tg_access.py` from QQ)
//! using a lightweight `(len, mtime)` stat stamp.

use crate::core::config::AppConfig;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static TEMP_SEQ: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AccessVerdict {
    Allowed,
    Denied,
    NeedsApproval,
}

#[derive(Debug, Clone)]
pub enum RecordOutcome {
    NewlyPending(PendingAccessRequest),
    AlreadyPending,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingAccessRequest {
    pub target_id: i64,
    pub is_group: bool,
    pub chat_id: i64,
    pub chat_title: Option<String>,
    pub sender_id: i64,
    pub sender_name: String,
    pub sender_username: Option<String>,
    pub first_message: String,
    pub requested_at_unix: u64,
    pub last_seen_unix: u64,
    pub attempt_count: u32,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct TelegramAccessData {
    #[serde(default)]
    pub approved_users: HashSet<i64>,
    #[serde(default)]
    pub approved_chats: HashSet<i64>,
    #[serde(default)]
    pub denied_users: HashSet<i64>,
    #[serde(default)]
    pub denied_chats: HashSet<i64>,
    #[serde(default)]
    pub pending: HashMap<i64, PendingAccessRequest>,
}

pub struct TelegramAccessStore {
    path: PathBuf,
    data: TelegramAccessData,
    last_stamp: Option<(u64, Option<SystemTime>)>,
    dir_ensured: bool,
}

fn now_unix() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

fn file_stamp(path: &PathBuf) -> Option<(u64, Option<SystemTime>)> {
    let meta = fs::metadata(path).ok()?;
    Some((meta.len(), meta.modified().ok()))
}

fn truncate_chars(raw: &str, max_chars: usize) -> String {
    let mut out = String::new();
    let mut count = 0usize;
    let mut last_space = true;
    for ch in raw.chars() {
        if ch.is_whitespace() {
            if !last_space {
                out.push(' ');
                count += 1;
                last_space = true;
            }
        } else {
            out.push(ch);
            count += 1;
            last_space = false;
        }
        if count >= max_chars {
            out.push_str("...");
            break;
        }
    }
    out.trim().to_string()
}

impl TelegramAccessStore {
    pub fn load(path: PathBuf) -> Self {
        let stamp = file_stamp(&path);
        let data = fs::read_to_string(&path)
            .ok()
            .and_then(|s| serde_json::from_str::<TelegramAccessData>(&s).ok())
            .unwrap_or_default();
        Self {
            path,
            data,
            last_stamp: stamp,
            dir_ensured: false,
        }
    }

    /// Hot-reloads the JSON store if it was modified externally (e.g. via CLI from QQ).
    pub fn reload_if_changed(&mut self) {
        let current = file_stamp(&self.path);
        if current == self.last_stamp {
            return;
        }
        if let Ok(raw) = fs::read_to_string(&self.path) {
            if let Ok(parsed) = serde_json::from_str::<TelegramAccessData>(&raw) {
                self.data = parsed;
            }
        } else if current.is_none() {
            self.data = TelegramAccessData::default();
        }
        self.last_stamp = current;
    }

    fn save(&mut self) -> Result<(), String> {
        if !self.dir_ensured {
            if let Some(parent) = self.path.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("create telegram_access dir failed: {e}"))?;
            }
            self.dir_ensured = true;
        }
        let body = serde_json::to_string_pretty(&self.data)
            .map_err(|e| format!("serialize telegram_access failed: {e}"))?;
        let seq = TEMP_SEQ.fetch_add(1, Ordering::Relaxed);
        let tmp = self
            .path
            .with_extension(format!("json.tmp.{}.{}", std::process::id(), seq));
        fs::write(&tmp, body).map_err(|e| format!("write telegram_access tmp failed: {e}"))?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
        }
        fs::rename(&tmp, &self.path).map_err(|e| format!("rename telegram_access failed: {e}"))?;
        self.last_stamp = file_stamp(&self.path);
        Ok(())
    }

    pub fn check_access(
        &mut self,
        cfg: &AppConfig,
        is_group: bool,
        chat_id: i64,
        user_id: i64,
    ) -> AccessVerdict {
        self.reload_if_changed();
        if cfg.is_tg_static_allowed(is_group, chat_id, user_id) {
            return AccessVerdict::Allowed;
        }
        if is_group {
            if self.data.approved_chats.contains(&chat_id) {
                return AccessVerdict::Allowed;
            }
            if self.data.denied_chats.contains(&chat_id) {
                return AccessVerdict::Denied;
            }
        } else {
            if self.data.approved_users.contains(&user_id)
                || self.data.approved_chats.contains(&chat_id)
            {
                return AccessVerdict::Allowed;
            }
            if self.data.denied_users.contains(&user_id) {
                return AccessVerdict::Denied;
            }
        }
        AccessVerdict::NeedsApproval
    }

    #[allow(clippy::too_many_arguments)]
    pub fn record_pending(
        &mut self,
        is_group: bool,
        chat_id: i64,
        chat_title: Option<String>,
        sender_id: i64,
        sender_name: String,
        sender_username: Option<String>,
        message_preview: &str,
    ) -> RecordOutcome {
        self.reload_if_changed();
        let target_id = if is_group { chat_id } else { sender_id };
        let now = now_unix();
        if let Some(existing) = self.data.pending.get_mut(&target_id) {
            existing.last_seen_unix = now;
            existing.attempt_count = existing.attempt_count.saturating_add(1);
            let _ = self.save();
            return RecordOutcome::AlreadyPending;
        }

        let req = PendingAccessRequest {
            target_id,
            is_group,
            chat_id,
            chat_title,
            sender_id,
            sender_name,
            sender_username,
            first_message: truncate_chars(message_preview, 120),
            requested_at_unix: now,
            last_seen_unix: now,
            attempt_count: 1,
        };
        self.data.pending.insert(target_id, req.clone());
        let _ = self.save();
        RecordOutcome::NewlyPending(req)
    }

    /// Approves a user ID (> 0) or group/supergroup chat ID (< 0).
    pub fn approve(&mut self, target_id: i64) -> Result<(bool, Option<PendingAccessRequest>), String> {
        self.reload_if_changed();
        let prev = self.data.pending.remove(&target_id);
        let is_group = prev.as_ref().map(|p| p.is_group).unwrap_or(target_id < 0);
        if is_group {
            self.data.denied_chats.remove(&target_id);
            self.data.approved_chats.insert(target_id);
        } else {
            self.data.denied_users.remove(&target_id);
            self.data.approved_users.insert(target_id);
        }
        self.save()?;
        Ok((is_group, prev))
    }

    pub fn deny(&mut self, target_id: i64) -> Result<(bool, Option<PendingAccessRequest>), String> {
        self.reload_if_changed();
        let prev = self.data.pending.remove(&target_id);
        let is_group = prev.as_ref().map(|p| p.is_group).unwrap_or(target_id < 0);
        if is_group {
            self.data.approved_chats.remove(&target_id);
            self.data.denied_chats.insert(target_id);
        } else {
            self.data.approved_users.remove(&target_id);
            self.data.denied_users.insert(target_id);
        }
        self.save()?;
        Ok((is_group, prev))
    }

    pub fn revoke(&mut self, target_id: i64) -> Result<bool, String> {
        self.reload_if_changed();
        let mut changed = false;
        changed |= self.data.approved_users.remove(&target_id);
        changed |= self.data.approved_chats.remove(&target_id);
        changed |= self.data.denied_users.remove(&target_id);
        changed |= self.data.denied_chats.remove(&target_id);
        changed |= self.data.pending.remove(&target_id).is_some();
        if changed {
            self.save()?;
        }
        Ok(changed)
    }

    pub fn list_pending(&mut self) -> Vec<PendingAccessRequest> {
        self.reload_if_changed();
        let mut list: Vec<PendingAccessRequest> = self.data.pending.values().cloned().collect();
        list.sort_by_key(|r| r.requested_at_unix);
        list
    }

    pub fn snapshot(&mut self) -> TelegramAccessData {
        self.reload_if_changed();
        self.data.clone()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample_cfg() -> AppConfig {
        let mut cfg = crate::core::config::test_app_config();
        cfg.channel_backend = crate::channel::ChannelKind::Telegram;
        cfg.telegram.enabled = true;
        cfg.telegram.owner_ids.insert(1001);
        cfg.telegram.allowed_users.insert(2002);
        cfg.telegram.allowed_chats.insert(-1003003);
        cfg
    }

    #[test]
    fn default_deny_and_dynamic_approval_lifecycle_work() {
        let tmp_dir = std::env::temp_dir().join(format!(
            "madoka-tg-access-test-{}-{}",
            std::process::id(),
            now_unix()
        ));
        let path = tmp_dir.join("telegram_access.json");
        let cfg = sample_cfg();
        let mut store = TelegramAccessStore::load(path.clone());

        // Static owner, static user, static group are allowed.
        assert_eq!(store.check_access(&cfg, false, 1001, 1001), AccessVerdict::Allowed);
        assert_eq!(store.check_access(&cfg, false, 2002, 2002), AccessVerdict::Allowed);
        assert_eq!(store.check_access(&cfg, true, -1003003, 9999), AccessVerdict::Allowed);

        // Stranger DM & unapproved group are default-denied -> NeedsApproval.
        assert_eq!(store.check_access(&cfg, false, 7777, 7777), AccessVerdict::NeedsApproval);
        assert_eq!(store.check_access(&cfg, true, -1008888, 7777), AccessVerdict::NeedsApproval);

        // First pending request returns NewlyPending; second returns AlreadyPending.
        let r1 = store.record_pending(
            false,
            7777,
            None,
            7777,
            "Alice".to_string(),
            Some("alice".to_string()),
            "hi there",
        );
        assert!(matches!(r1, RecordOutcome::NewlyPending(_)));
        let r2 = store.record_pending(
            false,
            7777,
            None,
            7777,
            "Alice".to_string(),
            Some("alice".to_string()),
            "hi again",
        );
        assert!(matches!(r2, RecordOutcome::AlreadyPending));

        // Approve user -> immediately allowed and removed from pending.
        let (is_group, prev) = store.approve(7777).expect("approve");
        assert!(!is_group);
        assert!(prev.is_some());
        assert_eq!(store.check_access(&cfg, false, 7777, 7777), AccessVerdict::Allowed);
        assert!(store.list_pending().is_empty());

        // External file edit hot-reloads on next check_access.
        let mut external = TelegramAccessStore::load(path.clone());
        external.deny(7777).expect("deny externally");
        assert_eq!(store.check_access(&cfg, false, 7777, 7777), AccessVerdict::Denied);

        // Revoke restores NeedsApproval.
        assert!(store.revoke(7777).expect("revoke"));
        assert_eq!(store.check_access(&cfg, false, 7777, 7777), AccessVerdict::NeedsApproval);

        let _ = fs::remove_dir_all(&tmp_dir);
    }
}
