"""Command-line interface for refcheck: the Typer app and every command on it."""

import os
import shlex
import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from typer._click.core import Context
from typer._click.exceptions import NoSuchOption
from typer.core import TyperGroup

from . import json_documents
from . import moves as moves_module
from . import registry as registry_module
from . import repository
from . import sweep as sweep_module
from .checker import ReferenceChecker
from .config import REPO_CONFIG
from .config import USER_CONFIG
from .config import Config
from .config import ConfigError
from .config import config_example
from .config import load_config
from .names import FLAG_WORD
from .names import NAME_WORD
from .names import SUBCOMMAND_WORD
from .output import PASS
from .output import count
from .output import marked
from .output import print_document
from .output import print_plain
from .output import print_resolved
from .output import print_results
from .output import print_rules
from .output import print_sweep
from .resolved_config import resolved_config
from .rules import LearnRulesError
from .rules import NotAGitRepository
from .rules import RulesFileError
from .rules import clear_rules
from .rules import get_rules_path
from .rules import learn_rules_from_git
from .rules import learned_checkouts
from .rules import read_rules
from .selfupdate import print_version
from .selfupdate import streams_are_a_terminal
from .selfupdate import update_config

HELP = (
    'Find file references that no longer resolve, and path patterns that will break the next time '
    'something moves. [b]check[/b] is the tool; [b]config[/b], [b]rules[/b] and [b]update[/b] maintain it. '
    'Bare [b]refcheck[/b] runs [b]refcheck check[/b], and every flag of the scan goes after [b]check[/b]. '
    'A reference breaks in the file that was not edited, so [b]check[/b] always reads the whole tree '
    'rather than a changeset, and infers the repo from the directory you run it in. Run any command '
    'with --help to see what comes next.'
    '\n\n'
    'Moved, renamed or deleted a file: run [b]refcheck check --moves[/b] before committing, and '
    '[b]refcheck check --moves-since origin/main[/b] over a branch. Renamed or removed a tool, a '
    'subcommand, a flag, an environment variable or a code identifier: run [b]refcheck check --name[/b] '
    'with the old name once the change lands, since git records no such move for --moves to read.'
    '\n\n'
    '--pattern looks for a path and matches inside longer words, which is right for a moved file; '
    '--name looks for a tool, a subcommand, a flag or a variable only where it stands as a name, which is right '
    'for a rename.'
)

# The root's command list, grouped by purpose: the command that does the work,
# then the ones that keep it working.
CHECK_PANEL = 'Check'
MAINTENANCE_PANEL = 'Maintenance'

FLAG_MAP_HEADING = 'Which flag answers which change'

CHECK_SUMMARY = (
    'Validate every file reference in the tree. Give it a directory to narrow the search, --pattern '
    'to ask the one question a move leaves behind — what still points at the old path? — or --name to '
    'ask what a rename or a removal leaves behind: where is a tool, a subcommand, a flag or a variable that is gone '
    'still named?'
)

# The flag map prints only in check's own help. The root's command list shows
# CHECK_SHORT_HELP, so it names where the map is rather than saying "below".
CHECK_HELP = f'{CHECK_SUMMARY} "{FLAG_MAP_HEADING}", below, maps each kind of change to its flag.'
CHECK_SHORT_HELP = f'{CHECK_SUMMARY} "{FLAG_MAP_HEADING}", in [b]refcheck check --help[/b], maps each kind of change to its flag.'

EXAMPLES_HEADING = '[b]Examples[/b]'

# The root's help and check's own help show the same check examples, so both
# read them from here.
CHECK_EXAMPLES = [
    '[b]refcheck check[/b] — every source and bash reference in the repo, plus fragile-path warnings',
    '[b]refcheck check apps/ --type sh[/b] — narrow to one directory and one file type',
    '[b]refcheck check --strict[/b] — CI mode, where a warning is a failure',
    '[b]refcheck check --pattern "old/path/" --desc "now new/path/"[/b] — after a move, what still points at the old path',
    '[b]refcheck check --moves[/b] — ask that of every rename and deletion you have staged, without naming them',
    '[b]refcheck check --moves-since origin/main[/b] — the same over a branch, for CI',
    (
        '[b]refcheck check --moves-since origin/main --registry <repos.json>[/b] — and of every other '
        'repo the registry lists, which is where a rename breaks something you cannot see'
    ),
    (
        '[b]refcheck check --name oldtool --desc "now newtool" --registry <repos.json> --registry <stores.json>[/b] '
        '— after renaming a tool, every place in every listed repo and store that still names it'
    ),
    (
        '[b]refcheck check --name "tool oldsub" --desc "now newtool sub" --registry <repos.json> --registry <stores.json>[/b] '
        '— after renaming, moving or removing a subcommand, every caller and every mention of it'
    ),
    '[b]refcheck check --moves --json[/b] — the same report as one JSON document on stdout, for a script to read',
]

CONFIG_EXAMPLES = [
    '[b]refcheck config show[/b] — every value a run resolves, and the layer that set it, the exclusions among them',
    '[b]refcheck config example repo > .refcheck.toml[/b] — start a repo config, every key at its default',
]

