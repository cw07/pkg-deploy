import os
import sys
import copy
import logging
import textwrap
import subprocess
from pathlib import Path
from typing import List, Optional
from dataclasses import dataclass
from abc import ABC, abstractmethod
from tomlkit.toml_document import TOMLDocument

from .utils import save_config, ensure_uv_installed


logger = logging.getLogger(__name__)


@dataclass
class DeployConfig:
    package_name: str
    project_dir: Path
    package_dir: Path
    source_root: str
    pyproject_path: Path
    version_type: str
    new_version: str
    use_cython: bool
    use_cibuildwheel: bool
    use_minifier: bool
    is_uv_venv: bool
    repository_name: str
    repository_url: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    dry_run: bool = False
    keep_dist: bool = False
    cibuildwheel_versions: Optional[List[str]] = None


def resolve_source_root(project_dir: Path, package_dir: Path) -> str:
    """The directory whose children are the top-level packages, as a POSIX path
    relative to project_dir - what find_packages() and package_dir need.

    A flat layout resolves package_dir to the package itself (mypkg/), so its
    parent ('.') is the root; the src layout resolves to a container (src/),
    which is the root as-is. Told apart by the presence of __init__.py.
    """
    try:
        rel = package_dir.resolve().relative_to(project_dir.resolve())
    except ValueError:
        raise ValueError(
            f"Package directory {package_dir} must be inside the project directory {project_dir}"
        ) from None
    return rel.parent.as_posix() if (package_dir / "__init__.py").exists() else rel.as_posix()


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
            cmd = [sys.executable, "-m", "cibuildwheel", "--output-dir", "dist"]
        elif config.is_uv_venv:
            ensure_uv_installed()
            cmd = ["uv", "build", "--wheel"]
        else:
            cmd = [sys.executable, "-m", "build", "--wheel"]
        return cmd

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
            self.create_setup_py_for_cython(config, toml_config)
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
        finally:
            # Always restore. prepare_pyproject_for_cython_build() rewrites pyproject.toml
            # regardless of dry_run, so skipping this leaves the injected Cython build-system
            # behind permanently. Restoring keeps the version bump: bump_version() mutates
            # toml_config in place before the build runs, so this object already carries the
            # new version and writing it back only drops the Cython scaffolding. Under
            # dry_run bump_version() leaves it untouched, so the original version is kept.
            self.restore_pyproject_toml(project_dir=config.project_dir, pre_cython_toml_config=toml_config)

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
        pyproject_path = config.project_dir / "pyproject.toml"
        if pyproject_path.exists():
            new_config = copy.deepcopy(toml_config)

            # Add Cython build dependency
            if 'build-system' not in new_config:
                new_config['build-system'] = {}

            if 'requires' not in new_config['build-system']:
                new_config['build-system']['requires'] = []

            cython_deps = ['setuptools', 'Cython']
            if config.use_minifier:
                cython_deps.append('python-minifier')
            requires = new_config['build-system']['requires']
            for dep in cython_deps:
                if not any(req.startswith(dep) for req in requires):
                    new_config['build-system']['requires'].append(dep)

            if 'build-backend' not in new_config['build-system'] or new_config['build-system'][
                'build-backend'] != 'setuptools.build_meta':
                new_config['build-system']['build-backend'] = 'setuptools.build_meta'
            save_config(new_config, pyproject_path)

    @staticmethod
    def restore_pyproject_toml(project_dir: Path, pre_cython_toml_config: TOMLDocument):
        """Undo what prepare_pyproject_for_cython_build() wrote.

        pre_cython_toml_config is the document as it stood when the Cython build
        started - NOT the file's pre-deploy content. bump_version() mutates that same
        document in place beforehand, so it already carries the new version and writing
        it back keeps the bump while dropping the injected Cython build-system.
        """
        pyproject_path = project_dir / "pyproject.toml"
        if pre_cython_toml_config:
            save_config(pre_cython_toml_config, pyproject_path)
            logger.info("Restored pyproject.toml to its pre-Cython build-system")

    @staticmethod
    def create_setup_py_for_cython(config: DeployConfig, toml_config: TOMLDocument):
        setup_py_path = config.project_dir / "setup.py"
        if setup_py_path.exists():
            # Check if the existing setup.py already uses cythonize
            with open(setup_py_path, 'r', encoding='utf-8') as f:
                setup_content = f.read()
            
            if 'cythonize' in setup_content:
                logger.info(f"Using existing setup.py with cythonize at {setup_py_path}")
                return
            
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

        # Build the ext_modules construction. Generated C sources go under build/cython
        # so include_package_data cannot copy them into the wheel. When minification is
        # enabled, Python sources are restored immediately after cythonize() reads them.
        if config.use_minifier:
            minify_lines = [
                "from python_minifier import minify",
                "_backups = {}",
                "try:",
                "    for _f in py_files:",
                "        with open(_f, 'r', encoding='utf-8', newline='') as _fh:",
                "            _src = _fh.read()",
                "        _backups[_f] = _src",
                "        with open(_f, 'w', encoding='utf-8') as _fh:",
                "            _fh.write(minify(",
                "                _src,",
                "                filename=_f,",
                "                remove_literal_statements=True,",
                "                remove_annotations=False,",
                "                rename_locals=True,",
                "                rename_globals=False,",
                "            ))",
                "    ext_modules = cythonize(",
                "        py_files,",
                "        build_dir='build/cython',",
                "        compiler_directives={",
                "            'language_level': '3',",
                "            'emit_code_comments': False,",
                "            'embedsignature': False,",
                "            # Minified source must not be compiled with annotation",
                "            # typing: rename_locals reuses one short name for a",
                "            # comprehension variable and an annotated local (legal",
                "            # Python -- comprehensions scope separately and local",
                "            # annotations are unenforced), but Cython inlines",
                "            # comprehensions into the function scope and enforces",
                "            # the annotation as a C type, raising e.g.",
                "            # \"TypeError: Expected list, got dict\" at runtime.",
                "            # Annotations add nothing to a minified binary wheel.",
                "            'annotation_typing': False,",
                "        },",
                "    )",
                "finally:",
                "    for _f, _src in _backups.items():",
                "        with open(_f, 'w', encoding='utf-8', newline='') as _fh:",
                "            _fh.write(_src)",
            ]
            setup_requires_literal = '["cython>=3.2", "python-minifier"]'
        else:
            minify_lines = [
                "ext_modules = cythonize(",
                "    py_files,",
                "    build_dir='build/cython',",
                "    compiler_directives={'language_level': '3'},",
                ")",
            ]
            setup_requires_literal = '["cython>=3.2"]'
        minify_section = "\n        ".join(minify_lines)

        setup_py_content = textwrap.dedent(f'''
        import glob
        from Cython.Build import cythonize
        from setuptools import setup, find_packages
        from setuptools.dist import Distribution
        from setuptools.command.build_py import build_py as _build_py
    
        # Only sources that belong to a discovered package are compiled. A bare glob over
        # the source root would also sweep up tests/, conftest.py and this setup.py itself
        # whenever the root is the project directory.
        packages = find_packages(where="{config.source_root}")
        py_files = [
            f
            for top in sorted({{p.split(".")[0] for p in packages}})
            for f in glob.glob("{config.source_root}/" + top + "/**/*.py", recursive=True)
        ]
        py_files = [f for f in py_files if not f.endswith("__init__.py")]

        {minify_section}
    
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
            packages=packages,
            package_dir={{"": "{config.source_root}"}},
            include_package_data=True,
            exclude_package_data={{
                "": ["*.c", "*.cpp", "*.cxx", "*.pyx", "*.pxd", "*.h", "*.hpp", "*.pdb"],
            }},
            ext_modules=ext_modules,
            distclass=BinaryDistribution,
            setup_requires={setup_requires_literal},
            cmdclass={{'build_py': build_py}},
            zip_safe=False
        )
        ''').strip()

        with open(config.project_dir / "setup.py", 'w', encoding='utf-8') as f:
            f.write(setup_py_content)
