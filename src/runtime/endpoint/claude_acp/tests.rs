use super::*;
use crate::core::config::{ClaudeAcpConfig, test_app_config};
use crate::runtime::GuestScope;
use std::{fs, path::Path};

fn mock_cfg(script_path: &Path, state_dir: &Path) -> AppConfig {
    let mut cfg = test_app_config();
    cfg.state_dir = state_dir.to_path_buf();
    cfg.owner_cwd = state_dir.to_path_buf();
    cfg.guest_cwd = state_dir.to_path_buf();
    cfg.model_backend = RuntimeBackend::ClaudeAcp;
    cfg.timeout_secs = 30;
    cfg.stream_idle_timeout_secs = 15;
    cfg.claude_acp = ClaudeAcpConfig {
        bin: "python3".to_string(),
        args: vec![script_path.to_string_lossy().into_owned()],
        model: Some("sonnet".to_string()),
        ..ClaudeAcpConfig::default()
    };
    cfg
}

const MOCK_CLAUDE_ACP_PY: &str = r#"
import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

active_mode = "default"
active_model = "sonnet"

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": 1,
                "agentCapabilities": {
                    "loadSession": True,
                    "promptCapabilities": {"image": True}
                }
            }
        })
    elif method == "session/new":
        advertised_model = active_model
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "sessionId": "sess_new_456",
                "modes": {
                    "currentModeId": "default",
                    "availableModes": [
                        {"id": "default", "name": "Default"},
                        {"id": "bypassPermissions", "name": "Bypass Permissions"}
                    ]
                },
                "models": {
                    "currentModelId": "sonnet",
                    "availableModels": [
                        {"modelId": "sonnet", "name": "Claude Sonnet"},
                        {"modelId": "opus", "name": "Claude Opus"}
                    ]
                }
            }
        })
    elif method == "session/load":
        advertised_model = None
        sid = params.get("sessionId", "")
        if sid == "sess_missing":
            send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32004, "message": "session not found"}})
        else:
            # Replay historical update (must be ignored by client!)
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "STALE_REPLAY_TEXT"}
                    }
                }
            })
            send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid}})
    elif method == "session/set_mode":
        active_mode = params.get("modeId", active_mode)
        send({"jsonrpc": "2.0", "id": req_id, "result": {}})
    elif method == "session/set_model":
        assert params.get("modelId") != advertised_model
        active_model = params.get("modelId", active_model)
        send({"jsonrpc": "2.0", "id": req_id, "result": {}})
    elif method == "session/prompt":
        sid = params.get("sessionId", "")
        text = ""
        for b in params.get("prompt", []):
            if b.get("type") == "text":
                text = b.get("text", "")
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "other_session",
            "update": {"sessionUpdate": "agent_message_chunk", "text": "UNRELATED"}
        }})
        if text == "CANCELLED":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "cancelled"}})
        elif "TEST_GUEST_PERM" in text:
            send({
                "jsonrpc": "2.0",
                "id": 7001,
                "method": "session/request_permission",
                "params": {
                    "sessionId": sid,
                    "toolCall": {
                        "toolCallId": "tc1",
                        "title": "Read /etc/passwd",
                        "kind": "read",
                        "locations": [{"path": "/etc/passwd"}]
                    },
                    "options": [
                        {"optionId": "allow_once", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"}
                    ]
                }
            })
            resp = json.loads(sys.stdin.readline())
            chosen = ((resp.get("result") or {}).get("outcome") or {}).get("optionId")
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"perm={chosen}"}
                    }
                }
            })
            send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        elif "TEST_TOOL_STREAM" in text:
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "Let me look..."}
                    }
                }
            })
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "t1",
                        "status": "in_progress"
                    }
                }
            })
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "t1",
                        "status": "completed"
                    }
                }
            })
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"mode={active_mode},model={active_model}"}
                    }
                }
            })
            send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
        else:
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"ok:{sid}:{text}"}
                    }
                }
            })
            send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
"#;

#[tokio::test]
async fn claude_acp_handles_models_streaming_replay_isolation_and_guest_guard() {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!("madoka-claude-acp-test-{nanos}"));
    fs::create_dir_all(&dir).unwrap();
    let script = dir.join("mock_claude_acp.py");
    fs::write(&script, MOCK_CLAUDE_ACP_PY).unwrap();

    let cfg = mock_cfg(&script, &dir);
    let runner = ClaudeAcpRunner::new(cfg);
    let (_cancel_tx, cancel_rx) = watch::channel(false);

    // 1. list_models
    let models = runner.list_models(cancel_rx.clone()).await.unwrap();
    assert!(models.contains("sonnet"));
    assert!(models.contains("opus"));

    // 2. Owner turn with mode + model + tool reset streaming
    let (stx, mut srx) = mpsc::unbounded_channel();
    let reply = runner
        .ask(
            AgentRequest {
                is_owner: true,
                prompt: "TEST_TOOL_STREAM",
                model: Some("opus"),
                stream_tx: Some(stx),
                ..Default::default()
            },
            cancel_rx.clone(),
        )
        .await
        .unwrap();
    assert_eq!(reply.conversation_id, "sess_new_456");
    assert_eq!(reply.response, "mode=bypassPermissions,model=opus");
    let mut chunks = Vec::new();
    while let Ok(c) = srx.try_recv() {
        chunks.push(c);
    }
    assert_eq!(
        chunks,
        vec![
            StreamChunk::Delta("Let me look...".into()),
            StreamChunk::Reset,
            StreamChunk::Delta("mode=bypassPermissions,model=opus".into()),
        ]
    );

    let cancelled = runner
        .ask(
            AgentRequest {
                prompt: "CANCELLED",
                ..Default::default()
            },
            cancel_rx.clone(),
        )
        .await;
    assert!(matches!(cancelled, Err(AgentError::Failed(_))));

    // 3. session/load ignores replayed historical chunks
    let resumed = runner
        .ask(
            AgentRequest {
                is_owner: true,
                prompt: "next_turn",
                conversation_id: Some("sess_existing_789"),
                ..Default::default()
            },
            cancel_rx.clone(),
        )
        .await
        .unwrap();
    assert_eq!(resumed.conversation_id, "sess_existing_789");
    assert_eq!(resumed.response, "ok:sess_existing_789:next_turn");
    assert!(!resumed.response.contains("STALE_REPLAY_TEXT"));

    // 4. Guest permission guard rejects reading /etc/passwd
    let guest_reply = runner
        .ask(
            AgentRequest {
                is_owner: false,
                prompt: "TEST_GUEST_PERM",
                media_dir: Some(&dir),
                guest_scope: Some(GuestScope::Group(1001)),
                ..Default::default()
            },
            cancel_rx,
        )
        .await
        .unwrap();
    assert_eq!(guest_reply.response, "perm=reject_once");

    let _ = fs::remove_dir_all(&dir);
}
