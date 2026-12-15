# v14 演化域

入口为 `narrative.World` 或 `narrative.Story` 中的一份 `domains`。新档锁定配置；没有装配域的旧故事继续按原有分钟语义运行。独立域使用自己的图与时钟；原生人物只提供身份，不能从另一形态读取身体、背包和记忆。

## 走通隔岸钟声

在管理台用故事短名 `chime` 新开测试档。以下 JSON 每行都是**一个**回合示例，分别用当前版本预演、确认、提交。不能把一批请求共用一个版本。样例从现实第 0 分钟开始。

```jsonl
{"input":"等一百分钟","narration":"屋里渐渐暗了。","minutes":100}
{"input":"入睡","narration":"梦里是车站。","advance":{"event_only":true},"actions":[{"id":"sleep","type":"chime.Sleep","roles":{"actor":"node:body"}}]}
{"input":"走到钟楼","narration":"台阶尽头是一口铜铃。","advance":{"clock":"chime.Dream","ticks":5},"actions":[{"id":"walk","type":"chime.Walk","roles":{"actor":"node:sleeper"},"params":{"to":"node:tower"}}]}
{"input":"拉响铃","narration":"铃声穿过站台。","advance":{"clock":"chime.Dream","ticks":1},"actions":[{"id":"ring","type":"chime.Ring","roles":{"actor":"node:sleeper"}}]}
{"input":"继续等","narration":"潮水上涨。","advance":{"clock":"chime.Dream","ticks":20}}
{"input":"醒来","narration":"睁开眼。","advance":{"event_only":true},"actions":[{"id":"wake","type":"chime.Wake","roles":{"actor":"node:sleeper"}}]}
{"input":"等十分钟","narration":"房间里很安静。","minutes":10}
{"input":"听听","narration":"只有一阵沙沙声。","advance":{"event_only":true},"actions":[{"id":"listen","type":"chime.Listen","roles":{"actor":"node:body"}}]}
{"input":"再等一分钟","narration":"有人敲门。","minutes":1}
```

梦钟在 8 被潮水打断，现实钟在 102 被收音机打断。两次都只回应 `pending[0].choices`，切换单独提交。103 的敲门没有提前执行。时钟无关的形态可选 `space: abstract` 不指定钟，仅接收即时动作。玩家观察信息见 `scene`、`context` 和 `panel`，全量快照及调试回执是后台资料。

## 包作者

- 参考[样例清单](../content/chime/package.yaml)。`graph.nodes` 必须声明 `layer`。关系端点必须在同层。`graph` 空间按 `movement` 和启用的边检查单段移动；`native` 仍用原生场景通道。`facets` 的 `actor` 指向已出场人物，普通动作的 `roles.actor` 则指向活动形态，如 `node:sleeper`。
- `domains.programs` 显式列出启用的 `core.GraphProgram`；世界或故事的 `bindings` 把每个派生槽绑定到一个提供者。见[图计算协议](EVOLUTION_PROGRAM.md)。动作可声明 `guard: {node: bell, field: matter.effectiveMass, maximum: 4}`。`at` 限定前置位置，`duration` 是最低耗时，`emit` 发出受管事件，`switch` 只能切换同一身份。程序决策通过 `core.Acknowledge` 确认。
- `schedule` 与 `bridges` 的 `to` 是接收形态；决策须显式列出该形态可用的即时动作。桥只传枚举与固定消息，按接收钟延迟，收件箱保留最近 64 条，完整结果保存在所属历史节点。持续动作、抽签和争用见[任务协议](EVOLUTION_JOBS.md)。
- 选用 `advance` 的回合使用新请求的 `actions`，不接受旧的手工编辑入口。`turn.evolution_report` 由引擎生成；输入中的 `id` 在单次请求内唯一，持续任务的意图 ID 跨请求也要保持唯一。

## 范围

目前独立域图是显式、有限的授权子图，物理字段和普通图分开存放。域图按完整快照校验；常量线性演化可精确快进，有观察依赖时按参考语义执行。未提供任意图结构的自动分区、跨层搬运或连续场求解。新协议保守拒绝原生模拟的追溯改写，仅允许无投影历史 `note`；未装配域的旧故事保留原语义。当前故障恢复方式是缩短请求重新预演或另行分叉，不自动跳过失败规则。

格式迁移、备份和验证见[时间线](TIMELINE.md)。独立分支试换公式、速率或绑定见[演化程序升级](EVOLUTION_UPGRADE.md)。本地测试：`PYTHONPATH=engine engine/.venv/bin/python -B -m unittest discover -s engine -p 'test_evolution*.py'`。
