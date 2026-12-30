"""Core reference checking logic."""

import os
import re
from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from functools import cache
from itertools import groupby
from pathlib import Path
from pathlib import PurePosixPath

from . import repository
from .config import Config
from .github_urls import GitHubFileUrls
from .github_urls import own_repo
from .names import LineKind
from .names import NameShapes
from .output import CheckType
from .output import Issue
from .output import SetAside
from .output import Unreadable
from .output import Warning
from .rules import Rules
from .rules import load_rules
from .scan_scope import ScanScope
from .suggestions import FileSuggestions


@dataclass(frozen=True)
class Verdict:
    """What one pattern hit came to: a finding, a set-aside, or neither.

    The two are independent. A finding carries a message; a set-aside carries
    the pairs saying what the hit resolved to, which the run prints so the drop
    is visible. Neither is the cross-repo case, where a hit naming nothing in
    another repo is not a judgment about a reference at all.
    """

    message: str | None = None
    set_aside: list[tuple[str, Path]] = field(default_factory=list)


@dataclass(frozen=True)
class MovedIn:
    """The repo a sweep's paths moved in, as other repos name it and as the change holds it.

    `home` is the main checkout, the one every other repo's paths spell, and
    `name` is what the report credits. `checkout` holds the change. The two
    differ for a linked worktree, whose main checkout still holds what the
    change moved, so a path inside `home` is asked of `checkout` instead.
    Both are physical.
    """

    name: str
    home: Path
    checkout: Path


@dataclass(frozen=True)
class ListedRepos:
    """Every repo a registry lists, as the checks that reach into another repo read it.

    `homes` answers which repo holds a resolved path and `paths` where a named
    repo sits. Neither is the other's inverse: a registry may declare one repo
    at a symlink and another at the directory it points to, so the physical key
    is not a name and the name is not a physical key. `file_urls` reads a
    GitHub URL as the listed repo and path it names. `moved_in` is the repo the
    paths moved in, and `source_is_listed` whether the registry lists it.
    """

    homes: dict[Path, str]
    paths: dict[str, Path]
    file_urls: GitHubFileUrls
    moved_in: MovedIn | None = None
    source_is_listed: bool = True


def any_of(literals: Iterable[str]) -> re.Pattern[str]:
    """One pattern whose search finds any of these strings, built as a trie of their characters.

    `re` tries a flat alternation branch by branch at every position, so a line
    costs as much as the list is long when the strings share no prefix, as the
    paths a sweep carries from all over a repo often do. As a trie, each step
    offers only the characters that can come next.
    """
    trie: dict[str, dict] = {}
    for literal in literals:
        node = trie
        for char in literal:
            node = node.setdefault(char, {})
        node[''] = {}
    return re.compile(_trie_source(trie))


def _trie_source(node: dict[str, dict]) -> str:
    branches = [re.escape(char) + _trie_source(child) for char, child in node.items() if char]
    if not branches:
        return ''
    ends_here = '' in node
    if len(branches) == 1 and not ends_here:
        return branches[0]
    return '(?:' + '|'.join(branches) + ')' + ('?' if ends_here else '')


@cache
def _compiled_shapes(shapes_of: Callable[[str], NameShapes], name: str) -> NameShapes:
    """A name's shapes, compiled once for the whole process.

    A sweep builds a checker for each listed repo, and each one asks the same
    names. A name compiles several patterns, and past a few hundred names they
    outgrow `re`'s own cache, so each repo would compile every one again.
    """
    return shapes_of(name)


def _first_word(name: str) -> str:
    """The name's first word, which every shape of the name holds."""
    words = name.split()
    return words[0] if words else name


def lines_in_blocks_matching(wanted: re.Pattern[str], lines: Sequence[str]) -> set[int]:
    """The index of every line whose block holds a match.

    A block runs between blank lines: a paragraph, a list or a record.
    """
    found: set[int] = set()
    for has_text, block in groupby(enumerate(lines), key=lambda numbered: bool(numbered[1].strip())):
        numbered_lines = list(block)
        if has_text and any(wanted.search(line) for _, line in numbered_lines):
            found.update(index for index, _ in numbered_lines)
    return found


