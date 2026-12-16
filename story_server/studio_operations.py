"""Read-only operation descriptors for the studio/1 catalog. No authority to execute."""

import argparse
from copy import deepcopy
from functools import cache

from fastapi import HTTPException
from pydantic import TypeAdapter

import author_actors
import author_rules
import composition
import domain_actions
import spatial_actions
import stdlib
from author_contract import Attach, Draft, Lock, Text, Value
from author_types import InstallTypes
from domains import evolution_view
from domains.lifecycle import Key
from type_system.registry import Definitions, Qualified


def _variants(adapter):
    schema = adapter.json_schema()
    return {name: schema['$defs'][ref.rsplit('/', 1)[-1]]
            for name, ref in schema['discriminator']['mapping'].items()}


@cache
def _author():
    # authoring._operation checks these exact key sets inline, outside the typed unions.
    def exact(op, **fields):
        fields = {'op': {'const': op}, **fields}
        return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}

    key = TypeAdapter(Key).json_schema()
    text = TypeAdapter(Text).json_schema()
    status = Attach.model_json_schema()
    rules = _variants(author_rules._OP)
    rules['rule']['$defs'] = author_rules._OP.json_schema()['$defs']
    specs = {
        'status': status,
        'set': exact('set', target=text, field=text, value=TypeAdapter(Value).json_schema()),
        'policy': exact('policy', id=key, policy=status['properties']['policy']),
        'remove_status': exact('remove_status', id=key),
        **rules,
        'lock': exact('lock', id=key, target=text, field=text, policy=Lock.model_json_schema()['properties']['policy']),
        'unlock': exact('unlock', id=key),
        **_variants(author_actors._OP),
        'define': exact('define', definitions=Definitions.model_json_schema()),
        'install_types': InstallTypes.model_json_schema(),
        'component': exact('component', target=text, component=TypeAdapter(Qualified).json_schema(),
                           values={'type': ['object', 'null']}),
        'mode': exact('mode', enabled={'type': 'boolean'}),
    }
    draft = Draft.model_json_schema()['properties']
    return {'operations': specs, 'maxOperations': draft['operations']['maxItems'],
            'maxIntent': draft['intent']['maxLength']}


def _parameters(parser):
    result = {'parameters': []}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            result['subcommands'] = {k: _parameters(sub) for k, sub in action.choices.items()}
        elif action.dest not in ('name', 'help'):  # Gameplay.query binds the slot exclusively via the URL.
            item = {'name': next(iter(action.option_strings), action.dest), 'required': action.required,
                    'type': 'flag' if action.nargs == 0 else 'integer' if action.type is int else 'string'}
            if action.choices:
                item['choices'] = list(action.choices)
            result['parameters'].append(item)
    return result


@cache
def _queries():
    # service imports studio during initialization. Inspect the exact HTTP parser only at read time.
    from .service import QUERIES, parser

    commands = next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return {name: _parameters(commands[name]) for name in QUERIES}


def _assistant(state):
    from .assistant import Assist, Model, TURN

    props = Assist.model_json_schema()['properties']
    try:
        Model().close()  # Same grant, endpoint and quota checks as /assist; never send a prompt.
    except HTTPException:
        enabled = False
    else:
        enabled = True
    facet = evolution_view.view(state, state['controlled_id']) if state.get('evolution') else None
    scoped = facet and (facet['space'] != 'native' or facet['pending'])
    fields = [f for f in props['field']['enum'] if f in TURN and (not scoped or f == 'narration')]
    return {'enabled': enabled, 'modes': props['mode']['enum'], 'fields': fields,
            'maxInstruction': props['instruction']['maxLength']}


def operations(state: dict, *, assistant=None) -> dict:
    """Describe operations against the supplied studio baseline."""
    names = stdlib.pinned(state['definitions'])
    capabilities = {name: {'requires': list(spec.requires)} for name, spec in stdlib.capabilities(names)}
    # Keep in sync with author_rules._check_action, including transforms locked in this node.
    receipts = {'economy.Paid', *composition.actions, *domain_actions.actions, *spatial_actions.actions,
                *stdlib.actions(names), *(t['record']['type'] for t in state.get('rewrites', {}).get('transforms', {}).values())}
    author = deepcopy(_author())
    if not isinstance(state.get('resources', {}).get('catalog'), dict):
        del author['operations']['install_types']
    author.update(capabilities=capabilities, receipts=sorted(receipts))
    return {'author': author, 'assistant': _assistant(state) if assistant is None else assistant,
            'queries': deepcopy(_queries())}
