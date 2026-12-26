use kovi::RuntimeBot;
use kovi_onebot::OnebotTrait as _;
use serde_json::Value;
use std::collections::HashSet;
use std::future::Future;
use std::pin::Pin;
use std::time::Duration;

pub const MAX_FORWARD_DEPTH: usize = 5;
const MAX_TEXT_NODES: usize = 80;
pub const MAX_PLAIN_QUOTED_CHARS: usize = 800;
pub const MAX_FORWARD_TEXT_CHARS: usize = 8000;
const FORWARD_FETCH_TIMEOUT: Duration = Duration::from_secs(6);

#[derive(Debug, Clone, PartialEq)]
pub enum ForwardRef {
    Id(String),
    Inline(Vec<Value>),
}

pub trait ForwardFetcher: Sync {
    fn fetch_forward<'a>(
        &'a self,
        id: &'a str,
    ) -> Pin<Box<dyn Future<Output = Option<Vec<Value>>> + Send + 'a>>;
}

pub struct BotForwardFetcher<'a>(pub &'a RuntimeBot);

impl ForwardFetcher for BotForwardFetcher<'_> {
    fn fetch_forward<'a>(
        &'a self,
        id: &'a str,
    ) -> Pin<Box<dyn Future<Output = Option<Vec<Value>>> + Send + 'a>> {
        Box::pin(async move {
            let trimmed = id.trim();
            if trimmed.is_empty() {
                return None;
            }
            let resp = tokio::time::timeout(FORWARD_FETCH_TIMEOUT, self.0.get_forward_msg(trimmed))
                .await
                .ok()?
                .ok()?;
            if resp.retcode != 0 {
                return None;
            }
            extract_forward_messages_array(&resp.data)
        })
    }
}

fn extract_forward_messages_array(data: &Value) -> Option<Vec<Value>> {
    let arr = data
        .get("messages")
        .or_else(|| data.get("message"))
        .and_then(|v| v.as_array())?;
    if arr.is_empty() {
        None
    } else {
        Some(arr.clone())
    }
}

fn value_as_nonempty_string(v: Option<&Value>) -> Option<String> {
    let val = v?;
    if let Some(s) = val.as_str() {
        let trimmed = s.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    } else if let Some(n) = val.as_i64() {
        return Some(n.to_string());
    }
    None
}

pub fn extract_forward_ref_from_data(data: &Value) -> Option<ForwardRef> {
    if let Some(arr) = data.get("content").and_then(|v| v.as_array()) {
        if !arr.is_empty() {
            return Some(ForwardRef::Inline(arr.clone()));
        }
    }
    let id = value_as_nonempty_string(data.get("id"))
        .or_else(|| value_as_nonempty_string(data.get("res_id")))
        .or_else(|| value_as_nonempty_string(data.get("forward_id")))?;
    Some(ForwardRef::Id(id))
}

pub fn is_view_multi_msg_xml(xml: &str) -> bool {
    xml.contains("viewMultiMsg") || xml.contains("serviceID=\"35\"") || xml.contains("serviceID='35'")
}

pub fn data_has_forward_content(data: &Value) -> bool {
    let Some(arr) = data
        .get("message")
        .or_else(|| data.get("content"))
        .and_then(|v| v.as_array())
    else {
        return false;
    };
    arr.iter().any(|seg| {
        let kind = seg.get("type").and_then(|v| v.as_str()).unwrap_or("");
        if kind == "forward" {
            return true;
        }
        if kind == "xml" {
            if let Some(xml) = seg
                .get("data")
                .and_then(|d| d.get("data"))
                .and_then(|v| v.as_str())
            {
                return is_view_multi_msg_xml(xml);
            }
        }
        false
    })
}

/// Returned only to the current chat turn. Media locators must never enter the prompt.
pub struct ForwardContent {
    pub text: String,
    pub images: std::sync::Arc<[Value]>,
    pub has_forward: bool,
}

struct ResolveBudget {
    visited: HashSet<String>,
    nodes_seen: usize,
    images: Vec<Value>,
    deadline: tokio::time::Instant,
    has_forward: bool,
}

