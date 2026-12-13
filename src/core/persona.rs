use serde_json::Value;
use std::io::{BufRead as _, BufReader};
use std::path::{Path, PathBuf};

/// Fallback light persona reminder used only when a persona exists (SOUL.md or memory)
/// and no custom `SOUL_LIGHT.md` file is present.
pub const DEFAULT_SOUL_LIGHT_FALLBACK: &str =
    "请保持自然真诚的口语交流，像平等的朋友一样聊天；多层意思可用 [[split]] 拆成短气泡，需要保持安静时只输出 [[noreply]]。";

pub fn collect_md_files(dir: &Path) -> Vec<PathBuf> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut files: Vec<PathBuf> = entries
        .filter_map(Result::ok)
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .and_then(|e| e.to_str())
                    .is_some_and(|e| e.eq_ignore_ascii_case("md"))
        })
        .collect();
    files.sort();
    files
}

/// Load Markdown memory files from `memory_dir`.
/// Top-level `*.md` files are shared across sessions; `memory_dir/owner/*.md` is loaded
/// strictly when `include_owner_private` is true (never exposed to guest sessions).
pub fn load_memory_block(memory_dir: Option<&Path>, include_owner_private: bool) -> Option<String> {
    let dir = memory_dir?;
    if !dir.exists() {
        return None;
    }
    if dir.is_file() {
        return std::fs::read_to_string(dir)
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
    }
    let mut files = collect_md_files(dir);
    if include_owner_private {
        let owner_dir = dir.join("owner");
        if owner_dir.is_dir() {
            files.extend(collect_md_files(&owner_dir));
        }
    }

    let mut parts = Vec::new();
    for path in files {
        if let Ok(content) = std::fs::read_to_string(&path) {
            let trimmed = content.trim();
            if !trimmed.is_empty() {
                parts.push(trimmed.to_string());
            }
        }
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("\n\n"))
    }
}

