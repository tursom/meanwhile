"""Closed authoring formats for v8-draft. Validate without normalizing source."""

from copy import deepcopy
import re

import yaml

from . import canonical, errors as err
from .errors import Diagnostic, VerifierError, child


def _fail(path, message, code=err.E_INVALID_SCHEMA):
    raise VerifierError(Diagnostic('schema', path, code, message))


class _Loader(yaml.SafeLoader):
    """Bound composition itself, before PyYAML can build an oversized tree."""

    depth = nodes = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or event.tag is not None:
            _fail('', 'YAML aliases and explicit tags are forbidden')
        self.nodes += 1
        if self.depth > canonical.MAX_DEPTH or self.nodes > canonical.MAX_NODES:
            _fail('', 'YAML tree limit', err.E_BUDGET_EXCEEDED)
        self.depth += 1
        node = super().compose_node(parent, index)
        self.depth -= 1
        return node


# Inspect scalar spellings before conversion: PyYAML accepts -0, sexagesimal
# integers and octal, and resolves some exponent spellings as strings.
_DECIMAL = re.compile(r'0|-?[1-9][0-9]*')
_NUMBER = re.compile(r'[+-]?(?:(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9_]+)(?:e[+-]?[0-9_]+)?'
                     r'|\.?inf(?:inity)?|\.?nan)', re.I)


def _from_node(node, path):
    if isinstance(node, yaml.MappingNode):
        result = {}
        for key, value in node.value:
            name = _from_node(key, path)
            if type(name) is not str or name == '<<':
                _fail(path, 'expected string key, not a merge key')
            p = child(path, name)
            if name in result:
                _fail(p, 'duplicate key')
            result[name] = _from_node(value, p)
        return result
    if isinstance(node, yaml.SequenceNode):
        return [_from_node(v, child(path, i)) for i, v in enumerate(node.value)]
    if not isinstance(node, yaml.ScalarNode):
        _fail(path, 'expected a single YAML document')
    text = node.value
    if node.style is not None:
        return text
    if node.tag.endswith(':int') and len(text) <= 20 and _DECIMAL.fullmatch(text):
        return int(text)
    if node.tag.endswith(':bool'):
        # Keep identifiers like on/off and yes/no as strings.
        if text.lower() in ('true', 'false'):
            return text.lower() == 'true'
        return text
    if node.tag.endswith(':str') and not _NUMBER.fullmatch(text):
        return text
    _fail(path, 'expected text, boolean or canonical decimal integer')


def _parse(source):
    try:
        if type(source) in (str, bytes):
            if (len(source) > canonical.MAX_BYTES or
                    type(source) is str and len(source.encode()) > canonical.MAX_BYTES):
                _fail('', 'source byte limit', err.E_BUDGET_EXCEEDED)
            text = source.decode('utf-8') if type(source) is bytes else source
            return _from_node(yaml.compose(text, Loader=_Loader), '')
        if type(source) is not dict:
            _fail('', 'expected dict or UTF-8 YAML')
        return source
    except VerifierError:
        raise
    except (yaml.YAMLError, ValueError, OverflowError):
        _fail('', 'invalid UTF-8 YAML')
    except RecursionError:
        _fail('', 'YAML nesting limit', err.E_BUDGET_EXCEEDED)


def _check_tree(value, stage='schema', path=''):
    try:
        canonical.canonical_bytes(value)
    except VerifierError as exc:
        raise VerifierError(*(Diagnostic(stage, path + d.path, d.code, d.message)
                              for d in exc.diagnostics)) from None


def _text(value, path):
    if type(value) is not str or not value.strip():
        _fail(path, 'expected nonempty text')


def _int(value, path):
    if type(value) is not int:
        _fail(path, 'expected integer')


def _bool(value, path):
    if type(value) is not bool:
        _fail(path, 'expected boolean')


def _enum(*choices):
    def check(value, path):
        if value not in choices:
            _fail(path, 'expected one of ' + ', '.join(choices))
    return check


def _pattern(pattern):
    regex = re.compile(pattern)

    def check(value, path):
        if type(value) is not str or not regex.fullmatch(value):
            _fail(path, 'invalid name or version')
    return check


_PACKAGE = r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*'
_SYMBOL = r'[A-Za-z][A-Za-z0-9_]{0,63}'
_VERSION = r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}'
_package_id = _pattern(r'(?=.{1,192}$)' + _PACKAGE)
_name = _pattern(_SYMBOL)
_version = _pattern(_VERSION)
_ref = _pattern(rf'(?:{_PACKAGE}\.)?{_SYMBOL}')
_contract_ref = _pattern(rf'(?:{_PACKAGE}\.)?{_SYMBOL}(?:@{_VERSION})?')


def _array(item, *, size=None, nonempty=False):
    def check(value, path):
        if type(value) is not list or (size is not None and len(value) != size) or (nonempty and not value):
            _fail(path, 'invalid array or length')
        for i, entry in enumerate(value):
            item(entry, child(path, i))
    return check


