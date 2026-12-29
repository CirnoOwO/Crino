//! Password-encrypted export and scoped, read-only views of the summary index.
//! Plaintext question/answer pairs never cross the local socket.
//! Preview returns counts only. Selections and merges are checked again
//! against the original ciphertext and the exact destination revision.
use super::*;
use base64::{Engine as _, engine::general_purpose::STANDARD};
use ring::{aead, pbkdf2};
use std::{fs, io, num::NonZeroU32, os::unix::fs::PermissionsExt, time::Duration};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};

const HEADER: &str = "CIRNO-ARCHIVE-1.";
const INVALID: &str = "档案口令错误、文件已损坏或版本不受支持";
const BIG: &str = "单个加密文件最多 48 MiB，请按会话或日期分批导出";
const CHANGED: &str = "档案或目标数据已变化，请重新预览";
const SELECT: &str = "请选择需要的档案和会话";
const REBIND: &str = "请明确确认从原机器人绑定到当前机器人";
const MAX: usize = 48 * 1024 * 1024;
fn key(password: &str, salt: &[u8]) -> Result<aead::LessSafeKey> {
    if password.trim().chars().count() < 12 || password.len() > 512 {
        return Err("档案口令请使用至少 12 个字符，最多 512 字节");
    }
    let mut material = [0u8; 32];
    pbkdf2::derive(
        pbkdf2::PBKDF2_HMAC_SHA256,
        NonZeroU32::new(600_000).unwrap(),
        salt,
        password.as_bytes(),
        &mut material,
    );
    let result = aead::UnboundKey::new(&aead::AES_256_GCM, &material).map_err(|_| INVALID);
    material.fill(0);
    Ok(aead::LessSafeKey::new(result?))
}
fn seal(doc: &Package, password: &str) -> Result<String> {
    let mut data = serde_json::to_vec(doc).map_err(|_| INVALID)?;
    if data.len() > MAX * 3 / 4 - 128 {
        return Err(BIG);
    }
    let salt = store::random::<16>()?;
    let nonce = store::random::<12>()?;
    key(password, &salt)?
        .seal_in_place_append_tag(
            aead::Nonce::assume_unique_for_key(nonce),
            aead::Aad::from(HEADER.as_bytes()),
            &mut data,
        )
        .map_err(|_| INVALID)?;
    let mut buffer = salt.to_vec();
    buffer.extend_from_slice(&nonce);
    buffer.append(&mut data);
    Ok(format!("{HEADER}{}", STANDARD.encode(buffer)))
}
fn open(file: &str, password: &str) -> Result<Package> {
    if file.len() > MAX {
        return Err(BIG);
    }
    let mut bytes = STANDARD
        .decode(file.strip_prefix(HEADER).ok_or(INVALID)?)
        .map_err(|_| INVALID)?;
    if bytes.len() < 44 {
        return Err(INVALID);
    }
    let (salt, rest) = bytes.split_at_mut(16);
    let (nonce, body) = rest.split_at_mut(12);
    let plain = key(password, salt)?
        .open_in_place(
            aead::Nonce::try_assume_unique_for_key(nonce).map_err(|_| INVALID)?,
            aead::Aad::from(HEADER.as_bytes()),
            body,
        )
        .map_err(|_| INVALID)?;
    let package: Package = serde_json::from_slice(plain).map_err(|_| INVALID)?;
    package.validate()?;
    Ok(package)
}
#[derive(Serialize, Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub(super) struct Transcript {
    pub rows: Vec<Row>,
    pub since: u64,
}
#[derive(Serialize, Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub(super) struct Package {
    pub version: u8,
    pub bot: i64,
    pub threads: BTreeMap<String, Transcript>,
    pub notes: BTreeMap<String, Vec<String>>,
    pub habits: BTreeMap<String, Vec<Style>>,
    pub growth: BTreeMap<Style, u64>,
}
#[derive(Serialize, Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub(super) struct Selection {
    pub scopes: BTreeSet<String>,
    #[serde(default)]
    pub window: Option<[u64; 2]>,
    pub rows: bool,
    pub groups: bool,
    pub private: bool,
    pub habits: bool,
    pub growth: bool,
}
impl Selection {
    fn wants(&self, room: Room, name: &str) -> bool {
        self.scopes.contains(&room.key())
            && match name {
                "rows" => self.rows,
                "habits" => self.habits,
                "notes" => match room {
                    Room::Group(_) => self.groups,
                    Room::Private(_) => self.private,
                },
                _ => false,
            }
    }
}
#[derive(Default, Serialize)]
struct Count {
    add: usize,
    skip: usize,
    blocked: usize,
}
#[derive(Default, Serialize)]
struct Totals {
    rows: Count,
    notes: Count,
    habits: Count,
}
#[derive(Default, Serialize)]
pub(super) struct Plan {
    scopes: BTreeMap<String, Totals>,
    growth: Count,
}
impl Plan {
    fn one(&mut self, room: Room) -> &mut Totals {
        self.scopes.entry(room.key()).or_default()
    }
    fn empty(&self) -> bool {
        self.scopes.is_empty() && self.growth.add + self.growth.skip == 0
    }
}
pub(super) fn inventory(book: &store::Book) -> Result<Value> {
    let mut plan = Plan::default();
    let (mut waiting, mut delayed, mut last) = (0, 0, 0);
    let (mut queued, mut paused, mut retry) = (0usize, 0usize, 0usize);
    for (k, t) in &book.tracks {
        if t.rows > 0 {
            plan.one(Lane::parse(k).ok_or(store::IO)?.room).rows.add += t.rows;
        }
    }
    for (k, n) in &book.notes {
        let (room, teacher) = Room::summary_parts(k).ok_or(store::IO)?;
        if !n.facts.is_empty() {
            plan.one(room).notes.add += 1
        }
        if !n.habits.is_empty() {
            plan.one(room).habits.add += 1
        }
        waiting += n.pending.len();
        delayed += usize::from(n.failures != 0);
        last = last.max(n.at);
        if !n.manual.is_empty() && !n.pending.is_empty() {
            let rules = room.rules(book.bot);
            for p in n.pending.iter().filter(|p| n.manual.contains_key(&p.id)) {
                if !digest::enabled(&rules, teacher)
                    || !(p.facts && rules.on("longDigest")
                        || p.style && !teacher && rules.on("growth"))
                {
                    paused += 1;
                } else if n.failures > 0 {
                    retry += 1;
                } else {
                    queued += 1;
                }
            }
        }
    }
    plan.growth.add = book.growth.len();
    Ok(
        json!({"plan":plan,"waiting":waiting,"delayed":delayed,"last":last,"bot":book.bot.to_string(),
          "manual":{"queued":queued,"paused":paused,"retry":retry}}),
    )
}
// Never open dialogue pages or serialize a Book, Summary, Pending or Lane here.
// In particular, a group summary has no individual contributors in the response.
fn view(book: &store::Book, scope: &str) -> Result<Value> {
    let bot = book.bot.to_string();
    if scope == "growth" {
        let growth = digest::ranked_growth(book)
            .into_iter()
            .enumerate()
            .map(|(i, (style, n))| {
                json!({
                    "style":style, "count":n.to_string(), "common":i < digest::COMMON_STYLES
                })
            })
            .collect::<Vec<_>>();
        return Ok(json!({"bot":bot,"scope":scope,"growth":growth}));
    }
    let room = Room::parse(scope).ok_or(SELECT)?;
    let mut rows = [0usize; 2];
    for (k, t) in &book.tracks {
        let lane = Lane::parse(k).ok_or(store::IO)?;
        if lane.room == room {
            let total = &mut rows[usize::from(lane.teacher)];
            *total = total.checked_add(t.rows).ok_or(store::IO)?;
        }
    }
    let rules = room.rules(book.bot);
    let mut voices = Vec::new();
    for (teacher, count) in [false, true].into_iter().zip(rows) {
        let key = room.summary_key(teacher);
        let empty = store::Summary::default();
        let n = book.notes.get(&key).unwrap_or(&empty);
        let facts = digest::saved_facts(&n.facts).ok_or(store::IO)?;
        if count == 0 && facts.is_empty() && n.habits.is_empty() {
            continue;
        }
        if !digest::valid_habits(&n.habits)
            || (teacher && !n.habits.is_empty())
        {
            return Err(store::IO);
        }
        let enabled = digest::enabled(&rules, teacher);
        let summarize = enabled && rules.on("longDigest");
        let learn = enabled && !teacher && rules.on("growth");
        let waiting = n
            .pending
            .iter()
            .filter(|p| (p.facts && summarize || p.style && learn) && p.lane.summary_key() == key)
            .count();
        let entries = |prefix: &str| {
            facts
                .iter()
                .filter_map(|f| f.strip_prefix(prefix))
                .collect::<Vec<_>>()
        };
        voices.push(json!({
            "persona":if teacher { "keine" } else { "cirno" },
            "rows":count, "topics":entries("话题："), "agreements":entries("约定："),
            "habits":n.habits, "at":n.at, "waiting":waiting,
            "retry":if waiting > 0 { n.retry } else { 0 },
            "summaryOn":summarize, "habitsOn":learn
        }));
    }
    if voices.is_empty() {
        return Err("此会话暂无档案，请刷新会话列表");
    }
    Ok(json!({"bot":bot,"scope":scope,"voices":voices}))
}

