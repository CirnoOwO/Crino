//! The manifest is the commit point. Only a small tail of a conversation
//! is rewritten. Imports become visible together or not at all.
use super::*;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::sync::Mutex;

static LOCK: Mutex<()> = Mutex::new(());
const PAGE: usize = 128;
pub(super) const IO: &str = "本机档案暂时不可用，请检查存储和权限";

pub(super) fn random<const N: usize>() -> Result<[u8; N]> {
    use ring::rand::{SecureRandom, SystemRandom};
    let mut data = [0; N];
    SystemRandom::new().fill(&mut data).map_err(|_| IO)?;
    Ok(data)
}
pub(super) fn tag(data: &[u8]) -> String {
    use ring::digest::{SHA256, digest};
    digest(&SHA256, data)
        .as_ref()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}
pub(super) fn digest<T: Serialize>(data: &T) -> Result<String> {
    Ok(tag(&serde_json::to_vec(data).map_err(|_| IO)?))
}
fn directory(path: &Path) -> Result<()> {
    if let Err(e) = fs::DirBuilder::new().mode(0o700).create(path)
        && e.kind() != std::io::ErrorKind::AlreadyExists
    {
        return Err(IO);
    }
    let meta = fs::symlink_metadata(path).map_err(|_| IO)?;
    if !meta.is_dir()
        || meta.permissions().mode() & 0o077 != 0
        || path.canonicalize().map_err(|_| IO)? != path
    {
        return Err(IO);
    }
    Ok(())
}
fn read(path: &Path) -> Result<Vec<u8>> {
    let meta = fs::symlink_metadata(path).map_err(|_| IO)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o077 != 0 {
        return Err(IO);
    }
    fs::read(path).map_err(|_| IO)
}
fn write(dir: &Path, name: &str, bytes: &[u8]) -> Result<()> {
    let tmp = dir.join(format!(".{}-pending", tag(&random::<16>()?)));
    let mut f = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)
        .map_err(|_| IO)?;
    if f.write_all(bytes)
        .and_then(|_| f.sync_all())
        .and_then(|_| fs::rename(&tmp, dir.join(name)))
        .is_err()
    {
        let _ = fs::remove_file(tmp);
        return Err(IO);
    }
    Ok(())
}

#[derive(Serialize, Deserialize, Default, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Track {
    // The native session is never exported. An imported archive must
    // never authorize resuming a CLI thread from a different installation.
    pub pages: Vec<String>,
    pub rows: usize,
    pub since: u64,
    pub revision: Option<u64>,
    pub backend: String,
    pub invalidate: bool,
    #[serde(default)]
    pub generation: u64,
}
impl Track {
    pub fn restart(&mut self) {
        self.invalidate = true;
        self.generation = self.generation.wrapping_add(1);
    }
}
#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Pending {
    pub id: String,
    pub lane: Lane,
    pub time: u64,
    pub facts: bool,
    pub style: bool,
}
#[derive(Serialize, Deserialize, Default, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Summary {
    pub facts: Vec<String>,
    pub habits: Vec<Style>,
    pub at: u64,
    pub pending: Vec<Pending>,
    pub retry: u64,
    pub failures: u32,
    // Priority and completed migration markers share the summary commit point.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub manual: BTreeMap<String, manual::Stage>,
}
#[derive(Serialize, Deserialize, Default, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Book {
    pub bot: i64,
    pub version: u8,
    pub tracks: BTreeMap<String, Track>,
    pub notes: BTreeMap<String, Summary>,
    pub growth: BTreeMap<Style, u64>,
    // Digests, never message text. A restored backup cannot undo recalls.
    pub withdrawn: BTreeSet<String>,
    // Missing after a recall or an explicit reset is different from new.
    #[serde(default)]
    pub protected_notes: BTreeSet<String>,
}

