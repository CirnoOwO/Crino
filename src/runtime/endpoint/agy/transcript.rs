use crate::core::persona::latest_compaction_step_in_file;
use crate::runtime::common::truncate_diag as truncate_chars;
use serde_json::Value;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

const TRANSCRIPT_TAIL_BYTES: u64 = 65_536;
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
                !t.is_empty() && !t.starts_with("[阶段进度汇报：") && !t.starts_with("[风格提醒：")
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

pub fn parse_transcript_lines(
    raw_text: &str,
    max_items: usize,
    max_chars: usize,
) -> Option<String> {
    if max_items == 0 || max_chars == 0 {
        return None;
    }
    let mut remaining = max_chars;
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
            let cost = entry.chars().count() + usize::from(!items.is_empty());
            if cost > remaining {
                if items.is_empty() {
                    items.push(entry.chars().take(remaining).collect());
                }
                break;
            }
            remaining -= cost;
            items.push(entry);
            if items.len() >= max_items || remaining == 0 {
                break;
            }
        }
    }
    items.reverse();
    (!items.is_empty()).then(|| items.join("\n"))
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
    let (text, _) = read_file_tail_utf8(&path, TRANSCRIPT_TAIL_BYTES)?;
    parse_transcript_lines(&text, max_items, max_chars)
}
pub(super) fn latest_compaction_step(
    conversation_id: &str,
    is_owner: bool,
    guest_home: Option<&Path>,
) -> Option<u64> {
    let path = transcript_path_for_conversation(conversation_id, is_owner, guest_home)?;
    latest_compaction_step_in_file(&path)
}

fn is_pure_noreply_text(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower == "[[noreply]]" {
        return true;
    }
    if lower.contains("[[noreply]]") {
        let stripped = lower.replace("[[noreply]]", "");
        return stripped
            .chars()
            .all(|c| c.is_whitespace() || matches!(c, '。' | '.' | '!' | '！' | '`' | '"' | '\''));
    }
    false
}

fn read_file_tail_utf8(path: &Path, max_bytes: u64) -> Option<(String, bool)> {
    let mut file = std::fs::File::open(path).ok()?;
    let len = file.metadata().ok()?.len();
    let start = len.saturating_sub(max_bytes);
    file.seek(SeekFrom::Start(start.saturating_sub(1))).ok()?;
    let mut buf = Vec::with_capacity((len - start) as usize + 1);
    file.read_to_end(&mut buf).ok()?;
    let offset = if start > 0 {
        buf.iter()
            .position(|&b| b == b'\n')
            .map_or(buf.len(), |pos| pos + 1)
    } else {
        0
    };
    Some((
        String::from_utf8_lossy(&buf[offset..]).into_owned(),
        start > 0,
    ))
}

/// Extract only the true user-facing final assistant response after the last `USER_INPUT`
/// in `transcript_full.jsonl`:
/// - Drops intermediate `PLANNER_RESPONSE` narration emitted alongside `tool_calls`.
/// - Drops intermediate reactive-wait `PLANNER_RESPONSE` yields emitted before background
///   `SYSTEM_MESSAGE` wakeups or subsequent tool executions (`GENERIC` / `tool_calls`).
/// - Preserves the final real reply if a late post-reply `SYSTEM_MESSAGE` produces `[[noreply]]`.
/// - Preserves pure `[[noreply]]` when the turn intentionally stayed silent.
pub fn extract_final_turn_response_from_transcript_text(raw: &str) -> Option<String> {
    // Scan backwards: nothing before the most recent USER_INPUT can affect the reply.
    let mut last_real_text = None;
    let mut saw_noreply = false;
    let mut after_tool = false;
    for line in raw.lines().rev() {
        let Ok(obj) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        let typ = obj.get("type").and_then(Value::as_str).unwrap_or("");
        if typ == "USER_INPUT" {
            return last_real_text.or_else(|| saw_noreply.then(|| "[[noreply]]".to_string()));
        }
        if after_tool || last_real_text.is_some() {
            continue;
        }
        if typ == "GENERIC"
            || (typ == "PLANNER_RESPONSE"
                && obj
                    .get("tool_calls")
                    .and_then(Value::as_array)
                    .is_some_and(|arr| !arr.is_empty()))
        {
            after_tool = true;
            continue;
        }
        if typ != "PLANNER_RESPONSE" {
            continue;
        }
        let text = obj
            .get("content")
            .and_then(Value::as_str)
            .or_else(|| obj.get("response").and_then(Value::as_str))
            .map(str::trim)
            .unwrap_or("");
        if text.is_empty() {
            continue;
        }
        if is_pure_noreply_text(text) {
            saw_noreply = true;
        } else {
            last_real_text = Some(text.to_string());
        }
    }
    None
}

