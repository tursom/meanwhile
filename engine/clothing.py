"""Progressive clothing: author shorthand, owned garment records and ordered actions."""

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, model_validator

from action_contract import Generation, Strict
from modeling import Length, LengthRange


ACTIONS = frozenset({'clothing.Refine', 'clothing.Adjust', 'clothing.TakeOff', 'clothing.Wear',
                     'clothing.ChangeFootwear', 'clothing.Describe'})
Key = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
Text = Annotated[str, Field(pattern=r'\S', max_length=120)]
Side = Literal['left', 'right']
Slot = Literal['top', 'coat', 'bottom', 'socks', 'shoes', 'accessory', 'inner']
Fit = Literal['fitted', 'regular', 'loose', 'oversized']

# Built-in shortcuts are expanded only at opening. Active saves use the expanded facts.
STYLES = {
    'wardrobe.ButtonShirt': ('衬衫', 'top', True),
    'wardrobe.Overshirt': ('宽松衬衫', 'top', True),
    'wardrobe.TShirt': ('短袖 T 恤', 'top', False),
    'wardrobe.CrewSweater': ('套头毛衣', 'top', True),
    'wardrobe.Hoodie': ('连帽衫', 'top', True),
    'wardrobe.ZipJacket': ('拉链夹克', 'coat', True),
    'wardrobe.Jeans': ('牛仔裤', 'bottom', False),
    'wardrobe.FloorSocks': ('地板袜', 'socks', False),
    'wardrobe.AnkleSocks': ('短袜', 'socks', False),
    'wardrobe.HouseSlippers': ('居家拖鞋', 'shoes', False),
    'wardrobe.Sneakers': ('运动鞋', 'shoes', False),
    'wardrobe.AnkleBoots': ('短靴', 'shoes', False),
    'wardrobe.Scarf': ('围巾', 'accessory', False),
}
FIT_LABELS = {'oversized': '宽大', 'loose': '宽松', 'fitted': '修身', 'regular': ''}


def _check(condition, message):
    if not condition:
        raise ValueError(message)


class Specs(Strict):
    size: Text | None = None
    fit: Fit | None = None
    garment_mm: dict[Key, Length] | None = Field(None, max_length=12)
    material: Text | None = None
    min_mm: Length | None = None
    max_mm: Length | None = None
    fastening: Literal['open', 'closed', 'locked', 'none'] = 'none'


class Garment(Specs):
    label: Text
    slot: Slot
    side: Literal['left', 'right', 'either'] = 'either'
    sleeves: bool = False
    type: Text | None = None

    @model_validator(mode='after')
    def constraints(self):
        if self.type is not None:
            style = STYLES.get(self.type)
            _check(style and style[1:] == (self.slot, self.sleeves), '款式与衣物部位或袖型不匹配')
        if self.slot != 'shoes':
            _check(self.side == 'either' and self.min_mm is None and self.max_mm is None,
                   '左右脚与脚长限制仅用于鞋')
        if self.min_mm is not None and self.max_mm is not None:
            _check(self.min_mm <= self.max_mm, '脚长范围无效')
        _check(not self.sleeves or self.slot in ('top', 'coat'), '该部位不支持袖子')
        return self


class Worn(Strict):
    item: Key | None = None
    garment: Garment | None = None
    rolled: list[Side] = Field(default_factory=list, max_length=2)

    @model_validator(mode='after')
    def constraints(self):
        _check((self.item is None) != (self.garment is None), '穿戴记录只能有一个目标')
        _check(len(set(self.rolled)) == len(self.rolled), '卷袖侧重复')
        return self


class Attire(Strict):
    description: str = Field('', max_length=400)
    description_slot: Slot | None = None
    worn: dict[Key, Worn] = Field(default_factory=dict, max_length=32)
    foot_mm: dict[Side, Length | LengthRange] | None = None


class Template(Specs):
    key: Key | None = None
    type: Text
    color: Text = ''
    side: Literal['left', 'right', 'either'] = 'either'

    def expand(self):
        _check(self.type in STYLES, f'未知衣物模板：{self.type}')
        name, slot, sleeves = STYLES[self.type]
        label = self.color + FIT_LABELS.get(self.fit, '') + name
        attrs = self.model_dump(exclude={'color', 'key'}, exclude_none=True)
        return Garment(label=label, slot=slot, sleeves=sleeves, **attrs).model_dump(exclude_none=True)


_templates = TypeAdapter(Annotated[list[Template], Field(min_length=1, max_length=32)])
_key = TypeAdapter(Key)


