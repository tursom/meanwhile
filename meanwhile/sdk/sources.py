"""Blueprint file formats shared by the authoring CLI and local pack discovery."""
from pathlib import Path

import yaml

from .mw import read_documents


class BlueprintLoader(yaml.SafeLoader):
    # YAML 1.2 keeps the blueprint reaction key `on` a string.
    def resolve(self, kind, value, implicit):
        tag = super().resolve(kind, value, implicit)
        if tag == 'tag:yaml.org,2002:bool' and value.lower() not in ('true', 'false'):
            return 'tag:yaml.org,2002:str'
        return tag


def read_document(path: Path) -> dict:
    return read_documents([path])[0]
