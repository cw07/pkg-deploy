import os
import sys
import logging
import textwrap
import subprocess
from pathlib import Path
from typing import List, Optional
from dataclasses import dataclass
from abc import ABC, abstractmethod
from packaging.utils import canonicalize_name
from packaging.requirements import Requirement
from tomlkit.toml_document import TOMLDocument

from .utils import save_config


logger = logging.getLogger(__name__)


@dataclass
class DeployConfig:
    package_name: str
    project_dir: Path
    source_root: str
    packages: list[str]
    pyproject_path: Path
    version_type: str
    new_version: str
    use_cython: bool
    use_cibuildwheel: bool
    use_minifier: bool
    repository_name: str
    repository_url: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    dry_run: bool = False
    keep_dist: bool = False
    cibuildwheel_versions: Optional[List[str]] = None


def resolve_source_root(project_dir: Path, toml_config: TOMLDocument) -> str:
    """Resolve the single source root from the project's setuptools configuration."""
    setuptools = toml_config.get("tool", {}).get("setuptools", {})
    packages = setuptools.get("packages", {})
    # An explicit packages list contains import names, not source directories.
    where = packages.get("find", {}).get("where", []) if isinstance(packages, dict) else []
    mapping = setuptools.get("package-dir", {})
    if not isinstance(where, list) or not isinstance(mapping, dict):
        raise ValueError("Invalid pyproject.toml: packages.find.where must be a list and package-dir a table.")

    paths = list(where)
    if "" in mapping:
        paths.append(mapping[""])
    if not all(isinstance(path, str) and path for path in paths):
        raise ValueError("Invalid pyproject.toml: source roots must be non-empty directory names.")

    roots = {(project_dir / path).resolve() for path in paths}
    if len(roots) > 1:
        raise ValueError(
            f"Conflicting source roots in pyproject.toml: packages.find.where = {where}, "
            f"package-dir = {mapping}. All configured paths must point to the same source root."
        )

    root = next(iter(roots), project_dir)
    if not root.is_relative_to(project_dir):
        raise ValueError(f"Source root '{root}' in pyproject.toml must be inside the project directory.")
    relative = root.relative_to(project_dir).as_posix()
    if not root.is_dir():
        raise FileNotFoundError(
            f"Source root '{relative}' configured in pyproject.toml is not a directory in HEAD. "
            "Check packages.find.where and package-dir, and commit the source files before building."
        )
    return relative


class BuildStrategy(ABC):

    @staticmethod
    def build_env(config: DeployConfig):
        env = os.environ.copy()
        if config.cibuildwheel_versions:
            env["CIBW_BUILD"] = " ".join(
                f"cp{version.replace('.', '')}-*" for version in config.cibuildwheel_versions
            )
        return env

    @staticmethod
    def build_cmd(config: DeployConfig):
        if config.use_cibuildwheel:
            return [sys.executable, "-m", "cibuildwheel", "--output-dir", "dist"]
        return [sys.executable, "-m", "build", "--wheel"]

    @classmethod
    def check_cibuildwheel_versions(cls, config: DeployConfig) -> bool:
        if not config.cibuildwheel_versions:
            return True

        result = subprocess.run(
            [*cls.build_cmd(config), "--print-build-identifiers"],
            cwd=config.project_dir, env=cls.build_env(config),
            capture_output=True, text=True, encoding="utf-8",
        )
        if result.returncode != 0:
            logger.error("Cannot check cibuildwheel targets: %s", result.stderr.strip() or result.stdout.strip())
            return False

        # cibuildwheel can return success even when only some (or no) versions match.
        targets = {identifier.partition("-")[0] for identifier in result.stdout.split()}
        missing = [
            version for version in config.cibuildwheel_versions
            if f"cp{version.replace('.', '')}" not in targets
        ]
        if missing:
            logger.error("No cibuildwheel build target for Python %s. Deployment aborted.", ", ".join(missing))
            return False
        return True

    @abstractmethod
    def build(self, config: DeployConfig, toml_config: TOMLDocument) -> bool:
        pass


class StandardBuildStrategy(BuildStrategy):

    def build(self, config: DeployConfig, toml_config: TOMLDocument) -> bool:
        cmd = self.build_cmd(config=config)
        logger.info(f"Running: {' '.join(cmd)}")
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.build_env(config),
            cwd=config.project_dir
        )
        if result.returncode != 0:
           raise ValueError(f"Build failed, \nstdout: {result.stdout}\nstderr: {result.stderr}")
        logger.info("Standard build completed successfully")
        logger.debug(f"Build output:\n{result.stdout}\n{result.stderr}")
        return True

