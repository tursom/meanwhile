"""Shared, editable character cards. Mutable game state belongs to snapshots."""

from functools import cache
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field, model_validator

from contracts import Nonblank, RULES, Strict


CARDS = Path(__file__).resolve().parents[1] / 'characters'
PRESETS = CARDS.parent / 'presets'
ROLES = tuple(sorted(p.stem for p in CARDS.glob('*.yaml') if p.is_file() and not p.is_symlink()))
TEMPLATES = tuple(sorted(p.stem for p in PRESETS.glob('*.yaml') if p.is_file() and not p.is_symlink()))
Positive = Annotated[int, Field(gt=0)]
Language = Annotated[str, Field(pattern=r'^[a-z]{2,3}$')]
Height = RULES.resolve('biology.Height')
Weight = RULES.resolve('biology.Weight')


class CardLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value in seen:
                raise ValueError(f'第 {key.start_mark.line + 1} 行：键重复或无效 {key.value!r}')
            seen.add(key.value)
        return super().construct_mapping(node, deep=deep)


class Identity(Strict):
    name: Nonblank
    full_name: Nonblank | None
    aliases: list[Nonblank]
    pronoun: Nonblank
    age_years: Positive | None
    age_approximate: bool
    sex: Nonblank | None
    presentation: Nonblank | None
    origin: Nonblank | None
    occupation: Nonblank | None
    major: Nonblank | None


class Measurements(Strict):
    bust_cm: Positive
    cup: Nonblank | None
    waist_cm: Positive
    hips_cm: Positive


class Appearance(Strict):
    height_cm: Height | None
    weight_kg: Weight | None
    measurements: Measurements | None
    build: Nonblank | None
    face: Nonblank | None
    skin: Nonblank | None
    hair: Nonblank | None
    eyes: Nonblank | None
    marks: list[Nonblank]


class Background(Strict):
    family: list[Nonblank]
    education: Nonblank | None
    livelihood: Nonblank | None
    history: list[Nonblank]


class Behavior(Strict):
    when: Nonblank
    response: Nonblank


class Personality(Strict):
    traits: list[Nonblank]
    behaviors: list[Behavior]
    signature_items: list[Nonblank]


class Speech(Strict):
    language: Language
    when: Nonblank
    style: Nonblank


class Preferences(Strict):
    closeness: Nonblank | None
    initiative: Nonblank | None
    communication: Nonblank | None


class Organ(Strict):
    label: Nonblank
    appearance: Nonblank
    sensitivity: Nonblank | None = None
    response: Nonblank | None = None
    note: Nonblank | None = None


class Intimacy(Strict):
    touch_sensitivity: Nonblank | None
    sensitive_areas: list[Nonblank] | None
    anatomy: Nonblank | None = None
    organs: dict[Nonblank, Organ] | None = None
    physiology: list[Nonblank] | None = None
    preferences: Preferences
    personal_limits: list[Nonblank] | None
    boundaries: list[Nonblank]


class Example(Strict):
    user: Nonblank
    character: Nonblank


class Portrayal(Strict):
    scenario: Nonblank | None
    rules: list[Nonblank]
    first_message: Nonblank | None
    examples: list[Example]
    notes: Nonblank | None


class Card(Strict):
    schema_version: Literal[1]
    id: Nonblank
    supplement: Nonblank | None = None
    tags: list[Nonblank]
    identity: Identity
    appearance: Appearance
    background: Background
    personality: Personality
    languages: dict[Language, Literal['none', 'basic', 'intermediate', 'fluent', 'native']]
    speech: list[Speech]
    intimacy: Intimacy
    by_origin: dict[Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}:.*\S.*$')], list[Nonblank]]
    portrayal: Portrayal

    @model_validator(mode='after')
    def check(self):
        if self.identity.age_approximate and self.identity.age_years is None:
            raise ValueError('约龄需要填写 age_years')
        for rule in self.speech:
            if self.languages.get(rule.language, 'none') == 'none':
                raise ValueError(f'说话规则与语言能力不符：{rule.language}')
        return self

    def context(self, origin, player_name, instance):
        data = self.model_dump(exclude={'by_origin': True, 'portrayal': {'notes', 'first_message'}},
                               exclude_none=True)
        if self.portrayal.scenario:
            data['portrayal']['scenario'] = (self.portrayal.scenario.replace('{{char}}', self.identity.name)
                                            .replace('{{user}}', player_name))
        data['origin_memories'] = self.by_origin.get(origin, [])
        data['instance_id'] = instance
        data['intimacy_state'] = f'characters.{instance}.intimacy'
        return data

    def tavern(self):
        """Export static data only; a new chat must not inherit a branch's memories."""
        role = self.portrayal
        public = self.model_dump(exclude={'intimacy', 'by_origin', 'portrayal', 'personality'}, exclude_none=True)
        persona = self.personality
        examples = '\n'.join(f'<START>\n{{{{user}}}}: {ex.user}\n{{{{char}}}}: {ex.character}' for ex in role.examples)
        return {'spec': 'chara_card_v2', 'spec_version': '2.0', 'data': {
            'name': self.identity.name,
            'description': yaml.safe_dump(public, allow_unicode=True, sort_keys=False),
            'personality': '\n'.join(['、'.join(persona.traits),
                                      *(f'{b.when}：{b.response}' for b in persona.behaviors),
                                      '、'.join(persona.signature_items)]).strip(),
            'scenario': role.scenario or '', 'first_mes': role.first_message or '', 'mes_example': examples,
            'creator_notes': role.notes or '', 'system_prompt': '\n'.join(role.rules),
            'post_history_instructions': '\n'.join(self.intimacy.boundaries),
            'alternate_greetings': [], 'tags': self.tags, 'creator': '', 'character_version': '1.2',
            'extensions': {'intimacy': self.intimacy.model_dump()},
        }}


@cache
def load_card(who, *, preset=False):
    if who not in (TEMPLATES if preset else ROLES):
        raise ValueError('未知创角预设' if preset else '未知人物')
    path = (PRESETS if preset else CARDS) / f'{who}.yaml'
    try:
        card = Card.model_validate(yaml.load(path.read_text(encoding='utf-8'), Loader=CardLoader))
        if card.id != who:
            raise ValueError('人物 ID 与文件不符')
        return card
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(f'{path.name}: {exc}') from exc
