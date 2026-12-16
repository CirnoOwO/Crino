use crate::runtime::common::{guest_policy::GuestPolicy, truncate_diag};
use serde_json::{Value, json};
use std::path::PathBuf;

pub(super) fn handle_server_request(
    method: &str,
    params: &Value,
    policy: &GuestPolicy,
) -> Option<(Value, bool)> {
    match method {
        "item/commandExecution/requestApproval" | "execCommandApproval" => {
            let cmd = extract_command_for_approval(params);
            let allowed = policy.is_allowed_command(&cmd);
            let decision = if allowed { "accept" } else { "decline" };
            if !allowed {
                eprintln!(
                    "[codex-guard] declined command approval: {}",
                    truncate_diag(&cmd, 140)
                );
            }

            Some((json!({"decision":decision}), !allowed))
        }
        "item/fileChange/requestApproval" | "applyPatchApproval" => {
            let paths = extract_file_paths_for_approval(params);
            let allowed = if policy.deny_all {
                false
            } else if policy.is_owner {
                true
            } else {
                !paths.is_empty() && paths.iter().all(|p| policy.is_allowed_write_path(p))
            };
            let decision = if allowed { "accept" } else { "decline" };
            if !allowed {
                eprintln!(
                    "[codex-guard] declined file change approval ({} paths)",
                    paths.len()
                );
            }

            Some((json!({"decision":decision}), !allowed))
        }
        "item/tool/requestUserInput" => Some((json!({"answers":{}}), false)),
        _ => None,
    }
}
fn extract_command_for_approval(params: &Value) -> String {
    if let Some(cmd) = params.get("command") {
        if let Some(s) = cmd.as_str() {
            return s.to_string();
        }
        if let Some(arr) = cmd.as_array() {
            let parts: Vec<&str> = arr.iter().filter_map(Value::as_str).collect();
            if parts.len() == 3
                && matches!(
                    parts[0],
                    "sh" | "/bin/sh" | "bash" | "/bin/bash" | "zsh" | "/bin/zsh"
                )
                && matches!(parts[1], "-c" | "-lc")
            {
                return parts[2].to_string();
            }
            if !parts.is_empty() {
                return parts.join(" ");
            }
        }
    }
    if let Some(cmd) = params
        .get("parsedCmd")
        .or_else(|| params.get("cmd"))
        .and_then(Value::as_str)
    {
        return cmd.to_string();
    }
    String::new()
}

fn extract_file_paths_for_approval(params: &Value) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Some(p) = params.get("path").and_then(Value::as_str)
        && !p.trim().is_empty()
    {
        out.push(PathBuf::from(p.trim()));
    }
    for key in ["changes", "fileChanges", "files"] {
        match params.get(key) {
            Some(Value::Object(map)) => {
                for k in map.keys() {
                    if !k.trim().is_empty() {
                        out.push(PathBuf::from(k.trim()));
                    }
                }
            }
            Some(Value::Array(arr)) => {
                for item in arr {
                    if let Some(s) = item.as_str() {
                        if !s.trim().is_empty() {
                            out.push(PathBuf::from(s.trim()));
                        }
                    } else if let Some(s) = item
                        .get("path")
                        .or_else(|| item.get("filePath"))
                        .and_then(Value::as_str)
                        && !s.trim().is_empty()
                    {
                        out.push(PathBuf::from(s.trim()));
                    }
                }
            }
            _ => {}
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn extracts_shell_wrapped_command_for_approval() {
        let wrapped = json!({
            "command": ["/bin/zsh", "-lc", "/opt/madoka/scripts/core/webscope fetch https://example.com"]
        });
        assert_eq!(
            extract_command_for_approval(&wrapped),
            "/opt/madoka/scripts/core/webscope fetch https://example.com"
        );
        let plain = json!({ "command": "ls -la" });
        assert_eq!(extract_command_for_approval(&plain), "ls -la");
    }
}
