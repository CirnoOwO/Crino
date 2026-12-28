//! The console selects rooms, never individual rows, prompts or feature flags.
//! Preview and enqueue run the same scan under the archive lock. Only the
//! existing digest worker can send examples to the model and commit results.
use super::*;

const STALE: &str = "档案或整理设置已变化，请重新预览";
const SELECT: &str = "请选择要整理的会话";

#[derive(Clone, Copy, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Stage {
    Priority,
    Migrated,
    Done,
}

#[derive(Clone, Copy, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Uses {
    pub facts: bool,
    pub style: bool,
    // Scope any exception to the exact pre-migration carry boundary.
    pub boundary: u64,
}

#[derive(Default, Serialize)]
struct Count {
    ready: usize,
    migrated: usize,
    former: usize,
    queued: usize,
    disabled: usize,
    protected: usize,
    settled: usize,
}

// A pre-upgrade CLI migration used the last completed turn's own timestamp
// as the carry boundary. A later reset or a cleared summary cannot reopen it.
pub(super) fn legacy_cut(s: &store::Store, key: &str, t: &store::Track) -> Result<bool> {
    if t.since == 0 || t.generation > 1 {
        return Ok(false);
    }
    for hash in t.pages.iter().rev() {
        for row in s.page(key, hash)?.into_iter().rev() {
            if row.time <= t.since {
                return Ok(row.time == t.since
                    && row.messages.is_empty()
                    && row.digest_use.is_none()
                    && row.valid());
            }
        }
    }
    Ok(false)
}

// Online turns are eligible only via their original pending flags. A successful
// summary, a closed switch or a reset must not become eligible after export.
pub(super) fn permissions(
    book: &store::Book,
    r: &Row,
    since: u64,
    legacy: bool,
    pending: Option<&store::Pending>,
) -> Uses {
    let key = r.lane.summary_key();
    let prior = r.time <= since;
    if book.withdrawn.contains(&r.id)
        || book
            .notes
            .get(&key)
            .is_some_and(|n| n.manual.get(&r.id) == Some(&Stage::Done))
    {
        return Uses::default();
    }
    if let Some(p) = pending {
        if p.lane != r.lane || p.time != r.time || p.id != r.id {
            return Uses::default();
        }
        if !prior {
            return Uses {
                facts: p.facts,
                style: p.style && !r.lane.teacher,
                boundary: 0,
            };
        }
    }
    if !r.messages.is_empty() || book.protected_notes.contains(&key) {
        return Uses::default();
    }
    let allowed = r.digest_use.unwrap_or(Uses {
        facts: true,
        style: !r.lane.teacher,
        boundary: if legacy { since } else { 0 },
    });
    if prior && allowed.boundary != since {
        return Uses::default();
    }
    Uses {
        facts: allowed.facts && pending.is_none_or(|p| p.facts),
        style: allowed.style && !r.lane.teacher && pending.is_none_or(|p| p.style),
        boundary: if prior { since } else { 0 },
    }
}

