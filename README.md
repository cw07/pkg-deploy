# pkg-deploy

Modern Python Package Deployment Tool

## What is it

`pkg-deploy` is a comprehensive Python package deployment tool that streamlines the process of building, versioning, and publishing Python packages to PyPI and private repositories. It supports both standard and Cython builds, automatic version management, and seamless Git integration.

## Features

- **Automatic Version Management**: Support for semantic versioning with patch, minor, major, alpha, beta, and release candidate bumps
- **Flexible Build System**: Standard Python builds and optimized Cython compilation
- **Code Minification**: Optionally shrink the code before Cython compilation
- **Source Leak Check**: Cython wheels may include `__init__.py`. Other `.py` files and intermediate C/C++ sources block upload.
- **Multiple Repository Support**: Deploy to PyPI, private Nexus repositories, and custom package indexes
- **Git Integration**: Automatic tagging and commit management
- **Dry Run Mode**: Build the wheel without publishing it, bumping the version, or touching Git
- **Interactive Authentication**: Secure credential input with API token support
- **Automatic Cleanup**: Clean removal of build artifacts after deployment

## Installation

### Requirements

- Python 3.11.4 or newer to run `pkg-deploy`
- Git on `PATH` and a project committed to `HEAD` (also required for dry runs)
- Docker, only for `--cibuildwheel` on Linux

### From PyPI

```bash
pip install pkg-deploy
# or, as a standalone tool managed by uv
uv tool install pkg-deploy
```

## Migrating from 1.x to 2.0

- **Python:** The minimum Python version for running `pkg-deploy` increased from 3.8 to
  3.11.4. This does not change the Python versions your project supports.
