import shutil
import subprocess
import tomllib
from unittest.mock import patch

import pytest

from pkg_deploy.build import StandardBuildStrategy
from pkg_deploy.deploy import PackageDeploy, main


WHEELS = ["demo-1.0.1-cp312-cp312-win_amd64.whl", "demo-1.0.1-cp313-cp313-win_amd64.whl"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "demo").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    return ["--project-dir", str(tmp_path), "--skip-git-status-check",
            "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy"]


def build_wheels(config, toml):
    dist = config.project_dir / "dist"
    dist.mkdir()
    (config.project_dir / "build").mkdir()
    for name in WHEELS:
        (dist / name).write_bytes(b"original wheel")
    return True


@pytest.mark.parametrize("outcome", [
    subprocess.CompletedProcess([], 1, "first wheel uploaded", "second wheel failed"),
    TimeoutError("response lost"),
    KeyboardInterrupt(),
])
@pytest.mark.parametrize("discard", [[], ["--discard-version-bump"]])
def test_unconfirmed_upload_preserves_release(project, tmp_path, caplog, outcome, discard):
    with (
        patch.object(StandardBuildStrategy, "build", side_effect=build_wheels),
        patch("subprocess.run", side_effect=[outcome]) as twine,
        patch.object(PackageDeploy, "git_roll_back") as rollback,
        patch.object(PackageDeploy, "git_push") as push,
        pytest.raises(SystemExit) as error,
    ):
        main([*project, *discard])

    assert error.value.code == 1
    twine.assert_called_once()
    rollback.assert_not_called()
    push.assert_not_called()
    assert tomllib.loads((tmp_path / "pyproject.toml").read_text())["project"]["version"] == "1.0.1"
    assert not (tmp_path / "build").exists()
    for name in WHEELS:
        assert (tmp_path / "dist" / name).read_bytes() == b"original wheel"
        assert name in caplog.text
    assert "demo 1.0.1" in caplog.text
    assert "Check the remote repository" in caplog.text


@pytest.mark.parametrize("directory", ["dist", "build"])
def test_locked_directory_stops_before_bump(project, tmp_path, caplog, directory):
    deploy = PackageDeploy(project)
    path = tmp_path / directory
    path.mkdir()
    (path / "stale").touch()
    with (
        patch("pkg_deploy.deploy.shutil.rmtree", side_effect=PermissionError("locked")),
        patch.object(deploy.version_manager, "bump_version") as bump,
        patch.object(StandardBuildStrategy, "build") as build,
        patch.object(deploy, "git_roll_back") as rollback,
    ):
        assert not deploy.deploy()
    assert str(path) in caplog.text and "locked" in caplog.text
    bump.assert_not_called()
    build.assert_not_called()
    rollback.assert_not_called()


def test_cleanup_warning_does_not_interrupt_published_release(project, tmp_path, caplog):
    deploy = PackageDeploy(project)
    rmtree = shutil.rmtree

    def clean(path):
        if path == tmp_path / "build":
            raise PermissionError("locked")
        rmtree(path)

    with (
        patch.object(StandardBuildStrategy, "build", side_effect=build_wheels),
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)),
        patch("pkg_deploy.deploy.shutil.rmtree", side_effect=clean),
        patch.object(deploy, "git_push") as push,
        patch.object(deploy, "git_roll_back") as rollback,
    ):
        assert deploy.deploy()
    assert "locked" in caplog.text
    assert not (tmp_path / "dist").exists()
    push.assert_called_once()
    rollback.assert_not_called()


def test_cleanup_error_after_upload_failure_does_not_roll_back(project):
    deploy = PackageDeploy(project)
    with (
        patch.object(StandardBuildStrategy, "build", side_effect=build_wheels),
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "timeout")),
        patch.object(deploy, "cleanup_build_files", side_effect=OSError("cleanup failed")),
        patch.object(deploy, "git_roll_back") as rollback,
    ):
        assert not deploy.deploy()
        rollback.assert_not_called()


@pytest.mark.parametrize("build", [False, True])
def test_failure_before_upload_still_rolls_back(project, build):
    deploy = PackageDeploy(project)
    # A successful build with no wheel also fails before Twine starts.
    with (
        patch.object(StandardBuildStrategy, "build", return_value=build),
        patch("subprocess.run") as twine,
        patch.object(deploy, "git_roll_back") as rollback,
    ):
        assert not deploy.deploy()
        twine.assert_not_called()
        rollback.assert_called_once_with(deploy.config.project_dir, [deploy.config.pyproject_path])
