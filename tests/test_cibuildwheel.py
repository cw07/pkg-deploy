import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from pkg_deploy.build import BuildStrategy
from pkg_deploy.deploy import PackageDeploy, main, parse_args
from pkg_deploy.version_management import VersionManager


@pytest.mark.parametrize("args, enabled, build", [
    ([], False, "cp311-*"),
    (["-c", "-m"], False, "cp311-*"),
    (["--cibuildwheel"], True, "cp311-*"),
    (["-cbw"], True, "cp311-*"),
    (["--cibuildwheel", "3.12"], True, "cp312-*"),
    (["-c", "-m", "-cbw", "3.12", "3.13"], True, "cp312-* cp313-*"),
])
def test_cibuildwheel_targets(monkeypatch, args, enabled, build):
    monkeypatch.setenv("CIBW_BUILD", "cp311-*")
    monkeypatch.setenv("CIBW_ARCHS", "native")
    monkeypatch.setattr(PackageDeploy, "check_require_package", lambda self, cython: None)
    config = PackageDeploy([
        *args, "--project-dir", str(Path(__file__).resolve().parents[1]),
        "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy",
    ]).config
    assert config.use_cibuildwheel is enabled
    if enabled:
        assert BuildStrategy.build_cmd(config) == [sys.executable, "-m", "cibuildwheel", "--output-dir", "dist"]
    else:
        assert BuildStrategy.build_cmd(config) == [sys.executable, "-m", "build", "--wheel"]
    env = BuildStrategy.build_env(config)
    assert env["CIBW_BUILD"] == build
    assert env["CIBW_ARCHS"] == "native"
    assert os.environ["CIBW_BUILD"] == "cp311-*"
    assert os.environ["CIBW_ARCHS"] == "native"

    with patch("pkg_deploy.build.subprocess.run") as preview:
        preview.return_value = subprocess.CompletedProcess([], 0, "cp312-win_amd64\ncp313-win32\n")
        assert BuildStrategy.check_cibuildwheel_versions(config)
        if config.cibuildwheel_versions:
            assert preview.call_args.args[0][-1] == "--print-build-identifiers"
            assert preview.call_args.kwargs["env"]["CIBW_BUILD"] == build
            assert preview.call_args.kwargs["cwd"] == config.project_dir
        else:
            preview.assert_not_called()


@pytest.mark.parametrize("args", [["-cw"], ["-cbw", "312"], ["-cbw", "3.12.1"]])
def test_invalid_cibuildwheel_args(args):
    with pytest.raises(SystemExit) as error:
        parse_args([*args, "-rn", "pypi"])
    assert error.value.code == 2


@pytest.mark.parametrize("code, identifiers, error_message", [
    (0, "cp312-win32\ncp312-win_amd64\ncp313t-win_amd64\n", "Python 3.13"),
    (0, "", "Python 3.12, 3.13"),
    (1, "", "invalid config"),
])
def test_missing_targets_abort_before_version_bump(tmp_path, caplog, code, identifiers, error_message):
    (tmp_path / "demo").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '1.0.0'\n")
    args = [
        "--project-dir", str(tmp_path), "--skip-git-status-check", "-cbw", "3.12", "3.13",
        "-ru", "https://example.invalid/", "-u", "dummy", "-p", "dummy",
    ]
    result = subprocess.CompletedProcess([], code, identifiers, "invalid config" if code else "")
    with patch.object(PackageDeploy, "check_require_package"), patch.object(VersionManager, "bump_version") as bump:
        with patch("pkg_deploy.build.subprocess.run", return_value=result), pytest.raises(SystemExit) as error:
            main(args)
    assert error.value.code == 1
    assert error_message in caplog.text
    bump.assert_not_called()
