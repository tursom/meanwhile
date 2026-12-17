"""The standalone narrator's versioned template and operation vocabulary."""
from pathlib import Path
from typing import Literal

from pydantic import Field

from meanwhile.contracts.protocol import DTO

ROOT = Path(__file__).parent
STORY_QUERIES = ('scene', 'map', 'cast', 'show', 'panel', 'player', 'graph', 'types',
                 'views', 'history', 'branches', 'tree', 'diff')

# Only explicitly reviewed constraints may accompany a commit hint. Presence
# in the template directory alone must never authorize that hint.
COMMIT_CONSTRAINTS = (
    'narration.control', 'narration.material', 'narration.view', 'authoring.status',
    'cognition.memory', 'cognition.layered', 'cognition.matters', 'cognition.relevant',
    'cognition.speech', 'cognition.recognition', 'simulation.resources',
    'simulation.regenerate', 'simulation.switch', 'simulation.results', 'building.ticket',
    'interaction.transfer', 'interaction.transfer_review', 'simulation.no_actions',
)


class Reply(DTO):
    action_id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')
    source_matches: bool


class Envelope(DTO):
    protocol: Literal['building/1']
    draft: dict
    replies: dict[str, Reply] = Field(default_factory=dict, max_length=32)
    ticket: str | None = Field(None, pattern=r'^[a-f0-9]{64}$')
