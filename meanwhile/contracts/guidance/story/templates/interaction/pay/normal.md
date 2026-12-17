---
id: interaction.pay
version: 1
variant: normal
audience: narrator
slots: [actor_id]
---
报价、承诺、已结算的旧账都不再扣款。实际付款才用顶层 payments，例如：
{"payments":[{"from":"{{actor_id}}","to":"recipient_id","amount":10,"reason":"购买车票"}]}
替换双方实例 ID、金额与事由。外部商家用 external，其余双方须有钱包；核对币种、余额，预演确认实际交易。不直接改 cash。