pub(super) fn process(s: &mut store::Store, req: &Value, apply: bool) -> Result<Value> {
    let targets = req["scopes"].as_array().ok_or(SELECT)?;
    let imported = match req.get("migratedOnly") {
        None => false,
        Some(flag) => flag.as_bool().ok_or(SELECT)?,
    };
    let mut plan = BTreeMap::<String, Count>::new();
    for item in targets {
        let key = item.as_str().ok_or(SELECT)?;
        let room = Room::parse(key).ok_or(SELECT)?;
        if room == Room::Private(s.book.bot) || plan.insert(key.into(), Count::default()).is_some()
        {
            return Err(SELECT);
        }
    }
    if plan.is_empty() {
        return Err(SELECT);
    }
    let mut marks = Vec::new();
    let mut jobs = Vec::new();
    let mut found = BTreeSet::new();
    let mut seen = BTreeSet::new();
    for (key, t) in &s.book.tracks {
        let lane = Lane::parse(key).ok_or(store::IO)?;
        let scope = lane.room.key();
        let Some(count) = plan.get_mut(&scope) else {
            continue;
        };
        found.insert(scope);
        let rules = lane.room.rules(s.book.bot);
        let on = digest::enabled(&rules, lane.teacher);
        let facts = on && rules.on("longDigest");
        let style = on && !lane.teacher && rules.on("growth");
        let name = lane.summary_key();
        let note = s.book.notes.get(&name);
        let protected = s.book.protected_notes.contains(&name);
        marks.push(store::digest(&(
            key,
            t,
            note,
            protected,
            rules.epoch(),
            facts,
            style,
        ))?);
        if !on && !imported {
            count.disabled += t.rows;
            continue;
        }
        let legacy = legacy_cut(s, key, t)?;
        let pending = note
            .into_iter()
            .flat_map(|n| &n.pending)
            .filter(|p| p.lane == lane)
            .map(|p| (p.id.as_str(), p))
            .collect::<BTreeMap<_, _>>();
        let mut total = 0;
        for page in &t.pages {
            for row in s.page(key, page)? {
                total += 1;
                if imported && !row.messages.is_empty() {
                    continue;
                }
                if !on {
                    count.disabled += 1;
                    continue;
                }
                if !row.valid() || lane.sender == s.book.bot || s.book.withdrawn.contains(&row.id) {
                    count.protected += 1;
                    continue;
                }
                let current = pending.get(row.id.as_str()).copied();
                match note.and_then(|n| n.manual.get(&row.id)) {
                    Some(Stage::Done) => {
                        count.settled += 1;
                        continue;
                    }
                    Some(_) => {
                        count.queued += 1;
                        continue;
                    }
                    None => {}
                }
                if current.is_none() && !row.messages.is_empty() {
                    count.settled += 1;
                    continue;
                }
                let allow = permissions(&s.book, &row, t.since, legacy, current);
                if !allow.facts && !allow.style {
                    count.protected += 1;
                    continue;
                }
                let (q, a) = (facts && allow.facts, style && allow.style);
                if !q && !a {
                    count.disabled += 1;
                    continue;
                }
                if !seen.insert(row.id.clone()) {
                    return Err(store::IO);
                }
                count.ready += 1;
                count.former += usize::from(allow.boundary != 0);
                let stage = if row.messages.is_empty() {
                    count.migrated += 1;
                    Stage::Migrated
                } else {
                    Stage::Priority
                };
                jobs.push((
                    stage,
                    store::Pending {
                        id: row.id,
                        lane,
                        time: row.time,
                        facts: q,
                        style: a,
                    },
                ));
            }
        }
        if total != t.rows {
            return Err(store::IO);
        }
    }
    // Summary-only imports can be displayed but have no examples to submit.
    for key in plan.keys() {
        if !found.contains(key)
            && !["cirno", "keine"]
                .iter()
                .any(|v| s.book.notes.contains_key(&format!("{key}:{v}")))
        {
            return Err(SELECT);
        }
    }
    let bot = s.book.bot.to_string();
    let revision = store::digest(&(&bot, imported, &plan, marks, &jobs))?;
    if !apply {
        return Ok(json!({"bot":bot,"plan":plan,"revision":revision}));
    }
    if req["revision"] != revision || jobs.is_empty() {
        return Err(STALE);
    }
    let queued = jobs.len();
    for (stage, p) in jobs {
        let entry = s.book.notes.entry(p.lane.summary_key()).or_default();
        entry.manual.insert(p.id.clone(), stage);
        match stage {
            Stage::Migrated => entry.pending.push(p),
            Stage::Priority => {
                let existing = entry
                    .pending
                    .iter_mut()
                    .find(|v| v.id == p.id)
                    .ok_or(STALE)?;
                *existing = p;
            }
            Stage::Done => return Err(STALE),
        }
    }
    s.changed();
    Ok(json!({"bot":bot,"queued":queued}))
}
