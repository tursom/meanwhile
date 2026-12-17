# Meanwhile Rust 内核

生产工作区为 [v2/Cargo.toml](v2/Cargo.toml)。在仓库根目录执行以下命令。

```sh
cargo test --locked --workspace --manifest-path native/v2/Cargo.toml
maturin develop --locked -m native/v2/crates/py/Cargo.toml
python -m pytest -q native/v2/crates/py/tests
```

`meanwhile_v2` 是唯一生产扩展。[Python 绑定](v2/crates/py/README.md)提供六个 MsgPack 入口。[磁盘基准](v2/crates/store/examples/README.md)覆盖 SQLite 和 BlobDB，回归用例见 [RPG](../tests/packs/rpg/README.md) 与 [KM](../tests/packs/km/tests/s5.rs)。

`benchmarks/`、`lsm-results.jsonl` 和 `experiments/` 保留早期版本的测量结果和研究材料。旧版扩展、存储格式和测试驱动已经退役，复现历史基线须使用对应提交的完整源码并隔离数据目录。
