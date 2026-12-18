use super::{error, Block, MemoryBackend, Record, Root, State};
use crate::blocks::Content;
use crate::{Hash32, KernelError, ManageCommand, Revision, Snapshot, Value};
use meanwhile_model::ErrorCode;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, RwLock};

fn map<const N: usize>(fields: [(&str, Value); N]) -> Value {
    Value::Map(fields.into_iter().map(|(k, v)| (k.to_owned(), v)).collect())
}
pub(super) fn revision(r: Revision) -> Value {
    i64::try_from(r.0)
        .map(Value::Int)
        .unwrap_or_else(|_| Value::Str(r.0.to_string()))
}
fn position(name: String, r: Revision) -> Value {
    map([("branch", Value::Str(name)), ("revision", revision(r))])
}
fn refs(values: &BTreeMap<String, Revision>) -> Value {
    Value::Map(
        values
            .iter()
            .map(|(name, r)| (name.clone(), revision(*r)))
            .collect(),
    )
}
fn check_name<T>(values: &BTreeMap<String, T>, name: &str) -> Result<(), KernelError> {
    if name.trim().is_empty() {
        return Err(error(ErrorCode::SchemaInvalid, "empty name"));
    }
    if values.contains_key(name) {
        return Err(error(ErrorCode::VersionConflict, "name already in use"));
    }
    Ok(())
}
fn hash(value: Option<Hash32>) -> Value {
    value
        .map(|v| Value::Str(v.0.iter().map(|byte| format!("{byte:02x}")).collect()))
        .unwrap_or(Value::Null)
}

impl State {
    pub(super) fn manage(
        &mut self,
        cmd: ManageCommand,
        root: impl Fn(Revision, &Record) -> Result<Block<Root>, KernelError>,
    ) -> Result<Value, KernelError> {
        use ManageCommand::*;
        match cmd {
            ListBranches => Ok(map([
                ("active", Value::Str(self.active.clone())),
                ("branches", refs(&self.branches)),
                ("tags", refs(&self.tags)),
            ])),
            CreateBranch {
                name,
                from_branch,
                at,
            } => {
                check_name(&self.branches, &name)?;
                let from = self.resolve(&from_branch, at)?;
                let rev = self.next_revision()?;
                let base = &self.history[&from];
                self.publish(&name, root(from, base)?.successor(rev, from), base.undo_to);
                Ok(position(name, rev))
            }
            SwitchBranch { name } => {
                let head = self.head(&name)?;
                self.active.clone_from(&name);
                Ok(position(name, head))
            }
            Tag { name, branch, at } => {
                check_name(&self.tags, &name)?;
                let rev = self.resolve(&branch, at)?;
                self.tags.insert(name.clone(), rev);
                Ok(map([
                    ("tag", Value::Str(name)),
                    ("revision", revision(rev)),
                ]))
            }
            Undo {
                branch,
                expected_rev,
            } => {
                let target = self.undo_target(&branch, expected_rev)?;
                if self.history[&expected_rev].meta.lock_id()
                    != self.history[&target].meta.lock_id()
                {
                    return Err(error(
                        ErrorCode::GuardRejected,
                        "blueprint_approval_required",
                    ));
                }
                let rev = self.next_revision()?;
                let base = &self.history[&target];
                self.publish(
                    &branch,
                    root(target, base)?.successor(rev, expected_rev),
                    base.undo_to,
                );
                Ok(position(branch, rev))
            }
            Timeline {
                branch,
                cursor,
                limit,
            } => self.timeline(&branch, cursor, limit),
            Diff {
                from,
                to,
                authorized_scopes,
            } => {
                let get = |rev| {
                    let record = self
                        .history
                        .get(&rev)
                        .ok_or_else(|| error(ErrorCode::NotFound, "unknown revision"))?;
                    root(rev, record)
                };
                let (left, right) = (get(from)?, get(to)?);
                let mut scopes = BTreeMap::new();
                for scope in authorized_scopes {
                    let a = left.scope_root_hash(&scope)?;
                    let b = right.scope_root_hash(&scope)?;
                    if a != b {
                        scopes.insert(scope.0, map([("from", hash(a)), ("to", hash(b))]));
                    }
                }
                let locks = (
                    self.history[&from].meta.lock_id(),
                    self.history[&to].meta.lock_id(),
                );
                if locks.0 != locks.1 {
                    Ok(map([
                        ("scopes", Value::Map(scopes)),
                        ("from_lock", hash(locks.0)),
                        ("to_lock", hash(locks.1)),
                    ]))
                } else {
                    Ok(map([("scopes", Value::Map(scopes))]))
                }
            }
            Copy {
                target_uri,
                branch,
                at,
            } => {
                check_name(&self.copies, &target_uri)?;
                let rev = self.resolve(&branch, at)?;
                let mut dest = self.copy_at(rev);
                for record in dest.history.values() {
                    record.root.share(&mut dest.cache);
                }
                self.copies.insert(
                    target_uri.clone(),
                    MemoryBackend(Arc::new(RwLock::new(dest))),
                );
                Ok(map([
                    ("target_uri", Value::Str(target_uri)),
                    ("revision", revision(rev)),
                ]))
            }
            Archive { .. } | Restore { .. } => Err(error(
                ErrorCode::SchemaInvalid,
                "archive operations require a persistent backend",
            )),
        }
    }

