/// Apply on every BlobDB open, after enabling blob files and choosing min_blob_size.
/// This only relocates live records during compaction. It never expires CAS keys.
pub(super) fn configure_blob_gc(opts: &mut rocksdb::Options) {
    opts.set_enable_blob_gc(true);
    opts.set_blob_gc_age_cutoff(0.25);
    // Allow extra compaction when at least half of the eligible bytes are garbage.
    opts.set_blob_gc_force_threshold(0.5);
}
