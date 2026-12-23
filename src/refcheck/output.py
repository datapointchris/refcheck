"""Output formatting and result printing."""

import json
import re
import shutil
import sys
import textwrap
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from enum import Enum
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING
from typing import TextIO

if TYPE_CHECKING:
    from .resolved_config import Resolved
    from .sweep import SweepResult


# The verdict word a result line opens with. Four letters each, so the
# sentences after them line up with nothing padded anywhere.
#
# refcheck ships a pre-commit hook to repos whose terminal it cannot see, which
# rules out both alternatives. An emoji needs a color font and renders at a
# width the terminal chooses. A Nerd Font glyph is a Private Use Area codepoint,
# so it is a tofu box wherever the font is not patched. A word also greps.
PASS = 'PASS'
FAIL = 'FAIL'
WARN = 'WARN'
HINT = 'HINT'


# An OSC sequence up to its BEL or ST, a CSI sequence to its final byte, any
# other ESC sequence, then each C0 or C1 byte but newline and tab.
CONTROL_SEQUENCE = re.compile(
    r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[ -/]*[0-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]'
)


def strip_control_sequences(text: str) -> str:
    """The text with nothing left in it that a terminal would act on."""
    return CONTROL_SEQUENCE.sub('', text)


def print_plain(text: object = '', file: TextIO | None = None) -> None:
    """Print a report line or a message with its control sequences stripped.

    A report quotes text that refcheck did not write: a line of a scanned file,
    a file's name, a config key, git's own error. A sequence in one could set
    the clipboard, retitle the window, or hide the finding beside it. Findings
    keep the text as it was read, and only the printing strips it.
    """
    print(strip_control_sequences(str(text)), file=file)


def marked(marker: str, text: str) -> str:
    """A result line under its verdict word, continuations hanging beneath it.

    The gutter is derived from the marker rather than written at each call site.
    A caller spacing its own continuation lines is a copy that has to be found
    and re-counted the next time a marker changes length.
    """
    indent = ' ' * (len(marker) + 1)
    head, *rest = text.split('\n')
    return '\n'.join([f'{marker} {head}', *(indent + line for line in rest)])


def print_suggestion(suggestion: str) -> None:
    """A suggestion under its finding, any line after the first hanging beneath its text."""
    for line in marked('→', suggestion).split('\n'):
        print_plain(f'    {line}')


class CheckType(Enum):
    PATTERN = 'old_path_pattern'
    NAME = 'old_name'
    SOURCE = 'broken_source_command'
    SCRIPT = 'broken_bash_command'
    FRAGILE_CWD = 'fragile_cwd_path'
    FRAGILE_REFACTOR = 'fragile_traversal_path'

    @property
    def is_broken_reference(self) -> bool:
        """A `source` or `bash` target that does not resolve, the one kind a move can repair and a rule can suggest for."""
        return self in (CheckType.SOURCE, CheckType.SCRIPT)


@dataclass
class Issue:
    """A finding. `target` is the path or name it says is gone: a source or bash target as resolved, or the old path or name found."""

    file: Path
    line_num: int
    check_type: CheckType
    message: str
    suggestion: str | None = None
    similar_files: list[str] = field(default_factory=list)
    target: str | None = None


@dataclass
class Warning:
    file: Path
    line_num: int
    check_type: CheckType
    message: str
    suggestion: str | None = None


@dataclass(frozen=True)
class SetAside:
    """A pattern hit the check found in the text and did not report, with why.

    The resolver drops a hit whose path is on disk. A drop nobody is shown is
    indistinguishable from the string never being there, and in a repo still
    holding the old name anywhere every mention of it resolves and every
    mention goes. A tick over that says the rename is complete.

    Carried out to the report rather than counted, because the judgment is
    what a reader has to check. `target` is the path that resolved, which is
    the whole reason the hit was dropped.
    """

    file: Path
    line_num: int
    pattern: str
    token: str
    target: Path


@dataclass(frozen=True)
class Unreadable:
    """A path the walk was told to read and could not, with what the kernel said.

    A file that will not open and a directory that will not list are both
    unscanned, and a scan that covered less than it was handed cannot print a
    tick. So a refusal is carried out to the report rather than swallowed where
    it happens, which is the same false clean a missing repo produces one level
    up.
    """

    path: Path
    reason: str