    fn timeline(
        &self,
        branch: &str,
        cursor: Option<String>,
        limit: u32,
    ) -> Result<Value, KernelError> {
        let start = if let Some(cursor) = cursor {
            let invalid = || error(ErrorCode::InvalidContinuation, "invalid timeline cursor");
            let (name, rev) = cursor.rsplit_once(':').ok_or_else(invalid)?;
            if name != branch {
                return Err(invalid());
            }
            let rev = Revision(rev.parse().map_err(|_| invalid())?);
            self.resolve(branch, Some(rev)).map_err(|_| invalid())?
        } else {
            self.head(branch)?
        };
        let mut lineage = self.lineage(start);
        let entries = lineage
            .by_ref()
            .take(limit as usize)
            .map(|r| {
                let record = &self.history[&r];
                let parent = record.parent;
                let mut entry = map([
                    ("revision", revision(r)),
                    ("parent_rev", parent.map(revision).unwrap_or(Value::Null)),
                ]);
                // The restored data and program may also be reachable through
                // a normal upgrade. Identify undo by its logical history link.
                if record.undo_to != parent
                    && parent
                        .is_some_and(|p| self.history[&p].meta.lock_id() != record.meta.lock_id())
                {
                    if let Value::Map(fields) = &mut entry {
                        fields.insert("op".into(), Value::Str("undo_blueprint".into()));
                    }
                }
                entry
            })
            .collect();
        let next = lineage
            .next()
            .map(|r| Value::Str(format!("{branch}:{}", r.0)))
            .unwrap_or(Value::Null);
        Ok(map([
            ("entries", Value::List(entries)),
            ("next_cursor", next),
        ]))
    }

    // A selected history becomes main in its own namespace. Never copy sibling
    // branch receipts, tags, or outbox entries into the destination.
    pub(super) fn copy_at(&self, rev: Revision) -> Self {
        let lineage: BTreeSet<_> = self.lineage(rev).collect();
        Self {
            active: "main".into(),
            branches: BTreeMap::from([("main".into(), rev)]),
            history: lineage
                .iter()
                .map(|r| (*r, self.history[r].clone()))
                .collect(),
            tags: self
                .tags
                .iter()
                .filter(|(_, r)| lineage.contains(r))
                .map(|(k, r)| (k.clone(), *r))
                .collect(),
            receipts: self
                .receipts
                .iter()
                .filter(|(_, v)| lineage.contains(&v.revision))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
            outbox: self
                .outbox
                .iter()
                .filter(|e| lineage.contains(&e.revision))
                .cloned()
                .collect(),
            ..Self::default()
        }
    }
}
