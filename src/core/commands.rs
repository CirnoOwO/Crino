#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Command {
    Help,
    New(Option<String>),
    List,
    Switch(String),
    ModelInfo,
    ModelSwitch(String),
    Stop(Option<String>),
    Status,
    Jobs,
    ForkSide(String),
    ForkTakeover(String),
    QueueAsk(String),
    Ask(String),
}

fn is_session_id_token(token: &str) -> bool {
    if token.is_empty() {
        return false;
    }
    if token.chars().all(|c| c.is_ascii_digit()) {
        return true;
    }
    token.len() >= 8
        && token.len() <= 36
        && token.chars().all(|c| c.is_ascii_hexdigit() || c == '-')
        && token.chars().any(|c| c.is_ascii_hexdigit())
}

pub fn parse_incoming(
    is_group: bool,
    is_at_bot: bool,
    is_reply_to_bot: bool,
    raw_text: &str,
) -> Option<Command> {
    let trimmed = raw_text.trim();
    if trimmed.is_empty() {
        return None;
    }

    if let Some(after_prefix) = strip_a_prefix(trimmed) {
        if is_group && !is_at_bot {
            return None;
        }
        let rest = after_prefix.trim();
        if rest.is_empty() || rest.eq_ignore_ascii_case("help") {
            return Some(Command::Help);
        }
        if rest.eq_ignore_ascii_case("ls") {
            return Some(Command::List);
        }
        if rest.eq_ignore_ascii_case("new") {
            return Some(Command::New(None));
        }
        if let Some(after_new) = strip_word_ci(rest, "new") {
            let prompt = after_new.trim();
            return if prompt.is_empty() {
                Some(Command::New(None))
            } else {
                Some(Command::New(Some(prompt.to_string())))
            };
        }
        if rest.eq_ignore_ascii_case("status") {
            return Some(Command::Status);
        }
        if rest.eq_ignore_ascii_case("jobs") || rest.eq_ignore_ascii_case("bg") {
            return Some(Command::Jobs);
        }
        if rest.eq_ignore_ascii_case("stop") || rest.eq_ignore_ascii_case("cancel") {
            return Some(Command::Stop(None));
        }
        if let Some(after_stop) =
            strip_word_ci(rest, "stop").or_else(|| strip_word_ci(rest, "cancel"))
        {
            let prompt = after_stop.trim();
            return if prompt.is_empty() {
                Some(Command::Stop(None))
            } else {
                Some(Command::Stop(Some(prompt.to_string())))
            };
        }
        if let Some(after_fork) =
            strip_word_ci(rest, "fork").or_else(|| strip_word_ci(rest, "side"))
        {
            let prompt = after_fork.trim();
            if !prompt.is_empty() {
                return Some(Command::ForkSide(prompt.to_string()));
            }
        }
        if let Some(after_takeover) = strip_word_ci(rest, "takeover") {
            let prompt = after_takeover.trim();
            if !prompt.is_empty() {
                return Some(Command::ForkTakeover(prompt.to_string()));
            }
        }
        if let Some(after_queue) = strip_word_ci(rest, "queue") {
            let prompt = after_queue.trim();
            if !prompt.is_empty() {
                return Some(Command::QueueAsk(prompt.to_string()));
            }
        }
        if rest.eq_ignore_ascii_case("model") {
            return Some(Command::ModelInfo);
        }
        if let Some(after_model) = strip_word_ci(rest, "model") {
            let sub = after_model.trim();
            if sub.is_empty() {
                return Some(Command::ModelInfo);
            }
            if let Some(after_switch) = strip_word_ci(sub, "switch") {
                let target = after_switch.trim();
                if target.is_empty() {
                    return Some(Command::ModelInfo);
                }
                return Some(Command::ModelSwitch(target.to_string()));
            }
        }
        if !rest.contains(char::is_whitespace) && is_session_id_token(rest) {
            return Some(Command::Switch(rest.to_string()));
        }
        return Some(Command::Ask(rest.to_string()));
    }

    if !is_group || is_at_bot || is_reply_to_bot {
        return Some(Command::Ask(trimmed.to_string()));
    }

    None
}

fn strip_a_prefix(text: &str) -> Option<&str> {
    if let Some(rest) = text.strip_prefix("/9") {
        return Some(rest.trim_start());
    }
    if text == "/a" {
        return Some("");
    }
    let rest = text.strip_prefix("/a")?;
    if rest.starts_with(char::is_whitespace) {
        Some(rest)
    } else {
        None
    }
}

