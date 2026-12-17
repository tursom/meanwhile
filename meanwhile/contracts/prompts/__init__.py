"""Compile trusted Markdown templates and render authorized scalar data."""

from .catalog import Catalog, PromptError
from .rendering import render

__all__ = ['Catalog', 'PromptError', 'render']
