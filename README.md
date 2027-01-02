# refcheck

refcheck finds what a move, a rename or a deletion left behind. That is a
`source` or `bash` target that does not resolve, an old path still named after a
move, and an old tool, subcommand, flag or variable name still in use. It ships as a
pre-commit hook.

A reference breaks in the file that was not edited. Move `b.sh` and the stale
`source b.sh` sits in `a.sh`, which is nowhere in the changeset. So refcheck
reads the whole tree on every run. It asks the filesystem and git, not the text.
grep finds the string and cannot say whether the path around it exists.
shellcheck lints the shell inside one script and reads none of the markdown,
YAML and code that also name a path.

A false clean is worse than a false positive, because it certifies the rot. A
run that covered less than it was handed fails rather than printing a tick. A
checker is also worth exactly its false-positive rate. Documentation, history
and another machine's paths are read behind guards that keep them quiet.

## Install

```bash
uv tool install --index https://pypi.ichrisbirch.com/simple/ refcheck
refcheck update   # later: reinstall at the latest release
```

Every release is published to that package index. Name it on the install.
Without it uv asks PyPI, where `refcheck` is a different project. uv records the
index beside the tool, which is where `refcheck update` reads it back. A branch
install carries no release version, so `refcheck update` refuses it.

Without access to that index, install from the source. Every dependency comes
from PyPI:

```bash
uv tool install git+https://github.com/datapointchris/refcheck   # the latest commit on main
uv tool install .                                               # from a checkout of this repository
```

Upgrade such an install by running the same command again with `--reinstall`.

A run at a terminal checks for a newer release at most once a day. It prints one
line to stderr when it is behind. `NO_AUTO_UPDATE` silences it.

As a pre-commit hook, in `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/datapointchris/refcheck
    rev: v3.2.15
    hooks:
      - id: refcheck
        args: [--moves]
```

Each release rewrites that `rev:` line, so it names the latest tag.

## Starting from scratch

```bash
refcheck --version                 # the release installed, and the commit it was built from
cd path/to/repo                    # the repo root, which refcheck takes to be the repo
refcheck check                     # every source and bash target resolved; exit 1 names each miss
refcheck config show               # what the scan skips, and which layer skips it

git mv lib/log.sh lib/logging.sh   # any staged rename or deletion
refcheck check --moves             # every file still naming lib/log.sh, in any file type

pre-commit install                 # with the hook block above in .pre-commit-config.yaml
pre-commit run refcheck            # the hook asks --moves of the index: PASS once nothing names an old path
```

**Run it from the repo root.** refcheck takes the directory it runs in as the
repo, and a relative `source` target hangs off that directory.
`cd docs && refcheck check` reads `docs` as a repo of its own. It can pass over
a broken reference that `refcheck check docs/` from the root reports. Narrow
with the path argument, never with `cd`.

The first `refcheck check` on an older repo may print warnings beside the
errors. Warnings exit 0. `--strict` fails on them and `--no-warn` drops them.

`--moves` reads git, so outside a repository it is refused with exit 2. The
hook is the same `refcheck check --moves`, run on every commit.

## The grammar

`check` is the tool. `config`, `rules` and `update` maintain it. `config` and
`rules` are namespaces, each holding the verbs over its resource:
`config show|example` and `rules learn|show|list|clear`. Every read takes
`--json` and prints one document in the shape its file under `schemas/`
publishes.

`refcheck check` with no question validates every `source` and `bash` target in
the tree, and warns on fragile paths. Three flags each ask a question of their
own. `--pattern` and `--name` ask theirs instead of that validation. `--moves`
(or `--moves-since`) asks its question beside it. A run takes one of the three.
Passing two exits 2, because answering the first would print a tick read as
covering both.

`--registry` widens a question to every repo a registry lists. It needs one of
the three, because validating another repo's `source` statements is that repo's
own run. The filters `--type`, `--skip-docs`, `--test-mode` and `--exclude`
narrow every tree the run reads, swept repos included.

A `check` flag given at the root is refused with the call that runs it.
`refcheck --pattern x` answers `refcheck check --pattern x`.

Exit codes:

- `0`: clean, or only warnings without `--strict`. A set-aside hit never fails.
- `1`: an error, a path the run could not read, a listed repo the sweep could
  not reach, or a warning under `--strict`.