impl ResolveBudget {
    fn finish(self, text: String) -> ForwardContent {
        let limit = if self.has_forward { MAX_FORWARD_TEXT_CHARS } else { MAX_PLAIN_QUOTED_CHARS };
        ForwardContent {
            text: clip_chars(text.replace('\0', "").trim(), limit),
            images: self.images.into(),
            has_forward: self.has_forward,
        }
    }

    async fn fetch(&self, fetcher: &dyn ForwardFetcher, id: &str) -> Option<Vec<Value>> {
        if tokio::time::Instant::now() >= self.deadline { return None; }
        tokio::time::timeout_at(self.deadline, fetcher.fetch_forward(id)).await.ok()?
    }

    fn new() -> Self {
        Self {
            visited: HashSet::new(),
            nodes_seen: 0,
            images: Vec::new(),
            deadline: tokio::time::Instant::now() + Duration::from_secs(18),
            has_forward: false,
        }
    }
}

pub async fn render_message_with_forwards(
    data: &Value,
    fetcher: &dyn ForwardFetcher,
) -> ForwardContent {
    let mut budget = ResolveBudget::new();
    let rendered = render_message_body(data, fetcher, 0, &mut budget).await;
    budget.finish(rendered)
}

pub async fn render_forward_refs(refs: &[ForwardRef], fetcher: &dyn ForwardFetcher) -> ForwardContent {
    let mut budget = ResolveBudget::new();
    let mut blocks = Vec::new();
    for fref in refs {
        budget.has_forward = true;
        let block = render_forward_ref(fref, fetcher, 0, &mut budget).await;
        if !block.trim().is_empty() {
            blocks.push(block);
        }
    }
    budget.finish(blocks.join("\n"))
}

fn render_message_body<'a>(
    data: &'a Value,
    fetcher: &'a dyn ForwardFetcher,
    depth: usize,
    budget: &'a mut ResolveBudget,
) -> Pin<Box<dyn Future<Output = String> + Send + 'a>> {
    Box::pin(async move {
        let mut out = String::new();
        let msg_val = data.get("message").or_else(|| data.get("content"));

        if let Some(arr) = msg_val.and_then(|v| v.as_array()) {
            for seg in arr {
                let kind = seg.get("type").and_then(|v| v.as_str()).unwrap_or("");
                let sdata = seg.get("data");
                match kind {
                    "text" => {
                        if let Some(t) = sdata.and_then(|d| d.get("text")).and_then(|v| v.as_str()) {
                            out.push_str(t);
                        }
                    }
                    "markdown" => {
                        if let Some(t) = sdata
                            .and_then(|d| d.get("content"))
                            .and_then(|v| v.as_str())
                        {
                            out.push_str(t);
                        }
                    }
                    "at" => {
                        if let Some(q) = value_as_nonempty_string(sdata.and_then(|d| d.get("qq"))) {
                            if q == "all" {
                                out.push_str("@全体成员 ");
                            } else {
                                out.push_str(&format!("[at:{q}] "));
                            }
                        }
                    }
                    "reply" => {
                        if let Some(d) = sdata {
                            if let Some(inner_msg) = d.get("message") {
                                let inner_txt = extract_plain_segments(inner_msg);
                                if !inner_txt.is_empty() {
                                    out.push_str(&format!(
                                        "[回复: {}] ",
                                        clip_chars(inner_txt.trim(), 80)
                                    ));
                                    continue;
                                }
                            }
                            if let Some(id) = value_as_nonempty_string(d.get("id")) {
                                out.push_str(&format!("[回复#{id}] "));
                            } else {
                                out.push_str("[回复] ");
                            }
                        }
                    }
                    "image" => {
                        let summary = sdata
                            .and_then(|d| d.get("summary"))
                            .and_then(|v| v.as_str())
                            .map(str::trim)
                            .filter(|s| !s.is_empty() && *s != "[图片]");
                        if depth > 0 {
                            // Collect only genuine segment data, never a textual [图片] or a link.
                            // Number in depth-first order, including images that fail to resolve.
                            budget.images.push(sdata.cloned().unwrap_or(Value::Null));
                            out.push_str(&format!("[转发图 {}]", budget.images.len()));
                        } else if let Some(s) = summary {
                            out.push_str(&format!("[图片:{s}]"));
                        } else {
                            out.push_str("[图片]");
                        }
                    }
                    "record" => out.push_str("[语音]"),
                    "video" => out.push_str("[视频]"),
                    "file" => {
                        let fname = sdata
                            .and_then(|d| d.get("name").or_else(|| d.get("file")))
                            .and_then(|v| v.as_str())
                            .map(str::trim)
                            .filter(|s| !s.is_empty());
                        if let Some(name) = fname {
                            out.push_str(&format!("[文件:{name}]"));
                        } else {
                            out.push_str("[文件]");
                        }
                    }
                    "face" => out.push_str(&super::format_face_segment(sdata.unwrap_or(&Value::Null))),
                    "mface" => out.push_str(&super::format_mface_segment(sdata.unwrap_or(&Value::Null))),
                    "poke" => out.push_str("[戳一戳]"),
                    "json" => {
                        out.push_str(&summarize_json_card(sdata.and_then(|d| d.get("data"))));
                    }
                    "forward" => {
                        budget.has_forward = true;
                        if let Some(fref) = sdata.and_then(extract_forward_ref_from_data) {
                            let rendered = render_forward_ref(&fref, fetcher, depth, budget).await;
                            out.push_str(&rendered);
                        } else {
                            out.push_str("[合并转发]");
                        }
                    }
                    "xml" => {
                        if let Some(xml) = sdata
                            .and_then(|d| d.get("data"))
                            .and_then(|v| v.as_str())
                        {
                            if is_view_multi_msg_xml(xml) {
                                budget.has_forward = true;
                                let rendered =
                                    render_view_multi_msg_xml(xml, fetcher, depth, budget).await;
                                out.push_str(&rendered);
                            } else {
                                out.push_str(&summarize_generic_xml(xml));
                            }
                        } else {
                            out.push_str("[XML卡片]");
                        }
                    }
                    _ => {}
                }
            }
        } else if let Some(s) = msg_val.and_then(|v| v.as_str()) {
            out.push_str(s);
        }

        let trimmed = out.trim();
        if trimmed.is_empty() {
            data.get("raw_message")
                .and_then(|v| v.as_str())
                .map(str::trim)
                .unwrap_or("")
                .to_string()
        } else {
            trimmed.to_string()
        }
    })
}

