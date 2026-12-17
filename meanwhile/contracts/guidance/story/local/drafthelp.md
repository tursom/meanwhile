---
id: local.drafthelp
version: 1
variant: normal
audience: narrator
slots: []
---
先 look 核对现场。以下均为 client/story draft 的子命令，沿用同一档与分支：
new --stdin  从标准输入读玩家整条原文，或 new 后用 input --stdin
text --stdin  写纯正文；time 分钟  设用时；action  查本线动作
show / status  查内容 / 进度；preview  只读预演；reply  仅答预演问题
submit --revision 修订号  核对效果后提交一次；recover  只读核验；discard  放弃
每档每分支仅一个活跃草稿。原文和正文不用 JSON 或命令行参数。