RULES_EXAMPLES = [
    "[b]refcheck rules learn[/b] — write this checkout's rules from git's rename history",
    '[b]refcheck rules show[/b] — where they are and what they map',
    '[b]refcheck rules list[/b] — every checkout with rules on this machine, and which are gone',
]

EPILOG = '\n\n'.join(
    [
        EXAMPLES_HEADING,
        *CHECK_EXAMPLES,
        *CONFIG_EXAMPLES,
        *RULES_EXAMPLES,
        '[b]refcheck update[/b] — install the latest release',
    ]
)

EXIT_CODES_HEADING = '[b]Exit codes[/b]'

CONFIG_EPILOG = '\n\n'.join(
    [
        EXAMPLES_HEADING,
        *CONFIG_EXAMPLES,
        EXIT_CODES_HEADING,
        '0: printed.\n2: a mistake in the command, or a config file refcheck cannot take as written. The message on stderr names which.',
    ]
)

UPDATE_EPILOG = '\n\n'.join(
    [
        EXAMPLES_HEADING,
        '[b]refcheck update[/b] — install the newest release and list its commits',
        '[b]refcheck update --check[/b] — only report whether a newer one exists',
        '[b]refcheck update --no-changelog[/b] — install it without listing its commits',
        EXIT_CODES_HEADING,
        (
            '0: updated, already the latest, or --check answered.\n'
            '1: the update or the check for one failed, and stderr says why.\n'
            '2: a mistake in the command.'
        ),
    ]
)

RULES_EPILOG = '\n\n'.join(
    [
        EXAMPLES_HEADING,
        *RULES_EXAMPLES,
        "[b]refcheck rules clear[/b] — delete this checkout's rules",
        '[b]refcheck check[/b] — a broken source or bash reference then lists what the learned rules say replaced its target',
        EXIT_CODES_HEADING,
        (
            '0: done, or there were no rules to show, list or clear.\n'
            '1: git could not read the rename history, or a rules file could not be read, written or deleted.\n'
            '2: a mistake in the command, a config file refcheck cannot take as written, or learn, '
            'or show or clear with no checkout named, outside a git repository, or show or clear naming a '
            'checkout that is not there and holds no rules.'
        ),
    ]
)

CHECK_EPILOG = '\n\n'.join(
    [
        EXAMPLES_HEADING,
        *CHECK_EXAMPLES,
        f'[b]{FLAG_MAP_HEADING}[/b]',
        (
            'Moved, renamed or deleted a file or directory: --moves before committing, --moves-since '
            '<base> over a branch, or --pattern "old/path/" by hand. With --registry, --moves also asks '
            'where a filename the change took out of use is still cited, once neither this tree nor any '
            'listed repo holds a file of that name.\n'
            'Renamed or removed a tool: --name oldtool.\n'
            'Renamed or removed an environment variable: --name OLD_NAME.\n'
            'Renamed or removed a function, a field or a key: --name OldName or --name old_name.\n'
            'Renamed, moved or removed a subcommand: --name "tool oldsub", once per subcommand.\n'
            'Moved a flag under a subcommand, renamed or removed it: --name "tool --oldflag", or '
            '--name "tool sub --oldflag" for a subcommand\'s flag, once per flag.\n'
            'Add --registry once per registry to ask every repo and store, not just this one. A tool, '
            'a subcommand, a flag or a variable is not a file git moves, so a pre-commit hook never asks --name for you: '
            'run it when the change lands.'
        ),
        '[b]Excluding a repo of its own generated output[/b]',
        (
            'The built-in exclusions cover what is true of any repository — logs, changelogs, tool caches. '
            'Which of [i]this[/i] repo’s directories hold generated output is a fact only the repo '
            'knows, so its repo config says so. [b]refcheck config example repo[/b] prints one, and '
            '[b]refcheck config show[/b] lists every exclusion in force.'
        ),
        (
            'A file written by a tool names what a path was when the tool ran, so a hit inside one is '
            'history rather than a stale reference. --exclude adds a pattern for one run without '
            'declaring it.'
        ),
        '[b]What counts as what[/b]',
        (
            'Errors, always checked, exit 1: a source statement naming a file that is not there, a bash/sh '
            'invocation of a .sh file that is not there, a --pattern hit whose path is not on disk, every '
            '--name hit, and any path this run was handed and could not read.'
        ),
        (
            'Not read, so a clean run says nothing about it: an unquoted source target with no / and no '
            '.sh, .bash or .zsh suffix, such as source .env, any source after the first on a line, a '
            'bash/sh call with an option before the path, such as bash -e x.sh, a path behind a variable '
            'that no script here sets from its own directory or the repo root, such as '
            'bash "$UNSET_DIR/x.sh", and a path whose quotes close after the variable, such as '
            'bash "$SCRIPT_DIR"/x.sh.'
        ),
        (
            'Warnings, checked by default, exit 0 unless --strict: relative paths that only resolve from '
            'one directory, and directory variables built by ../ traversal.'
        ),
        (
            'Set aside, never a failure: a --pattern hit whose path is on disk. Whether that means the '
            'reference was repaired or that the old name is simply still there is yours to say, so each '
            'one is listed with the path it resolved to. --moves knows what each path became and lists '
            'only the hits that record cannot account for.'
        ),
        EXIT_CODES_HEADING,
        (
            '0: clean, or only warnings without --strict.\n'
            '1: an error, a warning under --strict, or a listed repo the sweep could not read.\n'
            '2: refused, because the command, a directory, a registry, a config file or a git range could '
            'not be taken as given, or --moves or --moves-since ran outside a git repository. The '
            'message on stderr names which.'
        ),
        '[b]What --name counts as a use of the name[/b]',
        (
            'A hit counts only in a shape the English word never takes, such as a code span, a path '
            'segment or a shell command, and which shapes count depends on whether the line is prose, '
            'code or config, or shell. The bare word in a sentence is not one, because nothing tells the '
            'tool from the English word it may also be, so a name in running prose is left for you to '
            'find. A hyphenated name, an environment variable and a code identifier such as OldName or old_name are '
            'the exceptions: English rarely writes one, so the whole word counts on every line. '
            'A subcommand that kept the old name in the tool that absorbed it is reported too: '
            'read those hits, and exclude them in that repo’s config.'
        ),
    ]
)


