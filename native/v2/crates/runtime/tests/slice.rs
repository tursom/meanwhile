mod memory {
    type Backend = meanwhile_store::MemoryBackend;
    fn backend(p: &CompiledPackSet, b: Vec<BridgeSpec>) -> (Backend, Option<tempfile::TempDir>) {
        (Backend::new(p, b), None)
    }
    include!("slice/suite.rs");
}
macro_rules! disk_suite {
    ($scheme:ident) => {
        mod $scheme {
            type Backend = meanwhile_store::PersistentBackend;
            fn backend(
                p: &CompiledPackSet,
                b: Vec<BridgeSpec>,
            ) -> (Backend, Option<tempfile::TempDir>) {
                let dir = tempfile::tempdir().unwrap();
                let uri = format!("{}:{}/store", stringify!($scheme), dir.path().display());
                (Backend::open(&uri, p, b).unwrap(), Some(dir))
            }
            include!("slice/suite.rs");
        }
    };
}
disk_suite!(sqlite);
disk_suite!(blobdb);