- `2`: refused before the scan, because an input or the repository could not
  be taken as given. A directory that is not there, a range git cannot diff and
  a config file refcheck cannot take as written are each refused this way. So
  are `--moves`, `--moves-since`, `rules learn`, and `rules show` or
  `rules clear` with no checkout named, outside a git repository. So are
  `rules show` and `rules clear` naming a checkout that is not there and holds
  no rules. The message on stderr names which.

## Which surface answers which question

| Ask | Surface | Reads |
| --- | --- | --- |
| Does every `source` and `bash` target still resolve | `check` | shell files and markdown, against the filesystem |
| Which paths break the next time something moves | `check`, its warnings | shell files |
| What still names the paths I just moved | `check --moves` | the renames and deletions staged in git, then every file |
| What still names the paths this branch moved | `check --moves-since <base>` | git's renames and deletions since `<base>`, then every file |
| What still names an old path I type in | `check --pattern` | every file, each hit resolved on disk |
| Where is a renamed tool, subcommand, flag, environment variable or code identifier still named | `check --name` | every file, judged by the shape of the line |
| What did a move or a rename break in other repos | `--registry` beside any of the three | every repo the registry lists |
| What will a run resolve, and from which layer | `config show` | the user config, the repo config and the built-ins |
| What did a missing file probably become | `rules learn` | git's rename history |
| Is a newer release out | `update --check` | GitHub releases |

## `check` — a `source` or `bash` target is resolved on disk, not matched as text

```bash
refcheck check               # the whole repo: errors, then warnings
refcheck check install/      # one directory, still anchored at the repo root
refcheck check --strict      # a warning fails the run too, for CI
```

refcheck reads shell and markdown. Shell is a `.sh`, `.bash`, `.zsh` or `.ksh`
file, or a file with no suffix whose shebang names `sh`, `bash`, `zsh`, `ksh` or
`dash`. Markdown is read because a usage example goes stale exactly the way code
does. `--skip-docs` leaves it out.

Inside markdown, a fence tagged `bash`, `sh`, `shell`, `zsh`, `ksh`, `console`,
`shellsession` or `shell-session` holds shell. So does an untagged fence. A
fence tagged with another language is never read as shell. A `yaml` sample of a
tool's report is not an invocation, however much its `bash some/path.sh` line
looks like one.

Errors exit 1:

- A `source` or `.` target that is not there. An unquoted target is read only
  when it holds a `/` or ends in `.sh`, `.bash` or `.zsh`, because a bare word
  may be the next word of a sentence. So an unquoted `source .env` is not read,
  and `source ".env"` is. Only the first `source` or `.` on a line is read.
- A `bash` or `sh` invocation of a `.sh` file that is not there, where the path
  comes straight after `bash` or `sh`. A call with an option first, such as
  `bash -e x.sh`, is not read.
- A path the run was handed and could not read: a directory that will not list,
  or a file that will not open.

Warnings exit 0 unless `--strict`:

- A relative `source` path that resolves from some of the repo root, the
  script's directory and the directory above it, but not from all three.
- A `*_DIR` variable built by `../` traversal, as in
  `ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"`, which breaks when the file
  moves.

```text
FAIL Found 1 error and 1 warning

Errors:
────────────────────────────────────────────────────────────

Broken Source Command (1):
────────────────────────────────────────────────────────────
  install.sh:4
    Missing: $SCRIPT_DIR/lib/missing.sh → /path/to/repo/lib/missing.sh

Warnings:
────────────────────────────────────────────────────────────

Fragile Traversal Path (1):
────────────────────────────────────────────────────────────
  scripts/ci/deploy.sh:2
    ROOT_DIR uses relative directory traversal (../) - fragile to file moves
    → Resolve the root from an exported variable first:
        ROOT_DIR="${REPO_DIR:-$(git rev-parse --show-toplevel)}"

HINT 1 broken reference came up with no suggestion.
     'refcheck rules learn' reads git's rename history to suggest where each went.
```

The report is stdout. The `HINT` line and the `rules learn` summary are
notices, so they go to stderr.

**A path hangs off one of three anchors.** A `~` path hangs off the home
directory. An absolute path is itself. Anything else hangs off the repo root. A
`~/` path is the deployed spelling, the one a script running outside the repo
has to use. It also resolves when the repo tracks a file ending in the same
segments: `home/.local/lib/log.sh` satisfies `~/.local/lib/log.sh`. A CI
runner's home holds nothing the repo deploys, so this keeps its answer the same
as a desk that ran the install. A file sharing only the basename does not count.

