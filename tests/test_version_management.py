from pathlib import Path

import pytest
import tomlkit

from pkg_deploy.version_management import VersionManager


@pytest.mark.parametrize("newlines", [(b"\n", b"\n"), (b"\r\n", b"\r\n"), (b"\n", b"\r\n")])
def test_bump_preserves_additional_file_newlines(tmp_path, newlines):
    config = tomlkit.parse("""
        [project]
        version = "1.0.0"
        [[tool.bumpversion.file]]
        filename = "__init__.py"
    """)
    path = tmp_path / "__init__.py"
    original = b"# demo" + newlines[0] + b'__version__ = "1.0.0"' + newlines[1] + b"# end"
    path.write_bytes(original)

    VersionManager(tmp_path / "pyproject.toml", config).bump_version("patch")

    assert path.read_bytes() == original.replace(b"1.0.0", b"1.0.1")


def test_failed_write_keeps_all_attempted_files_for_rollback(tmp_path, monkeypatch):
    config = tomlkit.parse("""
        [project]
        version = "1.0.0"
        [[tool.bumpversion.file]]
        filename = "first.py"
        [[tool.bumpversion.file]]
        filename = "second.py"
        [[tool.bumpversion.file]]
        filename = "third.py"
    """)
    manager = VersionManager(tmp_path / "pyproject.toml", config)
    first, second, third = [tmp_path / name for name in ("first.py", "second.py", "third.py")]
    for path in (first, second, third):
        path.write_text("1.0.0", encoding="utf-8")

    write_text = Path.write_text

    def fail_second_write(path, content, **kwargs):
        if path == second:
            raise OSError("write failed")
        return write_text(path, content, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_second_write)
    with pytest.raises(OSError, match="write failed"):
        manager.bump_version("patch")

    assert first.read_text(encoding="utf-8") == "1.0.1"
    assert manager.touched_files == [manager.pyproject_path, first, second]
