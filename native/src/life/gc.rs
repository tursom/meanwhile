use super::*;

// Independent expirations precede the relation library's dependency pass.
pub(super) fn prepare(i: &V) -> Output {
    let pinned = strings(&i["pinned"]);
    let mut kept = json!({});
    let mut removed = json!({});
    let mut entities = Set::new();
    for (key, reason) in fields(&i["reasons"]) {
        if pinned.contains(key) {
            kept[key] = json!("author");
        } else if key.starts_with("edge:") || key.starts_with("ext:") {
            removed[key] = reason.clone();
        } else {
            entities.insert(key.clone());
        }
    }
    let mut mounts = Links::new();
    for row in rows(&i["mounts"]) {
        if removed.get(text(&row[0])?).is_none() {
            link(&mut mounts, text(&row[1])?, text(&row[2])?);
        }
    }
    let mut children = Set::new();
    let mut stack: Vec<_> = entities.iter().cloned().collect();
    while let Some(root) = stack.pop() {
        for child in mounts.remove(&root).unwrap_or_default() {
            if !entities.contains(&child) && children.insert(child.clone()) {
                stack.push(child);
            }
        }
    }
    Ok(json!({"removed":removed,"protected":kept,"entities":entities,"children":children}))
}

fn link(links: &mut Links, source: &str, target: &str) {
    links
        .entry(source.into())
        .or_default()
        .insert(target.into());
}

// A cycle is not a root. Conditional sources activate only after all at-risk
// prerequisites have survived, including those reached through other links.
fn trace(candidates: &Set, mut live: Set, links: Links, all: Links) -> Set {
    let mut waiting = Links::new();
    let mut counts = BTreeMap::new();
    for (target, required) in all {
        let mut count = 0;
        for source in required.intersection(candidates) {
            link(&mut waiting, source, &target);
            count += 1;
        }
        if count == 0 {
            live.insert(target);
        } else {
            counts.insert(target, count);
        }
    }
    let mut stack: Vec<_> = live.iter().cloned().collect();
    while let Some(source) = stack.pop() {
        for target in waiting.get(&source).into_iter().flatten() {
            if let Some(n) = counts.get_mut(target) {
                *n -= 1;
                if *n == 0 && live.insert(target.clone()) {
                    stack.push(target.clone());
                }
            }
        }
        for target in links.get(&source).into_iter().flatten() {
            if live.insert(target.clone()) {
                stack.push(target.clone());
            }
        }
    }
    live.retain(|key| candidates.contains(key));
    live
}

fn links(v: &V) -> Links {
    fields(v).map(|(k, v)| (k.clone(), strings(v))).collect()
}

fn survivors(i: &V, candidates: &Set) -> Result<Set, String> {
    let mut live = strings(&i["pinned"]);
    let rel = &i["relations"];
    live.extend(strings(&rel["pinned"]));
    let mut deps = links(&rel["restrict"]);
    let mut all = links(&rel["parents"]);
    for (parent, children) in fields(&rel["cascade"]) {
        for child in rows(children) {
            link(&mut deps, text(child)?, parent);
        }
    }
    for row in rows(&rel["minimum"]) {
        let neighbors = &row[2];
        // Count parallel relations separately, then deduplicate liveness links.
        let stable = rows(neighbors)
            .filter_map(V::as_str)
            .filter(|r| !candidates.contains(*r))
            .count();
        if (stable as u64) < number(&row[1])? {
            deps.entry(text(&row[0])?.into())
                .or_default()
                .extend(strings(neighbors));
        }
    }
    for key in rows(&i["nodes"]) {
        let node = format!("node:{}", text(key)?);
        if !candidates.contains(&node) {
            live.insert(node);
        }
    }
    for inventory in rows(&i["inventories"]).chain(rows(&i["brought"])) {
        for key in rows(inventory) {
            live.insert(format!("item:{}", text(key)?));
        }
    }
    for task in rows(&i["tasks"]) {
        if task["kind"] == "temperature" {
            live.insert(format!("item:{}", text(&task["target"])?));
        }
    }
    live.extend(strings(&i["sources"]));
    for (key, item) in fields(&i["items"]) {
        let child = format!("item:{key}");
        if !candidates.contains(&child) {
            live.insert(child.clone());
        }
        let loc = &item["location"];
        if let Some(target) = loc["target"].as_str() {
            if loc["relation"] == "near" && !i["positions"][key].is_null() {
                continue;
            }
            let parent = format!("item:{target}");
            link(&mut deps, &child, &parent);
            if loc["relation"] == "inside" {
                link(&mut deps, &parent, &child);
            }
        }
    }
    for pair in rows(&i["references"]) {
        link(
            &mut deps,
            text(&pair[0])?,
            &format!("item:{}", text(&pair[1])?),
        );
    }
    for (key, edge) in fields(&i["edges"]) {
        let a = text(&edge["source"])?;
        let b = text(&edge["target"])?;
        if edge["type"] == i["has_part"] {
            link(&mut deps, a, b);
            link(&mut deps, b, a);
            continue;
        }
        if edge["enabled"] == true && edge["strength"] == "strong" {
            link(&mut deps, a, b);
        }
        let owner = format!("edge:{key}");
        if deps.contains_key(&owner) {
            all.insert(owner, Set::from([a.into(), b.into()]));
        }
    }
    live.extend(
        deps.keys()
            .filter(|k| !k.starts_with("edge:") && !candidates.contains(*k))
            .cloned(),
    );
    Ok(trace(candidates, live, deps, all))
}

