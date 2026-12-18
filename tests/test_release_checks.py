import subprocess
from unittest.mock import patch

import pytest

from pkg_deploy.build import StandardBuildStrategy
from pkg_deploy.deploy import PackageDeploy, main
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


@pytest.mark.parametrize("source_dir", ["", "src"])
def test_explicit_package_list_resolves_directory(tmp_path, source_dir):
    root = tmp_path / source_dir
    (root / "demo").mkdir(parents=True)
    (root / "demo/__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        "[tool.setuptools]\npackages = ['demo']\n"
        + ('package-dir = {"" = "src"}\n' if source_dir else "")
    )
    with patch.object(PackageDeploy, "check_require_package"):
        deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run"])
    assert deploy.config.package_dir == (root if source_dir else root / "demo")


@pytest.mark.parametrize("absolute", [False, True])
def test_package_dir_from_parent_directory(project, absolute):
    root = project.config.project_dir
    src = root / "src"
    src.mkdir()
    with patch.object(PackageDeploy, "check_require_package"):
        deploy = PackageDeploy(["--project-dir", root.name, "--package-dir", str(src) if absolute else "src",
                                "-rn", "pypi", "--dry-run"])
    assert deploy.config.package_dir == src


@pytest.mark.parametrize("content", ["from Cython.Build import cythonize", "from setuptools import setup"])
def test_minify_rejects_existing_setup_before_release(project, caplog, content):
    root = project.config.project_dir
    setup = root / "setup.py"
    setup.write_text(content)
    args = ["--project-dir", str(root), "-rn", "pypi", "-c"]
    with (
        patch.object(PackageDeploy, "check_require_package"),
        patch.object(PackageDeploy, "get_twine_upload_info") as credentials,
        patch("pkg_deploy.deploy.VersionManager.bump_version") as bump,
    ):
        PackageDeploy([*args, "--dry-run"])
        with pytest.raises(SystemExit) as error:
            main([*args, "-m"])
    assert error.value.code == 1
    assert "--minify" in caplog.text and "setup.py" in caplog.text
    credentials.assert_not_called()
    bump.assert_not_called()
    assert setup.read_text() == content


@pytest.mark.parametrize("missing", ["demo", "demo/sub", "demo/sub/leaf"])
def test_cython_requires_package_inits_before_release(tmp_path, caplog, missing):
    src = tmp_path / "src"
    (src / "demo/sub/leaf").mkdir(parents=True)
    (src / "demo/sub/leaf/module.py").touch()
    for package in ("demo", "demo/sub", "demo/sub/leaf"):
        if package != missing:
            (src / package / "__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        "[tool.setuptools.packages.find]\nwhere = ['src']\n"
    )
    with (
        patch.object(PackageDeploy, "check_require_package"),
        patch.object(PackageDeploy, "get_twine_upload_info") as credentials,
        patch("pkg_deploy.deploy.VersionManager.bump_version") as bump,
        pytest.raises(SystemExit) as error,
    ):
        main(["--project-dir", str(tmp_path), "-rn", "pypi", "-c"])
    assert error.value.code == 1
    assert str(src / missing / "__init__.py") in caplog.text
    credentials.assert_not_called()
    bump.assert_not_called()


@pytest.mark.parametrize("root", ["src", "custom/path"])
def test_cython_skips_source_root_and_data_directories(tmp_path, root):
    src = tmp_path / root
    (src / "demo/data").mkdir(parents=True)
    (src / "helper.py").touch()
    (src / "demo/__init__.py").touch()
    (src / "demo/module.py").touch()
    (src / "demo/data/file.yaml").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        f"[tool.setuptools.packages.find]\nwhere = ['{root}']\n"
    )
    args = ["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run"]
    with patch.object(PackageDeploy, "check_require_package"):
        PackageDeploy([*args, "-c", "-m", "-cbw", "3.12"])


def test_flat_package_without_init_only_fails_for_cython(tmp_path, caplog):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo/module.py").touch()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    args = ["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run"]
    with patch.object(PackageDeploy, "check_require_package"):
        PackageDeploy(args)
        with pytest.raises(SystemExit):
            PackageDeploy([*args, "--cython"])
    assert str(tmp_path / "demo/__init__.py") in caplog.text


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
