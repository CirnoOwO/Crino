use crate::runtime::common::{guest_policy::GuestPolicy, truncate_diag};
use serde_json::{Value, json};
use std::path::PathBuf;

pub(super) fn handle_acp_client_request(
    method: &str,
    params: &Value,
    policy: &GuestPolicy,
) -> Option<(Value, bool)> {
    if method != "session/request_permission" {
        return None;
    }
    let allowed = evaluate_acp_permission(params, policy);
    let options = params
        .get("options")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or(&[]);

    let chosen_option = pick_permission_option(options, allowed);
    let response = match chosen_option {
        Some(opt_id) => json!({
            "outcome": {
                "outcome": "selected",
                "optionId": opt_id,
            }
        }),
        None => json!({
            "outcome": {
                "outcome": "cancelled",
            }
        }),
    };

    if !allowed {
        let title = params
            .get("toolCall")
            .and_then(|t| t.get("title"))
            .and_then(Value::as_str)
            .unwrap_or("unknown");
        eprintln!(
            "[claude-acp-guard] rejected permission request: {}",
            truncate_diag(title, 140)
        );
    }

    Some((response, !allowed))
}

fn evaluate_acp_permission(params: &Value, policy: &GuestPolicy) -> bool {
    if policy.deny_all {
        return false;
    }
    if policy.is_owner {
        return true;
    }
    let Some(tool_call) = params.get("toolCall") else {
        return false;
    };
    let kind = tool_call
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    let title = tool_call
        .get("title")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    let raw_input = tool_call.get("rawInput").unwrap_or(&Value::Null);
    let paths = extract_acp_tool_paths(tool_call, raw_input);

    match kind.as_str() {
        "fetch" => paths.is_empty(),
        "search" => {
            if paths.is_empty() {
                // Allow pure web search tools (e.g. WebSearch) with no local path targets.
                let lower_title = title.to_ascii_lowercase();
                lower_title.contains("web") || raw_input.get("url").is_some()
            } else {
                paths.iter().all(|p| policy.is_allowed_read_path(p))
            }
        }
        "read" => !paths.is_empty() && paths.iter().all(|p| policy.is_allowed_read_path(p)),
        "edit" => !paths.is_empty() && paths.iter().all(|p| policy.is_allowed_write_path(p)),
        "execute" => {
            let cmd = raw_input
                .get("command")
                .or_else(|| raw_input.get("cmd"))
                .and_then(Value::as_str)
                .unwrap_or(title);
            policy.is_allowed_command(cmd)
        }
        "think" => true,
        _ => {
            // Handle adapters that omit `kind` or set `other` by inspecting rawInput explicitly.
            if let Some(cmd) = raw_input
                .get("command")
                .or_else(|| raw_input.get("cmd"))
                .and_then(Value::as_str)
            {
                return policy.is_allowed_command(cmd);
            }
            let lower_title = title.to_ascii_lowercase();
            if (lower_title.contains("websearch") || lower_title.contains("webfetch"))
                && paths.is_empty()
            {
                return true;
            }
            false
        }
    }
}

fn extract_acp_tool_paths(tool_call: &Value, raw_input: &Value) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Some(locs) = tool_call.get("locations").and_then(Value::as_array) {
        for loc in locs {
            if let Some(p) = loc.get("path").and_then(Value::as_str) {
                let t = p.trim();
                if !t.is_empty() {
                    out.push(PathBuf::from(t));
                }
            }
        }
    }
    for key in ["file_path", "filePath", "path", "target_file", "targetFile"] {
        if let Some(p) = raw_input.get(key).and_then(Value::as_str) {
            let t = p.trim();
            if !t.is_empty() {
                let pb = PathBuf::from(t);
                if !out.contains(&pb) {
                    out.push(pb);
                }
            }
        }
    }
    out
}

fn pick_permission_option(options: &[Value], allow: bool) -> Option<String> {
    let preferred_kinds: &[&str] = if allow {
        &["allow_once", "allow_always"]
    } else {
        &["reject_once", "reject_always"]
    };
    for wanted in preferred_kinds {
        for opt in options {
            if opt.get("kind").and_then(Value::as_str) == Some(*wanted)
                && let Some(id) = opt
                    .get("optionId")
                    .or_else(|| opt.get("id"))
                    .and_then(Value::as_str)
            {
                return Some(id.to_string());
            }
        }
    }
    // Fallback by optionId substring match.
    let needle = if allow { "allow" } else { "reject" };
    for opt in options {
        if let Some(id) = opt
            .get("optionId")
            .or_else(|| opt.get("id"))
            .and_then(Value::as_str)
            && id.to_ascii_lowercase().contains(needle)
        {
            return Some(id.to_string());
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn approval_prefers_a_single_use_grant() {
        let options = [
            json!({"kind":"allow_always","optionId":"always"}),
            json!({"kind":"allow_once","optionId":"once"}),
        ];
        assert_eq!(
            pick_permission_option(&options, true).as_deref(),
            Some("once")
        );
    }
}
