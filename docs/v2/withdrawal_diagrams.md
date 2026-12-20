# 元游猫 · 提现与审核打款｜两种读法

来源：[withdrawal.mw](examples/withdrawal.mw) · [业务规格与验收表](meanwhile_withdrawal.md)。这是根据动作、守卫、查询和事件整理的图解，不是 `mwc` 的自动导出结果。流程图展示所有主路径；时序图选一笔经历失败和重选的申请，说明各次提交发生在什么时候。

## 1. 流程图｜何时冻结、退回、结清？

开关和账期独立生效。钱包已有余额时，不必等待下一次结算。图中橙色表示仍在处理，红色表示拒绝或需要干预，绿色表示已完成。虚线表示读取配置、余额或等待外部结果。

```mermaid
flowchart TB
    subgraph PRE[01 · 规则与可提余额]
        direction TB
        ConfigureWithdrawals["配置开关<br/>平台及商家 · C / B 端分开"]
        SetSettlementPeriod["配置账期<br/>模块优先，未配置则用平台"]
        SetSettlementPeriod --> RecordSale["登记收益 · 保存到期时间"]
        RecordSale --> SettleSale["到期收益 → 结算收益<br/>仅已到期且未入账的收益"]
        SettleSale --> Wallet["钱包 · 增加可提余额"]
    end
    subgraph APPLY[02 · 申请与冻结]
        direction TB
        Open["申请人打开钱包或商家中心"] --> withdrawalsEnabled{"本端两个开关<br/>都开启？"}
        withdrawalsEnabled -->|否| Hide([隐藏提现入口])
        withdrawalsEnabled -->|是| SubmitWithdrawal["提交提现 · 收款账号、姓名、申请额"]
        SubmitWithdrawal --> Check{"户主、开关、实名、余额<br/>金额 ¥2 至 ¥10,000<br/>计费口径均合格？"}
        Check -->|否| Block([拒绝提交 · 不建单、不冻结])
        Check -->|是| Freeze["核算手续费 1%，最低 ¥1<br/>保存实付额，建单并冻结全部申请额"]
        Freeze --> pending["待审核 · 用户看到审核中"]
    end
    ConfigureWithdrawals -.-> withdrawalsEnabled
    Wallet -.-> Check
    subgraph REVIEW[03 · 审核与付款]
        direction TB
        ReviewPool["运营查看审核池，可核验出售记录<br/>操作时校验商家审核权限"] --> Decision{审核决定}
        Decision -->|驳回| RejectWithdrawal([已驳回 · 全额解冻<br/>用户看到审核未通过])
        Decision -->|通过| Pick{"选支付宝或微信<br/>选择打款方式"}
        Pick -->|自动| StartPayout["自动打款 · 新建尝试，轮次加一<br/>打款中 · 用户仍看到审核中"]
        StartPayout -.-> Result{"当前尝试的<br/>可信通道结果？"}
        Result -->|无有效结果| Wait["保持打款中<br/>等待核实，不改手动"]
        Wait -.-> Result
        Result -->|明确失败| RecordPayoutFailure["打款失败 · 保留冻结<br/>仅通知运营，用户仍看到审核中"]
        RecordPayoutFailure -->|重选方式，不再冻结| Pick
        Result -->|成功且有流水号| RecordPayoutSuccess["代付成功 · 记录通道依据"]
        Pick -->|手动| Manual{"线下已付<br/>填写了流水号？"}
        Manual -->|否| Confirm{"二次确认<br/>已打款成功？"}
        Confirm -->|否，不发命令| Manual
        Confirm -->|是| RecordSecondConfirmation["记录二次确认<br/>绑定单、操作人、渠道、轮次和凭据号"]
        RecordSecondConfirmation --> ConfirmOfflinePayment["确认线下已付 · 不再代付"]
        Manual -->|是| ConfirmOfflinePayment
    end
    pending --> ReviewPool
    subgraph CLOSE[04 · 同一事务结清]
        direction TB
        PaymentConfirmed["付款已确认 · 检查无旧凭证且本单冻结足额"] --> Clear["扣减钱包冻结额，本单冻结清零<br/>保存凭证，有号才记转账流水"]
        Clear --> paid([已打款 · 生成通知申请人的投递记录])
    end
    RecordPayoutSuccess --> PaymentConfirmed
    ConfirmOfflinePayment --> PaymentConfirmed
    classDef inProgress fill:#fff3db,stroke:#b36a00,color:#793d00
    classDef stop fill:#ffeded,stroke:#c54141,color:#852329
    classDef done fill:#dcf7ed,stroke:#148267,color:#075641
    classDef neutral fill:#f0f3f7,stroke:#8996a7,color:#394b61
    class pending,StartPayout,Wait inProgress
    class RecordPayoutFailure,Block stop
    class Wallet,paid,RejectWithdrawal done
    class Hide neutral
```