def print_results(
    issues: list[Issue],
    warnings: list[Warning],
    rules_path: Path | None,
    root_dir: Path,
    search_path: Path,
    unreadable: list[Unreadable] | None = None,
    set_aside: list[SetAside] | None = None,
    claim: str = 'All file references valid',
    files_scanned: int = 0,
) -> None:
    """Print validation results.

    `claim` is what a clean run asserts, which depends on the question asked:
    a --pattern run checked no source reference, so it cannot call them valid.
    """
    unreadable = unreadable or []
    set_aside = set_aside or []
    try:
        search_info = f' in {search_path.relative_to(root_dir)}' if search_path != root_dir else ''
        clean = f'{claim} — {count(files_scanned, "file")} read{search_info}'

        # Each block below runs on its own condition and none of them returns
        # early. A run can be clean, have set a hit aside and have failed to
        # read a path all at once, and a return in front of the others prints a
        # report that reads complete while carrying one of the three.
        if not issues and not warnings:
            if set_aside:
                print_plain(f'\n{marked(PASS, f"{clean}, and {count(len(set_aside), 'hit')} set aside")}\n')
                print_set_aside(set_aside)
                print_plain()
            elif not unreadable:
                print_plain(f'\n{marked(PASS, clean)}\n')
            if unreadable:
                print_unreadable(unreadable)
            return

        # Print summary header
        error_count = len(issues)
        warning_count = len(warnings)

        if error_count > 0 and warning_count > 0:
            both = f'Found {count(error_count, "error")} and {count(warning_count, "warning")}{search_info}'
            print_plain(f'\n{marked(FAIL, both)}\n')
        elif error_count > 0:
            print_plain(f'\n{marked(FAIL, f"Found {count(error_count, 'error')}{search_info}")}\n')
        else:
            print_plain(f'\n{marked(WARN, f"Found {count(warning_count, 'warning')}{search_info}")}\n')

        # Print errors
        if issues:
            print_plain('Errors:')
            print_plain('─' * 60)

            issues_by_type: dict[CheckType, list[Issue]] = {}
            for issue in issues:
                issues_by_type.setdefault(issue.check_type, []).append(issue)

            for check_type, type_issues in sorted(issues_by_type.items(), key=lambda x: x[0].value):
                print_plain(f'\n{check_type.value.replace("_", " ").title()} ({len(type_issues)}):')
                print_plain('─' * 60)
                for issue in type_issues:
                    print_plain(f'  {issue.file}:{issue.line_num}')
                    print_plain(f'    {issue.message}')
                    if issue.similar_files:
                        print_plain('    → Possible matches:')
                        for similar in issue.similar_files:
                            print_plain(f'        {similar}')
                    if issue.suggestion:
                        print_suggestion(issue.suggestion)

        # Print warnings
        if warnings:
            if issues:
                print_plain()  # Extra space between errors and warnings

            print_plain('Warnings:')
            print_plain('─' * 60)

            warnings_by_type: dict[CheckType, list[Warning]] = {}
            for warning in warnings:
                warnings_by_type.setdefault(warning.check_type, []).append(warning)

            for check_type, type_warnings in sorted(warnings_by_type.items(), key=lambda x: x[0].value):
                print_plain(f'\n{check_type.value.replace("_", " ").title()} ({len(type_warnings)}):')
                print_plain('─' * 60)
                for warning in type_warnings:
                    print_plain(f'  {warning.file}:{warning.line_num}')
                    print_plain(f'    {warning.message}')
                    if warning.suggestion:
                        print_suggestion(warning.suggestion)

        if set_aside:
            print_plain()
            print_set_aside(set_aside)

        if unreadable:
            print_plain()
            print_unreadable(unreadable)

        print_rules_hint(issues, rules_path)
        print_plain()
    except BrokenPipeError:
        sys.stderr.close()


def print_set_aside(set_aside: list[SetAside]) -> None:
    """Say which hits the resolver dropped, and what each one resolved to.

    Not an error and not a warning, so nothing here fails a run. The reader is
    being handed a judgment to check, not a defect to fix: the path is on disk
    today, and whether that means the reference was repaired or that the old
    name simply has not been cleaned up yet is a question only they can answer.

    Printed whenever the check is guessing. A run that knows what each path
    became tests the hits against that and prints none of this, so a list here
    means refcheck had nothing to compare against.
    """
    print_plain(f'{count(len(set_aside), "hit")} matched the text and resolved to a path on disk, so none was reported:')
    print_plain('─' * 60)
    for entry in set_aside:
        print_plain(f'  {entry.file}:{entry.line_num}')
        print_plain(f'    Found: {entry.pattern}, inside {entry.token}')
        print_plain(f'    → resolves to {entry.target}')