def shorthand(value):
    if isinstance(value, str):
        _check(value.strip(), '衣着描述不能为空')
        return Attire(description=value).model_dump(exclude_none=True)
    worn = {}
    for i, template in enumerate(_templates.validate_python(value, strict=True)):
        garment = template.expand()
        if garment['slot'] == 'shoes':
            _check(template.key is None, '鞋位按 side 确定，不另设 key')
            sides = ('left', 'right') if template.side == 'either' else (template.side,)
            entries = [(side + '_shoe', {**garment, 'side': side}) for side in sides]
        else:
            entries = [(template.key or f'wear_{i + 1}', garment)]
        for key, piece in entries:
            _check(key not in worn, f'穿戴位置重复：{key}')
            worn[key] = {'garment': piece}
    return Attire(worn=worn).model_dump(exclude_none=True)


def prepare_start(initial, person):
    """Expand only selected author declarations; never edit the pinned resource."""
    values = deepcopy(initial)
    values.pop('modeling', None)
    if 'clothing' in values:
        _check('outfit' in person and 'attire' not in values, '衣着简写需穿戴能力且不能重复声明')
        person['attire'] = shorthand(values.pop('clothing'))
    elif 'attire' in values:
        _check('outfit' in person, '衣着需穿戴能力')
        person['attire'] = Attire.model_validate(values.pop('attire')).model_dump(exclude_none=True)
    return values


def prepare_items(items):
    for item in items.values():
        item.pop('modeling', None)
        if 'clothing' in item:
            _check('garment' not in item, '衣物不能重复声明')
            source = Template.model_validate(item.pop('clothing'))
            _check(source.key is None, '独立物品不用穿戴键')
            item['garment'] = source.expand()
            item.setdefault('name', item['garment']['label'])


def wearing(person, item):
    return any(row.get('item') == item for row in person.get('attire', {}).get('worn', {}).values())


def _piece(state, row):
    if 'item' in row:
        return state['items'].get(row['item'], {}).get('garment')
    return row.get('garment')


def validate(state, person):
    if 'attire' not in person:
        return
    _check('outfit' in person and not person['outfit'], '结构衣着与旧穿戴描述不能并存')
    occupied = set()
    targets = set()
    for key, row in person['attire']['worn'].items():
        piece = _piece(state, row)
        _check(piece, '穿戴目标不是衣物')
        if 'item' in row:
            item = row['item']
            _check(item not in targets, '同一件物品不能重复穿戴')
            targets.add(item)
            _check(item in person.get('inventory', ()) and item not in person.get('hands', {}).values(),
                   '穿着中的物品必须由本人持有且不占手')
        slot = piece['slot']
        if slot == 'shoes':
            _check(key in ('left_shoe', 'right_shoe') and piece['side'] in ('either', key.split('_')[0]),
                   '鞋位或左右脚不匹配')
        else:
            _check(key not in ('left_shoe', 'right_shoe'), '鞋位只能穿鞋')
        place = key if slot in ('shoes', 'accessory') else slot
        _check((slot, place) not in occupied, '穿戴位置重复')
        occupied.add((slot, place))
        _check(not row.get('rolled') or piece['sleeves'], '该衣物没有可卷袖口')


def summary(state, who):
    """Only public labels. Never reveal size, ids, concealed garments or worn references."""
    attire = state['characters'][who].get('attire', {})
    shown = {}
    for key, row in sorted(attire.get('worn', {}).items()):
        piece = _piece(state, row)
        if not piece or piece['slot'] == 'inner':
            continue
        text = piece['label']
        rolled = row.get('rolled', [])
        if rolled:
            text += '（' + ('双' if len(rolled) == 2 else '左' if 'left' in rolled else '右') + '袖卷起）'
        shown.setdefault(piece['slot'], []).append(text)
    if 'coat' in shown:
        shown.pop('top', None)
    if 'shoes' in shown:
        shown.pop('socks', None)
        shown['shoes'] = list(dict.fromkeys(shown['shoes']))
    labels = [text for slot in sorted(shown) for text in shown[slot]]
    slot = attire.get('description_slot')
    covered = (slot == 'inner' or ('coat' in shown and slot in (None, 'top')) or
               ('shoes' in shown and slot in (None, 'socks')))
    if attire.get('description') and not covered:
        labels.append(attire['description'])
    return ' · '.join(labels)


class Refine(Strict):
    key: Key
    source: Text
    slot: Slot
    remaining_slot: Slot | None = None
    sleeves: bool = False
    rolled: list[Side] = Field(default_factory=list, max_length=2)


class Adjust(Strict):
    key: Key
    side: Side
    rolled: bool


def _refine(attire, params):
    spec = Refine.model_validate(params)
    worn = attire['worn']
    _check(spec.key not in worn, '穿戴记录已存在')
    text = attire['description']
    _check(text.count(spec.source) == 1, '需要唯一且与当前衣着一致的描述片段')
    # The host identifies the exact span. Never infer items from narration or discard other facts.
    prefix, _, suffix = text.partition(spec.source)
    attire['description'] = (prefix + suffix).strip(' ，,、；;。')
    attire.pop('description_slot', None)
    if spec.remaining_slot:
        _check(attire['description'], '没有需要保留的描述')
        attire['description_slot'] = spec.remaining_slot
    if spec.slot == 'shoes':
        _check(spec.key == 'shoes' and not spec.sleeves and not spec.rolled, '成对鞋履请使用 shoes 键')
        for side in ('left', 'right'):
            key = side + '_shoe'
            _check(key not in worn, '该侧已有穿戴记录')
            worn[key] = {'garment': {'slot': 'shoes', 'side': side, 'label': spec.source}}
    else:
        worn[spec.key] = {'garment': {'slot': spec.slot, 'sleeves': spec.sleeves, 'label': spec.source},
                          'rolled': spec.rolled}


