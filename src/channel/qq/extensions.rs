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
    // A reply to the current clarification can be ordinary text, including a question.
    // Only the owner in the designated group can enter this branch.
    let setup_quote = event.is_group() && event.message.iter().any(|s| s.kind == "reply")
        && mention_policy().is_some_and(|p| p["group"].as_i64() == event.group_id);
    if text.is_empty() || text.starts_with('/') || text.chars().count() > 1800
        || !event.message.iter().all(|s| matches!(s.kind.as_str(), "text" | "at")
            || (setup_quote && s.kind == "reply"))
    {
        return false;
    }
    let request = format!("{} {}\n", event.group_id.unwrap_or(0), event.message_id);
    let decision = tokio::time::timeout(Duration::from_secs(46), async move {
        let mut stream = UnixStream::connect(path).await.ok()?;
        stream.write_all(request.as_bytes()).await.ok()?;
        stream.read_u8().await.ok()
    }).await;
    // OneBot may still be fetching the quoted plan when the decision socket times out.
    // Never give a second answer to a setup-group approval through ordinary chat.
    matches!(decision, Ok(Some(b'1'))) || text.starts_with("确认部署")
        || (setup_quote && consent_prefix(text))
}

pub fn enabled() -> bool {
    std::env::var_os("CIRNO_PLUGIN_SOCKET").is_some()
}

pub(super) mod emoji {
    use super::*;
    use base64::{Engine as _, engine::general_purpose::STANDARD};
    use serde_json::json;
    use tokio::io::{AsyncBufReadExt, BufReader};

    const SOCKET: &str = "/maintenance-route/emoji/catalog.sock";
    const IMAGE_LIMIT: usize = 10 * 1024 * 1024;
    const FRAME_LIMIT: u64 = 16 * 1024 * 1024;
    const COOLDOWN: Duration = Duration::from_secs(300);

    async fn exchange_line(mut stream: UnixStream, request: &Value) -> Option<Value> {
        let mut bytes = serde_json::to_vec(request).ok()?;
        if bytes.len() >= FRAME_LIMIT as usize { return None; }
        bytes.push(b'\n');
        stream.write_all(&bytes).await.ok()?;
        drop(bytes);
        let mut line = Vec::new();
        BufReader::new(stream.take(FRAME_LIMIT)).read_until(b'\n', &mut line).await.ok()?;
        if line.last() != Some(&b'\n') { return None; }
        let response: Value = serde_json::from_slice(&line).ok()?;
        (response.get("ok")?.as_bool()? && response.is_object()).then_some(response)
    }

    async fn catalog(request: Value, seconds: u64) -> Option<Value> {
        tokio::time::timeout(Duration::from_secs(seconds), async {
            let stream = UnixStream::connect(SOCKET).await.ok()?;
            exchange_line(stream, &request).await
        }).await.ok().flatten()
    }

    fn image_bytes(encoded: &str) -> Option<Vec<u8>> {
        if encoded.is_empty() || encoded.len() > IMAGE_LIMIT.div_ceil(3) * 4 { return None; }
        let bytes = STANDARD.decode(encoded).ok()?;
        (bytes.len() <= IMAGE_LIMIT && has_valid_image_magic(&bytes)).then_some(bytes)
    }

    fn valid_title(title: &str) -> bool {
        !title.trim().is_empty() && title.chars().count() <= 80
            && !title.chars().any(char::is_control)
    }

    fn entry(item: &Value) -> Option<(&str, &str)> {
        let title = item.get("title")?.as_str()?.trim();
        let path = item.get("path")?.as_str()?;
        if !valid_title(title) || path.len() > 2048 || path.contains(['\\', ':'])
            || path.chars().any(char::is_control)
            || path.split('/').any(|p| matches!(p, "" | "." | "..")) {
            return None;
        }
        Some((title, path))
    }

