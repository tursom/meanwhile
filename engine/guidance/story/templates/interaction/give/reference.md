---
id: interaction.give
version: 1
variant: reference
audience: narrator
slots: [actor_id]
---
先区分问话与实际交接。{{actor_id}} 必须直接持有原物，双方在同一实际房间且有物品栏。远程观察不等于在场。核实后把 recipient_id、item_id 换成实际实例 ID，放入 actions：
{"id":"give1","type":"inventory.Give","roles":{"actor":"character:{{actor_id}}","recipient":"character:recipient_id","item":"item:item_id"},"params":{} }
先预演，核对 outcomes 中交出和取得的是同一件；别创建副本或再用 changes 重写背包。
