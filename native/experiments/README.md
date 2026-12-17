# Journal and recall experiments

Run `cargo test --locked --manifest-path native/experiments/Cargo.toml` from the repository root with `patch` on `PATH`. This independent crate exercises the v1 SQLite and memory backends. Neither production workspace builds it.

The trials need private fields and checkpoints inside a transaction. `build.rs` copies the v1 source and the experimental modules into Cargo's `OUT_DIR`, then applies `hooks.patch` there with zero fuzz. A failed hunk indicates that a checkpoint needs review against the current v1 implementation. The two JSON fixtures in `native/src/journal/layers/` are also consumed by the Python precision tests.

For the optional cross-language tests, prepare `engine/.venv` and run `cargo test --locked --manifest-path native/experiments/Cargo.toml -- --ignored --skip measure_crowd`. The remaining ignored test is a Linux release-mode benchmark.
