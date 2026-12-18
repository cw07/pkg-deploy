import re
import tomlkit
import logging
import getpass
import argparse
import configparser
from pathlib import Path
from tomlkit.toml_document import TOMLDocument
from typing import NotRequired, Optional, TypedDict


logger = logging.getLogger(__name__)


def get_credentials(username: Optional[str] = None,
                    password: Optional[str] = None,
                    url: str = "",
                    is_pypi: bool = False
                    ) -> tuple[str, str]:
    is_pypi = "upload.pypi.org" in url or is_pypi
    if not username:
        if is_pypi:
            logger.info("For PyPI API tokens, use '__token__' as username")
            username = "__token__"
        else:
            username = input(f"Please enter username for {url}:").strip()

    if not username:
        raise ValueError("Username cannot be empty")

    logger.info(f"Using username: {username}")

    if not password:
        if is_pypi:
            password = getpass.getpass("PyPI API token: ")
        else:
            password = getpass.getpass(f"Please enter password for {url}:")

    if not password:
        raise ValueError("Password/Token cannot be empty")

    return username, password


def parse_prerelease(version: str):
    # Match the pattern: numbers.numbers.numbers + optional prerelease type + optional version
    # Only a / b / rc, matching validate_version_arg().
    pattern = r'^(\d+)\.(\d+)\.(\d+)(a|b|rc)?(\d*)$'
    match = re.match(pattern, version)

    if match:
        major = int(match.group(1))
        minor = int(match.group(2))
        patch = int(match.group(3))
        prerelease_type = match.group(4)  # None if no prerelease

        if prerelease_type and match.group(5):
            prerelease_version = int(match.group(5))
        elif prerelease_type:
            prerelease_version = 1
        else:
            prerelease_version = None

        return {
            'major': major,
            'minor': minor,
            'patch': patch,
            'prerelease_type': prerelease_type,
            'prerelease_version': prerelease_version,
            'has_prerelease': prerelease_type is not None
        }
    else:
        raise ValueError(f"Invalid version format: {version}")


class PyPIRCInfo(TypedDict):
    index_servers: NotRequired[list[str]]
    repositories: dict[str, dict[str, str]]


def get_pypirc_info() -> PyPIRCInfo:
    """
    Read and parse .pypirc file from user's home directory.
    Returns a dictionary with repository configurations; raises on any problem.
    """
    pypirc_path = Path.home() / '.pypirc'
    if not pypirc_path.exists():
        raise FileNotFoundError(f"No .pypirc file found at {pypirc_path}")

    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(pypirc_path)
    except configparser.Error as e:
        raise ValueError(f"Malformed .pypirc at {pypirc_path}: {e}") from e

    repositories = {
        section: {option: config.get(section, option) for option in config.options(section)}
        for section in config.sections()
        if section != 'distutils'
    }
    if not repositories:
        raise ValueError(f"No repositories configuration found in {pypirc_path}")

    pypirc_info: PyPIRCInfo = {'repositories': repositories}
    if config.has_section('distutils') and config.has_option('distutils', 'index-servers'):
        pypirc_info['index_servers'] = config.get('distutils', 'index-servers').split()
    return pypirc_info


def load_config(pyproject_path: Path) -> TOMLDocument:
    """load pyproject.toml"""
    if not pyproject_path.exists():
        raise FileNotFoundError(f"pyproject.toml not found at {pyproject_path}")

    with open(pyproject_path, "r", encoding="utf-8", newline="") as f:
        content = f.read()
    config = tomlkit.parse(content)
    return config


def save_config(config, pyproject_path: Path):
    with open(pyproject_path, 'w', encoding='utf-8', newline='') as f:
        f.write(tomlkit.dumps(config))


def validate_python_version_arg(value: str) -> str:
    if not re.fullmatch(r"3\.[1-9][0-9]*", value):
        raise argparse.ArgumentTypeError(f"Expected a Python version like 3.12, got {value!r}")
    return value


def validate_version_arg(value: str) -> str:
    """
    Custom argparse validator that checks if a version string conforms to SemVer.
    Returns the value if valid, raises an error otherwise.
    """
    version_pattern = re.compile(r"^\d+\.\d+\.\d+(a\d+|b\d+|rc\d+)?$")

    if not version_pattern.match(value):
        raise argparse.ArgumentTypeError(
            f"Invalid version format: '{value}'. Valid examples:\n"
            "  Final release: 1.2.0\n"
            "  Alpha release: 1.2.0a1\n"
            "  Beta release: 1.2.0b1\n"
            "  Release candidate: 1.2.0rc1"
        )
    return value
