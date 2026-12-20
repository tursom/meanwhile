mod memory {
    type Backend = meanwhile_store::MemoryBackend;
    fn backend(p: &CompiledPackSet, b: Vec<BridgeSpec>) -> (Backend, Option<tempfile::TempDir>) {
        (Backend::new(p, b), None)
    }
    fn reopen(c: Case) -> Case {
        c
    }
    include!("slice/suite.rs");
    mod withdrawal {
        include!("slice/withdrawal.rs");
    }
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
            fn reopen(mut c: Case) -> Case {
                let dir = c._dir.as_ref().unwrap();
                let uri = format!("{}:{}/store", stringify!($scheme), dir.path().display());
                let bridges = c.snapshot().bridges().to_vec();
                drop(c.store);
                c.store = Backend::open(&uri, &c.packs, bridges).unwrap();
                c
            }
            include!("slice/suite.rs");
        }
    };
}
disk_suite!(sqlite);
disk_suite!(blobdb);
