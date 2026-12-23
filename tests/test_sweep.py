"""Tests for the move sweep run across repos rather than in one.

The reporting rule is the whole question. A basename swept over every listed
repo hits unrelated files in unrelated projects, and three of refcheck's first five
findings being its own bugs is why it went unused. So every shape that must stay
silent gets its own test, beside the ones that must fire.
"""

import os
import shutil
import subprocess
from itertools import chain
from pathlib import Path

import pytest

from refcheck import sweep
from refcheck.github_urls import repo_named_by_remote
from refcheck.registry import Registry
from refcheck.registry import Repo
from refcheck.scan_scope import ScanScope


@pytest.fixture
def two_repos(temp_dir):
    """A repo that moved a file, and a repo that names it."""
    upstream = temp_dir / 'upstream'
    consumer = temp_dir / 'consumer'
    upstream.mkdir()
    consumer.mkdir()
    (upstream / 'pinned-versions.json').write_text('{}\n')
    return upstream, consumer


def repos_for(*paths):
    return Registry(repos=[Repo(name=path.name, path=path, status='active') for path in paths], unusable=[])


def listing(*repos, unusable=()):
    return Registry(repos=list(repos), unusable=list(unusable))


def names(sweep_result):
    found: list[str] = []
    for result in sweep_result.with_issues:
        found.extend(f'{result.repo.name}:{issue.file}' for issue in result.issues)
    return found


def unreadable_entries(sweep_result):
    return list(chain.from_iterable(result.unreadable for result in sweep_result.with_unreadable))


class TestTheReferenceThatBroke:
    """The case the sweep exists for: a consumer left holding the old path."""

    def test_reports_an_absolute_path_that_is_gone(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from upstream: versions.json'
        assert result.issues[0].suggestion == 'now pinned-versions.json'

    def test_reports_a_home_relative_path_that_is_gone(self, two_repos, monkeypatch):
        """The reference that actually broke was `~`-rooted, not absolute."""
        upstream, consumer = two_repos
        monkeypatch.setenv('HOME', str(upstream.parent))
        (consumer / 'config.yml').write_text('versions_file: ~/upstream/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']

    def test_reports_a_path_behind_a_variable_that_is_set(self, two_repos, monkeypatch):
        upstream, consumer = two_repos
        monkeypatch.setenv('UPSTREAM_DIR', str(upstream))
        (consumer / 'config.yml').write_text('versions_file: $UPSTREAM_DIR/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']

    def test_reports_a_deletion_the_same_way(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'deleted in this change'})

        assert names(result) == ['consumer:config.yml']


