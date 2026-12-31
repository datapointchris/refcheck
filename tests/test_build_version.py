"""The build stamps refcheck's own version, whatever repository the caller's git variables name.

pre-commit builds this hook with `pip install .` inside the commit that first
needs it, and git exports that commit's GIT_DIR and GIT_INDEX_FILE to the
build. From a linked worktree, GIT_DIR names the committing repository, so the
version read described that repository instead of this checkout. Its describe,
`v1-2-g<sha>` in the case measured, is not semver, and the build failed.
"""

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ['git', '-c', 'user.email=t@t', '-c', 'user.name=T', *args],
        cwd=root,
        capture_output=True,
        check=True,
    )


@pytest.fixture(scope='module')
def another_repository(tmp_path_factory) -> Path:
    """A repository whose `git describe` reads `v1-2-g<sha>`, which semver refuses."""
    root = tmp_path_factory.mktemp('committing-repository')
    git(root, 'init')
    git(root, 'commit', '--allow-empty', '-m', 'first')
    git(root, 'tag', 'v1')
    git(root, 'commit', '--allow-empty', '-m', 'second')
    git(root, 'commit', '--allow-empty', '-m', 'third')
    return root


def uv() -> str:
    found = os.environ.get('UV') or shutil.which('uv')
    if found is None:
        pytest.fail('no uv on PATH or in $UV, so the build cannot run')
    return found


@pytest.fixture(scope='module')
def uv_cache() -> str:
    """uv's cache under the real HOME, read before any test points HOME at its own directory.

    Each test's HOME is new, so without this every build downloads its backend again.
    """
    return subprocess.run([uv(), 'cache', 'dir'], capture_output=True, text=True, check=True).stdout.strip()


def built_version(source: Path, out_dir: Path, uv_cache: str, extra_environment: dict[str, str]) -> str:
    """Build the wheel the way pre-commit's install does, and read the version it stamped."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}
    environment['UV_CACHE_DIR'] = uv_cache
    environment.update(extra_environment)
    build = subprocess.run(
        [uv(), 'build', '--wheel', '--out-dir', str(out_dir), str(source)],
        capture_output=True,
        text=True,
        env=environment,
    )
    assert build.returncode == 0, build.stderr
    (wheel,) = out_dir.glob('refcheck-*.whl')
    with zipfile.ZipFile(wheel) as archive:
        metadata_name = next(name for name in archive.namelist() if name.endswith('.dist-info/METADATA'))
        metadata = archive.read(metadata_name).decode()
    return next(line.removeprefix('Version: ') for line in metadata.splitlines() if line.startswith('Version: '))


@pytest.fixture(scope='module')
def own_version(pytestconfig, tmp_path_factory, uv_cache) -> str:
    return built_version(pytestconfig.rootpath, tmp_path_factory.mktemp('plain-build'), uv_cache, {})


@pytest.mark.parametrize(
    'variable, value_under',
    [('GIT_DIR', '.git'), ('GIT_INDEX_FILE', '.git/index')],
)
def test_the_build_ignores_another_repository_named_by_the_callers_git_variables(
    pytestconfig, tmp_path, another_repository, uv_cache, own_version, variable, value_under
):
    version = built_version(pytestconfig.rootpath, tmp_path, uv_cache, {variable: str(another_repository / value_under)})

    assert version == own_version
