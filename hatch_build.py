"""refcheck's version, read from this checkout whatever repository the caller's git variables name.

hatchling runs this file as the project's version source, `source = "code"` in
pyproject.toml, and evaluates `version_of_this_checkout()`. The version still
comes from git through uv-dynamic-versioning, with its settings in
pyproject.toml.

pre-commit installs a `language: python` hook by building it inside the commit
that first needs it, and git exports that commit's GIT_DIR and GIT_INDEX_FILE
to the build. GIT_DIR outranks discovery of the directory git runs in. In a
commit from a linked worktree, `git describe` would then read the committing
repository. Its version is the wrong one to stamp, and one that is not semver
fails the build. Without the variables, git describes this checkout, or fails
and the fallback version applies.

The whole GIT_ prefix goes, as in the test suite's isolation:
GIT_WORK_TREE, GIT_COMMON_DIR and GIT_OBJECT_DIRECTORY redirect the same read,
and describing a checkout needs none of git's settings from the environment.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hatchling.plugin.manager import PluginManager

CHECKOUT = Path(__file__).parent


@contextmanager
def without_git_variables() -> Iterator[None]:
    inherited = {name: value for name, value in os.environ.items() if name.startswith('GIT_')}
    for name in inherited:
        del os.environ[name]
    try:
        yield
    finally:
        os.environ.update(inherited)


def version_of_this_checkout() -> str:
    source = PluginManager().version_source.get('uv-dynamic-versioning')
    with without_git_variables():
        return source(str(CHECKOUT), {}).get_version_data()['version']