**A variable in a `source` or `bash` path is resolved where the script derives
it from a directory refcheck can name.** Any name counts, in four shapes:

- **The script's own directory.** `cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd`
  walks from it, and so does the same with `$0`.
- **An earlier variable.** `cd "$SCRIPT_DIR/../.." && pwd` walks from one the
  script already resolved.
- **The repo root.** `$(git rev-parse --show-toplevel)` names it.
- **A `${NAME:-…}` default of any of these.** A default under `$HOME` whose last
  directory has the repo's own name, as in `${APP_DIR:-$HOME/app}` inside a
  checkout named `app`, is the repo itself.

Markdown has no assignments of its own. It borrows each variable the repo's
scripts set to the root and to nothing else. A variable some script sets to its
own directory stays unresolved there, because a doc has no one script for it to
be relative to. A path behind any other variable is skipped rather than
guessed, so `bash "$UNSET_DIR/x.sh"` passes. So does a path whose quotes close
after the variable, as in `bash "$SCRIPT_DIR"/x.sh`. A miss prints both forms,
as above.

**Documentation widens the guards and never skips the line.** Markdown, a `#`
comment and an `echo` or `printf` line are documentation. There, a path whose
leading directory the repo lacks is read as another project's tree. So
`source child.sh` in a page explaining `set -e` stays quiet. A placeholder name
is skipped too: `toolname.sh`, `{tool}-plugins.sh`, `my-script.sh`. A
documented path under a directory the repo still has is reported, because that
is the stale reference worth catching. A leading `./` changes nothing there. A
path that starts with `../` is skipped. In code, `bash script.sh` is a real
invocation and has to resolve.

**Another machine's paths are not this tree's.** A path under `/tmp/`,
`/root/`, `/home/`, `/Users/`, `/etc/`, `/opt/` or `/srv/` is skipped. Whether
`/etc/os-release` resolves says which OS ran the check, not whether the
reference is good. A line that hands its command to `ssh`, `docker exec`,
`kubectl exec`, `lxc exec`, `pct exec` or `su - … -c` is skipped too, because
the file it names is on another host.

**A run that covered less than it was handed fails.** A directory that will not
list, or a file that will not open, is a finding. Three things are not
shortfalls. A subtree the exclusions skip is never entered. A file deleted
mid-run left nothing to miss. A file that is not UTF-8 text still arrived. A
directory named on the command line and not there exits 2, since walking it
would pass every check over nothing. So does a path, `--type`, `--exclude` or
`--skip-docs` that leaves no file to read. `--type` takes the extension with or
without its dot.

## `--moves` — git names the old paths, so the hook asks while fixing them is free

```bash
refcheck check --moves                       # the renames and deletions you have staged
refcheck check --moves-since origin/main     # every move the branch made, for CI
```

`--moves` reads the renames and deletions git recorded, through
`git diff --diff-filter=RD -M`. It asks of each old path what `--pattern` asks.
The answer covers every file type: markdown, YAML, Dockerfiles and code alike. A
path that came back is skipped, since it is not stale. A bare filename with no
directory is skipped too, because inside one repo it is too generic to be
evidence. `--registry` asks it anyway. This repo's own GitHub URLs ask it too,
since a URL spells the path whole.

A GitHub URL to this repo's own file counts as a reference to it. The repo is
the one the `origin` remote names on GitHub. After `docs/guide.md` moves,
`https://github.com/<owner>/<repo>/blob/main/docs/guide.md` is reported. The URL
counts only at the repo's default branch, as the `--registry` sweep reads one.
When a link names a commit sha or a tag, it stays silent. So does every URL in
a repo whose `origin` is not on GitHub.

git also records what each path became. A hit spelling that path is a repair the
run can prove, so it is not listed. Every other hit that resolves on disk is
set aside and listed, as `--pattern` does. A `source` or `bash` line naming a
moved path is reported once, as the broken reference, with what git says the
path became.

**The hook asks it on every commit.** `args: [--moves]` is what makes the hook
worth having. Without it the hook validates `source` and `bash` targets, which on
a clean repo finds nothing most days. With it, every staged rename and deletion
is checked for what still names the old path. Add `--strict` to the args to fail
on warnings too.