class ScanFlagOutsideCheck(NoSuchOption):
    """A scan flag given ahead of any command, with the call that runs it under check."""

    def __init__(self, option_name: str, corrected_call: list[str], ctx: Context):
        self.corrected_call = corrected_call
        super().__init__(option_name, message=f'{option_name} belongs to check: {shlex.join(corrected_call)}', ctx=ctx)


class RootGroup(TyperGroup):
    """The root command, which points a scan flag given ahead of any command at check.

    The scan's flags belong to check, so refcheck itself refuses them. Click's
    own refusal names the flag and stops there; this one also names the command
    the flag belongs to, and spells the call that runs it.
    """

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        # Click consumes the list it parses, so the call as given is kept aside.
        given = list(args)
        try:
            return super().parse_args(ctx, args)
        except NoSuchOption as error:
            check_command = self.get_command(ctx, 'check')
            if check_command is None:
                raise
            if not any(error.option_name in (*param.opts, *param.secondary_opts) for param in check_command.params):
                raise
            # The whole call moves under check only when it names no command of
            # its own, since then every argument in it is one of check's.
            commands = set(self.list_commands(ctx))
            rest = given if not commands.intersection(given) else [error.option_name]
            raise ScanFlagOutsideCheck(error.option_name, [ctx.command_path, 'check', *rest], ctx) from error


app = typer.Typer(
    name='refcheck',
    cls=RootGroup,
    add_completion=False,
    help=HELP,
    epilog=EPILOG,
    context_settings={'help_option_names': ['-h', '--help']},
)


