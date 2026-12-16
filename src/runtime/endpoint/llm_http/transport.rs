use super::HttpApi;
use crate::runtime::{AgentError, StreamChunk, wait_cancelled};
use reqwest::{RequestBuilder, Response};
use serde_json::Value;
use std::time::Duration;
use tokio::sync::{mpsc, watch};
const MAX_HTTP_RETRIES: usize = 2;
fn is_retryable_status(status: u16) -> bool {
    matches!(status, 429 | 500 | 502 | 503 | 504 | 529)
}

pub(super) fn extract_api_error_message(body: &str) -> String {
    if let Ok(v) = serde_json::from_str::<Value>(body) {
        if let Some(msg) = v
            .get("error")
            .and_then(|e| e.get("message"))
            .and_then(Value::as_str)
        {
            return msg.trim().to_string();
        }
        if let Some(msg) = v.get("message").and_then(Value::as_str) {
            return msg.trim().to_string();
        }
    }
    let trimmed = body.trim();
    if trimmed.chars().count() > 240 {
        let short: String = trimmed.chars().take(240).collect();
        format!("{short}...")
    } else {
        trimmed.to_string()
    }
}

/// Only retry before streaming starts. The request's already serialized bytes are shared.
pub(super) async fn send(
    req: RequestBuilder,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<Response, AgentError> {
    for attempt in 0..=MAX_HTTP_RETRIES {
        let request = req
            .try_clone()
            .ok_or_else(|| AgentError::Failed("HTTP 请求无法重试".into()))?;
        let result = tokio::select! {
            biased;
            _ = wait_cancelled(cancel_rx) => return Err(AgentError::Cancelled),
            result = request.send() => result,
        };
        match result {
            Ok(resp)
                if attempt < MAX_HTTP_RETRIES && is_retryable_status(resp.status().as_u16()) => {}
            Err(e) if attempt < MAX_HTTP_RETRIES && (e.is_timeout() || e.is_connect()) => {}
            Ok(resp) => return Ok(resp),
            Err(e) => return Err(AgentError::Failed(format!("HTTP request failed: {e}"))),
        }
        tokio::select! {
            _ = wait_cancelled(cancel_rx) => return Err(AgentError::Cancelled),
            _ = tokio::time::sleep(Duration::from_millis(800 << attempt)) => {}
        }
    }
    unreachable!("last attempt returns its response or error")
}

pub(super) async fn read_body(
    resp: Response,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<String, AgentError> {
    tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => Err(AgentError::Cancelled),
        body = resp.text() => body.map_err(|e| AgentError::Failed(format!("HTTP response failed: {e}"))),
    }
}

fn extract_sse_text_delta(dialect: HttpApi, v: &Value) -> Option<String> {
    match dialect {
        HttpApi::OpenAi => {
            let delta = v.get("choices")?.as_array()?.first()?.get("delta")?;
            if let Some(s) = delta.get("content").and_then(Value::as_str)
                && !s.is_empty()
            {
                return Some(s.to_string());
            }
            None
        }
        HttpApi::Claude => {
            let ev_type = v.get("type").and_then(Value::as_str)?;
            if ev_type != "content_block_delta" {
                return None;
            }
            let delta = v.get("delta")?;
            if delta.get("type").and_then(Value::as_str) != Some("text_delta") {
                return None;
            }
            let s = delta.get("text").and_then(Value::as_str)?;
            if s.is_empty() {
                None
            } else {
                Some(s.to_string())
            }
        }
    }
}

fn consume_line(
    api: HttpApi,
    line: &[u8],
    tx: &mpsc::UnboundedSender<StreamChunk>,
    text: &mut String,
) -> Result<bool, AgentError> {
    let Some(data) = line.strip_prefix(b"data:") else {
        return Ok(false);
    };
    let data = data.trim_ascii();
    if data == b"[DONE]" {
        return Ok(true);
    }
    if data.is_empty() {
        return Ok(false);
    }
    let event: Value = serde_json::from_slice(data)
        .map_err(|e| AgentError::Failed(format!("无效的 SSE 事件: {e}")))?;
    if event.get("error").is_some_and(|e| !e.is_null()) || event["type"] == "error" {
        return Err(AgentError::Failed(extract_api_error_message(
            &String::from_utf8_lossy(data),
        )));
    }
    if let Some(delta) = extract_sse_text_delta(api, &event) {
        text.push_str(&delta);
        let _ = tx.send(StreamChunk::Delta(delta));
    }
    Ok(api == HttpApi::Claude && event["type"] == "message_stop")
}

pub(super) async fn read_sse(
    api: HttpApi,
    mut resp: Response,
    tx: &mpsc::UnboundedSender<StreamChunk>,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<String, AgentError> {
    let mut text = String::new();
    let mut line = Vec::new();
    loop {
        let chunk = tokio::select! {
            biased;
            _ = wait_cancelled(cancel_rx) => return Err(AgentError::Cancelled),
            result = resp.chunk() => result.map_err(|e|AgentError::Failed(format!("SSE stream read failed: {e}")))?,
        };
        let Some(bytes) = chunk else {
            consume_line(api, &line, tx, &mut text)?;
            break;
        };
        for part in bytes.split_inclusive(|b| *b == b'\n') {
            line.extend_from_slice(part);
            if part.ends_with(b"\n") {
                if consume_line(api, &line, tx, &mut text)? {
                    return Ok(text.trim().to_owned());
                }
                line.clear();
            }
        }
    }
    Ok(text.trim().to_owned())
}
#[cfg(test)]
mod tests {
    use super::*;

    fn extract_sse_text_delta(api: HttpApi, data: &str) -> Option<String> {
        super::extract_sse_text_delta(api, &serde_json::from_str(data).ok()?)
    }
    #[test]
    fn extracts_openai_and_claude_sse_deltas() {
        assert_eq!(
            extract_sse_text_delta(
                HttpApi::OpenAi,
                r#"{"choices":[{"delta":{"content":"你好"}}]}"#
            ),
            Some("你好".into())
        );
        assert_eq!(extract_sse_text_delta(HttpApi::OpenAi, "[DONE]"), None);
        assert_eq!(
            extract_sse_text_delta(
                HttpApi::Claude,
                r#"{"type":"content_block_delta","delta":{"type":"text_delta","text":"早安"}}"#
            ),
            Some("早安".into())
        );
        assert_eq!(
            extract_sse_text_delta(
                HttpApi::Claude,
                r#"{"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"..."}}"#
            ),
            None
        );
    }
}