The hook scans the whole repository, never the staged files. It sets
`pass_filenames: false` and `always_run: true`, because the stale reference sits
in the file that was not edited.

`pre-commit run --from-ref A --to-ref B` stages nothing, and neither does the
pre-push stage. Both export the range as `PRE_COMMIT_FROM_REF` and
`PRE_COMMIT_TO_REF`. `--moves` then reads that range instead of the index. That
is how CI runs the same hook over a pushed branch.

A range git cannot diff exits 2 rather than reading as no moves. A base commit a
shallow clone never fetched is the usual case. When a ref resolves to no
commit, the refusal names the ref and the fetch that brings it.

A renamed tool, subcommand, flag, environment variable or code identifier is not a file git
moves, so the hook never asks `--name`. Run it by hand when that change lands.

## `--pattern` — a hit whose path is on disk is listed, never reported

```bash
refcheck check --pattern "old/path/" --desc "now new/path/"   # what still names a path you moved
```

Each hit is widened to the whole path token around it. A substring cannot tell a
stale reference from a longer correct path that ends the same way.
`--pattern boards/arm` matches `config/boards/arm/` right after the move that
made it correct. So a token that resolves on disk is set aside, and listed with
the path it resolved to. A token that does not resolve is reported. A hit
standing alone as its whole token is reported too, so `--pattern oldname` finds
`Run oldname`.

Existence is weak evidence. Where the old name is still on disk somewhere, every
mention of it resolves and every mention is set aside. The list lets you decide
whether each one was repaired or is waiting to be cleaned up. Expect it to
outnumber the findings in a repo still holding the old name.

```text
PASS No stale reference to markdownlint.json — 2 files read, and 1 hit set aside

1 hit matched the text and resolved to a path on disk, so none was reported:
────────────────────────────────────────────────────────────
  docs/lint.md:1
    Found: markdownlint.json, inside .markdownlint.json
    → resolves to .markdownlint.json
```

The list covers the resolver's guesses, not every occurrence of the string. A
hit in a URL's path is dropped, because that path names no file on disk. The
rule is that path characters run unbroken from the hit back to a colon, such as
the one in `https://`. Characters such as `?`, `=`, `#`, `@` and `%` break the
run. So `old/path/` in `https://example.com/view?file=old/path/` is read as an
ordinary path. A GitHub URL to this repo's own file is read as `--moves`
describes, and reported when the file it names is gone. A file the scan never
opened is not listed either.
`refcheck config show` prints every exclusion in force.

Two spellings of one name are not ordered. `--pattern .markdownlint.json` finds
nothing on a line spelling it without the dot. `--pattern markdownlint.json`
finds both. Sweep for the shortest form the rename left behind.

`--pattern` matches inside longer words, which is right for a path. A renamed
tool goes to `--name`.

With `--registry`, every other listed repo is asked what this tree is asked. In
that repo, refcheck reports each hit whose whole token does not resolve. It sets
aside each token that resolves, and lists it with its absolute path. Bare
strings count too. After a rename, `--pattern loadPins` finds each call that
still names the old function in another repo. refcheck reads a GitHub URL into
another listed repo the way a move sweep does, in every tree. The sweep leaves out what
the local run read, as `--name`'s does. Loose patterns report widely:
`versions.json` reports every mention that does not resolve, in every repo. So
sweep for the narrowest form that the rename left behind.

## `--name` — a name counts only in a shape the English word never takes

```bash
refcheck check --name oldtool --desc "now newtool"   # a renamed or removed tool
refcheck check --name OLD_NAME                       # a renamed or removed environment variable
refcheck check --name OldName                        # a renamed or removed function, field or key
refcheck check --name "tool oldsub"                  # a subcommand, once per subcommand
refcheck check --name "tool --oldflag"               # a root flag that moved or went away
refcheck check --name "tool sub --oldflag"           # a subcommand's flag, once per subcommand that carried it
```

Matching the bare word buries the references in English whenever the old name is
also a word, because most lines holding it use the word. So a hit counts only in
a shape that kind of line does not take when it means the word:

