use meanwhile_model::KernelError;
use meanwhile_store::{ManageCommand, PersistentBackend};

#[derive(Clone)]
struct Backend {
    db: PersistentBackend,
    uri: String,
    packs: Arc<CompiledPackSet>,
    bridges: Vec<BridgeSpec>,
    dir: Arc<tempfile::TempDir>,
}
impl Backend {
    fn new(packs: &CompiledPackSet, bridges: Vec<BridgeSpec>) -> Self {
        let dir = Arc::new(tempfile::tempdir().unwrap());
        let uri = format!("{SCHEME}:{}/store", dir.path().display());
        Self {
            db: PersistentBackend::open(&uri, packs, bridges.clone()).unwrap(),
            uri,
            packs: Arc::new(packs.clone()),
            bridges,
            dir,
        }
    }
    fn copy_uri(&self, name: &str) -> String {
        format!(
            "{SCHEME}:{}/{}",
            self.dir.path().display(),
            name.strip_prefix("memory:").unwrap()
        )
    }
    fn open_copy(&self, name: &str) -> Result<Self, KernelError> {
        Ok(Self {
            db: PersistentBackend::open(&self.copy_uri(name), &CompiledPackSet::default(), vec![])?,
            uri: self.copy_uri(name),
            packs: self.packs.clone(),
            bridges: self.bridges.clone(),
            dir: self.dir.clone(),
        })
    }
    fn block_count(&self) -> usize {
        self.db.block_count().unwrap()
    }
    fn read_outbox(&self, start: u64, limit: u32) -> Result<Vec<OutboxEntry>, KernelError> {
        self.db.read_outbox(start, limit)
    }
    fn outbox(&self) -> Vec<OutboxEntry> {
        self.read_outbox(0, u32::MAX).unwrap()
    }
}
impl WorldStore for Backend {
    fn open_snapshot(
        &self,
        b: &str,
        r: Option<Revision>,
    ) -> Result<Box<dyn Snapshot>, KernelError> {
        // Exercise deserialization rather than accidentally reading the writer's cache.
        PersistentBackend::open(&self.uri, &self.packs, self.bridges.clone())?.open_snapshot(b, r)
    }
    fn get_receipt(&self, id: &str) -> Result<Option<Receipt>, KernelError> {
        self.db.get_receipt(id)
    }
    fn commit(
        &self,
        b: &str,
        r: Revision,
        c: ScopedChangeSet,
        q: Receipt,
    ) -> Result<Revision, KernelError> {
        self.db.commit(b, r, c, q)
    }
    fn manage(&self, mut cmd: ManageCommand) -> Result<Value, KernelError> {
        if let Copy { target_uri, .. } = &mut cmd {
            *target_uri = self.copy_uri(target_uri);
        }
        self.db.manage(cmd)
    }
}