def version_callback(value: bool) -> None:
    if value:
        print_version()
        raise typer.Exit(0)


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            '--version',
            callback=version_callback,
            is_eager=True,
            help='Show the installed version and exit.',
        ),
    ] = False,
):
    """Options that belong to refcheck itself rather than to any one of its commands."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(check)


class Question(StrEnum):
    """The one question a check run asks. Its value is the `question` its --json document reports."""

    REFERENCES = 'references'
    PATTERN = 'pattern'
    NAME = 'name'
    MOVES = 'moves'

    @property
    def flag(self) -> str:
        """The flag that asks it. A run given none of them asks for references."""
        return '' if self is Question.REFERENCES else f'--{self.value}'

    @property
    def searches_text(self) -> bool:
        """Whether it looks for a path or a name typed on the command line, the hits --desc labels."""
        return self in (Question.PATTERN, Question.NAME)

    @classmethod
    def asked(cls, *, pattern: str | None, name: str | None, moves: bool) -> list['Question']:
        """Each question the flags ask. More than one is refused, so a run answers at most one."""
        return [question for question, given in ((cls.PATTERN, pattern), (cls.NAME, name), (cls.MOVES, moves)) if given]


@app.command(help=CHECK_HELP, short_help=CHECK_SHORT_HELP, epilog=CHECK_EPILOG, rich_help_panel=CHECK_PANEL)
def check(
    path: Annotated[
        Path | None,
        typer.Argument(
            help='Directory to check. Defaults to the current one, which a --registry run checks only when it is a repository.',
            rich_help_panel='Scope',
        ),
    ] = None,
    file_type: Annotated[
        str | None,
        typer.Option('--type', '-t', help="Only files of this extension, e.g. 'sh' or '.sh'.", rich_help_panel='Filters'),
    ] = None,
    skip_docs: Annotated[
        bool,
        typer.Option('--skip-docs', help='Leave markdown out of the scan.', rich_help_panel='Filters'),
    ] = False,
    test_mode: Annotated[
        bool,
        typer.Option('--test-mode', help='Include test fixtures, which are excluded by default.', rich_help_panel='Filters'),
    ] = False,
    exclude: Annotated[
        list[str] | None,
        typer.Option(
            '--exclude',
            help="Also skip paths matching this glob. Repeatable, and added to the repo config's.",
            rich_help_panel='Filters',
        ),
    ] = None,
    patterns: Annotated[
        list[str] | None,
        typer.Option(
            '--pattern',
            help=(
                "An old path to hunt for, e.g. 'old/path/'. It matches inside longer words, "
                'so a renamed tool, subcommand, flag or variable goes to --name. With --registry, every '
                'other listed repo is asked what this tree is asked.'
            ),
            rich_help_panel='Pattern search',
        ),
    ] = None,
    desc: Annotated[
        str | None,
        typer.Option('--desc', help='What the --pattern or --name became, shown beside each hit.', rich_help_panel='Pattern search'),
    ] = None,
    check_moves: Annotated[
        bool,
        typer.Option(
            '--moves',
            help='Also hunt for what the staged renames and deletions left behind, or those in the range pre-commit names.',
            rich_help_panel='Pattern search',
        ),
    ] = False,
    moves_since: Annotated[
        str | None,
        typer.Option('--moves-since', help='The same, for every move between REF and HEAD.', rich_help_panel='Pattern search'),
    ] = None,
    names: Annotated[
        list[str] | None,
        typer.Option(
            '--name',
            help=(
                'The old name of a tool, an environment variable or a code identifier, or a tool and its old '
                "subcommand or flag, reported wherever it is still named, e.g. 'oldtool', 'OLD_NAME', "
                "'OldName', 'tool oldsub' or 'tool --oldflag'. One per run."
            ),
            rich_help_panel='Pattern search',
        ),
    ] = None,
    registry: Annotated[
        list[Path] | None,
        typer.Option(
            '--registry',
            help=(
                'Ask the same of every repo or store this registry lists, not just this one. Repeatable. '
                f'The registry is {registry_module.REGISTRY_SHAPE}.'
            ),
            rich_help_panel='Pattern search',
        ),
    ] = None,
    strict: Annotated[
        bool,
        typer.Option('--strict', help='Treat warnings as errors, so CI fails on them.', rich_help_panel='Severity'),
    ] = False,
    no_warn: Annotated[
        bool,
        typer.Option('--no-warn', help='Check only for errors, skipping fragile-path warnings.', rich_help_panel='Severity'),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option(
            '--json',
            help='Print the report as one JSON document on stdout.',
            rich_help_panel='Output',
        ),
    ] = False,
):
    root_dir = Path.cwd()
    search_path = path.resolve() if path else root_dir
    # `.sh` is how a suffix is usually written, and the walk compares the part after the dot.
    file_type = file_type.removeprefix('.') if file_type else None

    # A directory that is not there holds no references, so walking it finds
    # nothing, every check passes over nothing, and the run reports valid. That
    # is the tool certifying a tree it never opened, which is worse than any
    # finding it could have reported.
    if path is not None and not search_path.exists():
        # A typo and a moved directory print the same refusal, so it names the
        # nearest directory that is there rather than guessing which happened.
        nearest = next(parent for parent in search_path.parents if parent.exists())
        print_plain(
            f'refcheck: {search_path} is not there, so a scan of it would call every reference in it valid.\n'
            f'ls {shlex.quote(str(nearest))} lists what is there. '
            'refcheck check takes one of those directories, or none to check the current one.',
            file=sys.stderr,
        )
        raise typer.Exit(2)

    try:
        search_path.relative_to(root_dir)
    except ValueError:
        root_dir = search_path

    # Discovery starts at the repo root rather than the cwd, so narrowing the
    # scan to a subdirectory reads the same declarations as a whole-repo run.
    config = config_or_exit(root_dir)
    flag_patterns = list(exclude or [])
    config.exclude = [*config.exclude, *flag_patterns]

    # Each flag is declared repeatable only so a repeat is seen. Click keeps
    # the last of a plain option's repeats, and a run that searched for one
    # would print a tick the caller reads as covering both.
    for flag, given, each_run in (('--pattern', patterns, 'path'), ('--name', names, 'name')):
        if given and len(given) > 1:
            print_plain(
                f'refcheck: {flag} was given {len(given)} times, and a run hunts for one {each_run}, so run check once per {each_run}.',
                file=sys.stderr,
            )
            raise typer.Exit(2)
    pattern = patterns[0] if patterns else None
    name = names[0] if names else None

    asked = Question.asked(pattern=pattern, name=name, moves=check_moves or bool(moves_since))

    # The sweep needs old paths to look for, and the source/bash checks are not
    # one: validating another repo's references is that repo's own run. Saying
    # so beats parsing into a walk of every listed repo that asks them nothing.
    if registry and not asked:
        print_plain(
            'refcheck: --registry sweeps other repos for what a move or a rename left behind, '
            'so it needs --moves, --moves-since, --pattern or --name to say what.',
            file=sys.stderr,
        )
        raise typer.Exit(2)

    # Each of these is its own question, and a run answers one. Taking two would
    # answer the first and print a tick the caller reads as covering both.
    if len(asked) > 1:
        print_plain(
            f'refcheck: {" and ".join(each.flag for each in asked)} each ask a different question, so pass one per run.', file=sys.stderr
        )
        raise typer.Exit(2)
    question = asked[0] if asked else Question.REFERENCES

    if desc is not None and not question.searches_text:
        from_git = ' --moves reads what each path became from git.' if question is Question.MOVES else ''
        print_plain(f'refcheck: --desc labels the hits of --pattern or --name, so it needs one of them.{from_git}', file=sys.stderr)
        raise typer.Exit(2)

    # A slash makes it a path, which --pattern resolves and --name would only
    # match as text.
    if name is not None:
        first, *rest = name.split() or ['']
        if not NAME_WORD.fullmatch(first) or not all(SUBCOMMAND_WORD.fullmatch(word) or FLAG_WORD.fullmatch(word) for word in rest):
            path_hint = ' For a path, use --pattern.' if '/' in name else ''
            print_plain(
                "refcheck: --name takes a tool's name, then optionally its subcommand or one of its flags: "
                "'oldtool', 'tool oldsub' or 'tool --oldflag'. A name is letters, digits, '.', '_' or '-', "
                "a subcommand may also join such names with ':', as in 'task feed:pull', "
                "and a flag is '-' or '--' and then letters, digits, '_' or '-'. "
                f'{name!r} is not one of those.{path_hint}',
                file=sys.stderr,
            )
            raise typer.Exit(2)
        name = ' '.join(name.split())
    # The path or name that a pattern or name question looks for. One run gives at most one of them.
    searched_for = pattern or name or ''

    # Decided from the directory alone, so a run in the wrong place is refused
    # before it walks a tree it would then throw away.
    repo_root = repository.root(root_dir)
    if question is Question.MOVES and repo_root is None:
        flag = '--moves-since' if moves_since else '--moves'
        print_plain(
            f'refcheck: {flag} reads the change from git, and {root_dir} is in no git repository. '
            'Run it inside the repository the change is in.',
            file=sys.stderr,
        )
        raise typer.Exit(2)

    checker = ReferenceChecker(
        root_dir=root_dir,
        search_path=search_path,
        skip_docs=skip_docs,
        file_type=file_type,
        warn_fragile=not no_warn,
        strict=strict,
        test_mode=test_mode,
        config=config,
    )

    listed = load_registries(registry) if registry else None
    source_main = main_checkout_of(repo_root) if listed and repo_root is not None else None
    # With --registry and no path, the current directory is one more tree to
    # ask only when it is a repository. Run from a home directory, it would
    # walk every file under it before asking any listed repo.
    walks_here = path is not None or not registry or repo_root is not None
    sweep_patterns: dict[str, str] = {}
    found: list[moves_module.Move] = []
    gone_filenames: dict[str, str] = {}
    filenames_still_held: list[str] = []
    unmatchable: list[str] = []

    if question is Question.PATTERN:
        sweep_patterns = {searched_for: desc or f'Old pattern: {searched_for}'}
        if walks_here:
            # The sweep skips this tree, so its GitHub URLs into listed repos are asked here.
            listed_repos = sweep_module.listed_repos(listed, repo_root or root_dir, source_main) if listed else None
            checker.check_patterns(sweep_patterns, listed=listed_repos)
    elif question is Question.NAME:
        sweep_patterns = {searched_for: desc or ''}
        if walks_here:
            checker.check_names(sweep_patterns)
    else:
        checker.run_all_checks()

        if question is Question.MOVES and repo_root is not None:
            # A bare name settles nothing in this repo, except as the whole path
            # of a GitHub URL into it. Other repos reach it by an absolute path,
            # which settles it, so the sweep asks it whole.
            try:
                found = (
                    moves_module.since(moves_since, repo_root, include_bare_names=True)
                    if moves_since
                    else moves_module.in_pre_commit_change(repo_root, include_bare_names=True)
                )
            except moves_module.UnknownRevision as error:
                print_plain(unknown_revision_message(error.ref, moves_since, repo_root), file=sys.stderr)
                raise typer.Exit(2) from error
            except moves_module.UnreadableChange as error:
                print_plain(f'refcheck: git could not read the change, so no move in it was checked.\n{error}', file=sys.stderr)
                raise typer.Exit(2) from error
            # git recorded what each path became, so a hit that resolves can be
            # tested against it rather than taken for a repair on the strength
            # of some file of that name being on disk.
            checker.check_patterns(
                {move.old: move.description for move in found},
                {move.old: move.new for move in found if move.new},
                bare_names={move.old for move in found if move.is_bare},
            )
            checker.credit_moves({move.old: move.description for move in found})
            sweep_patterns = {move.old: move.description for move in found}

    swept = None
    if listed:
        # A filename the change took out of use is cited alone as often as by
        # path. It is asked only once neither this tree nor any listed repo
        # holds a file of that name, because until then the citation names
        # something real. The main checkout of a worktree's repository still
        # holds what the worktree deleted, so the worktree answers for it.
        candidates, unmatchable = moves_module.old_filenames(found)
        if candidates:
            others = [repo.path for repo in listed.repos if repo.is_on_disk and Path(os.path.realpath(repo.path)) != source_main]
            roots = [repo_root or root_dir, *others]
            held = sweep_module.held_filenames(roots)
            gone_filenames = {old: became for old, became in candidates.items() if old not in held}
            filenames_still_held = sorted(set(candidates) - set(gone_filenames))
            checker.check_filenames(gone_filenames)
        swept = sweep_other_repos(
            listed,
            sweep_patterns,
            question,
            skip_docs,
            file_type,
            test_mode,
            flag_patterns,
            repo_root or root_dir,
            search_path if walks_here else None,
            gone_filenames,
            source_main,
        )

    # A filter that leaves no file passes every check over nothing. Unfiltered,
    # an empty tree had nothing to check; filtered, the filter selected nothing.
    files_scanned = (len(checker.files_scanned) if walks_here else 0) + (swept.files_scanned if swept else 0)
    narrowing = [
        *([f'--type {file_type} (files named *.{file_type})'] if file_type else []),
        *(['--skip-docs'] if skip_docs else []),
        *(f'--exclude {shlex.quote(glob)}' for glob in flag_patterns),
    ]
    if not files_scanned and (narrowing or path is not None):
        searched_text = question.searches_text or any(not move.is_bare for move in found)
        print_plain(nothing_left_to_scan(narrowing, search_path if walks_here else None, bool(swept), searched_text), file=sys.stderr)
        raise typer.Exit(2)

    # A path the run was handed and could not read fails it, the same as a
    # finding. Both mean the tick would be a lie, and the tick is the product.
    unreached = bool(checker.unreadable) or bool(swept and swept.unreached)
    failed = bool(checker.issues or (swept and swept.issues) or unreached or (checker.strict and checker.warnings))

    if checker.rules_unreadable:
        print_plain(
            f"refcheck: {checker.rules_unreadable}, so no learned rule fed a suggestion. 'refcheck rules learn' writes it again.",
            file=sys.stderr,
        )

    if as_json:
        print_document(
            json_documents.check(
                question=question.value,
                pattern=pattern,
                name=name,
                description=desc,
                moves_since=moves_since,
                moves=found if question is Question.MOVES else None,
                tree=json_documents.tree_record(
                    checker.root_dir,
                    checker.search_path,
                    len(checker.files_scanned),
                    checker.issues,
                    checker.warnings,
                    checker.set_aside,
                    checker.unreadable,
                )
                if walks_here
                else None,
                sweep=None if swept is None else json_documents.sweep_record(swept, gone_filenames, filenames_still_held, unmatchable),
                exit_code=int(failed),
            )
        )
    else:
        if walks_here:
            print_results(
                checker.issues,
                checker.warnings,
                checker.get_rules_path(),
                checker.root_dir,
                checker.search_path,
                checker.unreadable,
                checker.set_aside,
                claim=clean_claim(question, searched_for, found, moves_since),
                files_scanned=len(checker.files_scanned),
            )

        if swept is not None:
            print_sweep(swept, sweep_patterns, question=question.value, filenames=gone_filenames)
            if filenames_still_held:
                print_plain(
                    f'Not asked as old filenames, because this tree or a listed repo still holds one: {", ".join(filenames_still_held)}'
                )
            if unmatchable:
                print_plain(f'Not asked as old filenames, because no shape can match them: {", ".join(unmatchable)}')
            if filenames_still_held or unmatchable:
                print_plain()

    if streams_are_a_terminal():
        # 257ms → 205ms on `refcheck check` writing to a pipe, 2026-12-23
        from pyselfupdate import notify

        notify(update_config())

    raise typer.Exit(int(failed))


config_app = typer.Typer(
    name='config',
    no_args_is_help=True,
    help='Show the values a run resolves from the user config, the repo config and the built-ins, or print an example of either file.',
    epilog=CONFIG_EPILOG,
)
app.add_typer(config_app, rich_help_panel=MAINTENANCE_PANEL)


def json_option():
    return typer.Option('--json', help='Print one JSON document on stdout.')


@config_app.command(name='show', epilog=CONFIG_EPILOG)
def config_show(
    path: Annotated[Path | None, typer.Argument(help='The directory a run would start in. Defaults to the current one.')] = None,
    as_json: Annotated[bool, json_option()] = False,
):
    """Every value a run resolves, and the layer that set it: config files, rules file, history window and exclusions."""
    start = path.resolve() if path else Path.cwd()
    try:
        rows = resolved_config(start)
    except ConfigError as error:
        print_plain(f'refcheck: {error}', file=sys.stderr)
        raise typer.Exit(2) from error
    if as_json:
        print_document(json_documents.config_show(start, rows))
    else:
        print_resolved(rows)


class ConfigFile(StrEnum):
    user = 'user'
    repo = 'repo'


@config_app.command(name='example', epilog=CONFIG_EPILOG)
def print_config_example(
    which: Annotated[ConfigFile, typer.Argument(help="user for the per-person config, repo for a repository's own.")],
):
    """Print an annotated config file holding every key refcheck reads from it, each at its default."""
    print(config_example(USER_CONFIG if which is ConfigFile.user else REPO_CONFIG), end='')


rules_app = typer.Typer(
    name='rules',
    no_args_is_help=True,
    help=(
        "Learned rules map what git's rename history says a missing file became, so a broken source or bash "
        'reference can suggest its replacement. They detect nothing. Each checkout has its own, in the '
        'state directory rather than the checkout.'
    ),
    short_help='Learn, show, list or clear the renames that suggest a fix for a broken reference.',
    epilog=RULES_EPILOG,
)
app.add_typer(rules_app, rich_help_panel=MAINTENANCE_PANEL)

CHECKOUT_HELP = "A checkout as 'refcheck rules list' prints it. Defaults to the repository holding the current directory."


def checkout_or_exit(checkout: Path | None) -> Path:
    """The checkout a rules command acts on, refusing a named one that selects nothing.

    A checkout that is gone but still holds rules is accepted, because
    'rules list' marks it and 'rules clear' naming it is how its rules go.
    """
    if checkout is not None:
        named = Path(os.path.abspath(checkout))
        if not named.exists() and not get_rules_path(named).exists():
            print_plain(
                f"refcheck: {named} is not there and holds no rules; 'refcheck rules list' prints every checkout that does.",
                file=sys.stderr,
            )
            raise typer.Exit(2)
        return named
    found = repository.root(Path.cwd())
    if found is None:
        print_plain(
            f"refcheck: {Path.cwd()} is in no git repository, so it has no rules. Name a checkout, as 'refcheck rules list' prints them.",
            file=sys.stderr,
        )
        raise typer.Exit(2)
    return found


@rules_app.command(name='learn', epilog=RULES_EPILOG)
def rules_learn():
    """Write this checkout's rules from git's rename history, replacing any it had. 'refcheck rules show' prints where."""
    try:
        learned = learn_rules_from_git(config_or_exit(Path.cwd()).time_window)
    except NotAGitRepository as error:
        print_plain(
            f"refcheck: rules learn reads git's rename history, and {error}. Run it inside the repository to learn from.",
            file=sys.stderr,
        )
        raise typer.Exit(2) from error
    except LearnRulesError as error:
        print_plain(f'refcheck: {error}', file=sys.stderr)
        raise typer.Exit(1) from error
    summary = '\n'.join(
        [
            f'Wrote {learned.path}',
            f'Time window: {learned.time_window}',
            f'Commits analyzed: {learned.commits_analyzed}',
            f'Directory mappings: {learned.directory_mappings}',
            f'File mappings: {learned.file_mappings}',
        ]
    )
    print_plain(marked(PASS, summary), file=sys.stderr)


@rules_app.command(name='show', epilog=RULES_EPILOG)
def rules_show(
    checkout: Annotated[Path | None, typer.Argument(help=CHECKOUT_HELP)] = None,
    as_json: Annotated[bool, json_option()] = False,
):
    """Where a checkout's rules are, and every mapping in them."""
    root = checkout_or_exit(checkout)
    path = get_rules_path(root)
    try:
        rules = read_rules(path)
    except RulesFileError as error:
        print_plain(f"refcheck: {error}. 'refcheck rules learn' in {root} writes it again.", file=sys.stderr)
        raise typer.Exit(1) from error
    if as_json:
        print_document(json_documents.rules_show(root, path, rules))
    elif rules is None:
        print_plain(f"No rules learned for {root}. 'refcheck rules learn' there writes them.")
    else:
        print_rules(path, rules)