| Line | Shape | Example |
| --- | --- | --- |
| Any | A code span opening on it | `` `oldtool` ``, `` `oldtool check` ``, `` `oldtool`'s `` |
| Any | A quoted literal holding only it | `"oldtool"`, `['oldtool', 'batch']` |
| Any | A path segment | `~/.local/bin/oldtool`, `src/oldtool/main.py`, `oldtool.db`, `oldtool.storage` |
| Any | Bold, or a table cell, holding only it | `**oldtool**`, `\| oldtool \|` |
| Any | A possessive with no determiner ahead of it | `oldtool's classifier`, not `the oldtool's` |
| Any | The whole word, where the name is hyphenated | `across othertool, old-tool and anothertool` |
| Code or config | An import, or a value that is only it | `import oldtool`, `name: oldtool` |
| Code or config | A list item | `[othertool, oldtool]`, `-F oldtool,othertool`, `- oldtool` |
| Code or config | A line opening on it in aligned columns | `oldtool     SQLite · CLI` |
| Shell | The whole word, outside a comment | `oldtool batch`, `uv tool install oldtool`, `if oldtool check; then` |

A shell line is one in a shell file, or in a markdown fence tagged as shell or
untagged. Prose is markdown outside its fences, and `.txt`, `.rst`, `.adoc`,
`.org`, `.html`, `.htm` and `.tex` files. A markdown file's frontmatter and every
other line is code or config. That is what keeps a docstring opening on the word
from reading as a command.

When the name has no hyphen, no other shape reaches it in running prose, as in
"across othertool, oldtool and anothertool". Nothing on that line tells the tool
from the word, so that one is left for you to find. English rarely writes a
tool's name hyphenated, so `old-tool` counts there, and in a comment too.

Two kinds of hit are correct and reported anyway. The renamed tool's own repo
names its former name on purpose, in migration code and its history. Where the
old name lives on as a subcommand or a key of the tool that absorbed it,
`newtool oldtool`, every mention of that live name is reported too. Read both
rather than fixing them. A `[scan] exclude` in that repo's `.refcheck.toml`
quiets them. Each row prints the line it was found on, so a hit can be judged
without opening the file.

**An environment variable** counts as a whole word on every line, prose and
comments included, because English writes no word in capitals joined by an
underscore. So `$OLD_NAME`, a YAML key and `OLD_NAME=value` in a sentence are all
reported. A longer variable holding it, `MY_OLD_NAME`, is not. A variable of one
word, such as `MACHINE`, takes a tool's shapes.

**A code identifier** counts as a whole word on every line too. It is a word
joined by an underscore, `old_name`, or one with a capital after a lowercase
letter or a digit, `oldName` or `OldName`. Code names one in a call, a field
access or a key, and English writes none of them. A longer identifier holding
it, `OldNameTwo`, is not reported.

**A subcommand** can also be an English phrase, so its shapes depend on the
line:

| Line | Shape | Example |
| --- | --- | --- |
| Code, config or shell | The words in order, comments included, with or without an installed path ahead of the tool | `tool oldsub --json`, `f'tool oldsub failed: {e}'`, `ExecStart=/usr/bin/tool oldsub`, `"$HOME/go/bin/tool" oldsub` |
| Any | Consecutive quoted items of an argument list | `["tool", "oldsub"]`, `exec.Command("/usr/bin/tool", "oldsub")` |
| Code or config | Consecutive items of a bracketed list, quoted or not | `command: [tool, oldsub, --json]` |
| Any | A code span opening on it, a quoted literal, bold or a table cell holding only it | `` `tool oldsub` ``, `"tool oldsub"`, `**tool oldsub**` |

A flag between the two, `tool --json oldsub`, is not matched. Neither is a
caller passing the tool and its arguments in separate fields. A line holding
`tool` or `oldsub` alone is never reported.

**A flag** takes a subcommand's shapes. Other flags may stand before it, so a
removed flag is found behind the ones the tool kept: `tool --json --oldflag`. A
word between the tool and the flag that is not itself a flag is taken for a
subcommand. So `tool check --oldflag`, the corrected call, is not matched. A
flag after a value, as in `tool --type md --oldflag`, is not matched either,
because nothing tells the value from a subcommand.

A subcommand's own flag is named with the subcommand. The name fixes the command
path, so any argument may stand before the flag. `--name "tool check --strict"`
matches `tool check src/ --type md --strict`. The command ends at a `|`, `;`,
`&`, a comment or the end of a code span, so `tool check src/ | grep --strict`
is not matched. A flag several subcommands carry is named once per subcommand.
`--name "tool --strict"` finds none of them, because it reads each
`tool check --strict` as the corrected call.

