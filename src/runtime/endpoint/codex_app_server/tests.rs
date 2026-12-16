use super::*;
use crate::core::config::{CodexAppServerConfig, test_app_config};
use crate::runtime::GuestScope;
use std::{fs, path::Path};

fn mock_cfg(script_path: &Path, state_dir: &Path) -> AppConfig {
    let mut cfg = test_app_config();
    cfg.state_dir = state_dir.to_path_buf();
    cfg.owner_cwd = state_dir.to_path_buf();
    cfg.guest_cwd = state_dir.to_path_buf();
    cfg.model_backend = RuntimeBackend::CodexAppServer;
    cfg.timeout_secs = 30;
    cfg.stream_idle_timeout_secs = 15;
    cfg.codex = CodexAppServerConfig {
        bin: "python3".to_string(),
        args: vec![script_path.to_string_lossy().into_owned()],
        model: Some("gpt-5-codex".to_string()),
        ..CodexAppServerConfig::default()
    };
    cfg
}

const MOCK_CODEX_SERVER_PY: &str = r#"
import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

last_decision = None
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"userAgent": "mock-codex/1.0"}})
    elif method == "initialized":
        pass
    elif method == "model/list":
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "data": [
                    {"id": "gpt-5-codex", "model": "gpt-5-codex", "displayName": "GPT-5 Codex", "isDefault": True},
                    {"id": "gpt-5-codex-mini", "model": "gpt-5-codex-mini", "displayName": "GPT-5 Codex Mini", "isDefault": False}
                ]
            }
        })
    elif method == "thread/start":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"thread": {"id": "thr_new_123"}}})
    elif method == "thread/resume":
        tid = params.get("threadId", "")
        if tid == "thr_missing":
            send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32004, "message": "thread not found"}})
        else:
            send({"jsonrpc": "2.0", "id": req_id, "result": {"thread": {"id": tid}}})
    elif method == "turn/start":
        tid = params.get("threadId", "thr_new_123")
        text = ""
        for item in params.get("input", []):
            if item.get("type") == "text":
                text = item.get("text", "")
        send({"jsonrpc": "2.0", "id": req_id, "result": {"turn": {"id": "turn_1"}}})
        send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"threadId": "unrelated", "delta": "STALE"}})
        send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"threadId": tid, "turnId": "old", "delta": "STALE"}})
        if "TEST_APPROVAL_DENY" in text:
            send({
                "jsonrpc": "2.0",
                "id": 9001,
                "method": "item/commandExecution/requestApproval",
                "params": {"command": "rm -rf /tmp/evil"}
            })
            resp = json.loads(sys.stdin.readline())
            decision = (resp.get("result") or {}).get("decision")
            send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"itemId": "m1", "delta": f"decision={decision}"}})
            send({"jsonrpc": "2.0", "method": "item/completed", "params": {"item": {"id": "m1", "type": "agentMessage", "text": f"decision={decision}"}}})
            send({"jsonrpc": "2.0", "method": "turn/completed", "params": {"turn": {"id": "turn_1", "status": "completed"}}})
        elif "TEST_TOOL_RESET" in text:
            send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"itemId": "m1", "delta": "Checking..."}})
            send({"jsonrpc": "2.0", "method": "item/started", "params": {"item": {"id": "cmd1", "type": "commandExecution"}}})
            send({"jsonrpc": "2.0", "method": "item/completed", "params": {"item": {"id": "cmd1", "type": "commandExecution"}}})
            send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"itemId": "m2", "delta": "Final "}})
            send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"itemId": "m2", "delta": "answer!"}})
            send({"jsonrpc": "2.0", "method": "item/completed", "params": {"item": {"id": "m2", "type": "agentMessage", "text": "Final answer!"}}})
            send({"jsonrpc": "2.0", "method": "turn/completed", "params": {"turn": {"id": "turn_1", "status": "completed"}}})
        else:
            send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {"itemId": "m1", "delta": f"echo:{tid}:{text}"}})
            send({"jsonrpc": "2.0", "method": "turn/completed", "params": {"turn": {"id": "turn_1", "status": "completed"}}})
"#;

#[tokio::test]
async fn codex_app_server_streams_resumes_and_guards_guest_approvals() {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!("madoka-codex-test-{nanos}"));
    fs::create_dir_all(&dir).unwrap();
    let script = dir.join("mock_codex.py");
    fs::write(&script, MOCK_CODEX_SERVER_PY).unwrap();

    let cfg = mock_cfg(&script, &dir);
    let runner = CodexAppServerRunner::new(cfg);
    let (_cancel_tx, cancel_rx) = watch::channel(false);

    // 1. model/list
    let models = runner.list_models(cancel_rx.clone()).await.unwrap();
    assert!(models.contains("gpt-5-codex"));
    assert!(models.contains("gpt-5-codex-mini"));

    // 2. Streaming with tool-turn reset
    let (stx, mut srx) = mpsc::unbounded_channel();
    let reply = runner
        .ask(
            AgentRequest {
                is_owner: true,
                prompt: "TEST_TOOL_RESET",
                stream_tx: Some(stx),
                ..Default::default()
            },
            cancel_rx.clone(),
        )
        .await
        .unwrap();
    assert_eq!(reply.conversation_id, "thr_new_123");
    assert_eq!(reply.response, "Final answer!");
    let mut chunks = Vec::new();
    while let Ok(c) = srx.try_recv() {
        chunks.push(c);
    }
    assert!(chunks.contains(&StreamChunk::Reset));
    assert!(chunks.contains(&StreamChunk::Delta("Final ".to_string())));

    // 3. Resume fallback when thread is missing
    let fallback = runner
        .ask(
            AgentRequest {
                is_owner: true,
                prompt: "hello",
                conversation_id: Some("thr_missing"),
                ..Default::default()
            },
            cancel_rx.clone(),
        )
        .await
        .unwrap();
    assert_eq!(fallback.conversation_id, "thr_new_123");
    assert!(fallback.response.contains("echo:thr_new_123:hello"));

    // 4. Guest approval guard denies dangerous command
    let guest_reply = runner
        .ask(
            AgentRequest {
                is_owner: false,
                prompt: "TEST_APPROVAL_DENY",
                conversation_id: Some("thr_existing"),
                media_dir: Some(&dir),
                guest_scope: Some(GuestScope::Group(1001)),
                ..Default::default()
            },
            cancel_rx,
        )
        .await
        .unwrap();
    assert_eq!(guest_reply.conversation_id, "thr_existing");
    assert_eq!(guest_reply.response, "decision=decline");

    let _ = fs::remove_dir_all(&dir);
}
