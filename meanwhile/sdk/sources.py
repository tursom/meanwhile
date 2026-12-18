"""Blueprint file formats shared by the authoring CLI and local pack discovery."""
import json
from pathlib import Path

import yaml

from .mw import parse_mw


class BlueprintLoader(yaml.SafeLoader):
    # YAML 1.2 keeps the blueprint reaction key `on` a string.
    def resolve(self, kind, value, implicit):
        tag = super().resolve(kind, value, implicit)
        if tag == 'tag:yaml.org,2002:bool' and value.lower() not in ('true', 'false'):
            return 'tag:yaml.org,2002:str'
        return tag


def read_document(path: Path) -> dict:
    source = path.read_text(encoding='utf8')
    if path.suffix == '.mw':
        return parse_mw(source, filename=str(path))
    try:
        doc = json.loads(source) if path.suffix == '.json' else yaml.load(source, Loader=BlueprintLoader)
    except (ValueError, yaml.YAMLError) as exc:
        raise ValueError(f'{path}: {exc}') from exc
    if not isinstance(doc, dict) or not isinstance(doc.get('pack'), dict) or not isinstance(doc['pack'].get('id'), str):
        raise ValueError(f'{path}: expected a blueprint document with pack.id')
    return doc