fn strip_word_ci<'a>(text: &'a str, word: &str) -> Option<&'a str> {
    if text.len() < word.len() || !text.is_char_boundary(word.len()) {
        return None;
    }
    let (head, tail) = text.split_at(word.len());
    if head.eq_ignore_ascii_case(word) && tail.starts_with(char::is_whitespace) {
        Some(tail)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cirno_wake_prefix_and_direct_chat() {
        assert_eq!(parse_incoming(false, false, false, "/9"), Some(Command::Help));
        assert_eq!(parse_incoming(false, false, false, "/9新话题"), Some(Command::Ask("新话题".into())));
        assert_eq!(parse_incoming(false, false, false, "/9 new"), Some(Command::New(None)));
        assert_eq!(parse_incoming(false, false, false, "你好"), Some(Command::Ask("你好".into())));
    }

    #[test]
    fn parses_core_commands() {
        assert_eq!(parse_incoming(true, true, false, "/a new"), Some(Command::New(None)));
        assert_eq!(
            parse_incoming(true, true, false, "/a new 你好"),
            Some(Command::New(Some("你好".into())))
        );
        assert_eq!(parse_incoming(true, true, false, "/a ls"), Some(Command::List));
        assert_eq!(
            parse_incoming(true, true, false, "/a 3"),
            Some(Command::Switch("3".into()))
        );
        assert_eq!(
            parse_incoming(true, true, false, "/a 055a398f-db14-4c5f-abbb-1bf03f8120a7"),
            Some(Command::Switch("055a398f-db14-4c5f-abbb-1bf03f8120a7".into()))
        );
        assert_eq!(
            parse_incoming(true, true, false, "/a model switch flash"),
            Some(Command::ModelSwitch("flash".into()))
        );
        assert_eq!(
            parse_incoming(true, true, false, "/a model"),
            Some(Command::ModelInfo)
        );
        assert_eq!(
            parse_incoming(true, true, false, "/a 今天北京天气怎么样"),
            Some(Command::Ask("今天北京天气怎么样".into()))
        );
        // Private chat /a works without @
        assert_eq!(parse_incoming(false, false, false, "/a ls"), Some(Command::List));
        assert_eq!(parse_incoming(false, false, false, "/a stop"), Some(Command::Stop(None)));
        assert_eq!(parse_incoming(false, false, false, "/a cancel"), Some(Command::Stop(None)));
        assert_eq!(
            parse_incoming(false, false, false, "/a stop 别做了改看这个"),
            Some(Command::Stop(Some("别做了改看这个".into())))
        );
        assert_eq!(parse_incoming(true, true, false, "/a status"), Some(Command::Status));
        assert_eq!(parse_incoming(false, false, false, "/a jobs"), Some(Command::Jobs));
        assert_eq!(parse_incoming(false, false, false, "/a bg"), Some(Command::Jobs));
        assert_eq!(
            parse_incoming(false, false, false, "/a fork 顺便查下天气"),
            Some(Command::ForkSide("顺便查下天气".into()))
        );
        assert_eq!(
            parse_incoming(false, false, false, "/a side 做到哪了"),
            Some(Command::ForkSide("做到哪了".into()))
        );
        assert_eq!(
            parse_incoming(false, false, false, "/a takeover 我们先聊别的"),
            Some(Command::ForkTakeover("我们先聊别的".into()))
        );
        assert_eq!(
            parse_incoming(false, false, false, "/a queue 等会帮我看下日志"),
            Some(Command::QueueAsk("等会帮我看下日志".into()))
        );
    }

    #[test]
    fn handles_group_and_private_routing() {
        assert_eq!(parse_incoming(true, false, false, "普通群聊消息"), None);
        assert_eq!(parse_incoming(true, false, false, "/a ls"), None);
        assert_eq!(parse_incoming(true, false, true, "/a ls"), None);
        assert_eq!(parse_incoming(true, false, false, "/ask something"), None);
        assert_eq!(
            parse_incoming(true, true, false, "帮我查一下"),
            Some(Command::Ask("帮我查一下".into()))
        );
        assert_eq!(
            parse_incoming(true, false, true, "展开说说刚才那句"),
            Some(Command::Ask("展开说说刚才那句".into()))
        );
        assert_eq!(
            parse_incoming(false, false, false, "私聊直接提问"),
            Some(Command::Ask("私聊直接提问".into()))
        );
    }
}