fn render_forward_ref<'a>(
    fref: &'a ForwardRef,
    fetcher: &'a dyn ForwardFetcher,
    depth: usize,
    budget: &'a mut ResolveBudget,
) -> Pin<Box<dyn Future<Output = String> + Send + 'a>> {
    Box::pin(async move {
        if depth >= MAX_FORWARD_DEPTH {
            return match fref {
                ForwardRef::Id(id) => format!("[合并转发#{id} (已达最大展开层级)]"),
                ForwardRef::Inline(_) => "[合并转发 (已达最大展开层级)]".to_string(),
            };
        }
        match fref {
            ForwardRef::Inline(nodes) => render_forward_nodes(nodes, fetcher, depth, budget).await,
            ForwardRef::Id(id) => {
                if !budget.visited.insert(id.clone()) {
                    return format!("[合并转发#{id} (重复引用已跳过)]");
                }
                match budget.fetch(fetcher, id).await {
                    Some(nodes) if !nodes.is_empty() => {
                        render_forward_nodes(&nodes, fetcher, depth, budget).await
                    }
                    _ => format!("[合并转发#{id} (未能获取内容)]"),
                }
            }
        }
    })
}

fn render_view_multi_msg_xml<'a>(
    xml: &'a str,
    fetcher: &'a dyn ForwardFetcher,
    depth: usize,
    budget: &'a mut ResolveBudget,
) -> Pin<Box<dyn Future<Output = String> + Send + 'a>> {
    Box::pin(async move {
        if depth < MAX_FORWARD_DEPTH {
            let mut candidates = Vec::new();
            if let Some(resid) = extract_xml_attr(xml, "m_resid") {
                if !resid.is_empty() {
                    candidates.push(resid);
                }
            }
            if let Some(fname) = extract_xml_attr(xml, "m_fileName") {
                if !fname.is_empty() && !candidates.contains(&fname) {
                    candidates.push(fname);
                }
            }
            for cand in candidates {
                if !budget.visited.insert(cand.clone()) {
                    return format!("[嵌套合并转发#{cand} (重复引用已跳过)]");
                }
                if let Some(nodes) = budget.fetch(fetcher, &cand).await {
                    if !nodes.is_empty() {
                        return render_forward_nodes(&nodes, fetcher, depth, budget).await;
                    }
                }
            }
        }

        // Graceful fallback: extract the embedded preview titles & summary from viewMultiMsg XML
        format_view_multi_msg_preview(xml, depth)
    })
}