pub(super) struct Store {
    dir: PathBuf,
    pub book: Book,
    dirty: bool,
    replaced: Vec<String>,
    added: BTreeSet<String>,
}
impl Store {
    fn page_name(hash: &str) -> Result<String> {
        if hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(IO);
        }
        Ok(format!("{hash}.page"))
    }
    pub(super) fn page(&self, key: &str, hash: &str) -> Result<Vec<Row>> {
        let data = read(&self.dir.join(Self::page_name(hash)?))?;
        if tag(&data) != hash {
            return Err(IO);
        }
        let page: Vec<Row> = serde_json::from_slice(&data).map_err(|_| IO)?;
        if page.is_empty() || page.len() > PAGE || page.iter().any(|r| r.lane.key() != key) {
            return Err(IO);
        }
        Ok(page)
    }
    pub fn latest(&self, lane: Lane, n: usize) -> Result<Vec<Row>> {
        let key = lane.key();
        let mut result = vec![];
        let mut left = CARRY_BYTES;
        if let Some(track) = self.book.tracks.get(&key) {
            for hash in track.pages.iter().rev() {
                if result.len() >= n {
                    break;
                }
                for row in self.page(&key, hash)?.into_iter().rev() {
                    if row.time <= track.since {
                        return Ok(result);
                    }
                    if row.valid() {
                        let Some(rest) = left.checked_sub(row.question.len() + row.answer.len())
                        else {
                            return Ok(result);
                        };
                        left = rest;
                        result.push(row);
                    }
                    if result.len() >= n {
                        break;
                    }
                }
            }
        }
        Ok(result)
    }
    // Find just the requested tail, even for a member with years of history.
    pub fn pending(
        &self,
        lane: Lane,
        after: u64,
        wanted: &BTreeSet<&str>,
        history: &BTreeSet<&str>,
        excluded: &mut BTreeSet<String>,
    ) -> Result<Vec<Row>> {
        let key = lane.key();
        let mut out = Vec::new();
        let baseline = excluded.len();
        if let Some(track) = self.book.tracks.get(&key) {
            for hash in track.pages.iter().rev() {
                for row in self.page(&key, hash)?.into_iter().rev() {
                    if row.time < after || out.len() + (excluded.len() - baseline) == wanted.len() {
                        return Ok(out);
                    }
                    let prior = row.messages.is_empty() && history.contains(row.id.as_str());
                    if (row.time > track.since || prior)
                        && wanted.contains(row.id.as_str())
                        && !self.book.withdrawn.contains(&row.id)
                    {
                        if row.marked() && row.intact() {
                            excluded.insert(row.id);
                        } else if row.valid() {
                            out.push(row);
                        }
                    }
                }
            }
        }
        Ok(out)
    }
    pub fn all(&self, key: &str) -> Result<Vec<Row>> {
        let mut rows = vec![];
        if let Some(track) = self.book.tracks.get(key) {
            for hash in &track.pages {
                rows.extend(self.page(key, hash)?)
            }
            if rows.len() != track.rows {
                return Err(IO);
            }
        }
        Ok(rows)
    }
    fn pages(&mut self, rows: &[Row]) -> Result<Vec<String>> {
        let mut hashes = vec![];
        for chunk in rows.chunks(PAGE) {
            let bytes = serde_json::to_vec(chunk).map_err(|_| IO)?;
            let hash = tag(&bytes);
            let name = Self::page_name(&hash)?;
            if !self.dir.join(&name).try_exists().map_err(|_| IO)? {
                write(&self.dir, &name, &bytes)?;
                self.added.insert(hash.clone());
            } else if read(&self.dir.join(&name))? != bytes {
                return Err(IO);
            }
            hashes.push(hash);
        }
        Ok(hashes)
    }
    pub fn replace(&mut self, key: &str, mut rows: Vec<Row>) -> Result<()> {
        rows.sort_by_key(|r| r.time);
        if rows.iter().any(|r| r.lane.key() != key) {
            return Err(IO);
        }
        let hashes = self.pages(&rows)?;
        let track = self.book.tracks.entry(key.into()).or_default();
        self.replaced
            .extend(std::mem::replace(&mut track.pages, hashes));
        track.rows = rows.len();
        self.dirty = true;
        Ok(())
    }
    pub fn append(&mut self, row: Row) -> Result<bool> {
        let key = row.lane.key();
        if !row.valid() || self.book.withdrawn.contains(&row.id) {
            return Ok(false);
        }
        let mut tail = vec![];
        let mut replace = false;
        if let Some(t) = self.book.tracks.get(&key) {
            if let Some(hash) = t.pages.last() {
                tail = self.page(&key, hash)?;
                if tail.iter().any(|r| r.id == row.id) {
                    return Ok(false);
                }
                if tail.last().is_some_and(|r| r.time >= row.time) {
                    let mut rows = self.all(&key)?;
                    if rows.iter().any(|r| r.time == row.time) {
                        return Ok(false);
                    }
                    rows.push(row);
                    self.replace(&key, rows)?;
                    return Ok(true);
                }
                if tail.len() == PAGE {
                    tail.clear()
                } else {
                    replace = true
                }
            }
        }
        tail.push(row);
        let hashes = self.pages(&tail)?;
        let t = self.book.tracks.entry(key).or_default();
        if replace {
            self.replaced.extend(t.pages.pop());
        }
        t.pages.extend(hashes);
        t.rows += 1;
        self.dirty = true;
        Ok(true)
    }
    pub fn changed(&mut self) {
        self.dirty = true;
    }
    pub fn clear_summary(&mut self, lane: Lane) {
        let k = lane.summary_key();
        self.book.notes.remove(&k);
        self.book.protected_notes.insert(k);
        self.changed();
    }
    pub fn forget_pending(&mut self, lane: Lane, profile_changed: bool) {
        if profile_changed || matches!(lane.room, Room::Private(_)) {
            self.clear_summary(lane);
        } else if let Some(n) = self.book.notes.get_mut(&lane.summary_key()) {
            for p in n.pending.iter().filter(|p| p.lane == lane) {
                n.manual.remove(&p.id);
            }
            n.pending.retain(|p| p.lane != lane);
        }
        self.changed();
    }
    pub fn invalidate_room(&mut self, room: Room) {
        for (key, track) in &mut self.book.tracks {
            if Lane::parse(key).is_some_and(|l| l.room == room) {
                track.restart()
            }
        }
        self.changed()
    }
    pub fn recall(&mut self, room: Room, sender: i64, id: i64) -> Result<()> {
        let mut gone = false;
        for teacher in [false, true] {
            let lane = Lane {
                room,
                sender,
                teacher,
            };
            let key = lane.key();
            let mut rows = self.all(&key)?;
            let old = rows.len();
            rows.retain(|r| {
                if !r.messages.contains(&id) {
                    return true;
                }
                self.book.withdrawn.insert(r.id.clone());
                false
            });
            if old != rows.len() {
                self.replace(&key, rows)?;
                self.clear_summary(lane);
                gone = true;
            }
        }
        if gone {
            self.invalidate_room(room)
        }
        Ok(())
    }
    fn remove_pages(&self, hashes: impl IntoIterator<Item = String>) {
        for h in hashes {
            if let Ok(name) = Self::page_name(&h) {
                let _ = fs::remove_file(self.dir.join(name));
            }
        }
    }
    fn save(&mut self) -> Result<()> {
        if self.dirty {
            let dir = File::open(&self.dir).map_err(|_| IO)?;
            let data = serde_json::to_vec(&self.book).map_err(|_| IO)?;
            dir.sync_all().map_err(|_| IO)?;
            write(&self.dir, "index.json", &data)?;
            self.added.clear();
            dir.sync_all().map_err(|_| IO)?;
            let keep: BTreeSet<_> = self
                .book
                .tracks
                .values()
                .flat_map(|t| t.pages.iter())
                .collect();
            self.remove_pages(self.replaced.iter().filter(|k| !keep.contains(*k)).cloned());
        }
        Ok(())
    }
}
impl Drop for Store {
    fn drop(&mut self) {
        let pending = std::mem::take(&mut self.added);
        self.remove_pages(pending);
    }
}

