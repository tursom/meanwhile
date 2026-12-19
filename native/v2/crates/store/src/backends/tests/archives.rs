use super::*;
use std::fs;
use ManageCommand::{Archive, Restore};

fn uri(dir: &Path, name: &str) -> String {
    let scheme = if cfg!(feature = "sqlite") {
        "sqlite"
    } else {
        "blobdb"
    };
    format!("{scheme}:{}", dir.join(name).display())
}

#[test]
fn legacy_cli_archive_round_trip() -> Result<()> {
    // Empty config/3 SQLite store archived by the previous `zstd -q -c --check`
    // writer. Keep the fixture independent of both the new writer and PATH.
    const LEGACY: &[u8] = b"\
        \x28\xb5\x2f\xfd\x04\x58\x19\x07\x00\x6d\x65\x61\x6e\x77\x68\x69\x6c\x65\x2e\x73\
        \x74\x6f\x72\x65\x2f\x32\x00\x00\x00\x00\x08\x63\x6f\x6e\x66\x69\x67\x2f\x33\x00\
        \x00\x00\x38\x94\x90\x90\xdc\x00\x20\xcc\xaf\x55\x70\xcc\xf5\xcc\xa1\xcc\x81\x0b\
        \x7a\xcc\xf7\xcc\x8c\xcc\xaf\x4b\xcc\xc7\x0a\x66\x0f\x0d\xcc\xf5\x1e\x42\xcc\xba\
        \xcc\xf9\x1d\x4d\xcc\xe5\xcc\xb2\x32\xcc\x8d\xcc\xe0\xcc\xe8\x3d\xcc\xfc\x80\x00\
        \x00\x00\x04\x68\x65\x61\x64\x00\x00\x00\x10\x95\x01\xa4\x6d\x61\x69\x6e\x81\xa4\
        \x6d\x61\x69\x6e\x00\x80\x00\x00\x00\x00\x09\x72\x00\x00\x00\x00\x00\x00\x00\x00\
        \x00\x00\x00\x38\x93\x94\x00\xc0\x80\x80\xdc\x00\x20\x53\xcc\x89\xcc\xd5\xcc\xcf\
        \xcc\xe6\x32\xcc\xbe\x7c\xcc\xc0\x5f\xcc\xc7\xcc\x9b\x5d\xcc\xcc\x51\x3c\xcc\xce\
        \x3b\x68\x1c\x40\xcc\xd7\x49\x50\x63\xcc\xac\x2c\xcc\x89\xcc\xd2\x00\x30\x0e\xc0\
        \x00\x00\x00\x00\xf0\x31\xfa\xbb\xec\xd5\x31\xef\x44\xae\x21\x70\x6e\xd1\xae\x0d\
        \x5d\xe9\xa0\xa2\xf5\xba\xfa\x36\x22\x0b\x25\xce\x2a\x49\xa8\x5c\x28\x61\x87\xe6";
    let dir = tempfile::tempdir().unwrap();
    let dir = dir.path();
    let target = uri(dir, "restored");
    fs::write(dir.join("old"), LEGACY).unwrap();
    open(&uri(dir, "db")).manage(Restore {
        archive_path: dir.join("old").display().to_string(),
        target_uri: target.clone(),
    })?;
    let restored = open(&target);
    assert_eq!(
        restored.open_snapshot("main", None)?.revision(),
        Revision(0)
    );
    restored.manage(Archive {
        archive_path: dir.join("new").display().to_string(),
    })?;
    let new = fs::read(dir.join("new")).unwrap();
    assert_eq!(&new[..4], &LEGACY[..4]);
    assert_ne!(new[4] & 4, 0, "missing zstd content checksum");
    assert_eq!(
        zstd::decode_all(&new[..]).unwrap(),
        zstd::decode_all(LEGACY).unwrap()
    );
    Ok(())
}

#[test]
fn archive_damage_rejected_before_destination_creation() -> Result<()> {
    let dir = tempfile::tempdir().unwrap();
    let dir = dir.path();
    let db = open(&uri(dir, "db"));
    let (change, mut receipt) = update(1);
    // Span multiple zstd blocks, including a value larger than the read buffer.
    receipt.payload = Value::Str("archive record ".repeat(32_768));
    db.commit("main", Revision(0), change, receipt)?;
    let archive_path = dir.join("snap").display().to_string();
    db.manage(Archive {
        archive_path: archive_path.clone(),
    })?;
    let restore = |name| Restore {
        archive_path: archive_path.clone(),
        target_uri: uri(dir, name),
    };
    db.manage(restore("good"))?;
    assert_eq!(
        open(&uri(dir, "good")).get_receipt("1")?,
        db.get_receipt("1")?
    );

    let data = fs::read(&archive_path).unwrap();
    let reject = |bytes: &[u8]| {
        fs::write(&archive_path, bytes).unwrap();
        assert_eq!(
            db.manage(restore("bad")).unwrap_err().code,
            ErrorCode::StorageCorrupt
        );
        assert!(!dir.join("bad").exists());
    };
    reject(&data[..data.len() - 1]);
    let mut checksum = data.clone();
    *checksum.last_mut().unwrap() ^= 1;
    reject(&checksum);
    reject(&[&data[..], b"junk"].concat());
    reject(&data.repeat(2));
    let mut raw = zstd::decode_all(&data[..]).unwrap();
    *raw.last_mut().unwrap() ^= 1;
    reject(&zstd::encode_all(&raw[..], 0).unwrap());
    Ok(())
}

#[test]
fn archive_quota_counts_finished_compressed_file() -> Result<()> {
    let dir = tempfile::tempdir().unwrap();
    let dir = dir.path();
    let db = open(&uri(dir, "db"));
    let archive = |name: &str| Archive {
        archive_path: dir.join(name).display().to_string(),
    };
    db.manage(archive("reference"))?;
    let size = fs::metadata(dir.join("reference")).unwrap().len();
    let err = db
        .with_write_limit(size - 1)
        .manage(archive("snap"))
        .unwrap_err();
    assert_eq!(err.code, ErrorCode::BudgetExceeded);
    assert!(!dir.join("snap").exists());
    assert!(!fs::read_dir(dir).unwrap().any(|p| p
        .unwrap()
        .file_name()
        .to_string_lossy()
        .starts_with(".archive-")));
    db.with_write_limit(size).manage(archive("snap"))?;
    assert_eq!(
        db.manage(archive("snap")).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    Ok(())
}
