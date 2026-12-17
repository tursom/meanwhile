"""Read-only narrator guidance. The service binds the actual target separately."""

from .adapter import catalog, guide
from .plan import context_plan, help_plan, query_plan, stop
from .preview import preview_plan

__all__ = ['catalog', 'context_guide', 'help_guide', 'preview_guide', 'query_guide']


def _select(stage, selector, *args, **kwargs):
    try:
        plan = selector(*args, **kwargs)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        plan = stop(stage)
    return guide(plan)


def context_guide(state, *, mode, metadata, flags, regenerate=False):
    return _select('context', context_plan, state, mode=mode, metadata=metadata, flags=flags, regenerate=regenerate)


def help_guide(state, topic):
    return _select('help', help_plan, state, topic)


def preview_guide(report, *, director=False, regenerate=False):
    return _select('director' if director else 'preview', preview_plan, report, director=director, regenerate=regenerate)


def query_guide(command):
    return guide(query_plan(command))
