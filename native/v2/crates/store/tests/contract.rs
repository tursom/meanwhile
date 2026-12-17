#![forbid(unsafe_code)]

mod memory {
    type Backend = meanwhile_store::MemoryBackend;
    include!("contract/suite.rs");
}
#[cfg(feature = "sqlite")]
mod sqlite {
    const SCHEME: &str = "sqlite";
    include!("contract/disk.rs");
    include!("contract/suite.rs");
}
#[cfg(feature = "blobdb")]
mod blobdb {
    const SCHEME: &str = "blobdb";
    include!("contract/disk.rs");
    include!("contract/suite.rs");
}
