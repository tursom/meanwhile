"""Python model, narrative and receipt adapters for the native turn kernel."""

from copy import deepcopy
from dataclasses import dataclass, field

from contracts import TurnInput, for_registry
import narrative
import rewriting
from simulation import InterruptedDraft
import views
import worldgraph


@dataclass
class Turn:
    graph: worldgraph.WorldGraph
    state: dict
    request: TurnInput
    count_turn: bool
    interrupted_draft: bool
    computed: set = field(default_factory=set)
    effects: list = field(default_factory=list)
    recorder: object | None = None
    actions: rewriting.Plan = field(init=False)
    identities: dict = field(init=False)

    @property
    def previous(self):
        return self.graph._facts

    def writes(self):
        writes = {}
        for owner, name in self.computed:
            writes.setdefault(owner, set()).add(name)
        for effect in self.effects:
            writes.setdefault(effect['actor'], set()).add(effect['field'])
        return writes

    @property
    def utterances(self):
        return self.actions.utterances if hasattr(self, 'actions') else {}


def workspace(graph, mutation, count_turn, recorder):
    previous = graph._facts
    request = for_registry(previous['definitions']).turn.model_validate(mutation)
    state = deepcopy({**previous, 'turn': {}})
    return Turn(graph, state, request, count_turn, isinstance(mutation, InterruptedDraft), recorder=recorder)


def render(turn):
    narrative.resolve_utterances(turn.state, turn.utterances)
    narrative.settle(turn.state, views.blocks_for_turn(turn.state, turn.request))


def result(turn, graph, report):
    graph.gc_report = report
    graph.utterances = turn.utterances
    graph.observations = turn.actions.observations if hasattr(turn, 'actions') else {}
    graph.rule_effects = turn.effects
    graph.dirty = frozenset(worldgraph._changed(turn.previous, graph._facts))
    return graph