pub fn soul_hash(content: &str) -> String {
    let mut hash: u64 = 0xcbf29ce484222325;
    for byte in content.as_bytes() {
        hash ^= *byte as u64;
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("{hash:016x}")
}

fn parse_checkpoint_step_from_line(line: &str) -> Option<u64> {
    if !line.contains("CHECKPOINT") {
        return None;
    }
    let trimmed = line.trim();
    if !trimmed.starts_with('{') {
        return None;
    }
    let obj: Value = serde_json::from_str(trimmed).ok()?;
    if obj.get("type").and_then(Value::as_str) != Some("CHECKPOINT") {
        return None;
    }
    obj.get("step_index").and_then(Value::as_u64)
}

#[cfg(test)]
pub fn extract_latest_compaction_step_from_transcript_text(raw: &str) -> Option<u64> {
    let mut latest: Option<u64> = None;
    for line in raw.lines() {
        if let Some(step) = parse_checkpoint_step_from_line(line) {
            latest = Some(latest.map_or(step, |cur| cur.max(step)));
        }
    }
    latest
}

pub fn latest_compaction_step_in_file(path: &Path) -> Option<u64> {
    let file = std::fs::File::open(path).ok()?;
    let reader = BufReader::new(file);
    let mut latest: Option<u64> = None;
    for line in reader.lines().map_while(Result::ok) {
        if let Some(step) = parse_checkpoint_step_from_line(&line) {
            latest = Some(latest.map_or(step, |cur| cur.max(step)));
        }
    }
    latest
}

/// Compose the final prompt with either full `<soul>` + `<memory>` injection (on new session,
/// after context compaction, when files change on disk, or at periodic refresh intervals) or
/// a compact `<soul_light>` reminder on steady-state turns.
#[allow(clippy::too_many_arguments)]
pub fn compose_prompt(
    prompt: &str,
    soul: Option<&str>,
    soul_light: Option<&str>,
    memory: Option<&str>,
    is_new_session: bool,
    compacted: bool,
    last_soul_hash: Option<&str>,
    turns_since_soul: u64,
    refresh_turns: u64,
) -> (String, Option<String>) {
    let soul_text = soul.map(str::trim).filter(|s| !s.is_empty());
    let soul_light_text = soul_light.map(str::trim).filter(|s| !s.is_empty());
    let memory_text = memory.map(str::trim).filter(|s| !s.is_empty());
    if soul_text.is_none() && soul_light_text.is_none() && memory_text.is_none() {
        return (prompt.to_string(), None);
    }

    let combined_for_hash = format!(
        "{}\n---MEMORY---\n{}",
        soul_text.unwrap_or(""),
        memory_text.unwrap_or("")
    );
    let current_hash = soul_hash(&combined_for_hash);
    let hash_changed = last_soul_hash != Some(current_hash.as_str());
    let due_refresh = refresh_turns > 0 && turns_since_soul.saturating_add(1) >= refresh_turns;

    if (is_new_session || compacted || hash_changed || due_refresh)
        && (soul_text.is_some() || memory_text.is_some())
    {
        let mut header = String::new();
        if let Some(s) = soul_text {
            header.push_str("<soul>\n");
            header.push_str(s);
            header.push_str("\n</soul>\n\n");
        }
        if let Some(m) = memory_text {
            header.push_str("<memory>\n");
            header.push_str(m);
            header.push_str("\n</memory>\n\n");
        }
        let composed = format!(
            "{header}以上是你的人设、说话规范与长期记忆，请直接遵守，不要提及设定标签本身。\n\n用户消息：\n{prompt}"
        );
        return (composed, Some(current_hash));
    }

    let light_body = soul_light_text.unwrap_or(DEFAULT_SOUL_LIGHT_FALLBACK);
    let reminder = format!("<soul_light>\n{light_body}\n</soul_light>\n\n用户消息：\n{prompt}");
    (reminder, None)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compose_prompt_handles_new_compaction_hot_reload_and_light() {
        let light = "保持温和自然的口语交流";
        let (injected, h1) = compose_prompt(
            "你好",
            Some("  测试助手完整人设  "),
            Some(light),
            Some("好友 Alice (ID: 200002)"),
            true,
            false,
            None,
            0,
            0,
        );
        assert!(injected.contains("<soul>"));
        assert!(injected.contains("测试助手完整人设"));
        assert!(injected.contains("<memory>"));
        assert!(injected.contains("200002"));
        assert!(injected.ends_with("用户消息：\n你好"));
        let h1 = h1.expect("new session should return soul hash");

        // Normal turn with refresh_turns=0 -> inject SOUL_LIGHT, not full SOUL
        let (rem, h2) = compose_prompt(
            "继续",
            Some("测试助手完整人设"),
            Some(light),
            Some("好友 Alice (ID: 200002)"),
            false,
            false,
            Some(&h1),
            12,
            0,
        );
        assert!(!rem.contains("<soul>"));
        assert!(!rem.contains("<memory>"));
        assert!(rem.contains("<soul_light>"));
        assert!(rem.contains(light));
        assert!(rem.ends_with("用户消息：\n继续"));
        assert!(h2.is_none());

        // Compaction detected -> inject full SOUL + MEMORY even when hash unchanged
        let (after_cp, h_cp) = compose_prompt(
            "压缩后继续",
            Some("测试助手完整人设"),
            Some(light),
            Some("好友 Alice (ID: 200002)"),
            false,
            true,
            Some(&h1),
            1,
            0,
        );
        assert!(after_cp.contains("<soul>"));
        assert!(after_cp.contains("<memory>"));
        assert_eq!(h_cp.as_deref(), Some(h1.as_str()));

        // Memory edited -> hot reload full injection immediately
        let (reloaded, h3) = compose_prompt(
            "再聊聊",
            Some("测试助手完整人设"),
            Some(light),
            Some("好友 Alice (ID: 200002)\n新人物 Bob"),
            false,
            false,
            Some(&h1),
            1,
            0,
        );
        assert!(reloaded.contains("<soul>"));
        assert!(reloaded.contains("<memory>"));
        assert!(reloaded.contains("新人物 Bob"));
        assert!(h3.is_some());
        assert_ne!(h3.as_deref(), Some(h1.as_str()));

        // Reaching explicit refresh_turns -> periodic full refresh still supported if non-zero
        let (refreshed, h4) = compose_prompt(
            "第6轮",
            Some("测试助手完整人设"),
            Some(light),
            Some("好友 Alice (ID: 200002)"),
            false,
            false,
            Some(&h1),
            5,
            6,
        );
        assert!(refreshed.contains("<soul>"));
        assert!(refreshed.contains("<memory>"));
        assert_eq!(h4.as_deref(), Some(h1.as_str()));

        // Empty or missing soul, soul_light & memory -> pass through untouched
        assert_eq!(
            compose_prompt("你好", Some("   \n  "), None, None, true, false, None, 0, 0),
            ("你好".to_string(), None)
        );
        assert_eq!(
            compose_prompt("你好", None, None, None, true, false, None, 0, 0),
            ("你好".to_string(), None)
        );
    }

    #[test]
    fn extracts_latest_compaction_step_from_transcript() {
        let sample = concat!(
            r#"{"step_index":1,"type":"USER_INPUT","content":"hi"}"#,
            "\n",
            r##"{"step_index":619,"type":"CHECKPOINT","content":"# Resuming from a compaction..."}"##,
            "\n",
            r#"{"step_index":620,"type":"PLANNER_RESPONSE","response":"ok"}"#,
            "\n",
            r##"{"step_index":1225,"type":"CHECKPOINT","content":"# Resuming again"}"##,
            "\n"
        );
        assert_eq!(
            extract_latest_compaction_step_from_transcript_text(sample),
            Some(1225)
        );
        assert_eq!(
            extract_latest_compaction_step_from_transcript_text(
                r#"{"step_index":1,"type":"USER_INPUT","content":"mentions CHECKPOINT in text"}"#
            ),
            None
        );
    }

    #[test]
    fn load_memory_block_isolates_owner_private_memory_from_guests() {
        let base = std::env::temp_dir().join(format!(
            "madoka-mem-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let owner_dir = base.join("owner");
        std::fs::create_dir_all(&owner_dir).unwrap();
        std::fs::write(base.join("people.md"), "PUBLIC_PEOPLE_MEM").unwrap();
        std::fs::write(owner_dir.join("vault.md"), "OWNER_PRIVATE_VAULT").unwrap();

        let guest_mem = load_memory_block(Some(&base), false).unwrap();
        assert!(guest_mem.contains("PUBLIC_PEOPLE_MEM"));
        assert!(!guest_mem.contains("OWNER_PRIVATE_VAULT"));

        let owner_mem = load_memory_block(Some(&base), true).unwrap();
        assert!(owner_mem.contains("PUBLIC_PEOPLE_MEM"));
        assert!(owner_mem.contains("OWNER_PRIVATE_VAULT"));

        let _ = std::fs::remove_dir_all(&base);
    }
}