pub(super) fn with<T>(
    state: &Path,
    bot: i64,
    f: impl FnOnce(&mut Store) -> Result<T>,
) -> Result<T> {
    if bot <= 0 {
        return Err(IO);
    }
    let _lock = LOCK.lock().map_err(|_| IO)?;
    let root = state.canonicalize().map_err(|_| IO)?.join("qq-archive-v1");
    directory(&root)?;
    let dir = root.join(bot.to_string());
    directory(&dir)?;
    // Serialize online writes with an explicitly requested offline migration.
    let guard = File::open(&dir).map_err(|_| IO)?;
    guard.lock().map_err(|_| IO)?;
    if let Some(bytes) = optional_file(&dir.join(REDO))? {
        let _lock = memory::group_guard()?;
        let txn: GroupWrite = serde_json::from_slice(&bytes).map_err(|_|IO)?;
        txn.finish(state, bot, &dir)?;
    }
    let path = dir.join("index.json");
    let book = match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            if fs::read_dir(&dir).map_err(|_| IO)?.any(|p| {
                p.map_or(true, |item| {
                    item.path().extension().is_some_and(|e| e == "page")
                })
            }) {
                return Err(IO);
            }
            Book {
                version: 1,
                bot,
                ..Book::default()
            }
        }
        Ok(_) => serde_json::from_slice::<Book>(&read(&path)?).map_err(|_| IO)?,
        _ => return Err(IO),
    };
    if book.version != 1 || book.bot != bot {
        return Err(IO);
    }
    let mut store = Store {
        dir,
        book,
        dirty: false,
        replaced: vec![],
        added: BTreeSet::new(),
    };
    let result = f(&mut store)?;
    store.save()?;
    Ok(result)
}

