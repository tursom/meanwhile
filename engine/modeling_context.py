"""Read-only, task-scoped clothing references for the controlled actor."""

import re

import modeling


_TASKS = {
    'footwear': r'换.{0,8}[鞋靴]|穿鞋|脱鞋|clothing\.ChangeFootwear',
    'fit': r'试穿|试鞋|合脚|合身|尺码',
    'wash': r'清洗|洗衣|洗鞋|洗涤',
    'sleeves': r'(?:卷|挽|撸|放下).{0,5}袖|clothing\.Adjust',
    'dress': r'换衣|换装|穿衣|脱衣|clothing\.(?:Refine|TakeOff|Wear)',
}
_SIDES = ('left', 'right')


def tasks(keywords):
    """Canonical, bounded selectors; no user text goes into the cursor."""
    return [name for name, pattern in _TASKS.items() if re.search(pattern, keywords)]


def fit(foot_mm, garment, level):
    """Compare one side against declared foot-length limits, not shoe measurements."""
    lo, hi = garment.get('min_mm'), garment.get('max_mm')
    result = modeling.compare_length(foot_mm, lo, hi)
    if result != 'unknown':
        evidence = {'minimal': 'qualitative', 'standard': 'range', 'detailed': 'exact'}[level]
        if isinstance(foot_mm, dict) and level == 'detailed':
            evidence = 'range'
        verdict = {'evidence': evidence, 'result': result}
        if level == 'detailed' and foot_mm in (lo, hi):
            verdict['at_limit'] = True
        return verdict
    if garment.get('fit'):
        return {'evidence': 'qualitative', 'cut': garment['fit'], 'result': 'unknown'}
    return {'evidence': 'unknown', 'result': 'unknown'}


def _row(state, selected, garment, *, key=None, item=None, rolled=()):
    who = state['controlled_id']
    actor = 'character:' + who
    slot = garment['slot']
    row = {'label': garment['label'], 'slot': slot}
    if key is not None:
        row['key'] = key
    if item is not None:
        row['item'] = 'item:' + item
    if slot == 'shoes':
        row['side'] = key.split('_')[0] if key in ('left_shoe', 'right_shoe') else garment.get('side', 'either')
    if garment.get('fastening', 'none') != 'none':
        row['fastening'] = garment['fastening']
    if 'sleeves' in selected and (garment.get('sleeves') or rolled):
        row['rolled'] = list(rolled)
    if 'wash' in selected and garment.get('material'):
        row['material'] = garment['material']
    if 'fit' in selected:
        domain = 'footwear' if slot == 'shoes' else 'clothing'
        refs = [row['item'], actor] if item else [actor]
        level = row['level'] = modeling.level(state, domain, *refs)
        if slot == 'shoes':
            feet = state['characters'][who].get('attire', {}).get('foot_mm') or {}
            sides = _SIDES if row['side'] == 'either' else (row['side'],)
            row['fit'] = {side: fit(feet.get(side), garment, level) for side in sides}
        else:
            row['fit'] = fit(None, garment, level)
    return row


def _available(state, person, perception, selected, held, worn_items):
    # A window may include remote feeds or even a full snapshot. Neither is a grant.
    here = person.get('spatial', {}).get('scene')
    local = perception.get('items', ()) if here and perception.get('scene') == here else ()
    for item in sorted(held.union(local) - worn_items):
        obj = state['items'].get(item, {})
        garment = obj.get('garment')
        if not garment or garment['slot'] != 'shoes':
            continue
        location = obj.get('location')
        if item in held:
            if location is not None:
                continue
        elif not location or location.get('scene') != here or location.get('relation') in ('under', 'inside'):
            continue
        row = _row(state, selected, garment, item=item)
        row['source'] = 'held' if item in held else 'room'
        yield row


def project(state, perception, selected):
    """Use only the native window and the controlled actor's local room projection."""
    if not selected or 'modeling' not in state.get('resources', {}) or 'characters' not in state:
        return None
    who = state['controlled_id']
    person = state['characters'][who]
    if 'equipment.Wearable' not in person['capabilities'] or person.get('outfit'):
        return None
    attire = person.get('attire', {})
    held = set(person.get('inventory', ()))
    worn_items = set()
    worn = []
    footwear = 'footwear' in selected or 'fit' in selected
    clothing = any(task in selected for task in ('wash', 'dress', 'fit'))
    for key, record in sorted(attire.get('worn', {}).items()):
        item = record.get('item')
        if item is not None:
            if item not in held:
                continue
            worn_items.add(item)
            garment = state['items'].get(item, {}).get('garment')
        else:
            garment = record.get('garment')
        if not garment:
            continue
        if not (clothing or footwear and garment['slot'] == 'shoes'
                or 'sleeves' in selected and garment['slot'] in ('top', 'coat')):
            continue
        worn.append(_row(state, selected, garment, key=key, item=item, rolled=record.get('rolled', ())))

    result = {'actor': 'character:' + who, 'tasks': selected, 'worn': worn}
    actions = []
    if attire.get('description'):
        result['description'] = attire['description']
        actions.append('clothing.Refine')
    if 'sleeves' in selected:
        actions.append('clothing.Adjust')
    if 'inventory' in person and (clothing or footwear and worn):
        actions.append('clothing.TakeOff')
        if clothing:
            actions.append('clothing.Wear')
    if footwear and 'inventory' in person:
        if person.get('spatial'):
            actions.append('clothing.ChangeFootwear')
        result['available'] = list(_available(state, person, perception, selected, held, worn_items))
    if not (worn or result.get('description') or result.get('available')):
        return None
    result['actions'] = actions
    return result
