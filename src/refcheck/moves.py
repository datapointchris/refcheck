"""Renames and deletions read from git, for the check a move leaves behind.

The question refcheck exists to answer is "what still points at the old name".
`--pattern` asks it of one old path typed by hand. git already holds every old
name a change made: a rename is staged as R, a deletion as D, and the old path
is in the changeset. Reading the changeset makes the check automatic at commit
time and in CI. It needs no stored state, unlike learned rules, which describe
moves already reconciled and go stale between runs.
"""

import os
import re
import subprocess
from pathlib import Path
from pathlib import PurePosixPath

from . import git


class UnreadableChange(Exception):
    """git could not diff the change, so no move in it can be known."""


class UnknownRevision(UnreadableChange):
    """A ref the range names resolves to no commit in this repository, such as a base a shallow clone never fetched."""

    def __init__(self, ref: str):
        super().__init__(f'{ref} names no commit in this repository')
        self.ref = ref


class Move:
    """A path that moved or went away, and where it went."""

    def __init__(self, old: str, new: str | None):
        self.old = old
        self.new = new

    @property
    def description(self) -> str:
        return f'now {self.new}' if self.new else 'deleted in this change'

    @property
    def is_bare(self) -> bool:
        """No directory in front of the name, so the name is all there is."""
        return '/' not in self.old


FILENAME = re.compile(r'\.?\w[\w.-]*')


def old_filenames(moves: list[Move]) -> tuple[dict[str, str], list[str]]:
    """The filenames these moves took out of use, each with what it became.

    A rename that keeps the filename leaves it naming the same file, so only a
    deletion or a rename to a different filename counts. Prose cites a file by
    its name alone as often as by its path, as in "a hand-written `ci.yml`", and
    no path check reads that.

    The second value is the filenames no shape can match, such as one holding
    a space, so the run can say it did not ask them.
    """
    found: dict[str, str] = {}
    unmatchable: list[str] = []
    for move in moves:
        old = PurePosixPath(move.old).name
        new = PurePosixPath(move.new).name if move.new else None
        if old == new:
            continue
        if not FILENAME.fullmatch(old):
            unmatchable.append(old)
            continue
        found.setdefault(old, f'now {new}' if new else 'deleted in this change')
    return found, sorted(set(unmatchable))


def staged(repo_root: Path, include_bare_names: bool = False) -> list[Move]:
    """Renames and deletions in the git index — what a pre-commit hook sees."""
    return read(['diff', '--cached', '--diff-filter=RD', '-M', '--name-status', '-z'], repo_root, include_bare_names)


def since(ref: str, repo_root: Path, include_bare_names: bool = False) -> list[Move]:
    """Renames and deletions between a ref and HEAD, for CI and manual runs."""
    return between(ref, 'HEAD', repo_root, include_bare_names)


def between(from_ref: str, to_ref: str, repo_root: Path, include_bare_names: bool = False) -> list[Move]:
    """Renames and deletions between two refs.

    A shallow CI clone lacks the base commit. Reading that as no moves would
    pass a check that never ran, so it raises UnreadableChange instead. A ref
    that resolves to no commit raises UnknownRevision, decided by rev-parse's
    exit status rather than by reading git's message.
    """
    for ref in (from_ref, to_ref):
        verify_commit(ref, repo_root)
    return read(['diff', '--diff-filter=RD', '-M', '--name-status', '-z', from_ref, to_ref], repo_root, include_bare_names)


def in_pre_commit_change(repo_root: Path, include_bare_names: bool = False) -> list[Move]:
    """Renames and deletions in the change pre-commit is checking.

    On a commit that is the index. `pre-commit run --from-ref A --to-ref B` and
    the pre-push stage export the range as PRE_COMMIT_FROM_REF and
    PRE_COMMIT_TO_REF and stage nothing, so the index reads empty there.
    """
    from_ref = os.environ.get('PRE_COMMIT_FROM_REF')
    to_ref = os.environ.get('PRE_COMMIT_TO_REF')
    if from_ref and to_ref:
        return between(from_ref, to_ref, repo_root, include_bare_names)
    return staged(repo_root, include_bare_names)


def verify_commit(ref: str, repo_root: Path) -> None:
    """Raise UnknownRevision where git resolves this ref to no commit."""
    try:
        git.run(['rev-parse', '--verify', '--quiet', '--end-of-options', f'{ref}^{{commit}}'], cwd=repo_root)
    except subprocess.CalledProcessError as error:
        raise UnknownRevision(ref) from error
    except FileNotFoundError as error:
        raise UnreadableChange('git is not installed') from error


def read(diff_args: list[str], repo_root: Path, include_bare_names: bool = False) -> list[Move]:
    try:
        output = git.run(diff_args, cwd=repo_root)
    except subprocess.CalledProcessError as error:
        raise UnreadableChange(error.stderr.strip()) from error
    except FileNotFoundError as error:
        raise UnreadableChange('git is not installed') from error

    moves = []
    for status, old, new in git.name_status(output):
        if not status.startswith(('R', 'D')):
            continue

        # A bare filename is too generic to match on within this repo: `main.go`
        # appears in every Go repo's prose, and a substring check cannot tell
        # which one is meant. The directory is what makes a pattern specific
        # enough to be evidence.
        #
        # A sweep across other repos asks for them anyway, because there the
        # evidence is not the pattern. A consumer in another repo reaches this
        # file through an absolute path, and that path either exists or does
        # not — which settles it without the pattern carrying any weight. A
        # registry file renamed at a repo root has no directory in front of it,
        # so filtering bare names leaves such a sweep nothing to look for.
        if '/' not in old and not include_bare_names:
            continue

        # Moved away and back within one changeset, or replaced by a directory
        # of the same name. Nothing points at a name that is still there.
        if (repo_root / old).exists():
            continue

        moves.append(Move(old, new))

    return moves