def _object(value, path):
    if type(value) is not dict:
        _fail(path, 'expected object')
    for key in value:
        if key.lower() in ('grant', 'grants', 'grant_id', 'out_grant', 'in_grant', 'capability_grant',
                           'capability_grants', 'capabilitygrant', 'capabilitygrants', 'issuer',
                           'signature', 'proof', 'grant_digest'):
            _fail(child(path, key), 'authors cannot issue grants', err.E_CAPABILITY_UNGRANTED)


def _mapping(item):
    def check(value, path):
        _object(value, path)
        for key, entry in value.items():
            p = child(path, key)
            _name(key, p)
            item(entry, p)
    return check


def _record(required, **optional):
    fields = {**required, **optional}

    def check(value, path):
        _object(value, path)
        for key, entry in value.items():
            p = child(path, key)
            if key not in fields:
                _fail(p, 'unknown field')
            fields[key](entry, p)
        for key in required:
            if key not in value:
                _fail(child(path, key), 'missing field')
    return check


def _scalar(value, path):
    if type(value) not in (int, bool):
        _text(value, path)


def _amount(value, path):
    if type(value) is dict:
        _record({'param': _name})(value, path)
    else:
        _int(value, path)


def _parameter_value(spec, value, path, fail=_fail):
    kind = spec['type']
    if kind == 'Integer':
        if type(value) is not int or not spec.get('min', value) <= value <= spec.get('max', value):
            fail(path, 'expected integer within parameter bounds')
    elif kind == 'Boolean':
        if type(value) is not bool:
            fail(path, 'expected boolean parameter')
    elif type(value) is not str or not value.strip():
        fail(path, 'expected nonempty string parameter')


def _parameter(value, path):
    _record({'type': _enum('Integer', 'Boolean', 'String', 'Text')}, min=_int, max=_int,
            default=_scalar, overridable=_bool)(value, path)
    if value['type'] != 'Integer' and ('min' in value or 'max' in value):
        _fail(path, 'only integers have min/max')
    if 'min' in value and 'max' in value and value['min'] > value['max']:
        _fail(path, 'reversed parameter bounds')
    if 'default' in value:
        _parameter_value(value, value['default'], child(path, 'default'))


def _state(value, path):
    if type(value) is not list or len(value) != 3:
        _fail(path, 'expected [min, max, name]')
    _int(value[0], path + '/0')
    _int(value[1], path + '/1')
    _name(value[2], path + '/2')


_names = _array(_name)
_level = _enum('isolated', 'contextual')
_limits = _record({}, max_depth=_amount, max_nodes=_amount, max_bytes=_amount, max_hops=_amount,
                  max_visited_nodes=_amount, max_steps=_amount, max_unpacked_bytes=_amount,
                  max_output_tokens=_amount, timeout_ms=_amount)
_metric_fields = {
    'Counter': _record({'id': _name, 'type': _name, 'initial': _amount}, unit=_name),
    'Gauge': _record({'id': _name, 'type': _name, 'initial': _amount, 'min': _amount, 'max': _amount}, unit=_name),
    'IntegratedCounter': _record({'id': _name, 'type': _name, 'axis': _ref, 'source': _ref,
                                  'weight_expr': _scalar}, unit=_name),
    'Derived': _record({'id': _name, 'type': _name, 'target': _ref, 'expr': _scalar, 'states': _array(_state)},
                       axis=_ref, fields=_names, unit=_name),
}


def _metric(value, path):
    _object(value, path)
    _enum(*_metric_fields)(value.get('type'), path + '/type')
    _metric_fields[value['type']](value, path)


_lod = _record({'name': _name, 'cost': _amount, 'fields': _names})
_projection = _record({'id': _name, 'lod_levels': _array(_lod), 'anonymize_unidentified': _bool},
                      direction=_enum('inbound', 'outbound'), limits=_limits, eligibility_expr=_scalar,
                      cost_unit=_name)
_arb = _record({'id': _name, 'capacity_metric': _ref, 'mode': _name, 'score_expr': _scalar},
               preempt_threshold=_amount, release_to=_amount, request=_amount, remainder=_name)
_transition = {'metric': _ref, 'from': _name, 'to': _name}


def _policy(value, path):
    if type(value) is str:
        _name(value, path)
    else:
        _record({}, kind=_name, mode=_name, strategy=_name, link_edge=_ref, conflict_edge=_ref,
                target_type=_ref, codec=_name, digest=_name, digest_field=_name,
                task=_ref, audit_tag=_ref)(value, path)


def _trigger(value, path):
    if type(value) is str:
        _name(value, path)
    elif type(value) is dict and value.get('kind') == 'transition':
        _record({'kind': _name, **_transition})(value, path)
    elif type(value) is dict and value.get('kind') == 'hysteresis':
        _record({'kind': _name, 'metric': _ref, 'start_above': _amount, 'stop_below': _amount})(value, path)
    elif type(value) is dict and value.get('kind') == 'frame':
        _record({'kind': _name, 'projection': _ref})(value, path)
    else:
        _record({'kind': _enum('explicit')})(value, path)


