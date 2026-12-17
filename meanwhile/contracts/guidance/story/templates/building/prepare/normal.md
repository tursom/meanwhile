---
id: building.prepare
version: 1
variant: normal
audience: narrator
slots: []
---
若要用场景背景里的设备加工，先预演普通回合，不要先套 ticket。结构示例（按现场替换）：
{"input":"玩家原文","narration":"本轮正文","minutes":2,"actions":[{"id":"make","type":"building.Prepare","roles":{"actor":"character:actor_id","ingredient":"item:material_id"},"params":{"detail":"detail_key","item":"new_device","recipe":"recipe_id","product":"new_product"} }]}
actor_id 是行动者实例，material_id 是已有材料。detail 对应现场 details 键，recipe 选已装配配方，item 和 product 用两个未占用的裸 ID。设备已是物品时改用 building.Process，在 roles 加 device:"item:设备ID"，移除 detail 和 item。先查 outcomes 是否真的产出，勿重复扣料或创建产物。
