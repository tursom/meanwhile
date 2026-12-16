use super::*;
use serde_json::json;

#[pyfunction]
pub(super) fn spatial_owners<'py>(state: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = state.py();
    let items = map(state, "items")?;
    let owners = PyDict::new(py);
    for (who, person) in map(state, "characters")? {
        let inventory = person.cast::<PyDict>()?.get_item("inventory")?;
        if let Some(entries) = &inventory {
            for item in entries.try_iter()? {
                let item = item?;
                if !items.contains(&item)? {
                    return Err(PyValueError::new_err(format!("未知物品：{item}")));
                }
                if owners.contains(&item)? {
                    return Err(PyValueError::new_err(format!("{item} 被重复持有")));
                }
                owners.set_item(item, &who)?;
            }
        }
        if let Some(hands) = person.cast::<PyDict>()?.get_item("hands")? {
            let held = PySet::empty(py)?;
            for (_, item) in hands.cast::<PyDict>()? {
                if !item.is_none() {
                    if held.contains(&item)? {
                        return Err(PyValueError::new_err("同一物品不能重复占用两只手"));
                    }
                    held.add(item)?;
                }
            }
            for item in held {
                if !matches!(&inventory, Some(entries) if entries.contains(item)?) {
                    return Err(PyValueError::new_err(format!(
                        "{who} 手中物品不在随身物品中"
                    )));
                }
            }
        }
    }
    Ok(owners)
}

#[pyfunction]
#[pyo3(signature = (state, holders=None))]
pub(super) fn spatial_item_rooms<'py>(
    state: &Obj<'py>,
    holders: Option<Dict<'py>>,
) -> PyResult<Dict<'py>> {
    let holders = match holders {
        Some(h) => h,
        None => spatial_owners(state)?,
    };
    resolve(state, &map(state, "characters")?, &holders)
}

// Walk outward once per unvisited chain. A resolved room can itself be None:
// a carrier without a physical position doesn't acquire one from observation.
fn resolve<'py>(state: &Obj<'py>, people: &Dict<'py>, holders: &Dict<'py>) -> PyResult<Dict<'py>> {
    let items = map(state, "items")?;
    let rooms = PyDict::new(state.py());
    for (mut key, _) in &items {
        if rooms.contains(&key)? {
            continue;
        }
        let path = PySet::empty(state.py())?;
        let room = loop {
            if let Some(room) = rooms.get_item(&key)? {
                break room;
            }
            if !items.contains(&key)? || path.contains(&key)? {
                return Err(PyValueError::new_err(format!(
                    "物品引用不存在或循环嵌套：{key}"
                )));
            }
            path.add(&key)?;
            let loc = get(&items.as_any().get_item(&key)?, "location")?;
            if let Some(who) = holders.get_item(&key)? {
                if loc.is_truthy()? {
                    return Err(PyValueError::new_err(format!("{key} 同时在背包和场景中")));
                }
                let room = position(people, &who)?;
                rooms.set_item(&key, &room)?;
                break room;
            }
            if !loc.is_truthy()?
                || get(&loc, "scene")?.is_truthy()? == get(&loc, "target")?.is_truthy()?
            {
                return Err(PyValueError::new_err(format!("{key} 必须有唯一位置")));
            }
            let scene = get(&loc, "scene")?;
            let anchor = get(&loc, "anchor")?;
            let at = get(&loc, "relation")?.eq("at")?;
            if scene.is_truthy()? {
                let room = map(state, "scenes")?
                    .get_item(&scene)?
                    .ok_or_else(|| PyValueError::new_err(format!("{key} 所在场景不存在")))?;
                if !anchor.is_none() {
                    if !optional_map(&room, "facilities")?.contains(anchor)? {
                        return Err(PyValueError::new_err(format!("{key} 设施不存在")));
                    }
                } else if !at {
                    return Err(PyValueError::new_err(format!("{key} 缺少定位目标")));
                }
                rooms.set_item(&key, &scene)?;
                break scene;
            }
            if !anchor.is_none() || at {
                return Err(PyValueError::new_err(format!("{key} 容器位置无效")));
            }
            key = loc.get_item("target")?;
        };
        for part in path {
            rooms.set_item(part, &room)?;
        }
    }
    Ok(rooms)
}

pub(super) fn ground<'py>(scene: &Obj<'py>) -> PyResult<Dict<'py>> {
    let loc = PyDict::new(scene.py());
    loc.set_item("scene", scene)?;
    loc.set_item("relation", "at")?;
    Ok(loc)
}

#[pyfunction]
pub(super) fn spatial_relocate(
    previous: &Obj<'_>,
    state: &Obj<'_>,
    changes: &Obj<'_>,
    routes: &Obj<'_>,
) -> PyResult<()> {
    relocate(previous, state, changes, routes).map(|_| ())
}

