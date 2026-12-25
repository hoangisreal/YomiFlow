//! Files dropped on the window, on Linux: WebKitGTK no longer tells the page about them
//! (https://bugs.webkit.org/show_bug.cgi?id=323277), so the shell takes the drop.
//!
//! The page never names a path. It gets the list of what the reader dropped and asks for a file
//! by its number in that list, so it can read nothing else on the disk.
//!
//! The price: a link dragged from a browser comes the same way, so it no longer drops into a text
//! field. Dragged text does.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::Serialize;
use tauri::ipc::Response;
use tauri::State;

/// A folder dropped by mistake (a whole disk) must not be walked to its end.
const MAX_ENTRIES: usize = 20_000;
/// What the core takes at most (`MAX_UPLOAD`): a larger file is not even read into memory.
const MAX_BYTES: u64 = 512 << 20;

#[derive(Default)]
pub struct Dropped(Mutex<Drops>);

#[derive(Default)]
struct Drops {
    /// Dropped, not asked for by the page yet.
    paths: Vec<PathBuf>,
    /// Every file listed so far: a book that failed can be read again after other drops.
    files: Vec<PathBuf>,
}

#[derive(Serialize, Debug, PartialEq)]
pub struct DroppedFile {
    id: usize,
    /// Its place from what was dropped: `v1.epub`, or `Series/More/v1.epub` inside a folder.
    path: String,
}

#[derive(Serialize)]
pub struct Listing {
    files: Vec<DroppedFile>,
    cut: bool,
}

impl Dropped {
    pub fn take(&self, paths: &[PathBuf]) {
        self.lock().paths = paths.to_vec();
    }

    fn list(&self, limit: usize) -> Listing {
        let paths = std::mem::take(&mut self.lock().paths);
        // Not under the lock: a slow disk must not hold up the window's thread in `take`.
        let (found, cut) = walk(&paths, limit);
        let mut drops = self.lock();
        let first = drops.files.len();
        let files = found
            .iter()
            .enumerate()
            .map(|(i, (_, path))| DroppedFile {
                id: first + i,
                path: path.clone(),
            })
            .collect();
        drops.files.extend(found.into_iter().map(|(file, _)| file));
        Listing { files, cut }
    }

    fn read(&self, id: usize, limit: u64) -> Result<Vec<u8>, String> {
        let path = self.lock().files.get(id).cloned().ok_or("not dropped")?;
        let size = fs::metadata(&path).map_err(|e| e.to_string())?.len();
        if size > limit {
            return Err("file_too_large".into());
        }
        fs::read(&path).map_err(|e| e.to_string())
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Drops> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// The files among `roots` and inside its folders, each with its place, and whether it stopped at
/// `limit` entries. Hidden files inside folders are left out; links to folders are not followed.
fn walk(roots: &[PathBuf], limit: usize) -> (Vec<(PathBuf, String)>, bool) {
    let mut files = Vec::new();
    let mut queue: Vec<(PathBuf, String)> = roots
        .iter()
        .rev()
        .map(|p| (p.clone(), name_of(p)))
        .collect();
    let mut seen = 0;
    while let Some((path, place)) = queue.pop() {
        seen += 1;
        if seen > limit {
            return (files, true);
        }
        if path.is_file() {
            files.push((path, place));
        } else if path.is_dir() {
            // A locked folder does not stop the rest.
            let Ok(entries) = fs::read_dir(&path) else {
                continue;
            };
            // One folder can hold more than the whole limit: no need to list it to its end.
            for entry in entries.flatten().take(limit + 1) {
                let name = entry.file_name().to_string_lossy().into_owned();
                let linked_folder = entry.path().is_symlink() && entry.path().is_dir();
                if !name.starts_with('.') && !linked_folder {
                    queue.push((entry.path(), format!("{place}/{name}")));
                }
            }
        }
    }
    (files, false)
}

fn name_of(path: &Path) -> String {
    path.file_name()
        .unwrap_or(path.as_os_str())
        .to_string_lossy()
        .into_owned()
}

/// What the last drop brought. `async`: walking a folder must not freeze the window.
#[tauri::command(async)]
pub fn dropped_files(dropped: State<'_, Dropped>) -> Listing {
    dropped.list(MAX_ENTRIES)
}

/// The bytes of one listed file.
#[tauri::command(async)]
pub fn dropped_file(dropped: State<'_, Dropped>, id: usize) -> Result<Response, String> {
    dropped.read(id, MAX_BYTES).map(Response::new)
}

#[cfg(test)]
mod tests;
