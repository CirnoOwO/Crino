use base64::{Engine as _, engine::general_purpose::STANDARD};
use std::fs;
use std::path::{Path, PathBuf};

const MAX_ATTACHED_IMAGES: usize = 6;
const MAX_ATTACHED_IMAGE_BYTES: u64 = 8 * 1024 * 1024;

fn image_mime_for_path(path: &Path) -> Option<&'static str> {
    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
    match ext.as_str() {
        "jpg" | "jpeg" => Some("image/jpeg"),
        "png" => Some("image/png"),
        "webp" => Some("image/webp"),
        "gif" => Some("image/gif"),
        _ => None,
    }
}

pub fn collect_media_image_paths(media_dir: Option<&Path>) -> Vec<PathBuf> {
    let Some(root) = media_dir else {
        return Vec::new();
    };
    if !root.is_dir() {
        return Vec::new();
    }
    // QQ writes sanitized previews into a turn-local album with sequential names.
    // Read only that ordered set, never other files in its scratch/output folders.
    let album = root.join("qq-vision");
    if album.symlink_metadata().is_ok_and(|m| m.is_dir()) {
        let mut images = Vec::new();
        let mut remaining = 48 * 1024 * 1024;
        loop {
            let path = album.join(format!("{:012}.jpg", images.len()));
            let Ok(meta) = path.symlink_metadata() else { break };
            if !meta.is_file() || !(1..=MAX_ATTACHED_IMAGE_BYTES).contains(&meta.len())
                || meta.len() > remaining { break; }
            remaining -= meta.len();
            images.push(path);
        }
        return images;
    }
    let mut candidates = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            let path = entry.path();
            if kind.is_dir() {
                stack.push(path);
            } else if kind.is_file()
                && image_mime_for_path(&path).is_some()
                && entry
                    .metadata()
                    .is_ok_and(|m| (1..=MAX_ATTACHED_IMAGE_BYTES).contains(&m.len()))
            {
                candidates.push(path);
            }
        }
    }
    candidates.sort();
    candidates.truncate(MAX_ATTACHED_IMAGES);
    candidates
}

/// Only consume ordered, transcoded soundtracks written for this QQ turn.
/// Do not search arbitrary directories or follow a symlink to a different file.
pub fn qq_audio_paths(media_dir: Option<&Path>) -> Vec<PathBuf> {
    let Some(dir) = media_dir.map(|p| p.join("qq-audio")) else { return Vec::new() };
    if !dir.symlink_metadata().is_ok_and(|m| m.is_dir()) { return Vec::new(); }
    // Only consecutive entries produced by this turn, stopping at a gap,
    // invalid file or symlink. The QQ collector applies the configured count.
    (0usize..).map(|i| {
        let wav = dir.join(format!("{i}.wav"));
        if wav.symlink_metadata().is_ok() { wav } else { dir.join(format!("{i}.mp3")) }
    }).take_while(|p| {
        p.symlink_metadata().is_ok_and(|m| m.is_file() && (128..=8*1024*1024).contains(&m.len()))
    }).collect()
}

/// Shared by ACP and HTTP. Codex accepts local paths without reading the files.
pub fn inline_images(media_dir: Option<&Path>) -> impl Iterator<Item = (&'static str, String)> {
    collect_media_image_paths(media_dir)
        .into_iter()
        .filter_map(|path| {
            let mime = image_mime_for_path(&path)?;
            let bytes = fs::read(path).ok()?;
            if bytes.is_empty() || bytes.len() as u64 > MAX_ATTACHED_IMAGE_BYTES {
                return None;
            }
            Some((mime, STANDARD.encode(bytes)))
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_turn_audio() {
        let root = std::env::temp_dir().join(format!("cirno-sound-{}", std::process::id()));
        let dir = root.join("qq-audio");
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("0.mp3");
        fs::write(root.join("other.mp3"), [0; 160]).unwrap();
        fs::write(&file, [0; 160]).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(root.join("other.mp3"), dir.join("1.mp3")).unwrap();
        fs::write(dir.join("2.wav"), [0; 160]).unwrap();
        assert_eq!(qq_audio_paths(Some(&root)), vec![file.clone()]);
        #[cfg(unix)]
        fs::remove_file(dir.join("1.mp3")).unwrap();
        fs::write(dir.join("1.mp3"), [0; 160]).unwrap();
        assert_eq!(qq_audio_paths(Some(&root)), vec![file, dir.join("1.mp3"), dir.join("2.wav")]);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn ordered_qq_album_over_ten() {
        let dir = std::env::temp_dir().join(format!("cirno-album-test-{}", std::process::id()));
        let album = dir.join("qq-vision");
        fs::create_dir_all(&album).unwrap();
        fs::write(dir.join("unrelated.png"), [0]).unwrap();
        for i in (0..15).rev() {
            fs::write(album.join(format!("{i:012}.jpg")), [i]).unwrap();
        }
        #[cfg(unix)]
        std::os::unix::fs::symlink(dir.join("unrelated.png"), album.join(format!("{:012}.jpg", 15))).unwrap();
        let actual: Vec<_> = collect_media_image_paths(Some(&dir)).iter()
            .map(|p| fs::read(p).unwrap()[0]).collect();
        assert_eq!(actual, (0..15).collect::<Vec<u8>>());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn only_valid_images_count_toward_the_sorted_limit() {
        let dir = std::env::temp_dir().join(format!("cirno-media-test-{}", std::process::id()));
        fs::create_dir_all(dir.join("images")).unwrap();
        fs::write(dir.join("0.png"), []).unwrap();
        fs::File::create(dir.join("1.jpg"))
            .unwrap()
            .set_len(MAX_ATTACHED_IMAGE_BYTES + 1)
            .unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(&dir, dir.join("cycle")).unwrap();
        for i in (0..7).rev() {
            fs::write(dir.join(format!("images/{i}.PNG")), [i]).unwrap();
        }
        let images: Vec<_> = inline_images(Some(&dir)).collect();
        assert_eq!(images.len(), 6);
        assert_eq!(images[0], ("image/png", "AA==".into()));
        assert_eq!(images[5], ("image/png", "BQ==".into()));
        fs::remove_dir_all(dir).unwrap();
    }
}
