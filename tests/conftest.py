import subprocess

import pytest

from pkg_deploy.deploy import PackageDeploy


@pytest.fixture
def commit_project(tmp_path):
    """Create a local HEAD from test files, including projects nested in the repo."""
    def commit():
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
        subprocess.run([
            "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.no-hooks",
            "commit", "-qm", "Initial revision",
        ], cwd=tmp_path, check=True)

    return commit


@pytest.fixture
def git_project(tmp_path, monkeypatch, commit_project):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo/__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    commit_project()
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    return ["--project-dir", str(tmp_path), "--skip-git-status-check"]
