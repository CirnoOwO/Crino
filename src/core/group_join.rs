use crate::core::config::GroupJoinAction;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_SCHEDULED_AGE_SECS: u64 = 7 * 24 * 3600;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ScheduledGroupJoin {
    pub flag: String,
    pub sub_type: String,
    pub group_id: i64,
    pub user_id: i64,
    pub rule_name: String,
    pub action: GroupJoinAction,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub notify_owners: bool,
    #[serde(default)]
    pub comment: String,
    pub created_at: u64,
    pub execute_at: u64,
}

pub fn now_unix_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

pub struct GroupJoinQueue {
    path: PathBuf,
    items: Vec<ScheduledGroupJoin>,
    scheduled_flags: HashSet<String>,
    seen_flags: HashSet<String>,
    dir_ensured: bool,
}

impl GroupJoinQueue {
    pub fn load(path: PathBuf) -> Self {
        let items: Vec<ScheduledGroupJoin> = fs::read_to_string(&path)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default();
        let scheduled_flags: HashSet<String> = items.iter().map(|i| i.flag.clone()).collect();
        let seen_flags = scheduled_flags.clone();
        Self {
            path,
            items,
            scheduled_flags,
            seen_flags,
            dir_ensured: false,
        }
    }

    pub fn mark_seen(&mut self, flag: &str) -> bool {
        if flag.is_empty() {
            return false;
        }
        if self.seen_flags.len() > 2000 {
            self.seen_flags = self.scheduled_flags.clone();
        }
        self.seen_flags.insert(flag.to_string())
    }

    pub fn is_seen(&self, flag: &str) -> bool {
        self.seen_flags.contains(flag)
    }

    pub fn enqueue(&mut self, item: ScheduledGroupJoin) -> Result<bool, String> {
        if item.flag.is_empty() || !self.scheduled_flags.insert(item.flag.clone()) {
            return Ok(false);
        }
        self.seen_flags.insert(item.flag.clone());
        self.items.push(item);
        self.save()?;
        Ok(true)
    }

    pub fn due_items(&self, now: u64) -> Vec<ScheduledGroupJoin> {
        self.items
            .iter()
            .filter(|i| i.execute_at <= now)
            .cloned()
            .collect()
    }

    pub fn remove_flag(&mut self, flag: &str) -> Result<bool, String> {
        if !self.scheduled_flags.remove(flag) {
            return Ok(false);
        }
        self.items.retain(|i| i.flag != flag);
        self.save()?;
        Ok(true)
    }

    pub fn prune_expired(&mut self, now: u64) -> Result<usize, String> {
        let before = self.items.len();
        self.items.retain(|i| {
            let keep = now.saturating_sub(i.created_at) <= MAX_SCHEDULED_AGE_SECS;
            if !keep {
                self.scheduled_flags.remove(&i.flag);
            }
            keep
        });
        let removed = before - self.items.len();
        if removed > 0 {
            self.save()?;
        }
        Ok(removed)
    }

    fn save(&mut self) -> Result<(), String> {
        if !self.dir_ensured {
            if let Some(parent) = self.path.parent() {
                if !parent.as_os_str().is_empty() {
                    fs::create_dir_all(parent)
                        .map_err(|e| format!("failed to create dir {}: {e}", parent.display()))?;
                }
            }
            self.dir_ensured = true;
        }
        write_json_atomic(&self.path, &self.items)
    }
}

fn write_json_atomic<T: Serialize>(path: &Path, data: &T) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("failed to create dir {}: {e}", parent.display()))?;
    }
    let tmp = path.with_extension("json.tmp");
    let body = serde_json::to_string_pretty(data)
        .map_err(|e| format!("failed to serialize scheduled group joins: {e}"))?;
    fs::write(&tmp, body).map_err(|e| format!("failed to write {}: {e}", tmp.display()))?;
    fs::rename(&tmp, path)
        .map_err(|e| format!("failed to rename {} -> {}: {e}", tmp.display(), path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_queue_path(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("madoka-test-group-join-{label}-{nanos}.json"))
    }

    #[test]
    fn queue_persists_deduplicates_and_filters_due() {
        let path = temp_queue_path("persist");
        let mut q = GroupJoinQueue::load(path.clone());

        let item1 = ScheduledGroupJoin {
            flag: "slreq:1:100".to_string(),
            sub_type: "add".to_string(),
            group_id: 100001,
            user_id: 12345,
            rule_name: "1群满员".to_string(),
            action: GroupJoinAction::Reject,
            reason: "已满 请加2群".to_string(),
            notify_owners: false,
            comment: "答案：test".to_string(),
            created_at: 1000,
            execute_at: 1600,
        };

        assert!(q.enqueue(item1.clone()).unwrap());
        assert!(!q.enqueue(item1.clone()).unwrap());
        assert!(q.due_items(1599).is_empty());
        assert_eq!(q.due_items(1600).len(), 1);

        // Reload simulates process restart / reincarnation
        let mut q2 = GroupJoinQueue::load(path.clone());
        assert!(q2.is_seen("slreq:1:100"));
        assert_eq!(q2.due_items(1600), vec![item1]);
        assert!(q2.remove_flag("slreq:1:100").unwrap());
        assert!(q2.due_items(2000).is_empty());

        let _ = fs::remove_file(&path);
    }
}
