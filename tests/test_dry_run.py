from unittest.mock import patch

import pytest

from pkg_deploy.build import StandardBuildStrategy
from pkg_deploy.deploy import PackageDeploy
from pkg_deploy.upload import TwineUpload


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "demo").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    return ["--project-dir", str(tmp_path), "--skip-git-status-check"]


@pytest.mark.parametrize("repo", [["-rn", "pypi"], ["-rn", "private"], ["-ru", "https://example.invalid/"]])
@pytest.mark.parametrize("discard", [[], ["--discard-version-bump"]])
def test_dry_run_skips_credentials_and_git(project, repo, discard, tmp_path):
    def build(config, toml):
        dist = config.project_dir / "dist"
        dist.mkdir()
        (dist / "demo-1.0.0-py3-none-any.whl").touch()
        return True

    pyproject = tmp_path / "pyproject.toml"
    original = pyproject.read_bytes()
    with patch.object(PackageDeploy, "get_twine_upload_info") as credentials:
        deploy = PackageDeploy([*project, "--dry-run", *repo, *discard])
        credentials.assert_not_called()
    assert deploy.config.username is deploy.config.password is None
    with patch.object(StandardBuildStrategy, "build", side_effect=build), patch.object(deploy, "git_roll_back") as rollback:
        with patch("subprocess.run") as run, patch("subprocess.check_output") as git:
            assert deploy.deploy()
            run.assert_not_called()
            git.assert_not_called()
        rollback.assert_not_called()
    assert pyproject.read_bytes() == original
    assert not (tmp_path / "dist").exists()


@pytest.mark.parametrize("outcome", [False, RuntimeError("build failed"), True])
def test_failed_dry_run_never_rolls_back(project, outcome):
    # Returning True without producing a wheel fails the upload preview.
    deploy = PackageDeploy([*project, "-ru", "https://example.invalid/", "--dry-run"])
    with patch.object(StandardBuildStrategy, "build", side_effect=[outcome]):
        with patch.object(deploy, "git_roll_back") as rollback:
            assert not deploy.deploy()
            rollback.assert_not_called()


def test_real_upload_still_discards_bump_when_requested(project):
    deploy = PackageDeploy([*project, "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy",
                            "--discard-version-bump"])
    with patch.object(StandardBuildStrategy, "build", return_value=True), patch.object(TwineUpload, "upload", return_value=True):
        with patch.object(deploy, "git_roll_back") as rollback, patch.object(deploy, "git_push") as push:
            assert deploy.deploy()
            rollback.assert_called_once_with(deploy.config.project_dir, [deploy.config.pyproject_path])
            push.assert_not_called()