class TestWhatStaysSilent:
    """Every shape a basename hits that is not a reference into another repo."""

    def test_the_corrected_reference(self, two_repos):
        """The name that replaced it contains the name it replaced."""
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/pinned-versions.json\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_bare_filename_in_prose(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'README.md').write_text('The pins live in versions.json at the root.\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_filename_literal_in_code(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'load.py').write_text('PINS = "versions.json"\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_the_repos_own_file_of_the_same_name(self, two_repos):
        """A consumer with its own versions.json is naming its own file."""
        upstream, consumer = two_repos
        (consumer / 'versions.json').write_text('{}\n')
        (consumer / 'load.py').write_text('PINS = "config/versions.json"\nOWN = "versions.json"\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_missing_path_in_no_listed_repo(self, two_repos):
        """`/srv/versions.json` names nowhere the registry knows, so it is nobody's stale reference."""
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text('versions_file: /srv/versions.json\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_variable_this_process_does_not_carry(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text('versions_file: $NOT_SET_ANYWHERE/versions.json\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_url_carrying_the_name(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'README.md').write_text(f'See https://example.com{upstream}/versions.json for the pins.\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_repo_naming_its_own_missing_path(self, two_repos):
        """The repo that moved the file answers for itself through --moves, not the sweep."""
        upstream, consumer = two_repos
        (upstream / 'notes.md').write_text(f'Pins were at {upstream}/versions.json\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []


class TestWhoCanOwnAGonePath:
    """Which repos are walked and which can own a gone path are different questions."""

    def test_a_reference_into_a_retired_repo_is_still_reported(self, two_repos):
        """The finding is in a live repo and so is its fix, whatever the owner's status."""
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')
        listed = listing(Repo(name='upstream', path=upstream, status='retired'), Repo(name='consumer', path=consumer, status='active'))

        result = sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from upstream: versions.json'
        assert [repo.name for repo in result.retired] == ['upstream']

    def test_a_reference_into_a_repo_this_machine_lacks_is_not_reported(self, two_repos):
        """Nothing in an absent repo exists, so every reference into one would hit."""
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream.parent}/never-cloned/versions.json\n')
        listed = listing(
            Repo(name='never-cloned', path=upstream.parent / 'never-cloned', status='active'),
            Repo(name='consumer', path=consumer, status='active'),
        )

        assert names(sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_traversal_still_lands_inside_the_repo_it_names(self, two_repos):
        """`is_relative_to` is a string comparison, so it gets the walked-out path."""
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {consumer}/../upstream/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from upstream: versions.json'

    def test_a_traversal_through_a_symlink_is_not_reported_when_the_file_is_there(self, temp_dir):
        """The path a program opens is the one as written, so that is what existence asks about.

        `repo/link/../versions.json` where `link` points away resolves to a real
        file. Flattening it first asks about `repo/versions.json`, which is a
        different file and is not there.
        """
        repo, elsewhere, consumer = temp_dir / 'repo', temp_dir / 'elsewhere', temp_dir / 'consumer'
        for directory in (repo, elsewhere, consumer):
            directory.mkdir()
        (temp_dir / 'versions.json').write_text('{}\n')
        (repo / 'link').symlink_to(elsewhere)
        (consumer / 'config.yml').write_text(f'versions_file: {repo}/link/../versions.json\n')

        listed = repos_for(repo, consumer)
        assert names(sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_traversal_through_a_symlink_is_credited_to_the_repo_holding_the_file(self, temp_dir):
        """Containment follows the link, so the owner is where the file actually was."""
        repo, elsewhere, consumer = temp_dir / 'repo', temp_dir / 'elsewhere', temp_dir / 'consumer'
        for directory in (repo, elsewhere, consumer):
            directory.mkdir()
        (repo / 'link').symlink_to(elsewhere)
        (consumer / 'config.yml').write_text(f'versions_file: {repo}/link/../versions.json\n')

        listed = listing(
            Repo(name='outer', path=temp_dir, status='active'),
            Repo(name='repo', path=repo, status='active'),
            Repo(name='consumer', path=consumer, status='active'),
        )
        result = sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from outer: versions.json'

    def test_a_repo_reached_through_a_symlinked_parent_is_credited(self, temp_dir):
        """`~/link/versions.json` where link points into a listed repo names a file in it."""
        upstream, consumer = temp_dir / 'upstream', temp_dir / 'consumer'
        upstream.mkdir()
        consumer.mkdir()
        (temp_dir / 'link').symlink_to(upstream)
        (consumer / 'config.yml').write_text(f'versions_file: {temp_dir}/link/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from upstream: versions.json'

    def test_a_repo_whose_declared_path_is_a_symlink_still_owns_its_files(self, temp_dir):
        """A registry may name a repo at a link, so homes are keyed physically too."""
        real, consumer = temp_dir / 'real-upstream', temp_dir / 'consumer'
        real.mkdir()
        consumer.mkdir()
        (temp_dir / 'declared').symlink_to(real)
        (consumer / 'config.yml').write_text(f'versions_file: {temp_dir}/declared/versions.json\n')

        listed = listing(
            Repo(name='upstream', path=temp_dir / 'declared', status='active'),
            Repo(name='consumer', path=consumer, status='active'),
        )
        result = sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from upstream: versions.json'

    def test_a_repo_does_not_report_its_own_missing_path_through_a_symlink(self, temp_dir):
        """The self-exclusion compares physical roots, so a symlinked checkout still excludes itself."""
        real, consumer = temp_dir / 'real-upstream', temp_dir / 'consumer'
        real.mkdir()
        consumer.mkdir()
        (temp_dir / 'upstream').symlink_to(real)
        (real / 'notes.md').write_text(f'Pins were at {temp_dir}/upstream/versions.json\n')

        listed = listing(
            Repo(name='upstream', path=temp_dir / 'upstream', status='active'),
            Repo(name='consumer', path=consumer, status='active'),
        )

        assert names(sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})) == []


class TestTheRepoThePathsMovedIn:
    """The repo a change moved paths in owns them whether or not the registry lists it."""

    def test_an_unlisted_source_repo_is_credited_under_its_directory_name(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')

        result = sweep.across_repos(
            listing(Repo(name='consumer', path=consumer, status='active')),
            {'versions.json': 'now pinned-versions.json'},
            source_root=upstream,
        )

        assert not result.source_is_listed
        assert names(result) == ['consumer:config.yml']
        assert result.issues[0].message == 'Gone from upstream: versions.json'

    def test_a_path_relative_to_the_source_repo_counts_where_its_block_names_that_repo(self, two_repos):
        """A manifest spells another repo's path as that repo does, with the repo in a key beside it."""
        upstream, consumer = two_repos
        (consumer / 'producers.yaml').write_text('- name: pins\n  repo: upstream\n  files:\n    - config/versions.json\n')
        (consumer / 'sources.md').write_text('Where each tool keeps its pins:\n\n- othertool `config/versions.json`\n')

        result = sweep.across_repos(
            repos_for(upstream, consumer),
            {'config/versions.json': 'now config/pinned-versions.json'},
            source_root=upstream,
        )

        assert names(result) == ['consumer:producers.yaml']
        assert result.issues[0].message == 'Gone from upstream: config/versions.json'

    def test_an_unusable_entry_is_carried_into_the_result(self, two_repos):
        upstream, consumer = two_repos
        listed = listing(*repos_for(upstream, consumer).repos, unusable=['nameless names no path'])

        result = sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})

        assert result.unusable == ['nameless names no path']


class TestNarrowingReachesEveryRepo:
    """A filter that narrows the local run and silently not the sweep is the defect."""

    def test_skip_docs_reaches_the_sweep(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'notes.md').write_text(f'The pins are at {upstream}/versions.json\n')

        pattern = {'versions.json': 'now pinned-versions.json'}
        assert names(sweep.across_repos(repos_for(upstream, consumer), pattern)) == ['consumer:notes.md']
        assert names(sweep.across_repos(repos_for(upstream, consumer), pattern, skip_docs=True)) == []

    def test_file_type_reaches_the_sweep(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')
        (consumer / 'load.py').write_text(f'PINS = "{upstream}/versions.json"\n')

        pattern = {'versions.json': 'now pinned-versions.json'}
        assert names(sweep.across_repos(repos_for(upstream, consumer), pattern, file_type='py')) == ['consumer:load.py']

    def test_an_exclude_glob_reaches_the_sweep(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'build').mkdir()
        (consumer / 'build' / 'report.txt').write_text(f'ran against {upstream}/versions.json\n')

        pattern = {'versions.json': 'now pinned-versions.json'}
        assert names(sweep.across_repos(repos_for(upstream, consumer), pattern)) == ['consumer:build/report.txt']
        assert names(sweep.across_repos(repos_for(upstream, consumer), pattern, flag_excludes=['build/**'])) == []

    def test_a_repos_own_exclusions_still_apply(self, two_repos):
        """Which directories hold generated output is a fact only each repo knows."""
        upstream, consumer = two_repos
        (consumer / '.refcheck.toml').write_text('[scan]\nexclude = ["reports/**"]\n')
        (consumer / 'reports').mkdir()
        (consumer / 'reports' / 'run.txt').write_text(f'ran against {upstream}/versions.json\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []


class TestWhatWasNotSwept:
    """A sweep covering fewer repos than the caller believes is a false clean."""

    def test_a_retired_repo_is_reported_as_skipped(self, two_repos):
        upstream, consumer = two_repos
        listed = listing(Repo(name='upstream', path=upstream, status='active'), Repo(name='old', path=consumer, status='retired'))

        result = sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})

        assert [repo.name for repo in result.retired] == ['old']
        assert result.scanned == 1

    def test_a_path_that_is_not_there_is_reported_as_skipped(self, two_repos):
        upstream, _ = two_repos
        listed = listing(
            Repo(name='upstream', path=upstream, status='active'), Repo(name='gone', path=upstream / 'nowhere', status='active')
        )

        result = sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})

        assert [repo.name for repo in result.absent] == ['gone']
        assert result.scanned == 1

    def test_no_patterns_reads_no_repo(self, two_repos):
        """Reporting every repo clean after reading no files is the false clean, not a pass."""
        upstream, consumer = two_repos
        (consumer / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {})

        assert result.issues == []
        assert result.scanned == 0


class TestACitationThatNamesTheRepoItReaches:
    """Prose reaches another repo by naming it, and that form was invisible.

    A document points at a file in another repo by naming the repo, because it
    cannot know where that repo is checked out. The sweep resolved only an
    absolute path, a `~` path or a set variable, so a citation written the one
    way prose can write it passed through silently and the cross-repo command
    reported clean over a real stale reference.
    """

    def test_reports_a_citation_naming_the_repo_and_the_gone_path(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'guide.md').write_text('The live reader is `upstream/versions.json`, which builds the pins.\n')

        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:guide.md']
        assert result.issues[0].message == 'Gone from upstream: versions.json'

    def test_the_corrected_citation_stays_silent(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'guide.md').write_text('The live reader is `upstream/pinned-versions.json`.\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_bare_repo_name_stays_silent(self, two_repos):
        """`upstream` alone names a repo, not a file in one, and its root always exists."""
        upstream, consumer = two_repos
        (consumer / 'notes.md').write_text('The pins moved when upstream renamed versions.json last week.\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_directory_this_repo_holds_stays_silent(self, two_repos):
        """A registry of any size carries a name that is also an ordinary directory.

        A repo naming its own `upstream/versions.json` is answering for a file it
        holds, so the first segment matching a repo name decides nothing until
        this repo has been asked.
        """
        upstream, consumer = two_repos
        (consumer / 'upstream').mkdir()
        (consumer / 'upstream' / 'versions.json').write_text('{}\n')
        (consumer / 'load.py').write_text('PINS = "upstream/versions.json"\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_first_segment_naming_no_listed_repo_stays_silent(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'notes.md').write_text('See `vendor/versions.json` for the third-party pins.\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_citation_into_a_repo_this_machine_lacks_stays_silent(self, two_repos):
        """Nothing in an absent repo exists, so every citation into one would hit."""
        upstream, consumer = two_repos
        (consumer / 'notes.md').write_text('See `never-cloned/versions.json` for the pins.\n')
        listed = listing(
            Repo(name='never-cloned', path=upstream.parent / 'never-cloned', status='active'),
            Repo(name='consumer', path=consumer, status='active'),
        )

        assert names(sweep.across_repos(listed, {'versions.json': 'now pinned-versions.json'})) == []

    def test_a_repo_does_not_report_its_own_gone_path(self, two_repos):
        """The repo that moved the file answers for itself through --moves, not the sweep."""
        upstream, consumer = two_repos
        (upstream / 'notes.md').write_text('The pins were at `upstream/versions.json` before the rename.\n')

        assert names(sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})) == []


@pytest.fixture
def upstream_on_github(two_repos):
    """The upstream repo as a checkout on branch `main`, with its first commit tagged `v1.0.0` and branched as `release/v2`."""
    upstream, consumer = two_repos
    for args in (
        ['init', '-b', 'main'],
        ['-c', 'user.name=Test', '-c', 'user.email=test@test.com', 'commit', '--allow-empty', '-m', 'start'],
        ['tag', 'v1.0.0'],
        ['branch', 'release/v2'],
    ):
        subprocess.run(['git', *args], cwd=upstream, capture_output=True, check=True)
    return upstream, consumer


def on_github(*paths):
    return Registry(repos=[Repo(name=path.name, path=path, status='active', owner='example-org') for path in paths], unusable=[])


class TestAGitHubUrlThatNamesTheRepoItReaches:
    """A link to another repo's file on GitHub names the repo by owner and name, and the file by its path."""

    def test_reports_a_url_naming_the_gone_path_on_the_default_branch(self, upstream_on_github):
        """A markdown link ends at its own `)`, and a `(` inside the path keeps the path whole."""
        upstream, consumer = upstream_on_github
        (consumer / 'contract.md').write_text(
            'The [pins](https://github.com/example-org/upstream/blob/main/config/versions(v2).json#L3).\n'
            "raw: 'https://raw.githubusercontent.com/Example-Org/upstream/refs/heads/main/config/versions(v2).json'\n"
        )

        result = sweep.across_repos(on_github(upstream, consumer), {'config/versions(v2).json': 'now config/pins.json'})

        assert [(str(issue.file), issue.line_num) for issue in result.issues] == [('contract.md', 1), ('contract.md', 2)]
        assert result.issues[0].message == 'Gone from upstream: config/versions(v2).json'

    def test_a_url_at_another_branch_a_sha_or_a_tag_or_under_another_owner_stays_silent(self, upstream_on_github):
        """The move lands on the default branch, so a link to any other ref names a tree it leaves alone."""
        upstream, consumer = upstream_on_github
        sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=upstream, capture_output=True, text=True, check=True).stdout.strip()
        (consumer / 'contract.yaml').write_text(
            'release: https://github.com/example-org/upstream/blob/release/v2/config/versions.json\n'
            f'pinned: https://github.com/example-org/upstream/blob/{sha}/config/versions.json\n'
            'tagged: https://github.com/example-org/upstream/blob/v1.0.0/config/versions.json\n'
            'fork: https://github.com/someone-else/upstream/blob/main/config/versions.json\n'
        )

        assert names(sweep.across_repos(on_github(upstream, consumer), {'config/versions.json': 'now config/pinned-versions.json'})) == []


@pytest.mark.parametrize(
    ('remote', 'named'),
    [
        ('https://github.com/example-org/store.git\n', ('example-org', 'store')),
        ('git@github.com:example-org/store.git', ('example-org', 'store')),
        ('ssh://git@github.com:22/example-org/store', ('example-org', 'store')),
        ('https://gitlab.com/example-org/store.git', None),
    ],
)
def test_a_remote_on_github_names_the_repo_a_url_links_as_its_own(remote, named):
    assert repo_named_by_remote(remote) == named


class TestWhatTheSweepCouldNotRead:
    """A repo, directory or file it cannot open is a failure, not a deliberate skip."""

    def test_an_absent_repo_leaves_the_sweep_unreached(self, two_repos):
        upstream, _ = two_repos
        listed = listing(
            Repo(name='upstream', path=upstream, status='active'), Repo(name='gone', path=upstream / 'nowhere', status='active')
        )

        assert sweep.across_repos(listed, {'versions.json': 'x'}).unreached

    def test_an_unusable_entry_leaves_the_sweep_unreached(self, two_repos):
        upstream, consumer = two_repos
        listed = listing(*repos_for(upstream, consumer).repos, unusable=['nameless names no path'])

        assert sweep.across_repos(listed, {'versions.json': 'x'}).unreached

    def test_a_retired_repo_does_not(self, two_repos):
        """Retired is the one deliberate skip, so it leaves a clean run clean."""
        upstream, consumer = two_repos
        listed = listing(Repo(name='upstream', path=upstream, status='active'), Repo(name='old', path=consumer, status='retired'))

        assert not sweep.across_repos(listed, {'versions.json': 'x'}).unreached

    def test_a_clean_reachable_sweep_does_not(self, two_repos):
        upstream, consumer = two_repos

        assert not sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'}).unreached

    def test_a_directory_that_will_not_list_is_carried_into_the_result(self, two_repos):
        """glob swallowed the kernel's refusal and the sweep called the repo clean."""
        if os.geteuid() == 0:
            pytest.skip('root reads a 0o000 directory, so there is no refusal to observe')

        upstream, consumer = two_repos
        locked = consumer / 'locked'
        locked.mkdir()
        (locked / 'config.yml').write_text(f'versions_file: {upstream}/versions.json\n')
        os.chmod(locked, 0o000)
        try:
            result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})
        finally:
            os.chmod(locked, 0o755)

        assert result.unreached
        assert [entry.path for entry in unreadable_entries(result)] == [locked]

    def test_a_file_that_will_not_open_is_carried_into_the_result(self, two_repos):
        if os.geteuid() == 0:
            pytest.skip('root reads a 0o000 file, so there is no refusal to observe')

        upstream, consumer = two_repos
        locked = consumer / 'config.yml'
        locked.write_text(f'versions_file: {upstream}/versions.json\n')
        os.chmod(locked, 0o000)
        try:
            result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'now pinned-versions.json'})
        finally:
            os.chmod(locked, 0o644)

        assert result.unreached
        assert [entry.path for entry in unreadable_entries(result)] == [locked]

    def test_one_refused_directory_is_recorded_once(self, two_repos):
        """A run walks the tree four times, so a bare append prints one refusal as four."""
        if os.geteuid() == 0:
            pytest.skip('root reads a 0o000 directory, so there is no refusal to observe')

        upstream, consumer = two_repos
        locked = consumer / 'locked'
        locked.mkdir()
        os.chmod(locked, 0o000)
        try:
            result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'})
        finally:
            os.chmod(locked, 0o755)

        assert len(unreadable_entries(result)) == 1


