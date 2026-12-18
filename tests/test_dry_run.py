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
    (tmp_path / "demo/__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    return ["--project-dir", str(tmp_path), "--skip-git-status-check"]


@pytest.mark.parametrize("repo", [["-rn", "pypi"], ["-rn", "private"], ["-ru", "https://example.invalid/"]])
@pytest.mark.parametrize("discard", [[], ["--discard-version-bump"]])
def test_dry_run_skips_credentials_and_git_writes(git_project, repo, discard, tmp_path, caplog):
    caplog.set_level("INFO")

    def build(config, toml):
        dist = config.project_dir / "dist"
        dist.mkdir()
        (dist / "demo-1.0.0-py3-none-any.whl").touch()
        return True

    pyproject = tmp_path / "pyproject.toml"
    original = pyproject.read_bytes()
    deploy = PackageDeploy([*git_project, "--dry-run", *repo, *discard])
    with (
        patch.object(PackageDeploy, "get_twine_upload_info") as credentials,
        patch.object(StandardBuildStrategy, "build", side_effect=build) as builder,
        patch("pkg_deploy.upload.subprocess") as twine,
    ):
        assert deploy.deploy()
        credentials.assert_not_called()
        twine.run.assert_not_called()
    config = builder.call_args.args[0]
    assert config.username is config.password is None
    assert config.project_dir != tmp_path and not config.project_dir.exists()
    assert "DRY RUN: Would bump version to: 1.0.1" in caplog.messages
    assert "Version bumped from" not in caplog.text
    assert pyproject.read_bytes() == original
    assert not (tmp_path / "dist").exists()


@pytest.mark.parametrize("keep", [[], ["--keep-dist"]])
def test_dry_run_replaces_existing_dist_only_when_requested(git_project, tmp_path, keep):
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = "demo-1.0.0-py3-none-any.whl"
    (dist / wheel).write_bytes(b"old")
    (dist / "notes").write_bytes(b"unrelated")

    def build(config, toml):
        stage = config.project_dir / "dist"
        stage.mkdir()
        (stage / wheel).write_bytes(b"new")
        return True

    def preview(config, files):
        if not keep:
            assert config.project_dir != tmp_path
            assert files == [config.project_dir / "dist" / wheel]
        assert files[0].read_bytes() == b"new"
        return True

    deploy = PackageDeploy([*git_project, "-rn", "pypi", "--dry-run", *keep])
    with patch.object(StandardBuildStrategy, "build", side_effect=build), patch.object(
        TwineUpload, "upload", side_effect=preview
    ) as upload:
        assert deploy.deploy()
        upload.assert_called_once()
    expected = {wheel: b"new"} if keep else {wheel: b"old", "notes": b"unrelated"}
    assert {path.name: path.read_bytes() for path in dist.iterdir()} == expected


@pytest.mark.parametrize("outcome", [False, RuntimeError("build failed"), True])
def test_failed_dry_run_leaves_local_changes(git_project, tmp_path, outcome):
    # Returning True without producing a wheel fails the upload preview.
    (tmp_path / "pyproject.toml").write_text("# uncommitted")
    deploy = PackageDeploy([*git_project, "-ru", "https://example.invalid/", "--dry-run"])
    with patch.object(StandardBuildStrategy, "build", side_effect=[outcome]) as build:
        assert not deploy.deploy()
    build.assert_called_once()
    assert (tmp_path / "pyproject.toml").read_text() == "# uncommitted"


@pytest.mark.parametrize("repo, args, expected", [
    ("private", ["-u", "cli-user", "-p", "cli-pass"], ("cli-user", "cli-pass")),
    ("private", ["-u", "cli-user"], ("cli-user", "file-pass")),
    ("private", ["-p", "cli-pass"], ("file-user", "cli-pass")),
    ("pypi", ["-p", "cli-pass"], ("__token__", "cli-pass")),
])
def test_named_repository_credential_priority(project, tmp_path, repo, args, expected):
    entry = {"password": "file-pass"}
    if repo == "private":
        entry.update(repository="https://example.invalid/", username="file-user")
    with (
        patch("pkg_deploy.deploy.get_pypirc_info", return_value={"repositories": {repo: entry}}),
        patch("builtins.input") as username,
        patch("getpass.getpass") as password,
    ):
        config, _ = PackageDeploy([*project, "-rn", repo, *args]).load_project(tmp_path)
    assert (config.username, config.password) == expected
    username.assert_not_called()
    password.assert_not_called()


def test_named_repository_prompts_only_for_missing_password(project, tmp_path):
    entry = {"repository": "https://example.invalid/"}
    with (
        patch("pkg_deploy.deploy.get_pypirc_info", return_value={"repositories": {"private": entry}}),
        patch("builtins.input") as username,
        patch("getpass.getpass", return_value="prompted") as password,
    ):
        config, _ = PackageDeploy([*project, "-rn", "private", "-u", "cli-user"]).load_project(tmp_path)
    assert (config.username, config.password) == ("cli-user", "prompted")
    username.assert_not_called()
    password.assert_called_once()


def test_pypirc_password_preserves_percent_signs(project, tmp_path):
    (tmp_path / ".pypirc").write_text(
        "[private]\nrepository = https://example.invalid/\nusername = demo\npassword = abc%123%%\n"
    )
    with patch("pkg_deploy.utils.Path.home", return_value=tmp_path):
        config, _ = PackageDeploy([*project, "-rn", "private"]).load_project(tmp_path)
    assert config.password == "abc%123%%"


@pytest.mark.parametrize("repository, expected", [
    ("https://configured.invalid/upload/", "https://configured.invalid/upload/"),
    (None, "https://upload.pypi.org/legacy/"),
])
def test_pypi_upload_pins_url_despite_twine_environment(project, monkeypatch, tmp_path, repository, expected):
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://env.invalid/upload/")
    with (
        patch("pkg_deploy.deploy.get_pypirc_info") as pypirc,
        patch("pkg_deploy.deploy.get_credentials", return_value=("__token__", "dummy")),
        patch("pkg_deploy.upload.subprocess.run") as run,
    ):
        if repository:
            pypirc.return_value = {"repositories": {"pypi": {"repository": repository, "password": "dummy"}}}
        else:
            pypirc.side_effect = FileNotFoundError
        config, _ = PackageDeploy([*project, "-rn", "pypi"]).load_project(tmp_path)
        run.return_value.returncode = 0
        assert TwineUpload().upload(config, [tmp_path / "dist/demo.whl"])
    cmd = run.call_args.args[0]
    assert cmd[cmd.index("--repository-url") + 1] == expected