class CythonBuildStrategy(BuildStrategy):

    def build(self, config: DeployConfig, toml_config: TOMLDocument) -> bool:
        try:
            self.prepare_pyproject_for_cython_build(config, toml_config)
            py_files = self.create_setup_py_for_cython(config, toml_config)
            if config.use_minifier:
                self.minify_sources(config.project_dir, py_files)
            cmd = self.build_cmd(config=config)
            logger.info(f"Running Cython build: {' '.join(cmd)}")
            env = self.build_env(config)
            env['CYTHONIZE'] = '1'
            env['PYTHONIOENCODING'] = 'utf-8'
            env['PYTHONUTF8'] = '1'
            env["CIBW_BUILD_VERBOSITY"] = "1"
            if config.use_minifier and sys.platform != "win32":
                self._apply_unix_strip_flags(env)
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                cwd=config.project_dir
            )
            if result.returncode != 0:
                raise ValueError(f"Cython build failed, \nstdout: {result.stdout}\nstderr: {result.stderr}")
            logger.info("Cython build completed successfully")
            logger.debug(f"Build output:\n{result.stdout}\n{result.stderr}")
            return True
        except Exception as e:
            logger.error(f"Cython build error: {e}")
            return False

    @staticmethod
    def minify_sources(project_dir: Path, py_files: list[str]):
        from python_minifier import minify

        # All backends and Python versions share this disposable HEAD snapshot.
        for filename in py_files:
            path = project_dir / filename
            source = minify(
                path.read_text(encoding="utf-8"),
                filename=filename,
                remove_literal_statements=True,
                remove_annotations=False,
                rename_locals=True,
                rename_globals=False,
            )
            path.write_text(source, encoding="utf-8")

    @staticmethod
    def _apply_unix_strip_flags(env: dict):
        """Hide internal symbols and strip the symbol table from the compiled
        extensions on Linux/macOS (no-op on Windows). This removes the C-level
        symbol names (e.g. __pyx_pf_*) that a disassembler would use to navigate
        the binary. It does not change runtime behaviour, and it cannot hide the
        Python-visible names (__name__/__qualname__), which are stored as data."""
        if sys.platform == "darwin":
            cflags, ldflags = "-fvisibility=hidden", "-Wl,-x"
        else:  # linux / other unix
            cflags, ldflags = "-fvisibility=hidden", "-s"

        def append(key: str, value: str):
            current = env.get(key, "").strip()
            env[key] = f"{current} {value}".strip()

        append("CFLAGS", cflags)
        append("LDFLAGS", ldflags)
        # cibuildwheel compiles inside an isolated env/container, so host
        # CFLAGS/LDFLAGS are not inherited unless forwarded via CIBW_ENVIRONMENT.
        append("CIBW_ENVIRONMENT", f'CFLAGS="{cflags} $CFLAGS" LDFLAGS="{ldflags} $LDFLAGS"')
        logger.info(f"Applied symbol-stripping flags for {sys.platform}: "
                    f"CFLAGS+={cflags!r}, LDFLAGS+={ldflags!r}")

    @staticmethod
    def prepare_pyproject_for_cython_build(config: DeployConfig, toml_config: TOMLDocument):
        # This document and file belong to the disposable Git snapshot.
        build_system = toml_config.setdefault('build-system', {})
        requires = build_system.setdefault('requires', [])
        cython_deps = ['setuptools', 'Cython>=3.3.0']
        existing = {canonicalize_name(Requirement(req).name) for req in requires}
        for dep in cython_deps:
            if canonicalize_name(Requirement(dep).name) not in existing:
                requires.append(dep)
        build_system['build-backend'] = 'setuptools.build_meta'
        # A TOML find directive overrides the package list in generated setup.py.
        setuptools = toml_config.get("tool", {}).get("setuptools", {})
        if config.source_root == "." and "packages" in setuptools and not (config.project_dir / "setup.py").exists():
            setuptools["packages"] = config.packages
        save_config(toml_config, config.pyproject_path)

    @staticmethod
    def create_setup_py_for_cython(config: DeployConfig, toml_config: TOMLDocument) -> list[str]:
        """Generate setup.py and return the same project-relative files passed to Cython."""
        setup_py_path = config.project_dir / "setup.py"
        if setup_py_path.exists():
            # Check if the existing setup.py already uses cythonize
            with open(setup_py_path, 'r', encoding='utf-8') as f:
                setup_content = f.read()
            
            if 'cythonize' in setup_content:
                logger.info(f"Using existing setup.py with cythonize at {setup_py_path}")
                return []
            
            # If cythonize is not present, raise an error
            raise FileExistsError(
                f"Cannot build Cython code: setup.py already exists at {setup_py_path}\n"
                f"\n"
                f"In Cython build mode, this tool generates its own setup.py file optimized for "
                f"Cython compilation. An existing setup.py would be overwritten, potentially "
                f"causing build errors or losing your custom configuration.\n"
                f"\n"
                f"To proceed with Cython build:\n"
                f"  1. Migrate your setup.py settings to pyproject.toml:\n"
                f"     - Move dependencies to [project.dependencies]\n"
                f"     - Move metadata (name, version, description) to [project]\n"
                f"     - Move entry points to [project.scripts]\n"
                f"     - Move build configuration to [build-system] or [tool] sections\n"
                f"  2. Back up your current setup.py: mv setup.py setup.py.backup\n"
                f"  3. Then retry the Cython build\n"
                f"\n"
                f"Alternative (quick start):\n"
                f"  - Just backup setup.py now: mv setup.py setup.py.backup\n"
                f"  - Retry the build, then migrate settings later by comparing\n"
                f"    setup.py.backup with the generated pyproject.toml\n"
                f"\n"
                f"Note: Modern Python projects use pyproject.toml (PEP 518/621) for "
                f"configuration instead of setup.py. This approach provides better "
                f"tooling integration and is the recommended standard."
            )

        # Every metadata value is pulled out as a PLAIN str and rendered with !r below.
        # Interpolating them raw inside quotes breaks the generated file as soon as a
        # description or author name contains a quote (e.g. "O'Brien"); repr() always
        # yields a valid Python literal.
        project = toml_config["project"]
        name = str(project["name"])
        version = str(project["version"])
        description = str(project.get("description", ""))
        requires_python = str(project.get("requires-python", ""))
        if "authors" in project:
            author_names = ", ".join(str(p["name"]) for p in project["authors"] if "name" in p)
            author_emails = ", ".join(str(p["email"]) for p in project["authors"] if "email" in p)
        else:
            author_names = ""
            author_emails = ""
        if "scripts" in project:
            entry_points = [f"{k}={v}" for k, v in project["scripts"].items()]
        else:
            entry_points = []

        # Same rule for the two dependency tables: .unwrap() to plain list/dict, then
        # repr() below. str() of tomlkit's Array/Table happens to print alike today,
        # but only repr() of a plain object is guaranteed to be a valid Python literal.
        dependencies = project.get("dependencies")
        install_requires = dependencies.unwrap() if dependencies else []
        optional = project.get("optional-dependencies")
        extras_require = optional.unwrap() if optional else {}

        root = config.project_dir / config.source_root
        py_files = [
            path.relative_to(config.project_dir).as_posix()
            for package in config.packages
            for path in root.joinpath(*package.split(".")).glob("*.py")
            if path.name != "__init__.py"
        ]
        directives = {"language_level": "3"}
        if config.use_minifier:
            # Minified locals may reuse names across scopes. Cython's annotation
            # typing would incorrectly apply a local type to a comprehension variable.
            directives.update(emit_code_comments=False, embedsignature=False, annotation_typing=False)

        setup_py_content = textwrap.dedent(f'''
        from Cython.Build import cythonize
        from setuptools import setup
        from setuptools.dist import Distribution
        from setuptools.command.build_py import build_py as _build_py

        ext_modules = cythonize(
            {py_files!r},
            build_dir='build/cython',
            compiler_directives={directives!r},
        )

        class build_py(_build_py):
            def find_package_modules(self, package, package_dir):
                modules = super().find_package_modules(package, package_dir)
                if self.distribution.ext_modules:
                    # Get the list of compiled module names
                    compiled_modules = {{ext.name for ext in self.distribution.ext_modules}}
                    # Filter out the modules that are compiled
                    modules = [
                        (pkg, mod, file) for (pkg, mod, file) in modules
                        if f"{{pkg}}.{{mod}}" not in compiled_modules
                    ]
                return modules
    
        class BinaryDistribution(Distribution):
            def has_ext_modules(self):
                return True
    
        setup(
            name={name!r},
            version={version!r},
            {f"author={author_names!r}," if author_names else ""}
            {f"author_email={author_emails!r}," if author_emails else ""}
            {f"description={description!r}," if description else ""}
            {f"python_requires={requires_python!r}," if requires_python else ""}
            {f"install_requires={install_requires!r}," if install_requires else ""}
            {f"extras_require={extras_require!r}," if extras_require else ""}
            entry_points={{
                'console_scripts': {entry_points}
            }},
            packages={config.packages!r},
            package_dir={{"": "{config.source_root}"}},
            include_package_data=True,
            exclude_package_data={{
                "": ["*.c", "*.cpp", "*.cxx", "*.pyx", "*.pxd", "*.h", "*.hpp", "*.pdb"],
            }},
            ext_modules=ext_modules,
            distclass=BinaryDistribution,
            cmdclass={{'build_py': build_py}},
            zip_safe=False
        )
        ''').strip()

        with open(config.project_dir / "setup.py", 'w', encoding='utf-8') as f:
            f.write(setup_py_content)
        return py_files