pub(super) fn extract_final_turn_response(
    conversation_id: &str,
    is_owner: bool,
    guest_home: Option<&Path>,
) -> Option<String> {
    let base_path = transcript_path_for_conversation(conversation_id, is_owner, guest_home)?;
    let full_path = base_path.with_file_name("transcript_full.jsonl");
    let target = if full_path.is_file() {
        full_path
    } else if base_path.is_file() {
        base_path
    } else {
        return None;
    };

    for window in [512 * 1024u64, 2 * 1024 * 1024u64, 8 * 1024 * 1024u64] {
        let (tail, truncated) = read_file_tail_utf8(&target, window)?;
        if let Some(clean) = extract_final_turn_response_from_transcript_text(&tail) {
            return Some(clean);
        }
        if !truncated {
            break;
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn snapshot_budget_prefers_recent_events_and_counts_exact_utf8_limit() {
        let input = concat!(
            "{\"type\":\"USER_INPUT\",\"content\":\"old\"}\n",
            "{\"type\":\"USER_INPUT\",\"content\":\"新\"}\n",
            "{\"type\":\"PLANNER_RESPONSE\",\"response\":\"好\"}\n"
        );
        let latest = "[用户] 新\n[助手回复] 好";
        assert_eq!(
            parse_transcript_lines(input, 5, latest.chars().count()).as_deref(),
            Some(latest)
        );
        assert_eq!(
            parse_transcript_lines(input, 1, 100).as_deref(),
            Some("[助手回复] 好")
        );
        assert_eq!(parse_transcript_lines(input, 0, 100), None);
        assert_eq!(parse_transcript_lines(input, 5, 0), None);
    }

    #[test]
    fn tail_window_keeps_a_line_that_starts_exactly_at_the_boundary() {
        let path = std::env::temp_dir().join(format!("cirno-tail-{}", std::process::id()));
        std::fs::write(&path, "old\nnew\n").unwrap();
        assert_eq!(read_file_tail_utf8(&path, 4), Some(("new\n".into(), true)));
        assert_eq!(read_file_tail_utf8(&path, 3), Some((String::new(), true)));
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn extracts_final_response_skipping_tool_narration_and_trailing_noreply() {
        // Case 1: Intermediate tool-calling narrations + real final reply + background task [[noreply]]
        let transcript = [
            r#"{"type":"USER_INPUT","content":"旧问题"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"旧回复"}"#,
            r#"{"type":"USER_INPUT","content":"新问题"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Setting up build cache on worker...","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Claiming lemma now.","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"好啦，已经跑完并验证通过啦！"}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task task-5150 finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"[[noreply]]"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&transcript).as_deref(),
            Some("好啦，已经跑完并验证通过啦！")
        );

        // Case 2: Intentional pure [[noreply]] turn
        let silent = [
            r#"{"type":"USER_INPUT","content":"路过插一句"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"[[noreply]]"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&silent).as_deref(),
            Some("[[noreply]]")
        );

        // Case 3: Reactive background-task wait narrations (tool_calls=[]) before SYSTEM_MESSAGE wakeups
        let bg_waits = [
            r#"{"type":"USER_INPUT","content":"跑一下搜索"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"GENERIC","content":"Tool is running as a background task"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Waiting for task-1 to complete."}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task task-1 finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Still waiting for task-2 to complete."}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task task-2 finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"write_file"}]}"#,
            r#"{"type":"GENERIC","content":"Created file."}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"交卷啦！！[[split]] 跑完啦"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&bg_waits).as_deref(),
            Some("交卷啦！！[[split]] 跑完啦")
        );

        // Case 4: Silent autonomous turn that waited on a background task before final [[noreply]]
        let silent_with_bg = [
            r#"{"type":"USER_INPUT","content":"[自主清醒时刻]"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"GENERIC","content":"Tool is running as a background task"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Waiting for background check."}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"write_file"}]}"#,
            r#"{"type":"GENERIC","content":"Updated document."}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"[[noreply]]"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&silent_with_bg).as_deref(),
            Some("[[noreply]]")
        );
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
            PathBuf::from(
                "/tmp/fake_guest/.gemini/antigravity-cli/brain/11111111-2222-3333-4444-555555555555/.system_generated/logs/transcript.jsonl"
            )
        );
    }
}
