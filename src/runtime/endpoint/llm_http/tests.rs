use super::*;
use crate::core::config::test_app_config;

#[test]
fn caching_is_opt_in_and_only_marks_the_claude_system_prefix() {
    let mut runner = HttpRunner::new(test_app_config(), HttpApi::Claude).unwrap();
    let req = AgentRequest {
        prompt: "hello",
        ..Default::default()
    };
    let payload =
        |runner: &HttpRunner, user: &str| runner.payload(&req, &[], user, Some("persona".into()));
    assert_eq!(payload(&runner, "one")["system"], "persona");
    runner.cfg.claude.prompt_cache = true;
    let first = payload(&runner, "one");
    assert_eq!(first["system"], payload(&runner, "two")["system"]);
    assert_eq!(first["system"][0]["cache_control"]["type"], "ephemeral");
    assert_eq!(first["messages"], json!([{"role":"user","content":"one"}]));
    runner.api = HttpApi::OpenAi;
    let openai = payload(&runner, "one");
    assert_eq!(
        openai["messages"][0],
        json!({"role":"system","content":"persona"})
    );
    assert!(openai.get("system").is_none());
}

#[tokio::test]
async fn sse_error_after_a_delta_does_not_commit_partial_history() {
    use crate::runtime::StreamChunk;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let mut cfg = test_app_config();
    cfg.state_dir = std::env::temp_dir().join(generate_conversation_id("madoka-sse"));
    cfg.openai.api_base = format!("http://{}", listener.local_addr().unwrap());
    cfg.openai.api_key = "test".into();
    cfg.openai.max_history_messages = 2;
    let dir = cfg.state_dir.join("http_sessions");
    let history = [
        ("user", "old"),
        ("assistant", "old reply"),
        ("user", "recent"),
        ("assistant", "recent reply"),
    ]
    .map(|(role, content)| StoredMessage {
        role: role.into(),
        content: content.into(),
    });
    save_history(&dir, "session", &history, 4);
    let server = tokio::spawn(async move {
        let (mut socket, _) = listener.accept().await.unwrap();
        let mut request = Vec::new();
        loop {
            let n = socket.read_buf(&mut request).await.unwrap();
            assert_ne!(n, 0);
            if let Some(pos) = request.windows(4).position(|w| w == b"\r\n\r\n")
                && let Ok(payload) = serde_json::from_slice::<Value>(&request[pos + 4..])
            {
                assert_eq!(payload["messages"].as_array().unwrap().len(), 3);
                assert_eq!(payload["messages"][0]["content"], "recent");
                break;
            }
        }
        let body = "data: {\"choices\":[{\"delta\":{\"content\":\"部分\"}}]}\r\n\r\ndata: {\"error\":{\"message\":\"upstream failed\"}}\n\n";
        let response = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        );
        socket.write_all(response.as_bytes()).await.unwrap();
    });
    let mut runner = HttpRunner::new(cfg, HttpApi::OpenAi).unwrap();
    runner.client = Client::builder().no_proxy().build().unwrap();
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let (_, cancel_rx) = watch::channel(false);
    let result = runner
        .ask(
            AgentRequest {
                prompt: "next",
                conversation_id: Some("session"),
                stream_tx: Some(tx),
                ..Default::default()
            },
            cancel_rx,
        )
        .await;
    server.await.unwrap();
    assert_eq!(rx.try_recv().unwrap(), StreamChunk::Delta("部分".into()));
    assert_eq!(
        result.unwrap_err(),
        AgentError::Failed("upstream failed".into())
    );
    assert_eq!(load_history(&dir, "session"), history);
    std::fs::remove_dir_all(&runner.cfg.state_dir).unwrap();
}

#[test]
fn builds_openai_and_claude_endpoint_urls_cleanly() {
    assert_eq!(
        openai_chat_completions_url("https://api.openai.com"),
        "https://api.openai.com/v1/chat/completions"
    );
    assert_eq!(
        openai_chat_completions_url("https://api.example.com/v1/"),
        "https://api.example.com/v1/chat/completions"
    );
    assert_eq!(
        openai_chat_completions_url("https://api.example.com/v1/chat/completions"),
        "https://api.example.com/v1/chat/completions"
    );
    assert_eq!(
        openai_models_url("https://api.example.com/v1/chat/completions"),
        "https://api.example.com/v1/models"
    );

    assert_eq!(
        claude_messages_url("https://api.anthropic.com"),
        "https://api.anthropic.com/v1/messages"
    );
    assert_eq!(
        claude_messages_url("https://proxy.example.com/v1/"),
        "https://proxy.example.com/v1/messages"
    );
    assert_eq!(
        claude_models_url("https://proxy.example.com/v1/messages"),
        "https://proxy.example.com/v1/models"
    );
}

#[test]
fn parses_openai_and_claude_responses_and_skips_thinking_blocks() {
    let oa = r#"{"choices":[{"message":{"role":"assistant","content":"你好呀"}}]}"#;
    assert_eq!(parse_openai_response_text(oa).unwrap(), "你好呀");

    let oa_parts = r#"{"choices":[{"message":{"content":[{"type":"text","text":"第一段"},{"type":"text","text":"第二段"}]}}]}"#;
    assert_eq!(
        parse_openai_response_text(oa_parts).unwrap(),
        "第一段\n第二段"
    );

    let cl = r#"{"content":[{"type":"thinking","thinking":"internal"},{"type":"text","text":"早上好"},{"type":"text","text":"喝茶吗"}]}"#;
    assert_eq!(parse_claude_response_text(cl).unwrap(), "早上好\n喝茶吗");
}
