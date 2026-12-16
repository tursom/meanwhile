//! Stateless operations on the turn's clock, wallet and timer projections.
//! Only the caller owns the working snapshot and executes domain callbacks.

use serde_json::{json, Value};

mod queue;
#[cfg(test)]
mod tests;

pub fn run(input: &Value) -> Result<Value, String> {
    match input["op"].as_str() {
        Some("tick") => tick(input),
        Some("payment") => payment(input),
        Some("dispatch") => queue::dispatch(input),
        Some("validate") => queue::validate(input),
        Some("deadlines") => queue::deadlines(input),
        _ => Err("未知世界时间操作".into()),
    }
}

const DAY: u64 = 1440;
const WEEK: [&str; 7] = ["一", "二", "三", "四", "五", "六", "日"];

fn add(start: u64, delta: u64) -> Result<u64, String> {
    start
        .checked_add(delta)
        .ok_or_else(|| "时间超出范围".into())
}

fn tick(input: &Value) -> Result<Value, String> {
    let minutes = input["minutes"].as_u64().ok_or("minutes 应为非负整数")?;
    let now = input["elapsed_minutes"].as_u64().ok_or("无效累计分钟")?;
    let day = input["day"].as_u64().ok_or("无效天数")?;
    // ISO parsing belongs to the host. An unknown clock still has an elapsed-day phase.
    let clock = &input["clock"];
    let start = if clock.is_null() {
        now % DAY
    } else {
        let hour = clock[0].as_u64().filter(|&h| h < 24).ok_or("无效小时")?;
        let minute = clock[1].as_u64().filter(|&m| m < 60).ok_or("无效分钟")?;
        hour * 60 + minute
    };
    let phase = start + minutes % DAY;
    let days = minutes / DAY + phase / DAY;
    let mut patch = json!({"elapsed_minutes": add(now, minutes)?, "day": add(day, days)?});
    if !clock.is_null() {
        patch["clock"] = format!("{:02}:{:02}", phase % DAY / 60, phase % 60).into();
    }
    if days != 0 {
        patch["occasion"] = Value::Null;
        if let Some(name) = input["weekday"].as_str().filter(|s| !s.is_empty()) {
            let i = WEEK
                .iter()
                .position(|&s| s == name)
                .ok_or("substring not found")?;
            patch["weekday"] = WEEK[(i + (days % 7) as usize) % 7].into();
        }
    }
    Ok(patch)
}

const PARTIES: &str = "收支双方无效";
const FIELDS: &str = "支付字段无效";
const AMOUNT: &str = "支付需要正整数金额和收支事由";
const RANGE: &str = "存量或转移量必须是范围内的整数";

fn wallet<'a>(wallets: &'a Value, owner: &str) -> Result<Option<&'a Value>, String> {
    if owner == "external" {
        return Ok(None);
    }
    let id = owner.strip_prefix("character:").ok_or(PARTIES)?;
    let person = wallets.get(id).ok_or(PARTIES)?;
    Ok(Some(
        person.get("cash").ok_or("收支双方需要 economy.Wallet")?,
    ))
}

// Ordered by magnitude even for out-of-range positive Python integers. The
// projection never forwards user strings as amounts or wallet balances.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum Money<'a> {
    Small(u64),
    Wide(usize, &'a str),
}

fn money(value: &Value) -> Option<Money<'_>> {
    if let Some(n) = value.as_u64() {
        return Some(Money::Small(n));
    }
    let digits = value.as_str()?.strip_prefix("0x")?;
    (digits.len() > 16 && digits.bytes().all(|b| b.is_ascii_hexdigit()))
        .then_some(Money::Wide(digits.len(), digits))
}

fn payment(input: &Value) -> Result<Value, String> {
    let roles = input["roles"].as_object().ok_or(FIELDS)?;
    let params = input["params"].as_object().ok_or(FIELDS)?;
    if roles.len() != 2 || params.len() != 2 {
        return Err(FIELDS.into());
    }
    let payer = roles.get("actor").ok_or(FIELDS)?;
    let payee = roles.get("recipient").ok_or(FIELDS)?;
    let amount = params.get("amount").ok_or(FIELDS)?;
    let reason = params.get("reason").ok_or(FIELDS)?;
    if payer == payee {
        return Err(PARTIES.into());
    }
    let amount = money(amount)
        .filter(|n| *n != Money::Small(0))
        .ok_or(AMOUNT)?;
    // Python str.strip() also recognizes these four ASCII separators.
    if !reason.as_str().is_some_and(|s| {
        s.chars()
            .any(|c| !c.is_whitespace() && !matches!(c, '\x1c'..='\x1f'))
    }) {
        return Err(AMOUNT.into());
    }
    let source = wallet(&input["wallets"], payer.as_str().ok_or(PARTIES)?)?;
    let destination = wallet(&input["wallets"], payee.as_str().ok_or(PARTIES)?)?;
    // The preflight balance check precedes the signed ledger range check.
    if source
        .is_some_and(|v| money(v).is_some_and(|n| n < amount) || v.as_i64().is_some_and(|n| n < 0))
    {
        return Err("余额不足".into());
    }
    let Money::Small(amount) = amount else {
        return Err(RANGE.into());
    };
    let amount = i64::try_from(amount).map_err(|_| RANGE)?;
    let mut effects = Vec::with_capacity(2);
    for (owner, cash, delta) in [(payer, source, -amount), (payee, destination, amount)] {
        if let Some(cash) = cash {
            let before = cash.as_i64().filter(|&n| n >= 0).ok_or(RANGE)?;
            let after = before.checked_add(delta).ok_or(RANGE)?;
            effects.push(json!({"owner":owner, "field":"cash", "before":before, "after":after}));
        }
    }
    Ok(json!({"type":"economy.Paid", "effects":effects}))
}
