use super::*;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::UnixStream;

pub fn route(raw: &str) -> Option<&str> {
    let input = raw.trim();
    let input = input.strip_prefix("/9").or_else(|| input.strip_prefix("/a ")).unwrap_or(input);
    let cmd = input.trim_start().trim_start_matches('/').trim_start();
    let lower = cmd.to_ascii_lowercase();
    if ["skd","森空岛","网易签到","网易登录","网易帮助","网易通知","网易记录","网易状态",
        "网易云签到","网易云登录","网易云帮助","网易云通知","网易云记录","网易云状态","电费","electricity"]
        .iter().any(|p| lower.starts_with(p)) || cmd == "插件" || cmd == "签到帮助" {
        Some(cmd)
    } else if lower.contains("skdlogin") {
        // Never forward an embedded credential to the chat model.
        Some("skdhelp")
    } else {
        None
    }
}

/// The maintenance service exposes only the permitted group and text aliases.
pub fn mention_policy() -> Option<Value> {
    let path = std::path::PathBuf::from(std::env::var_os("CIRNO_DECISION_SOCKET")?)
        .with_file_name("mentions.json");
    let policy: Value = serde_json::from_slice(&std::fs::read(path).ok()?).ok()?;
    (policy.get("group")?.as_i64()? > 0).then_some(policy)
}

pub fn text_mention(policy: &Value, setup: bool, text: &str) -> Option<String> {
    let rest = text.trim_start().strip_prefix(['@', '＠'])?;
    policy.get("aliases")?.as_array()?.iter().find_map(|alias| {
        let name = alias.as_str()?;
        if name.is_empty() || (!setup && name != "琪露诺") { return None; }
        let tail = rest.strip_prefix(name)?;
        let separator = |c: char| c.is_whitespace() || "，,：:".contains(c);
        if !tail.is_empty() && !tail.starts_with(separator) && !tail.starts_with('/') {
            return None;
        }
        Some(tail.trim_start_matches(separator).to_owned())
    })
}

fn consent_prefix(text: &str) -> bool {
    text.trim().strip_prefix("同意").is_some_and(|tail| {
        tail.is_empty() || tail.starts_with(|c: char| c.is_whitespace() || "，,。！!：:；;、".contains(c))
    })
}

#[test]
fn quoted_consent_notes() {
    for text in ["同意", "同意，能不能加个开关？", "同意, 先等一下", "同意\n补充说明", "同意。"] {
        assert!(consent_prefix(text));
    }
    for text in ["不同意", "同意吗", "同意？", "同意书", "我同意，改一下"] {
        assert!(!consent_prefix(text));
    }
}

/// The independent listener authenticates the OneBot event. This socket can
/// only ask whether a message was claimed. It cannot submit maintenance jobs.
pub async fn maintenance_claimed(event: &MsgEvent, text: &str) -> bool {
    let Some(path) = std::env::var_os("CIRNO_DECISION_SOCKET") else {
        return false;
    };
    let text = text.trim();
    let quote_consent = event.is_group() && consent_prefix(text)
        && event.message.iter().any(|s| s.kind == "reply");
    if text.is_empty() || text.starts_with('/') || text.chars().count() > 1800
        || !event.message.iter().all(|s| matches!(s.kind.as_str(), "text" | "at")
            || (quote_consent && s.kind == "reply"))
    {
        return false;
    }
    let request = format!("{} {}\n", event.group_id.unwrap_or(0), event.message_id);
    let decision = tokio::time::timeout(Duration::from_secs(42), async move {
        let mut stream = UnixStream::connect(path).await.ok()?;
        stream.write_all(request.as_bytes()).await.ok()?;
        stream.read_u8().await.ok()
    }).await;
    // OneBot may still be fetching the quoted plan when the decision socket times out.
    // Never give a second answer to a setup-group approval through ordinary chat.
    matches!(decision, Ok(Some(b'1'))) || text.starts_with("确认部署")
        || (quote_consent && mention_policy().is_some_and(|p| p["group"].as_i64() == event.group_id))
}

pub fn enabled() -> bool {
    std::env::var_os("CIRNO_PLUGIN_SOCKET").is_some()
}

async fn exchange(bot: &RuntimeBot, owner: i64, request: Value) -> Result<(), ()> {
    let path = std::env::var_os("CIRNO_PLUGIN_SOCKET").ok_or(())?;
    let mut stream = UnixStream::connect(path).await.map_err(|_| ())?;
    let bytes = serde_json::to_vec(&request).map_err(|_| ())?;
    stream.write_all(&bytes).await.map_err(|_| ())?;
    stream.write_all(b"\n").await.map_err(|_| ())?;
    let len = stream.read_u32().await.map_err(|_| ())? as usize;
    if len > 16 * 1024 * 1024 { return Err(()); }
    let mut buf = vec![0; len];
    stream.read_exact(&mut buf).await.map_err(|_| ())?;
    let parts: Vec<Value> = serde_json::from_slice(&buf).map_err(|_| ())?;
    let mut ok = true;
    for item in parts {
        let segment = if let Some(text) = item.get("text").and_then(Value::as_str) {
            serde_json::json!({"type":"text","data":{"text":text}})
        } else if let Some(b64) = item.get("image").and_then(Value::as_str) {
            serde_json::json!({"type":"image","data":{"file":format!("base64://{b64}")}})
        } else {
            return Err(());
        };
        let data = serde_json::json!({"user_id": owner, "message":[segment]});
        let result = tokio::time::timeout(Duration::from_secs(15),
            bot.send_api_return("send_private_msg",data)).await;
        if !matches!(result, Ok(Ok(resp)) if resp.retcode == 0) {
            ok = false;
            break;
        }
    }
    let _ = stream.write_all(if ok { b"1" } else { b"0" }).await;
    if ok { Ok(()) } else { Err(()) }
}

pub async fn command(bot: &RuntimeBot, event: &MsgEvent, cmd: &str) {
    let request = serde_json::json!({"owner":event.user_id.to_string(),
        "id":event.message_id,"command":cmd});
    let result = tokio::time::timeout(Duration::from_secs(170),
        exchange(bot,event.user_id,request)).await;
    if !matches!(result,Ok(Ok(()))) {
        send_reply(event,"插件暂时无法确认处理结果，请先查状态，避免重复提交。");
    }
}

pub async fn reports(bot: Arc<RuntimeBot>, owner: i64) {
    loop {
        let request = serde_json::json!({"owner":owner.to_string(),"poll":true});
        let result = tokio::time::timeout(Duration::from_secs(65),
            exchange(&bot,owner,request)).await;
        if !matches!(result,Ok(Ok(()))) {
            tokio::time::sleep(Duration::from_secs(5)).await;
        }
    }
}

#[test]
fn routes_plugin_commands_without_stealing_chat() {
    assert_eq!(route("/9skd"),Some("skd"));
    assert_eq!(route("/9 电费 月报"),Some("电费 月报"));
    assert_eq!(route(" /网易云签到"),Some("网易云签到"));
    assert_eq!(route(" /skdlogin example"),Some("skdlogin example"));
    assert_eq!(route("误发 /skdlogin example"),Some("skdhelp"));
    for msg in ["/9","/9 new","/a ls","帮我分析一下电费","你好","网易云音乐好听吗"] {
        assert_eq!(route(msg),None);
    }
}
