"""The Cython build writes its own setup.py from pyproject.toml. These tests pin
what that file must carry so a field added to pyproject cannot be silently
dropped from the wheel metadata."""
import ast
import runpy
from pathlib import Path
from unittest.mock import patch

import pytest
import tomlkit

from pkg_deploy.build import CythonBuildStrategy, DeployConfig
from pkg_deploy.utils import load_config
from pkg_deploy.version_management import VersionManager

PYPROJECT = """
[project]
name = "demo"
version = "1.2.3"
description = "demo package"
requires-python = ">=3.12"
dependencies = ["sqlalchemy", "asyncpg"]

[project.optional-dependencies]
clickhouse = ["clickhouse-connect[async]>=1.0,<2.0"]
mssql = ["pyodbc", "aioodbc"]
all = ["demo[clickhouse,mssql]"]
"""


def _config(tmp_path: Path) -> DeployConfig:
    (tmp_path / "src" / "demo").mkdir(parents=True)
    (tmp_path / "src" / "demo" / "__init__.py").write_text("")
    return DeployConfig(
        package_name="demo",
        project_dir=tmp_path,
        package_dir=tmp_path / "src" / "demo",
        source_root="src",
        pyproject_path=tmp_path / "pyproject.toml",
        version_type="patch",
        new_version="1.2.3",
        use_cython=True,
        use_cibuildwheel=False,
        use_minifier=False,
        repository_name="pypi",
    )


def _generate(tmp_path: Path, pyproject: str = PYPROJECT) -> tuple[str, ast.Module]:
    CythonBuildStrategy.create_setup_py_for_cython(_config(tmp_path), tomlkit.parse(pyproject))
    source = (tmp_path / "setup.py").read_text(encoding="utf-8")
    return source, ast.parse(source)


def _setup_kwargs(tree: ast.Module) -> dict:
    """The keyword arguments of the single setup(...) call, as Python values."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "setup":
            values = {}
            for kw in node.keywords:
                try:
                    values[kw.arg] = ast.literal_eval(kw.value)
                except ValueError:
                    # e.g. ext_modules=ext_modules, a name bound earlier in the file
                    continue
            return values
    raise AssertionError("no setup() call in generated setup.py")


@pytest.mark.parametrize("minify", [False, True])
def test_cython_defaults_only_in_build_system(tmp_path, minify):
    config = _config(tmp_path)
    config.use_minifier = minify
    config.pyproject_path.write_text(PYPROJECT, encoding="utf-8")
    doc = load_config(config.pyproject_path)
    CythonBuildStrategy.prepare_pyproject_for_cython_build(config, doc)
    CythonBuildStrategy.create_setup_py_for_cython(config, doc)

    expected = ["setuptools", "Cython>=3.3.0"]
    if minify:
        expected.append("python-minifier")
    assert load_config(config.pyproject_path)["build-system"]["requires"] == expected
    assert "setup_requires" not in (tmp_path / "setup.py").read_text(encoding="utf-8")


def test_cython_matches_build_requirements_by_normalized_name(tmp_path):
    config = _config(tmp_path)
    config.use_minifier = True
    config.pyproject_path.write_text(
        PYPROJECT + '[build-system]\nrequires = ["setuptools-scm", "cython==3.1", "python_minifier==3.0"]\n'
    )
    doc = load_config(config.pyproject_path)
    CythonBuildStrategy.prepare_pyproject_for_cython_build(config, doc)

    assert load_config(config.pyproject_path)["build-system"]["requires"] == [
        "setuptools-scm", "cython==3.1", "python_minifier==3.0", "setuptools",
    ]


def test_dependencies_become_install_requires(tmp_path):
    _, tree = _generate(tmp_path)
    assert _setup_kwargs(tree)["install_requires"] == ["sqlalchemy", "asyncpg"]


def test_optional_dependencies_become_extras_require(tmp_path):
    _, tree = _generate(tmp_path)
    assert _setup_kwargs(tree)["extras_require"] == {
        "clickhouse": ["clickhouse-connect[async]>=1.0,<2.0"],
        "mssql": ["pyodbc", "aioodbc"],
        "all": ["demo[clickhouse,mssql]"],
    }


def test_no_extras_when_pyproject_has_none(tmp_path):
    pyproject = PYPROJECT.split("[project.optional-dependencies]")[0]
    source, tree = _generate(tmp_path, pyproject)
    assert "extras_require" not in source
    assert "install_requires" in _setup_kwargs(tree)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("returncode", [0, 1])
def test_cython_snapshot_keeps_project_version_and_newlines(tmp_path, newline, dry_run, returncode):
    config = _config(tmp_path)
    config.dry_run = dry_run
    path = config.pyproject_path
    original = PYPROJECT.replace("\n", newline).encode("utf-8")
    path.write_bytes(original)
    doc = load_config(path)
    config.new_version = VersionManager(path, doc).bump_version("patch", dry_run=dry_run)
    expected = original if dry_run else original.replace(b"1.2.3", b"1.2.4")
    assert path.read_bytes() == expected

    with patch("pkg_deploy.build.subprocess.run") as run:
        run.return_value.returncode = returncode
        assert CythonBuildStrategy().build(config, doc) is (returncode == 0)
        run.assert_called_once()
    assert path.read_bytes().startswith(expected)
    assert "Cython>=3.3.0" in load_config(path)["build-system"]["requires"]


def test_minify_failure_restores_previous_and_current_sources(tmp_path, monkeypatch):
    config = _config(tmp_path)
    config.use_minifier = True
    files = [config.package_dir / name for name in ("one.py", "two.py")]
    originals = [b"value = 'one'\n", b"value = 'two'\r\n"]
    for path, content in zip(files, originals):
        path.write_bytes(content)
    CythonBuildStrategy.create_setup_py_for_cython(config, tomlkit.parse(PYPROJECT))

    monkeypatch.chdir(tmp_path)
    with patch("python_minifier.minify", side_effect=["x=1", SyntaxError("minify failed")]):
        with pytest.raises(SyntaxError, match="minify failed"):
            runpy.run_path("setup.py")

    assert [path.read_bytes() for path in files] == originals