- **Package layout:** Remove `--package-dir` from your commands. For `src/demo/`, set
  `where = ["src"]` under `[tool.setuptools.packages.find]` in `pyproject.toml`.
  The TOML `package-dir` setting is still supported. See [Source Root](#source-root).
- **Build inputs:** All builds, including dry runs, use `git archive HEAD`. Commit your
  changes before building. Even with `--skip-git-status-check`, staged and unstaged
  changes are excluded from the wheel.
- **Repository:** Specify exactly one of `-rn` (repository name) or `-ru` (upload URL),
  including for dry runs. If your script passed both, keep the one you want to use.

## Quick Start

### Basic Usage

After installing pkg-deploy, navigate to your project directory (the folder containing your
pyproject.toml) and use the pkg-deploy command directly. Both common layouts work:

```text
src layout                          flat layout
my-package/                         my-package/
├── src/                            ├── my_package/
│   └── my_package/                 │   ├── __init__.py
│       ├── __init__.py             │   └── main.py
│       └── main.py                 ├── pyproject.toml
├── pyproject.toml                  └── README.md
└── README.md
```

For a src layout, declare `where = ["src"]` under `[tool.setuptools.packages.find]` in
`pyproject.toml` (see [Source Root](#source-root)). For a flat layout, `pkg-deploy` uses
explicit `packages` or `include` settings first, otherwise it looks for a package matching
the project name (`my-package` → `my_package/`).

#### Running the Deployment

Use the `pkg-deploy` command with your desired arguments:

```bash
# Deploy with patch version bump to PyPI
pkg-deploy --repository-name pypi --version-type patch

# Deploy to a private repository not listed in ~/.pypirc; credentials are prompted for
pkg-deploy --repository-url https://nexus.example.com/repository/pypi-internal/ --version-type minor

# Dry run to test configuration
pkg-deploy --repository-name pypi --version-type patch --dry-run
```

### What gets built and published

All modes, including `-c`, `-cbw` and `--dry-run`, build a temporary snapshot of the project
from `git archive HEAD`. Commit the files needed for the build first. The snapshot has no
`.git` directory, uncommitted files, or contents of Git submodules. Git's `export-ignore`
rules apply. Use `TMPDIR` on Linux to select a writable temporary location if needed.

1. For a real release, set the new version in the snapshot. A dry run builds the current
   committed version and previews the proposed bump.
2. Build and match wheels by project name and version. Cython wheels also undergo a source
   leak check. A dry run previews the upload directly from the snapshot without touching the
   project's `dist/`, unless `--keep-dist` is specified.
3. For a real release or `--keep-dist`, replace the project's `dist/` with the selected wheels.
   Real uploads use those files after the temporary directory is removed.
4. After a confirmed upload, write the published version to the original `pyproject.toml`
   and configured version files, then commit, tag and push. `--discard-version-bump` skips
   this entire step. If Git fails after publication, finish the Git steps manually; do not republish.

## Configuration

### pyproject.toml

The committed `pyproject.toml` must declare `[project].name` and `[project].version`.
Extra version files configured with `[[tool.bumpversion.file]]` must be inside the project.

Ensure your `pyproject.toml` includes the required project metadata:

```toml
[build-system]
requires = ["setuptools>=70"]
build-backend = "setuptools.build_meta"

[project]
name = "your-package-name"
version = "1.0.0"
description = "Your package description"
requires-python = ">=3.11"
authors = [
    { name = "Your Name", email = "your.email@example.com" },
]
readme = "README.md"
dependencies = [
    "dependency1",
    "dependency2",
]

[tool.setuptools]
package-dir = {"" = "src"}
zip-safe = false

[tool.setuptools.packages.find]
where = ["src"]

# Optional: extra files to bump alongside pyproject.toml (otherwise only pyproject.toml changes)
[[tool.bumpversion.file]]
filename = "src/your_package/__init__.py"
search = '__version__ = "{current_version}"'
replace = '__version__ = "{new_version}"'
```

For a flat layout, omit the `src` paths above and update the bumpversion filename
to point to your package, e.g. `your_package/__init__.py`.

### Source Root

`pkg-deploy` reads the source root from the committed `pyproject.toml`. Use either setting
below, or both if they refer to the same directory:

```toml
[tool.setuptools]
package-dir = {"" = "src"}

[tool.setuptools.packages.find]
where = ["src"]
```

The root is relative to the project directory, not the directory you run the command from.
For `lib/demo/module.py`, set `where = ["lib"]`. Point to the directory containing the
packages, not to `lib/demo/`. Only one source root is supported, and it must exist inside
the project. An explicit list such as `packages = ["demo", "demo.sub"]` names packages,
not a source root.

If neither setting supplies a source root, it defaults to `.` (flat layout).
An explicit `[tool.setuptools]` package list such as `packages = ["other", "other.sub"]`
takes precedence over the project name. Alternatively, select packages by pattern:

```toml
[tool.setuptools.packages.find]
where = ["."]
include = ["other", "other.*"]
```

In both layouts, every directory in an explicit `packages` list must exist in HEAD.
`pkg-deploy` preserves declared and discovered packages even when they have no `.py`
files. Data-only packages and empty selections are allowed. An empty selection does
not fall back to the project name and may produce a metadata-only wheel.

For a flat layout without `packages` or `include`, a project named `my-package`
still requires `my_package/` next to `pyproject.toml`.

With `--cython` (`-c`), only selected packages and their parent packages are checked
for `__init__.py` before the version bump. For example, `src/demo/sub/module.py` requires
`demo/__init__.py` and `demo/sub/__init__.py`, but not `src/__init__.py`. To skip
`src/tests/` and its subpackages, set `exclude = ["tests", "tests.*"]` under
`[tool.setuptools.packages.find]`.
For flat layouts, the generated Cython build includes only selected packages.
Sibling directories such as `tests/` are excluded unless explicitly selected.


### .pypirc Configuration

Specify exactly one of `-rn` (`--repository-name`) or `-ru` (`--repository-url`), even for
`--dry-run`. Passing both or neither is an error.

With `-rn`, the username and password are resolved independently: command-line options
(`-u`, `-p`) override the named section in `.pypirc`. Only missing values are prompted for.
For example, `-rn private -u alex` uses `alex` with the password from `[private]` if present.
`-rn pypi` works without a config file and defaults to `__token__` when no username is given.
`-ru` bypasses `.pypirc` entirely. Dry runs do not read or prompt for credentials.

Configuration file location:
- Unix/macOS: `~/.pypirc`
- Windows: `C:\Users\username\.pypirc`

```ini
[distutils]
index-servers =
    pypi
    private-repo

[pypi]
repository = https://upload.pypi.org/legacy/
username = __token__
password = pypi-your-api-token-here

[private-repo]
repository = https://nexus.example.com/repository/pypi-internal/
username = your-username
password = your-password
```

## Usage Examples

### Version Management

```bash
# Patch version bump (1.0.0 -> 1.0.1)
pkg-deploy --repository-name pypi --version-type patch

# Minor version bump (1.0.1 -> 1.1.0)
pkg-deploy --repository-name pypi --version-type minor

# Major version bump (1.1.0 -> 2.0.0)
pkg-deploy --repository-name pypi --version-type major

# Use specific version
pkg-deploy --repository-name pypi --new-version 2.1.0

# Pre-release cycle. From a final release, alpha/beta/rc start a cycle on the
# NEXT patch version, because PEP 440 sorts 1.2.4a1 before 1.2.4 and a pre-release
# published after its final would be invisible to pip.
pkg-deploy --repository-name pypi --version-type alpha  # 1.2.4    -> 1.2.5a1
pkg-deploy --repository-name pypi --version-type alpha  # 1.2.5a1  -> 1.2.5a2
pkg-deploy --repository-name pypi --version-type beta   # 1.2.5a2  -> 1.2.5b1
pkg-deploy --repository-name pypi --version-type rc     # 1.2.5b1  -> 1.2.5rc1
pkg-deploy --repository-name pypi                       # 1.2.5rc1 -> 1.2.5  (patch finalises)
```

Rules for pre-releases:

- Stages only move forward (`alpha` → `beta` → `rc`); any can be skipped, none can be revisited.
  `1.2.5rc1 --version-type alpha` is refused — use `--new-version` to force a value.
- `patch` (the default) on a pre-release drops the suffix: `1.2.5a1`, `1.2.5b1` and `1.2.5rc1`
  all finalise to `1.2.5`.
- `minor` / `major` on a pre-release abandon the cycle: `1.2.5rc1` → `1.3.0` / `2.0.0`.
- A pre-release of the next *minor* (`1.3.0a1`) is not inferred — pass it explicitly with
  `--new-version 1.3.0a1`.

### Cython Builds

```bash
# Build with Cython optimization
pkg-deploy --repository-name pypi --version-type patch --cython

# Cython build for a private repository; credentials are prompted for
pkg-deploy --repository-url https://nexus.example.com/repository/pypi-internal/ --cython

# Cython build with code minification
pkg-deploy --repository-name pypi --version-type patch --cython --minify
```

#### How `setup.py` is handled

A Cython build needs a `setup.py`. With `--minify` (`-m`), an existing `setup.py` stops
the release before the version bump. The generated script and minifier use the same list
of modules, excluding `__init__.py`.

`pkg-deploy` minifies each selected file once in the temporary HEAD snapshot, before
starting `build` or `cibuildwheel`. All Python targets reuse those files. The interpreter
running `pkg-deploy` must understand the project's Python syntax.

Without `--minify`, the following rules apply:

| Situation | Behaviour |
|---|---|
| No `setup.py` | One is generated for the build and deleted again during cleanup |
| `setup.py` exists and contains `cythonize` | Yours is used as-is and never overwritten |
| `setup.py` exists without `cythonize` | The build stops with `FileExistsError` — back it up or migrate it to `pyproject.toml` |

For Cython builds, `pkg-deploy` temporarily adds missing dependencies to
`[build-system].requires`: `setuptools` and `Cython>=3.3.0`. `python-minifier` is a dependency
of `pkg-deploy` itself, not injected into the target build.
Existing declarations are preserved, including any Cython version constraint.
The build uses `setuptools.build_meta`. The generated script, build dependencies and
minified sources stay in the temporary snapshot.

### Multiple Python Version Builds with cibuildwheel

Pass CPython versions after `--cibuildwheel` or `-cbw` to build them in one run.
The Python version used to run `pkg-deploy` does not set the minimum Python version of the target project.
For example, `-cbw 3.12 3.13` sets `CIBW_BUILD="cp312-* cp313-*"` for the build process
without overriding the architecture settings. Without versions, cibuildwheel uses its existing configuration.
If any explicitly requested version has no matching build target, deployment stops before
the version bump and reports the missing versions.

cibuildwheel builds for the operating system it is running on: on Linux it produces manylinux
wheels (inside Docker), on macOS macOS wheels, on Windows Windows wheels. To cover several
platforms, run `pkg-deploy --cibuildwheel` once on each — it does not cross-compile.

#### Benefits
- **Multiple Python Versions**: One run yields a wheel for every version in `build = "cp311-* cp312-* ..."`
- **Proper Platform Tags**: Wheels are tagged and (on Linux) audited for manylinux compatibility

#### Requirements
- **Docker (Linux only)**: Docker must be installed and running when building on Linux
- **cibuildwheel**: Installed together with `pkg-deploy`
- **Sufficient disk space**: One build environment per Python version

#### Configuration

Add cibuildwheel configuration to your `pyproject.toml` (Optional):

```toml
[tool.cibuildwheel]
# Specify which Python versions to build for
build = "cp311-* cp312-* cp313-*"
before-build = "pip install Cython"

[tool.cibuildwheel.macos]
# Ensure Cython is available for macOS builds
before-build = "pip install Cython"

[tool.cibuildwheel.windows]
# Ensure Cython is available for Windows builds
before-build = "pip install Cython"
```

#### Usage Examples

```bash
# Build for CPython 3.12 and 3.13 without publishing
pkg-deploy -rn pypi -c -m -cbw 3.12 3.13 --dry-run --keep-dist

# Cython build for every configured Python version
pkg-deploy --repository-name pypi --version-type patch --cython --cibuildwheel

# Same, to a private repository; credentials are prompted for
pkg-deploy --repository-url https://nexus.example.com/repository/pypi-internal/ --cython --cibuildwheel

# Dry run to check the cibuildwheel configuration
pkg-deploy --repository-name pypi --cython --cibuildwheel --dry-run
```

#### Limitations
- **Build Time**: Each Python version is compiled separately, so runs take proportionally longer
- **Docker Dependency**: Linux builds require Docker to be installed and running
- **One platform per run**: Wheels for other operating systems need a run on that system

### Advanced Options

```bash
# Custom project directory
pkg-deploy --project-dir /path/to/project --repository-name pypi

# Publish without writing the version to the working tree or recording it in Git
pkg-deploy --repository-name pypi --new-version 1.2.3 --discard-version-bump

# Verbose logging
pkg-deploy --repository-name pypi --verbose

# Dry run with verbose output
pkg-deploy --repository-name pypi --dry-run --verbose

# Build, keep the wheel under dist/ for inspection, publish nothing
pkg-deploy --repository-name pypi --dry-run --keep-dist
```

## Command Line Interface

### Arguments

- `--project-dir`: Project directory (default: current directory)
- `--version-type, -vt`: Version bump type: patch, minor, major, alpha, beta, or rc
- `--new-version, -v`: Specify exact version number (overrides version-type). Must match `MAJOR.MINOR.PATCH` with an optional `aN` / `bN` / `rcN` suffix — `1.2`, `1.2.3.post1` and `1.2.3dev1` are rejected
- `--cython, -c`: Enable Cython compilation for performance
- `--minify, -m`: Minify the code before compilation. Requires `--cython` and no existing `setup.py`.
- `--cibuildwheel, -cbw [X.Y ...]`: Build for the specified CPython versions, or use the existing cibuildwheel configuration (requires Docker on Linux)
- `--repository-name, -rn`: Section name in `~/.pypirc` to take the URL and credentials from. For `pypi`, the URL defaults to `https://upload.pypi.org/legacy/` if omitted, and the token is prompted for if not stored. The selected URL takes precedence over `TWINE_REPOSITORY_URL`.
- `--repository-url, -ru`: Direct upload URL instead of `-rn`. Bypasses `.pypirc` and prompts for missing credentials on real uploads.
- `--username, -u`: Authentication username (optional if configured in .pypirc)
- `--password, -p`: Authentication password/token (optional if configured in .pypirc)
- `--discard-version-bump`: Publish without changing local versions, committing, tagging or pushing. Use `--new-version` on the next release to avoid reusing a published version.
- `--skip-git-status-check`: Warn and skip the clean-tree check. Local edits are **not built**, but staged changes and edits to version files can still enter the release commit.
- `--dry-run`: Build the current HEAD version and preview the upload without reading credentials, publishing or changing Git. The project's `dist/` is untouched unless you add `--keep-dist`. `--discard-version-bump` is ignored.
- `--keep-dist`: Keep the wheels in `dist/` after success or a dry run. Add `dist/` to `.gitignore` if you keep wheels between runs.
- `--verbose, -V`: Debug logging, including the full output of the build tool (which packages the isolated build environment installed, which modules were cythonized, compiler warnings)

A failed build or wheel check leaves the original `dist/` untouched. If the old directory
cannot be replaced, upload does not start. The original `build/` is never cleaned by the tool.

## Environment Support

Standard and Cython builds run `python -m build --wheel` with the Python interpreter
running `pkg-deploy`, regardless of how the environment was created. Use
`--cibuildwheel` (`-cbw`) to build for multiple Python versions instead.

Declare any additional build-time dependencies in `[build-system].requires`
so they are available in the isolated build environment.

## Security Considerations

### API Tokens (Recommended)

For PyPI, use API tokens instead of passwords:

1. Generate token at https://pypi.org/manage/account/token/
2. Use `__token__` as username
3. Use the generated token as password

### Credential Storage

- Store credentials in `.pypirc` for reusability
- Credentials are handed to twine through the `TWINE_USERNAME` / `TWINE_PASSWORD` environment
  variables of the child process, never on its command line, so they do not show up in `ps` or
  in any logged command
- Leave `--username` / `--password` off the command line and let `pkg-deploy` prompt for them
  instead — the prompt uses `getpass`, so nothing is echoed or kept in your shell history

## Troubleshooting

### Common Issues

**Twine upload failed or was interrupted**

The repository may already contain some or all of the wheels. If Twine reports a failure,
`pkg-deploy` exits with code 1 and keeps `dist/` even without `--keep-dist`. Local version
files and Git remain unchanged. Check the remote release against the retained files and
upload only missing wheels. Do not rerun deployment: newly validated wheels replace `dist/`.

**Git Repository Not Clean**
```
Error: Git repo is NOT clean
```
Solution: Commit or stash your changes before deployment, or use `--skip-git-status-check`.

**Missing Dependencies**
```
Error: Missing required packages: build, twine
```
Solution: Install the missing packages. `build`, `twine` and `tomlkit` are always
required; `--cython` additionally requires `Cython`.

**Cython Build Conflicts**
```
Error: Cannot build Cython code: setup.py already exists
```
Solution: Back up the existing `setup.py`, add a `cythonize` call to it so `pkg-deploy` uses it
as-is, or migrate its configuration to `pyproject.toml`. See
[How `setup.py` is handled](#how-setuppy-is-handled).

**Source Leak Detected**
```
ValueError: Source leak detected in built wheel(s) - refusing to upload.
```
Solution: The listed files should have been compiled but were not. Check that every directory
holding those modules has an `__init__.py`.

**Missing or conflicting source root**

Check the [source root](#source-root) in `pyproject.toml`. If the package is in `src/`,
set `where = ["src"]` under `[tool.setuptools.packages.find]`. If you also set
`package-dir = {"" = "src"}`, the two paths must agree. Commit both the configuration
and the sources: the build only sees files in `HEAD`.

**Build Failures**
```
ValueError: Cython build failed,
stdout: ...
stderr: ...
```
Solution: `pkg-deploy` reports the underlying build tool's output verbatim — read the `stderr`
section first. For `--cibuildwheel` on Linux, check that Docker is installed and running,
verify your `[tool.cibuildwheel]` configuration, and make sure there is enough disk space.
`pkg-deploy` itself does not check for Docker, so a missing daemon surfaces as a cibuildwheel
error inside this output.

**Authentication Failures**
```
Error: 403 Forbidden
```
Solution: Verify credentials, or use API tokens for PyPI. Omitting `--username` / `--password`
makes `pkg-deploy` prompt for them interactively.

### Debug Mode

Enable verbose logging for detailed troubleshooting:

```bash
pkg-deploy --repository-name pypi --verbose --dry-run
```

---

**pkg-deploy** - Streamlining Python package deployment since 2025.
