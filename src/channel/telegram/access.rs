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
    use crate::channel::ChannelKind;
    use crate::core::config::{ClaudeApiConfig, OpenAiApiConfig, TelegramConfig};
    use crate::runtime::RuntimeBackend;

    fn sample_cfg() -> AppConfig {
        let state_dir = std::env::temp_dir().join("madoka-tg-access-cfg");
        AppConfig {
            config_path: None,
            channel_backend: ChannelKind::Telegram,
            model_backend: RuntimeBackend::AgyAcp,
            owner_name: "Owner".to_string(),
            madoka_home: state_dir.clone(),
            state_dir: state_dir.clone(),
            scripts_dir: state_dir.clone(),
            stickers_dir: state_dir.clone(),
            life_dir: state_dir.clone(),
            agy_bin: PathBuf::from("/usr/local/bin/agy"),
            owner_cwd: state_dir.clone(),
            guest_cwd: state_dir.clone(),
            guest_home: None,
            guest_skills_source_dir: state_dir.join("skills"),
            guest_allowed_skills: Vec::new(),
            guest_image_gen_cooldown_secs: 600,
            proxy_url: String::new(),
            default_model: None,
            auto_compact_override: None,
            owner_mode: "bypass".to_string(),
            timeout_secs: 0,
            stream_idle_timeout_secs: 60,
            heartbeat_secs: 300,
            state_path: state_dir.join("state.json"),
            soul_path: None,
            soul_light_path: None,
            memory_dir: None,
            soul_refresh_turns: 0,
            debounce_text_ms: 2000,
            debounce_media_ms: 4500,
            debounce_max_ms: 7000,
            debounce_typing_extend_ms: 5500,
            debounce_typing_max_ms: 20000,
            router_enabled: false,
            router_backend: "agy".to_string(),
            router_model: "low".to_string(),
            router_timeout_secs: 20,
            router_api_url: None,
            router_api_key: None,
            side_model: None,
            owner_qq: HashSet::new(),
            full_access_qq: HashSet::new(),
            short_bubble_qq: HashSet::new(),
            banter_groups: HashSet::new(),
            banter_prompt_path: None,
            group_context_groups: HashSet::new(),
            group_context_default_limit: 15,
            group_context_max_chars: 3000,
            group_context_limits: HashMap::new(),
            allowed_groups: HashSet::new(),
            allowed_users: HashSet::new(),
            ignored_users: HashSet::new(),
            group_repos: Vec::new(),
            group_join_schedule_path: state_dir.join("gj.json"),
            group_join_rules: Vec::new(),
            openai: OpenAiApiConfig::default(),
            claude: ClaudeApiConfig::default(),
            telegram: TelegramConfig {
                enabled: true,
                allow_all: false,
                bot_token: String::new(),
                api_base: "https://api.telegram.org".to_string(),
                owner_ids: HashSet::from([1001]),
                full_access_ids: HashSet::new(),
                allowed_users: HashSet::from([2002]),
                allowed_chats: HashSet::from([-1003003]),
                ignored_users: HashSet::new(),
                notify_owner_on_qq: true,
                poll_timeout_secs: 30,
                debounce_ms: 1500,
                streaming: true,
                stream_edit_interval_ms: 700,
            },
        }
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
