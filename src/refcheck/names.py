"""Where an old name appears as a reference to the thing, rather than as a word.

A renamed tool leaves its old name behind in prose, commands, config and paths,
and none of those is a path refcheck can resolve. Matching the bare word instead
buries the references in English whenever the old name is also a word, because
most lines holding it use the word.

So which shapes count depends on what kind of text the line is. Each shape is one
that text of that kind does not take when it means the English word:

- Any line: a code span opening on it (`oldtool`, `oldtool check`), a quoted
  literal holding only it ("oldtool"), a path segment (~/.local/bin/oldtool,
  oldtool.db, oldtool.storage), bold holding only it, a table cell holding only
  it, or a possessive with no determiner ahead of it (oldtool's classifier). English
  writes "the oldtool's" for a noun, and a verb takes no possessive.
- A line of code or config: also an import of it, a value that is only it
  (`name: oldtool`), a YAML list row holding only it (- oldtool), an item in a
  bracketed list ([othertool, oldtool]) or a comma list with no spaces
  (-F oldtool,othertool), and a line opening on it in aligned columns. A markdown
  file's frontmatter counts as config.
- A line a shell would run: the whole word anywhere outside a comment, because a
  shell line holds commands and their arguments, not sentences.

What none of them reaches is the name elsewhere in running prose, as in "across
othertool, oldtool and anothertool". Nothing on such a line tells the tool from the
word, so it is left to a reader. A hyphenated name, `old-tool`, is the exception:
English rarely writes a tool's name hyphenated, so the whole word counts on every
line, a comment's prose included.

An environment variable, `OLD_NAME`, is a second exception, because English writes
no word in capitals joined by an underscore. The whole word counts on every line, so
a reader's `$OLD_NAME`, a YAML key and `OLD_NAME=value` in prose are all found. A
longer variable holding it, `MY_OLD_NAME`, is another name.

A code identifier is a third: a word joined by an underscore, `old_name`, or one
with a capital after a lowercase letter or a digit, `oldName` or `OldName`. English
writes neither, and code names one in shapes no list here reaches, such as a call
`store.OldName(row)` or a key `old_name=1`. So the whole word counts on every line.
A longer identifier holding it, `OldNameTwo`, is another name.

A subcommand may join segments with `:`, the way a task runner or a package
manager namespaces its scripts (`task feed:pull`). A longer name opening on it,
`task feed:pull:all`, is a different subcommand, and so is `task feed:pull` to
an old `task feed`.

A name of several words is a tool and its subcommand, as in `tool oldsub`. On a
line of code, config or shell, the words in order count, comments included, and so
does an installed path ahead of the tool (/usr/bin/tool oldsub). In prose the
phrase may be English (`release notes`), so it counts only in a single name's
shapes: a code span, a quoted literal, bold or a table cell. On every line it also
counts as consecutive quoted items of an argument list, `["tool", "oldsub"]`.
On a line of code or config the items of a bracketed list may also go unquoted,
the way a YAML flow list writes them: `[tool, oldsub]`.

A word after the first may be a flag, as in `refcheck --pattern`, for a flag that
moved under a subcommand or went away. Other flags may stand before it. A word
between the tool and the flag that is not itself a flag is taken for a
subcommand, so `refcheck check --pattern`, the corrected call, is not matched.

A flag named after a subcommand, as in `tool sub --oldflag`, may follow any
argument of that command: `tool sub src/ --oldflag value`. The command
path is already fixed by the name, so a word after it is a positional or a value.
The command ends at a pipe, a `;`, a `&`, a comment or the end of a code span.
"""

import re
from dataclasses import dataclass
from enum import Enum

NAME_WORD = re.compile(r'\w[\w.-]*')

# A word after the first may join segments with `:`, as in `task feed:pull`.
SUBCOMMAND_WORD = re.compile(r'\w[\w.-]*(?::\w[\w.-]*)*')

# A word after the first may also be a flag, as in `tool --oldflag`.
FLAG_WORD = re.compile(r'--?\w[\w-]*')

# A hyphen between two word characters, which marks a name prose rarely writes.
HYPHENATED = re.compile(r'\w-\w')

