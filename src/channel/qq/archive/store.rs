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
