"""Add runtime assets to wheels without generating files in the source package."""
from pathlib import Path
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildWithResources(build_py):
    def run(self):
        super().run()
        if self.editable_mode:
            return  # Editable installs use the source directories directly.
        resources = Path(self.build_lib) / 'meanwhile' / 'resources'
        for name, root, patterns in (
            ('packs', Path('packs'), ('*/*/blueprint.mw', '*/*/blueprint.yaml', '*/*/studio.yaml',
                                      '*/*/views/*/manifest.json', '*/*/views/*/index.html')),
            ('studio', Path('web/dist'), ('index.html', 'assets/*.js', 'assets/*.css')),
        ):
            # Never carry a previous build's hashed JS or removed blueprints forward.
            dest = resources / name
            if dest.exists():
                shutil.rmtree(dest)
            for pattern in patterns:
                for path in root.glob(pattern):
                    path.resolve().relative_to(root.resolve())
                    target = dest / path.relative_to(root)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    self.copy_file(str(path), str(target))


setup(cmdclass={'build_py': BuildWithResources})