pub(super) fn relocate<'py>(
    previous: &Obj<'py>,
    state: &Obj<'py>,
    changes: &Obj<'py>,
    routes: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = state.py();
    let people = map(state, "characters")?;
    let items = map(state, "items")?;
    let prior = map(previous, "items")?;
    for (who, edit) in optional_map(changes, "characters")? {
        for field in ["inventory", "hands", "outfit"] {
            if edit.contains(field)?
                && !previous
                    .get_item("characters")?
                    .get_item(&who)?
                    .contains(field)?
            {
                return Err(PyValueError::new_err(format!("{who} 没有 {field} 能力")));
            }
        }
    }
    for (key, old) in &prior {
        if !items.contains(&key)?
            || !items
                .as_any()
                .get_item(&key)?
                .get_item("name")?
                .eq(old.get_item("name")?)?
        {
            return Err(PyValueError::new_err(format!(
                "不能移除或更换已有物品身份：{key}"
            )));
        }
    }
    let before = spatial_owners(previous)?;
    let after = spatial_owners(state)?;
    // Old ownership, but *arrived* carriers: movement precedes handoff.
    let original = resolve(previous, &people, &before)?;
    let edits = optional_map(changes, "items")?;
    for (key, item) in &items {
        if let Some(edit) = edits.get_item(&key)? {
            if let Some(loc) = edit.cast::<PyDict>()?.get_item("location")? {
                item.set_item("location", loc)?;
                continue;
            }
        }
        if after.contains(&key)? {
            item.set_item("location", py.None())?;
        } else if before.contains(&key)? {
            let room = original.as_any().get_item(&key)?;
            if room.is_none() {
                return Err(PyValueError::new_err(format!("{key} 缺少放下位置")));
            }
            let loc = ground(&room)?;
            loc.set_item("anchor", py.None())?;
            loc.set_item("target", py.None())?;
            item.set_item("location", loc)?;
        } else if !original.contains(&key)? {
            let here = position(&people, &state.get_item("controlled_id")?)?;
            if here.is_none() {
                return Err(PyValueError::new_err(format!("{key} 需要明确指定位置")));
            }
            item.set_item("location", ground(&here)?)?;
        }
    }
    let rooms = resolve(state, &people, &after)?;
    let mut moved = Vec::new();
    for (key, room) in original {
        if !room.eq(rooms.as_any().get_item(&key)?)? {
            return Err(PyValueError::new_err(format!(
                "{key} 不能跨场景取放，请先随身携带再移动"
            )));
        }
        let id = key.extract::<String>()?;
        let owner = get(&before, &id)?;
        let transfer = !owner.eq(get(&after, &id)?)?;
        let old = prior.as_any().get_item(&key)?;
        let new = items.as_any().get_item(&key)?;
        if room.is_none() && (transfer || !get(&old, "location")?.eq(get(&new, "location")?)?) {
            return Err(PyValueError::new_err(format!("{key} 无位置，不能取放")));
        }
        if transfer || routes.contains(owner)? || changed(&old, &new)? {
            moved.push(id);
        }
    }
    residues(&items, moved, &edits)?;
    Ok(rooms)
}

fn changed(old: &Obj<'_>, new: &Obj<'_>) -> PyResult<bool> {
    let a = optional_map(old, "location")?;
    let b = optional_map(new, "location")?;
    for field in ["scene", "target", "anchor", "relation"] {
        if !get(&a, field)?.eq(get(&b, field)?)? {
            return Ok(true);
        }
    }
    Ok(false)
}

fn residues(items: &Dict<'_>, moved: Vec<String>, edits: &Dict<'_>) -> PyResult<()> {
    let mut declared = Vec::new();
    for (key, edit) in edits {
        if !edit.contains("lifecycle")? {
            continue;
        }
        let item = items.as_any().get_item(&key)?;
        let detail = get(optional_map(&item, "lifecycle")?.as_any(), "detail")?;
        if detail.is_truthy()? {
            let loc = optional_map(&item, "location")?;
            let relation = get(&loc, "relation")?;
            if !get(&loc, "scene")?.eq(detail.get_item("scene")?)?
                || get(&loc, "target")?.is_truthy()?
                || !(relation.eq("at")? || relation.eq("on")? || relation.eq("near")?)
            {
                return Err(PyValueError::new_err(format!(
                    "{key} 降级目标必须匹配物品最终所在的公开位置"
                )));
            }
        }
        declared.push(key.extract::<String>()?);
    }
    if moved.is_empty() {
        return Ok(());
    }
    // Reuse lifecycle's transitive invalidation, projecting just the two facts
    // it reads rather than serializing the snapshot or replacing shared records.
    let mut placements = serde_json::Map::new();
    for (key, item) in items {
        let target = get(optional_map(&item, "location")?.as_any(), "target")?
            .extract::<Option<String>>()?;
        let detail = get(optional_map(&item, "lifecycle")?.as_any(), "detail")?;
        placements.insert(key.extract()?, json!({"location":{"target":target}, "lifecycle":{"detail":(!detail.is_none()).then_some(true)}}));
    }
    let revoked = crate::life::run(
        &json!({"op":"invalidate", "items":placements, "moved":moved, "declared":declared}),
    )
    .map_err(PyValueError::new_err)?;
    for key in revoked
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|k| k.as_str())
    {
        items
            .as_any()
            .get_item(key)?
            .set_item("lifecycle", items.py().None())?;
    }
    Ok(())
}
