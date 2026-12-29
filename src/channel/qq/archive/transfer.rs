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
pub(super) async fn serve(
    dir: PathBuf, admin: i64, live: PathBuf, runtime: std::sync::Arc<super::super::RuntimeBot>,
) -> io::Result<()> {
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
            let answer = if matches!(req["action"].as_str(),Some("groupPlan"|"groupApply"|"groupLinks"|"groupPause")) {
                groups::run(state,admin,presence,&runtime,req).await
            } else {
                tokio::task::spawn_blocking(move || {
                    let identity = fs::read(presence)
                        .ok()
                        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                        .ok_or("机器人状态未更新")?;
                    let bot = memory::console_identity(admin, &identity, &req)?;
                    api(&state, bot, &req)
                })
                .await
                .ok()?
            };
            let response = answer
                .unwrap_or_else(|err| json!({"error":err}))
                .to_string();
            stream.write_all(response.as_bytes()).await.ok()?;
            stream.shutdown().await.ok()
        })
        .await;
    }
}

// Group-to-group copies are local. No decrypted export or list of members
// crosses the admin socket. QQ supplies the roster, never the browser.
pub(super) mod groups {
    use super::*;
    use crate::channel::qq::{RuntimeBot, extensions, json_i64};
    use store::{Edit, IO, optional_file, profile_dir};
    const ROSTER: &str = "无法核实群成员，请刷新通讯录后重试";
    const MISSING: &str = "没有这两个群之间可撤销的复制记录";
    const STALE: &str = "群成员或档案有变化，请重新预览";
    #[derive(Serialize, Clone, Copy)]
    pub(in crate::channel::qq::archive) struct Route {
        pub from: i64,
        pub to: i64,
        pub undo: bool,
        pub former: bool,
    }
    type Members = BTreeSet<i64>;
    #[derive(Serialize)]
    pub(in crate::channel::qq::archive) struct Audience {
        pub original: Option<Members>,
        pub current: Members,
    }
    #[derive(Default, Serialize)]
    struct PlanCounts {
        matched: usize,
        outside: usize,
        profiles: Count,
        candidates: usize,
        notes: Count,
        habits: Count,
        rows: Count,
        former: Count,
    }
    impl PlanCounts {
        fn total(&self) -> usize {
            self.profiles.add + self.notes.add + self.habits.add + self.rows.add + self.former.add
        }
    }
    #[derive(Default, Serialize, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Batch {
        #[serde(default, skip_serializing_if = "no")]
        automatic: bool,
        // A missing prior fingerprint means there was no candidate file.
        profiles: BTreeMap<i64, (Option<String>, String)>,
        notes: BTreeMap<String, String>,
        habits: BTreeMap<String, String>,
        rows: BTreeMap<String, BTreeMap<String, bool>>,
        created: BTreeMap<String, u64>,
        extended: BTreeMap<String, u64>,
    }
    #[derive(Serialize, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Log {
        bot: i64,
        source: i64,
        target: i64,
        batches: Vec<Batch>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        follow: Option<Follow>,
    }
    // Only a previously approved local copy can become a standing rule.
    // The wait list pins source data at opt-in. It contains no QQ roster,
    // message text, credentials or model histories.
    #[derive(Serialize, Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Follow {
        owner: i64,
        enabled: bool,
        former: bool,
        generation: u64,
        remaining: BTreeMap<String, String>,
    }
    #[derive(Clone, Copy, Serialize)]
    pub(in crate::channel::qq::archive) enum Action {
        Manual,
        Enable(i64),
        Sweep(i64, u64),
    }
    const LINK: &str = "请先完成一次手动复制，再为原群留档开启自动补档";
    const REJOIN: &str = "来源群仍在通讯录中，自动补档只适用于已退出的原群";
    fn no(value: &bool) -> bool {
        !value
    }

    impl Log {
        fn load(s: &store::Store, from: i64, to: i64) -> Result<Self> {
            let bot = s.book.bot;
            let item = match s.receipt(from, to)? {
                Some(data) => serde_json::from_slice::<Self>(&data).map_err(|_| IO)?,
                None => Self {
                    bot,
                    source: from,
                    target: to,
                    batches: vec![],
                    follow: None,
                },
            };
            if (item.bot, item.source, item.target) != (bot, from, to) {
                return Err(IO);
            }
            Ok(item)
        }
        fn bytes(&self) -> Result<Vec<u8>> {
            serde_json::to_vec(self).map_err(|_| IO)
        }
        fn owned(&self, owner: i64) -> Result<()> {
            if owner <= 0 || self.follow.as_ref().is_some_and(|r| r.owner != owner) {
                return Err(STALE);
            }
            Ok(())
        }
        fn has_manual(&self) -> bool {
            self.batches.iter().any(|b| !b.automatic)
        }
        fn member_key(&self, id: i64) -> Result<String> {
            store::digest(&(self.bot, self.source, self.target, id))
        }
        fn exclude(&mut self, members: &Members) -> Result<()> {
            if self.follow.is_some() {
                for &uid in members {
                    let key = self.member_key(uid)?;
                    if let Some(r) = self.follow.as_mut() {
                        r.remaining.remove(&key);
                    }
                }
            }
            Ok(())
        }
        fn member_stamp(
            &self,
            s: &store::Store,
            src: &Path,
            uid: i64,
            epoch: u64,
        ) -> Result<String> {
            let lane = |teacher| {
                Lane {
                    room: Room::Group(self.source),
                    sender: uid,
                    teacher,
                }
                .key()
            };
            let p = optional_file(&profile(src, uid))?
                .as_deref()
                .map(store::tag);
            store::digest(&(
                epoch,
                p,
                s.book.tracks.get(&lane(false)),
                s.book.tracks.get(&lane(true)),
            ))
        }
        fn activate(
            &mut self,
            s: &store::Store,
            src: &Path,
            route: Route,
            owner: i64,
            epoch: u64,
        ) -> Result<()> {
            self.owned(owner)?;
            if !self.has_manual() {
                return Err(LINK);
            }
            if let Some(r) = self.follow.as_mut() {
                if r.enabled {
                    return Err(STALE);
                }
                r.former = route.former;
                r.enabled = true;
                return Ok(());
            }
            let mut members = file_members(src)?;
            for (key, t) in &s.book.tracks {
                let lane = Lane::parse(key).ok_or(IO)?;
                if lane.room == Room::Group(route.from) && t.rows > 0 {
                    members.insert(lane.sender);
                }
            }
            members.remove(&self.bot);
            for b in &self.batches {
                for id in b.profiles.keys() {
                    members.remove(id);
                }
                for k in b.rows.keys() {
                    members.remove(&Lane::parse(k).ok_or(IO)?.sender);
                }
            }
            let mut remaining = BTreeMap::new();
            for uid in members {
                remaining.insert(
                    self.member_key(uid)?,
                    self.member_stamp(s, src, uid, epoch)?,
                );
            }
            self.follow = Some(Follow {
                owner,
                enabled: true,
                former: route.former,
                generation: 0,
                remaining,
            });
            Ok(())
        }
        fn arrivals(
            &self,
            s: &store::Store,
            src: &Path,
            current: &Members,
            epoch: u64,
        ) -> Result<Members> {
            let r = self.follow.as_ref().ok_or(LINK)?;
            let mut matched = Members::new();
            for &uid in current {
                if let Some(saved) = r.remaining.get(&self.member_key(uid)?) {
                    if *saved == self.member_stamp(s, src, uid, epoch)? {
                        matched.insert(uid);
                    }
                }
            }
            Ok(matched)
        }
    }

    pub(in crate::channel::qq::archive) fn pause(
        s: &store::Store,
        owner: i64,
        from: i64,
        to: i64,
    ) -> Result<()> {
        let mut log = Log::load(s, from, to)?;
        log.owned(owner)?;
        let r = log.follow.as_mut().ok_or(LINK)?;
        r.enabled = false;
        s.save_receipt(from, to, &log.bytes()?)
    }
    pub(in crate::channel::qq::archive) fn links(s: &store::Store, owner: i64) -> Result<Value> {
        let mut entries = vec![];
        for (from, to) in s.routes()? {
            let log = Log::load(s, from, to)?;
            if !log.has_manual() || log.owned(owner).is_err() {
                continue;
            }
            let rule = &log.follow;
            let active = rule.as_ref().is_some_and(|r| r.enabled);
            entries.push(json!({
                "source":Room::Group(from).key(),"target":Room::Group(to).key(),
                "state":if active{"on"}else if rule.is_some(){"paused"}else{"off"},
                "former":rule.as_ref().is_some_and(|r|r.former),
                "batches":log.batches.iter().filter(|b|b.automatic).count(),
                "recent":log.batches.last().is_some_and(|b|b.automatic)
            }));
        }
        Ok(json!({"bot":s.book.bot.to_string(),"links":entries}))
    }

    static WAKE: tokio::sync::Notify = tokio::sync::Notify::const_new();
    static ARRIVALS: std::sync::Mutex<Members> = std::sync::Mutex::new(Members::new());
    pub(in crate::channel::qq::archive) fn arrived(g: i64) {
        if g > 0
            && let Ok(mut set) = ARRIVALS.lock()
            && set.insert(g)
        {
            WAKE.notify_one();
        }
    }
    fn local_identity(live: &Path, admin: i64) -> Result<i64> {
        let data: Value =
            serde_json::from_slice(&fs::read(live).map_err(|_| ROSTER)?).map_err(|_| ROSTER)?;
        memory::console_identity(admin, &data, &data)
    }
    fn setup_group() -> Result<i64> {
        extensions::mention_policy()
            .and_then(|x| x["group"].as_i64())
            .filter(|g| *g > 0)
            .ok_or(ROSTER)
    }
    pub(in crate::channel::qq::archive) fn targets(
        s: &store::Store,
        owner: i64,
        setup: i64,
        filter: Option<Members>,
    ) -> Result<Vec<(Route, u64)>> {
        let mut list = vec![];
        for (from, to) in s.routes()? {
            if from == setup || to == setup || filter.as_ref().is_some_and(|ids| !ids.contains(&to))
            {
                continue;
            }
            let log = Log::load(s, from, to)?;
            if let Some(r) = log.follow.as_ref()
                && r.owner == owner
                && r.enabled
                && !r.remaining.is_empty()
                && log.has_manual()
            {
                list.push((
                    Route {
                        from,
                        to,
                        undo: false,
                        former: r.former,
                    },
                    r.generation,
                ));
            }
        }
        Ok(list)
    }

    async fn sweep(
        state: &Path,
        admin: i64,
        live: &Path,
        runtime: &RuntimeBot,
        filter: Option<Members>,
    ) -> Result<()> {
        let bot = local_identity(live, admin)?;
        let setup = setup_group()?;
        let root = state.to_owned();
        let routes = tokio::task::spawn_blocking(move || {
            store::with(&root, bot, |s| targets(s, admin, setup, filter))
        })
        .await
        .map_err(|_| IO)??;
        let mut failed = false;
        for (pair, generation) in routes {
            let Ok(audience) = audience(runtime, bot, pair, true).await else {
                failed = true;
                continue;
            };
            let root = state.to_owned();
            let presence = live.to_owned();
            let start = std::time::Instant::now();
            let result = tokio::task::spawn_blocking(move || {
                store::with(&root, bot, |s| {
                    let _lock = memory::group_guard()?;
                    if local_identity(&presence, admin)? != bot
                        || setup_group()? != setup
                        || start.elapsed() > Duration::from_secs(5)
                    {
                        return Err(STALE);
                    }
                    perform(&root, s, pair, audience, None, Action::Sweep(admin, generation))
                })
            })
            .await
            .map_err(|_| IO)?;
            if result.is_err() {
                failed = true;
            }
        }
        if failed { Err(ROSTER) } else { Ok(()) }
    }

    // Notices wake a scan only. Never accept a notice as proof of membership.
    // The periodic pass runs even if another room has a steady stream of joins.
    pub(in crate::channel::qq::archive) async fn scheduler(
        state: PathBuf,
        admin: i64,
        live: PathBuf,
        runtime: std::sync::Arc<RuntimeBot>,
    ) {
        use tokio::time::{Instant, sleep, sleep_until};
        let mut due = Instant::now() + Duration::from_secs(3);
        loop {
            tokio::select! {
                _=sleep_until(due)=>{},
                _=WAKE.notified()=>sleep(Duration::from_secs(2)).await,
            }
            let ids = ARRIVALS
                .lock()
                .map(|mut set| std::mem::take(&mut *set))
                .unwrap_or_default();
            let full = Instant::now() >= due;
            if !full && ids.is_empty() {
                continue;
            }
            let filter = (!full).then_some(ids);
            let checked = sweep(&state, admin, &live, &runtime, filter).await;
            if full {
                due = Instant::now() + Duration::from_secs(600);
            }
            if checked.is_err() {
                due = due.min(Instant::now() + Duration::from_secs(60));
            }
        }
    }

    pub(in crate::channel::qq::archive) fn parse(req: &Value, setup: i64) -> Result<Route> {
        let group = |k: &str| match req[k].as_str().and_then(Room::parse) {
            Some(Room::Group(g)) if setup > 0 && g != setup => Ok(g),
            _ => Err(SELECT),
        };
        let from = group("source")?;
        let to = group("target")?;
        let undo = req["undo"].as_bool().ok_or(SELECT)?;
        let former = req["former"].as_bool().ok_or(SELECT)?;
        if from == to || (undo && former) {
            return Err(SELECT);
        }
        Ok(Route {
            from,
            to,
            undo,
            former,
        })
    }
    pub(in crate::channel::qq::archive) fn members(
        data: &Value,
        group: i64,
        bot: i64,
    ) -> Result<Members> {
        let mut ids = Members::new();
        for row in data.as_array().ok_or(ROSTER)? {
            let uid = json_i64(row.get("user_id"))
                .filter(|u| *u > 0)
                .ok_or(ROSTER)?;
            if json_i64(row.get("group_id")) != Some(group) || !ids.insert(uid) {
                return Err(ROSTER);
            }
        }
        if !ids.remove(&bot) {
            return Err(ROSTER);
        }
        Ok(ids)
    }
    async fn lookup(runtime: &RuntimeBot, action: &'static str, params: Value) -> Result<Value> {
        let r = tokio::time::timeout(
            Duration::from_secs(4),
            runtime.send_api_return(action, params),
        )
        .await
        .map_err(|_| ROSTER)?
        .map_err(|_| ROSTER)?;
        if r.retcode != 0 {
            return Err(ROSTER);
        }
        Ok(r.data)
    }
    async fn roster(runtime: &RuntimeBot, group: i64, bot: i64, count: usize) -> Result<Members> {
        let list = lookup(
            runtime,
            "get_group_member_list",
            memory::roster_query(group),
        )
        .await?;
        let set = members(&list, group, bot)?;
        if set.len() + 1 != count {
            return Err(ROSTER);
        }
        Ok(set)
    }
    pub(super) async fn run(
        state: PathBuf,
        admin: i64,
        live: PathBuf,
        runtime: &RuntimeBot,
        req: Value,
    ) -> Result<Value> {
        let identity = || -> Result<i64> {
            let data = fs::read(&live).map_err(|_| ROSTER)?;
            memory::console_identity(
                admin,
                &serde_json::from_slice(&data).map_err(|_| ROSTER)?,
                &req,
            )
        };
        let bot = identity()?;

        let setup = setup_group()?;
        if req["action"] == "groupLinks" {
            return tokio::task::spawn_blocking(move || {
                store::with(&state, bot, |s| links(s, admin))
            })
            .await
            .map_err(|_| IO)?;
        }
        if req["action"] == "groupPause" {
            let mut selection = req.clone();
            selection["undo"] = json!(false);
            selection["former"] = json!(false);
            let pair = parse(&selection, setup)?;
            return tokio::task::spawn_blocking(move || {
                store::with(&state, bot, |s| {
                    pause(s, admin, pair.from, pair.to)?;
                    Ok(json!({"bot":bot.to_string(),"paused":true}))
                })
            })
            .await
            .map_err(|_| IO)?;
        }
        let pair = parse(&req, setup)?;
        let action = match req.get("follow") {
            None => Action::Manual,
            Some(Value::Bool(true)) if !pair.undo => Action::Enable(admin),
            _ => return Err(SELECT),
        };
        let audience = audience(runtime, bot, pair, !matches!(action, Action::Manual)).await?;
        if identity()? != bot {
            return Err(STALE);
        }
        let start = std::time::Instant::now();
        tokio::task::spawn_blocking(move || {
            let apply = if req["action"] == "groupApply" {
                Some(req["revision"].as_str().ok_or(STALE)?)
            } else {
                None
            };
            store::with(&state, bot, |s| {
                let _lock = memory::group_guard()?;
                if start.elapsed() > Duration::from_secs(5)
                    || setup_group()? != setup
                    || local_identity(&live, admin)? != bot
                {
                    return Err(STALE);
                }
                perform(&state, s, pair, audience, apply, action)
            })
        })
        .await
        .map_err(|_| IO)?
    }
    async fn audience(
        runtime: &RuntimeBot,
        bot: i64,
        pair: Route,
        retired: bool,
    ) -> Result<Audience> {
        let list = lookup(runtime, "get_group_list", json!({"no_cache":true})).await?;
        let mut joined = BTreeMap::new();
        for row in list.as_array().filter(|g| !g.is_empty()).ok_or(ROSTER)? {
            let g = json_i64(row.get("group_id"))
                .filter(|id| *id > 0)
                .ok_or(ROSTER)?;
            if (g == pair.from || g == pair.to)
                && joined
                    .insert(
                        g,
                        json_i64(row.get("member_count"))
                            .filter(|n| *n > 0)
                            .ok_or(ROSTER)? as usize,
                    )
                    .is_some()
            {
                return Err(ROSTER);
            }
        }
        let to = *joined.get(&pair.to).ok_or(ROSTER)?;
        // An archived source is allowed only when absent from the fresh list.
        // A failed fetch of an active group must not widen the transfer.
        if retired && joined.contains_key(&pair.from) {
            return Err(REJOIN);
        }
        let original = match joined.get(&pair.from) {
            Some(&size) => Some(roster(runtime, pair.from, bot, size).await?),
            None => None,
        };
        let current = roster(runtime, pair.to, bot, to).await?;
        Ok(Audience { original, current })
    }
    fn epoch(folder: &Path) -> Result<u64> {
        optional_file(&folder.join("profile-revision.json"))?
            .map(|v| serde_json::from_slice(&v).map_err(|_| IO))
            .transpose()
            .map(|n| n.unwrap_or(0))
    }
    fn profile(folder: &Path, uid: i64) -> PathBuf {
        folder.join(format!("profile-{uid}.json"))
    }
    fn file_members(folder: &Path) -> Result<Members> {
        let mut ids = Members::new();
        if folder.try_exists().map_err(|_| IO)? {
            for file in fs::read_dir(folder).map_err(|_| IO)? {
                let name = file.map_err(|_| IO)?.file_name();
                if let Some(uid) = name
                    .to_str()
                    .and_then(|s| s.strip_prefix("profile-"))
                    .and_then(|s| s.strip_suffix(".json"))
                    .and_then(|s| s.parse::<i64>().ok())
                    .filter(|x| *x > 0)
                {
                    ids.insert(uid);
                }
            }
        }
        Ok(ids)
    }
    #[derive(Default)]
    struct Changes {
        plan: PlanCounts,
        batch: Batch,
        profiles: BTreeMap<i64, Edit>,
        rows: BTreeMap<String, Vec<Row>>,
        notes: BTreeMap<String, store::Summary>,
    }
    fn signature<T: Serialize>(at: u64, values: &T) -> Result<String> {
        store::digest(&(at, values))
    }
    fn merge_field<T: Serialize + Eq>(
        key: &str,
        at: u64,
        from: Vec<T>,
        to: &mut Vec<T>,
        protected: bool,
        count: &mut Count,
        hashes: &mut BTreeMap<String, String>,
    ) -> Result<()> {
        if !from.is_empty() {
            if protected {
                count.blocked += 1;
            } else if *to == from {
                count.skip += 1;
            } else if !to.is_empty() {
                count.blocked += 1;
            } else {
                *to = from;
                hashes.insert(key.to_owned(), signature(at, to)?);
                count.add += 1;
            }
        }
        Ok(())
    }
    fn undo_field<T: Serialize>(
        key: &str,
        at: u64,
        to: &mut Vec<T>,
        count: &mut Count,
        hashes: &BTreeMap<String, String>,
    ) -> Result<bool> {
        if let Some(tag) = hashes.get(key) {
            if to.is_empty() {
                count.skip += 1;
            } else if &signature(at, to)? != tag {
                count.blocked += 1;
            } else {
                to.clear();
                count.add += 1;
                return Ok(true);
            }
        }
        Ok(false)
    }

    impl Changes {
        fn copy_profiles(&mut self, src: &Path, dst: &Path, people: &Members) -> Result<()> {
            for &uid in people {
                let Some(origin) = optional_file(&profile(src, uid))? else {
                    continue;
                };
                let previous = optional_file(&profile(dst, uid))?;
                match memory::project_profile(&origin, previous.as_deref())? {
                    memory::Projected::Inactive => (),
                    memory::Projected::Conflict => self.plan.profiles.blocked += 1,
                    memory::Projected::Present => self.plan.profiles.skip += 1,
                    memory::Projected::Write(bytes) => {
                        let before = previous.as_deref().map(store::tag);
                        if let Some(tag) = &before {
                            // Only promote reversible candidates. Preserve all new-group samples.
                            if &store::tag(&memory::revert_profile(&bytes)?) != tag {
                                self.plan.profiles.blocked += 1;
                                continue;
                            }
                            self.plan.candidates += 1;
                        }
                        self.batch
                            .profiles
                            .insert(uid, (before.clone(), store::tag(&bytes)));
                        self.profiles.insert(
                            uid,
                            Edit {
                                before,
                                after: Some(bytes),
                            },
                        );
                        self.plan.profiles.add += 1;
                    }
                }
            }
            Ok(())
        }
        fn copy_notes(
            &mut self,
            s: &store::Store,
            from: Room,
            to: Room,
            teacher: bool,
            stale: bool,
        ) -> Result<()> {
            let a = from.summary_key(teacher);
            let b = to.summary_key(teacher);
            let Some(src) = s.book.notes.get(&a) else {
                return Ok(());
            };
            let mut dst = s.book.notes.get(&b).cloned().unwrap_or_default();
            let protect =
                stale || s.book.protected_notes.contains(&a) || s.book.protected_notes.contains(&b);
            let prior = self.plan.total();
            if let Some(facts) = digest::saved_facts(&src.facts) {
                if facts.is_empty() && !src.facts.is_empty() {
                    self.plan.notes.blocked += 1;
                }
                merge_field(
                    &b,
                    dst.at,
                    facts,
                    &mut dst.facts,
                    protect,
                    &mut self.plan.notes,
                    &mut self.batch.notes,
                )?;
            } else {
                self.plan.notes.blocked += 1;
            }
            merge_field(
                &b,
                dst.at,
                src.habits.clone(),
                &mut dst.habits,
                protect || teacher || !digest::valid_habits(&src.habits),
                &mut self.plan.habits,
                &mut self.batch.habits,
            )?;
            if prior != self.plan.total() {
                self.notes.insert(b, dst);
            }
            Ok(())
        }
        fn copy_lane(
            &mut self,
            s: &store::Store,
            lane: Lane,
            to: Room,
            former: bool,
            stale: bool,
        ) -> Result<()> {
            let k = lane.key();
            let t = &s.book.tracks[&k];
            let dest = Lane { room: to, ..lane };
            let key = dest.key();
            let prior = s.book.tracks.get(&key);
            let old = former
                && manual::legacy_cut(s, &k, t)?
                && !s.book.protected_notes.contains(&lane.summary_key());
            let mut out = s.all(&key)?;
            // An existing conversation can keep an older read barrier only
            // when not one local row would be hidden or cross a reset.
            let may_extend = prior.is_some_and(|p| p.since == 0)
                && out.iter().all(|r| r.time > t.since)
                && !s.book.protected_notes.contains(&dest.summary_key());
            let mut seen: BTreeMap<_, _> = out.iter().map(|r| (r.time, r.id.clone())).collect();
            let mut added = BTreeMap::new();
            let mut boundary = 0;
            for r in s.all(&k)? {
                let past = r.time <= t.since;
                let count = if past {
                    &mut self.plan.former
                } else {
                    &mut self.plan.rows
                };
                if stale
                    || !r.valid()
                    || s.book.withdrawn.contains(&r.id)
                    || (past && (!old || !r.messages.is_empty() || r.digest_use.is_some()))
                {
                    count.blocked += 1;
                    continue;
                }
                let mut copy = Row::new(dest, r.time, vec![], r.question, r.answer)?;
                // Even manual digestion after re-export must not count this turn twice.
                copy.digest_use = Some(manual::Uses::default());
                if let Some(id) = seen.get(&r.time) {
                    if *id == copy.id {
                        count.skip += 1;
                    } else {
                        count.blocked += 1;
                    }
                    continue;
                }
                if s.book.withdrawn.contains(&copy.id)
                    || prior.is_some_and(|track| r.time <= track.since || (past && !may_extend))
                    || (past && s.book.protected_notes.contains(&dest.summary_key()))
                {
                    count.blocked += 1;
                    continue;
                }
                if past {
                    boundary = t.since;
                }
                count.add += 1;
                added.insert(copy.id.clone(), past);
                seen.insert(copy.time, copy.id.clone());
                out.push(copy);
            }
            if !added.is_empty() {
                if prior.is_none() {
                    self.batch.created.insert(key.clone(), boundary);
                } else if boundary > 0 {
                    self.batch.extended.insert(key.clone(), boundary);
                }
                self.batch.rows.insert(key.clone(), added);
                self.rows.insert(key, out);
            }
            Ok(())
        }
        fn preview(
            &mut self,
            s: &store::Store,
            route: Route,
            audience: &Audience,
            src: &Path,
            dst: &Path,
            epochs: (u64, u64),
        ) -> Result<()> {
            let from = Room::Group(route.from);
            let to = Room::Group(route.to);
            let mut people = file_members(src)?;
            let mut lanes = Vec::new();
            let mut stale = BTreeSet::new();
            for (key, t) in &s.book.tracks {
                let l = Lane::parse(key).ok_or(IO)?;
                if l.room == from {
                    if t.rows > 0 {
                        people.insert(l.sender);
                    }
                    lanes.push(l);
                }
                let epoch = if l.room == from {
                    epochs.0
                } else if l.room == to {
                    epochs.1
                } else {
                    continue;
                };
                if t.revision.is_some_and(|rev| rev != epoch) {
                    stale.insert(l);
                }
            }
            people.remove(&s.book.bot);
            let size = people.len();
            people.retain(|id| {
                audience.current.contains(id)
                    && audience
                        .original
                        .as_ref()
                        .is_none_or(|ids| ids.contains(id))
            });
            self.plan.matched = people.len();
            self.plan.outside = size - people.len();
            self.copy_profiles(src, dst, &people)?;
            if !self.batch.automatic {
                for teacher in [false, true] {
                    self.copy_notes(
                        s,
                        from,
                        to,
                        teacher,
                        stale.iter().any(|l| l.teacher == teacher),
                    )?;
                }
            }
            for lane in lanes {
                if people.contains(&lane.sender) {
                    self.copy_lane(
                        s,
                        lane,
                        to,
                        route.former,
                        stale.contains(&lane) || stale.contains(&Lane { room: to, ..lane }),
                    )?;
                }
            }
            Ok(())
        }
        fn undo(&mut self, s: &store::Store, old: &Batch, to: Room, dst: &Path) -> Result<()> {
            for (&uid, (before, after)) in &old.profiles {
                if uid <= 0 || uid == s.book.bot {
                    return Err(IO);
                }
                let Some(bytes) = optional_file(&profile(dst, uid))? else {
                    self.plan.profiles.skip += 1;
                    continue;
                };
                if store::tag(&bytes) != *after {
                    self.plan.profiles.blocked += 1;
                    continue;
                }
                let restored = if let Some(expected) = before {
                    let b = memory::revert_profile(&bytes)?;
                    if store::tag(&b) != *expected {
                        return Err(IO);
                    }
                    self.plan.candidates += 1;
                    Some(b)
                } else {
                    None
                };
                self.profiles.insert(
                    uid,
                    Edit {
                        before: Some(after.clone()),
                        after: restored,
                    },
                );
                self.plan.profiles.add += 1;
            }
            for teacher in [false, true] {
                let key = to.summary_key(teacher);
                let mut note = s.book.notes.get(&key).cloned().unwrap_or_default();
                let a = undo_field(
                    &key,
                    note.at,
                    &mut note.facts,
                    &mut self.plan.notes,
                    &old.notes,
                )?;
                let b = undo_field(
                    &key,
                    note.at,
                    &mut note.habits,
                    &mut self.plan.habits,
                    &old.habits,
                )?;
                if a || b {
                    self.notes.insert(key, note);
                }
            }
            for (key, ids) in &old.rows {
                if Lane::parse(key).is_none_or(|l| l.room != to) {
                    return Err(IO);
                }
                let mut kept = Vec::new();
                let mut left = ids.clone();
                let mut changed = false;
                for r in s.all(key)? {
                    if let Some(past) = left.remove(&r.id) {
                        let count = if past {
                            &mut self.plan.former
                        } else {
                            &mut self.plan.rows
                        };
                        if r.messages.is_empty()
                            && r.intact()
                            && r.digest_use
                                .is_some_and(|p| !p.facts && !p.style && p.boundary == 0)
                        {
                            count.add += 1;
                            changed = true;
                            continue;
                        }
                        count.blocked += 1;
                    }
                    kept.push(r);
                }
                for past in left.into_values() {
                    if past {
                        self.plan.former.skip += 1;
                    } else {
                        self.plan.rows.skip += 1;
                    }
                }
                if changed {
                    self.rows.insert(key.clone(), kept);
                }
            }
            Ok(())
        }
    }

    #[cfg(test)]
    pub(in crate::channel::qq::archive) fn process(
        state: &Path,
        s: &mut store::Store,
        route: Route,
        audience: Audience,
        apply: Option<&str>,
    ) -> Result<Value> {
        perform(state, s, route, audience, apply, Action::Manual)
    }
    pub(in crate::channel::qq::archive) fn perform(
        state: &Path,
        s: &mut store::Store,
        route: Route,
        mut audience: Audience,
        apply: Option<&str>,
        action: Action,
    ) -> Result<Value> {
        let bot = s.book.bot;
        let Route { from, to, undo, .. } = route;
        if bot <= 0 || from <= 0 || to <= 0 || to == from || audience.current.contains(&bot) {
            return Err(SELECT);
        }
        let room = Room::Group(to);
        let src = profile_dir(state, bot, from, false)?;
        let dst = profile_dir(state, bot, to, false)?;
        let epochs = (epoch(&src)?, epoch(&dst)?);
        let mut log = Log::load(s, from, to)?;
        let automatic = !matches!(action, Action::Manual);
        let background = matches!(action, Action::Sweep(..));
        if automatic {
            if undo || audience.original.is_some() {
                return Err(REJOIN);
            }
            let rules = room.rules(bot);
            if !rules.on("archive") || !rules.on("profiles") {
                return Err("请先开启目标群的对话档案和人物画像");
            }
        }
        match action {
            Action::Manual => {}
            Action::Enable(owner) => {
                log.activate(s, &src, route, owner, epochs.0)?;
            }
            Action::Sweep(owner, generation) => {
                log.owned(owner)?;
                let r = log.follow.as_ref().ok_or(LINK)?;
                if !log.has_manual() || !r.enabled || r.generation != generation || r.former != route.former {
                    return Err(STALE);
                }
            }
        }
        if automatic {
            audience.current = log.arrivals(s, &src, &audience.current, epochs.0)?;
            if background && audience.current.is_empty() {
                return Ok(Value::Null);
            }
        }
        let mut edit = Changes::default();
        let mut local_only = automatic;
        if undo {
            let latest = log.batches.last().ok_or(MISSING)?;
            local_only = latest.automatic;
            edit.undo(s, latest, room, &dst)?;
        } else {
            edit.batch.automatic = automatic;
            edit.preview(s, route, &audience, &src, &dst, epochs)?;
            if automatic {
                edit.plan.outside = log
                    .follow
                    .as_ref()
                    .ok_or(LINK)?
                    .remaining
                    .len()
                    .saturating_sub(edit.plan.matched);
            }
        }
        // Bind both membership and the exact affected content. Activity in
        // unrelated chats should never invalidate this preview.
        let scopes = [Room::Group(from), room];
        let tracks = s
            .book
            .tracks
            .iter()
            .filter(|(k, _)| Lane::parse(k).is_some_and(|l| scopes.contains(&l.room)))
            .collect::<Vec<_>>();
        let notes = s
            .book
            .notes
            .iter()
            .filter(|(k, _)| Room::summary_parts(k).is_some_and(|(r, _)| scopes.contains(&r)))
            .collect::<Vec<_>>();
        let revision = store::digest(&(
            action,
            route,
            &audience,
            epochs,
            tracks,
            notes,
            &log,
            &edit.batch,
            &edit.plan,
            &edit.profiles,
        ))?;

        let count = edit.plan.total();
        let mut reply = json!({"bot":bot.to_string(),"plan":edit.plan,"revision":revision,
            "archived":audience.original.is_none(),"applied":apply.is_some()});
        if undo && local_only {
            reply["automatic"] = json!(true);
        }
        if !background {
            let Some(confirmed) = apply else {
                return Ok(reply);
            };
            if confirmed != revision || (count == 0 && !automatic) {
                return Err(STALE);
            }
        }
        if undo {
            // Pause in the very same receipt as undo. A worker which already
            // fetched a roster cannot recreate the just removed batch.
            if let Some(rule) = log.follow.as_mut() {
                rule.enabled = false;
            }
        } else {
            if let Action::Enable(_) = action {
                // Invalidate any previous worker, even if it finished fetching a
                // roster between a pause and a new confirmation.
                let rule = log.follow.as_mut().ok_or(LINK)?;
                rule.generation = rule.generation.checked_add(1).ok_or(IO)?;
            }
            log.exclude(&audience.current)?;
        }
        if count == 0 {
            // Opt-in matters even when nobody new has joined. A conflict is
            // handled once, without creating an empty batch or resetting chats.
            s.save_receipt(from, to, &log.bytes()?)?;
            return Ok(reply);
        }
        let mut affected = Members::new();
        if local_only {
            affected.extend(edit.profiles.keys().copied());
            for key in edit.rows.keys() {
                affected.insert(Lane::parse(key).ok_or(IO)?.sender);
            }
        }
        let (creating, extended) = if undo {
            let back = log.batches.pop().ok_or(MISSING)?;
            (back.created, back.extended)
        } else {
            let changes = (edit.batch.created.clone(), edit.batch.extended.clone());
            log.batches.push(edit.batch);
            changes
        };
        for (key, rows) in edit.rows {
            let empty = rows.is_empty();
            let boundary = creating.get(&key).or_else(|| extended.get(&key));
            let keep_barrier = boundary.is_some_and(|since| rows.iter().any(|r| r.time <= *since));
            s.replace(&key, rows)?;
            if let Some(since) = boundary {
                let t = s.book.tracks.get_mut(&key).ok_or(IO)?;
                if !undo {
                    t.since = *since;
                    if creating.contains_key(&key) {
                        t.revision = Some(epochs.1);
                    }
                } else if t.since == *since && !keep_barrier {
                    // Leave a later reset in place. Otherwise remove just the
                    // synthetic boundary used to keep former turns out of carry.
                    t.since = 0;
                    if creating.contains_key(&key)
                        && empty
                        && t.invalidate
                        && t.generation == 1
                        && t.backend.is_empty()
                    {
                        s.book.tracks.remove(&key);
                    }
                }
            }
        }
        for (key, note) in edit.notes {
            if undo
                && note.facts.is_empty()
                && note.habits.is_empty()
                && note.pending.is_empty()
                && note.at == 0
                && note.retry == 0
                && note.failures == 0
                && note.manual.is_empty()
            {
                s.book.notes.remove(&key);
            } else {
                s.book.notes.insert(key, note);
            }
        }

        if local_only {
            for (key, track) in &mut s.book.tracks {
                let lane = Lane::parse(key).ok_or(IO)?;
                if lane.room == room && affected.contains(&lane.sender) {
                    track.restart();
                }
            }
            s.changed();
        } else {
            s.invalidate_room(room);
        }
        s.write_group(state, from, to, edit.profiles, log.bytes()?)?;
        Ok(reply)
    }
}
