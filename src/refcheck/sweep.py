"""The move sweep, run across every repo on the machine rather than one.

A rename is answerable in the repo that made it and unanswerable everywhere
else, which is the whole gap. `--moves` asks what still points at the old name
and can only ask it of the tree it is standing in, so a consumer in another repo
keeps a path that no longer resolves and no check ever looks at it. The renaming
repo cannot see its consumers, and nothing pointed refcheck at them.

Driving the sweep from git's own rename history is what makes it free at the
moment it is worth running. The patterns are not typed in; they are what the
commit already recorded.
"""

import os
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from itertools import chain
from pathlib import Path

from .checker import MovedIn
from .checker import ReferenceChecker
from .config import ConfigError
from .config import load_config
from .github_urls import GitHubFileUrls
from .output import Issue
from .output import Unreadable
from .registry import Registry
from .registry import Repo
from .scan_scope import EXCLUDED_DIRECTORY_NAMES
from .scan_scope import is_cargo_build_dir


@dataclass
class RepoResult:
    """What one repo in the sweep had to say."""

    repo: Repo
    issues: list[Issue] = field(default_factory=list)
    unreadable: list[Unreadable] = field(default_factory=list)
    files_scanned: int = 0


@dataclass
class SweepResult:
    """The sweep's findings, and what it did not look at.

    A listed repo can go unread without a finding: its entry names no path,
    it is retired, its directory is not on disk, or its config cannot be taken
    as written. Each is counted, so a reader can tell "no stale references"
    from "the repo holding one was never opened".

    `source_is_listed` says whether the registry lists the repo the paths
    moved in. Unlisted, that repo is credited under its directory's name.
    """

    results: list[RepoResult] = field(default_factory=list)
    retired: list[Repo] = field(default_factory=list)
    absent: list[Repo] = field(default_factory=list)
    unusable: list[str] = field(default_factory=list)
    source_root: Path | None = None
    source_is_listed: bool = True

    @property
    def scanned(self) -> int:
        return len(self.results)

    @property
    def files_scanned(self) -> int:
        return sum(result.files_scanned for result in self.results)

    @property
    def issues(self) -> list[Issue]:
        return list(chain.from_iterable(result.issues for result in self.results))

    @property
    def with_issues(self) -> list[RepoResult]:
        return [result for result in self.results if result.issues]

    @property
    def with_unreadable(self) -> list[RepoResult]:
        return [result for result in self.results if result.unreadable]

    @property
    def unreached(self) -> bool:
        """True when the sweep was asked for a repo or a file it could not read.

        Retired is the one deliberate skip and is not counted here. Everything
        else in this list is the sweep failing to look: an entry naming no path,
        a repo the machine does not hold, a directory that would not list, a
        file that would not open. Each one shrinks what the run covered without
        changing what it claims, and a clean result that means nothing is the
        only outcome this tool cannot afford.
        """
        return bool(self.absent or self.unusable or self.with_unreadable)


def homes_by_path(registry: Registry) -> dict[Path, str]:
    """Which repo holds a resolved path, for every listed repo on disk.

    Keyed physically, since that is the form a token is compared against once
    its symlinks and `..` are walked out. A repo reached through a symlink is
    then credited to the repo that holds the file rather than to nothing.

    A repo this machine does not hold is left out. Nothing inside one exists,
    so every reference into it would resolve to a missing file and be reported.
    """
    return {Path(os.path.realpath(repo.path)): repo.name for repo in registry.repos if repo.is_on_disk}


def homes_by_name(registry: Registry) -> dict[str, Path]:
    """Where a named repo sits, for every listed repo on disk.

    The same set keyed the other way, for a citation that names its target
    rather than spelling a path to it. Not `homes_by_path` inverted: two
    declared paths can walk out to one physical directory, and inverting would
    drop whichever name lost the collision.

    An absent repo is excluded here for its own reason, not as a copy of the
    one above. A citation naming a repo this machine has never cloned would
    otherwise resolve to a path that cannot exist, and every such citation
    would be reported as a stale reference into a repo nobody can check.
    """
    return {repo.name: Path(os.path.realpath(repo.path)) for repo in registry.repos if repo.is_on_disk}


