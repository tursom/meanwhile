use super::*;

const SIDE: &[u8] = "F支线".as_bytes();
const TAG: &[u8] = "T书签".as_bytes();

fn check_view(db: &mut Sqlite, expected: &[(&[u8], &[u8])]) -> Result<()> {
    db.transaction(false, |r| {
        for &(k, v) in expected {
            assert_eq!(r.required(k)?, v);
        }
        for k in [b"Fmain".as_slice(), SIDE, TAG] {
            if !expected.iter().any(|&(key, _)| key == k) {
                assert_eq!(r.get(k)?, None);
            }
        }
        for reverse in [false, true] {
            let range = Scan {
                start: b"",
                end: b"\xff",
                reverse,
            };
            let mut i = 0;
            r.scan(range, &mut |k, v| {
                let index = if reverse { expected.len() - 1 - i } else { i };
                assert_eq!((k, v), expected[index]);
                i += 1;
                Ok(ControlFlow::Continue(()))
            })?;
            assert_eq!(i, expected.len());

            let mut branches = expected.iter().filter(|(k, _)| k.starts_with(b"F"));
            let mut first = if reverse {
                branches.next_back()
            } else {
                branches.next()
            };
            r.scan(
                Scan {
                    start: b"F",
                    end: b"G",
                    reverse,
                },
                &mut |k, v| {
                    assert_eq!(Some(&(k, v)), first.take());
                    Ok(ControlFlow::Break(()))
                },
            )?;
            assert!(first.is_none());
        }
        Ok(())
    })?;
    assert!(db.conn.is_autocommit());
    Ok(())
}

#[test]
fn snapshots_keep_distinct_branch_versions_across_processes() -> Result<()> {
    const CHILD: &str = "MEANWHILE_TEST_SQLITE_BRANCH_CHILD";
    if let Some(path) = std::env::var_os(CHILD) {
        let mut writer = Sqlite::open(Path::new(&path), false)?;
        writer.conn.busy_timeout(Duration::ZERO)?;
        return writer.transaction(true, |r| {
            r.put(b"C", b"1")?;
            r.put(b"Fmain", b"one")?;
            r.put(SIDE, b"new")?;
            r.put(TAG, b"one")
        });
    }

    let dir = tempfile::tempdir()?;
    let path = dir.path().join("branches.db");
    let mut writer = Sqlite::open(&path, true)?;
    writer.transaction(true, |r| {
        r.put(b"C", b"0")?;
        r.put(b"Fmain", b"zero")
    })?;
    let tables = "SELECT count(*) FROM sqlite_schema WHERE type='table'";
    assert_eq!(
        writer.conn.query_row(tables, [], |r| r.get::<_, i64>(0))?,
        1
    );
    let mut old = Sqlite::open_readonly(&path)?;
    old.workspace(false)?;
    let initial: &[(&[u8], &[u8])] = &[(b"C", b"0"), (b"Fmain", b"zero")];
    check_view(&mut old, initial)?;
    let child = std::process::Command::new(std::env::current_exe()?)
        .arg("snapshots_keep_distinct_branch_versions_across_processes")
        .env(CHILD, &path)
        .output()?;
    assert!(child.status.success(), "{child:?}");
    check_view(&mut old, initial)?;
    let mut middle = Sqlite::open_readonly(&path)?;
    middle.workspace(false)?;
    writer.workspace(true)?;
    writer.transaction(true, |r| {
        r.put(b"C", b"2")?;
        r.put(b"Fmain", b"two")?;
        r.put(SIDE, b"later")
    })?;
    writer.end(true)?;
    check_view(&mut old, initial)?;
    check_view(
        &mut middle,
        &[
            (b"C", b"1"),
            (b"Fmain", b"one"),
            (SIDE, b"new"),
            (TAG, b"one"),
        ],
    )?;
    old.end(false)?;
    middle.end(true)?;
    check_view(
        &mut old,
        &[
            (b"C", b"2"),
            (b"Fmain", b"two"),
            (SIDE, b"later"),
            (TAG, b"one"),
        ],
    )
}

