"""Shared vocabulary for properties, independent of storage and rendering."""

from typing import Annotated, Literal

from pydantic import Field


GROUPS = {'character': 'core.Character', 'relationship': 'social.Relationship', 'scene': 'spatial.Scene',
          'item': 'core.Item', 'passage': 'spatial.Passage', 'world': 'core.World'}


Audience = Literal['hidden', 'self', 'public', 'observable', 'source', 'target', 'endpoints']
Importance = Literal['critical', 'high', 'normal', 'low', 'none']
Label = Annotated[str, Field(pattern=r'^[^\r\n\t]*\S[^\r\n\t]*$', max_length=32)]
Unit = Annotated[str, Field(pattern=r'^[^\r\n\t]*\S[^\r\n\t]*$', max_length=12)]
