import pytest
import subprocess
from unittest.mock import patch

from pkg_deploy.upload import TwineUpload
from pkg_deploy.deploy import PackageDeploy
from pkg_deploy.version_management import VersionManager
from pkg_deploy.build import CythonBuildStrategy, StandardBuildStrategy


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
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    return PackageDeploy(["--project-dir", root.name, "--skip-git-status-check",
                          "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy"])


@pytest.mark.parametrize("source_dir", ["", "src"])
@pytest.mark.parametrize("args", [[], ["-c"]])
def test_explicit_package_list_preserves_data_packages(tmp_path, source_dir, args):
    root = tmp_path / source_dir
    (root / "demo/data").mkdir(parents=True)
    (root / "demo/__init__.py").touch()
    (root / "demo/data/spec.yaml").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        "[tool.setuptools]\npackages = ['demo.data', 'demo']\n"
        + ('package-dir = {"" = "src"}\n' if source_dir else "")
    )
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run", *args])
    with patch.object(PackageDeploy, "check_require_package"):
        config, doc = deploy.load_project(tmp_path)
    assert config.source_root == (source_dir or ".")
    assert config.packages == ["demo.data", "demo"]
    if config.use_cython:
        CythonBuildStrategy.prepare_pyproject_for_cython_build(config, doc)
        assert doc["tool"]["setuptools"]["packages"] == ["demo.data", "demo"]


def test_explicit_namespace_parent_is_found_but_cython_requires_init(project, caplog):
    root = project.args.project_dir
    (root / "src/company/product").mkdir(parents=True)
    (root / "src/company/product/__init__.py").touch()
    path = root / "pyproject.toml"
    path.write_text(path.read_text() + (
        "[tool.setuptools]\npackage-dir = {'' = 'src'}\npackages = ['company', 'company.product']\n"
    ))
    config, _ = project.load_project(root)
    assert config.packages == ["company", "company.product"]
    project.args.cython = True
    with pytest.raises(SystemExit):
        project.load_project(root)
    assert str(root / "src/company/__init__.py") in caplog.text


@pytest.mark.parametrize("cython", [False, True])
def test_explicit_data_only_selection_is_allowed(project, cython):
    root = project.args.project_dir
    (root / "demo_pkg/data").mkdir()
    (root / "demo_pkg/data/spec.yaml").touch()
    path = root / "pyproject.toml"
    path.write_text(path.read_text() + "[tool.setuptools]\npackages = ['demo_pkg.data']\n")
    project.args.cython = cython
    config, _ = project.load_project(root)
    assert config.packages == ["demo_pkg.data"]


@pytest.mark.parametrize("source_root", [".", "src"])
@pytest.mark.parametrize("args", [[], ["-c"]])
def test_missing_explicit_packages_fail_before_credentials(tmp_path, source_root, args):
    package = tmp_path / source_root / "demo"
    (package / "utils").mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "utils/__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        "[tool.setuptools]\npackages = ['demo', 'gone', 'demo.ulits']\n"
        + ('package-dir = {"" = "src"}\n' if source_root == "src" else "")
    )
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", *args])
    with (
        patch.object(deploy, "check_require_package"),
        patch.object(deploy, "get_twine_upload_info", return_value=(None, None, None)) as credentials,
        pytest.raises(ValueError) as error,
    ):
        deploy.load_project(tmp_path)
    assert "pyproject.toml" in str(error.value)
    assert "demo.ulits, gone" in str(error.value)
    credentials.assert_not_called()


def test_package_dir_cli_option_is_rejected():
    with pytest.raises(SystemExit) as error:
        PackageDeploy(["--package-dir", "src", "-rn", "pypi"])
    assert error.value.code == 2


def test_unconfigured_project_does_not_guess_src_layout(tmp_path):
    (tmp_path / "src/demo_pkg").mkdir(parents=True)
    (tmp_path / "src/demo_pkg/__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo-pkg'\nversion = '1.0.0'\n")
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi"])
    with (
        patch.object(PackageDeploy, "check_require_package"),
        patch.object(deploy, "get_twine_upload_info") as credentials,
        patch.object(VersionManager, "bump_version") as bump,
        pytest.raises(FileNotFoundError) as error,
    ):
        deploy.load_project(tmp_path)
    for hint in ("demo-pkg", "demo_pkg/", "pyproject.toml", "default source root '.'", 'where = ["src"]'):
        assert hint in str(error.value)
    credentials.assert_not_called()
    bump.assert_not_called()