fn render_forward_nodes<'a>(
    nodes: &'a [Value],
    fetcher: &'a dyn ForwardFetcher,
    depth: usize,
    budget: &'a mut ResolveBudget,
) -> Pin<Box<dyn Future<Output = String> + Send + 'a>> {
    Box::pin(async move {
        let indent = "  ".repeat(depth);
        let child_indent = "  ".repeat(depth + 1);
        let total = nodes.len();
        let mut lines = vec![format!("[合并转发 ({total}条):")];
        let mut omitted = 0usize;

        for raw_node in nodes {
            // Limit the textual transcript without dropping pictures in later nodes.
            budget.nodes_seen += 1;
            let show_text = budget.nodes_seen <= MAX_TEXT_NODES;

            let node = if raw_node.get("type").and_then(|v| v.as_str()) == Some("node") {
                raw_node.get("data").unwrap_or(raw_node)
            } else {
                raw_node
            };

            let body = render_message_body(node, fetcher, depth + 1, budget).await;
            if !show_text {
                omitted += 1;
                continue;
            }
            let (sender_id, sender_name) = extract_node_sender(node);
            let who = match sender_id {
                Some(uid) if sender_name != uid.to_string() => format!("{sender_name}({uid})"),
                Some(uid) => uid.to_string(),
                None => sender_name,
            };

            let body_display = if body.is_empty() {
                "（空消息）".to_string()
            } else {
                body
            };
            lines.push(format!("{child_indent}{who}: {body_display}"));
        }

        if omitted > 0 {
            lines.push(format!("{child_indent}...（其余 {omitted} 条文字已省略）"));
        }
        lines.push(format!("{indent}]"));
        lines.join("\n")
    })
}

