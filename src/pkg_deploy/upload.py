import os
import sys
import logging
import subprocess
from pathlib import Path
from abc import ABC, abstractmethod
from packaging.version import Version
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

from .utils import load_config
from .build import DeployConfig


logger = logging.getLogger(__name__)


class Upload(ABC):
    """Upload strategy: hand the built wheels to an index."""

    @abstractmethod
    def upload(self, config: DeployConfig, wheel_files: list[Path]) -> bool:
        """Raise on local preparation errors; False means the remote result is uncertain."""
        pass


class TwineUpload(Upload):
    """Upload the wheels with twine; works for PyPI and private indexes alike."""

    @staticmethod
    def get_wheel_files(config: DeployConfig) -> list[str]:
        # A dry run builds the current version, not the proposed bump.
        expected_name = canonicalize_name(config.package_name)
        project = load_config(config.pyproject_path)["project"].unwrap()
        expected_version = Version(str(project["version"]))
        wheel_files = []
        dist_dir = config.project_dir / 'dist'
        for binary in dist_dir.glob("*.whl"):
            if not binary.is_file():
                continue
            try:
                name, version, _, _ = parse_wheel_filename(binary.name)
            except InvalidWheelFilename:
                logger.warning(f"Skipping invalid wheel filename: {binary.name}")
                continue
            if name == expected_name and version == expected_version:
                wheel_files.append(binary.name)

        if not wheel_files:
            raise ValueError(f"No wheel for {expected_name}=={expected_version} under {dist_dir}")
        else:
            logger.info(f"Built {len(wheel_files)} wheel files: {wheel_files}")
            for file in wheel_files:
                file_path = dist_dir / file
                size_bytes = file_path.stat().st_size
                size_mb = size_bytes / (1024 * 1024)
                logger.info(f"Found valid package wheel: {file} ({size_mb:.2f} MB)")
        return wheel_files

    def upload(self, config: DeployConfig, wheel_files: list[Path]) -> bool:
        target = config.repository_name or config.repository_url
        if config.dry_run:
            logger.info(f"DRY RUN: Would upload {wheel_files} to {target}")
            return True

        cmd = [sys.executable, "-m", "twine", "upload", "--disable-progress-bar", "--verbose"]
        cmd.extend(str(wheel_file) for wheel_file in wheel_files)
        # Pin the target even for PyPI so TWINE_REPOSITORY_URL cannot redirect the upload.
        assert config.repository_url is not None
        cmd.extend(["--repository-url", config.repository_url])

        # Credentials go through TWINE_USERNAME / TWINE_PASSWORD, never argv.
        env = os.environ.copy()
        if config.username:
            env["TWINE_USERNAME"] = config.username
        if config.password:
            env["TWINE_PASSWORD"] = config.password

        logger.info(f"Running: {' '.join(cmd)}")
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        except (FileNotFoundError, PermissionError):
            raise  # Twine could not be started.
        except (Exception, KeyboardInterrupt) as e:
            logger.error(f"Twine upload unconfirmed for {wheel_files}: {e}")
            return False
        if result.returncode != 0:
            logger.error(f"Twine upload failed for {wheel_files}.\nstdout: {result.stdout}\nstderr: {result.stderr}")
            return False
        logger.info(f"Package uploaded to {target} successfully")
        return True
