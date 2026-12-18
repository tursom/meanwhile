# 标准与 RPG 蓝图验收

在仓库根目录运行。两个命令都从 `schema/blueprints/std.*.json` 读取标准文档，直接调用 Rust 编译器、内存存储和事务运行时。修改 `packs/{std,rpg}/*/blueprint.mw` 后，先按[开发说明](../../../README.md#开发与验证)执行 `python3 tools/codegen.py --write`，不要手改 JSON。第二条使用的目录可以完全不含 `packs/rpg/intimacy` 和 `packs/rpg/building`。

```sh
export CARGO_TARGET_DIR="$PWD/native/v2/target"
cargo test --locked --manifest-path tests/packs/rpg/Cargo.toml
cargo test --locked --manifest-path tests/packs/rpg/Cargo.toml --no-default-features
```

每个 `vectors.yaml` 用 `nodes`、`components`、`edges` 声明初始图，`steps` 依次执行动作、原子批次或查询。`@id` 指节点，`#id` 指边。`expect` 比较完整投影。`error` 同时校验修订和回执没有发布。`barrier` 指定挂起原因，`input` 校验任务输入，驱动核验原修订后以同一权限续算。`deliveries` 按顺序比较频道和完整载荷。单包测试只装载该包的 `requires` 闭包。

## 组合场景

- `old-town.yaml` 从 `content/saint_petersburg/package.yaml` 的默认起点取人物、随身物品、场景与前门。`std.narrative` 把 `std.spatial.Arrived` 转给物品包，把 `std.speech.Heard` 转给认知包。`Speak` 使用人物的当前位置，`Listener` 边只提供候选人。原有 `Say` 保留直接投射到相邻听者的用法。
- 无 `Mind` 的首次感知按 `passive` 计入。`SetMode` 需要 `author` 权限。`reactive` 写入确定性回执，`agentic` 在提交前挂起。收件箱保存发生点投递。需要可衰减的记忆时用 `Reserve` 指定下一次感知的空节点，`Summarize` 只在细节尚存时可用。`Decay` 通过 70 和 30 两个阈值清除原话和摘要。缺摘要时直接进入 `faded`。这些操作不清除历史版本或收件箱记录。
- `std.cognition` 声明 `memory` 和特权 `EpistemicBindingTable`。现有蓝图指令无法直接访问审计区。测试中的可信初始化端通过 `PutAudit` 写入包含两端代次的绑定，并验证主观节点、听觉载荷和屏障输入均未包含客观身份。绑定的创建和重新核验由可信宿主负责。
- `chime.yaml` 是双时钟验收用的故事蓝图。`chime-vectors.yaml` 使用 `content/chime/package.yaml` 的初值与桥接配置。桥只允许消息和延迟通过。接收端以投递 ID 为幂等键调用 `Arm`，按接收端的时钟安排提醒。测试覆盖撤权、重放、检查点和独立推进。

初始图由受信端用 `WorldStore` 装载。直接导入的物品调用 `RegisterPlacement` 发布索引。预留实体、桥接权限和私有作用域需要在装载时配置，运行期动作只修改现有实体。
