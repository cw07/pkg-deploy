import sys
import shutil
import tarfile
import zipfile
import logging
import argparse
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from tomlkit import TOMLDocument

from .upload import Upload, TwineUpload
from .version_management import VersionManager
from .build import BuildStrategy, DeployConfig, CythonBuildStrategy, StandardBuildStrategy, resolve_source_root
from .utils import (
    get_pypirc_info, get_credentials, load_config, validate_python_version_arg, validate_version_arg,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)-5.5s] [%(name)-30.30s] [%(lineno)-4.4s] [%(processName)-12.12s]: %(message)s"
)
logger = logging.getLogger(__name__)


def parse_args(args):
    parser = argparse.ArgumentParser(
        description="Modern Python Package Deployment Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
        Examples (run from the project directory, the one holding pyproject.toml):
          # Patch bump, upload to the [pypi] section of ~/.pypirc
          pkg-deploy --repository-name pypi

          # Minor bump, Cython-compiled and minified, to a private index
          pkg-deploy --repository-name my-nexus --version-type minor --cython --minify

          # Same, but with an explicit URL and credentials prompted interactively
          pkg-deploy --repository-url https://nexus.example.com/repository/pypi-internal/ --cython

          # Start a pre-release cycle: 1.2.4 -> 1.2.5a1, then a2, b1, rc1, and finally 1.2.5
          pkg-deploy --repository-name pypi --version-type alpha

          # Build and inspect without publishing, bumping or touching git
          pkg-deploy --repository-name pypi --dry-run --verbose
          """)

    parser.add_argument(
        "--project-dir",
        type=Path,
        default=Path.cwd(),
        help="Project directory (default: current directory)"
    )

    parser.add_argument(
        "--package-dir",
        type=Path,
        default=None,
        help="Package source directory, e.g. src. Relative paths use --project-dir. Default: resolved from "
             "tool.setuptools.packages.find.where / tool.setuptools.package-dir in "
             "pyproject.toml, falling back to <project-dir>/<package-name>"
    )

    parser.add_argument(
        "--version-type", "-vt",
        default="patch",
        help="Version bump type (default: patch). From a final release, alpha/beta/rc start a "
             "cycle on the next patch version (1.2.4 -> 1.2.5a1); from a pre-release, patch "
             "finalises it (1.2.5rc1 -> 1.2.5) and stages only move forward",
        choices=["major", "minor", "patch", "alpha", "beta", "rc"]
    )

    parser.add_argument(
        "--new-version", "-v",
        type=validate_version_arg,
        help="Exact version to publish, overriding --version-type. Format: MAJOR.MINOR.PATCH with "
             "an optional aN / bN / rcN suffix"
    )

    parser.add_argument(
        "--cython", "-c",
        action="store_true",
        help="Use Cython for compilation"
    )

    parser.add_argument(
        "--cibuildwheel", "-cbw",
        nargs="*", metavar="X.Y", type=validate_python_version_arg,
        help="Build with cibuildwheel. Specify CPython versions (e.g. -cbw 3.12 3.13) "
             "or omit versions to use the existing cibuildwheel configuration."
    )

    parser.add_argument(
        "--minify", "-m",
        dest="minify",
        action="store_true",
        help="Minify the code before compilation. Requires --cython and no existing setup.py."
    )

    repository = parser.add_mutually_exclusive_group(required=True)
    repository.add_argument(
        "--repository-name", "-rn",
        help="Repository name (.pypirc)"
    )

    repository.add_argument(
        "--repository-url", "-ru",
        help="Upload URL of the index; bypasses ~/.pypirc"
    )

    parser.add_argument(
        "--username", "-u",
        help="Username; overrides the username in ~/.pypirc"
    )

    parser.add_argument(
        "--password", "-p",
        help="Password or API token; overrides the password in ~/.pypirc"
    )

    parser.add_argument(
        "--discard-version-bump",
        action="store_true",
        help="Publish without updating local version files, committing, tagging or pushing. "
             "Ignored during --dry-run."
    )

    parser.add_argument(
        "--skip-git-status-check",
        action="store_true",
        help="Skip the clean-tree check. Only committed files from HEAD are built."
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build the wheel and preview the upload without reading upload credentials, "
             "publishing, bumping the version, or changing Git (add --keep-dist to inspect the wheel)"
    )

    parser.add_argument(
        "--keep-dist",
        action="store_true",
        help="Leave dist/ in place after the run instead of deleting it, so the built wheel can "
             "be inspected or reused. New validated wheels replace the previous dist/."
    )

    parser.add_argument(
        "--verbose", "-V",
        action="store_true",
        help="Debug logging, including the full output of the build tool"
    )

    args = parser.parse_args(args)
    args.project_dir = args.project_dir.resolve()
    if not args.repository_url and not args.repository_name:
        parser.error("Repository name or URL must not be empty.")
    # --minify lives inside the generated Cython setup.py; the standard build has no hook for it.
    if args.minify and not args.cython:
        parser.error("--minify/-m only applies to Cython builds. Add --cython/-c, or drop --minify.")
    return args


class PackageDeploy:
    def __init__(self, argv=None):
        self.args = parse_args(sys.argv[1:] if argv is None else argv)
        if self.args.verbose:
            logging.getLogger().setLevel(logging.DEBUG)

    def load_project(self, project_dir: Path) -> tuple[DeployConfig, TOMLDocument]:
        pyproject_path = project_dir / "pyproject.toml"
        toml_config = load_config(pyproject_path)
        setup_path = project_dir / "setup.py"
        if self.args.minify and setup_path.exists():
            logger.error("--minify/-m requires a generated setup.py, but %s already exists. "
                         "Drop -m or move the existing setup.py out of the project.", setup_path)
            raise SystemExit(1)

        self.check_require_package(self.args.cython)
        package_dir = self.resolve_package_dir(project_dir, toml_config)
        source_root = resolve_source_root(project_dir, package_dir)
        if self.args.cython:
            self.check_cython_packages(project_dir, package_dir.resolve(), toml_config["project"]["name"])

        if self.args.dry_run:
            url, username, password = self.args.repository_url, None, None
        else:
            url, username, password = self.get_twine_upload_info()

        config = DeployConfig(
            package_name=toml_config["project"]["name"],
            project_dir=project_dir,
            package_dir=package_dir,
            source_root=source_root,
            pyproject_path=pyproject_path,
            version_type=self.args.version_type,
            new_version=self.args.new_version,
            use_cython=self.args.cython,
            use_cibuildwheel=self.args.cibuildwheel is not None,
            use_minifier=self.args.minify,
            repository_name=self.args.repository_name,
            repository_url=url,
            username=username,
            password=password,
            dry_run=self.args.dry_run,
            keep_dist=self.args.keep_dist,
            cibuildwheel_versions=self.args.cibuildwheel,
        )
        return config, toml_config

    def archive_head(self, tmp_dir: Path) -> Path:
        archive = tmp_dir / "head.tar"
        project = tmp_dir / "project"
        subprocess.run(
            ["git", "archive", "--format=tar", "--output", str(archive), "HEAD"],
            cwd=self.args.project_dir, check=True,
        )
        project.mkdir()
        with tarfile.open(archive) as source:
            if hasattr(tarfile, "data_filter"):
                source.extractall(project, filter="data")
            else:
                # Python 3.11 before extraction filters: only allow ordinary files inside the snapshot.
                for member in source:
                    target = (project / member.name).resolve()
                    if not target.is_relative_to(project) or not (member.isfile() or member.isdir()):
                        raise ValueError(f"Unsupported Git archive entry: {member.name}")
                source.extractall(project)
        # Even tracked build artifacts must not be mistaken for this run's output.
        for name in ("build", "dist"):
            path = project / name
            if path.exists():
                shutil.rmtree(path)
        return project

    def deploy(self):
        project_dir = self.args.project_dir
        dist_dir = project_dir / "dist"
        if self.args.skip_git_status_check:
            logger.warning("Git status check skipped. Building from HEAD. Uncommitted changes are excluded from the build.")
        else:
            self.check_git_status()

        try:
            with TemporaryDirectory(prefix=f"pkg-deploy-{project_dir.name}-") as tmp:
                snapshot = self.archive_head(Path(tmp).resolve())
                config, toml_config = self.load_project(snapshot)
                logger.info("Building %s from HEAD in %s", config.package_name, snapshot)
                for field, value in vars(config).items():
                    logger.info("%s: %s", field, "***MASKED***" if field == "password" else value)
                if not BuildStrategy.check_cibuildwheel_versions(config):
                    return False

                version = VersionManager(config.pyproject_path, toml_config)
                new_version = version.bump_version(config.version_type, config.new_version, dry_run=config.dry_run)
                if config.dry_run:
                    logger.info("DRY RUN: Would bump version to: %s", new_version)

                strategy = CythonBuildStrategy() if config.use_cython else StandardBuildStrategy()
                if not strategy.build(config, toml_config):
                    return False
                wheels = TwineUpload.get_wheel_files(config)
                if config.use_cython:
                    self.check_wheel_no_source_leak(snapshot / "dist")

                # Replace old artifacts only after all checks on the snapshot have passed.
                if dist_dir.exists():
                    shutil.rmtree(dist_dir)
                dist_dir.mkdir()
                wheel_files = [dist_dir / name for name in wheels]
                for wheel in wheel_files:
                    shutil.copyfile(snapshot / "dist" / wheel.name, wheel)

            uploaded = self.get_upload_strategy(config).upload(config, wheel_files)
        except Exception as exc:
            logger.error("Deployment failed: %s", exc, exc_info=True)
            return False

        if not uploaded:
            target = config.repository_name or config.repository_url
            logger.error(
                f"Upload incomplete: {config.package_name} {new_version} may be partially "
                f"published to {target}. Wheels retained in {dist_dir}. "
                "No local version update, Git commit, tag or push. Check the remote repository and "
                "upload only missing wheels from dist/. Do not rerun deploy: it replaces dist/."
            )
            return False

        if not config.keep_dist:
            try:
                shutil.rmtree(dist_dir)
            except OSError as exc:
                logger.warning("Could not clean %s: %s", dist_dir, exc)

        if config.dry_run:
            files = [project_dir / path.relative_to(snapshot) for path in version.touched_files]
            self.git_push(project_dir, new_version, files, dry_run=True)
            return True

        logger.info("Deploy succeeded: %s %s uploaded", config.package_name, new_version)
        if self.args.discard_version_bump:
            logger.info("--discard-version-bump: local version and Git left unchanged.")
            return True

        # The wheel is already published. Apply the exact version built from HEAD, not a second increment.
        try:
            path = project_dir / "pyproject.toml"
            local = VersionManager(path, load_config(path))
            local.bump_version(config.version_type, new_version)
            self.git_push(project_dir, new_version, local.touched_files)
        except Exception as exc:
            logger.error(
                f"{config.package_name} {new_version} is already published. Do not rerun deploy.\n"
                f"Version or Git update failed in {project_dir}: {exc}\n"
                "Check the repository state and finish the remaining steps manually."
            )
        return True

    def get_twine_upload_info(self):
        if not self.args.repository_name:
            # Explicit --repository-url: .pypirc is not consulted at all.
            url = self.args.repository_url
            username, password = get_credentials(username=self.args.username,
                                                 password=self.args.password,
                                                 url=url)
            return url, username, password

        try:
            repos = get_pypirc_info()["repositories"]
        except FileNotFoundError:
            # 'pypi' needs nothing from the file (token is prompted for); any other
            # name is a lookup into it, so the file must exist.
            if self.args.repository_name != "pypi":
                raise
            repos = {}

        is_pypi = self.args.repository_name == "pypi"
        if is_pypi:
            repository_info = repos.get("pypi", {})
            url = repository_info.get("repository") or "https://upload.pypi.org/legacy/"
        elif self.args.repository_name in repos:
            repository_info = repos[self.args.repository_name]
            url = repository_info.get("repository")
            if not url:
                raise ValueError(
                    f"Repository '{self.args.repository_name}' must have a 'repository' url in .pypirc. "
                    f"Only 'pypi' can omit the repository URL.")
        else:
            raise ValueError(
                f"Repository '{self.args.repository_name}' not found in .pypirc. "
                "Add it to .pypirc or use --repository-url instead of --repository-name."
            )
        username, password = get_credentials(
            username=self.args.username or repository_info.get("username"),
            password=self.args.password or repository_info.get("password"),
            url=url,
            is_pypi=is_pypi,
        )
        return url, username, password

    @staticmethod
    def check_require_package(cython: bool):
        required_packages = ["build", "twine", "tomlkit"]
        if cython:
            required_packages.append("Cython")

        missing_packages = []
        for package in required_packages:
            try:
                __import__(package)
            except ImportError:
                missing_packages.append(package)

        if missing_packages:
            logger.error(f"Missing required packages: {', '.join(missing_packages)}")
            logger.error(f"Install them with: pip install {' '.join(missing_packages)}")
            raise ValueError("Missing required packages")

    def resolve_package_dir(self, project_dir: Path, toml_config: TOMLDocument) -> Path:
        package_dir = project_dir / toml_config["project"]["name"].replace("-", "_")
        if self.args.package_dir is not None:
            relative = self.args.package_dir
            if relative.is_absolute():
                relative = relative.resolve().relative_to(self.args.project_dir)
            package_dir = project_dir / relative
        else:
            pkg_dir_candidates = []
            setuptools = toml_config.get("tool", {}).get("setuptools", {})
            packages = setuptools.get("packages", {})
            where = packages.get("find", {}).get("where") if isinstance(packages, dict) else None
            if where and isinstance(where, list):
                pkg_dir_candidates.append(where[0])
            elif where is not None:
                logger.warning("'tool.setuptools.packages.find.where' is not a list; skipping.")

            # Safely extract first value from 'package-dir' dict
            package_dir_map = setuptools.get("package-dir")
            if isinstance(package_dir_map, dict) and package_dir_map:
                first_value = next(iter(package_dir_map.values()))
                if isinstance(first_value, str):
                    pkg_dir_candidates.append(first_value)
                else:
                    logger.warning("'tool.setuptools.package-dir' values should be strings; skipping.")

            if len(set(pkg_dir_candidates)) > 1:
                raise ValueError(
                    f"Package directory from toml are not the same: {pkg_dir_candidates}. "
                    f"'tool.setuptools.packages.find.where' and 'tool.setuptools.package-dir' "
                    f"must point at the same directory. Fix {project_dir / 'pyproject.toml'}, "
                    f"or pass --package-dir to override both."
                )
            elif len(pkg_dir_candidates) == 0:
                logger.warning(f"No entry point find, use the default directory: {package_dir}")
            else:
                package_dir = project_dir / pkg_dir_candidates[0]

        if not package_dir.exists():
            raise FileNotFoundError(f"Failed to resolve package directory, directory not found: {package_dir}")
        return package_dir

    def check_cython_packages(self, project_dir: Path, package_dir: Path, project_name: str):
        # In a flat layout, scan the package, not sibling tests or virtual environments.
        flat_package = project_dir / project_name.replace("-", "_")
        if package_dir == project_dir:
            package_dir = flat_package

        # A configured source root (e.g. src/ or custom/path/) isn't a package.
        is_root = package_dir.name == "src" or (self.args.package_dir is None and package_dir != flat_package)
        # Cython derives module names from the entire chain of package directories.
        checked = {package_dir if is_root else package_dir.parent}
        for source in package_dir.rglob("*.py"):
            directory = source.parent
            while directory not in checked:
                init = directory / "__init__.py"
                if not init.is_file():
                    logger.error("Cython build aborted: missing %s (required by %s)", init, source)
                    raise SystemExit(1)
                checked.add(directory)
                directory = directory.parent

    @staticmethod
    def check_wheel_no_source_leak(dist_dir: Path):
        """Inspect built wheels and refuse to continue if any source or
        intermediate file leaked in. A Cython build should ship only compiled
        extensions (.pyd/.so) plus __init__.py; anything else means a module
        failed to cythonize or was excluded. Raises ValueError on a leak."""
        wheels = sorted(dist_dir.glob("*.whl"))
        if not wheels:
            raise ValueError(f"No wheel found under {dist_dir} to inspect for source leaks")

        source_suffixes = {".c", ".cpp", ".cxx", ".pyx", ".pxd", ".h", ".hpp", ".pdb"}
        leaks = {}
        for wheel in wheels:
            found = []
            with zipfile.ZipFile(wheel) as zf:
                for name in zf.namelist():
                    if name.endswith("/"):
                        continue
                    # Wheel metadata is not importable package content.  Do not skip
                    # .data/purelib or .data/platlib: installers move those files into
                    # site-packages, so source files there are leaks too.
                    if ".dist-info/" in name:
                        continue
                    base = name.rsplit("/", 1)[-1]
                    suffix = Path(base).suffix.lower()
                    if suffix == ".py" and base.lower() != "__init__.py":
                        found.append(name)
                    elif suffix in source_suffixes:
                        found.append(name)
            if found:
                leaks[wheel.name] = found

        if leaks:
            detail = "\n".join(
                f"  {w}:\n" + "\n".join(f"      - {f}" for f in files)
                for w, files in leaks.items()
            )
            raise ValueError(
                "Source leak detected in built wheel(s) - refusing to upload.\n"
                "A Cython build should contain only compiled extensions (.pyd/.so) "
                "plus __init__.py, but these source/intermediate files were found:\n"
                f"{detail}\n"
                "Likely a module failed to cythonize or was excluded from the build."
            )
        logger.info(f"Wheel source-leak check passed for: {[w.name for w in wheels]}")

    def check_git_status(self):
        logger.info("Checking git status, --porcelain to make sure git repo is clean")
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=self.args.project_dir,
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise IOError(f"Git command failed: {result.stderr.strip()}")
        if result.stdout.strip():
            raise IOError(f"Git repo is NOT clean: \n{result.stdout}")

    @staticmethod
    def git_push(project_dir: Path, new_version: str, files: list, dry_run: bool = False):
        paths = [str(f) for f in files]
        try:
            if dry_run:
                logger.info(f"DRY RUN: Would run: git add -- {' '.join(paths)}")
                logger.info(f"DRY RUN: Would run: git commit -m 'Bump version to {new_version}'")
                tag_name = f"v{new_version}"
                logger.info(f"DRY RUN: Would create Git tag: {tag_name}")
                logger.info("DRY RUN: Would run: git push --follow-tags")
                logger.info('DRY RUN: Git push simulation completed')
            else:
                subprocess.check_output(['git', 'add', '--', *paths], stderr=subprocess.STDOUT, cwd=project_dir)
                subprocess.check_output(['git', 'commit', '-m', f'Bump version to {new_version}'], stderr=subprocess.STDOUT, cwd=project_dir)
                tag_name = f"v{new_version}"

                # Check if the tag already exists
                result = subprocess.run(['git', 'tag', '-l', tag_name], capture_output=True, text=True,
                                        cwd=project_dir, check=True)
                if result.stdout.strip():
                    logger.warning(f"Warning: Git tag {tag_name} already exists, skipping tag creation")
                else:
                    subprocess.check_output(['git', 'tag', '-a', tag_name, '-m', f'Release {tag_name}'], stderr=subprocess.STDOUT, cwd=project_dir)
                    logger.info(f"Created Git tag: {tag_name}")

                subprocess.check_output(['git', 'push', '--follow-tags'], stderr=subprocess.STDOUT, cwd=project_dir)
                logger.info('Git push completed')
        except subprocess.CalledProcessError as ex:
            detail = ex.stderr or ex.output or str(ex)
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            raise RuntimeError(f"{' '.join(ex.cmd)} failed (exit {ex.returncode}): {detail.strip()}") from ex

    @staticmethod
    def get_upload_strategy(config) -> Upload:
        return TwineUpload()


def main(argv=None):
    sys.exit(0 if PackageDeploy(argv).deploy() else 1)


if __name__ == "__main__":
    main()