A positional argument that moved, `tool src/` becoming `tool check src/`, names
nothing a shape can match. That one is left for you to find.

With `--registry`, the sweep leaves out the tree the local run read, so nothing
in it is printed twice. A run narrowed to one directory still sweeps the rest of
its repo when the registry lists that repo. Run from a linked worktree, the
sweep also leaves out the same tree in the repository's main checkout. Until the
change lands, that checkout still holds each line the worktree fixed.

## `--registry` — every listed repo is asked the question that this tree is asked

```bash
refcheck check --moves-since origin/main --registry repos.json            # what the branch's moves broke elsewhere
refcheck check --pattern loadPins --registry repos.json                   # every listed repo still holding the string
refcheck check --name oldtool --registry repos.json --registry dirs.json  # every listed repo still naming it
```

A rename is answerable in the repo that made it and unanswerable everywhere
else. `--registry` closes that gap. It asks the same question of every repo a
registry lists. `--moves` takes its paths from the renames that git already
recorded. `--pattern` and `--name` take the string that you typed.

The registry is named at the call site. refcheck never goes looking for one,
because one machine's registry lists a different set of repos from another's.
Any JSON naming repo paths works: a bare array of entries, or an object holding
them under `repos` or `stores`. An object's `exclude_paths` list is honored.
An entry whose `path` is a web address, such as `https://notes.example.com`, is
a service rather than a directory, so the sweep leaves it out.
An entry's `owner` is the GitHub account its repo lives under. Each entry
declares its own, and an object's top-level `owner` is never read as one.

```json
{
  "exclude_paths": ["~/src/third-party"],
  "repos": [
    {"name": "web-app", "owner": "example-org", "path": "~/src/web-app", "status": "active"},
    {"name": "old-thing", "owner": "example-org", "path": "~/src/old-thing", "status": "retired"}
  ]
}
```

`--registry` repeats. A directory two files list is walked once, under the name
the first file gives it. An unset `$XDG_DATA_HOME`, `$XDG_CONFIG_HOME`,
`$XDG_STATE_HOME` or `$XDG_CACHE_HOME` in a path takes the base-directory spec's
default rather than staying literal text.

**After a move, a hit in another repo is reported only when the path it names
sits inside a listed repo and is not there.** A reference from one repo into
another either spells a location or names the repo. Code spells it: an absolute
path, a `~`, or a variable holding one. Prose names it as
`<repo-name>/path/inside-it`, because a document does not know where that repo
is checked out. Both forms resolve to a directory, so the answer is the
filesystem's, not the string's. git names a move's paths, bare basenames among
them, and nobody narrows them. This rule is what makes a bare `versions.json`
safe to sweep. Across many repos, nearly every hit on a bare basename is noise.
The rule reports none of those, and reports the reference that broke. A
`--pattern` is judged in every repo as in this one, because a person chose how
narrow it is.

A GitHub URL names the repo too, by its owner and name.
`https://github.com/<owner>/<repo>/blob/<ref>/<path>` reaches `<path>` inside
the listed repo whose `owner` and `name` match, as do `tree/`, `raw/` and
`raw.githubusercontent.com` links. GitHub ignores case in both, so the match
does too. The URL counts only where `<ref>` is that repo's default branch:
the branch `origin/HEAD` names, or the checked-out branch in a clone without
one. A move lands on the default branch. Another branch, a commit sha or a tag
names a tree the move leaves alone, so that link keeps working. An entry that
declares no `owner` has no URL read as its repo.

The URL ends where URL syntax and the text around it end it. A space, a `"`,
a backtick or a `<` ends it, since a URL path never holds one. So does the `'`
that opens it. A `)` or `]` ends it only where nothing inside the URL opened
it, so a markdown link ends at its own `)` and `guide(v2).md` stays whole.
Trailing punctuation that GitHub's autolinker leaves off a link, such as a `.`
or a `,`, belongs to the sentence.

A manifest names another repo's file a third way: as that repo spells it, with
the repo in a key beside it. `repo: store` above `- config/versions.json` is
one. That token is reported when it is a moved path of two or more segments,
the scanned repo has no directory of its first segment, the change no longer
holds it, and the block around it, out to the nearest blank lines, names the
repo the paths moved in. Without the name, a list of other tools' sources is
read as that repo's.

