//! Offline inventory only. No bot, network client, model, or writer starts.
//! Only verified active bindings are eligible. Never print transcript bytes.
use super::*;
use crate::runtime::continuity;
use std::{
    fs,
    io::{BufRead, BufReader},
};

fn read(p: &Path) -> Option<Value> {
    fs::symlink_metadata(p).ok()?.is_file().then_some(())?;
    serde_json::from_slice(&fs::read(p).ok()?).ok()
}
fn positive(s: &str) -> Option<i64> {
    let n = s.parse::<i64>().ok()?;
    (n > 0 && s == n.to_string()).then_some(n)
}
fn identify(
    base: &Path,
    bot: i64,
    owner: i64,
    voices: &Value,
    entry: &Value,
    chats: &Value,
) -> Option<Lane> {
    let key = entry["chat_key"].as_str()?;
    if entry["uuid"].as_str().is_none() || chats.get(key)?["active_uuid"].as_str().is_none() {
        return None;
    }
    let (prefix, parts) = key.split_once(":qq-v2:")?;
    let pieces: Vec<_> = parts.split(':').collect();
    let [me, user, profile, "0", "0", "0", "voice-v1", epoch] = pieces.as_slice() else {
        return None;
    };
    if positive(me)? != bot {
        return None;
    }
    let sender = positive(user)?;
    if sender == bot {
        return None;
    }
    let (kind, target) = prefix.rsplit_once(':')?;
    let id = positive(target)?;
    let (room, part, branch) = match kind {
        "group" if entry["owner_only"] == false => {
            (Room::Group(id), "groups", format!("group-{id}"))
        }
        "guest:private" if entry["owner_only"] == false && sender == id && id != owner => {
            (Room::Private(id), "friends", "private".into())
        }
        "owner:private" if entry["owner_only"] == true && sender == id && id == owner => {
            (Room::Private(id), "friends", "private".into())
        }
        _ => return None,
    };
    let rev = base.join(branch).join("profile-revision.json");
    let current = if rev.try_exists().ok()? {
        read(&rev)?.as_u64()?
    } else {
        0
    };
    if current.to_string() != *profile {
        return None;
    }
    let choice = voices.get(part)?.as_object()?.get(target);
    let (voice, stamp) = match choice {
        Some(v) => (v["role"].as_str()?, v["epoch"].as_u64()?),
        None => ("cirno", 0),
    };
    if stamp.to_string() != *epoch {
        return None;
    }
    let teacher = match voice {
        "cirno" => false,
        "keine" => true,
        _ => return None,
    };
    Some(Lane {
        room,
        sender,
        teacher,
    })
}
fn discover(
    root: &Path,
    known: &BTreeMap<String, Lane>,
    result: &mut BTreeMap<String, Vec<PathBuf>>,
) -> Result<()> {
    for p in fs::read_dir(root).map_err(|_| store::IO)? {
        let p = p.map_err(|_| store::IO)?;
        let ty = p.file_type().map_err(|_| store::IO)?;
        let name = p.file_name();
        let Some(s) = name.to_str() else { continue };
        if ty.is_dir() && s.bytes().all(|b| b.is_ascii_digit()) && s.len() <= 4 {
            discover(&p.path(), known, result)?;
        } else if ty.is_file()
            && s.starts_with("rollout-")
            && let Some(stem) = s.strip_suffix(".jsonl")
            && let Some(id) = stem.get(stem.len().saturating_sub(36)..)
            && known.contains_key(id)
        {
            result.entry(id.into()).or_default().push(p.path());
        }
    }
    Ok(())
}
#[derive(Default)]
struct Turn {
    id: String,
    question: Option<String>,
    answer: Option<String>,
    bad: bool,
}
impl Turn {
    fn message(&mut self, p: &Value) -> Option<()> {
        match p["type"].as_str()? {
            "reasoning" | "configuration_update" | "additional_tools" => return Some(()),
            "message" => {}
            _ => return None,
        }
        if matches!(p["role"].as_str(), Some("developer" | "system")) {
            return Some(());
        }
        let [part] = p["content"].as_array()?.as_slice() else {
            return None;
        };
        let text = part["text"].as_str()?;
        match p["role"].as_str()? {
            "user"
                if part["type"] == "input_text"
                    && self.question.is_none()
                    && self.answer.is_none() =>
            {
                if [
                    "[引用消息",
                    "[上层引用消息",
                    "[本轮外部资料",
                    "[转发来源",
                    "[合并转发",
                    "[媒体",
                    "[图片",
                    "[音频",
                    "[视频",
                    "[附件",
                ]
                .iter()
                .any(|s| text.contains(s))
                {
                    return None;
                }
                let q = continuity::question(text)?;
                self.question = Some(q.trim().to_string());
            }
            "assistant"
                if self.question.is_some()
                    && self.answer.is_none()
                    && part["type"] == "output_text"
                    && p["phase"] == "final_answer" =>
            {
                self.answer = Some(text.into());
            }
            _ => return None,
        }
        Some(())
    }
    fn complete(self, p: &Value, lane: Lane) -> Option<Row> {
        if self.bad
            || self.id.is_empty()
            || p["turn_id"] != self.id
            || p["last_agent_message"].as_str()? != self.answer.as_deref()?
        {
            return None;
        }
        let a = self.answer?.replace("[[split]]", "\n");
        let at = p["completed_at"].as_u64()?.checked_mul(1000)?;
        Row::new(lane, at, vec![], self.question?, a.trim().into())
            .ok()
            .filter(Row::valid)
    }
}
fn collect(path: &Path, id: &str, lane: Lane) -> Option<(usize, Vec<Row>)> {
    let file = fs::File::open(path).ok()?;
    let mut lines = BufReader::new(file).lines();
    let head: Value = serde_json::from_str(&lines.next()?.ok()?).ok()?;
    if head["type"] != "session_meta" || head["payload"]["id"] != id {
        return None;
    }
    let mut turn: Option<Turn> = None;
    let mut rows = vec![];
    let mut done = 0;
    for l in lines {
        let v: Value = serde_json::from_str(&l.ok()?).ok()?;
        let p = &v["payload"];
        match (v["type"].as_str()?, p["type"].as_str()) {
            ("event_msg", Some("task_started")) => {
                turn = Some(Turn {
                    id: p["turn_id"].as_str()?.into(),
                    ..Default::default()
                })
            }
            ("event_msg", Some("task_complete")) => {
                done += 1;
                if let Some(row) = turn.take().and_then(|t| t.complete(p, lane)) {
                    rows.push(row)
                }
            }
            ("event_msg", Some("turn_aborted" | "error")) => turn = None,
            ("event_msg", Some("thread_rolled_back")) => return None,
            ("response_item", _) => {
                if let Some(t) = &mut turn
                    && t.message(p).is_none()
                {
                    t.bad = true
                }
            }
            ("session_meta", _) => return None,
            _ => {}
        }
    }
    Some((done, rows))
}
pub(super) fn scan(root: &Path) -> Result<(Value, transfer::Package)> {
    let ids = read(&root.join("ids.json")).ok_or(store::IO)?;
    let me = ids["bot"].as_str().and_then(positive).ok_or(store::IO)?;
    let owner = ids["owner"].as_str().and_then(positive).ok_or(store::IO)?;
    let base = root.join("qq-memory").join(me.to_string());
    let voices = read(&base.join("voices.json"))
        .filter(|v| v["admin"] == owner)
        .ok_or(store::IO)?;
    let state = read(&root.join("state.json")).ok_or(store::IO)?;
    let entries = state["sessions"].as_array().ok_or(store::IO)?;
    let mut known = BTreeMap::new();
    let mut earlier = BTreeSet::new();
    for e in entries {
        if let Some(lane) = identify(&base, me, owner, &voices, e, &state["chats"]) {
            let id = e["uuid"].as_str().ok_or(store::IO)?;
            let key = e["chat_key"].as_str().ok_or(store::IO)?;
            let current = &state["chats"][key]["active_uuid"];
            // Unambiguously owned older native threads may be archived, but
            // they must not cross an explicit new-conversation boundary.
            if current != id {
                if !entries.iter().any(|other| {
                    other["chat_key"] == key
                        && other["uuid"] == *current
                        && other["owner_only"] == e["owner_only"]
                }) {
                    continue;
                }
                earlier.insert(id.to_owned());
            }
            if id.len() != 36 || known.insert(id.into(), lane).is_some() {
                return Err(store::IO);
            }
        }
    }
    let mut paths = BTreeMap::new();
    discover(&root.join("sessions"), &known, &mut paths)?;
    let mut package = transfer::Package {
        version: 1,
        bot: me,
        ..Default::default()
    };
    let (mut sessions, mut completed, mut groups, mut private) = (0, 0, 0, 0);
    for (id, files) in paths {
        let [path] = files.as_slice() else { continue };
        let lane = known[&id];
        let Some((done, rows)) = collect(path, &id, lane) else {
            continue;
        };
        completed += done;
        sessions += 1;
        for row in rows {
            let track = package.threads.entry(lane.key()).or_default();
            if earlier.contains(&id) {
                track.since = track.since.max(row.time)
            }
            if track.rows.iter().any(|r| r.time == row.time) {
                continue;
            }
            match lane.room {
                Room::Group(_) => groups += 1,
                Room::Private(_) => private += 1,
            }
            track.rows.push(row);
        }
    }
    package.validate()?;
    let archive_only: usize = package
        .threads
        .values()
        .map(|t| t.rows.iter().filter(|r| r.time <= t.since).count())
        .sum();
    Ok((
        json!({"indexed":entries.len(),"verified":known.len(),"readable":sessions,"completed":completed,
        "group_pairs":groups,"private_pairs":private,"eligible":groups+private,"archive_only":archive_only,"conversations":package.threads.len()}),
        package,
    ))
}