@pytest.mark.parametrize("settings, error", [
    ("packages.find.where = ['missing']", FileNotFoundError),
    ("packages.find.where = ['src']\npackage-dir = {'' = 'demo_pkg'}", ValueError),
    ("package-dir = {'' = '..'}", ValueError),
])
def test_invalid_source_root_fails_before_credentials(project, settings, error):
    root = project.args.project_dir
    (root / "src").mkdir()
    path = root / "pyproject.toml"
    path.write_text(path.read_text() + f"[tool.setuptools]\n{settings}\n")
    with patch.object(project, "get_twine_upload_info") as credentials, pytest.raises(error):
        project.load_project(root)
    credentials.assert_not_called()


@pytest.mark.parametrize("args", [[], ["-c"]])
def test_empty_src_selection_is_allowed(tmp_path, args):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/README.txt").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        "[tool.setuptools.packages.find]\nwhere = ['src']\n"
    )
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run", *args])
    with patch.object(deploy, "check_require_package"):
        config, _ = deploy.load_project(tmp_path)
    assert config.packages == []


@pytest.mark.parametrize("source_root", [".", "src"])
@pytest.mark.parametrize("namespaces", [True, False])
def test_cython_find_preserves_data_packages(tmp_path, source_root, namespaces):
    package = tmp_path / source_root / "demo"
    (package / "data").mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "a.py").touch()
    (package / "data/spec.yaml").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        f"[tool.setuptools.packages.find]\nwhere = ['{source_root}']\ninclude = ['demo', 'demo.*']\n"
        + ("" if namespaces else "namespaces = false\n")
        + "[tool.setuptools.package-data]\n'demo.data' = ['*.yaml']\n"
    )
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run", "-c"])
    with patch.object(deploy, "check_require_package"):
        config, doc = deploy.load_project(tmp_path)
    assert config.packages == (["demo", "demo.data"] if namespaces else ["demo"])
    CythonBuildStrategy.prepare_pyproject_for_cython_build(config, doc)
    if source_root == ".":
        assert doc["tool"]["setuptools"]["packages"] == config.packages
    files = CythonBuildStrategy.create_setup_py_for_cython(config, doc)
    assert files == [(package / "a.py").relative_to(tmp_path).as_posix()]


@pytest.mark.parametrize("explicit_root", [False, True])
def test_flat_cython_only_builds_project_package(project, explicit_root):
    root = project.args.project_dir
    for name in ("demo_pkg/sub", "tests", "demo_pkg_other"):
        (root / name).mkdir()
        (root / name / "__init__.py").touch()
        (root / name / "module.py").touch()
    if explicit_root:
        path = root / "pyproject.toml"
        path.write_text(path.read_text() + "[tool.setuptools.packages.find]\nwhere = ['.']\n")
    project.args.cython = True
    config, doc = project.load_project(root)
    assert config.packages == ["demo_pkg", "demo_pkg.sub"]
    CythonBuildStrategy.prepare_pyproject_for_cython_build(config, doc)
    if explicit_root:
        assert doc["tool"]["setuptools"]["packages"] == config.packages
    files = CythonBuildStrategy.create_setup_py_for_cython(config, doc)
    assert files == ["demo_pkg/sub/module.py"]