#[test]
fn staged_branch_edits_shadow_history_and_roll_back() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("stage.db");
    let mut db = Sqlite::open(&path, true)?;
    db.transaction(true, |r| {
        r.put(b"C", b"0")?;
        r.put(b"Fmain", b"old")
    })?;
    let mut stage = Sqlite::open(&path, false)?;
    stage.workspace(true)?;
    db.transaction(true, |r| {
        r.put(b"C", b"1")?;
        r.put(b"Fmain", b"winner")?;
        r.put(SIDE, b"other")
    })?;
    check_view(&mut stage, &[(b"C", b"0"), (b"Fmain", b"old")])?;
    stage.transaction(true, |r| {
        r.put(b"Fmain", b"mine")?;
        r.put(SIDE, b"side")?;
        r.put(TAG, b"tag")
    })?;
    let failed = stage.transaction(true, |r| {
        r.put(b"Fmain", b"discard")?;
        assert_eq!(r.required(b"Fmain")?, b"discard");
        Err::<(), _>(Error::Missing)
    });
    assert!(matches!(failed, Err(Error::Missing)));
    check_view(
        &mut stage,
        &[
            (b"C", b"0"),
            (b"Fmain", b"mine"),
            (SIDE, b"side"),
            (TAG, b"tag"),
        ],
    )?;
    assert!(matches!(stage.end(true), Err(Error::Conflict(_))));
    stage.workspace(true)?;
    stage.transaction(true, |r| r.put(b"Fmain", b"discard"))?;
    stage.end(false)?;
    check_view(
        &mut db,
        &[(b"C", b"1"), (b"Fmain", b"winner"), (SIDE, b"other")],
    )
}

#[test]
fn legacy_initialization_and_savepoints_keep_only_committed_images() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("legacy.db");
    let mut db = Sqlite::open(&path, true)?;
    db.transaction(true, |r| r.put(b"C", b"inline"))?;
    let mut legacy = Sqlite::open_readonly(&path)?;
    legacy.workspace(false)?;
    db.transaction(true, |r| {
        r.put(b"Fmain", b"draft")?;
        r.put(b"Fmain", b"first")?;
        r.put(TAG, b"tag")?;
        r.put(b"C", b"split")
    })?;
    check_view(&mut legacy, &[(b"C", b"inline")])?;
    assert!(!branches::has_history(&db.conn)?);
    let mut first = Sqlite::open_readonly(&path)?;
    first.workspace(false)?;
    let initial = branches::fence(&db.conn)?;

    // T sorts after F. A duplicate tag must roll back even the history DDL
    // and head replacement already executed by this publication.
    db.workspace(true)?;
    db.transaction(true, |r| {
        r.put(b"C", b"discard")?;
        r.put(b"Fmain", b"discard")?;
        r.put(TAG, b"duplicate")
    })?;
    assert!(db.end(true).is_err());
    assert!(!branches::has_history(&db.conn)?);
    assert_eq!(branches::fence(&db.conn)?, initial);
    check_view(
        &mut db,
        &[(b"C", b"split"), (b"Fmain", b"first"), (TAG, b"tag")],
    )?;

    db.begin(true)?;
    db.group("group")?;
    db.transaction(true, |r| r.put(b"Fmain", b"discard"))?;
    assert!(branches::has_history(&db.conn)?);
    db.group("discard")?;
    assert!(!branches::has_history(&db.conn)?);
    assert_eq!(branches::fence(&db.conn)?, initial);
    db.transaction(true, |r| r.put(b"Fmain", b"draft"))?;
    let draft = branches::fence(&db.conn)?;
    assert!(draft > initial);
    db.transaction(true, |r| {
        r.put(b"Fmain", b"second")?;
        r.put(b"C", b"next")
    })?;
    assert!(branches::fence(&db.conn)? > draft);
    db.end(true)?;

    db.begin(true)?;
    db.transaction(true, |r| r.put(b"Fmain", b"rollback"))?;
    db.end(false)?;
    let count: i64 = db
        .conn
        .query_row("SELECT count(*) FROM branch_history", [], |r| r.get(0))?;
    assert_eq!(count, 1);
    check_view(&mut legacy, &[(b"C", b"inline")])?;
    check_view(
        &mut first,
        &[(b"C", b"split"), (b"Fmain", b"first"), (TAG, b"tag")],
    )?;
    check_view(
        &mut db,
        &[(b"C", b"next"), (b"Fmain", b"second"), (TAG, b"tag")],
    )?;
    let check: String = db
        .conn
        .query_row("PRAGMA integrity_check", [], |r| r.get(0))?;
    assert_eq!(check, "ok");
    legacy.end(false)?;
    first.end(false)
}