A token is repo-qualified only when the scanned repo has no directory of its
first segment. Repo names and directory names collide constantly: `docs`,
`assets`, `tools`. So the scanned repo answers first. Only a path it cannot
answer for goes to the repo its first segment names.

The two halves take different forms of one path. **Is it there** is the
kernel's question, so it gets the path as written, the one a program reading
that line would open. **Whose is it** compares strings, so both sides get their
symlinks and `..` walked out. Flatten before asking the kernel and a file on
disk is reported gone. Compare an unwalked path and a real file lands outside
the repo holding it.

| What the line holds | Swept after a move |
| --- | --- |
| `versions_file: ~/…/store/versions.json`, gone from a listed repo | reported |
| ``The reader is `store/versions.json` ``, naming a listed repo | reported |
| `versions_file: ~/…/store/pinned-versions.json`, the corrected path | silent |
| ``The reader is `store/pinned-versions.json` ``, the corrected citation | silent |
| `https://github.com/example-org/store/blob/main/versions.json`, gone from `store` | reported |
| the same URL at another branch, a commit sha or a tag, or under another owner | silent |
| `- config/versions.json` under `repo: store`, after `store` moved it | reported |
| ``- othertool `config/versions.json` ``, in a list naming no repo | silent while a listed repo holds a `versions.json`, reported once none does |
| `PINS = "versions.json"`, a filename literal | silent while a listed repo holds a `versions.json`, reported once none does |
| `The pins live in versions.json`, prose | silent |
| `store renamed versions.json last week`, a bare repo name | silent |
| `docs/versions.json`, where this repo holds that file | silent |
| `/srv/versions.json`, inside no listed repo | silent |
| `$UNSET_VAR/versions.json`, nothing to expand | silent while a listed repo holds a `versions.json`, reported once none does |

**A filename the change took out of use is asked too, once nothing holds it.**
Prose cites a file by its name alone as often as by its path, as in "a
hand-written `ci.yml`". No path check reads that. So when a move deletes a file,
or renames it to a different filename, `--moves` with `--registry` also runs the
`--name` shapes for the old filename. It runs them here and in every listed
repo. A row there reads `→ now cross-platform.yml`.

It asks only once no file in this tree or any listed repo has that name. Until
then the citation names something real: `main.go` leaving one repo is not news
to the others. That walk ignores a repo's `[scan] exclude` and `--type`, because
an excluded file is still a file. It skips the built-in excluded directories
that `refcheck config show` lists, such as `node_modules` and `.venv`. A dependency's
`ci.yml` is not the one a citation names. The run prints the filenames it left
out for that reason. A move that keeps the filename, `docs/setup.md` to
`setup.md`, asks nothing more.

A path the path check can resolve is left to it: `/srv/ci.yml`, `~/x/ci.yml`, or
a URL ending in `ci.yml`. A path nothing here can resolve is asked, so
`c="$d/.github/workflows/ci.yml"` in a shell snippet is reported. A line the
path check already reported is not reported twice. A dotfile such as
`.markdownlint.yaml` is asked like any other. A filename no shape can match, one
holding a space, is named in a "Not asked" line.

**Retired repos are the one deliberate skip.** A finding in one is not going to
be fixed, so it is not walked. The count line says how many were skipped.
Dormant repos are swept. Dormant work gets picked up, and a reference that broke
while it was quiet is what nobody would otherwise find. A retired repo can still
own a gone path. A live repo holding a path into one holds a path that does not
resolve, and the fix lands in the live repo.

Everything else that shrinks the sweep fails the run with its own row: an entry
naming no path, a listed repo with no directory here, a directory or file that
will not open.

**The repo the paths moved in owns them whether or not the registry lists it.**
Unlisted, it is credited under its directory's name. Other repos name its main
checkout. From a linked worktree, that checkout still holds what the change
moved until the change lands, so whether a path is gone is asked of the
worktree.

Every filter reaches every swept repo. Each swept repo still reads its own
`.refcheck.toml`, with `--exclude` added on top. A change that moved nothing
prints `Nothing moved, so no repo was swept` and reads no other repo.

## `--json` — the report as one document, in a published shape

```bash
refcheck check --moves --json | jq '.tree.issues'
```

`--json` prints the same report as one JSON document on stdout and nothing
else. Refusals and the update notice stay on stderr. The document names the
question asked, the findings in the tree walked, and what a `--registry` sweep
found. `exit_code` repeats the process's exit status. A refused run exits 2
and prints no document.

