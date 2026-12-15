"""GitHub URLs that name a file at a branch of a listed repo, read as that file's path.

A page that links another repo's file on GitHub names that repo and a path
inside it as surely as `<repo-name>/path` does. The URL also names a ref. A
branch moves with the repo, so a move breaks the link. A commit sha or a tag
names the file as it stood then, and a later move leaves the link working.
"""

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from . import git

# A file or directory as GitHub's page, its raw view or its raw host spells it.
# The path stops at a query, a fragment such as `#L12`, a quote or a bracket.
FILE_URL = re.compile(
    r'https?://(?:(?:www\.)?github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?:blob|tree|raw)'
    r'|raw\.githubusercontent\.com/(?P<raw_owner>[\w.-]+)/(?P<raw_repo>[\w.-]+))'
    r'/(?P<ref_and_path>[\w./%@+~-]+)'
)


@dataclass(frozen=True)
class NamedFile:
    """A file a URL names: the listed repo's physical home, and the path inside it."""

    home: Path
    path: str


class GitHubFileUrls:
    """Reads a URL's owner and repo as a listed repo, and its ref as one of that repo's branches.

    `homes` is keyed by owner and repo name in lowercase, because GitHub
    matches both without case. Which names are branches is asked of the
    listed checkout once and kept, since every walked repo asks about the
    same few.
    """

    def __init__(self, homes: dict[tuple[str, str], Path]):
        self.homes = homes
        self.branches: dict[Path, frozenset[str]] = {}

    def named_on(self, line: str) -> Iterator[NamedFile]:
        """Each file a URL on this line names at a branch of a listed repo."""
        if not self.homes or 'github' not in line:
            return
        for match in FILE_URL.finditer(line):
            owner = match['owner'] or match['raw_owner']
            repo = match['repo'] or match['raw_repo']
            home = self.homes.get((owner.lower(), repo.lower()))
            if home is None:
                continue
            path = self.path_at_a_branch(home, match['ref_and_path'].rstrip('.'))
            if path:
                yield NamedFile(home=home, path=unquote(path))

    def path_at_a_branch(self, home: Path, ref_and_path: str) -> str | None:
        """The path after the ref, or None where the ref names no branch of this repo.

        A branch may hold a `/`, so the ref is the shortest leading run of
        segments that names one. GitHub's raw links spell the ref
        `refs/heads/<branch>`.
        """
        segments = ref_and_path.split('/')
        if segments[:2] == ['refs', 'heads']:
            segments = segments[2:]
        branches = self.branches_of(home)
        for cut in range(1, len(segments)):
            if '/'.join(segments[:cut]) in branches:
                return '/'.join(segments[cut:]).rstrip('/') or None
        return None

    def branches_of(self, home: Path) -> frozenset[str]:
        known = self.branches.get(home)
        if known is None:
            known = self.branches[home] = read_branches(home)
        return known


def read_branches(home: Path) -> frozenset[str]:
    """Every branch name the checkout knows, local or fetched from a remote.

    A checkout git cannot read knows none, so no URL into it is read as a branch.
    """
    try:
        output = git.run(['for-each-ref', '--format=%(refname)', 'refs/heads', 'refs/remotes'], cwd=home)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return frozenset()
    names = set()
    for refname in output.splitlines():
        if refname.startswith('refs/heads/'):
            names.add(refname.removeprefix('refs/heads/'))
        else:
            _, _, branch = refname.removeprefix('refs/remotes/').partition('/')
            if branch:
                names.add(branch)
    return frozenset(names)
