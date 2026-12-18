import shutil
import subprocess
import zipfile
from unittest.mock import patch

import pytest

from pkg_deploy.build import StandardBuildStrategy
from pkg_deploy.deploy import PackageDeploy, main
from pkg_deploy.upload import TwineUpload


WHEELS = ["demo-1.0.1-cp312-cp312-win_amd64.whl", "demo-1.0.1-cp313-cp313-win_amd64.whl"]


@pytest.fixture
def project(git_project):
    return [*git_project, "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy"]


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
    original = (tmp_path / "pyproject.toml").read_bytes()
    with (
        patch.object(StandardBuildStrategy, "build", side_effect=build_wheels),
        patch("pkg_deploy.upload.subprocess") as twine,
        patch.object(PackageDeploy, "git_push") as push,
        pytest.raises(SystemExit) as error,
    ):
        twine.run.side_effect = [outcome]
        main([*project, *discard])

    assert error.value.code == 1
    twine.run.assert_called_once()
    push.assert_not_called()
    assert (tmp_path / "pyproject.toml").read_bytes() == original
    assert not (tmp_path / "build").exists()
    for name in WHEELS:
        assert (tmp_path / "dist" / name).read_bytes() == b"original wheel"
        assert str(tmp_path / "dist" / name) in twine.run.call_args.args[0]
        assert name in caplog.text
    assert "demo 1.0.1" in caplog.text
    assert "Check the remote repository" in caplog.text


def test_locked_dist_stops_before_upload(project, tmp_path, caplog):
    deploy = PackageDeploy(project)
    path = tmp_path / "dist"
    path.mkdir()
    (path / "stale").touch()
    with (
        patch("pkg_deploy.deploy.shutil", wraps=shutil) as files,
        patch.object(StandardBuildStrategy, "build", side_effect=build_wheels) as build,
        patch.object(TwineUpload, "upload") as upload,
    ):
        files.rmtree.side_effect = PermissionError("locked")
        assert not deploy.deploy()
    assert "locked" in caplog.text
    build.assert_called_once()
    upload.assert_not_called()
    assert "1.0.0" in (tmp_path / "pyproject.toml").read_text()


def test_cleanup_warning_does_not_interrupt_published_release(project, tmp_path, caplog):
    deploy = PackageDeploy(project)
    with (
        patch.object(StandardBuildStrategy, "build", side_effect=build_wheels),
        patch.object(TwineUpload, "upload", return_value=True),
        patch("pkg_deploy.deploy.shutil", wraps=shutil) as files,
        patch.object(deploy, "git_push") as push,
    ):
        files.rmtree.side_effect = PermissionError("locked")
        assert deploy.deploy()
    assert "locked" in caplog.text
    assert (tmp_path / "dist").exists()
    push.assert_called_once()


@pytest.mark.parametrize("outcome", [False, True, KeyboardInterrupt()])
def test_failed_build_leaves_original_dist_and_sources(project, tmp_path, outcome):
    deploy = PackageDeploy(project)
    (tmp_path / "dist").mkdir()
    stale = tmp_path / "dist" / WHEELS[0]
    stale.write_bytes(b"previous release")
    with (
        patch.object(StandardBuildStrategy, "build", side_effect=[outcome]) as build,
        patch.object(TwineUpload, "upload") as twine,
    ):
        if isinstance(outcome, KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                deploy.deploy()
        else:
            # Even a successful build without wheels cannot upload the existing one.
            assert not deploy.deploy()
    twine.assert_not_called()
    assert not build.call_args.args[0].project_dir.exists()
    assert stale.read_bytes() == b"previous release"
    assert "1.0.0" in (tmp_path / "pyproject.toml").read_text()


@pytest.mark.parametrize("outcome", ["success", "leak", "minify_error"])
def test_cython_builds_head_and_copies_only_validated_wheels(project, tmp_path, commit_project, caplog, outcome):
    source = tmp_path / "demo/module.py"
    source.write_text("value = 1")
    commit_project()
    source.write_text("value = 2")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text("# local edits")
    (tmp_path / "setup.py").write_text("# not in HEAD")
    (tmp_path / "build").mkdir()
    (tmp_path / "dist").mkdir()
    old = tmp_path / "dist/old.whl"
    old.touch()
    wheel = "demo-2.0.0-cp313-cp313-win_amd64.whl"
    deploy = PackageDeploy([*project, "-c", "-m", "-cbw", "--new-version", "2.0.0",
                            "--discard-version-bump", "--keep-dist"])

    def compile_wheel(cmd, *, cwd, **kwargs):
        assert "cibuildwheel" in cmd and cwd != tmp_path
        assert (cwd / "demo/module.py").read_text() == "value=1"
        assert "cythonize" in (cwd / "setup.py").read_text()
        assert "2.0.0" in (cwd / "pyproject.toml").read_text()
        assert not (cwd / "dist").exists() and old.exists()
        (cwd / "dist").mkdir()
        with zipfile.ZipFile(cwd / "dist" / wheel, "w") as archive:
            archive.writestr("demo/module.py" if outcome == "leak" else "demo/module.pyd", b"module")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
        patch.object(deploy, "load_project", wraps=deploy.load_project) as load,
        patch("python_minifier.minify", return_value="value=1") as minify,
        patch("pkg_deploy.build.subprocess") as builder,
        patch.object(TwineUpload, "upload", return_value=True) as twine,
        patch.object(deploy, "git_push") as push,
    ):
        if outcome == "minify_error":
            minify.side_effect = SyntaxError("minify failed")
        builder.run.side_effect = compile_wheel
        assert deploy.deploy() is (outcome == "success")
    minify.assert_called_once()
    assert minify.call_args.args[0] == "value = 1"
    if outcome == "minify_error":
        builder.run.assert_not_called()
        assert "minify failed" in caplog.text
    else:
        builder.run.assert_called_once()
    if outcome != "success":
        assert old.exists() and not (tmp_path / "dist" / wheel).exists()
        if outcome == "leak":
            assert "Source leak" in caplog.text
        twine.assert_not_called()
    else:
        assert not old.exists() and (tmp_path / "dist" / wheel).exists()
        twine.assert_called_once()
    assert not load.call_args.args[0].exists()
    assert source.read_text() == "value = 2"
    assert "HEAD" in caplog.text
    assert pyproject.read_text() == "# local edits"
    assert (tmp_path / "setup.py").read_text() == "# not in HEAD"
    assert (tmp_path / "build").exists()
    push.assert_not_called()
