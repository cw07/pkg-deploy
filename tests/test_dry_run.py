from unittest.mock import patch

import pytest

from pkg_deploy.build import StandardBuildStrategy
from pkg_deploy.deploy import PackageDeploy, parse_args
from pkg_deploy.upload import TwineUpload


@pytest.mark.parametrize("args", [
    [],
    ["-rn", "pypi", "-ru", "https://example.invalid/"],
    ["--repository-url", "https://example.invalid/", "--repository-name", "private", "--dry-run"],
])
def test_requires_exactly_one_repository(args):
    with pytest.raises(SystemExit) as error:
        parse_args(args)
    assert error.value.code == 2


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "demo").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    return ["--project-dir", str(tmp_path), "--skip-git-status-check"]


@pytest.mark.parametrize("repo", [["-rn", "pypi"], ["-rn", "private"], ["-ru", "https://example.invalid/"]])
@pytest.mark.parametrize("discard", [[], ["--discard-version-bump"]])
def test_dry_run_skips_credentials_and_git(project, repo, discard, tmp_path, caplog):
    caplog.set_level("INFO")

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
    assert "DRY RUN: Would bump version to: 1.0.1" in caplog.messages
    assert "Version bumped from" not in caplog.text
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


@pytest.mark.parametrize("repo, args, expected", [
    ("private", ["-u", "cli-user", "-p", "cli-pass"], ("cli-user", "cli-pass")),
    ("private", ["-u", "cli-user"], ("cli-user", "file-pass")),
    ("private", ["-p", "cli-pass"], ("file-user", "cli-pass")),
    ("pypi", ["-p", "cli-pass"], ("__token__", "cli-pass")),
])
def test_named_repository_credential_priority(project, repo, args, expected):
    entry = {"password": "file-pass"}
    if repo == "private":
        entry.update(repository="https://example.invalid/", username="file-user")
    with (
        patch("pkg_deploy.deploy.get_pypirc_info", return_value={"repositories": {repo: entry}}),
        patch("builtins.input") as username,
        patch("getpass.getpass") as password,
    ):
        config = PackageDeploy([*project, "-rn", repo, *args]).config
    assert (config.username, config.password) == expected
    username.assert_not_called()
    password.assert_not_called()


def test_named_repository_prompts_only_for_missing_password(project):
    entry = {"repository": "https://example.invalid/"}
    with (
        patch("pkg_deploy.deploy.get_pypirc_info", return_value={"repositories": {"private": entry}}),
        patch("builtins.input") as username,
        patch("getpass.getpass", return_value="prompted") as password,
    ):
        config = PackageDeploy([*project, "-rn", "private", "-u", "cli-user"]).config
    assert (config.username, config.password) == ("cli-user", "prompted")
    username.assert_not_called()
    password.assert_called_once()


def test_pypirc_password_preserves_percent_signs(project, tmp_path):
    (tmp_path / ".pypirc").write_text(
        "[private]\nrepository = https://example.invalid/\nusername = demo\npassword = abc%123%%\n"
    )
    with patch("pkg_deploy.utils.Path.home", return_value=tmp_path):
        deploy = PackageDeploy([*project, "-rn", "private"])
    assert deploy.config.password == "abc%123%%"


def test_real_upload_still_discards_bump_when_requested(project):
    deploy = PackageDeploy([*project, "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy",
                            "--discard-version-bump"])
    with patch.object(StandardBuildStrategy, "build", return_value=True), patch.object(TwineUpload, "upload", return_value=True):
        with patch.object(deploy, "git_roll_back") as rollback, patch.object(deploy, "git_push") as push:
            assert deploy.deploy()
            rollback.assert_called_once_with(deploy.config.project_dir, [deploy.config.pyproject_path])
            push.assert_not_called()


@pytest.mark.parametrize("repository, expected", [
    ("https://configured.invalid/upload/", "https://configured.invalid/upload/"),
    (None, "https://upload.pypi.org/legacy/"),
])
def test_pypi_upload_pins_url_despite_twine_environment(project, monkeypatch, repository, expected):
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://env.invalid/upload/")
    with (
        patch("pkg_deploy.deploy.get_pypirc_info") as pypirc,
        patch("pkg_deploy.deploy.get_credentials", return_value=("__token__", "dummy")),
        patch.object(TwineUpload, "get_wheel_files", return_value=["demo.whl"]),
        patch("pkg_deploy.upload.subprocess.run") as run,
    ):
        if repository:
            pypirc.return_value = {"repositories": {"pypi": {"repository": repository, "password": "dummy"}}}
        else:
            pypirc.side_effect = FileNotFoundError
        config = PackageDeploy([*project, "-rn", "pypi"]).config
        run.return_value.returncode = 0
        assert TwineUpload().upload(config, config.project_dir / "dist")
    cmd = run.call_args.args[0]
    assert cmd[cmd.index("--repository-url") + 1] == expected