# Capitals joined by an underscore, which only an identifier takes.
ENVIRONMENT_VARIABLE = re.compile(r'[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+')

# One word holding an underscore, or a capital after a lowercase letter or a digit, as only code writes.
CODE_IDENTIFIER = re.compile(r'\w*(?:_\w|[a-z0-9][A-Z])\w*')

# What stands ahead of a possessive that means the English noun.
DETERMINERS = ('the', 'a', 'an', 'this', 'that', 'each', 'every', 'one', 'my', 'our', 'your', 'his', 'her', 'its', 'their')


class LineKind(Enum):
    """What a line of a scanned file holds, as far as a reference check cares."""

    PROSE = 'prose'
    SHELL = 'shell'
    ANOTHER_LANGUAGE = 'another language'
    FRONTMATTER = 'frontmatter'


@dataclass(frozen=True)
class NameShapes:
    """The compiled shapes for one name, one pattern per kind of line, and the words every shape of it holds."""

    anywhere: re.Pattern
    in_code: re.Pattern
    in_shell: re.Pattern
    words: tuple[str, ...]

    @classmethod
    def of(cls, name: str) -> 'NameShapes':
        words = name.split()
        if len(words) > 1:
            return cls.of_command(words)
        if ENVIRONMENT_VARIABLE.fullmatch(name) or CODE_IDENTIFIER.fullmatch(name):
            return cls.of_whole_word(name)
        return cls.of_word(name, directory=True)

    @classmethod
    def of_filename(cls, filename: str) -> 'NameShapes':
        """The shapes for a filename: a tool's, less a directory of that name.

        A filename ends a path and never leads one, so `ci.yml/` is not it.
        """
        return cls.of_word(filename, directory=False)

    @classmethod
    def of_whole_word(cls, name: str) -> 'NameShapes':
        """The shapes for an environment variable or a code identifier: the whole word on every line."""
        whole = re.compile(rf'(?<!\w){re.escape(name)}(?!\w)')
        return cls(anywhere=whole, in_code=whole, in_shell=whole, words=(name,))

    @classmethod
    def of_word(cls, name: str, directory: bool) -> 'NameShapes':
        word = re.escape(name)
        alone = rf'(?<![\w./$-]){word}(?![\w-])'
        leading = rf'| (?<![\w./-]){word}(?=/[\w.])          # a leading segment' if directory else ''
        segments = rf"""
            | (?<=/){word}(?![\w-])                 # a segment after a slash
            {leading}
            """
        no_determiner = ''.join(rf'(?<!\b(?i:{determiner})\s)' for determiner in DETERMINERS)
        hyphenated = rf'| {alone}  # a hyphenated name, as a whole word' if HYPHENATED.search(name) else ''
        anywhere = re.compile(
            rf"""
              `{word}(?=[`\s])                      # opens a code span
            {hyphenated}
            | (["']){word}\1                        # is the whole of a quoted literal
            {segments}
            | (?<![\w./-]){word}(?=\.[A-Za-z]\w*)   # a file stem or a module prefix
            | \*\*{word}\*\* | __{word}__           # bold holding only it
            | \|\s*{word}\s*\|                      # a table cell holding only it
            | (?<![\w./$-]){no_determiner}{word}['’]s\b  # a possessive, no determiner
            """,
            re.VERBOSE,
        )
        in_code = re.compile(
            rf"""
              ^\s*(?:import|from)\s+{word}(?![\w-])     # an import of it
            | [:=]\s*{word}\s*(?:\#.*)?$                # a value that is only it
            | ^\s*-\s+{word}\s*(?:\#.*)?$               # a YAML list row holding only it
            | \[(?:[^\]\n]*,)?\s*{word}\s*[,\]]         # an item in a bracketed list
            | (?<![\w./$-]){word}(?=,[\w.-])            # a comma list, no spaces,
            | (?<=[\w.-],){word}(?![\w-])               #   at either end of a comma
            | ^\s*{word}\s{{2,}}\S                      # opens a line of aligned columns
            """,
            re.VERBOSE,
        )
        in_shell = re.compile(alone)
        return cls(anywhere=anywhere, in_code=in_code, in_shell=in_shell, words=(name,))

    @classmethod
    def of_command(cls, words: list[str]) -> 'NameShapes':
        """The shapes for a name of several words: a tool and its subcommand, `tool oldsub`,
        or a tool and its flag, `refcheck --pattern`.

        Other flags may stand before a flag word, since a tool that drops one flag
        keeps the rest: `tool --json --legacy`. A word that is not a flag may not,
        because it is read as a subcommand, and `tool sub --legacy` is the
        corrected call. After a subcommand of the name, any argument of the same
        command may stand before the flag word: `tool sub src/ --legacy`.
        """
        tool = re.escape(words[0])
        rest = []
        after_subcommand = False
        for word in words[1:]:
            is_flag = bool(FLAG_WORD.fullmatch(word))
            rest.append((re.escape(word), is_flag, after_subcommand))
            after_subcommand = after_subcommand or not is_flag
        kept = r'(?:\s+-[\w-]+)*'
        any_argument = r'(?:\s+(?!\#)[^\s|;&`]+)*?'
        any_item = r'(?:\s*,[^,\]\n]+)*?'

        def before(is_flag: bool, after_subcommand: bool) -> str:
            if not is_flag:
                return ''
            return any_argument if after_subcommand else kept

        def listed(quote: str) -> str:
            """The words after the tool as list items, each wrapped in `quote`."""
            kept_items = rf'(?:\s*,\s*{quote}-[\w-]+{quote})*'
            items = []
            for word, is_flag, after in rest:
                if is_flag:
                    items.append(any_item if after else kept_items)
                items.append(rf'\s*,\s*{quote}{word}{quote}')
            return ''.join(items)

        tail = ''.join(rf'{before(is_flag, after)}\s+{word}' for word, is_flag, after in rest) + r'(?![\w-]|:\w)'
        installed = r'(?:[\w.~${}/-]*/)?'
        quoted_installed = r'(?:[^"\'\s]*/)?'
        argv = rf'["\']{quoted_installed}{tool}["\']' + listed(r'["\']')
        flow_list = rf'\[(?:[^\]\n]*,)?\s*["\']?{installed}{tool}["\']?' + listed(r'["\']?') + r'\s*[,\]]'
        anywhere = re.compile(
            rf"""
              `{installed}{tool}{tail}                  # opens a code span
            | (?P<quote>["']){tool}{tail}(?P=quote)     # is the whole of a quoted literal
            | \*\*{tool}{tail}\*\*                      # bold holding only it
            | \|\s*{tool}{tail}\s*\|                    # a table cell holding only it
            | {argv}                                    # consecutive items of an argument list
            """,
            re.VERBOSE,
        )
        in_code = re.compile(rf'(?<![\w.$-]){tool}["\']?{tail}|{flow_list}')
        return cls(anywhere=anywhere, in_code=in_code, in_shell=re.compile(r'(?!)'), words=tuple(words))

    def could_be_on(self, line: str) -> bool:
        """Whether the line holds every word of the name, which each shape needs.

        A shape for a subcommand's flag looks for the flag from every mention of
        the subcommand to the end of its command, so on a long line without the
        flag the search costs mentions times length. This reads the line at most
        once for each word.
        """
        return all(word in line for word in self.words)

    def names_it(self, line: str, kind: LineKind) -> bool:
        """Whether this line refers to the thing the name named."""
        if not self.could_be_on(line):
            return False
        if self.anywhere.search(line):
            return True
        if kind is LineKind.PROSE:
            return False
        if self.in_code.search(line):
            return True
        return kind is LineKind.SHELL and bool(self.in_shell.search(without_comment(line)))


def without_comment(line: str) -> str:
    """A shell line up to its comment, which is prose a shell never runs.

    A `#` opens a comment only outside quotes and at the start of a word, so
    `"#tag"` and `${#arr}` stay part of the command.
    """
    quote = ''
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ''
        elif char in '\'"':
            quote = char
        elif char == '#' and (index == 0 or line[index - 1].isspace()):
            return line[:index]
    return line
