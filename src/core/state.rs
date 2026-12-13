use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChatBinding {
    pub active_uuid: Option<String>,
    pub model: Option<String>,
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
}

fn now_ts() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn truncate_preview(s: &str, max_chars: usize) -> String {
    let single_line = s.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut out: String = single_line.chars().take(max_chars).collect();
    if single_line.chars().count() > max_chars {
        out.push_str("...");
    }
    out
}

pub fn chat_scope_key(is_owner: bool, is_group: bool, group_id: Option<i64>, user_id: i64) -> String {
    let role = if is_owner { "owner" } else { "guest" };
    if is_group {
        format!("{role}:group:{}", group_id.unwrap_or(0))
    } else {
        format!("{role}:private:{user_id}")
    }
}

impl StateStore {
    pub fn load(path: PathBuf) -> Self {
        let data = if path.exists() {
            fs::read_to_string(&path)
                .ok()
                .and_then(|s| serde_json::from_str::<PersistedState>(&s).ok())
                .unwrap_or_default()
        } else {
            PersistedState::default()
        };
        Self { path, data }
    }

    fn save(&self) -> Result<(), String> {
        if let Some(parent) = Path::new(&self.path).parent() {
            fs::create_dir_all(parent).map_err(|e| format!("create state dir failed: {e}"))?;
        }
        let json = serde_json::to_string_pretty(&self.data)
            .map_err(|e| format!("serialize state failed: {e}"))?;
        let tmp = self.path.with_extension("json.tmp");
        fs::write(&tmp, json).map_err(|e| format!("write state tmp failed: {e}"))?;
        fs::rename(&tmp, &self.path).map_err(|e| format!("rename state failed: {e}"))?;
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
        let binding = self.data.chats.entry(chat_key.to_string()).or_default();
        binding.model = Some(model);
        self.save()
    }

    pub fn clear_active(&mut self, chat_key: &str) -> Result<(), String> {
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
        self.data
            .sessions
            .iter()
            .find(|s| s.chat_key == chat_key && s.uuid == uid)
            .map(|s| (s.soul_hash.clone(), s.turns_since_soul, s.last_compaction_step))
            .unwrap_or((None, 0, None))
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
        let ts = now_ts();
        let short_id = if let Some(entry) = self
            .data
            .sessions
            .iter_mut()
            .find(|s| s.chat_key == chat_key && s.uuid == uuid && (is_owner || !s.owner_only))
        {
            entry.updated_at = ts;
            entry.model = model.to_string();
            if let Some(hash) = injected_soul_hash {
                entry.soul_hash = Some(hash.to_string());
                entry.turns_since_soul = 0;
                entry.last_compaction_step = injected_compaction_step;
            } else {
                entry.turns_since_soul = entry.turns_since_soul.saturating_add(1);
            }
            entry.short_id
        } else {
            let sid = self.data.next_short_id.max(1);
            self.data.next_short_id = sid + 1;
            self.data.sessions.push(SessionEntry {
                short_id: sid,
                uuid: uuid.to_string(),
                chat_key: chat_key.to_string(),
                owner_only: is_owner,
                model: model.to_string(),
                preview: truncate_preview(prompt_preview, 28),
                updated_at: ts,
                soul_hash: injected_soul_hash.map(str::to_string),
                turns_since_soul: if injected_soul_hash.is_some() { 0 } else { 1 },
                last_compaction_step: if injected_soul_hash.is_some() {
                    injected_compaction_step
                } else {
                    None
                },
            });
            sid
        };

        let binding = self.data.chats.entry(chat_key.to_string()).or_default();
        binding.active_uuid = Some(uuid.to_string());
        self.save()?;
        Ok(short_id)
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
        let ts = now_ts();
        let short_id = if let Some(entry) = self
            .data
            .sessions
            .iter_mut()
            .find(|s| s.chat_key == chat_key && s.uuid == uuid && (is_owner || !s.owner_only))
        {
            entry.updated_at = ts;
            entry.model = model.to_string();
            if let Some(hash) = injected_soul_hash {
                entry.soul_hash = Some(hash.to_string());
                entry.turns_since_soul = 0;
                entry.last_compaction_step = injected_compaction_step;
            } else {
                entry.turns_since_soul = entry.turns_since_soul.saturating_add(1);
            }
            entry.short_id
        } else {
            let sid = self.data.next_short_id.max(1);
            self.data.next_short_id = sid + 1;
            self.data.sessions.push(SessionEntry {
                short_id: sid,
                uuid: uuid.to_string(),
                chat_key: chat_key.to_string(),
                owner_only: is_owner,
                model: model.to_string(),
                preview: truncate_preview(prompt_preview, 28),
                updated_at: ts,
                soul_hash: injected_soul_hash.map(str::to_string),
                turns_since_soul: if injected_soul_hash.is_some() { 0 } else { 1 },
                last_compaction_step: if injected_soul_hash.is_some() {
                    injected_compaction_step
                } else {
                    None
                },
            });
            sid
        };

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
        let maybe_short = target_trimmed.parse::<u64>().ok();
        let found = self
            .data
            .sessions
            .iter()
            .find(|s| {
                if s.chat_key != chat_key || (!is_owner && s.owner_only) {
                    return false;
                }
                if let Some(sid) = maybe_short {
                    s.short_id == sid
                } else {
                    s.uuid == target_trimmed || s.uuid.starts_with(target_trimmed)
                }
            })
            .cloned();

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
    fn owner_and_guest_sessions_are_isolated() {
        let tmp = std::env::temp_dir().join("agy_qq_state_test.json");
        let _ = fs::remove_file(&tmp);
        let mut store = StateStore::load(tmp.clone());

        let owner_key = chat_scope_key(true, true, Some(100), 200001);
        let guest_key = chat_scope_key(false, true, Some(100), 999999);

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
                "群友公开问题",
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
            .clear_active_where(|k, uid| k.starts_with("guest:") && uid.starts_with("bbbbbbbb"))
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
}