def homes_by_owner_and_name(registry: Registry) -> dict[tuple[str, str], Path]:
    """Where the repo a GitHub URL names sits, for every listed repo on disk with an owner.

    The registry's name is read as the repo's name on GitHub. Both halves are
    lowercased, because GitHub matches them without case.
    """
    return {
        (repo.owner.lower(), repo.name.lower()): Path(os.path.realpath(repo.path))
        for repo in registry.repos
        if repo.owner and repo.is_on_disk
    }


def across_repos(
    registry: Registry,
    patterns: dict[str, str],
    skip_docs: bool = False,
    file_type: str | None = None,
    test_mode: bool = False,
    flag_excludes: Sequence[str] = (),
    source_root: Path | None = None,
    filenames: dict[str, str] | None = None,
    already_scanned: Path | None = None,
    source_main: Path | None = None,
) -> SweepResult:
    """Ask every listed repo what it still points at, in one walk each.

    `source_root` is the checkout the patterns moved in and `source_main` the
    main checkout of its repository, the one other repos name. That repo can
    always own a gone path. Listed, it keeps its registry name. Unlisted, it
    is added under its directory's name, since a hit naming a path that left
    it is stale whether or not the registry lists it.

    `filenames` are old filenames to ask in the same read, each cited alone.
    Their hits inside `already_scanned`, the tree the local run read, are left
    out, since the local run reported them. So are hits in the same tree of
    the main checkout, which holds the same files before the change.

    A repo whose directory is not there is reported rather than skipped in
    silence: a registry naming a path this machine does not hold is drift of its
    own, and a sweep that quietly covered fewer repos than the caller believes
    is the false clean this tool exists to avoid.

    Every filter narrowing the local run narrows this one too. A flag reaching
    part of the work and silently not the rest is the failure mode a narrowing
    flag has, because it is designed against the case it was invented for. Each
    repo still reads its own declared exclusions, with the flag's added on top —
    which of a repo's directories hold generated output is a fact only that repo
    knows, and it stays that way however many repos the registry lists.
    """
    sweep = SweepResult(unusable=list(registry.unusable), source_root=source_root)

    # Nothing moved, so no repo is asked anything. Walking them to report a
    # every one clean would be a sweep that read no files claiming it read them
    # all.
    if not patterns:
        return sweep

    live = partition(registry, sweep)

    # Which repos are walked and which can own a gone path are different
    # questions, and only the first one is about where a fix would land. A live
    # repo holding a path into a retired one still holds a path that does not
    # resolve, and the edit that fixes it is in the live repo. So the map is
    # every listed repo on disk; only the walk list drops the retired.
    #
    # Absent repos stay out of both. Without that, every reference into a repo
    # this machine does not hold becomes a hit, because nothing there exists.
    # Keyed by the physical path, since that is the form a token is compared
    # against. A repo reached through a symlink is then credited to the repo
    # that holds the file rather than to nothing.
    homes = homes_by_path(registry)
    paths = homes_by_name(registry)
    file_urls = GitHubFileUrls(homes_by_owner_and_name(registry))
    moved_in = None
    if source_root is not None:
        checkout = Path(os.path.realpath(source_root))
        main = Path(os.path.realpath(source_main)) if source_main is not None else checkout
        sweep.source_is_listed = main in homes
        if not sweep.source_is_listed:
            homes[main] = main.name
            paths.setdefault(main.name, main)
        moved_in = MovedIn(name=homes[main], home=main, checkout=checkout)

    scanned_trees = []
    if already_scanned is not None:
        scanned = Path(os.path.realpath(already_scanned))
        scanned_trees.append(scanned)
        if moved_in is not None and moved_in.home != moved_in.checkout and scanned.is_relative_to(moved_in.checkout):
            scanned_trees.append(moved_in.home / scanned.relative_to(moved_in.checkout))

    for repo in live:
        try:
            checker = checker_for(repo, skip_docs, file_type, test_mode, flag_excludes)
        except ConfigError as error:
            sweep.results.append(unread_config(repo, error))
            continue
        checker.check_patterns_across_repos(patterns, homes, paths, moved_in, file_urls)
        if filenames:
            before = len(checker.issues)
            checker.check_filenames(filenames)
            home = Path(os.path.realpath(repo.path))
            checker.issues[before:] = [issue for issue in checker.issues[before:] if not inside(home / issue.file, scanned_trees)]
        sweep.results.append(
            RepoResult(repo=repo, issues=checker.issues, unreadable=checker.unreadable, files_scanned=len(checker.files_scanned))
        )

    return sweep