class ReferenceChecker:
    """Validates file references across a codebase."""

    # A command handed to one of these runs on another host or inside a
    # container, so its paths describe a filesystem this process cannot see.
    # Same reasoning as DYNAMIC_PATH_PATTERNS: not a broken reference, just not
    # ours to resolve.
    REMOTE_EXECUTION_PATTERNS = [
        r'\bpct\s+exec\b',
        r'\blxc\s+exec\b',
        r'\bdocker\s+exec\b',
        r'\bkubectl\s+exec\b',
        r'\bssh\s+\S+',
        r'\bsu\s+-\s*\S*\s+-c\b',
    ]
    RUNS_ON_ANOTHER_HOST = re.compile('|'.join(f'(?:{pattern})' for pattern in REMOTE_EXECUTION_PATTERNS))

    DYNAMIC_PATH_PATTERNS = [
        r'^\$',
        r'^/tmp/',
        r'^/root/',
        r'^/home/',
        r'^/Users/',
        # Same class as the home directories above: machine state, not repo
        # content. Whether /etc/os-release resolves says which OS is running the
        # check, so a Mac reports every `. /etc/os-release` that a script runs
        # behind a Linux guard.
        r'^/etc/',
        # Where a deploy puts software and site data on a server. A script the
        # repo ships to /opt/app/scripts/ sources its siblings by that path, and
        # this machine never has it.
        r'^/opt/',
        r'^/srv/',
        r'/nvm\.sh$',
        r'^/lib/lib\.sh',
    ]

    # A line whose command emits text is showing an invocation, not making one.
    # Matched at the start of the line rather than anywhere in it, for the same
    # reason the source and script lookbehinds exist: `bash setup.sh && echo ok`
    # runs the script, and only the leading command says what the line is for.
    DOCUMENTING_COMMANDS = re.compile(r'^\s*(?:echo|printf)\b')

    # A fenced block opens on three or more backticks or tildes and may name the
    # language it holds. Only the first word of that info string is the
    # language, because ```bash file=scripts/deploy.sh carries an attribute
    # after it.
    FENCE_DELIMITER = re.compile(r'^\s*(`{3,}|~{3,})\s*(\S*)')

    # The info strings that mean a block holds shell. `console` and
    # `shellsession` are the two spellings markdown uses for a transcript, and
    # a transcript is exactly where a documented invocation lives.
    SHELL_FENCE_LANGUAGES = frozenset(
        {
            'bash',
            'sh',
            'shell',
            'shellsession',
            'shell-session',
            'console',
            'zsh',
            'ksh',
        }
    )

    # An argument ends on a path character so prose punctuation stays out of the
    # filename: `source lib/setup.sh, then run it` has to yield lib/setup.sh and
    # not lib/setup.sh,. check_script_references gets that for free by anchoring
    # on the `.sh` suffix, which a sourced file need not carry.
    SOURCE_ARGUMENT = r'(?:["\']([^"\']+)["\']|([^\s"\'`;&|()<>]*[\w/}~]))'

    # Where a `.` can be the source builtin rather than a full stop: opening a
    # line, following a separator, or following a keyword that opens a command.
    # Accepting a preceding space instead would read `find . lib/` as sourcing
    # lib/, and English never puts a space before a full stop.
    COMMAND_POSITION = r'(?:^|[;&|({]|\b(?:then|else|do)\b)'

    # Both ways a shell reads a file into itself. The `source` lookbehind keeps
    # the tail of a longer word out: `resource "aws_lambda_function"` in a
    # Terraform block reported a missing file named after the resource, and
    # newsboat's `urls-source "freshrss"` did the same.
    SOURCE_COMMAND = re.compile(rf'(?<![\w-])source\s+{SOURCE_ARGUMENT}|{COMMAND_POSITION}\s*\.\s+{SOURCE_ARGUMENT}')

    # Quotes already say the token is an argument; a bare word may just be the
    # next word of a sentence, so it has to look like a path before it is
    # resolved. "the source of truth" and "we do . nothing" both die here.
    PATH_SHAPED_ARGUMENT = re.compile(r'/|\.(?:sh|bash|zsh)$')

    # A doc that explains how to add an installer writes
    # `install/common/github-releases/toolname.sh`, and the file is never meant
    # to exist. Reporting a stand-in is the kind of noise that teaches a reader
    # to skim past the real findings underneath it, so these are matched on the
    # basename only — a genuine path under a templated directory still resolves
    # and still gets reported when it goes stale.
    PLACEHOLDER_BRACES = re.compile(r'[{<][^}>]*[}>]')

    PLACEHOLDER_STEMS = {
        'tool',
        'toolname',
        'tool-name',
        'script',
        'scriptname',
        'script-name',
        'installer-script',
        'filename',
        'example',
        'placeholder',
        'foo',
        'bar',
        'baz',
    }

    PLACEHOLDER_PREFIXES = ('my-', 'my_', 'your-', 'your_', 'example-', 'example_')

    def __init__(
        self,
        root_dir: Path | None = None,
        search_path: Path | None = None,
        skip_docs: bool = False,
        file_type: str | None = None,
        warn_fragile: bool = True,
        strict: bool = False,
        test_mode: bool = False,
        config: Config | None = None,
    ):
        self.root_dir = root_dir or Path.cwd()

        # The same root with its symlinks walked out, for comparing against
        # other repos' homes. root_dir itself stays as given, because every
        # file this walk yields is built from it and relative_to would stop
        # matching. Only the cross-repo containment check uses this one.
        self.physical_root = Path(os.path.realpath(self.root_dir))

        self.search_path = search_path or self.root_dir
        self.skip_docs = skip_docs
        self.file_type = file_type
        self.warn_fragile = warn_fragile
        self.strict = strict
        self.test_mode = test_mode
        self.config = config or Config()
        self.issues: list[Issue] = []
        self.warnings: list[Warning] = []
        self.unreadable: list[Unreadable] = []
        self.set_aside: list[SetAside] = []
        # Every file a check set out to read. A run that read none passes over
        # nothing, so the command needs the count to tell that from a clean run.
        self.files_scanned: set[Path] = set()
        self._found_files: dict[str | None, list[Path]] = {}
        self._lines: dict[Path, list[str] | None] = {}
        self._existing: dict[Path, bool] = {}
        self._similar: dict[tuple[str, str], list[str]] = {}
        self._repo_roots: dict[Path, Path] = {}
        self._assignments: dict[Path, dict[str, str]] = {}
        self._beside_the_name: tuple[Sequence[str], str, set[int]] | None = None
        self._own_file_urls: GitHubFileUrls | None = None
        self._rules: Rules | None = None
        self._rules_path: Path | None = None
        self.rules_unreadable: str | None = None
        self._borrowed: dict[str, str] | None = None

        self.scope = ScanScope.for_tree(self.root_dir, self.config.exclude, test_mode=test_mode)
        reads_whole_tree = self.search_path == self.root_dir and self.file_type is None
        self._suggestions = FileSuggestions(self.scope, self._scanned_tree if reads_whole_tree else None)

    def _scanned_tree(self) -> list[Path]:
        """The files the walk found, repo-relative, for a run whose walk covers the whole tree."""
        return [file_path.relative_to(self.root_dir) for file_path in self.find_files()]

    def is_dynamic_path(self, path: str) -> bool:
        """Check if path is dynamic/runtime-generated."""
        return any(re.search(pattern, path) for pattern in self.DYNAMIC_PATH_PATTERNS)

    def sourced_argument(self, line: str) -> str | None:
        """The file a `source` or `.` on this line reads into the shell, where its argument names one.

        A quoted argument is taken as written. A bare one has to look like a
        path, because prose and an echoed sentence put words after "source" too.

        Asked of every shell and markdown line, so a line holding neither
        command is turned away by substring tests, which cost far less than the
        search.
        """
        if 'source' not in line and '. ' not in line and '.\t' not in line:
            return None
        match = self.SOURCE_COMMAND.search(line)
        if match is None:
            return None
        quoted = match.group(1) or match.group(3)
        if quoted:
            return quoted
        bare = match.group(2) or match.group(4)
        if bare and self.PATH_SHAPED_ARGUMENT.search(bare):
            return bare
        return None

    def runs_on_another_host(self, line: str) -> bool:
        """Check if the line hands its command to a remote or container executor."""
        return self.RUNS_ON_ANOTHER_HOST.search(line) is not None

    def documents_rather_than_runs(self, line: str, file_path: Path) -> bool:
        """Whether this occurrence is showing a command rather than issuing one.

        Markdown is documentation throughout. A shell script is documentation in
        the two places it explains itself: a `#` comment, and a usage string it
        echoes. A header block writing `bash install.sh` as an illustration, and
        a usage function echoing the same line back, produced seven reported
        misses from one file — none of them a reference to anything.

        For a broken reference this chooses which guards apply, never whether
        the line is read. A comment naming a gone path under a directory the
        repo has is still reported. Only the working-directory warning skips
        documentation outright, since nothing documented runs from a directory.
        """
        return self.is_markdown(file_path) or line.lstrip().startswith('#') or bool(self.DOCUMENTING_COMMANDS.match(line))

    def fence_reads_as_shell(self, info: str) -> bool:
        """Whether a fence's info string says the block holds shell.

        An empty info string is shell here. An untagged block is very commonly
        shell, and prose is where a stale reference survives longest, so an
        explicit tag naming another language is the only thing that puts a block
        out of scope.
        """
        language = info.strip('{}.').lower()
        return not language or language in self.SHELL_FENCE_LANGUAGES

    def lines_a_shell_could_run(self, file_path: Path, lines: list[str]) -> Iterator[tuple[int, str]]:
        """The numbered lines of a file, less the fenced blocks holding another language.

        Markdown quotes other languages constantly, and a tool's own output is
        the case that bites hardest. A ```yaml block showing a sample report
        prints `bash tests/helpers.sh` as a finding; `tests/` is a directory the
        repo really has, so the leading-directory guard passes it through and
        refcheck reports itself. Nothing downstream can tell that line from an
        invocation, because by the time it arrives it is identical to one.

        The fence markers never come back either. ```bash file=scripts/deploy.sh
        opens a block rather than running anything, and its attributes parse as
        an invocation of a file named `file=scripts/deploy.sh`.

        Fences are a markdown construct, so every line of any other file is
        yielded as it is read.
        """
        if not self.is_markdown(file_path):
            yield from enumerate(lines, 1)
            return

        for line_num, line, kind in self.classified_lines(file_path, lines):
            if kind is not LineKind.ANOTHER_LANGUAGE:
                yield line_num, line

    # Markdown is read for fences, frontmatter and documented commands, and --skip-docs leaves it out.
    MARKDOWN_SUFFIXES = frozenset({'.md'})

    # Files holding sentences rather than commands or code.
    PROSE_SUFFIXES = MARKDOWN_SUFFIXES | {'.txt', '.rst', '.adoc', '.org', '.html', '.htm', '.tex'}

    @classmethod
    def is_markdown(cls, file_path: Path) -> bool:
        return file_path.suffix in cls.MARKDOWN_SUFFIXES

    SHELL_SUFFIXES = frozenset({'.sh', '.bash', '.zsh', '.ksh'})

    # A shebang naming a shell, through env or directly.
    SHELL_SHEBANG = re.compile(r'^#!\s*\S*?(?:/env\s+)?(?:\S*/)?(?:ba|z|k|da)?sh\b')

    def kind_of_file(self, file_path: Path, first_line: str) -> LineKind:
        """What kind of text a whole file holds, outside markdown's fences.

        Shell is what the file declares, by its suffix or its shebang, and never
        the fallback. Defaulting to shell reads a Python docstring opening on a
        word as a command, and the same YAML is then shell in a file and another
        language inside a fence tagged yaml.
        """
        if file_path.suffix in self.PROSE_SUFFIXES:
            return LineKind.PROSE
        if file_path.suffix in self.SHELL_SUFFIXES:
            return LineKind.SHELL
        if not file_path.suffix and self.SHELL_SHEBANG.match(first_line):
            return LineKind.SHELL
        return LineKind.ANOTHER_LANGUAGE

    @staticmethod
    def frontmatter_end(lines: list[str]) -> int:
        """The line number closing a markdown file's frontmatter, or 0 where it opens none."""
        if lines and lines[0].rstrip() == '---':
            for line_num, line in enumerate(lines[1:], 2):
                if line.rstrip() == '---':
                    return line_num
        return 0

    def classified_lines(self, file_path: Path, lines: list[str]) -> Iterator[tuple[int, str, LineKind]]:
        """Every numbered line of a file, with what kind of text it is.

        The one fence parser, so the two questions asked of a markdown line —
        could a shell run it, and is it a sentence — cannot disagree about where
        a block opens or closes. Fence markers are not yielded at all.
        """
        if not self.is_markdown(file_path):
            kind = self.kind_of_file(file_path, lines[0] if lines else '')
            for line_num, line in enumerate(lines, 1):
                yield line_num, line, kind
            return

        frontmatter_end = self.frontmatter_end(lines)
        fence = ''
        holds_shell = False

        for line_num, line in enumerate(lines, 1):
            if line_num <= frontmatter_end:
                yield line_num, line, LineKind.FRONTMATTER
                continue

            if fence:
                # A closing run is the same character as the opener and at least
                # as long, which is what lets a ``` block sit inside a ````
                # block without ending it.
                closer = line.strip()
                if len(closer) >= len(fence) and set(closer) == {fence[0]}:
                    fence = ''
                else:
                    yield line_num, line, LineKind.SHELL if holds_shell else LineKind.ANOTHER_LANGUAGE
                continue

            opener = self.FENCE_DELIMITER.match(line)
            if opener:
                fence = opener.group(1)
                holds_shell = self.fence_reads_as_shell(opener.group(2))
                continue

            yield line_num, line, LineKind.PROSE

    def anchor(self, path: str) -> Path:
        """Where a referenced path actually lives, absolute.

        Three anchors, not two. An absolute path is itself and a bare one hangs
        off the repo — but a `~/` path hangs off the *home directory*. Joined to
        the repo root it would produce `<repo>/~/…`, which cannot exist for any
        input, so every tilde reference would read as missing.

        Measured on a repo whose only three errors were these: one test script
        sourced three deployed shell libraries by their `~/.local/shell/` paths,
        and all three were reported on every run while resolving fine. That is
        the whole of a tool's value spent on noise — a checker is worth its
        false-positive rate, and three standing errors out of three is what
        teaches a reader to stop reading the output.

        A `~/` reference is the *deployed* spelling, which is the one a script
        that runs outside the repo has to use. It is not a variant of a repo-
        relative path and cannot be rewritten into one.
        """
        if path.startswith('~'):
            return Path(path).expanduser()
        if path.startswith('/'):
            return Path(path)
        return self.root_dir / path

    def resolves(self, path: str) -> bool:
        """Whether a referenced path is there, as a deployed path or a tracked one.

        A `~/` path is also satisfied by the repo carrying the file it deploys:
        any file whose trailing path segments are the home-relative path, as
        `configs/common/.local/shell/logging.sh` is for
        `~/.local/shell/logging.sh`. Without this the answer is a property of
        the machine. A CI runner's home holds nothing the repo deploys, so every
        such reference fails there and passes on a desk that ran the install.

        A file sharing only the basename does not count. `lib/logging.sh` is a
        different file from the one a script sources out of `~/.local/shell/`.
        """
        if self.anchor(path).exists():
            return True
        if not path.startswith('~/'):
            return False
        deployed = Path(path[2:])
        same_name = self._suggestions.files_named().get(deployed.name, [])
        return any(tracked.parts[-len(deployed.parts) :] == deployed.parts for tracked in same_name)

    def describes_another_tree(self, path: str) -> bool:
        """Check if a documented path belongs to some project other than this one.

        Documentation quotes other people's trees constantly — a guide to a test
        framework writes `./test/mylib_test.sh`, one explaining `set -e` writes
        `source child.sh`. Neither is a claim about this repo, and reporting
        them buries the references that are.

        The discriminator is the leading directory. A stale reference to our own
        code still names a directory we have, which is what makes the rename
        case work: `tests/install/utils/verify.sh` is reported because `tests/`
        exists, even though `utils/` has since become `verification/`. A bare
        filename anchors to nothing and is always illustrative.

        Callers gate this on documents_rather_than_runs: in code the same bare
        filename is a real invocation that has to resolve.
        """
        # A variable naming the repo root is already resolved to an absolute
        # path by this point. Judge it on the part below the root, not on the
        # leading slash.
        candidate = path
        if path.startswith('/'):
            try:
                candidate = str(Path(path).relative_to(self.root_dir))
            except ValueError:
                return True

        # `parts` leaves a `./` out, so `./tests/gone.sh` is judged by `tests`.
        segments = PurePosixPath(candidate).parts
        if not segments or segments[0] in ('..', '~'):
            return True

        return not (self.root_dir / segments[0]).is_dir()

    def names_a_placeholder(self, path: str) -> bool:
        """Check if a documented reference is a stand-in, not a path meant to exist.

        Documentation only, which callers gate on. `bash script.sh` as a line of
        code is a real invocation and has to resolve; the identical line in a
        README, or in the comment above the function, is a stand-in for whatever
        the reader is writing. Applying the stem list to code would stop
        reporting genuine misses in any repo that happened to ship a `tool.sh`.
        """
        basename = path.rsplit('/', 1)[-1]
        if self.PLACEHOLDER_BRACES.search(basename):
            return True
        stem = basename.rsplit('.', 1)[0].lower()
        return stem in self.PLACEHOLDER_STEMS or stem.startswith(self.PLACEHOLDER_PREFIXES)

    def load_rules(self) -> Rules:
        """The learned rules for this tree, read once. Where the file could not be read, `rules_unreadable` says why."""
        if self._rules is not None:
            return self._rules
        loaded = load_rules(self.root_dir)
        self._rules, self._rules_path, self.rules_unreadable = loaded.rules, loaded.path, loaded.unreadable
        return self._rules

    def find_similar_files(self, missing_path: str, referring_file: Path) -> list[str]:
        """Find files that might be renamed versions of missing_path, other than the file citing it.

        Answered once per path and citing file, since the rules and the tree
        are fixed for the run. The fuzzy match behind it is answered once per
        name, so one missing library cited from many scripts pays for it once.
        """
        key = (missing_path, str(referring_file))
        if key not in self._similar:
            self._similar[key] = self._suggestions.find_similar_files(missing_path, self.load_rules(), str(referring_file))
        return list(self._similar[key])

    def reference_check_files(self) -> list[Path]:
        """Files whose source/script references get validated.

        Markdown is in because a usage example naming a library is exactly the
        drift this tool exists to catch. Five copies of a documented
        `source "$SOME_DIR/lib/error-handling.sh"` can point at a path no code
        has used in months, and a scan of shell files alone calls that tree
        clean. A false clean is worse than a false positive, because it
        certifies the rot.

        Shell is what `kind_of_file` reads as shell, so a script installed as a
        command, with no suffix and a shell shebang, is checked like a `.sh`
        file. A file with no suffix and any other first line is not read.

        One listing is filtered rather than one listing per suffix, so a
        single-file argument is read once and --skip-docs can exclude it.
        """
        reads_markdown = not self.skip_docs
        return [f for f in self.find_files() if (reads_markdown and self.is_markdown(f)) or self.declares_shell(f)]

    def declares_shell(self, file_path: Path) -> bool:
        """Whether the file is shell by its suffix, or by its shebang when it has no suffix.

        Only a file with no suffix is opened, because only there does the first
        line decide.
        """
        first_line = ''
        if not file_path.suffix:
            lines = self.lines_of(file_path)
            first_line = lines[0] if lines else ''
        return self.kind_of_file(file_path, first_line) is LineKind.SHELL

    def shell_files(self) -> list[Path]:
        """Every file the walk yields that `declares_shell` reads as shell."""
        return [f for f in self.find_files() if self.declares_shell(f)]

    def text_search_files(self) -> list[Path]:
        """Every file a pattern or a name is looked for in: the whole walk, less markdown under --skip-docs."""
        return [f for f in self.find_files() if not (self.skip_docs and self.is_markdown(f))]

    def scanning(self, files: list[Path]) -> list[Path]:
        """These files, counted in `files_scanned` before a check reads them."""
        self.files_scanned.update(files)
        return files

    def note_unreadable(self, path: Path, error: OSError) -> None:
        """Record a path the walk was handed and could not read.

        A file that will not open is a file nobody scanned, so a run that hides
        the refusal prints a tick about files it never saw. The one output this
        tool sells is a clean result that means something, which is exactly the
        claim a silent skip empties.

        Recorded once per path. A single run walks the tree four times — once
        for patterns, once for source and script statements, twice for the
        fragile-path warnings — so one refused directory arrives here four
        times and a bare append prints it as four findings.
        """
        entry = Unreadable(path=path, reason=error.strerror or str(error))
        if entry not in self.unreadable:
            self.unreadable.append(entry)

    def lines_of(self, file_path: Path, keep: bool = True) -> list[str] | None:
        """The file's lines, or None when it could not be read as text.

        Read once per checker. A shell file is opened for its shebang, its
        variable assignments, its `source` lines, its script calls and both
        fragile-path warnings, and each of those asks here. `keep=False` is for
        a scan that reads every text file once and nothing after it: it uses a
        copy already held but stores none, so a whole tree's text is never
        held at once.

        The one place a scanned file is read as text, so `encoding` and `errors`
        are decided once for every check that reads one. `ScanScope`'s binary
        sniff opens a file too, for its first block, and decodes nothing. Left to each call site
        they diverge, and `errors='ignore'` is the divergence that matters: it
        drops the bytes it cannot decode and hands the rest on as the line, so
        a directory name carrying an accent arrives with that letter missing and
        the existence test asks the kernel about a path nobody wrote. That
        contradicts the property the cross-repo check rests on — a token is
        tested as written, because that is what a program on that line would
        open.

        A refusal is recorded and a file that is not text is not. The bytes
        arrived in the second case, so no reference was missed, and naming
        every binary file is the noise that buries the real findings.

        A file deleted between the walk and the read is not recorded either.
        Nothing is left in it to miss, and a tree with live processes in it
        churns: a file that lasts only as long as its process would otherwise
        fail a run that missed nothing.
        """
        if file_path in self._lines:
            return self._lines[file_path]
        lines = self._read_lines(file_path)
        if keep:
            self._lines[file_path] = lines
        return lines

    def _read_lines(self, file_path: Path) -> list[str] | None:
        try:
            return file_path.read_text(encoding='utf-8').splitlines(keepends=True)
        except FileNotFoundError:
            return None
        except OSError as error:
            self.note_unreadable(file_path, error)
            return None
        except UnicodeDecodeError:
            return None

    def _descend(self, root: Path) -> Iterator[tuple[Path, Path]]:
        """Every file under root with its repo-relative path, skipping an excluded subtree without entering it.

        Walked rather than globbed because a glob has nowhere to report a
        directory it could not enter. `Path.glob` swallows the kernel's refusal
        and yields the entries it did reach, so an unreadable directory takes
        part of a repo out of the scan and the run still prints a tick.

        The exclusions are applied here, during the descent, rather than to the
        files that come out of it. Both answers depend on it: a directory the
        scan does not read is not a coverage shortfall, so an unreadable
        `node_modules` must not fail a run that never intended to open it.

        Each directory is judged once, as the walk reaches it, and its relative
        path is worked out once for all the files in it.

        A symlinked directory is not followed — descending one would report the
        same files twice and can loop. `Path.walk` lists it among the files,
        where `is_file` turns it away with sockets and broken links.
        """
        for directory, directory_names, file_names in root.walk(on_error=self._note_unlistable):
            rel_dir = directory.relative_to(self.root_dir)
            # Sorted, so directories that will not list are recorded in the same order on every run.
            directory_names[:] = sorted(name for name in directory_names if not self.scope.should_skip_directory(rel_dir / name))
            for name in file_names:
                file_path = directory / name
                if file_path.is_file():
                    yield file_path, rel_dir / name

    def _note_unlistable(self, error: OSError) -> None:
        """Record a directory the walk could not list.

        A directory deleted after it was queued holds nothing to miss, so it is
        skipped rather than recorded, the same as a file `lines_of` finds gone.
        """
        if not isinstance(error, FileNotFoundError):
            self.note_unreadable(Path(error.filename), error)

    def find_files(self, suffix: str | None = None) -> list[Path]:
        """Every file under the search path, minus the exclusions.

        Sorted so two runs over the same tree report in the same order. The tree
        is walked once per suffix, since several checks in one run ask for it.
        """
        if suffix not in self._found_files:
            self._found_files[suffix] = self._walk_files(suffix)
        return list(self._found_files[suffix])

    def _walk_files(self, suffix: str | None) -> list[Path]:
        files: list[Path] = []
        search_root = self.search_path
        try:
            rel_root = search_root.relative_to(self.root_dir)
        except ValueError:
            return files

        # Handle single file argument
        if search_root.is_file():
            if self.file_type and search_root.suffix != f'.{self.file_type}':
                return files
            if not self.scope.should_skip_file(rel_root):
                files.append(search_root)
            return files

        if self.scope.lies_in_an_excluded_directory(rel_root):
            return files

        for file_path, rel_path in self._descend(search_root):
            if self.scope.should_skip_walked_file(rel_path):
                continue

            if suffix and file_path.suffix != suffix:
                continue

            if self.file_type and file_path.suffix != f'.{self.file_type}':
                continue

            files.append(file_path)

        return sorted(files)

    # Characters that can sit inside a path token in prose, a Dockerfile or a
    # CI file. Backticks, quotes and sentence punctuation are deliberately out,
    # so a markdown `path/like/this` yields the path and not the fence.
    PATH_TOKEN_CHARS = re.compile(r'[\w./~${}-]')

    # A leading `$VAR/` or `${VAR}/`, which is the only part of a path token that
    # cannot be resolved from here. What follows it is an ordinary relative path.
    VARIABLE_ROOT = re.compile(r'^\$\{?\w+\}?/')

    def _path_tokens_around(self, pattern: str, line: str) -> Iterator[tuple[str, bool]]:
        """Each hit on this line, widened to the whole path token holding it.

        Yields the token and whether the pattern begins it. A hit that begins
        its own token has no path in front of it, and the two callers read that
        differently. In this repo it is a bare mention worth reporting where the
        token is the pattern whole, and a longer path to resolve where it is
        not. In another repo it reaches here only as a moved path that
        `_names_a_moved_path` accepts.

        `:` is not a path character, so widening stops right after a URL
        scheme's `//`. A URL's path is not a path on disk —
        `docs/claude-code` in docs.anthropic.com/en/docs/claude-code/hooks was
        reported as a moved path — so those hits are dropped rather than
        yielded. Characters such as `?`, `=`, `#`, `@` and `%` stop the
        widening before it reaches the scheme, so a hit after one of them in a
        URL is yielded as an ordinary path. A GitHub URL into a listed repo is
        read by `GitHubFileUrls` instead.
        """
        start = 0
        while (index := line.find(pattern, start)) != -1:
            start = index + len(pattern)

            left = index
            while left > 0 and self.PATH_TOKEN_CHARS.match(line[left - 1]):
                left -= 1
            right = index + len(pattern)
            while right < len(line) and self.PATH_TOKEN_CHARS.match(line[right]):
                right += 1

            if left > 0 and line[left - 1] == ':':
                continue

            # Trailing only. A leading dot is part of the path — stripping both
            # ends turns `../a.json` into the absolute `/a.json` and `.github`
            # into a `github` that is not there, so both resolve to nothing.
            yield line[left:right].rstrip('.'), left == index

    @staticmethod
    def _on_this_filesystem(token: str) -> Path | None:
        """A path token as somewhere on this machine, or None when it is not one.

        `~` and the environment are expanded, and anything left holding a `$`
        named a variable this process does not carry. Only an absolute result
        is a real location: a relative token belongs to whichever repo the line
        sits in, and that is resolved against a root instead.

        The path comes back as written. It is what a program reading that line
        will open, so it is what the existence test has to be asked about —
        rewriting it first answers about a different file.
        """
        expanded = os.path.expandvars(os.path.expanduser(token))
        if '$' in expanded or not expanded.startswith('/'):
            return None
        return Path(expanded)

    def _exists(self, path: Path) -> bool:
        """Whether the path is there, asked of the kernel once per checker.

        A pattern scan resolves the same token on every line that names it, and
        a run reads the tree rather than changing it, so one answer serves them all.
        """
        known = self._existing.get(path)
        if known is None:
            known = self._existing[path] = path.exists()
        return known

    def _resolved_hits(self, pattern: str, line: str, from_file: Path | None = None) -> list[tuple[str, Path]] | None:
        """Every hit on this line paired with the path it resolves to, or None.

        None means at least one hit sits inside a path that is not there, which
        is what makes the line stale. Otherwise the pairs come back so the
        caller can say what each hit resolved to and test that against what the
        path became — existence alone says a file of that name is on disk, not
        that this reference was repaired.

        `--pattern boards/arm` matched `config/boards/arm/...` after the
        directory moved under config/, reporting the file that had just been
        fixed. A substring match cannot tell a stale reference from a correct
        longer path that happens to end the same way, so resolve the whole
        token: if it is on disk it is not stale, and a genuinely moved path
        still fails to resolve and is still reported.

        A bare filename is resolved the same way, because a rename whose new
        name ends in the old one is the common case rather than the exotic one
        — `versions.json` to `pinned-versions.json` puts the pattern inside every
        site that was just repaired. A hit standing alone as its own token is
        still reported, so `--pattern oldname` finds `Run oldname`.

        `from_file` is the file the line came from, and a token is resolved
        against that file's directory as well as the root. A markdown link
        spells its target relative to itself, so `../pinned-versions.json` in a
        subdirectory resolves from there and nowhere else.

        A token naming somewhere absolute is tested against the filesystem
        rather than against a root. `~/.local/share/<repo>/pinned-versions.json`
        is a corrected reference and hangs off no root in this repo, so joining
        it to one reported the file that had just been fixed.

        A hit that begins its token is a bare mention only where the token is
        the pattern itself. A token running past it is a longer path and is
        resolved like any other. A config file turned into a template is
        deleted beside an added `config.toml.tmpl`, and the deleted path begins
        every reference to the template, so each one was reported as stale.
        """
        resolved: list[tuple[str, Path]] = []

        for token, begins_the_token in self._path_tokens_around(pattern, line):
            if not token or (begins_the_token and token == pattern):
                return None

            # Tried first and never on its own. An absolute token needs nothing
            # here — joining it to a root discards the root — but `~` and a set
            # variable are literal text until expanded, so joining those to a
            # root builds a path that cannot exist and reports the file that was
            # just repaired. Falling through on a miss keeps the root-relative
            # candidates below, which answer for a variable pointing elsewhere.
            target = self._on_this_filesystem(token)
            if target is not None and self._exists(target):
                resolved.append((token, target))
                continue

            bases = [self.root_dir]
            if from_file is not None:
                bases.append(from_file.parent)

            # A token rooted at a shell variable has no literal path to test, and
            # `$REPO_ROOT/cluster-hosts.json` is the corrected reference rather
            # than a stale one. The variable is dropped and the remainder is
            # resolved, so a live name is found and `$REPO_ROOT/hosts.json` still
            # resolves to nothing and is still reported. A token with no variable
            # is the same string both ways, so it is tried once.
            candidates = dict.fromkeys([token, self.VARIABLE_ROOT.sub('', token, count=1)])
            found = None
            for base in bases:
                for candidate in candidates:
                    if candidate and self._exists(base / candidate):
                        found = base / candidate
                        break
                if found is not None:
                    break

            if found is None:
                return None
            resolved.append((token, found))

        return resolved

    @staticmethod
    def _in_a_named_repo(token: str, repo_paths: dict[str, Path]) -> Path | None:
        """A `<repo-name>/path/inside/it` token as a location, or None.

        Prose reaches another repo by naming it, because a document does not
        know where that repo is checked out on the machine reading it. So a
        citation spells the repo and the path inside it, where code would spell
        an absolute or `~`-rooted path. The registry supplies the mapping, which
        is what turns the first segment into a directory.

        A token carrying no `/` is a bare name and stays None. A repo's name
        alone in a sentence names the repo rather than a file in it, and
        resolving it to the repo root would answer about a directory that
        always exists.
        """
        head, slash, tail = token.partition('/')
        if not slash or not tail:
            return None
        home = repo_paths.get(head)
        return home / tail if home else None

    def _is_this_repos_own(self, token: str, from_file: Path | None) -> bool:
        """True when the token is about a directory this repo holds itself.

        A registry name and an ordinary directory name collide constantly: a
        registry of any size carries a repo called `docs`, `assets` or `tools`,
        and so does half the trees it lists. So a repo holding its own `docs/`
        answers for everything under it, and only a token whose first segment
        names nothing here is handed to the repo that segment names.

        The question is about the first segment, not the whole token. Asking
        whether the whole path exists answers no for exactly the tokens worth
        reporting, because a missing file is the thing being looked for. A
        repo's own stale `docs/versions.json` would then be credited to an
        unrelated `docs` repo that never held it, and the owner name is the
        only part of the message telling a reader where to go.
        """
        head = token.partition('/')[0]
        if not head:
            return False
        bases = [self.root_dir]
        if from_file is not None:
            bases.append(from_file.parent)
        return any((base / head).is_dir() or (base / token).exists() for base in bases)

    def _reaches_a_gone_path_in(
        self,
        pattern: str,
        lines: Sequence[str],
        index: int,
        listed: ListedRepos,
        from_file: Path | None = None,
    ) -> str | None:
        """The repo a hit on this line names a missing file in, if it names one.

        A reference from one repo to another reaches it in these forms:

        - a location on this machine: an absolute path, `~`, or a variable
          holding one
        - `<repo-name>/path`, as prose names another repo's file
        - a GitHub URL on the repo's default branch, which `listed.file_urls` reads
        - the moved path itself, relative to its repo, as a manifest spells it
          beside a `repo:` key

        The first three resolve the reference, and report it only when the path
        it names is inside a repo the caller listed and is not there. That
        existence test is exact instead of textual. `_names_a_moved_path`
        judges the last.

        This is the whole defense against a basename sweeping every listed
        repo for `versions.json`. Every mention that is a filename literal, a
        fixture name or a sentence in prose fails the first half, and every
        corrected reference fails the second.

        The two halves ask about different forms of the same path, because they
        are answered by different authorities. Existence is the kernel's, so it
        gets the path as written — the one a program on that line would open.
        Containment is a string comparison, so it gets the path with its
        symlinks and `..` walked out. Handing either the other's form is a bug
        in whichever direction it is done: flattening before the existence test
        reports a file that is on disk, and comparing an unwalked path places a
        real file outside every repo that holds it.
        """
        moved_in = listed.moved_in
        for token, begins_the_token in self._path_tokens_around(pattern, lines[index]):
            if not token:
                continue
            if begins_the_token:
                if moved_in is not None and self._names_a_moved_path(pattern, token, lines, index, from_file, moved_in):
                    return moved_in.name
                continue

            target = self._on_this_filesystem(token)
            if target is None:
                if self._is_this_repos_own(token, from_file):
                    continue
                target = self._in_a_named_repo(token, listed.paths)
            if target is None:
                continue

            owner = self._gone_from(target, listed)
            if owner:
                return owner

        return self._github_url_gone_from(pattern, lines[index], listed)

    def _own_github_paths_gone(self, line: str) -> list[str]:
        """Each path a GitHub URL on this line names in this repo's own tree, where the tree lacks it.

        The resolver drops every hit inside a URL, and the sweep's URL reading
        never credits a path to the tree being scanned. A repo's docs link its
        own files this way all the same: 120 checkouts on one machine held 202
        such links, counted with `rg` on 2026-12-23.

        The repo's name on GitHub is read from `origin` on the first line that
        holds a GitHub URL, so a run that meets none starts no git process.
        """
        if 'github' not in line:
            return []
        if self._own_file_urls is None:
            top = repository.root(self.root_dir)
            self._own_file_urls = own_repo(top) if top else GitHubFileUrls({})
        return [named.path for named in self._own_file_urls.named_on(line) if not self._exists(named.home / named.path)]

    def _github_url_gone_from(self, pattern: str, line: str, listed: ListedRepos) -> str | None:
        """The listed repo a GitHub URL holding the hit names a missing file in, if one does."""
        for named in listed.file_urls.named_on(line):
            if pattern in named.path:
                owner = self._gone_from(named.home / named.path, listed)
                if owner:
                    return owner
        return None

    def _gone_from(self, target: Path, listed: ListedRepos) -> str | None:
        """The listed repo holding this path, where the path is not there."""
        physical = Path(os.path.realpath(target))
        home = self._home_holding(physical, listed.homes)
        if home is None:
            return None

        # The change's own checkout says what is gone from the repo it
        # moved in, since the main checkout others name may predate it.
        moved_in = listed.moved_in
        if moved_in is not None and home == moved_in.home:
            still_there = (moved_in.checkout / physical.relative_to(home)).exists()
        else:
            still_there = target.exists()
        return None if still_there else listed.homes[home]

    def _home_holding(self, physical: Path, repo_homes: dict[Path, str]) -> Path | None:
        """The listed repo holding a physical path, never the one being scanned.

        Longest match wins, so a repo checked out inside another is credited to
        the inner one rather than to whatever encloses it.
        """
        for home in sorted(repo_homes, key=lambda home: len(home.parts), reverse=True):
            if home != self.physical_root and physical.is_relative_to(home):
                return home
        return None

    def _names_a_moved_path(
        self, pattern: str, token: str, lines: Sequence[str], index: int, from_file: Path | None, moved_in: MovedIn
    ) -> bool:
        """True when a token spells the moved path relative to the repo it moved in.

        A manifest names another repo's file the way that repo names it, with
        the repo beside it in a key of its own: `repo: projects` above
        `- db/schema.sql`. Nothing on the line resolves, so the location test
        above cannot read it. Across 400 moved paths, 4 were cited this way in
        another repo, and 3 of the 4 were stale references.

        Four things make the token that citation. It is the moved path whole,
        or a path under a moved directory, with at least two segments, since
        `db/` alone is as generic as a bare filename. The repo holding it has
        no directory of its first segment, so it is not that repo's own path.
        The change's checkout does not hold it. And the block around it, up to
        the nearest blank lines, names the repo. Without that name, a list of
        other tools' sources was credited with gdu's `tui/keys.go` when a repo
        moved its own `tui/keys.go`.

        The repo the change is in is never asked, because the local run
        reported its own lines.
        """
        if len(PurePosixPath(pattern).parts) < 2:
            return False
        if token != pattern and not (pattern.endswith('/') and token.startswith(pattern)):
            return False
        if self.physical_root in (moved_in.home, moved_in.checkout):
            return False
        if self._is_this_repos_own(token, from_file):
            return False
        if (moved_in.checkout / token).exists():
            return False
        return index in self._lines_beside_the_repos_name(lines, moved_in.name)

    def _lines_beside_the_repos_name(self, lines: Sequence[str], repo_name: str) -> set[int]:
        """The index of every line in a block naming the repo, worked out once for the file being scanned.

        A generated listing can be one block holding a hit on every line, so
        reading the block again for each hit costs the square of its length.
        Only the file in hand is remembered, known by the list its lines sit in.
        """
        if self._beside_the_name is None or self._beside_the_name[0] is not lines or self._beside_the_name[1] != repo_name:
            names_the_repo = re.compile(rf'(?<![\w.-]){re.escape(repo_name)}(?![\w-])')
            self._beside_the_name = (lines, repo_name, lines_in_blocks_matching(names_the_repo, lines))
        return self._beside_the_name[2]

    def check_pattern(self, pattern: str, description: str | None = None):
        """Check for old path pattern references."""
        self.check_patterns({pattern: description or f'Old pattern: {pattern}'})

    def check_patterns(
        self,
        patterns: dict[str, str],
        replacements: dict[str, str] | None = None,
        listed: ListedRepos | None = None,
        bare_names: Collection[str] = (),
    ):
        """Check for several old paths in one walk of the tree.

        A commit that moves a directory stages a rename per file in it, and
        --moves turns each into a pattern. One walk serves them all, and a line
        is first tested against every pattern at once, so only a line naming a
        moved path is asked about each one. The large refactor is exactly the
        one worth checking.

        `replacements` maps a pattern to the path it became, which git records
        for a rename and a typed-in --pattern cannot supply. It decides only
        whether a dropped hit is worth naming, never whether the hit is
        reported: a token spelling the new path is a repair this run can prove,
        so listing it would be noise on every rename. Everything else the
        resolver drops is a guess about what a file being on disk means, and a
        guess the caller never sees is the one that reads as a clean sweep.

        `listed` is the registry a `--registry` run names. With it, a GitHub
        URL into a listed repo is asked as the move sweep asks one, because the
        resolver drops every hit inside a URL. A GitHub URL into this repo is
        asked with or without it, through `_own_github_paths_gone`.

        `bare_names` are patterns asked only of a GitHub URL into this repo,
        and only as its whole path. A filename with no directory is too
        generic to be evidence anywhere else here, but a URL spells the path
        whole, so `blob/main/sources.yaml` names the root file and nothing else.
        """
        replacements = replacements or {}

        def stale(pattern: str, lines: Sequence[str], index: int, from_file: Path) -> Verdict:
            line = lines[index]
            if pattern in bare_names:
                return Verdict(message=f'Found: {pattern}' if pattern in self._own_github_paths_gone(line) else None)
            hits = self._resolved_hits(pattern, line, from_file)
            if hits is None or any(pattern in path for path in self._own_github_paths_gone(line)):
                return Verdict(message=f'Found: {pattern}')
            if listed is not None and (owner := self._github_url_gone_from(pattern, line, listed)):
                return Verdict(message=f'Gone from {owner}: {pattern}')

            replacement = replacements.get(pattern)
            if replacement and all(self._names_the_new_path(pattern, token, replacement) for token, _ in hits):
                return Verdict()

            return Verdict(set_aside=hits)

        self.set_aside.extend(self._scan_for_patterns(patterns, stale))

    def credit_moves(self, moved: dict[str, str]) -> None:
        """Give a broken source or bash reference to a moved path what git says it became.

        `moved` maps each old path to its description, `now <new>` or `deleted
        in this change`. The pattern scan finds the same line as an old path,
        and the reference row says more: the line fails when it runs. So the
        reference takes the move's answer and the old-path row on its line goes.
        """
        by_target = {self._anchored(old): (old, description) for old, description in moved.items()}
        credited: set[tuple[Path, int, str]] = set()
        for issue in self.issues:
            if not issue.check_type.is_broken_reference or not issue.target:
                continue
            move = by_target.get(self._anchored(issue.target))
            if move:
                old, issue.suggestion = move
                credited.add((issue.file, issue.line_num, old))
        self.issues = [
            issue
            for issue in self.issues
            if not (issue.check_type is CheckType.PATTERN and (issue.file, issue.line_num, issue.target) in credited)
        ]

    def _anchored(self, path: str) -> Path:
        return Path(os.path.normpath(self.anchor(path)))

    def check_filenames(self, filenames: dict[str, str]) -> None:
        """Report every line citing an old filename, as `check_names` does a tool.

        A path the path check resolves is its to judge, and so is a URL, so
        both are blanked before the shapes run. What is left is a filename
        alone or behind a directory nothing here can resolve: `$d/ci.yml`. A
        line the path check already reported is not reported again.
        """
        reported = {(issue.file, issue.line_num) for issue in self.issues}
        before = len(self.issues)
        self.check_names(filenames, shapes_of=NameShapes.of_filename, unjudged=self._without_resolvable_paths)
        self.issues[before:] = [issue for issue in self.issues[before:] if (issue.file, issue.line_num) not in reported]

    PATH_TOKEN = re.compile(r'[\w./~${}-]+')

    @classmethod
    def _without_resolvable_paths(cls, line: str) -> str:
        """The line with every resolvable path blanked to spaces.

        A URL is among them: `:` ends a token, so what follows `https:` is a
        `//` path, and that reads as absolute.
        """

        def blank(token: re.Match) -> str:
            text = token.group()
            owned = '/' in text and cls._on_this_filesystem(text.rstrip('.')) is not None
            return ' ' * len(text) if owned else text

        return cls.PATH_TOKEN.sub(blank, line)

    def check_names(
        self,
        names: dict[str, str],
        shapes_of: Callable[[str], NameShapes] = NameShapes.of,
        unjudged: Callable[[str], str] = str,
    ) -> None:
        """Report every line holding an old name in a shape that refers to the thing.

        A name is not a path, so nothing resolves and nothing is set aside: the
        shape is the whole judgment, and `NameShapes` carries why each one counts.
        The rule is the same in this repo and in any other, because a renamed
        tool is stale wherever it is still named.
        """
        if not names:
            return

        # One search says whether a line holds any name's first word, which
        # every shape of that name needs, so a line holding none costs about the
        # same however many names there are. A line it matches is asked of each
        # name, because one name can sit inside another and a search reports
        # only one. A name's shapes are compiled only once a line holds it.
        first_words = {name: _first_word(name) for name in names}
        holds_any = any_of(first_words.values())

        for file_path in self.scanning(self.text_search_files()):
            lines = self.lines_of(file_path, keep=False)
            if lines is None:
                continue

            try:
                rel_path = file_path.relative_to(self.root_dir)
            except ValueError:
                continue

            for line_num, line, kind in self.classified_lines(file_path, lines):
                if holds_any.search(line) is None:
                    continue
                present = []
                for name, description in names.items():
                    if first_words[name] not in line:
                        continue
                    shape = _compiled_shapes(shapes_of, name)
                    if shape.could_be_on(line):
                        present.append((shape, name, description))
                if not present:
                    continue
                asked = unjudged(line)
                for shape, name, description in present:
                    if shape.names_it(asked, kind):
                        self.issues.append(
                            Issue(
                                file=rel_path,
                                line_num=line_num,
                                check_type=CheckType.NAME,
                                message=f'Found: {self._evidence(line)}',
                                suggestion=description or None,
                                target=name,
                            )
                        )

    EVIDENCE_WIDTH = 100

    @classmethod
    def _evidence(cls, line: str) -> str:
        """The line a name was found on, as the reader needs it to judge the hit."""
        text = line.strip()
        return text if len(text) <= cls.EVIDENCE_WIDTH else f'{text[: cls.EVIDENCE_WIDTH - 1]}…'

    def check_patterns_across_repos(self, patterns: dict[str, str], listed: ListedRepos):
        """Check this tree for paths that moved in one of the other repos.

        The renaming repo cannot see its consumers. Run with this repo as the
        root and the moved paths as patterns, and the consumer side of a rename
        is answerable — the file that names the old path is right here, and the
        old path is gone from the repo that holds it.

        The reporting rule is tighter than check_patterns, and it has to be. In
        the repo that did the moving, any surviving mention of the old name is
        suspect, because its own files are the ones that moved. In another repo
        the same string is usually that repo's own business, so only a path
        reaching into a listed repo counts. git wrote these patterns, bare
        filenames among them, so nobody chose them narrow enough to report
        every mention. A pattern typed by hand goes to `check_patterns`
        instead, in every repo.
        """

        def stale(pattern: str, lines: Sequence[str], index: int, from_file: Path) -> Verdict:
            owner = self._reaches_a_gone_path_in(pattern, lines, index, listed, from_file)
            return Verdict(message=f'Gone from {owner}: {pattern}' if owner else None)

        self._scan_for_patterns(patterns, stale)

    def _scan_for_patterns(self, patterns: dict[str, str], stale: Callable[[str, Sequence[str], int, Path], Verdict]) -> list[SetAside]:
        """One walk of the tree, asking `stale` of every hit it finds.

        Findings go straight onto self.issues, because every caller reports
        them. Set-aside hits are handed back instead, so the one caller that
        produces them is the one that stores them — a shared field would take
        rows from a caller whose report has nowhere to print them.
        """
        if not patterns:
            return []

        set_aside: list[SetAside] = []

        # One search says whether a line holds any pattern, so a line holding
        # none costs about the same however many paths moved. A line it matches
        # is asked of each pattern, because one moved path can sit inside
        # another and a search reports only one.
        holds_any = any_of(patterns)

        for file_path in self.scanning(self.text_search_files()):
            lines = self.lines_of(file_path, keep=False)
            if lines is None:
                continue

            try:
                rel_path = file_path.relative_to(self.root_dir)
            except ValueError:
                continue

            for line_num, line in enumerate(lines, 1):
                if holds_any.search(line) is None:
                    continue
                for pattern, description in patterns.items():
                    if pattern not in line:
                        continue
                    verdict = stale(pattern, lines, line_num - 1, file_path)
                    if verdict.message:
                        self.issues.append(
                            Issue(
                                file=rel_path,
                                line_num=line_num,
                                check_type=CheckType.PATTERN,
                                message=verdict.message,
                                suggestion=description,
                                target=pattern,
                            )
                        )
                    for token, target in dict.fromkeys(verdict.set_aside):
                        set_aside.append(
                            SetAside(
                                file=rel_path,
                                line_num=line_num,
                                pattern=pattern,
                                token=token,
                                target=self._as_written(target),
                            )
                        )

        return set_aside

    @staticmethod
    def _names_the_new_path(pattern: str, token: str, replacement: str) -> bool:
        """True when this token spells what the old path became.

        The whole new path counts, and so does its bare name on its own: a
        README names `pinned-versions.json` where a script names
        `config/pinned-versions.json`, and both reach the renamed file.

        The bare name only counts when the rename changed it. Every token here
        contains the pattern, because that is what put the line in front of
        this function, and the pattern is the old path. So a move that keeps
        the filename — `boards/` to `config/boards/` — has its new basename
        inside the old path too, and testing for it asks the caller's filter
        rather than the token. `vendor/boards/arm/defconfig` passed that test
        while naming neither the new path nor anything the move produced.

        Matched on a segment boundary in both halves, so `mydocs/versions.json`
        does not answer for `docs/versions.json`.
        """
        if token == replacement or token.endswith(f'/{replacement}'):
            return True

        new_name = Path(replacement).name
        if new_name == Path(pattern).name:
            return False
        return token == new_name or token.endswith(f'/{new_name}')

    def _as_written(self, target: Path) -> Path:
        """A resolved path relative to the repo, or absolute when it is outside it.

        Every other line of the report is repo-relative, and a set-aside hit
        reads beside those. A token spelling `~/...` resolves outside the tree
        and has no relative form, so it stays absolute rather than being forced
        into one that would name a file the repo does not hold.
        """
        try:
            return target.relative_to(self.root_dir)
        except ValueError:
            return target

    def find_repo_root(self, file_path: Path) -> Path:
        """The repository holding this file, or the scan root when no repository does.

        Looked up once per directory, since a script may ask for every variable
        it derives and its neighbors ask the same.
        """
        directory = file_path.parent
        if directory not in self._repo_roots:
            self._repo_roots[directory] = repository.root(directory) or self.root_dir
        return self._repo_roots[directory]

    # NAME=value as a script assigns it, behind any declaration keyword.
    ASSIGNMENT = re.compile(r'^\s*(?:(?:export|local|readonly|declare(?:\s+-\w+)?)\s+)?([A-Za-z_]\w*)=(\S.*?)\s*$')
    # `$(cd "<base><rel>" && pwd)`, where base is the script's own directory or a variable.
    CD_AND_PWD = re.compile(
        r'^\$\(\s*cd\s+(?:--\s+)?"?'
        r'(?P<base>\$\(\s*dirname\s+(?:--\s+)?"?\$\{?(?:BASH_SOURCE(?:\[0\])?|0)\}?"?\s*\)|\$\{?\w+\}?)'
        r'(?P<rel>[^"\s)]*)"?'
        r'(?:\s*&?>\s*/dev/null(?:\s*2>&1)?)?'
        r'\s*&&\s*pwd(?:\s+-P)?\s*\)$'
    )
    TOPLEVEL = re.compile(r'^\$\(\s*git\s+rev-parse\s+--show-toplevel\s*\)$')
    DEFAULTED = re.compile(r'^\$\{\w+:?-(.+)\}$')
    UNDER_HOME = re.compile(r'^(?:\$HOME|\$\{HOME\}|~)/(.+)$')

    def parse_variable_assignments(self, file_path: Path) -> dict[str, str]:
        """The directory each of a script's variables holds, where the script derives it from one this run can name.

        A value is resolved when it is the script's own directory walked to
        with `cd ... && pwd` from `dirname "${BASH_SOURCE[0]}"` or `$0`, an
        earlier variable walked the same way, the repository root from
        `git rev-parse --show-toplevel`, or a `${NAME:-...}` default of one of
        those. A default under `$HOME` whose last directory has the
        repository's own name is that repository, checked out where the script
        expects it. Anything else stays unresolved, and a reference through it
        is skipped rather than guessed.

        Prose has no assignments, so it borrows `_root_variables`. A script is
        parsed once, because its own check and `_root_variables` both ask.
        """
        if self.is_markdown(file_path):
            return dict(self._root_variables())
        if file_path not in self._assignments:
            self._assignments[file_path] = self._parse_assignments(file_path)
        return dict(self._assignments[file_path])

    def _parse_assignments(self, file_path: Path) -> dict[str, str]:
        lines = self.lines_of(file_path)
        if lines is None:
            return {}
        symbol_table: dict[str, str] = {}
        for line in lines:
            match = self.ASSIGNMENT.match(line)
            if match is None:
                continue
            name, value = match.groups()
            directory = self._directory_named_by(value.strip('"'), file_path, symbol_table)
            if directory is None:
                # A later value this run cannot name replaces the earlier one in the shell too.
                symbol_table.pop(name, None)
            else:
                symbol_table[name] = directory
        return symbol_table

    def _directory_named_by(self, value: str, file_path: Path, known: dict[str, str]) -> str | None:
        defaulted = self.DEFAULTED.match(value)
        if defaulted:
            value = defaulted.group(1).strip('"')
            under_home = self.UNDER_HOME.match(value)
            if under_home:
                root = self.find_repo_root(file_path)
                return str(root) if PurePosixPath(under_home.group(1)).name == root.name else None
        if self.TOPLEVEL.match(value):
            return str(self.find_repo_root(file_path))
        walked = self.CD_AND_PWD.match(value)
        if walked is None:
            return None
        base = walked.group('base')
        start = str(file_path.parent) if base.startswith('$(') else known.get(base.strip('${}'))
        if start is None:
            return None
        return os.path.normpath(start + walked.group('rel'))

    def _root_variables(self) -> dict[str, str]:
        """Variables the repo's scripts assign to its root and to nothing else, which prose borrows.

        A document has no assignments, and `source "$ROOT/lib/x.sh"` in one
        names the file the scripts' `$ROOT` does. A variable some script
        assigns elsewhere, such as its own directory, has no one value a
        document could mean, so it stays unresolved in prose.
        """
        if self._borrowed is None:
            root = str(repository.root(self.root_dir) or self.root_dir)
            values: dict[str, set[str]] = {}
            for script in self._repo_shell_files():
                for name, value in self.parse_variable_assignments(script).items():
                    values.setdefault(name, set()).add(value)
            self._borrowed = {name: root for name, held in values.items() if held == {root}}
        return self._borrowed

    def _repo_shell_files(self) -> list[Path]:
        """Every shell file in the tree, whatever the run was narrowed to, so prose read alone borrows the same variables."""
        if self.search_path == self.root_dir:
            return self.shell_files()
        return ReferenceChecker(self.root_dir, test_mode=self.test_mode, config=self.config).shell_files()

    # `$NAME` runs to the first character that cannot be in a name, `${NAME}` to its brace.
    VARIABLE_REFERENCE = re.compile(r'\$(?:\{(\w+)\}|(\w+))')

    def resolve_path(self, path_str: str, symbol_table: dict[str, str]) -> str:
        """The path with each variable the symbol table holds replaced, matched by its whole name.

        Raises ValueError where a reference is left, so a path behind a variable
        this run cannot name is skipped rather than guessed.
        """
        resolved = self.VARIABLE_REFERENCE.sub(lambda match: symbol_table.get(match.group(1) or match.group(2), match.group(0)), path_str)

        if '$' in resolved:
            raise ValueError(f'Cannot resolve variables in: {path_str}')

        return resolved

    def check_source_statements(self):
        """Check that source statements point to existing files."""
        for file_path in self.scanning(self.reference_check_files()):
            rel_path = file_path.relative_to(self.root_dir)
            symbol_table = self.parse_variable_assignments(file_path)

            lines = self.lines_of(file_path)
            if lines is None:
                continue

            for line_num, line in self.lines_a_shell_could_run(file_path, lines):
                source_path = self.sourced_argument(line)
                if source_path is None:
                    continue

                if self.runs_on_another_host(line):
                    continue

                if '$' not in source_path and self.is_dynamic_path(source_path):
                    continue

                documentation = self.documents_rather_than_runs(line, file_path)

                if documentation and self.names_a_placeholder(source_path):
                    continue

                original_path = source_path
                if '$' in source_path:
                    try:
                        source_path = self.resolve_path(source_path, symbol_table)
                    except ValueError:
                        continue

                if documentation and self.describes_another_tree(source_path):
                    continue

                if not self.resolves(source_path):
                    similar = self.find_similar_files(source_path, rel_path)
                    self.issues.append(
                        Issue(
                            file=rel_path,
                            line_num=line_num,
                            check_type=CheckType.SOURCE,
                            message=f'Missing: {original_path}' + (f' → {source_path}' if original_path != source_path else ''),
                            similar_files=similar,
                            target=source_path,
                        )
                    )

    def check_script_references(self):
        """Check that bash script references point to existing files."""
        # The lookbehind stops the trailing "sh" of a preceding filename from
        # matching: in `for f in functions.sh aliases.sh`, "sh aliases.sh" would
        # otherwise read as an invocation of a script that was never referenced.
        script_pattern = re.compile(r'(?<![\w.-])(?:bash|sh)\s+["\']?([^\s"\']+\.sh)["\']?')

        for file_path in self.scanning(self.reference_check_files()):
            rel_path = file_path.relative_to(self.root_dir)
            lines = self.lines_of(file_path)
            if lines is None:
                continue

            for line_num, line in self.lines_a_shell_could_run(file_path, lines):
                if 'bash' not in line and 'sh' not in line:
                    continue

                invocations = list(script_pattern.finditer(line))
                if not invocations or self.runs_on_another_host(line):
                    continue

                documentation = self.documents_rather_than_runs(line, file_path)

                for match in invocations:
                    script_path = match.group(1).rstrip('"\'')

                    if not script_path or ('$' not in script_path and self.is_dynamic_path(script_path)):
                        continue

                    if documentation and self.names_a_placeholder(script_path):
                        continue

                    original_path = script_path
                    if '$' in script_path:
                        try:
                            script_path = self.resolve_path(script_path, self.parse_variable_assignments(file_path))
                        except ValueError:
                            continue

                    if documentation and self.describes_another_tree(script_path):
                        continue

                    if not self.resolves(script_path):
                        similar = self.find_similar_files(script_path, rel_path)
                        self.issues.append(
                            Issue(
                                file=rel_path,
                                line_num=line_num,
                                check_type=CheckType.SCRIPT,
                                message=f'Missing: {original_path}' + (f' → {script_path}' if original_path != script_path else ''),
                                similar_files=similar,
                                target=script_path,
                            )
                        )

    def check_relative_path_fragility(self):
        """Check if relative paths are fragile to working directory changes."""
        for file_path in self.scanning(self.shell_files()):
            rel_path = file_path.relative_to(self.root_dir)

            lines = self.lines_of(file_path)
            if lines is None:
                continue

            for line_num, line in enumerate(lines, 1):
                source_path = self.sourced_argument(line)
                if source_path is None:
                    continue

                # A documented `source` runs nothing, so it has no working
                # directory to be fragile about. The broken-reference checks
                # still read documentation, because a stale path in a usage
                # example is exactly the drift this tool exists to catch.
                if self.documents_rather_than_runs(line, file_path) or self.runs_on_another_host(line):
                    continue

                if '$' in source_path or source_path.startswith('/') or self.is_dynamic_path(source_path):
                    continue

                # A script one level down has the root as its grandparent, so the
                # three working directories collapse to two there.
                test_dirs = list(dict.fromkeys([self.root_dir, file_path.parent, file_path.parent.parent]))
                valid_from = [test_dir for test_dir in test_dirs if (test_dir / source_path).exists()]

                if 0 < len(valid_from) < len(test_dirs):
                    valid_desc = ', '.join('repo root' if d == self.root_dir else str(self._as_written(d)) for d in valid_from)

                    self.warnings.append(
                        Warning(
                            file=rel_path,
                            line_num=line_num,
                            check_type=CheckType.FRAGILE_CWD,
                            message=f'Relative path only valid from: {valid_desc}',
                            suggestion='Use absolute path or root directory variable',
                        )
                    )

    def check_relative_traversal(self):
        """Detect relative directory traversal patterns fragile to file moves."""
        traversal_pattern = re.compile(r'([A-Z_]+_DIR)=.*\$\(cd.*\.\./.*pwd\)')

        for file_path in self.scanning(self.shell_files()):
            rel_path = file_path.relative_to(self.root_dir)

            lines = self.lines_of(file_path)
            if lines is None:
                continue

            for line_num, line in enumerate(lines, 1):
                match = traversal_pattern.search(line)
                if not match:
                    continue

                var_name = match.group(1)

                self.warnings.append(
                    Warning(
                        file=rel_path,
                        line_num=line_num,
                        check_type=CheckType.FRAGILE_REFACTOR,
                        message=(f'{var_name} uses relative directory traversal (../) - fragile to file moves'),
                        # A bare `git rev-parse --show-toplevel` dies outside a repo under set -e
                        # and resolves the wrong repo inside another, so the exported value leads.
                        suggestion=(
                            'Resolve the root from an exported variable first:\n  ROOT_DIR="${REPO_DIR:-$(git rev-parse --show-toplevel)}"'
                        ),
                    )
                )

    def run_all_checks(self):
        """Run all validation checks."""
        self.load_rules()
        self.check_source_statements()
        self.check_script_references()

        if self.warn_fragile:
            self.check_relative_path_fragility()
            self.check_relative_traversal()

    def get_rules_path(self) -> Path | None:
        """Get rules file path."""
        return self._rules_path