class TestWhichRepoOwnsATokenTheScannedRepoCannotAnswerFor:
    """The first segment decides, and only after this repo has been asked."""

    def test_a_repos_own_stale_path_is_not_credited_to_the_repo_it_names(self, temp_dir):
        """A missing file is what the sweep looks for, so asking whether the whole
        token exists answers no for exactly the tokens worth reporting.
        """
        docs, consumer = temp_dir / 'docs', temp_dir / 'consumer'
        docs.mkdir()
        consumer.mkdir()
        (consumer / 'docs').mkdir()
        (consumer / 'docs' / 'guide.md').write_text('x\n')
        (consumer / 'README.md').write_text('The pins are in `docs/versions.json`, beside the guide.\n')

        result = sweep.across_repos(repos_for(docs, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == []

    def test_a_citation_still_fires_where_this_repo_has_no_such_directory(self, temp_dir):
        """The guard must not swallow the case the whole change is for."""
        docs, consumer = temp_dir / 'docs', temp_dir / 'consumer'
        docs.mkdir()
        consumer.mkdir()
        (consumer / 'README.md').write_text('The pins are in `docs/versions.json`.\n')

        result = sweep.across_repos(repos_for(docs, consumer), {'versions.json': 'now pinned-versions.json'})

        assert names(result) == ['consumer:README.md']
        assert result.issues[0].message == 'Gone from docs: versions.json'


class TestTheMapsTheSweepBuilds:
    """An absent repo is excluded from both maps, for two different reasons."""

    def test_an_absent_repo_is_not_somewhere_a_citation_can_name(self, temp_dir):
        present = temp_dir / 'present'
        present.mkdir()
        listed = listing(
            Repo(name='present', path=present, status='active'),
            Repo(name='never-cloned', path=temp_dir / 'never-cloned', status='active'),
        )

        assert sweep.homes_by_name(listed) == {'present': present}

    def test_an_absent_repo_cannot_own_a_resolved_path(self, temp_dir):
        present = temp_dir / 'present'
        present.mkdir()
        listed = listing(
            Repo(name='present', path=present, status='active'),
            Repo(name='never-cloned', path=temp_dir / 'never-cloned', status='active'),
        )

        assert sweep.homes_by_path(listed) == {present: 'present'}

    def test_two_declared_paths_onto_one_directory_keep_both_names(self, temp_dir):
        """homes_by_name is not homes_by_path inverted, and this is why."""
        real = temp_dir / 'real'
        real.mkdir()
        (temp_dir / 'declared').symlink_to(real)
        listed = listing(
            Repo(name='under-its-own-name', path=real, status='active'),
            Repo(name='under-the-link', path=temp_dir / 'declared', status='active'),
        )

        assert sweep.homes_by_name(listed) == {'under-its-own-name': real, 'under-the-link': real}
        assert sweep.homes_by_path(listed) == {real: 'under-the-link'}


class TestAnExcludedSubtreeIsNotACoverageGap:
    """A directory the scan does not read is outside what the run promised."""

    def test_an_unreadable_default_exclude_does_not_fail_the_run(self, two_repos):
        if os.geteuid() == 0:
            pytest.skip('root reads a 0o000 directory, so there is no refusal to observe')

        upstream, consumer = two_repos
        blocked = consumer / 'node_modules' / 'blocked'
        blocked.mkdir(parents=True)
        os.chmod(blocked, 0o000)
        try:
            result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'})
        finally:
            os.chmod(blocked, 0o755)

        assert not result.unreached

    def test_an_unreadable_flag_excluded_subtree_does_not_fail_the_run(self, two_repos):
        if os.geteuid() == 0:
            pytest.skip('root reads a 0o000 directory, so there is no refusal to observe')

        upstream, consumer = two_repos
        blocked = consumer / 'vendor' / 'blocked'
        blocked.mkdir(parents=True)
        os.chmod(blocked, 0o000)
        try:
            result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'}, flag_excludes=['vendor/**'])
        finally:
            os.chmod(blocked, 0o755)

        assert not result.unreached

    def test_an_unreadable_directory_the_scan_does_read_still_fails_it(self, two_repos):
        """The narrowing must not become a blanket excuse for every refusal."""
        if os.geteuid() == 0:
            pytest.skip('root reads a 0o000 directory, so there is no refusal to observe')

        upstream, consumer = two_repos
        blocked = consumer / 'src' / 'blocked'
        blocked.mkdir(parents=True)
        os.chmod(blocked, 0o000)
        try:
            result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'})
        finally:
            os.chmod(blocked, 0o755)

        assert result.unreached


class TestAPathGoneBeforeItIsReadIsNotACoverageGap:
    """A tree with live processes in it churns, and what is gone holds nothing to miss."""

    def test_a_file_deleted_between_the_walk_and_the_read_does_not_fail_the_run(self, two_repos, monkeypatch):
        upstream, consumer = two_repos
        ending = consumer / 'session.md'
        ending.write_text('a session that ends mid-sweep\n')
        read_text = Path.read_text

        def read_after_it_ends(self, *args, **kwargs):
            if self == ending:
                self.unlink(missing_ok=True)
            return read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, 'read_text', read_after_it_ends)
        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'})

        assert not result.unreached

    def test_a_directory_deleted_after_it_was_queued_does_not_fail_the_run(self, two_repos, monkeypatch):
        upstream, consumer = two_repos
        ending = consumer / 'build-tmp'
        ending.mkdir()
        (ending / 'notes.md').write_text('scratch\n')
        should_skip_directory = ScanScope.should_skip_directory

        def judge_then_remove(self, rel_path):
            if self.root_dir / rel_path == ending:
                shutil.rmtree(ending)
            return should_skip_directory(self, rel_path)

        monkeypatch.setattr(ScanScope, 'should_skip_directory', judge_then_remove)
        result = sweep.across_repos(repos_for(upstream, consumer), {'versions.json': 'x'})

        assert not result.unreached


class TestARenamedToolAcrossRepos:
    """A name is stale wherever it stands, so nothing is credited to an owner."""

    def test_reports_the_old_name_in_another_repo(self, two_repos):
        upstream, consumer = two_repos
        (consumer / 'README.md').write_text('Run `oldtool batch` nightly.\n')

        result = sweep.names_across_repos(repos_for(upstream, consumer), {'oldtool': 'now newtool'})

        assert names(result) == ['consumer:README.md']
        assert result.issues[0].message == 'Found: Run `oldtool batch` nightly.'
        assert result.issues[0].suggestion == 'now newtool'

    def test_the_repo_the_run_read_whole_is_not_walked_twice(self, two_repos):
        upstream, consumer = two_repos
        (upstream / 'README.md').write_text('Run `oldtool batch` nightly.\n')

        result = sweep.names_across_repos(repos_for(upstream, consumer), {'oldtool': 'x'}, already_scanned=upstream)

        assert names(result) == []
        assert [r.repo.name for r in result.results] == ['consumer']

    def test_a_run_narrowed_inside_a_repo_still_sweeps_the_rest_of_it(self, two_repos):
        """Skipping the whole starting repo would tick over the files the local run never read."""
        upstream, consumer = two_repos
        (upstream / 'docs').mkdir()
        (upstream / 'bin').mkdir()
        (upstream / 'docs' / 'guide.md').write_text('Run `oldtool batch`.\n')
        (upstream / 'bin' / 'run.sh').write_text('oldtool batch\n')

        result = sweep.names_across_repos(repos_for(upstream, consumer), {'oldtool': 'x'}, already_scanned=upstream / 'docs')

        assert names(result) == ['upstream:bin/run.sh']

    def test_a_listed_directory_that_is_not_here_fails_the_sweep(self, two_repos, temp_dir):
        upstream, consumer = two_repos
        gone = Repo(name='gone', path=temp_dir / 'gone', status='')

        result = sweep.names_across_repos(listing(*repos_for(upstream, consumer).repos, gone), {'oldtool': 'x'})

        assert result.absent == [gone]
        assert result.unreached