    // Conversational cues are independent of catalog names and paths.
    const CUES: &[&[&str]] = &[
        &["笑", "哈哈", "嘿嘿", "乐了", "好玩", "搞笑", "233"],
        &["开心", "高兴", "快乐", "好耶", "太好了", "欢呼", "庆祝"],
        &["谢谢", "感谢", "感激", "多谢", "辛苦啦"],
        &["晚安", "睡觉", "困了", "睡啦", "打哈欠"],
        &["早安", "早上好", "早呀", "早哇"],
        &["疑惑", "问号", "不懂", "怎么回事", "不明白", "迷惑"],
        &["委屈", "哭", "呜呜", "难过", "伤心", "流泪"],
        &["抱抱", "安慰", "摸摸", "贴贴", "别怕"],
        &["惊讶", "震惊", "居然", "竟然", "天哪", "哇塞"],
        &["赞", "厉害", "好棒", "真棒", "佩服", "优秀"],
        &["加油", "鼓励", "努力", "冲呀", "冲鸭"],
        &["害羞", "脸红", "不好意思"],
        &["无语", "沉默", "扶额", "尴尬"],
        &["收到", "明白了", "了解了", "没问题", "好的", "同意"],
    ];

    fn score(title: &str, context: &str) -> usize {
        let label = title.trim_matches(|c: char| !c.is_alphanumeric());
        let len = label.chars().count();
        if len >= 2 && context.contains(label) { return 100 + len; }
        CUES.iter().filter(|words| {
            words.iter().any(|w| title.contains(*w))
                && words.iter().any(|w| context.contains(*w))
        }).count() * 10
    }

