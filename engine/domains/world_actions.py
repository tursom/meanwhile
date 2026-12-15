"""Ordered actions, native edits and derived facts for a private world turn."""

from copy import deepcopy

import composition
import generations
import rewriting
import scenes
from state import WEEK, patch, require
import timers
import type_modules
from type_system.registry import TypeRegistry

from .world import Turn


def dispatch(turn: Turn):
    """Due actions and requested actions share identities, write claims and balance."""
    state, request = turn.state, turn.request
    plan = turn.actions = rewriting.Plan(state, request, turn.computed, turn.effects)
    require(plan.balance == rewriting.protected(turn.previous), '规则和期限不能改写受管存量')
    timed = timers.settle(state, request, turn.computed, turn.effects, run_action=plan.run_action)
    turn.computed.update(timed)
    turn.computed.update(plan.finish(timed))
    turn.identities = dict(generations.identities(state))


def _placement(state, changes):
    # scenes.finish needs post-action ownership, containers, doors and rooms.
    # It replaces fields; only the recursive manual patch can edit them in place.
    baseline = {}
    for group in ('characters', 'items', 'passages', 'scenes'):
        edits = changes.get(group, {})
        baseline[group] = {key: deepcopy(obj) if key in edits else obj.copy()
                           for key, obj in state[group].items()}
    return baseline


def apply_edits(turn: Turn):
    state, request = turn.state, turn.request
    changes = request.changes
    baseline = _placement(state, changes) if request.actions else turn.previous
    scene = changes.get('world', {})
    if 'weekday' in scene:
        require(state['world']['weekday'] is None and scene['weekday'] in list(WEEK), '星期仅可初始化一次')
    if request.definitions:
        TypeRegistry(state['definitions']).declare(request.definitions)
        type_modules.install_graph(state)
    patch(state, changes, state['definitions'])
    scenes.finish(baseline, state, changes)
    for who, person in state['characters'].items():
        edit = changes.get('characters', {}).get(who, {})
        if 'pose' in person and 'pose_brief' not in edit and (
                'pose' in edit or person['pose'] != turn.previous['characters'][who]['pose']):
            person['pose_brief'] = None
    request.graph._apply(state['graph'], state['definitions'])
    type_modules.remove_orphans(state)
    type_modules.apply_components(state, request.components, turn.effects)


def bind(turn: Turn):
    state, request = turn.state, turn.request
    composition.finish(turn.previous, state, request)
    if state['rewrites']['constraints']:
        import relation_constraints
        relation_constraints.finish(turn.previous, state, request, plan=turn.actions)
    generations.advance(state, turn.identities)
    timers.finish(turn.previous, state, request.timers)


def project(turn: Turn):
    state = turn.state
    for key, widget in turn.request.view_widgets.items():
        require(key not in state['view_widgets'], f'临场视图不能重复定义：{key}')
        state['view_widgets'][key] = widget.model_dump(exclude_defaults=True)
    if state['rewrites']['projections']:
        import action_projection
        old_events = set(state['graph']['events'])
        action_projection.project(state)
        for key in state['graph']['events'].keys() - old_events:
            ref = 'event:' + key
            state['generations'][ref] = state['generations'].get(ref, 0) + 1
