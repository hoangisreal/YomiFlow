//! What a drop lists, and that the page can read nothing else.

use super::*;

/// A new folder under the system's temporary one, removed at the end of the test.
struct Temp(PathBuf);

impl Temp {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("yomiflow-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        Temp(dir)
    }

    fn file(&self, place: &str) -> PathBuf {
        let path = self.0.join(place);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, place).unwrap();
        path
    }
}

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn places(listing: &Listing) -> Vec<&str> {
    let mut places: Vec<_> = listing.files.iter().map(|f| f.path.as_str()).collect();
    places.sort();
    places
}

#[test]
fn lists_files_and_what_is_inside_folders() {
    let temp = Temp::new("lists");
    let lone = temp.file("lone.pdf");
    temp.file("Series/v1.epub");
    temp.file("Series/More/v2.epub");
    temp.file("Series/.hidden.epub");
    temp.file("Series/.git/v3.epub");
    let dropped = Dropped::default();
    dropped.take(&[lone, temp.0.join("Series"), temp.0.join("gone.epub")]);
    let listing = dropped.list(100);
    assert_eq!(
        places(&listing),
        ["Series/More/v2.epub", "Series/v1.epub", "lone.pdf"]
    );
    assert!(!listing.cut);
    // Asked again without a new drop: nothing.
    assert!(dropped.list(100).files.is_empty());
}

#[test]
fn reads_only_what_was_dropped() {
    let temp = Temp::new("reads");
    let dropped = Dropped::default();
    assert!(dropped.read(0, 100).is_err());
    dropped.take(&[temp.file("a.epub")]);
    assert!(dropped.read(0, 100).is_err()); // not listed yet
    dropped.list(100);
    dropped.take(&[temp.file("b.epub")]);
    let second = dropped.list(100);
    assert_eq!(second.files[0].id, 1);
    // The first drop stays readable after the second.
    assert_eq!(dropped.read(0, 100).unwrap(), b"a.epub");
    assert_eq!(dropped.read(1, 100).unwrap(), b"b.epub");
    assert!(dropped.read(2, 100).is_err());
}

#[test]
fn refuses_a_file_over_the_limit_without_reading_it() {
    let temp = Temp::new("large");
    let dropped = Dropped::default();
    dropped.take(&[temp.file("large.epub")]);
    dropped.list(100);
    assert_eq!(dropped.read(0, 3).unwrap_err(), "file_too_large");
}

#[test]
fn stops_at_the_limit_and_says_so() {
    let temp = Temp::new("limit");
    for i in 0..10 {
        temp.file(&format!("All/{i}.epub"));
    }
    let dropped = Dropped::default();
    dropped.take(&[temp.0.join("All")]);
    let listing = dropped.list(5);
    assert!(listing.cut);
    assert_eq!(listing.files.len(), 4); // the folder itself is an entry too
}

#[cfg(unix)]
#[test]
fn does_not_follow_a_link_to_a_folder() {
    let temp = Temp::new("links");
    let book = temp.file("Series/v1.epub");
    std::os::unix::fs::symlink(&temp.0, temp.0.join("Series/loop")).unwrap();
    std::os::unix::fs::symlink(&book, temp.0.join("Series/v2.epub")).unwrap();
    let dropped = Dropped::default();
    dropped.take(&[temp.0.join("Series")]);
    let listing = dropped.list(100);
    assert_eq!(places(&listing), ["Series/v1.epub", "Series/v2.epub"]);
    assert!(!listing.cut);
}
