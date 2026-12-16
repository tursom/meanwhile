//! SQLite-only history of committed branch heads. The records table remains
//! the complete current KV store, so logical copies never copy this history.
//! Keep one image per overwritten branch per commit. An idle workspace in
//! another process holds no lock, so we cannot infer a safe pruning fence.
use super::*;

pub(super) fn fence(conn: &Connection) -> Result<i64> {
    Ok(conn
        .prepare_cached("SELECT max(rowid) FROM records")?
        .query_row([], |row| row.get::<_, Option<i64>>(0))?
        .unwrap_or(0))
}

pub(super) fn put(
    conn: &Connection,
    committed: &mut Option<i64>,
    key: &[u8],
    bytes: &[u8],
) -> Result<()> {
    // BEGIN IMMEDIATE excludes other writers. Only the first replacement
    // of a previously committed head can match, even across savepoints.
    let start = match *committed {
        Some(start) => start,
        None => *committed.insert(fence(conn)?),
    };
    let old = conn
        .prepare_cached("SELECT rowid,v FROM records WHERE k=? AND rowid<=?")?
        .query_row((key, start), |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, Vec<u8>>(1)?))
        })
        .optional()?;
    if let Some((since, value)) = old {
        // Lazy DDL is part of this same write transaction. No migration on
        // open, no backfill, and a failed first overwrite rolls it back too.
        conn.prepare_cached(
            "CREATE TABLE IF NOT EXISTS branch_history(
                k BLOB NOT NULL, since INTEGER NOT NULL, v BLOB NOT NULL,
                PRIMARY KEY(k,since)
             ) WITHOUT ROWID",
        )?
        .execute([])?;
        conn.prepare_cached("INSERT INTO branch_history(k,since,v) VALUES (?,?,?)")?
            .execute((key, since, value))?;
    }
    // Allocate before replacing even if this key owns the maximum rowid.
    // Explicit +1 fails on overflow instead of SQLite choosing a random hole.
    conn.prepare_cached(
        "INSERT OR REPLACE INTO records(rowid,k,v) VALUES ((SELECT max(rowid)+1 FROM records),?,?)",
    )?
    .execute((key, bytes))?;
    Ok(())
}

pub(super) fn get(conn: &Connection, key: &[u8], fence: i64) -> Result<Option<Vec<u8>>> {
    let mut stmt = conn.prepare_cached("SELECT rowid,v FROM records WHERE k=?")?;
    let mut rows = stmt.query([key])?;
    let Some(row) = rows.next()? else {
        return Ok(None);
    };
    if row.get::<_, i64>(0)? <= fence {
        return Ok(Some(row.get(1)?));
    }
    if !has_history(conn)? {
        return Ok(None);
    }
    previous(conn, key, fence)
}

pub(super) fn has_history(conn: &Connection) -> Result<bool> {
    // Check inside the current short read transaction. Another process may
    // have created the table since this connection or workspace was opened.
    Ok(conn
        .prepare_cached("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='branch_history'")?
        .exists([])?)
}

pub(super) fn previous(conn: &Connection, key: &[u8], fence: i64) -> Result<Option<Vec<u8>>> {
    // Seek directly to the last version visible at this fence. No match if
    // the branch was created later, even if it has since been overwritten.
    Ok(conn
        .prepare_cached(
            "SELECT v FROM branch_history WHERE k=? AND since<=? ORDER BY since DESC LIMIT 1",
        )?
        .query_row((key, fence), |r| r.get(0))
        .optional()?)
}
