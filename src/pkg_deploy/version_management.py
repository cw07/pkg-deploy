import logging
from pathlib import Path
from tomlkit.items import Table
from tomlkit import TOMLDocument
from typing import Optional, cast

from .utils import parse_prerelease, load_config, save_config


logger = logging.getLogger(__name__)


class VersionManager:
    """Version Manager"""

    def __init__(self, pyproject_path: Path, toml_config: TOMLDocument):
        self.pyproject_path = pyproject_path
        self.toml_config = toml_config
        self.project = cast(Table, toml_config["project"])
        # Files for the release commit or the dry-run Git preview.
        self.touched_files: list[Path] = []

    def get_current_version(self) -> str:
        return str(self.project['version'])

    # Pre-release stages in ascending order. A bump may only move forward through them.
    _PRERELEASE_STAGES = {'alpha': 'a', 'beta': 'b', 'rc': 'rc'}
    _STAGE_ORDER = ['a', 'b', 'rc']

    @staticmethod
    def resolve_new_version(current_version: str, version_type: str) -> str:
        """Compute the next version.

        Rules:
          final   + patch/minor/major -> ordinary bump            1.2.4    -> 1.2.5
          final   + alpha/beta/rc     -> next patch, new cycle    1.2.4    -> 1.2.5a1
          pre     + same stage        -> increment                1.2.5a1  -> 1.2.5a2
          pre     + later stage       -> switch, reset to 1       1.2.5a2  -> 1.2.5b1
          pre     + earlier stage     -> error                    1.2.5rc1 -> alpha: refused
          pre     + patch             -> finalise (drop suffix)   1.2.5rc1 -> 1.2.5
          pre     + minor/major       -> abandon cycle, bump      1.2.5rc1 -> 1.3.0
        A pre-release must sit on a version that has not shipped yet, because PEP 440
        sorts 1.2.4a1 BEFORE 1.2.4 - publishing it after 1.2.4 would be invisible to pip.
        """
        info = parse_prerelease(current_version)
        major, minor, patch = info['major'], info['minor'], info['patch']
        stage, number = info['prerelease_type'], info['prerelease_version']

        if version_type == 'patch':
            if stage is None:
                patch += 1
            stage = None
        elif version_type == 'minor':
            minor, patch, stage = minor + 1, 0, None
        elif version_type == 'major':
            major, minor, patch, stage = major + 1, 0, 0, None
        elif version_type in VersionManager._PRERELEASE_STAGES:
            wanted = VersionManager._PRERELEASE_STAGES[version_type]
            order = VersionManager._STAGE_ORDER
            if stage is None:
                patch += 1
                stage, number = wanted, 1
            elif stage == wanted:
                number += 1
            elif order.index(wanted) > order.index(stage):
                stage, number = wanted, 1
            else:
                raise ValueError(
                    f"Cannot go from {current_version} to {version_type}: pre-release stages "
                    f"only move forward (alpha -> beta -> rc). Use --new-version to force a value."
                )
        else:
            raise ValueError(f"Invalid version type: {version_type}")

        return f"{major}.{minor}.{patch}" + (f"{stage}{number}" if stage else "")

    def bump_version(self, version_type: str, new_version: Optional[str]=None, dry_run: bool = False) -> str:
        current_version = self.get_current_version()
        if new_version is None:
            new_version = self.resolve_new_version(current_version, version_type)

        self.touched_files = [self.pyproject_path]
        if not dry_run:
            self.project['version'] = new_version
            save_config(self.toml_config, self.pyproject_path)
        self.update_bumpversion_files(current_version, new_version, dry_run)

        if not dry_run:
            logger.info("Version bumped from %s to %s in %s", current_version, new_version, self.pyproject_path)
        return new_version

    def update_bumpversion_files(self, current_version: str, new_version: str, dry_run: bool = False) -> None:
        """Track and update the matching files listed under [tool.bumpversion.file]."""
        bumpversion_config = self.toml_config.get('tool', {}).get('bumpversion', {})
        files = bumpversion_config.get('file', [])
        if isinstance(files, dict):
            files = [files]

        for file_config in files:
            filename = file_config.get('filename')
            if not filename:
                logger.warning("Skipping bumpversion file entry with no 'filename'")
                continue
            if filename == "pyproject.toml":
                continue
            search = file_config.get('search', '{current_version}')
            replace = file_config.get('replace', '{new_version}')

            # Entries are relative to the project, not to wherever pkg-deploy was launched.
            root = self.pyproject_path.parent
            file_path = (root / filename).resolve()
            if not file_path.is_relative_to(root.resolve()):
                raise ValueError(f"Version file must be inside the project directory: {filename}")
            if not file_path.exists():
                logger.warning(f"File {filename} not found, skipping.")
                continue

            with file_path.open('r', encoding='utf-8', newline='') as f:
                content = f.read()
            old_str = search.format(current_version=current_version)
            new_str = replace.format(new_version=new_version)
            if old_str not in content:
                logger.warning(f"Search pattern '{old_str}' not found in {filename}, skipping.")
                continue

            self.touched_files.append(file_path)
            if not dry_run:
                file_path.write_text(content.replace(old_str, new_str), encoding='utf-8', newline='')
                logger.info(f"Updated {filename}: '{old_str}' -> '{new_str}'")
