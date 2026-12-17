use crate::{
    blocks, decode, encode,
    storage::{Backend, Memory, Records},
    Error, Result,
};
use meanwhile_vm::PlanCache;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

#[cfg(feature = "sqlite")]
pub(crate) mod copy;
mod host;
mod refs;
mod timeline;

pub trait WorldStore {
    fn execute(&mut self, command: Command) -> Result<Value>;
    fn begin(&mut self, intent: Intent) -> Result<Candidate>;
    fn settle(&mut self, candidate: Candidate, outcome: Outcome, preview: bool) -> Result<Value>;
}

/// Trusted requests are identified by their intent, not by a nondeterministic
/// renderer or model reply. Never persist the intent as part of a receipt.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Intent {
    pub kind: String,
    pub payload: Value,
    pub branch: String,
    pub expected: Position,
    pub request_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Outcome {
    pub state: Value,
    pub private: Value,
    pub summary: Value,
    pub result: Value,
    #[serde(default)]
    pub journal: Option<crate::journal::Journal>,
}

pub struct Candidate {
    local_private: bool,
    #[cfg_attr(not(feature = "python"), allow(dead_code))]
    pub(crate) external_receipt: bool,
    intent: Intent,
    digest: String,
    save_id: String,
    next: u64,
    baseline: Option<Node>,
    state: Value,
    private: Value,
    replay: Option<Value>,
}

impl Candidate {
    pub fn inputs(&self) -> Value {
        if let Some(result) = &self.replay {
            return json!({"replayed":true,"result":result});
        }
        json!({"replayed":false,"state":self.state,"private":self.private,
              "save_id":self.save_id,"next":self.next})
    }
}

pub struct Engine {
    backend: Store,
    plans: PlanCache,
}
enum Store {
    Memory(Memory),
    #[cfg(feature = "lsm")]
    Lsm(Box<crate::storage::lsm::Lsm>),
    #[cfg(feature = "lsm")]
    BlobSlot(Box<crate::storage::lsm::BlobSlot>),
    #[cfg(feature = "sqlite")]
    Sqlite(crate::storage::sqlite::Sqlite),
}

impl Engine {
    pub fn memory() -> Self {
        Self {
            backend: Store::Memory(Memory::default()),
            plans: PlanCache::default(),
        }
    }
    #[cfg(feature = "sqlite")]
    pub fn sqlite(path: impl AsRef<std::path::Path>, create: bool) -> Result<Self> {
        Ok(Self {
            backend: Store::Sqlite(crate::storage::sqlite::Sqlite::open(path.as_ref(), create)?),
            plans: PlanCache::default(),
        })
    }
    /// Exclusive, local directory. Never used implicitly for a SQLite slot.
    #[cfg(feature = "lsm")]
    pub fn lsm(
        path: impl AsRef<std::path::Path>,
        create: bool,
        kind: crate::LsmKind,
    ) -> Result<Self> {
        let store = crate::storage::lsm::Lsm::open(path.as_ref(), create, kind)?;
        Ok(Self {
            backend: Store::Lsm(Box::new(store)),
            ..Self::memory()
        })
    }

    /// Drain active memtables for inspection. Commits already sync their WAL.
    #[cfg(feature = "lsm")]
    pub fn flush_lsm(&mut self) -> Result<()> {
        match &mut self.backend {
            Store::Lsm(db) => db.flush(),
            _ => Err(Error::Invalid("expected an LSM store")),
        }
    }

    pub fn request(&mut self, input: Value) -> Result<Value> {
        self.execute(serde_json::from_value(input)?)
    }
    pub fn import(&mut self, reader: impl std::io::BufRead) -> Result<Value> {
        self.backend
            .run(true, |tx| crate::transfer::ingest(tx, reader))
    }
}