_transform = _record({'id': _name, 'op': _enum('Split', 'Merge', 'Redirect', 'Collapse', 'Expand')},
                     selector=_ref, policy=_policy, limits=_limits, conflict_edge=_ref, link_edge=_ref,
                     mode=_name, target_type=_ref, task=_ref, audit_tag=_ref, trigger=_trigger,
                     trigger_transition=_record(_transition), conservation=_names)


def _effect(value, path):
    if type(value) is dict and 'bind' in value:
        _record({'bind': _name, 'from_field': _name})(value, path)
        return
    if type(value) is dict and 'append_to' in value:
        _record({'append_to': _name, 'fields': _array(_name, nonempty=True), 'max_entries': _int})(value, path)
        return
    _record({}, transform=_ref, task=_ref)(value, path)
    if len(value) != 1:
        _fail(path, 'expected exactly one transform or task')


def _on_missing(value, path):
    if type(value) is dict and value.get('mode') == 'optional_degradable':
        _record({'mode': _name, 'fallback': _name})(value, path)
    else:
        _record({'mode': _enum('required')})(value, path)


_rule = _record({'id': _name, 'trigger': _trigger, 'effects': _array(_effect, nonempty=True)},
                guard_expr=_scalar, limits=_limits)
_task = _record({'id': _name, 'level': _level, 'contract_ref': _contract_ref}, projection=_ref,
                reducer=_ref, append_to=_name, limits=_limits, trigger=_trigger, trigger_expr=_scalar,
                audit_tags_allowed=_names, on_missing_host_cap=_on_missing)
_request = _record({'slot': _name, 'action': _enum('INGEST', 'PROJECT_OUT'), 'projection': _ref},
                   limits=_limits)
ATTACHMENTS = ('metrics', 'projections', 'arbitrations', 'transforms', 'rules', 'tasks')
_preset = _record({}, extends=_name, scope_kind=_name, params=_mapping(_scalar),
                  capability_requests=_array(_request),
                  **{prefix + kind: _array(_ref) for prefix in ('attach_', 'add_') for kind in ATTACHMENTS})
_imports = _array(_record({'package': _package_id, 'version': _version}))
_package = _record(
    {'api_version': _enum('package.manifest/1'), 'package': _record({'id': _package_id, 'version': _version})},
    imports=_imports, parameters=_mapping(_parameter), presets=_mapping(_preset), audit_tags=_names,
    types=_array(_record({'id': _name, 'kind': _enum('Node', 'Frame', 'Edge', 'AuditTag')})),
    slots=_array(_record({'id': _name, 'kind': _enum('Integer', 'Boolean', 'Selector', 'Managed', 'Text',
                                                    'FrameText', 'Journal')},
                         min=_int, max=_int, unit=_name, axis=_ref, max_utf8_bytes=_int)),
    contracts=_array(_record({'id': _name, 'level': _level})), channels=_array(_record({'id': _name})),
    prior_slots=_record({}, belief=_array(_name, size=1), entity_impression=_array(_name, size=3)),
    metrics=_array(_metric), projections=_array(_projection), arbitrations=_array(_arb),
    transforms=_array(_transform), rules=_array(_rule), semantic_tasks=_array(_task))


def _prior(value, path):
    if type(value) is dict and value.get('kind') == 'belief':
        _record({'kind': _name, 'text': _text})(value, path)
    else:
        _record({'kind': _enum('entity_impression'), 'name': _text, 'role': _text, 'impression': _text})(value, path)


_entity = _record({'id': _name, 'preset': _ref}, overrides=_mapping(_scalar), initial_priors=_array(_prior))
_constraints = _record({'max_depth': _int, 'max_nodes': _int, 'max_bytes': _int, 'allow_cycle': _bool})
_wire = _record({'channel': _ref, 'from_scope': _name,
                 'to_entity_slots': _array(_pattern(rf'{_SYMBOL}\.{_SYMBOL}'), nonempty=True),
                 'out_policy': _ref, 'valid_while_edge': _ref, 'constraints': _constraints})
_assembly = _record(
    {'api_version': _enum('story.assembly/1'), 'story': _record({'id': _name, 'version': _version})},
    imports=_imports, world_scopes=_array(_record({'id': _name, 'kind': _ref})),
    entities=_array(_entity), wiring=_array(_wire))


def _load(source, check):
    value = _parse(source)
    _check_tree(value)
    check(value, '')
    return deepcopy(value) if type(source) is dict else value


def load_package(source: dict | str | bytes) -> dict:
    return _load(source, _package)


def load_assembly(source: dict | str | bytes) -> dict:
    return _load(source, _assembly)