def print_unreadable(unreadable: list[Unreadable]) -> None:
    """Say which files and directories the walk could not read.

    The one thing this tool sells is a clean result that means something, and a
    tree it could only partly open cannot support one. Naming what it could not
    reach is what keeps the tick honest for the files it did read.
    """
    unread = f'{count(len(unreadable), "path")} could not be read, so this scan covered less than the tree'
    print_plain(f'\n{marked(FAIL, unread)}\n')
    print_plain('Unreadable:')
    print_plain('─' * 60)
    for entry in unreadable:
        print_plain(f'  {entry.path}')
        print_plain(f'    {entry.reason}')


def print_sweep(
    sweep: 'SweepResult',
    patterns: dict[str, str],
    question: str = 'moves',
    filenames: dict[str, str] | None = None,
) -> None:
    """Print a cross-repo sweep, grouped by the repo each finding sits in.

    Paths are printed absolute rather than repo-relative. Every other refcheck
    run prints relative to the tree you are standing in, and this one is the
    exception because it is standing in none of them: repo-relative paths from
    every listed repo, with no repo in front of them, are not something a
    reader can open.

    What was not swept is printed too. A registry naming a path this machine
    does not hold is drift of its own, and a sweep reporting fewer clean repos
    than the registry lists is the false clean this tool exists to avoid.

    `question` is the one the run asked, `name`, `pattern` or `moves`, and
    `filenames` holds the old filenames a move sweep also looked for, each
    cited alone. Both change only what the count line says was looked for.
    A pattern sweep's set-aside hits follow its findings, with absolute paths.
    """
    try:
        print_plain()
        if not patterns:
            print_plain(f'{marked(PASS, "Nothing moved, so no repo was swept")}\n')
            return

        skipped = f' (skipped {len(sweep.retired)} retired)' if sweep.retired else ''

        repos = count(sweep.scanned, 'repo')
        looked_for = ', '.join(patterns)
        if question == 'name':
            clean_claim = f'No other repo names {looked_for}'
            asked = f'old name {looked_for}'
        elif question == 'pattern':
            clean_claim = f'No other repo holds a stale reference to {looked_for}'
            asked = f'pattern {looked_for}'
        elif filenames:
            clean_claim = 'No repo names a path that moved or an old filename'
            asked = f'{count(len(patterns), "moved path")}, old filename {", ".join(filenames)}'
        else:
            clean_claim = 'No repo names a path that moved'
            asked = count(len(patterns), 'moved path')

        # The tick is a claim about every repo the caller named, so a run that
        # could not read one of them has no tick to print. Saying "no repo names
        # a path that moved" above a repo the sweep never opened is the false
        # clean in one line.
        if sweep.issues:
            stale = f'Found {count(len(sweep.issues), "stale reference")} in {len(sweep.with_issues)} of {repos}{skipped}'
            print_plain(marked(FAIL, stale))
        elif not sweep.unreached:
            set_aside = sum(len(result.set_aside) for result in sweep.results)
            held = f', and {count(set_aside, "hit")} set aside' if set_aside else ''
            clean = f'{clean_claim} — {repos}, {asked}{skipped}{held}'
            print_plain(marked(PASS, clean))
        else:
            partial = f'{repos} swept, {asked}{skipped} — but the sweep could not read everything it was given'
            print_plain(marked(FAIL, partial))

        print_plain()

        for result in sweep.with_issues:
            print_plain(f'{result.repo.name}  ({result.repo.path})')
            print_plain('─' * 60)
            for issue in result.issues:
                print_plain(f'  {result.repo.path / issue.file}:{issue.line_num}')
                print_plain(f'    {issue.message}')
                if issue.suggestion:
                    print_suggestion(issue.suggestion)
            print_plain()

        if sweep.with_set_aside:
            print_set_aside(
                [
                    replace(entry, file=result.repo.path / entry.file, target=result.repo.path / entry.target)
                    for result in sweep.with_set_aside
                    for entry in result.set_aside
                ]
            )
            print_plain()

        print_unreached(sweep)
    except BrokenPipeError:
        sys.stderr.close()


def count(number: int, noun: str) -> str:
    return f'{number} {noun}' if number == 1 else f'{number} {noun}s'


