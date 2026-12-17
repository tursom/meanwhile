---
id: building.source_match
version: 1
variant: normal
audience: narrator
slots: [sources]
---
共 {{sources}} 项来源待核对。先看 building.requests[0].projection：现场背景是否就是本次操作对象？逐项匹配才将该项 reply（action_id、source_matches:true）按 task_id 放进 building/1 外层 replies；不符则改动作或放弃。保留 draft 和答复，同版复验，取最终 building.ticket。
