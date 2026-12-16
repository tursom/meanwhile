---
id: simulation.facet
version: 1
variant: normal
audience: narrator
slots: []
---
形态动作放入 actions，roles.actor 为 node: 加当前 facet ID；移动时 params.to 只选 exits 中的引用。切换必须单独行动，用 advance:{"event_only":true}。有待决项只回应首项 choices。
