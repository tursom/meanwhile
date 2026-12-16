---
id: interaction.move
version: 1
variant: normal
audience: narrator
slots: [actor_id]
---
玩家确实要移动才记路线。先查地图复用场景 ID，逐段核对通道已打开；parent 不是通道，感知来源不是起点。顶层示例（替换途经和目的场景，不含起点）：
{"routes":{"{{actor_id}}": ["via_id","destination_id"]} }
先预演核对实际终点、姿态和锚点；不手写 world.location，也不重复请求移动动作。