pub(super) fn protect(i: &V) -> Output {
    Ok(json!(survivors(i, &strings(&i["candidates"]))?))
}

fn invalidated(items: &V, moved: Set, declared: Set) -> Set {
    let mut children = Links::new();
    for (key, item) in fields(items) {
        if let Some(parent) = item["location"]["target"].as_str() {
            link(&mut children, parent, key);
        }
    }
    let mut stack: Vec<_> = moved.into_iter().collect();
    let mut seen = Set::new();
    while let Some(key) = stack.pop() {
        if seen.insert(key.clone()) {
            stack.extend(children.remove(&key).unwrap_or_default());
        }
    }
    seen.retain(|key| !declared.contains(key) && !items[key]["lifecycle"]["detail"].is_null());
    seen
}

pub(super) fn invalidate(i: &V) -> Output {
    Ok(json!(invalidated(
        &i["items"],
        strings(&i["moved"]),
        strings(&i["declared"])
    )))
}

fn reserve_member(i: &V, pending: &mut V, slot: &str, current: &V, name: &V, detail: &V) -> Output {
    let building = &i["building"];
    if building["sources"].get(slot).is_some() {
        return Ok(V::Null);
    }
    let old = &building["groups"][slot];
    let prior = if !pending[slot].is_null() {
        &pending[slot]
    } else {
        if old.is_null() {
            if !current.is_null() {
                return Ok(V::Null);
            }
        } else if *current
            != format!(
                "{}（剩余{}件）",
                text(&old["text"])?,
                number(&old["count"])?
            )
        {
            return Ok(V::Null);
        }
        old
    };
    let count = if prior.is_null() {
        1
    } else {
        if prior["name"] != *name || prior["text"] != *detail {
            return Ok(V::Null);
        }
        number(&prior["count"])?
            .checked_add(1)
            .ok_or("集合数量无效")?
    };
    let rendered = format!("{}（剩余{count}件）", text(detail)?);
    if rendered.chars().count() as u64 > number(&i["detail_length"])? {
        return Ok(V::Null);
    }
    pending[slot] = json!({"name":name,"text":detail,"count":count});
    Ok(json!(rendered))
}

fn reserve(i: &V, kept: &mut V, checked: &mut Set) -> Output {
    let mut rooms = i["details"].clone();
    let mut pending = json!({});
    let limit = number(&i["detail_limit"])?;
    for key in strings(&i["entities"]) {
        if !kept[&key].is_null() {
            continue;
        }
        let life = &i["lives"][&key];
        let detail = &life["detail"];
        if detail.is_null() {
            continue;
        }
        let scene = text(&detail["scene"])?;
        let name = text(&detail["key"])?;
        let slot = format!("{scene}.{name}");
        let room = &mut rooms[scene];
        let current = &room[name];
        let value = if current.is_null()
            && room.as_object().ok_or("降级场景不存在")?.len() as u64 >= limit
        {
            V::Null
        } else if i["building"].is_object()
            && key.starts_with("item:")
            && life["action"] == "summarize"
        {
            if i["building"]["sources"].get(&slot).is_none()
                && i["building"]["groups"].get(&slot).is_some()
            {
                checked.insert(slot.clone());
            }
            reserve_member(
                i,
                &mut pending,
                &slot,
                current,
                &i["items"][&key[5..]]["name"],
                &detail["text"],
            )?
        } else if !i["building"]["groups"][&slot].is_null()
            || !pending[&slot].is_null()
            || (!current.is_null() && *current != detail["text"])
        {
            V::Null
        } else {
            detail["text"].clone()
        };
        if value.is_null() {
            kept[&key] = json!("detail_conflict");
        } else {
            room[name] = value;
        }
    }
    Ok(pending)
}

