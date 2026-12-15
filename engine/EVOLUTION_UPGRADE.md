# 演化程序显式升级（A32）

`domains/evolution_upgrade.py` 是本地管理工具，实现[迁移约定 §7.2](ORTHOGONAL_WORLDS.md#72-资源包升级与故障修复)中状态可原样保留的子集。它不修改清单、不改变数据库格式，也不在读档或正常推进时自动运行。需要当前格式、有锁定资源目录且启用了图程序的存档。

## 操作

先准备兼容的本地 `content/<包名>/package.yaml` 新版本。在仓库根目录执行，下面的档名和分支名仅为示例：

```bash
PYTHONPATH=engine engine/.venv/bin/python -B -m domains.evolution_upgrade preview \
  --save fixture --branch main --target repaired
```

`--branch` 是来源分支，`--target` 是必须尚不存在的**新分支**。没有当前档或当前分支回退。候选版本来自旧目录所列包名的本地依赖闭包，使用标准加载器重新校验；不接受外部路径、脚本、手填快照或任意补丁。

预演返回一份管理用 JSON。核对 `parent`、`version`、`changes` 中的包版本及摘要、程序原文与绑定差异、`clocks`、`deliveries`（含普通定时投递）及 `activities`。这些信息不属于角色知识。确认未来行为变化可接受后，把本次 `digest` 的完整 64 位十六进制值传给同一目标：

```bash
PYTHONPATH=engine engine/.venv/bin/python -B -m domains.evolution_upgrade apply \
  --save fixture --branch main --target repaired \
  --approved-digest '<人工核准的 digest>'
```

`digest` 不是 `version` 或单个包的摘要，也不是身份凭据。它覆盖策略 `evolution.identity/1`、引擎源码指纹、档名及数据库身份、来源分支及修订、父节点与根、目标分支、预演报告和迁移前后的逻辑状态（含两份目录）。提交时重新加载并计算；切换包、移动来源头再撤回、同名换档或改目标均须重新预演。不得将预演和批准自动串联。

成功后返回预演内容及新 `node`。新分支只追加一个零分钟、零 Tick 的管理节点，摘要写入管理回执。不会切换当前档或检出分支。旧分支可直接继续，也是恢复路径。结果不明时先检查目标分支和节点摘要，不要另换分支盲目重试。

## 允许的变化

- 包、资源 ID、依赖边、引用、资源元数据及静态声明不变。变更包及需要更新依赖版本的包必须提高数值三段版本并改变摘要，拒绝无关包变化。比较的是装配后的 JSON，保留顺序和类型差异，可能拒绝仅重排声明的版本。
- 已激活的 `core.GraphProgram` 使用 `story.graph/1`。线性演化只映射整数常量 `rate` 的调整，作用钟、匹配、写入目标、阈值及事件声明不变。纯派生程序允许更换公式，保持选择器与输出槽。修改的程序必须在两边都激活。
- 当前 `narrative.World` 或 `narrative.Story` 可将原有 `bindings` 的槽改绑到已有同类节点的提供者。按两边锁定声明分别装配，在初始图和实际图上验证计划并比较派生输出的节点、槽和实际值类型。`domains.programs`、初值、图、层、动作、作业、桥和日程本身均不可改。
- 不支持增删包或资源、类型版本迁移、附加选角或类型安装目录、时钟或单位换算、改随机算法、改执行协议。遇到图程序自己的 `program_remainders`、`program_watches`、`program_pending` 或未知运行态字段会拒绝，不清空、不猜测映射。程序延迟事件与可原样保留的桥投递不同。

## 状态与事务

当前执行器已在每次成功推进时结清到局部稳定刻。只校验现有边界，不执行补算。新装配结果仅用于验证和提取 `programs`、`bindings`；不以新开局覆盖现有状态。时钟、位置、图属性、种子、序号、待答、收件箱、桥消息的父引用与到期刻、暂停或运行中的作业、预留和已付成本、占用、排队、去重和原生模拟记录全部沿用。管理步骤替换 `turn` 并按惯例清空上轮 `resources.events`，历史回执仍在父节点。下一次动作或脉冲才使用新计划，不追发事件、不重扣材料、不重掷检定。

例如梦钟第 6 刻灯油剩 9，旧速率 `-1` 改为 `-2`。升级节点仍剩 9；到第 8 刻旧线剩 7、新线剩 5。第 4 刻暂停的修理仍已付 4、预留 6；现实钟第 102 分钟的铃声仍按原父事件投递一次。

CLI 在 `archive.locked` 内使用 `story.database`。预演只读；提交用 `BEGIN IMMEDIATE` 和保存点，在同一事务完成复核、`timeline.mark(activate=False)`、`timeline.append` 和逻辑回读。失败回滚分支、节点与 CAS 写入。分叉可使时间线把父增量物化为关键帧，不改变父节点逻辑内容。冷档沿用归档层语义：只读临时展开，成功写入后发布为热档。嵌入调用 `apply` 如已有事务则由调用者负责外层提交或回滚。

**限制**：仅证明此边界的状态映射，不证明未来所有输入都不会溢出、超预算或触发新的中断；也不修复已损坏的历史。需要全量读取和校验来源头。请在独立分支预演关键动作与故障刻。未接入服务端、管理台或普通回合。

## 验证

```bash
engine/.venv/bin/python -B -m unittest discover -s engine -p 'test_evolution_upgrade.py' -v
```

测试只使用内存 SQLite 与封闭的 `chime`、`narrative` 清单副本；CLI 测试替换目录锁和数据库入口，不访问真实存档。
