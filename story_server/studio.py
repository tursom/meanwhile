"""Branch-bound editor data and read-only turn settlement."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from author_contract import Draft as AuthorDraft
import scenes
import story
import timeline as tree
import views
from type_modules import reflect


class Studio(BaseModel):
    save: str
    branch: str
    node: int
    step: int
    version: str
    original_input: str | None = None
    snapshot: dict[str, Any]
    turn_schema: dict[str, Any]
    author_schema: dict[str, Any]
    queries: list[str]
    types: dict[str, Any]
    perceptions: dict[str, Any]
    panel: list[dict[str, Any]]
    rendered: str


class Preview(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    draft: dict[str, Any]
    version: str = Field(pattern='^[0-9a-f]{16}$')
    regenerate: bool = False


class Change(BaseModel):
    path: list[str]
    before: Any = None
    after: Any = None


class PreviewResult(BaseModel):
    version: str
    diff: list[Change]
    report: dict[str, Any]
    rendered: str
    player_rendered: str


def changes(before, after, path=()):
    """Keep arrays atomic and distinguish missing keys from explicit JSON nulls."""
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            child = (*path, key)
            if key not in before:
                yield {'path': list(child), 'after': after[key]}
            elif key not in after:
                yield {'path': list(child), 'before': before[key]}
            else:
                yield from changes(before[key], after[key], child)
    elif type(before) is not type(after) or before != after:
        yield {'path': list(path), 'before': before, 'after': after}


def read(db, path, branch, args, queries):
    head = tree.position(db, branch)[1]
    node, original_input = story.turn_base(db, head, args.regenerate)
    view = tree.reader(db, node)
    token = story.version(path, db, node, view.hot, args.regenerate, branch=branch)
    if args.draft is not None:
        story.check_turn(token, args.version, args.draft, original_input)
        state = view.full()
        after, report = story.preview_turn(state, args.draft, db=db, node=node, agent_version=token)
        interrupted = report.get('simulation', {}).get('status') == 'interrupted'
        return {'version': token, 'diff': list(changes(state, after)), 'report': report,
                'player_rendered': views.render(after, body=not interrupted),
                'rendered': story.render_turn(after, report.get('simulation', {}))}

    state = view.full()
    result = dict(save=path.stem, branch=branch, node=node, step=state['step'], version=token,
                  snapshot=state, rendered=views.render(state),
                  turn_schema=view.rules.schema('turn'), author_schema=AuthorDraft.model_json_schema(),
                  queries=list(queries), types=reflect(state), panel=story.panel(state),
                  perceptions={who: scenes.view(state, who) for who in state['characters']})
    if args.regenerate:
        result['original_input'] = original_input
    return result