@rules_app.command(name='list', epilog=RULES_EPILOG)
def rules_list(as_json: Annotated[bool, json_option()] = False):
    """Every checkout with rules on this machine, marking the ones no longer there."""
    learned = [(root, path, (root / '.git').exists()) for root, path in learned_checkouts()]
    if as_json:
        print_document(json_documents.rules_list(learned))
        return
    if not learned:
        print_plain("No rules learned on this machine. 'refcheck rules learn' in a checkout writes them.")
    for root, _, there in learned:
        print_plain(root if there else f"{root}  (gone: 'refcheck rules clear {root}' deletes its rules)")


@rules_app.command(name='clear', epilog=RULES_EPILOG)
def rules_clear(checkout: Annotated[Path | None, typer.Argument(help=CHECKOUT_HELP)] = None):
    """Delete a checkout's rules, so a broken reference suggests nothing from them until rules learn runs again."""
    root = checkout_or_exit(checkout)
    try:
        deleted = clear_rules(root)
    except RulesFileError as error:
        print_plain(f'refcheck: {error}', file=sys.stderr)
        raise typer.Exit(1) from error
    print_plain(f'Deleted {deleted}' if deleted else f'No rules learned for {root}, so nothing was deleted.')


# Registered last so `check` heads the command list. The command is declared
# here rather than by pyselfupdate's add_update_command, which needs the library
# imported to build it, so every command would load the HTTP and TLS stack. The
# body calls run_update, whose step order is load-bearing, so the update path
# stays the same as every other consumer's.
@app.command(name='update', help='Update refcheck to the latest release.', epilog=UPDATE_EPILOG, rich_help_panel=MAINTENANCE_PANEL)
def update(
    check_only: Annotated[bool, typer.Option('--check', help='Report whether an update is available without installing it.')] = False,
    skip_changelog: Annotated[bool, typer.Option('--no-changelog', help='Do not list the commits between versions.')] = False,
) -> None:
    # 444ms → 340ms on `refcheck --help`, 2026-11-21
    from pyselfupdate.typercmd import run_update

    run_update(update_config(), check_only=check_only, skip_changelog=skip_changelog)


