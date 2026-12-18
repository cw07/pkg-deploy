import subprocess
from unittest.mock import patch

import pytest

from pkg_deploy.build import StandardBuildStrategy
from pkg_deploy.deploy import PackageDeploy
from pkg_deploy.upload import TwineUpload


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "demo project"
    (root / "demo_pkg").mkdir(parents=True)
    (root / "demo_pkg" / "__init__.py").write_text("version = '1.0.0'")
    (root / "pyproject.toml").write_text(
        "[project]\nname = 'demo-pkg'\nversion = '1.0.0'\n"
        "[[tool.bumpversion.file]]\nfilename = 'demo_pkg/__init__.py'\n"
    )
    with patch.object(PackageDeploy, "check_require_package"):
        return PackageDeploy(["--project-dir", root.name, "--skip-git-status-check",
                              "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy"])


def test_git_paths_from_parent_directory(project, tmp_path):
    root = (tmp_path / "demo project").resolve()
    version = project.version_manager.bump_version("patch", dry_run=True)
    files = project.version_manager.touched_files
    paths = [str(root / "pyproject.toml"), str(root / "demo_pkg" / "__init__.py")]
    assert project.config.project_dir == root
    with patch("subprocess.check_output") as git, patch("subprocess.run"):
        project.git_push(project.config.project_dir, version, files)
        project.git_roll_back(project.config.project_dir, files)
    assert git.call_args_list[0].args[0] == ["git", "add", "--", *paths]
    assert git.call_args.args[0] == ["git", "restore", "--staged", "--worktree", "--", *paths]


@pytest.mark.parametrize("step", ["add", "commit", "tag -l", "tag -a", "push"])
def test_git_failure_after_upload_reports_actual_command(project, step, caplog):
    def run(cmd, **kwargs):
        if cmd[1:1 + len(step.split())] == step.split():
            raise subprocess.CalledProcessError(1, cmd, output=b"simulated failure")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    with (
        patch.object(StandardBuildStrategy, "build", return_value=True),
        patch.object(TwineUpload, "upload", return_value=True),
        patch("subprocess.run", side_effect=run),
        patch("subprocess.check_output", side_effect=run),
        patch.object(project, "git_roll_back") as rollback,
    ):
        assert project.deploy()
        rollback.assert_not_called()
    assert f"git {step}" in caplog.text
    assert "simulated failure" in caplog.text
    assert "already published" in caplog.text
    assert "exist locally only" not in caplog.text
    assert "git pull --rebase" not in caplog.text


@pytest.mark.parametrize("dry_run, expected", [(True, "1.0.0"), (False, "1.0.1")])
def test_only_matching_wheels_are_selected(project, dry_run, expected):
    project.version_manager.bump_version("patch", dry_run=dry_run)
    dist = project.config.project_dir / "dist"
    dist.mkdir()
    for name in ("demo_pkg-0.9.0-py3-none-any.whl", "bad.whl",
                 f"other_demo_pkg_tools-{expected}-py3-none-any.whl"):
        (dist / name).touch()
    with pytest.raises(ValueError, match="No wheel for demo-pkg"):
        TwineUpload.get_wheel_files(project.config)
    wheels = {f"demo_pkg-{expected}-{tag}-{tag}-win_amd64.whl" for tag in ("cp312", "cp313")}
    for name in wheels:
        (dist / name).touch()
    assert set(TwineUpload.get_wheel_files(project.config)) == wheels