@pytest.mark.parametrize("cython", [False, True])
@pytest.mark.parametrize("settings, expected", [
    ("packages = ['other']", ["other"]),
    ("packages.find.include = ['other', 'other.*', 'missing.*']\npackages.find.exclude = ['other.skip']",
     ["other", "other.sub"]),
])
def test_flat_explicit_packages_override_project_name(tmp_path, cython, settings, expected):
    for name in ("other", "other/sub", "tests"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").touch()
        (tmp_path / name / "module.py").touch()
    for name in ("other/skip", "scripts"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "ignored.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo-pkg'\nversion = '1.0.0'\n"
        f"[tool.setuptools]\n{settings}\n"
    )
    args = ["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run"]
    with patch.object(PackageDeploy, "check_require_package"):
        config, doc = PackageDeploy([*args, "-c"] if cython else args).load_project(tmp_path)
    assert config.packages == expected
    if cython:
        CythonBuildStrategy.prepare_pyproject_for_cython_build(config, doc)
        assert doc["tool"]["setuptools"]["packages"] == expected
        files = CythonBuildStrategy.create_setup_py_for_cython(config, doc)
        assert files == [name.replace(".", "/") + "/module.py" for name in expected]


@pytest.mark.parametrize("settings", ["packages = []", "packages.find.include = ['missing']"])
def test_flat_explicit_selection_never_falls_back_to_project_name(project, settings):
    root = project.args.project_dir
    path = root / "pyproject.toml"
    path.write_text(path.read_text() + f"[tool.setuptools]\n{settings}\n")
    config, _ = project.load_project(root)
    assert config.packages == []


def test_flat_explicit_cython_checks_selected_package_parents(project, caplog):
    root = project.args.project_dir
    (root / "other/sub").mkdir(parents=True)
    (root / "other/sub/__init__.py").touch()
    path = root / "pyproject.toml"
    path.write_text(path.read_text() + "[tool.setuptools]\npackages = ['other.sub']\n")
    project.args.cython = True
    with pytest.raises(SystemExit):
        project.load_project(root)
    assert str(root / "other/__init__.py") in caplog.text


@pytest.mark.parametrize("content", ["from Cython.Build import cythonize", "from setuptools import setup"])
def test_minify_rejects_existing_setup_before_release(project, caplog, content):
    root = project.args.project_dir
    setup = root / "setup.py"
    setup.write_text(content)
    args = ["--project-dir", str(root), "-rn", "pypi", "-c"]
    with (
        patch.object(PackageDeploy, "check_require_package"),
        patch.object(PackageDeploy, "get_twine_upload_info") as credentials,
        patch("pkg_deploy.deploy.VersionManager.bump_version") as bump,
    ):
        PackageDeploy([*args, "--dry-run"]).load_project(root)
        with pytest.raises(SystemExit) as error:
            PackageDeploy([*args, "-m"]).load_project(root)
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
        PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "-c"]).load_project(tmp_path)
    assert error.value.code == 1
    assert str(src / missing / "__init__.py") in caplog.text
    credentials.assert_not_called()
    bump.assert_not_called()


@pytest.mark.parametrize("root, excluded", [("src", "tests"), (".", "demo.tests")])
def test_cython_skips_excluded_packages_without_init(tmp_path, root, excluded, caplog):
    src = tmp_path / root
    (src / "demo").mkdir(parents=True)
    (src / "demo/__init__.py").touch()
    tests = src.joinpath(*excluded.split("."))
    (tests / "sub").mkdir(parents=True)
    (tests / "test_demo.py").touch()
    (tests / "sub/test_more.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        f"[tool.setuptools.packages.find]\nwhere = ['{root}']\nnamespaces = false\n"
        f"exclude = ['{excluded}', '{excluded}.*']\n"
    )
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "-c", "--dry-run"])
    with patch.object(deploy, "check_require_package"):
        config, _ = deploy.load_project(tmp_path)
        assert config.packages == ["demo"]

        (src / "demo/sub").mkdir()
        (src / "demo/sub/module.py").touch()
        with pytest.raises(SystemExit):
            deploy.load_project(tmp_path)
    assert str(src / "demo/sub/__init__.py") in caplog.text


@pytest.mark.parametrize("root", ["src", "lib", "custom/path"])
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
        config, _ = PackageDeploy([*args, "-c", "-m", "-cbw", "3.12"]).load_project(tmp_path)
    assert config.source_root == root


@pytest.mark.parametrize("root", ["", "lib"])
def test_package_without_init_only_fails_for_cython(tmp_path, caplog, root):
    package = tmp_path / root / "demo"
    package.mkdir(parents=True)
    (package / "module.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\nversion = '1.0.0'\n"
        + (f"[tool.setuptools.package-dir]\n'' = '{root}'\n" if root else "")
    )
    args = ["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run"]
    with patch.object(PackageDeploy, "check_require_package"):
        PackageDeploy(args).load_project(tmp_path)
        with pytest.raises(SystemExit):
            PackageDeploy([*args, "--cython"]).load_project(tmp_path)
    assert str(package / "__init__.py") in caplog.text