**提交被拦截时还没有提现单；自动失败时已有单且钱仍冻结。** 只有待审核的单能走「驳回」。无效或过期回执被拒绝，不改变当前单据；图中「等待核实」不是新状态。任一结清检查失败，当前成功动作的状态、凭证、结清和通知全部回滚，不回滚已经发生的外部转账。

## 2. 时序图｜自动失败后，如何改为手动？

例：可提 ¥300，申请 ¥100，无其他收支。合成夹具选「手续费从申请额扣」，所以手续费 ¥1、实付 ¥99。图中金额是元，源码中用分。运营在明确失败后核实已线下转账，选择无流水号确认。

```mermaid
sequenceDiagram
    autonumber
    participant U as 申请人 C / B 端
    participant O as 运营后台
    participant M as MW 业务与账务
    participant H as 可信宿主 / 适配器
    participant P as 支付通道

    U->>M: 提现入口（账户）
    M-->>U: 显示入口，可提 ¥300
    U->>M: 提交提现（¥100、账号、姓名）
    rect rgb(233, 242, 255)
        M->>M: 复核户主、开关、金额、实名、余额和计费口径
        M->>M: 保存申请与收款资料，冻结 ¥100，提交待审核单
    end
    M-->>U: 申请结果页：审核中，手续费 ¥1，实付 ¥99
    Note over U,M: 可提 ¥200，本单冻结 ¥100

    O->>M: 审核池（待审核） / 核验出售
    M-->>O: 返回有权核验的单据与出售记录
    O->>M: 自动打款（支付宝，尝试 A）
    M->>M: 提交尝试 A，轮次 1，状态打款中
    H->>M: 查询待处理尝试
    M-->>H: 尝试 A，支付宝，¥99
    H->>P: 使用尝试 A 幂等请求代付
    P-->>H: 明确失败（非超时）
    H->>M: 验真后提交代付明确失败（单、A、渠道、金额、原因）
    M->>M: 匹配回执，关闭 A，记录原因，提交打款失败
    M-->>O: 投递记录：通知运营重新处理
    U->>M: 再查申请结果页
    M-->>U: 仍为审核中
    Note over U,M: 不解冻、不重复收费，不给申请人推送失败

    Note over O,H: 运营核实已线下付款，改用微信登记，不再请求通道代付
    O->>H: 无流水号，二次确认选「是」
    H->>M: 验证挑战后记录二次确认（操作人、单、微信、轮次 1、凭据号）
    M-->>H: 确认凭据已提交，尚未结清
    H-->>O: 返回本次凭据号
    O->>M: 确认线下已付（微信、空流水号、凭据号）
    rect rgb(225, 247, 239)
        M->>M: 校验岗位、状态和凭据，登记人工操作，暂写已打款
        M->>M: 发出付款已确认，核对无旧凭证且冻结 ¥100
        M->>M: 消耗冻结款，保存无号凭证，跳过转账流水
        M->>M: 写入通知申请人记录，以上变更一起提交
    end
    M-->>U: 投递记录：已打款
    U->>M: 查询申请结果页
    M-->>U: 已打款，实付 ¥99
    Note over U,M: 可提 ¥200，本单冻结 ¥0，结清一次
```

**读图边界。** 「MW 业务与账务」代表同一运行时，不假设独立的钱包微服务。图中对 MW 的调用表示经宿主授权后的业务入口。身份绑定、弹窗、外部转账、回执验真与实际消息送达不由 `.mw` 执行。`deliver` 只说明写入了投递记录。每个动作单独提交，等待通道、确认和后续查询期间都不保持上一次事务。

| 要核对的业务行为 | MW 入口 | 对应源码 |
| --- | --- | --- |
| 平台与商家开关、模块账期、收益结算 | `ConfigureWithdrawals`、`SetSettlementPeriod`、`RecordSale`、`DueSales`、`SettleSale` | [配置与入账](examples/withdrawal.mw#L72-L135) |
| 提现入口、前置拦截、费率、建单冻结、用户文案 | `WithdrawalEntry`、`SubmitWithdrawal`、`WithdrawalResult` | [入口](examples/withdrawal.mw#L95-L110) · [提交与展示](examples/withdrawal.mw#L137-L190) |
| 审核范围、核验出售、驳回全退 | `ReviewPool`、`ReviewSales`、`RejectWithdrawal` | [审核动作](examples/withdrawal.mw#L192-L231) |
| 新尝试、当前回执校验、失败和成功 | `StartPayout`、`PendingAttempts`、`RecordPayoutFailure`、`RecordPayoutSuccess` | [自动代付](examples/withdrawal.mw#L233-L285) |
| 两次提交与无流水号凭据 | `RecordSecondConfirmation`、`ConfirmOfflinePayment` | [手动登记](examples/withdrawal.mw#L287-L313) |
| 付款事件触发的三个事务内反应 | `on PaymentConfirmed` | [共同结清](examples/withdrawal.mw#L315-L331) |
