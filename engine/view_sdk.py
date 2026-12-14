"""Author-side convenience API. Only the compiled data is loaded during play."""

from pathlib import Path

from view_ir import Binding, Library, Package, Renderer, Widget


def field(name, **options):
    return Binding(field=name, **options)


class Module:
    def __init__(self, name, version, *, requires=None, requires_types=None):
        self.package = Package(ir='story.views/1', id=name, version=version, requires=requires or {},
                               requires_types=requires_types or {}, definitions=Library())

    def _add(self, group, name, value):
        key = f'{self.package.id}.{name}'
        library = self.package.definitions
        if any(key in getattr(library, table) for table in Library.model_fields):
            raise ValueError(f'视图重复定义：{key}')
        getattr(library, group)[key] = value
        return key

    def renderer(self, name, **options):
        return self._add('renderers', name, Renderer(**options))

    def widget(self, name, **options):
        return self._add('widgets', name, Widget(**options))

    def block(self, name, style):
        return self._add('blocks', name, style)

    def compile(self, path=None):
        package = Package.model_validate(self.package.model_dump())
        if path is not None:
            Path(path).write_text(package.model_dump_json(indent=2, exclude_defaults=True) + '\n', encoding='utf-8')
        return package.model_dump(mode='json', exclude_defaults=True)