impl Package {
    // A busy unrelated room must not make a migration impossible. Recheck
    // the input file and every local record that can affect this preview.
    fn revision(&self, book: &store::Book, stamp: &str) -> Result<String> {
        let tracks = self
            .threads
            .keys()
            .map(|k| (&k[..], book.tracks.get(k)))
            .collect::<Vec<_>>();
        let notes = self
            .notes
            .keys()
            .chain(self.habits.keys())
            .map(|k| (k, book.notes.get(k), book.protected_notes.contains(k)))
            .collect::<Vec<_>>();
        let growth = self
            .growth
            .keys()
            .map(|k| (k, book.growth.contains_key(k)))
            .collect::<Vec<_>>();
        let withdrawn = self
            .threads
            .values()
            .flat_map(|t| &t.rows)
            .filter(|r| book.withdrawn.contains(&r.id))
            .map(|r| &r.id)
            .collect::<Vec<_>>();
        store::digest(&(book.bot, stamp, tracks, notes, growth, withdrawn))
    }
    pub fn validate(&self) -> Result<()> {
        if self.version != 1 || self.bot <= 0 {
            return Err(INVALID);
        }
        let mut seen = BTreeSet::new();
        for (k, track) in &self.threads {
            let lane = Lane::parse(k).ok_or(INVALID)?;
            if lane.sender == self.bot
                || track.rows.is_empty()
                || track.since > millis().saturating_add(5 * 60 * 1000)
            {
                return Err(INVALID);
            }
            for r in &track.rows {
                if r.lane != lane
                    || !r.messages.is_empty()
                    || !r.valid()
                    || !seen.insert((k, r.time))
                {
                    return Err(INVALID);
                }
            }
        }
        for (k, n) in &self.notes {
            if Room::summary_parts(k).is_none_or(|(r, _)| r == Room::Private(self.bot))
                || n.is_empty()
                || !digest::valid_facts(n)
            {
                return Err(INVALID);
            }
        }
        for (k, h) in &self.habits {
            if !matches!(Room::summary_parts(k), Some((room, false)) if room!=Room::Private(self.bot))
                || h.is_empty()
                || !digest::valid_habits(h)
            {
                return Err(INVALID);
            }
        }
        if self.growth.values().any(|v| *v == 0) {
            return Err(INVALID);
        }
        Ok(())
    }
    pub(super) fn collect(s: &store::Store, sel: &Selection) -> Result<Self> {
        if sel
            .window
            .is_some_and(|[from, until]| !sel.rows || from >= until)
        {
            return Err(SELECT);
        }
        let mut doc = Self {
            version: 1,
            bot: s.book.bot,
            ..Default::default()
        };
        let mut bytes = 0;
        for (k, t) in &s.book.tracks {
            let lane = Lane::parse(k).ok_or(store::IO)?;
            let room = lane.room;
            if !sel.wants(room, "rows") || t.rows == 0 {
                continue;
            }
            let old = manual::legacy_cut(s, k, t)?;
            let active = s
                .book
                .notes
                .get(&lane.summary_key())
                .into_iter()
                .flat_map(|n| &n.pending)
                .filter(|p| p.lane == lane)
                .map(|p| (p.id.as_str(), p))
                .collect::<BTreeMap<_, _>>();
            let mut rows = vec![];
            let mut count = 0;
            for page in &t.pages {
                for mut r in s.page(k, page)? {
                    count += 1;
                    if sel
                        .window
                        .is_some_and(|[from, until]| r.time < from || r.time >= until)
                    {
                        continue;
                    }
                    if r.marked() {
                        if !r.intact() {
                            return Err(store::IO);
                        }
                        continue;
                    }
                    r.digest_use = Some(manual::permissions(
                        &s.book,
                        &r,
                        t.since,
                        old,
                        active.get(r.id.as_str()).copied(),
                    ));
                    r.messages.clear();
                    bytes += serde_json::to_vec(&r).map_err(|_| store::IO)?.len() + 1;
                    if bytes > MAX * 3 / 4 {
                        return Err(BIG);
                    }
                    rows.push(r);
                }
            }
            if count != t.rows {
                return Err(store::IO);
            }
            if rows.is_empty() {
                continue;
            }
            doc.threads.insert(
                k.clone(),
                Transcript {
                    rows,
                    since: t.since,
                },
            );
        }
        for (k, n) in &s.book.notes {
            let (room, _) = Room::summary_parts(k).ok_or(store::IO)?;
            if sel.wants(room, "notes") {
                let facts = digest::saved_facts(&n.facts).ok_or(store::IO)?;
                if !facts.is_empty() {
                    doc.notes.insert(k.clone(), facts);
                }
            }
            if sel.wants(room, "habits") && !n.habits.is_empty() {
                doc.habits.insert(k.clone(), n.habits.clone());
            }
        }
        if sel.growth {
            doc.growth = s.book.growth.clone();
        }
        if doc.threads.is_empty()
            && doc.notes.is_empty()
            && doc.habits.is_empty()
            && doc.growth.is_empty()
        {
            return Err(SELECT);
        }
        doc.validate()?;
        Ok(doc)
    }
    // Preview and commit use exactly the same conflict detection.
    pub fn merge(mut self, s: &mut store::Store, selection: Option<&Selection>) -> Result<Plan> {
        self.validate()?;
        if selection.is_some_and(|sel| sel.window.is_some()) {
            return Err(SELECT);
        }
        let wants = |room, name| selection.is_none_or(|sel| sel.wants(room, name));
        let mut plan = Plan::default();
        let mut reset = BTreeSet::new();
        for (k, t) in std::mem::take(&mut self.threads) {
            let lane = Lane::parse(&k).ok_or(INVALID)?;
            if !wants(lane.room, "rows") {
                continue;
            }
            let count = &mut plan.one(lane.room).rows;
            let mut rows = s.all(&k)?;
            let mut existing: BTreeMap<_, _> =
                rows.iter().map(|r| (r.time, r.id.clone())).collect();
            let new = !s.book.tracks.contains_key(&k);
            let cutoff = s.book.tracks.get(&k).map_or(0, |t| t.since);
            let mut written = false;
            for mut row in t.rows {
                if lane.sender == s.book.bot || s.book.withdrawn.contains(&row.id) {
                    count.blocked += 1;
                    continue;
                }
                if let Some(prev) = existing.get(&row.time) {
                    if prev == &row.id {
                        count.skip += 1
                    } else {
                        count.blocked += 1
                    }
                    continue;
                }
                // More parts from the same archive keep the same boundary.
                // Never let an older backup reopen an independent reset.
                if !new && cutoff != t.since && row.time <= cutoff.max(t.since) {
                    count.blocked += 1;
                    continue;
                }
                existing.insert(row.time, row.id.clone());
                count.add += 1;
                if selection.is_some() {
                    // An incoming backup cannot grant access across a local reset.
                    // Old exports had no record of the user's digest choices.
                    let uses = row.digest_use.get_or_insert(manual::Uses {
                        facts: true,
                        style: !lane.teacher,
                        boundary: 0,
                    });
                    if !new || uses.boundary != t.since || row.time > t.since {
                        uses.boundary = 0;
                    }
                    rows.push(row);
                    written = true;
                }
            }
            if written {
                s.replace(&k, rows)?;
                let track = s.book.tracks.get_mut(&k).ok_or(store::IO)?;
                track.restart();
                if new {
                    track.since = t.since
                }
            }
        }
        for (k, facts) in self.notes {
            let (room, _) = Room::summary_parts(&k).ok_or(INVALID)?;
            if !wants(room, "notes") {
                continue;
            }
            let count = &mut plan.one(room).notes;
            if matches!(room,Room::Private(id)if id==s.book.bot)
                || s.book.protected_notes.contains(&k)
            {
                count.blocked += 1;
                continue;
            }
            if let Some(n) = s.book.notes.get(&k).filter(|n| !n.facts.is_empty()) {
                if n.facts == facts {
                    count.skip += 1
                } else {
                    count.blocked += 1
                }
                continue;
            }
            count.add += 1;
            if selection.is_some() {
                s.book.notes.entry(k).or_default().facts = facts;
                reset.insert(room);
            }
        }
        for (k, habits) in self.habits {
            let (room, _) = Room::summary_parts(&k).ok_or(INVALID)?;
            if !wants(room, "habits") {
                continue;
            }
            let count = &mut plan.one(room).habits;
            if matches!(room,Room::Private(id)if id==s.book.bot)
                || s.book.protected_notes.contains(&k)
            {
                count.blocked += 1;
                continue;
            }
            if let Some(n) = s.book.notes.get(&k).filter(|n| !n.habits.is_empty()) {
                if n.habits == habits {
                    count.skip += 1
                } else {
                    count.blocked += 1
                }
                continue;
            }
            count.add += 1;
            if selection.is_some() {
                s.book.notes.entry(k).or_default().habits = habits;
                reset.insert(room);
            }
        }
        if selection.is_none_or(|sel| sel.growth) {
            for (style, n) in self.growth {
                if s.book.growth.contains_key(&style) {
                    plan.growth.skip += 1;
                    continue;
                }
                plan.growth.add += 1;
                if selection.is_some() {
                    s.book.growth.insert(style, n);
                    s.changed();
                }
            }
        }
        for room in reset {
            s.invalidate_room(room);
        }
        if plan.empty() {
            return Err(SELECT);
        }
        Ok(plan)
    }
}

