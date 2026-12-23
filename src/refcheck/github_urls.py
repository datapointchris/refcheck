"""GitHub URLs that name a file on a repo's default branch, read as that file's path.

A page that links another repo's file on GitHub names that repo and a path
inside it as surely as `<repo-name>/path` does. The URL also names a ref. A
move lands on the default branch, so a link to that branch breaks with it.
Another branch, a commit sha or a tag names a tree the move leaves alone, so
that link keeps working.

The repo is a listed one, matched by the owner and name its registry entry
declares, or the scanned repo itself, matched by the GitHub repo its `origin`
remote names.
"""

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote
from urllib.parse import urlsplit

from . import git

URL_START = re.compile(r'https?://', re.IGNORECASE)

# The WHATWG URL standard percent-encodes these in a path, so a written URL
# never holds one and the first ends it.
NEVER_IN_A_PATH = frozenset(' \t"<>`{}')

CLOSES = {')': '(', ']': '['}

# GitHub's autolinker leaves these off the end of a link, as the prose's own punctuation.
TRAILING_PUNCTUATION = '?!.,:*_~'

PAGE_HOSTS = frozenset({'github.com', 'www.github.com'})
PAGE_KINDS = frozenset({'blob', 'tree', 'raw'})
RAW_HOST = 'raw.githubusercontent.com'

# `https://github.com/<owner>/<repo>`, `git@github.com:<owner>/<repo>` or `ssh://git@github.com/<owner>/<repo>`.
GITHUB_REMOTE = re.compile(
    r'(?:[a-z][a-z0-9+.-]*://)?(?:[^@/]+@)?(?:www\.)?github\.com(?::\d+)?[:/](?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class NamedFile:
    """A file a URL names: the listed repo's physical home, and the path inside it."""

    home: Path
    path: str


class GitHubFileUrls:
    """Reads a URL's owner and repo as a listed repo, and its ref as that repo's default branch.

    `homes` is keyed by owner and repo name in lowercase, because GitHub
    matches both without case. Each listed checkout is asked for its default
    branch once, since every walked repo asks about the same few.
    """

    def __init__(self, homes: dict[tuple[str, str], Path]):
        self.homes = homes
        self.default_branches: dict[Path, str | None] = {}

    def named_on(self, line: str) -> Iterator[NamedFile]:
        """Each file a URL on this line names on a listed repo's default branch."""
        if not self.homes or 'github' not in line:
            return
        for url in urls_on(line):
            named = file_named_by(url)
            if named is None:
                continue
            owner, repo, ref_and_path = named
            home = self.homes.get((owner.lower(), repo.lower()))
            if home is None:
                continue
            path = self.path_on_the_default_branch(home, ref_and_path)
            if path:
                yield NamedFile(home=home, path=path)

    def path_on_the_default_branch(self, home: Path, ref_and_path: str) -> str | None:
        """The path after the ref, or None where the ref is not this repo's default branch.

        A ref spelled `refs/heads/<branch>`, as a raw link may spell it, is
        read as `<branch>`.
        """
        branch = self.default_branch_of(home)
        if branch is None:
            return None
        for ref in (branch, f'refs/heads/{branch}'):
            if ref_and_path.startswith(f'{ref}/'):
                return ref_and_path.removeprefix(f'{ref}/').rstrip('/') or None
        return None

    def default_branch_of(self, home: Path) -> str | None:
        if home not in self.default_branches:
            self.default_branches[home] = read_default_branch(home)
        return self.default_branches[home]


def urls_on(line: str) -> Iterator[str]:
    """Each http or https URL on the line, ended where URL syntax and the text around it end it.

    A character a URL path never holds ends it. So does the quote that opens
    it, which leaves a `'` inside a path in prose. A `)` or `]` ends it only
    without a match inside the URL, which ends a markdown link at its own `)`
    and keeps `guide(v2).md` whole.
    """
    for start in URL_START.finditer(line):
        begin = start.start()
        opener = line[begin - 1] if begin else ''
        depth = dict.fromkeys(CLOSES.values(), 0)
        end = begin
        while end < len(line):
            char = line[end]
            if char in NEVER_IN_A_PATH or char.isspace() or (char == opener and opener == "'"):
                break
            if char in depth:
                depth[char] += 1
            elif char in CLOSES:
                if not depth[CLOSES[char]]:
                    break
                depth[CLOSES[char]] -= 1
            end += 1
        yield line[begin:end].rstrip(TRAILING_PUNCTUATION)


def file_named_by(url: str) -> tuple[str, str, str] | None:
    """The owner, repo and `<ref>/<path>` a GitHub file URL names, or None for any other URL.

    The page spells `github.com/<owner>/<repo>/blob/<ref>/<path>`, with `tree`
    or `raw` in place of `blob`. The raw host drops that segment.
    """
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower()
    except ValueError:
        return None
    segments = unquote(parts.path).strip('/').split('/')
    if host in PAGE_HOSTS and len(segments) > 4 and segments[2] in PAGE_KINDS:
        return segments[0], segments[1], '/'.join(segments[3:])
    if host == RAW_HOST and len(segments) > 3:
        return segments[0], segments[1], '/'.join(segments[2:])
    return None


def read_default_branch(home: Path) -> str | None:
    """The branch a move in this checkout lands on, or None where git cannot say.

    `origin/HEAD` names the remote's default branch. A clone made by `git init`
    and a push has none, and its checkout stands on the branch it pushed.
    """
    for args, prefix in (
        (['symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD'], 'refs/remotes/origin/'),
        (['symbolic-ref', '--quiet', 'HEAD'], 'refs/heads/'),
    ):
        try:
            ref = git.run(args, cwd=home).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
        if ref.startswith(prefix):
            return ref.removeprefix(prefix)
    return None


def own_repo(top: Path) -> GitHubFileUrls:
    """The repo at `top` as the GitHub repo its `origin` remote names, with its files read under `top`.

    The URL is read as configured rather than through `git remote get-url`,
    which applies `insteadOf` and can answer with a mirror's address instead.
    A repo whose `origin` is not on GitHub has no URL read as its own.
    """
    try:
        url = git.run(['config', '--get', 'remote.origin.url'], cwd=top)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return GitHubFileUrls({})
    named = repo_named_by_remote(url)
    if named is None:
        return GitHubFileUrls({})
    owner, repo = named
    return GitHubFileUrls({(owner.lower(), repo.lower()): top})


def repo_named_by_remote(url: str) -> tuple[str, str] | None:
    """The owner and repo name a git remote URL on GitHub names, or None for a remote elsewhere."""
    match = GITHUB_REMOTE.fullmatch(url.strip())
    return (match['owner'], match['repo']) if match else None
