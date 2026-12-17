---
id: cognition.speech
version: 1
variant: normal
audience: narrator
slots: []
---
共同语言的实际台词放在 actions：
{"id":"say1","type":"speech.Say","roles":{"actor":"character:实例ID","room":"scene:现场ID"},"params":{"words":"原话"} }
明确对同室者说话可加 roles.addressee（character:对方ID），不保证听见。正文数组引用 {"type":"narrative.Utterance","action":"say1"}；同场看清听清时按策略署名，严格主观称呼用 subjective:true，隐名用 anonymous:true。署名不赋予姓名知识。按动作顺序自动记录各自听见的内容，别用 Dialogue 或 graph.events 重记。普通正文、Dialogue 和指导不产生发言经历。