def test_git_paths_from_parent_directory(project, tmp_path):
    root = (tmp_path / "demo project").resolve()
    config, doc = project.load_project(root)
    manager = VersionManager(config.pyproject_path, doc)
    version = manager.bump_version("patch", dry_run=True)
    paths = [str(root / "pyproject.toml"), str(root / "demo_pkg" / "__init__.py")]
    assert project.args.project_dir == root
    with patch("subprocess.check_output") as git, patch("subprocess.run"):
        project.git_push(root, version, manager.touched_files)
    assert git.call_args_list[0].args[0] == ["git", "add", "--", *paths]


@pytest.mark.parametrize("step", ["add", "commit", "tag -l", "tag -a", "push"])
def test_git_failure_reports_actual_command(project, step):
    def run(cmd, **kwargs):
        if cmd[1:1 + len(step.split())] == step.split():
            raise subprocess.CalledProcessError(1, cmd, output=b"simulated failure")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    with (
        patch("subprocess.run", side_effect=run),
        patch("subprocess.check_output", side_effect=run),
        pytest.raises(RuntimeError, match=f"git {step}.*simulated failure"),
    ):
        project.git_push(project.args.project_dir, "1.0.1", ["pyproject.toml"])


def test_dirty_checkout_still_rejected_by_default(git_project, tmp_path):
    (tmp_path / "demo/__init__.py").write_text("# local edits")
    deploy = PackageDeploy(["--project-dir", str(tmp_path), "-rn", "pypi", "--dry-run"])
    with patch.object(deploy, "archive_head") as archive, pytest.raises(OSError, match="NOT clean"):
        deploy.deploy()
    archive.assert_not_called()


@pytest.mark.parametrize("git_error", [None, RuntimeError("git push failed")])
def test_release_of_subproject_updates_only_after_upload(project, commit_project, caplog, git_error):
    root = project.args.project_dir
    (root.parent / "sibling.txt").touch()
    commit_project()
    project.args.skip_git_status_check = False
    pyproject = root / "pyproject.toml"
    init = root / "demo_pkg/__init__.py"
    wheel = "demo_pkg-1.0.1-py3-none-any.whl"

    def build(config, doc):
        stage = config.project_dir
        assert stage != root and not (stage / "sibling.txt").exists()
        assert doc["project"]["version"] == "1.0.1"
        assert "1.0.1" in (stage / "demo_pkg/__init__.py").read_text()
        assert "1.0.0" in pyproject.read_text() and "1.0.0" in init.read_text()
        (stage / "dist").mkdir()
        (stage / "dist" / wheel).touch()
        return True

    def upload(config, files):
        assert not builder.call_args.args[0].project_dir.exists()
        assert files == [root / "dist" / wheel] and files[0].is_file()
        assert "1.0.0" in pyproject.read_text() and "1.0.0" in init.read_text()
        return True

    with (
        patch.object(StandardBuildStrategy, "build", side_effect=build) as builder,
        patch.object(TwineUpload, "upload", side_effect=upload) as twine,
        patch.object(project, "git_push", side_effect=git_error) as push,
    ):
        assert project.deploy()
    twine.assert_called_once()
    push.assert_called_once_with(root, "1.0.1", [pyproject, init])
    assert "1.0.1" in pyproject.read_text() and "1.0.1" in init.read_text()
    if git_error:
        assert "already published" in caplog.text and str(git_error) in caplog.text
        assert "exist locally only" not in caplog.text
        assert "git pull --rebase" not in caplog.text


@pytest.mark.parametrize("dry_run, expected", [(True, "1.0.0"), (False, "1.0.1")])
def test_only_matching_wheels_are_selected(project, dry_run, expected):
    config, doc = project.load_project(project.args.project_dir)
    VersionManager(config.pyproject_path, doc).bump_version("patch", dry_run=dry_run)
    dist = config.project_dir / "dist"
    dist.mkdir()
    for name in ("demo_pkg-0.9.0-py3-none-any.whl", "bad.whl",
                 f"other_demo_pkg_tools-{expected}-py3-none-any.whl"):
        (dist / name).touch()
    with pytest.raises(ValueError, match="No wheel for demo-pkg"):
        TwineUpload.get_wheel_files(config)
    wheels = {f"demo_pkg-{expected}-{tag}-{tag}-win_amd64.whl" for tag in ("cp312", "cp313")}
    for name in wheels:
        (dist / name).touch()
    assert set(TwineUpload.get_wheel_files(config)) == wheels
