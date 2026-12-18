import os
from pathlib import Path

import pytest

from pkg_deploy.build import BuildStrategy
from pkg_deploy.deploy import PackageDeploy, parse_args


@pytest.mark.parametrize("args, enabled, build", [
    ([], False, "cp311-*"),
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
    env = BuildStrategy.build_env(config)
    assert env["CIBW_BUILD"] == build
    assert env["CIBW_ARCHS"] == "native"
    assert os.environ["CIBW_BUILD"] == "cp311-*"
    assert os.environ["CIBW_ARCHS"] == "native"


@pytest.mark.parametrize("args", [["-cw"], ["-cbw", "312"], ["-cbw", "3.12.1"]])
def test_invalid_cibuildwheel_args(args):
    with pytest.raises(SystemExit) as error:
        parse_args([*args, "-rn", "pypi"])
    assert error.value.code == 2