def execute(state, request, *, trace=None):
    """Resolve and check a single change before publishing any of its effects."""
    import spatial_actions

    kind, roles, params = request.type, request.roles, request.params
    _check(roles.keys() == ({'actor', 'item'} if kind == 'clothing.Wear' else {'actor'}), '衣物动作角色不匹配')
    owner = roles['actor']
    who = spatial_actions._ref(state, roles, 'actor', 'character')
    actor = state['characters'][who]
    _check('outfit' in actor and not actor['outfit'], '需要穿戴能力且不能与旧衣着记录混用')
    attire = deepcopy(actor.get('attire', {'description': '', 'worn': {}}))
    worn = attire['worn']
    patch = {}
    created = None
    if kind == 'clothing.Describe':
        _check(params.keys() <= {'description', 'slot'} and isinstance(params.get('description'), str), '需要外观描述')
        _check(not worn, '已有穿戴记录，不能用文字替换')
        attire['description'] = params['description']
        attire['description_slot'] = params.get('slot')
    elif kind == 'clothing.Refine':
        _refine(attire, params)
    elif kind == 'clothing.Adjust':
        spec = Adjust.model_validate(params)
        row = worn.get(spec.key)
        _check(row and _piece(state, row)['sleeves'], '需要可卷起的袖子')
        if _piece(state, row)['slot'] == 'top':
            _check(not any(_piece(state, other)['slot'] == 'coat' and _piece(state, other)['sleeves']
                           and spec.side not in other.get('rolled', []) for other in worn.values()), '外套袖子遮挡')
        rolled = set(row.get('rolled', []))
        if spec.rolled:
            rolled.add(spec.side)
        else:
            rolled.discard(spec.side)
        row['rolled'] = sorted(rolled)
    elif kind == 'clothing.TakeOff':
        _check('key' in params and params.keys() <= {'key', 'item'}, '脱下需要指定穿戴位置')
        key = _key.validate_python(params['key'], strict=True)
        row = worn.pop(key, None)
        _check(row and 'inventory' in actor, '需要已穿戴的衣物及持有能力')
        piece = _piece(state, row)
        _check(piece['fastening'] != 'locked', '扣件已锁')
        blockers = {'inner': ('top', 'coat'), 'top': ('coat',), 'socks': ('shoes',)}
        _check(not any(_piece(state, other)['slot'] in blockers.get(piece['slot'], ())
                       for other in worn.values()), '请先脱去外层衣物')
        if 'item' in row:
            _check('item' not in params, '已有物品引用，不能重复晋升')
        else:
            created = _key.validate_python(params.get('item'), strict=True)
            _check(created not in state['items'], '物品 ID 已存在')
            patch['inventory'] = [*actor['inventory'], created]
    elif kind == 'clothing.Wear':
        _check(params.keys() == {'key'}, '穿上需要指定穿戴位置')
        key = _key.validate_python(params['key'], strict=True)
        item = spatial_actions._ref(state, roles, 'item', 'item')
        piece = state['items'][item].get('garment')
        _check(piece and piece['slot'] != 'shoes', '需要衣物实例，鞋履请使用 clothing.ChangeFootwear')
        _check(piece['fastening'] != 'locked' and key not in worn, '扣件已锁或位置已占用')
        _check(item in actor.get('inventory', ()), '只能穿上本人持有的衣物')
        if item in actor.get('hands', {}).values():
            patch['hands'] = {side: None if held == item else held for side, held in actor['hands'].items()}
        worn[key] = {'item': item}
    else:
        raise ValueError('未知衣物动作')

    patch['attire'] = Attire.model_validate(attire).model_dump(exclude_none=True)
    validate(state, {**actor, **patch})
    effects = [dict(owner=owner, field=field, before=deepcopy(actor.get(field)), after=deepcopy(value))
               for field, value in patch.items() if actor.get(field) != value]
    if created is not None:
        ref = 'item:' + created
        generation = TypeAdapter(Generation).validate_python(state['generations'].get(ref, 0) + 1, strict=True)
        record = dict(name=piece['label'], garment=deepcopy(piece), location=None, lifecycle=None,
                      temperature=None, extensions={})
        effects.append(dict(owner=ref, field='*', before=None, after=deepcopy(record)))
        state['items'][created] = record
        state['generations'][ref] = generation
    actor.update(patch)
    if trace is not None:
        trace.claims.update((row['owner'], row['field']) for row in effects)
    return effects