fn extract_node_sender(node: &Value) -> (Option<i64>, String) {
    let sender = node.get("sender");
    let sender_id = sender
        .and_then(|s| s.get("user_id"))
        .and_then(|v| v.as_i64().or_else(|| v.as_str().and_then(|s| s.parse().ok())))
        .or_else(|| {
            node.get("user_id")
                .or_else(|| node.get("uin"))
                .and_then(|v| v.as_i64().or_else(|| v.as_str().and_then(|s| s.parse().ok())))
        });

    let sender_name = sender
        .and_then(|s| s.get("card"))
        .and_then(|v| v.as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .or_else(|| {
            sender
                .and_then(|s| s.get("nickname"))
                .and_then(|v| v.as_str())
                .map(str::trim)
                .filter(|s| !s.is_empty())
        })
        .or_else(|| {
            node.get("nickname")
                .or_else(|| node.get("name"))
                .and_then(|v| v.as_str())
                .map(str::trim)
                .filter(|s| !s.is_empty())
        })
        .map(str::to_string)
        .or_else(|| sender_id.map(|id| id.to_string()))
        .unwrap_or_else(|| "未知用户".to_string());

    (sender_id, sender_name)
}

fn extract_plain_segments(msg_val: &Value) -> String {
    if let Some(s) = msg_val.as_str() {
        return s.trim().to_string();
    }
    let Some(arr) = msg_val.as_array() else {
        return String::new();
    };
    let mut out = String::new();
    for seg in arr {
        let kind = seg.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let sdata = seg.get("data");
        match kind {
            "text" => {
                if let Some(t) = sdata.and_then(|d| d.get("text")).and_then(|v| v.as_str()) {
                    out.push_str(t);
                }
            }
            "image" => out.push_str("[图片]"),
            "face" => out.push_str(&super::format_face_segment(sdata.unwrap_or(&Value::Null))),
            "mface" => out.push_str(&super::format_mface_segment(sdata.unwrap_or(&Value::Null))),
            "forward" => out.push_str("[合并转发]"),
            _ => {}
        }
    }
    out.trim().to_string()
}

fn summarize_json_card(raw_data: Option<&Value>) -> String {
    let parsed_owned;
    let obj = match raw_data {
        Some(Value::Object(m)) => Some(m),
        Some(Value::String(s)) => {
            parsed_owned = serde_json::from_str::<Value>(s).ok();
            parsed_owned.as_ref().and_then(|v| v.as_object())
        }
        _ => None,
    };
    let Some(map) = obj else {
        return "[卡片消息]".to_string();
    };
    let prompt = map
        .get("prompt")
        .and_then(|v| v.as_str())
        .map(str::trim)
        .unwrap_or("");
    let mut title = "";
    let mut desc = "";
    if let Some(meta) = map.get("meta").and_then(|v| v.as_object()) {
        for v in meta.values() {
            if let Some(inner) = v.as_object() {
                let t = inner
                    .get("title")
                    .and_then(|x| x.as_str())
                    .map(str::trim)
                    .unwrap_or("");
                let d = inner
                    .get("desc")
                    .and_then(|x| x.as_str())
                    .map(str::trim)
                    .unwrap_or("");
                if !t.is_empty() || !d.is_empty() {
                    title = t;
                    desc = d;
                    break;
                }
            }
        }
    }
    let parts: Vec<&str> = [prompt, title, desc]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect();
    if parts.is_empty() {
        "[卡片消息]".to_string()
    } else {
        format!("[卡片: {}]", clip_chars(&parts.join(" / "), 120))
    }
}

pub fn extract_xml_attr(xml: &str, attr: &str) -> Option<String> {
    for quote in ['"', '\''] {
        let needle = format!("{attr}={quote}");
        if let Some(pos) = xml.find(&needle) {
            let start = pos + needle.len();
            if let Some(end_rel) = xml[start..].find(quote) {
                return Some(unescape_xml(&xml[start..start + end_rel]).trim().to_string());
            }
        }
    }
    None
}

fn extract_xml_tag_texts(xml: &str, tag: &str) -> Vec<String> {
    let mut out = Vec::new();
    let open_prefix = format!("<{tag}");
    let close_tag = format!("</{tag}>");
    let mut cursor = 0usize;

    while let Some(rel_start) = xml[cursor..].find(&open_prefix) {
        let tag_start = cursor + rel_start;
        let after_name = tag_start + open_prefix.len();
        let next_ch = xml[after_name..].chars().next();
        if !matches!(next_ch, Some('>' | ' ' | '\t' | '\n' | '\r' | '/')) {
            cursor = after_name;
            continue;
        }
        let Some(rel_gt) = xml[after_name..].find('>') else {
            break;
        };
        let content_start = after_name + rel_gt + 1;
        if xml[after_name..content_start - 1].trim_end().ends_with('/') {
            cursor = content_start;
            continue;
        }
        let Some(rel_close) = xml[content_start..].find(&close_tag) else {
            break;
        };
        let raw_inner = &xml[content_start..content_start + rel_close];
        let text = unescape_xml(raw_inner).trim().to_string();
        if !text.is_empty() {
            out.push(text);
        }
        cursor = content_start + rel_close + close_tag.len();
    }
    out
}

fn unescape_xml(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while let Some(amp) = rest.find('&') {
        out.push_str(&rest[..amp]);
        let after_amp = &rest[amp + 1..];
        if let Some(semi) = after_amp.find(';') {
            let entity = &after_amp[..semi];
            let decoded = match entity {
                "amp" => Some('&'),
                "lt" => Some('<'),
                "gt" => Some('>'),
                "quot" => Some('"'),
                "apos" => Some('\''),
                _ if entity.starts_with("#x") || entity.starts_with("#X") => {
                    u32::from_str_radix(&entity[2..], 16)
                        .ok()
                        .and_then(char::from_u32)
                }
                _ if entity.starts_with('#') => entity[1..].parse::<u32>().ok().and_then(char::from_u32),
                _ => None,
            };
            if let Some(ch) = decoded {
                out.push(ch);
                rest = &after_amp[semi + 1..];
                continue;
            }
        }
        out.push('&');
        rest = after_amp;
    }
    out.push_str(rest);
    out
}

fn format_view_multi_msg_preview(xml: &str, depth: usize) -> String {
    let titles = extract_xml_tag_texts(xml, "title");
    let summary = extract_xml_tag_texts(xml, "summary").into_iter().next();
    let t_sum = extract_xml_attr(xml, "tSum").filter(|s| !s.is_empty());

    let header_note = match (summary.as_deref(), t_sum.as_deref()) {
        (Some(sum), _) => format!("仅网关预览，{sum}"),
        (None, Some(n)) => format!("仅网关预览，共{n}条"),
        (None, None) => "仅网关预览".to_string(),
    };

    if titles.is_empty() {
        return format!("[嵌套合并转发({header_note})]");
    }

    let indent = "  ".repeat(depth);
    let child_indent = "  ".repeat(depth + 1);
    let mut lines = vec![format!("[嵌套合并转发({header_note}):")];
    for t in titles {
        lines.push(format!("{child_indent}{t}"));
    }
    lines.push(format!("{indent}]"));
    lines.join("\n")
}

fn summarize_generic_xml(xml: &str) -> String {
    if let Some(brief) = extract_xml_attr(xml, "brief").filter(|s| !s.is_empty()) {
        return format!("[XML卡片: {}]", clip_chars(&brief, 80));
    }
    if let Some(title) = extract_xml_tag_texts(xml, "title").into_iter().next() {
        return format!("[XML卡片: {}]", clip_chars(&title, 80));
    }
    "[XML卡片]".to_string()
}

fn clip_chars(s: &str, max_chars: usize) -> String {
    let mut clipped: String = s.chars().take(max_chars).collect();
    if s.chars().count() > max_chars {
        clipped.push_str("...");
    }
    clipped
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    struct MockFetcher {
        forwards: HashMap<String, Vec<Value>>,
    }

    impl ForwardFetcher for MockFetcher {
        fn fetch_forward<'a>(
            &'a self,
            id: &'a str,
        ) -> Pin<Box<dyn Future<Output = Option<Vec<Value>>> + Send + 'a>> {
            let res = self.forwards.get(id).cloned();
            Box::pin(async move { res })
        }
    }

    #[tokio::test]
    async fn keeps_forward_order_and_scope() {
        use serde_json::json;
        let inner = json!({"message":[
            {"type":"image","data":{"file":"animated.gif"}},
            {"type":"forward","data":{"id":"again"}}
        ]});
        let fetcher = MockFetcher { forwards: HashMap::from([("again".into(), vec![inner])]) };
        let msg = json!({"message":[
            {"type":"image","data":{"file":"outer.png"}},
            {"type":"forward","data":{"content":[{"type":"node","data":{"content":[
                {"type":"text","data":{"text":"只是文字 [图片]"}},
                {"type":"image","data":{"file":"one.png"}},
                {"type":"forward","data":{"id":"again"}},
                {"type":"image","data":{"file":"last.png"}}
            ]}}]}}
        ]});
        let rendered = render_message_with_forwards(&msg, &fetcher).await;
        let files: Vec<_> = rendered.images.iter().map(|d| d["file"].as_str().unwrap()).collect();
        assert_eq!(files, ["one.png", "animated.gif", "last.png"]);
        assert!(rendered.text.contains("[转发图 3]") && rendered.text.contains("重复引用已跳过"));
        assert!(!rendered.text.contains(".gif"));
    }

    #[tokio::test]
    async fn images_outlive_text_clipping() {
        use serde_json::json;
        let node = json!({"message":[{"type":"image","data":{"file":"sample.png"}}]});
        let fetcher = MockFetcher { forwards: HashMap::new() };
        let n = MAX_TEXT_NODES + 3;
        let refs = [ForwardRef::Inline(vec![node; n])];
        let content = render_forward_refs(&refs, &fetcher).await;
        assert_eq!(content.images.len(), n);
        assert!(content.text.contains("文字已省略"));
    }

    #[tokio::test]
    async fn expands_recursive_forwards_via_api_and_inline() {
        let mut map = HashMap::new();
        map.insert(
            "outer-id".to_string(),
            vec![
                serde_json::json!({
                    "user_id": 1001,
                    "sender": { "user_id": 1001, "nickname": "Alice", "card": "" },
                    "message": [{ "type": "text", "data": { "text": "外层第一条" } }]
                }),
                serde_json::json!({
                    "user_id": 1002,
                    "sender": { "user_id": 1002, "nickname": "Bob", "card": "群友Bob" },
                    "message": [{ "type": "forward", "data": { "id": "inner-id" } }]
                }),
            ],
        );
        map.insert(
            "inner-id".to_string(),
            vec![
                serde_json::json!({
                    "user_id": 1003,
                    "sender": { "user_id": 1003, "nickname": "Carol" },
                    "message": [
                        { "type": "text", "data": { "text": "里层消息" } },
                        {
                            "type": "forward",
                            "data": {
                                "content": [
                                    {
                                        "type": "node",
                                        "data": {
                                            "user_id": 1004,
                                            "nickname": "Dave",
                                            "content": [{ "type": "text", "data": { "text": "第三层内联消息" } }]
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                }),
            ],
        );
        let fetcher = MockFetcher { forwards: map };

        let msg_data = serde_json::json!({
            "message": [{ "type": "forward", "data": { "id": "outer-id" } }]
        });
        let ForwardContent { text, has_forward: has_fwd, .. } = render_message_with_forwards(&msg_data, &fetcher).await;
        assert!(has_fwd);
        assert!(text.contains("Alice(1001): 外层第一条"));
        assert!(text.contains("群友Bob(1002): [合并转发 (1条):"));
        assert!(text.contains("Carol(1003): 里层消息"));
        assert!(text.contains("Dave(1004): 第三层内联消息"));
    }

    #[tokio::test]
    async fn prevents_infinite_recursion_on_cyclic_forwards() {
        let mut map = HashMap::new();
        map.insert(
            "loop-a".to_string(),
            vec![serde_json::json!({
                "user_id": 1,
                "sender": { "nickname": "A" },
                "message": [{ "type": "forward", "data": { "id": "loop-b" } }]
            })],
        );
        map.insert(
            "loop-b".to_string(),
            vec![serde_json::json!({
                "user_id": 2,
                "sender": { "nickname": "B" },
                "message": [{ "type": "forward", "data": { "id": "loop-a" } }]
            })],
        );
        let fetcher = MockFetcher { forwards: map };

        let msg_data = serde_json::json!({
            "message": [{ "type": "forward", "data": { "id": "loop-a" } }]
        });
        let ForwardContent { text, has_forward: has_fwd, .. } = render_message_with_forwards(&msg_data, &fetcher).await;
        assert!(has_fwd);
        assert!(text.contains("重复引用已跳过"));
    }

    #[tokio::test]
    async fn handles_view_multi_msg_xml_expand_and_preview_fallback() {
        let real_xml = r##"<?xml version='1.0' encoding='UTF-8' standalone="yes"?> <msg serviceID="35" templateID="1" action="viewMultiMsg" brief="[聊天记录]" m_fileName="a7b73db7-6782-42ad-88aa-98367ec898af" m_resid="" tSum="9" flag="3"><item layout="1"> <title color="#000000" size="34">Alice和Bob的聊天记录</title><title color="#777777" size="26">Alice: 好，那我问你 &amp; 测试</title><title color="#777777" size="26">Bob: 饭</title> <hr></hr> <summary color="#808080">查看9条转发消息</summary></item> <source name="Alice和Bob的聊天记录"></source> </msg>"##;

        // Case 1: gateway returns empty -> graceful XML preview fallback
        let empty_fetcher = MockFetcher {
            forwards: HashMap::new(),
        };
        let xml_msg = serde_json::json!({
            "message": [{ "type": "xml", "data": { "data": real_xml, "resid": 35 } }]
        });
        let ForwardContent { text: fallback, has_forward: has_fwd, .. } = render_message_with_forwards(&xml_msg, &empty_fetcher).await;
        assert!(has_fwd);
        assert!(fallback.contains("查看9条转发消息"));
        assert!(fallback.contains("Alice: 好，那我问你 & 测试"));
        assert!(fallback.contains("Bob: 饭"));

        // Case 2: gateway resolves m_fileName -> full recursive expansion
        let mut map = HashMap::new();
        map.insert(
            "a7b73db7-6782-42ad-88aa-98367ec898af".to_string(),
            vec![serde_json::json!({
                "user_id": 999,
                "sender": { "nickname": "随波逐流的鱼" },
                "message": [{ "type": "text", "data": { "text": "完整展开后的内容" } }]
            })],
        );
        let full_fetcher = MockFetcher { forwards: map };
        let ForwardContent { text: expanded, .. } = render_message_with_forwards(&xml_msg, &full_fetcher).await;
        assert!(expanded.contains("完整展开后的内容"));
        assert!(!expanded.contains("仅网关预览"));
    }
}