def clean_claim(question: Question, searched_for: str, moved: list[moves_module.Move], moves_since: str | None) -> str:
    """What a run with nothing to report asserts, named for the question it asked."""
    if question is Question.PATTERN:
        return f'No stale reference to {searched_for}'
    if question is Question.NAME:
        return f'No line still names {searched_for}'
    if question is Question.REFERENCES:
        return 'All file references valid'
    scope = f'since {moves_since}' if moves_since else 'in this change'
    asked = [move for move in moved if not move.is_bare]
    if asked:
        return f'All file references valid, and no stale reference to the {count(len(asked), "path")} moved or deleted {scope}'
    if moved:
        return f'All file references valid, and the only paths moved {scope} are bare filenames, which only --registry asks after'
    return f'All file references valid, and nothing was moved or deleted {scope}'


def nothing_left_to_scan(narrowing: list[str], searched: Path | None, swept: bool, searched_text: bool) -> str:
    """The refusal for a run its filters left with no file to read."""
    where = ' or '.join([*([f'under {searched}'] if searched else []), *(['in any listed repo'] if swept else [])])
    head = f'{" and ".join(narrowing)} left no file to read {where}' if narrowing else f'there is no file to read {where}'
    lines = [f'refcheck: {head}, so the run would pass over nothing.']
    if not searched_text:
        lines.append('Without --pattern or --name, the check reads only markdown and shell files.')
    return '\n'.join(lines)


