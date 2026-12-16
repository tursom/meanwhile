use super::*;

const INVALID: &str = "属性期限无效";

// Bindings refer to the caller's mutable records by index. Return only changes,
// so unrelated values and aliases in a loaded slice retain their identity.
pub(super) fn apply(i: &V, expire: bool) -> Output {
    let mut deadlines = if expire {
        i["expiry"].clone()
    } else {
        json!({})
    };
    let mut edits = Vec::new();
    for (index, slot) in rows(&i["slots"]).enumerate() {
        let record = text(&slot["record"])?;
        let path = text(&slot["path"])?;
        let life = &slot["life"];
        let policy = !life.is_null();
        let entry = &slot["entry"];
        let extension = slot["extension"] == true;
        let value = if extension { &entry["value"] } else { entry };
        let action = &life["on_expire"];
        if extension
            && policy
            && (!entry["remaining_minutes"].is_null()
                || !entry["lifecycle"].is_null()
                || action == "clear")
        {
            return Err("扩展不能覆盖属性期限或使用 clear".into());
        }
        let active = !value.is_null()
            && (life["when"].is_null() || *value == life["when"]["equals"])
            && !(action.is_object() && *value == action["reset"]);
        let unit = if life["turns"].is_null() {
            "minute"
        } else {
            "turn"
        };
        let now = number(&i[unit])?;
        let previous = &i["expiry"][record];
        if !previous.is_object() && i["expiry"].get(record).is_some() {
            return Err("属性期限数据无效".into());
        }
        let end = &previous[path];
        if !expire {
            if (policy && !active) || (!policy && entry["remaining_minutes"].is_null()) {
                continue;
            }
            let duration = if policy {
                &life[format!("{unit}s")]
            } else {
                &entry["remaining_minutes"]
            };
            let limit = now.checked_add(number(duration)?).ok_or(INVALID)?;
            let next = if !policy
                || end.is_null()
                || (slot["written"] == true && life["refresh"] == "write")
            {
                limit
            } else {
                end.as_u64().ok_or(INVALID)?
            };
            if next <= now || next > limit {
                return Err(INVALID.into());
            }
            deadlines[record][path] = json!(next);
            continue;
        }
        if end.is_null() {
            if i["loading"] == true && policy && active {
                return Err("缺失属性期限".into());
            }
            continue;
        }
        let end = end.as_u64().ok_or(INVALID)?;
        if end == 0 || (policy && !active) {
            return Err(INVALID.into());
        }
        if now >= end {
            let change = if !policy || action == "remove" {
                json!([index, "remove", null])
            } else if action == "clear" {
                json!([index, "set", null])
            } else if extension {
                json!([index, "value", action["reset"]])
            } else {
                json!([index, "set", action["reset"]])
            };
            edits.push(change);
            let map = deadlines[record].as_object_mut().ok_or(INVALID)?;
            map.remove(path);
            if map.is_empty() {
                deadlines.as_object_mut().ok_or(INVALID)?.remove(record);
            }
        } else if !policy {
            edits.push(json!([index, "remaining_minutes", end - now]));
        }
    }
    Ok(json!({"expiry":deadlines, "edits":edits}))
}
