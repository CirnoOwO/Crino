use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChatBinding {
    pub active_uuid: Option<String>,
    pub model: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct QqCheckpoint {
    pub input: u64,
    pub rules: u8,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionEntry {
    pub short_id: u64,
    pub uuid: String,
    pub chat_key: String,
    pub owner_only: bool,
    pub model: String,
    pub preview: String,
    pub updated_at: u64,
    #[serde(default)]
    pub soul_hash: Option<String>,
    #[serde(default)]
    pub turns_since_soul: u64,
    #[serde(default)]
    pub last_compaction_step: Option<u64>,
    // Last single inference only. No additional prompt or transcript in the state file.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    qq_checkpoint: Option<QqCheckpoint>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PersistedState {
    next_short_id: u64,
    chats: HashMap<String, ChatBinding>,
    sessions: Vec<SessionEntry>,
}

impl Default for PersistedState {
    fn default() -> Self {
        Self {
            next_short_id: 1,
            chats: HashMap::new(),
            sessions: Vec::new(),
        }
    }
}

pub struct StateStore {
    path: PathBuf,
    data: PersistedState,
    /// O(1) secondary index: `(chat_key, uuid) -> index into data.sessions`
    by_chat_uuid: HashMap<(String, String), usize>,
    /// O(1) secondary index: `short_id -> index into data.sessions`
    by_short_id: HashMap<u64, usize>,
    dir_ensured: bool,
}

fn now_ts() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// Single-pass O(max_chars) preview builder that collapses whitespace without allocating
/// an intermediate copy of arbitrarily large prompts.
fn truncate_preview(s: &str, max_chars: usize) -> String {
    if max_chars == 0 {
        return String::new();
    }
    let mut out = String::with_capacity(max_chars.min(s.len()) + 3);
    let mut count = 0usize;
    let mut in_space = false;
    let mut truncated = false;

    for ch in s.chars() {
        if ch.is_whitespace() {
            if count > 0 {
                in_space = true;
            }
            continue;
        }
        if in_space {
            if count >= max_chars {
                truncated = true;
                break;
            }
            out.push(' ');
            count += 1;
            in_space = false;
        }
        if count >= max_chars {
            truncated = true;
            break;
        }
        out.push(ch);
        count += 1;
    }

    if truncated {
        out.push_str("...");
    }
    out
}

fn strip_channel_prefix(chat_key: &str) -> &str {
    match chat_key.split_once(':') {
        Some((prefix, rest))
            if !matches!(prefix, "owner" | "guest" | "group" | "private") =>
        {
            rest
        }
        _ => chat_key,
    }
}

/// True when `chat_key` identifies a shared group conversation (`group:<id>` or `<ch>:group:<id>`).
pub fn is_shared_group_key(chat_key: &str) -> bool {
    strip_channel_prefix(chat_key).starts_with("group:")
}

/// True when `chat_key` stores conversations in guest/shared storage (`guest:*` or `group:*`,
/// with or without a channel prefix such as `tg:`).
pub fn uses_shared_or_guest_storage(chat_key: &str) -> bool {
    let base = strip_channel_prefix(chat_key);
    base.starts_with("group:") || base.starts_with("guest:")
}

fn migrate_legacy_guest_group_key(chat_key: &str) -> Option<String> {
    if let Some(rest) = chat_key.strip_prefix("guest:group:") {
        return Some(format!("group:{rest}"));
    }
    if let Some((prefix, rest)) = chat_key.split_once(":guest:group:") {
        if !prefix.is_empty() && !matches!(prefix, "owner" | "guest" | "group" | "private") {
            return Some(format!("{prefix}:group:{rest}"));
        }
    }
    None
}

/// Group conversations share one session key (`group:<id>`) across all participants so
/// everyone in the group stays in the same context while tool privileges are enforced
/// per-turn by the invoking user. Private chats remain isolated per user (`owner:private:<id>`
/// vs `guest:private:<id>`).
pub fn chat_scope_key(is_owner: bool, is_group: bool, group_id: Option<i64>, user_id: i64) -> String {
    if is_group {
        format!("group:{}", group_id.unwrap_or(0))
    } else {
        let role = if is_owner { "owner" } else { "guest" };
        format!("{role}:private:{user_id}")
    }
}

/// Channel-prefixed chat scope key (e.g. `tg:owner:private:11`) so multiple IM channels
/// can share the same `StateStore` without colliding on numeric IDs.
pub fn prefixed_chat_scope_key(
    channel_prefix: &str,
    is_owner: bool,
    is_group: bool,
    group_id: Option<i64>,
    user_id: i64,
) -> String {
    let base = chat_scope_key(is_owner, is_group, group_id, user_id);
    if channel_prefix.is_empty() {
        base
    } else {
        format!("{channel_prefix}:{base}")
    }
}

impl StateStore {
    pub fn load(path: PathBuf) -> Self {
        let mut data = if path.exists() {
            fs::read_to_string(&path)
                .ok()
                .and_then(|s| serde_json::from_str::<PersistedState>(&s).ok())
                .unwrap_or_default()
        } else {
            PersistedState::default()
        };

        // Migrate legacy `guest:group:<gid>` (and `<ch>:guest:group:<gid>`) bindings and
        // non-owner-only sessions into shared `group:<gid>` keys. Never migrate legacy
        // `owner:group:<gid>` entries so owner-private transcripts remain strictly isolated.
        let legacy_chat_keys: Vec<(String, String)> = data
            .chats
            .keys()
            .filter_map(|k| migrate_legacy_guest_group_key(k).map(|nk| (k.clone(), nk)))
            .collect();
        for (old_key, new_key) in legacy_chat_keys {
            if let Some(binding) = data.chats.remove(&old_key) {
                data.chats.entry(new_key).or_insert(binding);
            }
        }
        for s in &mut data.sessions {
            if !s.owner_only {
                if let Some(new_key) = migrate_legacy_guest_group_key(&s.chat_key) {
                    s.chat_key = new_key;
                }
            }
        }

        let mut by_chat_uuid = HashMap::with_capacity(data.sessions.len());
        let mut by_short_id = HashMap::with_capacity(data.sessions.len());
        for (idx, s) in data.sessions.iter().enumerate() {
            by_chat_uuid.insert((s.chat_key.clone(), s.uuid.clone()), idx);
            by_short_id.insert(s.short_id, idx);
        }
        Self {
            path,
            data,
            by_chat_uuid,
            by_short_id,
            dir_ensured: false,
        }
    }

    fn save(&mut self) -> Result<(), String> {
        if !self.dir_ensured {
            if let Some(parent) = Path::new(&self.path).parent() {
                if !parent.as_os_str().is_empty() {
                    fs::create_dir_all(parent)
                        .map_err(|e| format!("create state dir failed: {e}"))?;
                }
            }
            self.dir_ensured = true;
        }
        let json = serde_json::to_string_pretty(&self.data)
            .map_err(|e| format!("serialize state failed: {e}"))?;
        let seq = TMP_SEQ.fetch_add(1, Ordering::Relaxed);
        let tmp = self
            .path
            .with_extension(format!("json.{}.{}.tmp", std::process::id(), seq));
        fs::write(&tmp, json).map_err(|e| format!("write state tmp failed: {e}"))?;
        if let Err(e) = fs::rename(&tmp, &self.path) {
            let _ = fs::remove_file(&tmp);
            return Err(format!("rename state failed: {e}"));
        }
        Ok(())
    }

    pub fn active_uuid(&self, chat_key: &str) -> Option<String> {
        self.data
            .chats
            .get(chat_key)
            .and_then(|b| b.active_uuid.clone())
    }

    pub fn model(&self, chat_key: &str) -> Option<String> {
        self.data.chats.get(chat_key).and_then(|b| b.model.clone())
    }

    pub fn set_model(&mut self, chat_key: &str, model: String) -> Result<(), String> {
        if self
            .data
            .chats
            .get(chat_key)
            .and_then(|b| b.model.as_deref())
            == Some(model.as_str())
        {
            return Ok(());
        }
        let binding = self.data.chats.entry(chat_key.to_string()).or_default();
        binding.model = Some(model);
        self.save()
    }

    pub fn clear_active(&mut self, chat_key: &str) -> Result<(), String> {
        if self
            .data
            .chats
            .get(chat_key)
            .is_none_or(|b| b.active_uuid.is_none())
        {
            return Ok(());
        }
        let binding = self.data.chats.entry(chat_key.to_string()).or_default();
        binding.active_uuid = None;
        self.save()
    }

    pub fn clear_active_where<F>(&mut self, mut predicate: F) -> Result<Vec<(String, String)>, String>
    where
        F: FnMut(&str, &str) -> bool,
    {
        let mut cleared = Vec::new();
        for (chat_key, binding) in &mut self.data.chats {
            if let Some(uid) = binding.active_uuid.as_deref() {
                if predicate(chat_key, uid) {
                    cleared.push((chat_key.clone(), uid.to_string()));
                    binding.active_uuid = None;
                }
            }
        }
        if !cleared.is_empty() {
            self.save()?;
        }
        Ok(cleared)
    }

    pub fn soul_state(
        &self,
        chat_key: &str,
        uuid: Option<&str>,
    ) -> (Option<String>, u64, Option<u64>) {
        let Some(uid) = uuid else {
            return (None, 0, None);
        };
        self.by_chat_uuid
            .get(&(chat_key.to_string(), uid.to_string()))
            .and_then(|&idx| self.data.sessions.get(idx))
            .map(|s| (s.soul_hash.clone(), s.turns_since_soul, s.last_compaction_step))
            .unwrap_or((None, 0, None))
    }

    #[allow(clippy::too_many_arguments)]
    fn upsert_turn_entry(
        &mut self,
        chat_key: &str,
        is_owner: bool,
        uuid: &str,
        model: &str,
        prompt_preview: &str,
        injected_soul_hash: Option<&str>,
        injected_compaction_step: Option<u64>,
        qq_checkpoint: Option<QqCheckpoint>,
    ) -> u64 {
        let ts = now_ts();
        let lookup_key = (chat_key.to_string(), uuid.to_string());
        if let Some(&idx) = self.by_chat_uuid.get(&lookup_key) {
            if let Some(entry) = self.data.sessions.get_mut(idx) {
                if is_owner || !entry.owner_only {
                    entry.updated_at = ts;
                    entry.qq_checkpoint = qq_checkpoint;
                    entry.model = model.to_string();
                    if let Some(hash) = injected_soul_hash {
                        entry.soul_hash = Some(hash.to_string());
                        entry.turns_since_soul = 0;
                        entry.last_compaction_step = injected_compaction_step;
                    } else {
                        entry.turns_since_soul = entry.turns_since_soul.saturating_add(1);
                    }
                    return entry.short_id;
                }
            }
        }

        let sid = self.data.next_short_id.max(1);
        self.data.next_short_id = sid + 1;
        let idx = self.data.sessions.len();
        let entry_owner_only = is_owner && !is_shared_group_key(chat_key);
        self.data.sessions.push(SessionEntry {
            short_id: sid,
            uuid: uuid.to_string(),
            chat_key: chat_key.to_string(),
            owner_only: entry_owner_only,
            model: model.to_string(),
            preview: truncate_preview(prompt_preview, 28),
            updated_at: ts,
            qq_checkpoint,
            soul_hash: injected_soul_hash.map(str::to_string),
            turns_since_soul: if injected_soul_hash.is_some() { 0 } else { 1 },
            last_compaction_step: if injected_soul_hash.is_some() {
                injected_compaction_step
            } else {
                None
            },
        });
        self.by_chat_uuid.insert(lookup_key, idx);
        self.by_short_id.insert(sid, idx);
        sid
    }

    pub(crate) fn qq_window(&self, key: &str, uuid: &str) -> Option<(Option<QqCheckpoint>, u64)> {
        let &idx = self.by_chat_uuid.get(&(key.to_owned(), uuid.to_owned()))?;
        let row = self.data.sessions.get(idx)?;
        Some((row.qq_checkpoint, row.updated_at))
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn record_measured_turn(
        &mut self,
        chat_key: &str,
        is_owner: bool,
        uuid: &str,
        model: &str,
        prompt_preview: &str,
        injected_soul_hash: Option<&str>,
        injected_compaction_step: Option<u64>,
        checkpoint: Option<QqCheckpoint>,
    ) -> Result<u64, String> {
        let short_id = self.upsert_turn_entry(
            chat_key,
            is_owner,
            uuid,
            model,
            prompt_preview,
            injected_soul_hash,
            injected_compaction_step,
            checkpoint,
        );
        let binding = self.data.chats.entry(chat_key.to_string()).or_default();
        binding.active_uuid = Some(uuid.to_string());
        self.save()?;
        Ok(short_id)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn record_turn(
        &mut self,
        chat_key: &str,
        is_owner: bool,
        uuid: &str,
        model: &str,
        prompt_preview: &str,
        injected_soul_hash: Option<&str>,
        injected_compaction_step: Option<u64>,
    ) -> Result<u64, String> {
        self.record_measured_turn(chat_key, is_owner, uuid, model, prompt_preview,
            injected_soul_hash, injected_compaction_step, None)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn record_background_turn(
        &mut self,
        chat_key: &str,
        is_owner: bool,
        uuid: &str,
        model: &str,
        prompt_preview: &str,
        injected_soul_hash: Option<&str>,
        injected_compaction_step: Option<u64>,
    ) -> Result<u64, String> {
        let short_id = self.upsert_turn_entry(
            chat_key,
            is_owner,
            uuid,
            model,
            prompt_preview,
            injected_soul_hash,
            injected_compaction_step,
            None,
        );
        self.save()?;
        Ok(short_id)
    }

    pub fn list_for_chat(&self, chat_key: &str, is_owner: bool, limit: usize) -> Vec<SessionEntry> {
        let mut items: Vec<SessionEntry> = self
            .data
            .sessions
            .iter()
            .filter(|s| s.chat_key == chat_key && (is_owner || !s.owner_only))
            .cloned()
            .collect();
        items.sort_by(|a, b| b.updated_at.cmp(&a.updated_at).then(b.short_id.cmp(&a.short_id)));
        items.truncate(limit);
        items
    }

    pub fn switch_for_chat(
        &mut self,
        chat_key: &str,
        is_owner: bool,
        target: &str,
    ) -> Result<Option<SessionEntry>, String> {
        let target_trimmed = target.trim();
        let found = if let Ok(sid) = target_trimmed.parse::<u64>() {
            // O(1) short_id lookup
            self.by_short_id
                .get(&sid)
                .and_then(|&idx| self.data.sessions.get(idx))
                .filter(|s| s.chat_key == chat_key && (is_owner || !s.owner_only))
                .cloned()
        } else if let Some(&idx) = self
            .by_chat_uuid
            .get(&(chat_key.to_string(), target_trimmed.to_string()))
        {
            // O(1) exact UUID lookup
            self.data
                .sessions
                .get(idx)
                .filter(|s| is_owner || !s.owner_only)
                .cloned()
        } else {
            // Prefix fallback
            self.data
                .sessions
                .iter()
                .find(|s| {
                    s.chat_key == chat_key
                        && (is_owner || !s.owner_only)
                        && s.uuid.starts_with(target_trimmed)
                })
                .cloned()
        };

        if let Some(ref entry) = found {
            let binding = self.data.chats.entry(chat_key.to_string()).or_default();
            binding.active_uuid = Some(entry.uuid.clone());
            self.save()?;
        }
        Ok(found)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn truncate_preview_handles_whitespace_and_utf8_in_single_pass() {
        assert_eq!(truncate_preview("  hello   \n\t world  ", 20), "hello world");
        assert_eq!(truncate_preview("你好   世界\n测试更多文字", 5), "你好 世界...");
        assert_eq!(truncate_preview("   ", 10), "");
    }

    #[test]
    fn input_meter_after_restart() {
        let file = std::env::temp_dir().join(format!("qq-window-{}.json", std::process::id()));
        let _ = fs::remove_file(&file);
        let mut store = StateStore::load(file.clone());
        store.record_turn("a", false, "old", "m", "short", None, None).unwrap();
        let info = QqCheckpoint { input: 60_000, rules: 4 };
        store.record_measured_turn("a", false, "new", "m", "short", None, None, Some(info)).unwrap();
        let raw = fs::read_to_string(&file).unwrap();
        assert_eq!(raw.matches("qq_checkpoint").count(), 1);
        let mut store = StateStore::load(file.clone());
        assert_eq!(store.qq_window("a", "new").unwrap().0, Some(info));
        assert_eq!(store.qq_window("a", "old").unwrap().0, None);
        assert_eq!(store.qq_window("b", "new"), None);
        store.record_turn("a", false, "new", "m", "short", None, None).unwrap();
        assert_eq!(store.qq_window("a", "new").unwrap().0, None);
        let _ = fs::remove_file(file);
    }

    #[test]
    fn owner_and_guest_private_sessions_are_isolated() {
        let tmp = std::env::temp_dir().join("agy_qq_state_test.json");
        let _ = fs::remove_file(&tmp);
        let mut store = StateStore::load(tmp.clone());

        let owner_key = chat_scope_key(true, false, None, 11);
        let guest_key = chat_scope_key(false, false, None, 19);
        assert_eq!(owner_key, "owner:private:11");
        assert_eq!(guest_key, "guest:private:19");
        assert!(!uses_shared_or_guest_storage(&owner_key));
        assert!(uses_shared_or_guest_storage(&guest_key));

        let sid1 = store
            .record_turn(
                &owner_key,
                true,
                "aaaaaaaa-1111-2222-3333-444444444444",
                "pro",
                "主人私有任务",
                Some("hash-a"),
                Some(0),
            )
            .unwrap();
        let sid2 = store
            .record_turn(
                &guest_key,
                false,
                "bbbbbbbb-1111-2222-3333-444444444444",
                "flash",
                "访客私聊问题",
                Some("hash-a"),
                Some(0),
            )
            .unwrap();

        assert_eq!(
            store.soul_state(&owner_key, Some("aaaaaaaa-1111-2222-3333-444444444444")),
            (Some("hash-a".to_string()), 0, Some(0))
        );
        // Light turn preserves last_compaction_step
        store
            .record_turn(
                &owner_key,
                true,
                "aaaaaaaa-1111-2222-3333-444444444444",
                "pro",
                "继续",
                None,
                None,
            )
            .unwrap();
        assert_eq!(
            store.soul_state(&owner_key, Some("aaaaaaaa-1111-2222-3333-444444444444")),
            (Some("hash-a".to_string()), 1, Some(0))
        );
        // Post-compaction full soul injection updates last_compaction_step and resets turns
        store
            .record_turn(
                &owner_key,
                true,
                "aaaaaaaa-1111-2222-3333-444444444444",
                "pro",
                "压缩后继续",
                Some("hash-a"),
                Some(619),
            )
            .unwrap();
        assert_eq!(
            store.soul_state(&owner_key, Some("aaaaaaaa-1111-2222-3333-444444444444")),
            (Some("hash-a".to_string()), 0, Some(619))
        );

        assert_eq!(sid1, 1);
        assert_eq!(sid2, 2);

        assert_eq!(store.list_for_chat(&guest_key, false, 10).len(), 1);
        assert!(store.switch_for_chat(&guest_key, false, "1").unwrap().is_none());
        assert!(store
            .switch_for_chat(&guest_key, false, "aaaaaaaa")
            .unwrap()
            .is_none());

        store.clear_active(&owner_key).unwrap();
        assert_eq!(store.active_uuid(&owner_key), None);
        let switched = store.switch_for_chat(&owner_key, true, "1").unwrap().unwrap();
        assert_eq!(switched.uuid, "aaaaaaaa-1111-2222-3333-444444444444");
        assert_eq!(
            store.active_uuid(&owner_key).as_deref(),
            Some("aaaaaaaa-1111-2222-3333-444444444444")
        );

        let cleared = store
            .clear_active_where(|k, uid| {
                uses_shared_or_guest_storage(k) && uid.starts_with("bbbbbbbb")
            })
            .unwrap();
        assert_eq!(
            cleared,
            vec![(
                guest_key.clone(),
                "bbbbbbbb-1111-2222-3333-444444444444".to_string()
            )]
        );
        assert_eq!(store.active_uuid(&guest_key), None);
        assert_eq!(
            store.active_uuid(&owner_key).as_deref(),
            Some("aaaaaaaa-1111-2222-3333-444444444444")
        );

        let _ = fs::remove_file(&tmp);
    }

    #[test]
    fn group_sessions_are_shared_and_migrate_legacy_guest_group_keys_only() {
        let tmp = std::env::temp_dir().join("agy_qq_state_shared_group_test.json");
        let _ = fs::remove_file(&tmp);

        let owner_group = chat_scope_key(true, true, Some(40), 11);
        let guest_group = chat_scope_key(false, true, Some(40), 19);
        assert_eq!(owner_group, "group:40");
        assert_eq!(guest_group, "group:40");
        assert!(is_shared_group_key(&owner_group));
        assert!(uses_shared_or_guest_storage(&owner_group));
        assert_eq!(
            prefixed_chat_scope_key("tg", true, true, Some(-55), 12),
            "tg:group:-55"
        );
        assert!(is_shared_group_key("tg:group:-55"));
        assert!(uses_shared_or_guest_storage("tg:group:-55"));

        // Seed a legacy state file containing both `guest:group:40` and `owner:group:40`.
        let legacy = serde_json::json!({
            "next_short_id": 3,
            "chats": {
                "guest:group:40": { "active_uuid": "guest-uuid-40", "model": "flash" },
                "owner:group:40": { "active_uuid": "owner-legacy-40", "model": "pro" },
                "tg:guest:group:-55": { "active_uuid": "tg-guest-uuid", "model": null }
            },
            "sessions": [
                {
                    "short_id": 1,
                    "uuid": "guest-uuid-40",
                    "chat_key": "guest:group:40",
                    "owner_only": false,
                    "model": "flash",
                    "preview": "群友旧聊",
                    "updated_at": 100
                },
                {
                    "short_id": 2,
                    "uuid": "owner-legacy-40",
                    "chat_key": "owner:group:40",
                    "owner_only": true,
                    "model": "pro",
                    "preview": "旧owner隔离群聊",
                    "updated_at": 200
                }
            ]
        });
        fs::write(&tmp, serde_json::to_string_pretty(&legacy).unwrap()).unwrap();

        let mut store = StateStore::load(tmp.clone());
        // Legacy guest group migrated; legacy owner group NOT exposed to shared group.
        assert_eq!(store.active_uuid("group:40").as_deref(), Some("guest-uuid-40"));
        assert_eq!(store.model("group:40").as_deref(), Some("flash"));
        assert_eq!(store.active_uuid("tg:group:-55").as_deref(), Some("tg-guest-uuid"));
        assert_eq!(store.list_for_chat("group:40", false, 10).len(), 1);
        assert_eq!(store.list_for_chat("group:40", true, 10).len(), 1);

        // Owner starting a new turn in shared group creates a shared (owner_only=false) session
        // that guests can continue and see in `/a ls`.
        store.clear_active("group:40").unwrap();
        let sid_owner = store
            .record_turn(
                "group:40",
                true,
                "shared-new-uuid",
                "pro",
                "管理员开的新群会话",
                Some("h1"),
                Some(0),
            )
            .unwrap();
        let sid_guest = store
            .record_turn(
                "group:40",
                false,
                "shared-new-uuid",
                "pro",
                "群友接着聊",
                None,
                None,
            )
            .unwrap();
        assert_eq!(sid_owner, sid_guest);
        assert_eq!(store.list_for_chat("group:40", false, 10).len(), 2);

        let _ = fs::remove_file(&tmp);
    }
}