pub(super) fn api(dir: &Path, bot: i64, req: &Value) -> Result<Value> {
    let password = || req["passphrase"].as_str().ok_or(INVALID);
    let selection =
        || serde_json::from_value::<Selection>(req["selection"].clone()).map_err(|_| SELECT);
    match req["action"].as_str() {
        Some("list") => store::with(dir, bot, |s| inventory(&s.book)),
        Some("view") => {
            let scope = req["scope"].as_str().ok_or(SELECT)?;
            store::with(dir, bot, |s| view(&s.book, scope))
        }
        Some("digestPlan" | "digestStart") => {
            let apply = req["action"] == "digestStart";
            let response = store::with(dir, bot, |s| manual::process(s, req, apply))?;
            if apply {
                digest::WAKE.notify_one()
            }
            Ok(response)
        }
        Some("export") => {
            let sel = selection()?;
            let doc = store::with(dir, bot, |s| Package::collect(s, &sel))?;
            let archive = seal(&doc, password()?)?;
            Ok(json!({"archive":archive}))
        }
        Some("preview" | "import") => {
            let file = req["archive"].as_str().ok_or(INVALID)?;
            let doc = open(file, password()?)?;
            let origin = doc.bot;
            let apply = req["action"] == "import";
            let stamp = store::tag(file.as_bytes());
            store::with(dir, bot, |s| {
                let fingerprint = doc.revision(&s.book, &stamp)?;
                let sel = if apply {
                    if req["revision"] != fingerprint || req["source"] != origin.to_string() {
                        return Err(CHANGED);
                    }
                    if origin != bot && req["bind"] != json!([origin.to_string(), bot.to_string()])
                    {
                        return Err(REBIND);
                    }
                    Some(selection()?)
                } else {
                    None
                };
                let plan = doc.merge(s, sel.as_ref())?;
                Ok(
                    json!({"bot":bot.to_string(),"source":origin.to_string(),"revision":fingerprint,"plan":plan,"applied":apply}),
                )
            })
        }
        _ => Err(SELECT),
    }
}
pub(super) async fn serve(dir: PathBuf, admin: i64, live: PathBuf) -> io::Result<()> {
    let folder = dir.join("profile-ipc");
    fs::create_dir_all(&folder)?;
    if folder.canonicalize()? != folder {
        return Err(io::Error::other("invalid IPC path"));
    }
    fs::set_permissions(&folder, fs::Permissions::from_mode(0o700))?;
    let path = folder.join("dialogue.sock");
    if path.try_exists()? {
        fs::remove_file(&path)?
    }
    let listener = tokio::net::UnixListener::bind(&path)?;
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600))?;
    loop {
        let (mut stream, _) = listener.accept().await?;
        let _ = tokio::time::timeout(Duration::from_secs(15), async {
            let mut line = String::new();
            BufReader::new((&mut stream).take((MAX + 1024 * 1024) as u64))
                .read_line(&mut line)
                .await
                .ok()?;
            if !line.ends_with('\n') {
                return None;
            }
            let req: Value = serde_json::from_str(&line).ok()?;
            drop(line);
            let state = dir.clone();
            let presence = live.clone();
            let answer = tokio::task::spawn_blocking(move || {
                let identity = fs::read(presence)
                    .ok()
                    .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                    .ok_or("机器人状态未更新")?;
                let bot = memory::console_identity(admin, &identity, &req)?;
                api(&state, bot, &req)
            })
            .await
            .ok()?;
            let response = answer
                .unwrap_or_else(|err| json!({"error":err}))
                .to_string();
            stream.write_all(response.as_bytes()).await.ok()?;
            stream.shutdown().await.ok()
        })
        .await;
    }
}