`schemas/check.schema.json` is the shape. It carries `$id`
`urn:refcheck:check:v1`, and every document carries `schema_version`. A test
validates real runs against it.

## `rules` — learned renames suggest a fix and detect nothing

```bash
refcheck rules learn               # write this checkout's rules from git's rename history
refcheck rules show                # where they are, and every mapping in them
refcheck rules list                # every checkout with rules on this machine, marking the gone ones
refcheck rules clear               # delete this checkout's rules
refcheck rules clear /old/checkout # delete the rules of a checkout rules list marks gone
```

Learned rules feed only the **Possible matches** line under a broken `source` or
`bash` reference. That is why refcheck mentions them only when a finding came up
with no suggestion. To catch what a move left behind, reach for `--moves`. It
reads the change you are making, not history describing moves already
reconciled.

The rules land at `$XDG_STATE_HOME/refcheck/checkouts/<path>/rules.json`,
where `<path>` is the checkout's absolute path without its leading `/`: a
checkout at `/home/me/src/app` keeps them in
`checkouts/home/me/src/app/rules.json`. `~/.local/state` stands in for an unset
`$XDG_STATE_HOME`. The file is state: refcheck writes it and nobody edits it, so
`refcheck rules learn` is how it changes. A checkout that moved or was deleted
leaves its rules behind until `refcheck rules clear` names it. Rules files an
earlier release wrote under `refcheck/repos/` are moved here the first time
refcheck looks for rules.

A rules file that is there and does not parse is reported, never read as
empty. `refcheck rules show` exits 1 naming it, and a check prints a notice and
runs without it.

The user config's `[learn] time_window` sets how far back the history is read.
`refcheck config example user` prints the file with that key at its default,
and `refcheck config show` names where it is read from.

## Exclusions — history is skipped, and each repo names its own generated output

```bash
refcheck config show                          # every exclusion in force, and the layer that set it
refcheck check --exclude "build/reports/**"   # one more pattern, for one run
refcheck check --test-mode                    # read the recorded fixtures too
```

The built-in list holds what is true of any repository: version control and
dependency directories, tool caches, compiled Python files, Cargo's build
directory (a `target` beside a `Cargo.toml`), any directory named `site`, logs,
changelogs, backups, coverage output, and recorded fixtures (`fixtures/`,
`testdata/`, `docs/archive/`). A documentation build writes its output to
`site`. The name is skipped at every depth, so source kept under one is not read
either. Most of the list records what a path *was*. A changelog entry naming the old location is correct rather
than stale. A captured tool output names every file that existed when it was
taken. It is fixed by re-running the tool, never by editing. A file with a NUL
byte near its start is binary and is skipped, the heuristic git uses. A
symlinked directory is not followed.

Which of *this* repo's directories hold generated output is a fact only the repo
knows. It says so in `.refcheck.toml` at its root, which
`refcheck config example repo` starts:

```toml
[scan]
exclude = ["build/reports/**", "*.snapshot.json"]
```

Patterns are globs matched against the repo-relative path, and `**` crosses
directory separators. They add to the built-in list rather than replacing it. A
test-report directory that records a node ID per test is the usual case.
Deleting a test file reports one miss per report that ever ran it, and the count
grows with every run.

refcheck reads the nearest `.refcheck.toml` at or above the directory it runs
in, and stops at the git root. A checkout never inherits the config of whatever
encloses it.

A config file that is not TOML, or that holds a table, key or type refcheck does
not read, stops the run with exit 2 and names what it found.
`refcheck config example repo` and `refcheck config example user` print every
key each file takes. A swept repo whose config fails this way is listed as unread, which fails the
sweep. Read on the defaults instead, it would report what it declared excluded.

## Development

```bash
uv run pytest
```

The suite also runs as a pre-commit hook on any commit staging a file that a
test imports or reads. The CLI tests run the `refcheck` beside the interpreter
that runs pytest. Under `uv run` that is the editable install in `.venv`. Where
no `refcheck` sits there, `pytest` stops rather than testing an installed
release.

The runtime dependencies are typer and
[pyselfupdate](https://github.com/datapointchris/pyselfupdate). Everything else
is the standard library.

This repo's own refcheck hook runs the release `.pre-commit-config.yaml` pins,
so a change to the checker does not check its own commit.