def held_filenames(roots: Sequence[Path]) -> set[str]:
    """Every filename a repo under these roots authors, whatever a scan would exclude.

    A repo's own exclusion says a file is not to be read, never that it is
    absent, so the walk ignores it and opens nothing. The default exclusions
    are skipped. Each holds dependencies, caches or build output, and a
    `ci.yml` inside some package in `node_modules` is not the file a
    citation names.
    """
    held: set[str] = set()
    for root in roots:
        for parent, directories, files in os.walk(root):
            directories[:] = [
                directory
                for directory in directories
                if directory not in EXCLUDED_DIRECTORY_NAMES and not is_cargo_build_dir(Path(parent) / directory)
            ]
            held.update(files)
    return held


def inside(path: Path, trees: Sequence[Path]) -> bool:
    physical = Path(os.path.realpath(path))
    return any(physical.is_relative_to(tree) for tree in trees)


def names_across_repos(
    registry: Registry,
    names: dict[str, str],
    skip_docs: bool = False,
    file_type: str | None = None,
    test_mode: bool = False,
    flag_excludes: Sequence[str] = (),
    already_scanned: Path | None = None,
) -> SweepResult:
    """Ask every listed repo where it still names a tool that was renamed.

    Nothing is credited to an owner, because a name is stale wherever it stands.

    `already_scanned` is the tree the local run read, and the sweep reads none of
    it again, which would print every finding twice. It reads everything else,
    including the rest of a repo the local run was narrowed inside: a narrowed
    run that skipped its whole starting repo here would tick over files nobody
    read.
    """
    sweep = SweepResult(unusable=list(registry.unusable))

    if not names:
        return sweep

    scanned = Path(os.path.realpath(already_scanned)) if already_scanned is not None else None
    for repo in partition(registry, sweep):
        home = Path(os.path.realpath(repo.path))
        skip: list[str] = []
        if scanned is not None and scanned.is_relative_to(home):
            if scanned == home:
                continue
            inside = scanned.relative_to(home).as_posix()
            skip = [inside, f'{inside}/**']
        try:
            checker = checker_for(repo, skip_docs, file_type, test_mode, [*flag_excludes, *skip])
        except ConfigError as error:
            sweep.results.append(unread_config(repo, error))
            continue
        checker.check_names(names)
        sweep.results.append(
            RepoResult(repo=repo, issues=checker.issues, unreadable=checker.unreadable, files_scanned=len(checker.files_scanned))
        )

    return sweep


def partition(registry: Registry, sweep: SweepResult) -> list[Repo]:
    """The repos to walk, with the retired and the absent recorded on the sweep."""
    live = []
    for repo in registry.repos:
        if not repo.is_swept:
            sweep.retired.append(repo)
        elif not repo.is_on_disk:
            sweep.absent.append(repo)
        else:
            live.append(repo)
    return live


def unread_config(repo: Repo, error: ConfigError) -> RepoResult:
    """A repo left unread because its config could not be taken as written.

    Read on the defaults, it would report what it declared excluded.
    """
    return RepoResult(repo=repo, unreadable=[Unreadable(path=error.path, reason=str(error))])


def checker_for(
    repo: Repo,
    skip_docs: bool,
    file_type: str | None,
    test_mode: bool,
    flag_excludes: Sequence[str],
) -> ReferenceChecker:
    """A checker rooted at one listed repo, reading that repo's own exclusions."""
    config = load_config(repo.path)
    config.exclude = [*config.exclude, *flag_excludes]
    return ReferenceChecker(
        root_dir=repo.path,
        search_path=repo.path,
        skip_docs=skip_docs,
        file_type=file_type,
        test_mode=test_mode,
        warn_fragile=False,
        config=config,
    )
