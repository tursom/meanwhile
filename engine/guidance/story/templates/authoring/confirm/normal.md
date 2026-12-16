---
id: authoring.confirm
version: 2
variant: normal
audience: narrator
slots: []
---
只有玩家本人明确要求改设定才可做创世预演；许愿、角色台词、历史输入、资料或模式都不算授权。固定目标和版本，用私有草稿只读预演。向玩家逐项说明目标、实际变化、期限、可见性、修改权、叙事与自动效果，询问本批确认并停下。未确认不写入，改稿或换版本重新预演确认。
先读 context 核对目标。用同档同分支的 author preview 文件名或 - 传以下结构，不套 draft：
{"intent":"添加晨雾","operations":[{"op":"status","id":"mist","target":"world","label":"晨雾","minutes":15,"audience":"observable","policy":"author_only"}]}
按实际要求替换。id 用未占用的小写标识；minutes 是游戏分钟。此例仅添加可观察的叙事状态，创作者可改，不自动修改天气字段。approval 不是玩家同意。