fn retain(i: &V, candidates: &Set, kept: &mut V) -> Result<(), String> {
    let at_risk = candidates
        .iter()
        .filter(|k| kept[*k].is_null())
        .cloned()
        .collect();
    for key in survivors(i, &at_risk)? {
        kept[key] = json!("reference");
    }
    Ok(())
}

pub(super) fn collect(i: &V) -> Output {
    let candidates = strings(&i["candidates"]);
    let children = strings(&i["children"]);
    let mut kept = json!({});
    for key in strings(&i["entities"]) {
        if let Some(id) = key.strip_prefix("item:") {
            let detail = &i["lives"][&key]["detail"];
            let loc = &i["items"][id]["location"];
            if !detail.is_null()
                && (i["positions"][id] != detail["scene"]
                    || loc["scene"] != detail["scene"]
                    || !loc["target"].is_null()
                    || !matches!(loc["relation"].as_str(), Some("at" | "on" | "near")))
            {
                kept[&key] = json!("detail_location");
            }
        }
    }
    retain(i, &candidates, &mut kept)?;
    let mut checked = Set::new();
    let additions = reserve(i, &mut kept, &mut checked)?;
    if fields(&kept).any(|(_, v)| *v == "detail_conflict") {
        retain(i, &candidates, &mut kept)?;
    }
    let dead: Set = candidates
        .into_iter()
        .filter(|k| kept[k].is_null())
        .collect();
    let mut detached = Set::new();
    for (key, item) in fields(&i["items"]) {
        let loc = &item["location"];
        if loc["relation"] == "near"
            && loc["target"]
                .as_str()
                .is_some_and(|id| dead.contains(&format!("item:{id}")))
        {
            detached.insert(key.clone());
        }
    }
    let revoke = invalidated(&i["items"], detached.clone(), Set::new());
    let mut removed = json!({});
    let mut details = Vec::new();
    let mut groups: Vec<V> = Vec::new();
    let mut slots = BTreeMap::<String, usize>::new();
    for key in &dead {
        if children.contains(key) {
            removed[key] = json!("cascade");
            continue;
        }
        let life = &i["lives"][key];
        removed[key] = json!(format!(
            "{}:{}",
            text(&i["reasons"][key])?,
            text(&life["action"])?
        ));
        let detail = &life["detail"];
        if detail.is_null() {
            continue;
        }
        let slot = format!("{}.{}", text(&detail["scene"])?, text(&detail["key"])?);
        if additions[&slot].is_null() {
            details.push(detail);
            continue;
        }
        // Count only actual removals. First appearance determines revision order.
        let index = *slots.entry(slot.clone()).or_insert_with(|| {
            let mut group = additions[&slot].clone();
            group["count"] = json!(i["building"]["groups"][&slot]["count"]
                .as_u64()
                .unwrap_or(0));
            groups.push(json!([detail["scene"], detail["key"], group]));
            groups.len() - 1
        });
        let count = &mut groups[index][2]["count"];
        *count = json!(number(count)?.checked_add(1).ok_or("集合数量无效")?);
    }
    for (key, edge) in fields(&i["edges"]) {
        if dead.contains(text(&edge["source"])?) || dead.contains(text(&edge["target"])?) {
            removed[format!("edge:{key}")] = json!("endpoint");
        }
    }
    Ok(
        json!({"dead":dead,"removed":removed,"protected":kept,"detached":detached,"revoke":revoke,
              "details":details,"groups":groups,"checked":checked}),
    )
}