// A group copy touches two stores. A durable redo record is installed only
// after the reviewed plan is rechecked. Its receipt contains fingerprints,
// never the copied text. The normal export format does not include either.
const REDO: &str = "group.pending";
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Edit {
    pub before: Option<String>,
    pub after: Option<Vec<u8>>,
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct GroupWrite {
    source: i64,
    target: i64,
    profiles: BTreeMap<i64, Edit>,
    receipt: Vec<u8>,
    prior: Option<String>,
    index: Book,
    replaced: Vec<String>,
}
fn receipt_file(from: i64, to: i64) -> String {
    format!("group-{from}-{to}.receipt")
}
pub(super) fn optional_file(path: &Path) -> Result<Option<Vec<u8>>> {
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Ok(_) => read(path).map(Some),
        Err(_) => Err(IO),
    }
}
fn fingerprint(path: &Path) -> Result<Option<String>> {
    Ok(optional_file(path)?.as_deref().map(tag))
}
fn sync(dir: &Path) -> Result<()> {
    File::open(dir).and_then(|f| f.sync_all()).map_err(|_| IO)
}
pub(super) fn profile_dir(state: &Path, bot: i64, g: i64, create: bool) -> Result<PathBuf> {
    let mut path = state.canonicalize().map_err(|_| IO)?;
    for part in ["qq-memory".into(), bot.to_string(), format!("group-{g}")] {
        path.push(part);
        match fs::symlink_metadata(&path) {
            Ok(m) if m.is_dir() => (),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                if create {
                    directory(&path)?;
                    sync(path.parent().ok_or(IO)?)?;
                }
            }
            _ => return Err(IO),
        }
    }
    Ok(path)
}
impl Store {
    pub fn receipt(&self, from: i64, to: i64) -> Result<Option<Vec<u8>>> {
        optional_file(&self.dir.join(receipt_file(from, to)))
    }
    // Rule changes use the same locked receipt as group copies. The combined
    // journal is needed only when dialogue pages or profiles also change.
    pub fn save_receipt(&self, from: i64, to: i64, bytes: &[u8]) -> Result<()> {
        write(&self.dir, &receipt_file(from, to), bytes)?;
        sync(&self.dir)
    }
    pub fn routes(&self) -> Result<Vec<(i64, i64)>> {
        let mut pairs = vec![];
        for entry in fs::read_dir(&self.dir).map_err(|_| IO)? {
            let name = entry.map_err(|_| IO)?.file_name();
            let Some(s) = name.to_str() else { continue };
            let Some((a, b)) = s
                .strip_prefix("group-")
                .and_then(|s| s.strip_suffix(".receipt"))
                .and_then(|s| s.split_once('-'))
            else {
                continue;
            };
            let (Ok(a), Ok(b)) = (a.parse(), b.parse()) else {
                continue;
            };
            if a > 0 && b > 0 && a != b && s == receipt_file(a, b) {
                pairs.push((a, b));
            }
        }
        pairs.sort_unstable();
        Ok(pairs)
    }
    pub fn write_group(
        &mut self,
        state: &Path,
        from: i64,
        to: i64,
        profiles: BTreeMap<i64, Edit>,
        receipt: Vec<u8>,
    ) -> Result<()> {
        let txn = GroupWrite {
            source: from,
            target: to,
            profiles,
            receipt,
            prior: fingerprint(&self.dir.join("index.json"))?,
            index: self.book.clone(),
            replaced: std::mem::take(&mut self.replaced),
        };
        if !txn.profiles.is_empty() {
            profile_dir(state, self.book.bot, to, true)?;
        }
        sync(&self.dir)?;
        write(&self.dir, REDO, &serde_json::to_vec(&txn).map_err(|_| IO)?)?;
        // From now on recovery owns the new pages, even on an I/O error.
        self.added.clear();
        self.dirty = false;
        sync(&self.dir)?;
        txn.finish(state, self.book.bot, &self.dir)
    }
}
impl GroupWrite {
    fn finish(self, state: &Path, bot: i64, dir: &Path) -> Result<()> {
        if self.index.bot != bot
            || self.index.version != 1
            || self.source <= 0
            || self.target <= 0
            || self.target == self.source
        {
            return Err(IO);
        }
        let data = serde_json::to_vec(&self.index).map_err(|_| IO)?;
        let current = fingerprint(&dir.join("index.json"))?;
        let next = Some(tag(&data));
        if current != self.prior && current != next {
            return Err(IO);
        }
        if !self.profiles.is_empty() {
            let folder = profile_dir(state, bot, self.target, true)?;
            for (uid, edit) in self.profiles {
                if uid <= 0 || uid == bot {
                    return Err(IO);
                }
                let file = format!("profile-{uid}.json");
                let path = folder.join(&file);
                let present = fingerprint(&path)?;
                if present == edit.after.as_deref().map(tag) {
                    continue;
                }
                // A later local update always wins, including a deletion.
                if present != edit.before {
                    return Err(IO);
                }
                if let Some(bytes) = edit.after {
                    write(&folder, &file, &bytes)?;
                } else {
                    fs::remove_file(&path).map_err(|_| IO)?;
                }
            }
            sync(&folder)?;
        }
        write(dir, &receipt_file(self.source, self.target), &self.receipt)?;
        if current != next {
            write(dir, "index.json", &data)?;
        }
        sync(dir)?;
        let keep: BTreeSet<_> = self
            .index
            .tracks
            .values()
            .flat_map(|t| t.pages.iter())
            .collect();
        for hash in self.replaced {
            if !keep.contains(&hash) {
                let path = dir.join(Store::page_name(&hash)?);
                if let Err(e) = fs::remove_file(path)
                    && e.kind() != std::io::ErrorKind::NotFound
                {
                    return Err(IO);
                }
            }
        }
        fs::remove_file(dir.join(REDO)).map_err(|_| IO)?;
        sync(dir)
    }
}
pub(super) fn resume_groups(state: &Path) -> Result<()> {
    let root = state.join("qq-archive-v1");
    if !root.try_exists().map_err(|_| IO)? {
        return Ok(());
    }
    if root.canonicalize().map_err(|_| IO)? != root {
        return Err(IO);
    }
    for item in fs::read_dir(root).map_err(|_| IO)? {
        let item = item.map_err(|_| IO)?;
        if !item.file_type().map_err(|_| IO)?.is_dir() {
            continue;
        }
        let Some(bot) = item
            .file_name()
            .to_str()
            .and_then(|s| s.parse::<i64>().ok())
            .filter(|id| *id > 0)
        else {
            continue;
        };
        if item.path().join(REDO).try_exists().map_err(|_| IO)? {
            with(state, bot, |_| Ok(()))?;
        }
    }
    Ok(())
}
