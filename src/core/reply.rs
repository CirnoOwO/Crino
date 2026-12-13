//! Platform-neutral reply post-processing utilities shared across IM channels
//! (QQ, Telegram, etc.): `[[noreply]]` detection, `[[split]]` bubble splitting,
//! UTF-8 safe chunking, and light Markdown cleanup.

/// Returns true when the model explicitly requested a silent no-reply.
pub fn is_noreply_response(raw: &str) -> bool {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return false;
    }
    if trimmed == "[[noreply]]" || trimmed.eq_ignore_ascii_case("[[no_reply]]") {
        return true;
    }
    let stripped = trimmed
        .trim_matches(|c: char| matches!(c, '`' | '"' | '\'' | ' ' | '\n' | '\r' | '\t'));
    stripped == "[[noreply]]" || stripped.eq_ignore_ascii_case("[[no_reply]]")
}

/// Split a multi-bubble reply on `[[split]]` while respecting a maximum bubble count.
pub fn split_bubbles_capped(raw: &str, max_bubbles: usize) -> Vec<String> {
    let cap = max_bubbles.max(1);
    let mut parts: Vec<String> = raw
        .split("[[split]]")
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
        .collect();
    if parts.is_empty() {
        return Vec::new();
    }
    if parts.len() > cap {
        let tail = parts.split_off(cap - 1);
        parts.push(tail.join("\n"));
    }
    parts
}

/// Split text into UTF-8 safe chunks no larger than `max_chars` Unicode scalar values,
/// preferring newline boundaries when available.
pub fn split_utf8_chunks(text: &str, max_chars: usize) -> Vec<String> {
    let limit = max_chars.max(1);
    let mut chunks = Vec::new();
    let mut current = String::new();
    let mut current_len = 0usize;

    for line in text.split_inclusive('\n') {
        let line_len = line.chars().count();
        if current_len + line_len <= limit {
            current.push_str(line);
            current_len += line_len;
            continue;
        }
        if !current.is_empty() {
            chunks.push(std::mem::take(&mut current));
            current_len = 0;
        }
        if line_len <= limit {
            current.push_str(line);
            current_len = line_len;
            continue;
        }
        let mut buf = String::new();
        let mut buf_len = 0usize;
        for ch in line.chars() {
            buf.push(ch);
            buf_len += 1;
            if buf_len >= limit {
                chunks.push(std::mem::take(&mut buf));
                buf_len = 0;
            }
        }
        if !buf.is_empty() {
            current = buf;
            current_len = buf_len;
        }
    }
    if !current.is_empty() {
        chunks.push(current);
    }
    chunks
}

/// Extract standalone `[sticker:ID]` tokens and plain text segments from a bubble.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TextOrSticker<'a> {
    Text(&'a str),
    Sticker(&'a str),
}

pub fn parse_sticker_parts(input: &str) -> Vec<TextOrSticker<'_>> {
    let mut parts = Vec::new();
    let mut cursor = 0usize;
    let bytes = input.as_bytes();
    while cursor < bytes.len() {
        let Some(rel_start) = input[cursor..].find("[sticker:") else {
            let tail = &input[cursor..];
            if !tail.is_empty() {
                parts.push(TextOrSticker::Text(tail));
            }
            break;
        };
        let start = cursor + rel_start;
        if start > cursor {
            parts.push(TextOrSticker::Text(&input[cursor..start]));
        }
        let id_start = start + "[sticker:".len();
        if let Some(rel_end) = input[id_start..].find(']') {
            let end = id_start + rel_end;
            let id = input[id_start..end].trim();
            let valid = !id.is_empty()
                && id.len() <= 40
                && id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-');
            if valid {
                parts.push(TextOrSticker::Sticker(id));
                cursor = end + 1;
                continue;
            }
        }
        // Not a valid sticker token; emit '[' and advance.
        parts.push(TextOrSticker::Text(&input[start..start + 1]));
        cursor = start + 1;
    }
    parts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_noreply_and_splits_bubbles() {
        assert!(is_noreply_response("[[noreply]]"));
        assert!(is_noreply_response("  `[[noreply]]` \n"));
        assert!(!is_noreply_response("hello [[noreply]]"));

        let bubbles = split_bubbles_capped("a [[split]] b [[split]] c [[split]] d", 3);
        assert_eq!(bubbles, vec!["a", "b", "c\nd"]);
    }

    #[test]
    fn splits_utf8_chunks_safely() {
        let chunks = split_utf8_chunks("你好世界\n测试第二行\n第三行", 6);
        assert_eq!(chunks, vec!["你好世界\n", "测试第二行\n", "第三行"]);
        let long = split_utf8_chunks("一二三四五六七八九十", 4);
        assert_eq!(long, vec!["一二三四", "五六七八", "九十"]);
    }

    #[test]
    fn parses_sticker_tokens_safely() {
        assert_eq!(
            parse_sticker_parts("hi [sticker:great] ok [sticker:../bad]"),
            vec![
                TextOrSticker::Text("hi "),
                TextOrSticker::Sticker("great"),
                TextOrSticker::Text(" ok "),
                TextOrSticker::Text("["),
                TextOrSticker::Text("sticker:../bad]"),
            ]
        );
    }
}