def unknown_revision_message(ref: str, moves_since: str | None, repo_root: Path) -> str:
    """The refusal for a range end git resolves to no commit, naming where the ref came from and how to get it."""
    if moves_since is not None and ref == moves_since:
        source = f'--moves-since {ref}'
    elif moves_since is None:
        source = f'{ref}, the range end pre-commit exported as PRE_COMMIT_FROM_REF or PRE_COMMIT_TO_REF,'
    else:
        source = ref
    return (
        f'refcheck: {source} names no commit git knows in {repo_root}, so no move in the range was checked. '
        "Fetch it, as in 'git fetch origin main', or 'git fetch --deepen' in a shallow clone, "
        "or name a ref that 'git rev-parse --verify' resolves."
    )


def load_registries(registries: list[Path]) -> registry_module.Registry:
    try:
        return registry_module.load_all(registries)
    except registry_module.RegistryError as error:
        print_plain(f'refcheck: {error}. --registry takes {registry_module.REGISTRY_SHAPE}.', file=sys.stderr)
        raise typer.Exit(2) from error


def sweep_other_repos(
    listed: registry_module.Registry,
    patterns: dict[str, str],
    question: Question,
    skip_docs: bool,
    file_type: str | None,
    test_mode: bool,
    flag_excludes: list[str],
    source_root: Path,
    scanned_here: Path | None,
    filenames: dict[str, str],
    source_main: Path | None,
) -> sweep_module.SweepResult:
    """Ask every repo the registries list what a move or a rename left behind, printing nothing."""
    if question is Question.NAME:
        swept = sweep_module.names_across_repos(
            listed,
            patterns,
            skip_docs=skip_docs,
            file_type=file_type,
            test_mode=test_mode,
            flag_excludes=flag_excludes,
            already_scanned=scanned_here,
            source_root=source_root,
            source_main=source_main,
        )
    elif question is Question.PATTERN:
        swept = sweep_module.patterns_across_repos(
            listed,
            patterns,
            skip_docs=skip_docs,
            file_type=file_type,
            test_mode=test_mode,
            flag_excludes=flag_excludes,
            source_root=source_root,
            source_main=source_main,
            already_scanned=scanned_here,
        )
    else:
        swept = sweep_module.across_repos(
            listed,
            patterns,
            skip_docs=skip_docs,
            file_type=file_type,
            test_mode=test_mode,
            flag_excludes=flag_excludes,
            source_root=source_root,
            filenames=filenames,
            already_scanned=scanned_here,
            source_main=source_main,
        )
    return swept


def config_or_exit(start: Path) -> Config:
    try:
        return load_config(start)
    except ConfigError as error:
        print_plain(f'refcheck: {error}', file=sys.stderr)
        raise typer.Exit(2) from error


def main_checkout_of(repo_root: Path) -> Path:
    try:
        return repository.main_checkout(repo_root)
    except repository.UnknownMainCheckout as error:
        print_plain(
            f'refcheck: git could not say which repository {repo_root} belongs to, so no other repo can be checked against it.\n{error}',
            file=sys.stderr,
        )
        raise typer.Exit(2) from error


if __name__ == '__main__':
    app()