impl Store {
    fn run<T>(
        &mut self,
        write: bool,
        run: impl FnOnce(&mut dyn Records) -> Result<T>,
    ) -> Result<T> {
        match self {
            Store::Memory(db) => db.transaction(write, run),
            #[cfg(feature = "lsm")]
            Store::Lsm(db) => db.transaction(write, run),
            #[cfg(feature = "lsm")]
            Store::BlobSlot(db) => db.transaction(write, run),
            #[cfg(feature = "sqlite")]
            Store::Sqlite(db) => db.transaction(write, run),
        }
    }
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum Command {
    Start {
        save_id: String,
        state: Value,
        #[serde(default)]
        private: Value,
        #[serde(default)]
        summary: Value,
    },
    Info,
    #[serde(rename = "catalog")]
    CatalogView {
        branch: Option<String>,
        tag: Option<String>,
    },
    Nodes,
    NodeCount,
    NodePage {
        limit: usize,
        cursor: Option<String>,
        ancestor: Option<u64>,
        #[serde(default)]
        reverse: bool,
        #[serde(default)]
        summaries: bool,
    },
    CheckTimeline,
    Preference {
        name: String,
        value: String,
        #[serde(default)]
        compact: bool,
    },
    LookupReceipt {
        request_id: String,
        digest: Option<String>,
    },
    RecordReceipt {
        request_id: String,
        digest: String,
        result: Value,
    },
    Read {
        node: u64,
        #[serde(default)]
        path: Vec<String>,
        #[serde(default)]
        section: Section,
    },
    Batch {
        node: u64,
        paths: Vec<Vec<String>>,
    },
    PrivateBatch {
        node: u64,
        keys: Vec<String>,
    },
    Fork {
        name: String,
        node: u64,
        #[serde(default)]
        compact: bool,
    },
    Tag {
        name: String,
        node: u64,
        #[serde(default)]
        compact: bool,
    },
    Checkout {
        branch: String,
        #[serde(default)]
        compact: bool,
    },
    Undo {
        branch: String,
        expected: Position,
        #[serde(default)]
        compact: bool,
    },
    MoveHead {
        branch: String,
        expected: Position,
        target: u64,
        #[serde(default)]
        compact: bool,
    },
    Receipt {
        request_id: String,
    },
    FindReceipt {
        request_id: String,
    },
    Preview {
        turn: Turn,
    },
    Commit {
        turn: Turn,
    },
}

#[derive(Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum Section {
    #[default]
    State,
    Private,
    Summary,
    Record,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Turn {
    branch: String,
    expected: Position,
    request_id: String,
    #[serde(default)]
    edits: Vec<Edit>,
    #[serde(default)]
    summary: Value,
    #[serde(default)]
    result: Value,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Edit {
    Set {
        path: Vec<String>,
        value: Value,
    },
    Delete {
        path: Vec<String>,
    },
    SetPrivate {
        path: Vec<String>,
        value: Value,
    },
    DeletePrivate {
        path: Vec<String>,
    },
    Calculate {
        path: Vec<String>,
        expr: Value,
        inputs: BTreeMap<String, Vec<String>>,
    },
    Query {
        path: Vec<String>,
        graph: Vec<String>,
        plan: Value,
    },
}

#[derive(Serialize, Deserialize, PartialEq, Debug, Clone)]
#[serde(deny_unknown_fields)]
pub struct Position {
    pub head: u64,
    pub revision: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Catalog {
    #[serde(skip)]
    refs: Option<refs::Index>,
    pub save_id: String,
    pub active: String,
    pub active_revision: u64,
    pub branches: BTreeMap<String, Position>,
    pub tags: BTreeMap<String, u64>,
    pub preferences: Value,
    pub next: u64,
    // Absent only in the original decimal-key layout. Never infer this from `next`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub node_count: Option<u64>,
}
#[derive(Serialize, Deserialize, PartialEq)]
pub(crate) struct Node {
    pub parent: Option<u64>,
    pub step: u64,
    pub state: String,
    pub private: String,
    pub summary: String,
}

fn increment(n: u64) -> Result<u64> {
    n.checked_add(1).ok_or(Error::Invalid("counter overflow"))
}
pub(crate) fn name(s: &str) -> Result<()> {
    if s.trim().is_empty() || s.len() > 1024 {
        return Err(Error::Invalid("invalid name"));
    }
    Ok(())
}
const CATALOG: &[u8] = b"C";
const META: u8 = 10;
const NODE: u8 = 11;
const RECEIPT: u8 = 12;
pub(crate) fn fresh(tx: &dyn Records) -> Result<()> {
    if tx.get(CATALOG)?.is_some() {
        return Err(Error::Conflict("already initialized"));
    }
    Ok(())
}
pub(crate) fn publish(tx: &mut dyn Records, catalog: &Catalog) -> Result<Value> {
    catalog.persist(tx)?;
    catalog.info(tx)
}

// Exact replay, not re-rendering. Only factor out the rendered string if the
// original text can be reconstructed losslessly, including prefix and newlines.
pub(crate) fn save_receipt(
    tx: &mut dyn Records,
    id: &str,
    digest: &str,
    mut result: Value,
) -> Result<()> {
    name(id)?;
    let key = format!("R{id}");
    if tx.get(key.as_bytes())?.is_some() {
        return Err(Error::Conflict("duplicate request"));
    }
    let parts = match (result["text"].as_str(), result["rendered"].as_str()) {
        (Some(text), Some(r)) if !r.is_empty() => text
            .split_once(r)
            .map(|(a, b)| [a.to_owned(), b.to_owned()]),
        _ => None,
    };
    if parts.is_some() {
        result.as_object_mut().unwrap().remove("text");
    }
    let rendered = result
        .as_object_mut()
        .and_then(|m| m.remove("rendered"))
        .map(|v| blocks::store(tx, v))
        .transpose()?;
    tx.put(
        key.as_bytes(),
        &encode(
            RECEIPT,
            &json!({"digest":digest,"result":result,"rendered":rendered,"parts":parts}),
        )?,
    )
}

fn receipt(tx: &dyn Records, id: &str, expected: Option<&str>) -> Result<Option<Value>> {
    let Some(bytes) = tx.get(format!("R{id}").as_bytes())? else {
        return Ok(None);
    };
    let mut row = decode(RECEIPT, &bytes)?;
    if expected.is_some_and(|d| row["digest"] != d) {
        return Err(Error::Conflict("request id already used"));
    }
    let mut result = row["result"].take();
    if let Some(link) = row["rendered"].as_str() {
        result["rendered"] = blocks::read(tx, link, &[])?;
    }
    if !row["parts"].is_null() {
        let [a, b]: [String; 2] = serde_json::from_value(row["parts"].take())?;
        let rendered = result["rendered"]
            .as_str()
            .ok_or(Error::Invalid("receipt"))?;
        result["text"] = Value::String(a + rendered + &b);
    }
    Ok(Some(result))
}

impl Engine {
    pub(crate) fn begin_mode(&mut self, intent: Intent, local: bool) -> Result<Candidate> {
        #[cfg(feature = "stage-timing")]
        crate::stages::start();
        name(&intent.request_id)?;
        name(&intent.branch)?;
        name(&intent.kind)?;
        self.backend.run(false, |tx| {
            let catalog = Catalog::load(tx)?;
            let digest = hex::encode(Sha256::digest(serde_json::to_vec(&(
                "world-intent/1",
                &catalog.save_id,
                &intent,
            ))?));
            let replay = receipt(tx, &intent.request_id, Some(&digest))?;
            let (baseline, state, private, local_private) = if replay.is_some() {
                (None, Value::Null, Value::Null, false)
            } else {
                if catalog.branch(tx, &intent.branch)?.as_ref() != Some(&intent.expected) {
                    return Err(Error::Conflict("stale position"));
                }
                let base = catalog.node(tx, intent.expected.head)?;
                let state = blocks::read(tx, &base.state, &[])?;
                #[cfg(feature = "stage-timing")]
                crate::stages::mark("public_base");
                let header = if local && intent.kind == "play" {
                    crate::journal::local_header(tx, &base.private, &state)?
                } else {
                    None
                };
                let local_private = header.is_some();
                let mut private = match header {
                    Some(header) => header,
                    None => blocks::read(tx, &base.private, &[])?,
                };
                crate::journal::layers::check_policy(&private)?;
                crate::journal::domains::hydrate(&state, &mut private)?;
                #[cfg(feature = "stage-timing")]
                crate::stages::mark("private_base");
                (Some(base), state, private, local_private)
            };
            Ok(Candidate {
                local_private,
                external_receipt: false,
                intent,
                digest,
                save_id: catalog.save_id,
                next: catalog.next,
                baseline,
                state,
                private,
                replay,
            })
        })
    }
}

impl WorldStore for Engine {
    fn begin(&mut self, intent: Intent) -> Result<Candidate> {
        self.begin_mode(intent, false)
    }

    fn settle(
        &mut self,
        candidate: Candidate,
        mut outcome: Outcome,
        preview: bool,
    ) -> Result<Value> {
        #[cfg(feature = "stage-timing")]
        crate::stages::start();
        let Candidate {
            local_private,
            external_receipt,
            intent,
            digest,
            save_id,
            next,
            baseline,
            state,
            mut private,
            ..
        } = candidate;
        if external_receipt {
            let allowed = match &self.backend {
                #[cfg(feature = "sqlite")]
                Store::Sqlite(db) => db.writing(),
                #[cfg(feature = "lsm")]
                Store::BlobSlot(db) => db.writing(),
                _ => false,
            };
            if !allowed {
                return Err(Error::Invalid(
                    "external receipt requires a write transaction",
                ));
            }
        }
        let base = baseline.ok_or(Error::Invalid("replayed request has no working set"))?;
        let step = increment(base.step)?;
        if outcome.state["step"] != step
            || !outcome.private.is_object()
            || !outcome.result.is_object()
            || outcome.summary["step"] != step
        {
            return Err(Error::Invalid("invalid candidate state"));
        }
        if local_private && outcome.private != private {
            return Err(Error::Invalid("local play cannot edit private records"));
        }
        let rehearsed = crate::settlement::validate(&intent, &state, &private, &outcome, preview)?;
        #[cfg(feature = "stage-timing")]
        crate::stages::mark("validate");
        if let Some(mut journal) = outcome.journal {
            if local_private {
                private = self.backend.run(false, |tx| {
                    journal.working_set(tx, &base.private, &state, &outcome.state, &save_id, next)
                })?;
                outcome.private = private.clone();
            }
            let witnesses = journal.matter_witnesses.take();
            let accepted =
                journal.apply(&state, &outcome.state, &mut outcome.private, &save_id, next)?;
            crate::journal::layers::publish(
                &mut outcome.private,
                &outcome.state,
                rehearsed,
                &accepted,
            )?;
            if intent.kind == "play.matters" {
                crate::journal::matters::apply(
                    &intent.payload["evidence"],
                    &witnesses,
                    &outcome.state,
                    &mut outcome.private,
                    &accepted,
                )?;
            }
        }
        crate::journal::bindings::refresh(
            &state,
            &outcome.state,
            &private,
            &mut outcome.private,
            &intent,
        )?;
        crate::journal::domains::publish(
            &state,
            &mut outcome.state,
            &mut private,
            &mut outcome.private,
        )?;
        crate::recall::refresh(&private, &mut outcome.private)?;
        #[cfg(feature = "stage-timing")]
        crate::stages::mark("journal");
        // Compute the edit trie before requesting a database write lock.
        let changes = blocks::Changes::between(&state, outcome.state)?;
        let scoped = blocks::Changes::between(&private, outcome.private)?;
        #[cfg(feature = "stage-timing")]
        crate::stages::mark("diff");
        let result = self.backend.run(!preview, |tx| {
            let mut catalog = Catalog::load(tx)?;
            if catalog.save_id != save_id {
                return Err(Error::Conflict("different world"));
            }
            if let Some(original) = receipt(tx, &intent.request_id, Some(&digest))? {
                return Ok(json!({"replayed":true,"result":original}));
            }
            if catalog.next != next || catalog.node(tx, intent.expected.head)? != base {
                return Err(Error::Conflict("candidate baseline changed"));
            }
            catalog.advance(tx, &intent.branch, &intent.expected, next)?;
            let record = Node {
                parent: Some(intent.expected.head),
                step,
                state: changes.update(tx, &base.state)?,
                private: scoped.update(tx, &base.private)?,
                summary: blocks::single(tx, &outcome.summary)?,
            };
            finish(
                tx,
                &mut catalog,
                &intent.branch,
                (!external_receipt).then_some((&intent.request_id, &digest)),
                record,
                outcome.result,
                !preview,
            )
        });
        #[cfg(feature = "stage-timing")]
        crate::stages::mark("publish");
        result
    }

    fn execute(&mut self, command: Command) -> Result<Value> {
        let write = !matches!(
            command,
            Command::Info
                | Command::CatalogView { .. }
                | Command::Nodes
                | Command::NodeCount
                | Command::NodePage { .. }
                | Command::CheckTimeline
                | Command::LookupReceipt { .. }
                | Command::Read { .. }
                | Command::Batch { .. }
                | Command::PrivateBatch { .. }
                | Command::Receipt { .. }
                | Command::Preview { .. }
                | Command::FindReceipt { .. }
        );
        self.backend
            .run(write, |tx| execute(tx, command, &mut self.plans))
    }
}

fn execute(tx: &mut dyn Records, command: Command, plans: &mut PlanCache) -> Result<Value> {
    use Command::*;
    if let Start {
        save_id,
        state,
        private,
        summary,
    } = command
    {
        fresh(tx)?;
        name(&save_id)?;
        if !state.is_object() || state.get("step").is_some_and(|s| s != 0) {
            return Err(Error::Invalid("invalid opening state"));
        }
        let mut private = if private.is_null() {
            json!({})
        } else {
            private
        };
        if !private.is_object() {
            return Err(Error::Invalid("private must be an object"));
        }
        if private.as_object().ok_or(Error::Missing)?.keys().any(|k| {
            k.starts_with("@engine/")
                || k.starts_with("@cognition/")
                || k.starts_with("@subjective/")
        }) || state["graph"].get("activities").is_some()
            || state["graph"].get("activity_facets").is_some()
        {
            return Err(Error::Invalid("protected opening records"));
        }
        crate::journal::layers::initialize(&mut private, &state)?;
        crate::recall::refresh(&Value::Null, &mut private)?;
        if private[crate::settlement::MANIFEST] == crate::journal::matters::FORMAT
            && private
                .as_object()
                .ok_or(Error::Missing)?
                .keys()
                .any(|key| key.ends_with("/matters/1"))
        {
            return Err(Error::Invalid("unexpected initial matter records"));
        }
        crate::journal::mark_unbound(&mut private)?;
        let first = Node {
            parent: None,
            step: 0,
            state: blocks::store(tx, state)?,
            private: blocks::store(tx, private)?,
            summary: blocks::single(tx, &summary)?,
        };
        let mut catalog = Catalog {
            refs: None,
            save_id,
            active: "main".into(),
            active_revision: 0,
            branches: BTreeMap::from([(
                "main".into(),
                Position {
                    head: 0,
                    revision: 0,
                },
            )]),
            tags: BTreeMap::new(),
            preferences: json!({}),
            next: 1,
            node_count: Some(0),
        };
        catalog.insert(tx, 0, first)?;
        return publish(tx, &catalog);
    }
    let raw = tx.required(CATALOG)?;
    let mut catalog = Catalog::parse(&raw)?;
    let compact = match command {
        Start { .. } => unreachable!(),
        Info => return catalog.info(tx),
        CatalogView { branch, tag } => {
            return catalog.selected(tx, branch.as_deref(), tag.as_deref());
        }
        Nodes => return catalog.small_tree(tx),
        NodeCount => return Ok(catalog.count(tx)?.into()),
        NodePage {
            limit,
            cursor,
            ancestor,
            reverse,
            summaries,
        } => {
            let page = timeline::Page {
                limit,
                ancestor,
                reverse,
                summaries,
            };
            return page.read(tx, &catalog, &raw, cursor);
        }
        CheckTimeline => return catalog.check_timeline(tx),
        Preference {
            name: key,
            value,
            compact,
        } => {
            name(&key)?;
            catalog.preferences[key] = value.into();
            compact
        }
        LookupReceipt { request_id, digest } => {
            return Ok(receipt(tx, &request_id, digest.as_deref())?.unwrap_or(Value::Null));
        }
        RecordReceipt {
            request_id,
            digest,
            result,
        } => {
            name(&digest)?;
            let id = result["node"]
                .as_u64()
                .ok_or(Error::Invalid("missing receipt node"))?;
            if catalog
                .branch(
                    tx,
                    result["branch"]
                        .as_str()
                        .ok_or(Error::Invalid("missing receipt branch"))?,
                )?
                .map(|p| p.head)
                != Some(id)
            {
                return Err(Error::Conflict("receipt is not for this revision"));
            }
            save_receipt(tx, &request_id, &digest, result)?;
            return Ok(Value::Null);
        }
        Read {
            node: id,
            path,
            section,
        } => {
            let record = catalog.node(tx, id)?;
            let root = match section {
                Section::State => record.state,
                Section::Private => record.private,
                Section::Summary => record.summary,
                Section::Record => {
                    return Ok(json!({"node":id,"step":record.step,"parent":record.parent,
                        "root":hex::encode(Sha256::digest(serde_json::to_vec(&(record.state,record.private))?))}))
                }
            };
            return blocks::read(tx, &root, &path);
        }
        PrivateBatch { node: id, keys } => {
            return blocks::read_keys(tx, &catalog.node(tx, id)?.private, &keys);
        }
        Batch { node: id, paths } => {
            let root = catalog.node(tx, id)?.state;
            return paths
                .iter()
                .map(|p| blocks::read(tx, &root, p))
                .collect::<Result<Vec<_>>>()
                .map(Value::Array);
        }
        Receipt { request_id } => return receipt(tx, &request_id, None)?.ok_or(Error::Missing),
        FindReceipt { request_id } => {
            return Ok(receipt(tx, &request_id, None)?.unwrap_or(Value::Null))
        }
        Fork {
            name: branch,
            node: id,
            compact,
        } => {
            name(&branch)?;
            catalog.node(tx, id)?;
            catalog.fork(tx, branch, id)?;
            compact
        }
        Tag {
            name: tag,
            node: id,
            compact,
        } => {
            name(&tag)?;
            catalog.node(tx, id)?;
            catalog.add_tag(tx, tag, id)?;
            compact
        }
        Checkout { branch, compact } => {
            if catalog.branch(tx, &branch)?.is_none() {
                return Err(Error::Missing);
            }
            catalog.active = branch;
            catalog.active_revision = increment(catalog.active_revision)?;
            compact
        }
        Undo {
            branch,
            expected,
            compact,
        } => {
            let parent = catalog
                .node(tx, expected.head)?
                .parent
                .ok_or(Error::Invalid("cannot undo opening"))?;
            catalog.advance(tx, &branch, &expected, parent)?;
            compact
        }
        MoveHead {
            branch,
            expected,
            target,
            compact,
        } => {
            let before = catalog.node(tx, expected.head)?;
            let after = catalog.node(tx, target)?;
            if before.parent != Some(target) && after.parent != Some(expected.head) {
                return Err(Error::Invalid("expected adjacent history nodes"));
            }
            catalog.advance(tx, &branch, &expected, target)?;
            compact
        }
        Preview { turn } => return evaluate(tx, &mut catalog, turn, plans, false),
        Commit { turn } => return evaluate(tx, &mut catalog, turn, plans, true),
    };
    if compact {
        catalog.persist(tx)?;
        catalog.selected(tx, None, None)
    } else {
        publish(tx, &catalog)
    }
}

fn evaluate(
    tx: &mut dyn Records,
    catalog: &mut Catalog,
    turn: Turn,
    plans: &mut PlanCache,
    publish_turn: bool,
) -> Result<Value> {
    name(&turn.request_id)?;
    let digest = hex::encode(Sha256::digest(serde_json::to_vec(&turn)?));
    if let Some(original) = receipt(tx, &turn.request_id, Some(&digest))? {
        return Ok(json!({"replayed":true,"result":original}));
    }
    let id = catalog.next;
    catalog.advance(tx, &turn.branch, &turn.expected, id)?;
    let before = catalog.node(tx, turn.expected.head)?;
    match blocks::read(tx, &before.private, &[crate::settlement::MANIFEST.into()]) {
        Err(Error::Missing) => (),
        Err(e) => return Err(e),
        Ok(_) => return Err(Error::Invalid("story requires a validated candidate")),
    }
    let step = increment(before.step)?;
    let mut public = blocks::Changes::default();
    public.add(vec!["step".into()], Some(step.into()))?;
    let mut private = blocks::Changes::default();
    let mut budget = 1_000_000;
    if turn.edits.len() > 4096 {
        return Err(Error::Invalid("edit budget exceeded"));
    }
    for edit in turn.edits {
        use Edit::*;
        let (target, path, value) = match edit {
            Set { path, value } => (&mut public, path, Some(value)),
            Delete { path } => (&mut public, path, None),
            SetPrivate { path, value } => (&mut private, path, Some(value)),
            DeletePrivate { path } => (&mut private, path, None),
            Calculate { path, expr, inputs } => {
                let plan = plans.compile(&expr).map_err(Error::Execution)?;
                let mut fields = json!({});
                for (key, p) in inputs {
                    fields[key] = blocks::read(tx, &before.state, &p)?;
                }
                let value = plan
                    .run_with_budget(&fields, &mut budget)
                    .map_err(Error::Execution)?;
                (&mut public, path, Some(value))
            }
            Query {
                path,
                graph,
                mut plan,
            } => {
                if !plan.is_object()
                    || plan.get("graph").is_some()
                    || plan.get("diagnostic").is_some()
                {
                    return Err(Error::Invalid("query plan"));
                }
                plan["graph"] = blocks::read(tx, &before.state, &graph)?;
                let value = crate::query(&plan).map_err(Error::Execution)?;
                if value["complete"] != true || value["truncated"] != false {
                    return Err(Error::Invalid("incomplete graph result"));
                }
                (&mut public, path, Some(value))
            }
        };
        if path.is_empty() {
            return Err(Error::Invalid("root edit"));
        }
        target.add(path, value)?;
    }
    let record = Node {
        parent: Some(turn.expected.head),
        step,
        state: public.update(tx, &before.state)?,
        private: private.update(tx, &before.private)?,
        summary: blocks::single(tx, &turn.summary)?,
    };
    let result = if turn.result.is_null() {
        json!({})
    } else {
        turn.result
    };
    finish(
        tx,
        catalog,
        &turn.branch,
        Some((&turn.request_id, &digest)),
        record,
        result,
        publish_turn,
    )
}

fn finish(
    tx: &mut dyn Records,
    catalog: &mut Catalog,
    branch: &str,
    request: Option<(&str, &str)>,
    record: Node,
    mut result: Value,
    publish_turn: bool,
) -> Result<Value> {
    let id = catalog.next;
    if !result.is_object() {
        return Err(Error::Invalid("result must be an object"));
    }
    result["node"] = id.into();
    result["step"] = record.step.into();
    result["branch"] = branch.into();
    result["revision"] = catalog
        .branch(tx, branch)?
        .ok_or(Error::Missing)?
        .revision
        .into();
    if publish_turn {
        catalog.insert(tx, id, record)?;
        catalog.next = increment(id)?;
        if let Some((request_id, digest)) = request {
            save_receipt(tx, request_id, digest, result.clone())?;
        }
        catalog.persist(tx)?;
    }
    Ok(json!({"replayed":false,"published":publish_turn,"result":result}))
}
