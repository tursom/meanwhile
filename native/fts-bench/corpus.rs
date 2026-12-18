// One target, a close distractor, and two known-item queries per case.
#[rustfmt::skip]
const CASES: &[(&str, &str, [&str; 2])] = &[
    ("退款期限调整后，历史订单仍按付款时间分组。", "订单退款期限调整后新单按创建时间分组。", ["历史订单退款期限", "老单按付款时间"]),
    ("跨午夜结算出现重复扣款，修复时按支付流水去重。", "午夜结算出现重复通知，已按通知编号去重。", ["跨午夜重复扣款", "夜里扣了两次钱"]),
    ("实名认证服务降级时禁止修改收货地址。", "实名认证接口降级时禁止修改登录密码。", ["实名降级 地址", "修改收货地址"]),
    ("南京市长江大桥巡检任务已派发给北岸维护组。", "南京市长参加大桥南岸巡检工作会议。", ["长江大桥巡检", "北岸维护"]),
    ("中华人民共和国知识产权局公布了蓝鲸专利摘要。", "共和国历史研究中心公布了蓝鲸观察报告。", ["共和国 知识产权", "产权局专利"]),
    ("晴岚渡口守夜人陆闻舟保管着银色钥匙。", "晴岚港的守夜人陆闻川丢了银色钥匙。", ["陆闻舟", "晴岚渡"]),
    ("雾栖城的顾清砚曾在冬至夜交付密信。", "雾栖城的顾清妍在冬至夜收到密信。", ["顾清砚", "清砚密信"]),
    ("星垣回溯仪依靠冷却晶核校准，故障后无法启动。", "星垣观测仪依靠光学校准，回溯记录丢失。", ["星垣回溯仪", "回溯仪校准"]),
    ("八号仓库存放的是钨，移交人是苏越。", "八号仓库存放的是铜，移交人是苏月。", ["钨", "苏越"]),
    ("知识图谱的反向邻接索引由图存储维护。", "知识库全文索引不提供反向关系。", ["图谱反向邻接", "反向邻接索引"]),
    ("蓝图锁升级后重建受影响的全文索引。", "蓝图升级后保留所有历史锁记录。", ["蓝图锁升级", "重建全文索引"]),
    ("撤销分支合并后恢复旧快照，禁止重复发送通知。", "合并分支后生成新快照并发送通知。", ["撤销合并旧快照", "回滚后不要再推送"]),
    ("BUG-1234 退款接口幂等键冲突，复现需要并发请求。", "BUG-12340 退款接口并发请求超时。", ["bug-1234", "1234 幂等"]),
    ("POST /api/v2/orders/refund 校验退款金额。", "POST /api/v2/refund/orders 校验订单状态。", ["/api/v2/orders/refund", "refund 金额"]),
    ("OrderService 的 refund_days 配置改为七天。", "OrderService 的 days_refund 用于兼容旧配置。", ["refund_days", "orderservice 七天"]),
    ("更新 OpenProjectWebhook 的签名验证逻辑。", "更新 OpenProjectClient 的调用逻辑。", ["OpenProjectWebhook", "Webhook 签名"]),
    ("多租户权限变更后清除本地分区缓存。", "多租户权限变更后清除远程会话。", ["租户变更 本地缓存", "多租户分区"]),
    ("数据库连接池耗尽触发订单写入失败告警。", "数据库磁盘耗尽触发订单读取失败告警。", ["连接池耗尽", "连接写入失败"]),
    ("发票红冲审批需财务主管签字。", "发票开具审批需业务主管签字。", ["红冲审批", "财务主管发票"]),
    ("上海自来水公司排查管网泄漏事故。", "上海市供水公司排查管网压力异常。", ["自来水公司", "漏水 上海"]),
];

pub fn build(n: usize) -> (Vec<String>, Vec<(&'static str, usize)>) {
    assert!(n >= CASES.len() * 2);
    let mut docs = background(n - CASES.len() * 2).collect::<Vec<_>>();
    let mut queries = vec![];
    for &(target, distractor, pair) in CASES {
        docs.push(distractor.to_owned());
        queries.extend(pair.map(|q| (q, docs.len())));
        docs.push(target.to_owned());
    }
    (docs, queries)
}

pub fn background(n: usize) -> impl Iterator<Item = String> {
    let mut seed = 12345_u64;
    let mut pick = move |words: &[&'static str]| {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        words[(seed >> 32) as usize % words.len()]
    };
    (0..n).map(move |i| {
        let area = pick(&[
            "订单",
            "退款",
            "结算",
            "发票",
            "知识图谱",
            "分支",
            "蓝图",
            "权限",
            "缓存",
            "数据库",
            "仓库",
            "支付",
        ]);
        let issue = pick(&[
            "延迟",
            "重复",
            "降级",
            "冲突",
            "变更",
            "超时",
            "校验失败",
            "调整",
            "升级",
            "回滚",
        ]);
        let action = pick(&[
            "恢复快照",
            "修改配置",
            "重建索引",
            "发送通知",
            "核对金额",
            "更新接口",
            "确认权限",
            "排查告警",
        ]);
        let owner = pick(&[
            "陆闻川",
            "苏月",
            "顾清妍",
            "北岸组",
            "财务主管",
            "上海组",
            "苏明",
            "小林",
        ]);
        format!(
            "BUG-{} {area}服务{issue}，由{owner}负责{action}。详见第{}次发布复盘。",
            i + 20000,
            i % 739
        )
    })
}