    fn choose<'a>(items: &'a [Value], incoming: &str, reply: &str, seed: u64) -> Option<&'a str> {
        let incoming = incoming.to_lowercase();
        let reply = reply.to_lowercase();
        let mut best = 0;
        let mut paths = Vec::new();
        for (title, path) in items.iter().filter_map(entry) {
            let label = title.to_lowercase();
            let relevance = score(&label, &reply) * 2 + score(&label, &incoming);
            if relevance == 0 || relevance < best { continue; }
            if relevance > best { paths.clear(); best = relevance; }
            paths.push(path);
        }
        if paths.is_empty() { None } else { Some(paths[seed as usize % paths.len()]) }
    }

    #[derive(Default)]
    struct Frequency {
        last: HashMap<(bool, i64), Instant>,
    }

    impl Frequency {
        fn available(&self, key: (bool, i64), now: Instant) -> bool {
            self.last.get(&key).is_none_or(|t| now.saturating_duration_since(*t) >= COOLDOWN)
        }

        fn reserve(&mut self, key: (bool, i64), now: Instant) -> bool {
            if !self.available(key, now) { return false; }
            self.last.retain(|_, t| now.saturating_duration_since(*t) < COOLDOWN);
            self.last.insert(key, now);
            true
        }
    }

    fn sampled(seed: u64) -> bool { seed % 8 == 0 }

    pub(in super::super) async fn reaction(event: &MsgEvent, reply: &str, cancel: &watch::Receiver<bool>) -> Option<Message> {
        use std::hash::{Hash, Hasher};
        static RATE: OnceLock<StdMutex<Frequency>> = OnceLock::new();
        if is_cancelled(cancel) || reply.trim().is_empty() || reply.chars().count() > 150
            || reply.contains(['`', '[']) || reply.contains("://")
            || (!event.is_group() && event.sub_type != "friend") { return None; }
        let key = if event.is_group() { (true, event.group_id?) } else { (false, event.user_id) };
        let mut hasher = std::collections::hash_map::DefaultHasher::new();
        (key, event.message_id, event.time).hash(&mut hasher);
        let seed = hasher.finish();
        if !sampled(seed) { return None; }
        let rate = RATE.get_or_init(Default::default);
        if !rate.lock().ok()?.available(key, Instant::now()) { return None; }
        let incoming = event.message.iter().filter(|s| s.kind == "text")
            .filter_map(|s| s.data.get("text").and_then(Value::as_str)).collect::<String>();
        if incoming.chars().count() > 180 || incoming.trim_start().starts_with('/')
            || ["不要发表情", "别发表情", "严肃", "去世", "自杀", "急救", "报警", "密码", "验证码", "添加表情", "发布表情"]
                .iter().any(|w| incoming.contains(*w) || reply.contains(*w)) { return None; }
        let list = catalog(json!({"op":"list"}), 1).await?;
        let path = choose(list.get("items")?.as_array()?, &incoming, reply, seed >> 3)?;
        if is_cancelled(cancel) { return None; }
        let result = catalog(json!({"op":"get","path":path}), 2).await?;
        let encoded = result.get("image")?.as_str()?;
        image_bytes(encoded)?;
        if is_cancelled(cancel) || !rate.lock().ok()?.reserve(key, Instant::now()) { return None; }
        let mut msg = Message::new();
        msg.push(Segment { kind: "image".into(), data: json!({
            "file":format!("base64://{encoded}"), "sub_type":1, "summary":"[动画表情]"
        }) });
        Some(msg)
    }

    #[derive(Debug, PartialEq)]
    enum Source {
        Direct(Value, Option<String>),
        Quote(i64, i32),
    }

    fn publish_source(raw: &Value, owners: &HashSet<i64>, bot_id: i64, setup: Option<i64>) -> Option<Source> {
        let uid = json_i64(raw.get("user_id"))?;
        if uid <= 0 || bot_id <= 0 || uid == bot_id || owners.len() != 1 || !owners.contains(&uid)
            || raw.get("post_type")?.as_str()? != "message"
            || json_i64(raw.pointer("/sender/user_id")) != Some(uid)
            || json_i64(raw.get("self_id")) != Some(bot_id)
            || raw.get("anonymous").is_some_and(|v| !v.is_null()) { return None; }
        let group = match (raw.get("message_type")?.as_str()?, raw.get("sub_type")?.as_str()?) {
            ("private", "friend") if raw.get("group_id").is_none_or(Value::is_null) => None,
            ("group", "normal") => {
                let gid = json_i64(raw.get("group_id"))?;
                if gid <= 0 || setup? <= 0 || setup == Some(gid) { return None; }
                Some(gid)
            }
            _ => return None,
        };
        let mut body = String::new();
        let mut at = false;
        let mut quote = None;
        let mut direct = None;
        for seg in raw.get("message")?.as_array()? {
            let data = seg.get("data")?;
            match seg.get("type")?.as_str()? {
                "text" => body.push_str(data.get("text")?.as_str()?),
                "at" if group.is_some() && !at && json_i64(data.get("qq")) == Some(bot_id) => at = true,
                "reply" if group.is_some() && quote.is_none() => {
                    quote = Some(i32::try_from(json_i64(data.get("id"))?).ok()?);
                }
                "image" if group.is_none() && direct.is_none() => direct = Some(data.clone()),
                _ => return None,
            }
        }
        let body = body.trim();
        if let Some(gid) = group {
            if !at || body != "添加表情" { return None; }
            return Some(Source::Quote(gid, quote?));
        }
        let tail = body.strip_prefix("公开添加表情").or_else(|| body.strip_prefix("发布表情"))?;
        let title = if tail.is_empty() { None } else {
            let name = tail.strip_prefix(['：', ':'])?.trim();
            if !valid_title(name) { return None; }
            Some(name.to_owned())
        };
        Some(Source::Direct(direct?, title))
    }

    fn quoted_image(data: &Value, gid: i64, id: i32) -> Option<Value> {
        if data.get("message_type")?.as_str()? != "group"
            || json_i64(data.get("group_id")) != Some(gid)
            || json_i64(data.get("message_id")) != Some(i64::from(id)) { return None; }
        let mut images = data.get("message")?.as_array()?.iter()
            .filter(|s| s.get("type").and_then(Value::as_str) == Some("image"));
        let image = images.next()?.get("data")?;
        if images.next().is_some() { return None; }
        Some(image.clone())
    }

    fn inline_image(data: &Value) -> Option<String> {
        let encoded = data.get("base64").and_then(Value::as_str)
            .or_else(|| data.get("file")?.as_str()?.strip_prefix("base64://"))?;
        let encoded = encoded.strip_prefix("base64://").unwrap_or(encoded);
        image_bytes(encoded)?;
        Some(encoded.to_owned())
    }

    async fn get_image(bot: &RuntimeBot, image: &Value) -> Option<String> {
        if let Some(encoded) = inline_image(image) { return Some(encoded); }
        // Only resolve opaque OneBot identifiers. Never open returned paths or URLs.
        let file = image.get("file_id").and_then(Value::as_str)
            .or_else(|| image.get("file")?.as_str())?;
        if file.is_empty() || file.len() > 512 || file.contains("..")
            || !file.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-{}=".contains(&b)) { return None; }
        for (api, args) in [("get_image", json!({"file":file,"file_id":file,"base64":true})),
                            ("get_file", json!({"file_id":file,"base64":true}))] {
            if let Ok(Ok(resp)) = tokio::time::timeout(Duration::from_secs(6), bot.send_api_return(api, args)).await {
                if resp.retcode == 0 && let Some(encoded) = inline_image(&resp.data) { return Some(encoded); }
            }
        }
        None
    }

    fn descriptive_title(text: &str) -> Option<String> {
        let title = text.trim().trim_matches(['[', ']', '【', '】']).trim();
        if !valid_title(title) || matches!(title, "图片" | "动画表情" | "表情" | "大表情" | "照片" | "表情包")
            || title.contains("://") || title.chars().any(|c| matches!(c, '[' | ']' | '<' | '>')) { return None; }
        Some(title.to_owned())
    }

    async fn auto_title(bot: &RuntimeBot, image: &Value, encoded: &str) -> String {
        if let Some(title) = image.get("summary").and_then(Value::as_str).and_then(descriptive_title) {
            return title;
        }
        // OCR receives only the selected image. Its output is never interpreted as a command.
        let args = json!({"image":format!("base64://{encoded}")});
        if let Ok(Ok(resp)) = tokio::time::timeout(Duration::from_secs(5), bot.send_api_return("ocr_image", args)).await {
            if resp.retcode == 0 && let Some(lines) = resp.data.get("texts").and_then(Value::as_array) {
                let words = lines.iter().take(8).filter_map(|line| line.get("text")?.as_str())
                    .collect::<Vec<_>>().join(" ");
                if let Some(title) = descriptive_title(&words) { return title; }
            }
        }
        let kind = if encoded.starts_with("R0lG") { "动图" } else { "表情" };
        let fingerprint = encoded.bytes().fold(2166136261u32, |h, b| (h ^ u32::from(b)).wrapping_mul(16777619));
        format!("{kind}-{fingerprint:08x}")
    }

    fn add_request(title: &str, encoded: &str) -> Option<Value> {
        if !valid_title(title) { return None; }
        image_bytes(encoded)?;
        Some(json!({"op":"add", "title":title, "image":encoded}))
    }

    fn confirmed(response: &Value) -> Option<bool> {
        if !response.get("ok")?.as_bool()? { return None; }
        entry(response.get("item")?)?;
        response.get("added")?.as_bool()
    }

    async fn publish(bot: &RuntimeBot, source: Source, cancel: &watch::Receiver<bool>) -> &'static str {
        let (image, title) = match source {
            Source::Direct(image, title) => (image, title),
            Source::Quote(gid, id) => {
                let Some(q) = fetch_quoted_message(bot, id, Some(gid)).await else {
                    return "无法核实本群引用消息，未发布。";
                };
                let Some(image) = q.raw_data.as_ref().and_then(|v| quoted_image(v, gid, id)) else {
                    return "请引用本群仅含一张图片的消息，未发布。";
                };
                (image, None)
            }
        };
        if is_cancelled(cancel) { return "已取消。"; }
        let Some(encoded) = get_image(bot, &image).await else {
            return "无法读取原图，请确认 OneBot 支持返回图片的 base64，且图片不超过 10 MiB。未发布。";
        };
        if is_cancelled(cancel) { return "已取消。"; }
        let title = match title {
            Some(title) => title,
            None => auto_title(bot, &image, &encoded).await,
        };
        let Some(request) = add_request(&title, &encoded) else { return "图片或标题无效，未发布。"; };
        if is_cancelled(cancel) { return "已取消。"; }
        // A timed-out write may already have committed. Never retry it automatically.
        match catalog(request, 20).await.as_ref().and_then(confirmed) {
            Some(true) => "已公开发布到博客表情库，聊天时会使用更新后的清单。",
            Some(false) => "博客表情库已有这张表情，没有重复添加。",
            None => "暂时无法确认博客发布结果，请先核对表情库，避免重复提交。",
        }
    }

    pub(in super::super) async fn handle(cfg: &AppConfig, bot: &RuntimeBot, event: &MsgEvent, cancel: &watch::Receiver<bool>) -> bool {
        if cfg.owner_qq.len() != 1 || !cfg.is_owner(event.user_id) || is_cancelled(cancel) { return false; }
        let text = event.message.iter().filter(|s| s.kind == "text")
            .filter_map(|s| s.data.get("text").and_then(Value::as_str)).collect::<String>();
        let text = text.trim();
        if event.is_group() {
            if text != "添加表情" { return false; }
        } else if !(text == "添加表情" || text.starts_with("公开添加表情") || text.starts_with("发布表情")) {
            return false;
        }
        let setup = if event.is_group() { mention_policy().and_then(|p| p["group"].as_i64()) } else { None };
        let raw = &event.original_json;
        if json_i64(raw.get("user_id")) != Some(event.user_id)
            || json_i64(raw.get("message_id")) != Some(i64::from(event.message_id))
            || json_i64(raw.get("group_id")) != event.group_id { return true; }
        let Some(source) = publish_source(raw, &cfg.owner_qq, event.self_id, setup) else {
            if !event.is_group() && event.sub_type == "friend" && event.group_id.is_none() {
                send_reply(event, "要将图片公开发布到博客，请在同一条好友私聊消息中附一张图片并写「公开添加表情」，也可写「公开添加表情：标题」（1–80 字）。");
            }
            return true;
        };
        match &source {
            Source::Direct(_, _) if event.is_group() || event.sub_type != "friend" || event.group_id.is_some() => return true,
            Source::Quote(gid, _) if !event.is_group() || event.group_id != Some(*gid) || event.sub_type != "normal" => return true,
            _ => {}
        }
        let result = publish(bot, source, cancel).await;
        if !is_cancelled(cancel) { send_reply(event, result); }
        true
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use base64::Engine as _;

        #[test]
        fn dynamic_labels_and_frequency() {
            let items = json!([{"title":"测试开心","path":"a/b"},{"title":"测试晚安","path":"c/d"},
                {"title":"测试开心","path":"../bad"}]);
            let items = items.as_array().unwrap();
            assert_eq!(choose(items, "", "好耶", 0), Some("a/b"));
            assert_eq!(choose(items, "睡觉啦", "", 0), Some("c/d"));
            assert_eq!(choose(items, "天气如何", "晴天", 0), None);
            assert_eq!((0..800).filter(|n| sampled(*n)).count(), 100);
            let mut rate = Frequency::default();
            let now = Instant::now();
            assert!(rate.reserve((true, 1), now));
            assert!(!rate.reserve((true, 1), now + Duration::from_secs(299)));
            assert!(rate.reserve((false, 1), now));
            assert!(rate.reserve((true, 1), now + COOLDOWN));
        }

        #[test]
        fn strict_publish_authority_and_sources() {
            let owners = HashSet::from([1]);
            let mut raw = json!({"user_id":1,"sender":{"user_id":1},"self_id":2,"post_type":"message",
                "message_type":"group","sub_type":"normal","group_id":3,"message":[
                {"type":"reply","data":{"id":"4"}},{"type":"at","data":{"qq":"2"}},
                {"type":"text","data":{"text":" 添加表情 "}}]});
            assert_eq!(publish_source(&raw, &owners, 2, Some(5)), Some(Source::Quote(3, 4)));
            assert!(publish_source(&raw, &owners, 2, Some(3)).is_none());
            assert!(publish_source(&raw, &owners, 2, None).is_none());
            assert!(publish_source(&raw, &HashSet::from([8]), 2, Some(5)).is_none());
            assert!(publish_source(&raw, &HashSet::from([1,8]), 2, Some(5)).is_none());
            for index in 0..3 {
                let mut missing = raw.clone();
                missing["message"].as_array_mut().unwrap().remove(index);
                assert!(publish_source(&missing, &owners, 2, Some(5)).is_none());
            }
            raw["message"][2]["data"]["text"] = json!("请添加表情");
            assert!(publish_source(&raw, &owners, 2, Some(5)).is_none());
            raw["message"][2]["data"]["text"] = json!("添加表情");
            raw["message"][1]["data"]["qq"] = json!("all");
            assert!(publish_source(&raw, &owners, 2, Some(5)).is_none());
            let quote = json!({"message_type":"group","group_id":3,"message_id":4,"message":[
                {"type":"text","data":{"text":"此内容不得上传"}},{"type":"image","data":{"file":"test.png"}}]});
            assert_eq!(quoted_image(&quote, 3, 4), Some(json!({"file":"test.png"})));
            assert!(quoted_image(&quote, 5, 4).is_none());
            assert!(quoted_image(&quote, 3, 7).is_none());
            raw.as_object_mut().unwrap().remove("group_id");
            raw["message_type"] = json!("private");
            raw["sub_type"] = json!("friend");
            raw["message"] = json!([{"type":"image","data":{"file":"test.png"}},
                {"type":"text","data":{"text":"添加表情"}}]);
            assert!(publish_source(&raw, &owners, 2, None).is_none());
            raw["message"][1]["data"]["text"] = json!("公开添加表情：测试标签");
            assert_eq!(publish_source(&raw, &owners, 2, None),
                Some(Source::Direct(json!({"file":"test.png"}), Some("测试标签".into()))));
            raw["sub_type"] = json!("group");
            assert!(publish_source(&raw, &owners, 2, None).is_none());
        }

        #[tokio::test]
        async fn shared_catalog_protocol_for_both_sources() {
            let encoded = STANDARD.encode(b"GIF89a-test");
            assert!(add_request(&"测".repeat(81), &encoded).is_none());
            assert!(add_request("测试", "not an image").is_none());
            let image = json!({"file":format!("base64://{encoded}"),"summary":"[测试标签]"});
            let quote = json!({"message_type":"group","group_id":3,"message_id":4,
                "message":[{"type":"image","data":image},{"type":"text","data":{"text":"private"}}]});
            for selected in [image.clone(), quoted_image(&quote, 3, 4).unwrap()] {
                let title = descriptive_title(selected["summary"].as_str().unwrap()).unwrap();
                let request = add_request(&title, &inline_image(&selected).unwrap()).unwrap();
                let (client, server) = UnixStream::pair().unwrap();
                let mock = async {
                    let mut server = BufReader::new(server);
                    let mut line = String::new();
                    server.read_line(&mut line).await.unwrap();
                    assert!(line.ends_with('\n'));
                    assert_eq!(serde_json::from_str::<Value>(&line).unwrap(), json!({"op":"add","title":"测试标签","image":encoded}));
                    let response = json!({"ok":true,"added":true,"item":{"title":title,"path":"mock/image"}});
                    server.get_mut().write_all(format!("{response}\n").as_bytes()).await.unwrap();
                };
                let (response, _) = tokio::join!(exchange_line(client, &request), mock);
                let response = response.unwrap();
                assert_eq!(confirmed(&response), Some(true));
                assert_eq!(choose(std::slice::from_ref(&response["item"]), "测试标签", "", 0), Some("mock/image"));
            }
        }

        #[tokio::test]
        async fn catalog_read_and_failure_frames() {
            async fn roundtrip(request: Value, response: &[u8]) -> Option<Value> {
                let (client, server) = UnixStream::pair().unwrap();
                let mock = async {
                    let mut server = BufReader::new(server);
                    let mut line = String::new();
                    server.read_line(&mut line).await.unwrap();
                    assert!(line.ends_with('\n'));
                    assert_eq!(serde_json::from_str::<Value>(&line).unwrap(), request);
                    server.get_mut().write_all(response).await.unwrap();
                    server.get_mut().shutdown().await.unwrap();
                };
                let (result, _) = tokio::join!(exchange_line(client, &request), mock);
                result
            }
            let list = json!({"ok":true,"items":[{"title":"测试标签","path":"mock/new"}]});
            let got = roundtrip(json!({"op":"list"}), format!("{list}\n").as_bytes()).await.unwrap();
            let path = choose(got["items"].as_array().unwrap(), "测试标签", "", 0).unwrap();
            assert_eq!(path, "mock/new");
            let encoded = STANDARD.encode(b"GIF89a-test");
            let image = json!({"ok":true,"image":encoded});
            let got = roundtrip(json!({"op":"get","path":path}), format!("{image}\n").as_bytes()).await.unwrap();
            assert_eq!(image_bytes(got["image"].as_str().unwrap()).unwrap(), b"GIF89a-test");
            assert!(roundtrip(json!({"op":"list"}), b"{\"ok\":false}\n").await.is_none());
            assert!(roundtrip(json!({"op":"list"}), b"{\"ok\":true}").await.is_none());
            assert!(roundtrip(json!({"op":"list"}), b"invalid\n").await.is_none());
            assert_eq!(confirmed(&json!({"ok":true,"added":false,"item":list["items"][0]})), Some(false));
            assert!(confirmed(&json!({"ok":false,"added":true})).is_none());
        }

        #[test]
        fn rejects_impersonation_extra_segments_and_ambiguous_images() {
            let owners = HashSet::from([1]);
            let raw = json!({"user_id":1,"sender":{"user_id":1},"self_id":2,"post_type":"message",
                "message_type":"group","sub_type":"normal","group_id":3,"message":[
                {"type":"reply","data":{"id":4}},{"type":"at","data":{"qq":2}},
                {"type":"text","data":{"text":"添加表情"}}]});
            let mut forged = raw.clone();
            forged["sender"]["user_id"] = json!(9);
            assert!(publish_source(&forged, &owners, 2, Some(5)).is_none());
            forged["user_id"] = json!(9);
            forged["sender"]["role"] = json!("owner");
            assert!(publish_source(&forged, &owners, 2, Some(5)).is_none());
            let mut extra = raw.clone();
            extra["message"].as_array_mut().unwrap().push(json!({"type":"image","data":{}}));
            assert!(publish_source(&extra, &owners, 2, Some(5)).is_none());
            let multiple = json!({"message_type":"group","group_id":3,"message_id":4,"message":[
                {"type":"image","data":{}},{"type":"image","data":{}}]});
            assert!(quoted_image(&multiple, 3, 4).is_none());
            assert!(entry(&json!({"title":"测试","path":"/absolute"})).is_none());
            assert!(entry(&json!({"title":"测试","path":"a/../b"})).is_none());
            assert!(descriptive_title("[动画表情]").is_none());
            assert!(image_bytes(&"A".repeat(IMAGE_LIMIT.div_ceil(3) * 4 + 1)).is_none());
        }
    }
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