def print_unreached(sweep: 'SweepResult') -> None:
    """Say what the sweep was asked to read and could not, as an error.

    Retired is the one deliberate skip, so it stays in the count line above.
    Everything here is the sweep covering less than it was handed, which the
    tick above cannot distinguish from a machine with nothing stale. A clean
    result is the entire product, so anything that narrows it without saying so
    is worse than a finding nobody wanted.
    """
    if not sweep.unreached:
        return

    unreadable = list(chain.from_iterable(result.unreadable for result in sweep.with_unreadable))
    total = len(sweep.absent) + len(sweep.unusable) + len(unreadable)

    unreached = f'{count(total, "path")} the sweep was asked to read and could not, so this run covered less than it claims'
    print_plain(marked(FAIL, unreached))
    print_plain('─' * 60)
    for description in sweep.unusable:
        print_plain(f'  {description}')
    for repo in sweep.absent:
        print_plain(f'  {repo.name}  ({repo.path})')
        print_plain('    No directory here, though the registry says this machine holds it')
    for entry in unreadable:
        print_plain(f'  {entry.path}')
        print_plain(f'    {entry.reason}')
    print_plain()


def print_document(record: dict) -> None:
    """Print a --json document on stdout, the one way every command emits one."""
    print(json.dumps(record, indent=2))


def print_rules(path: Path, rules: dict) -> None:
    """Print where a rules file is, what it was learned from, and every mapping in it."""
    print_plain(path)
    metadata = rules.get('_metadata', {})
    if metadata:
        print_plain(
            f'Learned {metadata.get("generated")} from {count(metadata.get("commits_analyzed", 0), "commit")} '
            f'over {metadata.get("time_window")} of history'
        )
    for heading, key in (('Directory mappings', 'directory_mappings'), ('File mappings', 'file_mappings')):
        mappings = rules.get(key, {})
        print_plain(f'\n{heading} ({len(mappings)}):')
        for old, new in mappings.items():
            print_plain(f'  {old} → {new}')


def print_resolved(rows: 'list[Resolved]') -> None:
    """Print each resolved value under its key, with the layer that set it.

    The layer is the half of the answer that says whether a value was asked
    for. A built-in pattern and a repo declaration produce the same silence,
    and only the source tells them apart.
    """
    width = max(len(row.key) for row in rows)
    for row in rows:
        if isinstance(row.value, list):
            print_plain(f'{row.key:<{width}}  {count(len(row.value), "pattern")}')
            for item in row.value:
                print_plain(f'{"":<{width}}    {item}')
        else:
            print_plain(f'{row.key:<{width}}  {row.value if row.value is not None else "none"}')
        # A note can hold the command to run next, so its wrapped lines hang
        # under the text after `from` rather than falling to the margin.
        indent = ' ' * (width + 4)
        source = f'from {row.layer}' + (f': {row.note}' if row.note else '')
        print_plain(
            textwrap.fill(
                source,
                width=shutil.get_terminal_size().columns,
                initial_indent=indent,
                subsequent_indent=indent + ' ' * len('from '),
                break_long_words=False,
                break_on_hyphens=False,
            )
        )


def unsuggested_broken_references(issues: list[Issue], rules_path: Path | None) -> list[Issue]:
    """The broken references that learned rules could have fed a suggestion, where this checkout has learned none.

    Rules feed exactly one thing: the "Possible matches" line under a broken
    reference. They detect nothing on their own, so a run that found nothing has
    nothing to gain from them, and neither does a reference that already
    carries a suggestion.
    """
    if rules_path is None or rules_path.exists():
        return []
    return [issue for issue in issues if issue.check_type.is_broken_reference and not issue.similar_files and not issue.suggestion]


def print_rules_hint(issues: list[Issue], rules_path: Path | None) -> None:
    """Mention learned rules only where they would have changed this output.

    Printed unconditionally the hint lands on nearly every passing run, and a
    prompt to do maintenance with no finding behind it is what teaches a reader
    to skim past the output.
    """
    unsuggested = unsuggested_broken_references(issues, rules_path)
    if not unsuggested:
        return

    hint = (
        f'{count(len(unsuggested), "broken reference")} came up with no suggestion.\n'
        "'refcheck rules learn' reads git's rename history to suggest where each went."
    )
    print_plain(f'\n{marked(HINT, hint)}', file=sys.stderr)
