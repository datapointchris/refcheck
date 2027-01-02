# refcheck

refcheck finds what a move, a rename or a deletion left behind. That covers a
`source` or `bash` target that does not resolve, an old path still named
after a move, and an old tool, subcommand, flag or variable name. It ships as a
pre-commit hook. With `--moves`, the hook reads the staged renames and
deletions out of git and asks what still names each old path.

## A run that covered less than it was handed fails

A false clean is worse than a false positive, because it certifies the rot.
Every path the walk cannot read goes through `note_unreadable` and fails the
run with exit 1. A directory named on the command line and not there exits 2.
Walking it would pass every check over nothing. A path or filter that leaves
no file to read exits 2 the same way. Each check counts what it reads into
`files_scanned` through `scanning`. A range git cannot diff raises
`UnreadableChange` and exits 2 rather than reading as no moves. A sweep that
could not reach a listed repo prints no tick (`SweepResult.unreached`).

These are not shortfalls, and counting one fails a run that missed nothing:

- **A subtree the exclusions skip.** `_descend` prunes it during the walk, so
  an unreadable `node_modules` never reaches `note_unreadable`.
- **A path deleted between the walk and the read.** Nothing is left in it to
  miss.
- **A file that is not UTF-8.** Its bytes arrived. Naming every binary would
  bury the findings.
- **A registry entry whose path is a web address.** A service keeps it, so no
  disk holds a file of it. `registry.load` leaves it out.

Retired repos are the one deliberate skip in a sweep. In `print_results`, each
block runs on its own condition and none returns early. A run can be clean,
have set hits aside and have failed to read a path, all at once.

## The tool is worth exactly its false-positive rate

Most built-in exclusions in `scan_scope.py` and guards in `checker.py` carry a
comment naming the measured false positive that put them there. A new one
carries its incident the same way.

Documentation context widens the guards and never skips the line.
`documents_rather_than_runs` counts markdown, a `#` comment and an
`echo`/`printf` line as documentation. There, a placeholder stem is skipped. A
path whose leading directory the repo lacks is read as another project's tree
(`describes_another_tree`). A documented path under a directory the repo still
has is still reported, because that is the stale reference worth catching. A
leading `./` changes nothing there. A path that starts with `../` is skipped.

A false-positive fix and a blindness look identical on paths that resolve. A
test of a new guard pairs the case that goes quiet with the case that must
still fire.

## Each question judges a hit by different evidence

`ReferenceChecker` holds every judgment about one tree. `sweep.py` builds one
per listed repo. `names.py` holds the name shapes, `moves.py` reads git,
`github_urls.py` reads a GitHub URL as a listed repo's file, and `main.py`
decides which questions a run asks. `json_documents.py` builds what every
`--json` flag prints, with one version constant per schema. The files under
`schemas/` are the published shapes, so a change to a builder is a change to
its schema.

- **`source` and `bash` targets** resolve through `anchor`. A `~` path hangs
  off home, an absolute path is itself, and anything else hangs off the repo
  root. `resolves` also accepts a `~/` path when a file in the repo ends in the
  same segments, because a CI runner's home holds nothing the repo deploys.
  These checks read markdown and every file `kind_of_file` reads as shell
  (`declares_shell`). A file with no suffix is opened for its shebang, and is
  read only when that names a shell.
- **`--pattern` and `--moves` in this tree** widen each hit to its whole path
  token (`_resolved_hits`). A token that resolves on disk is set aside and
  listed, never reported. A substring cannot tell a stale reference from a
  longer correct path. A hit standing alone as its whole token is reported. A
  hit that opens a longer token is resolved like any other. A hit is dropped
  when path characters run unbroken from it back to a colon, as they do in a
  URL's path. After a `?`, `=`, `#`, `@` or `%` in a URL, a hit is judged as an
  ordinary path (`_path_tokens_around`). The rename record `--moves` carries
  decides only which set-aside hits are listed, never what is reported.
- **A GitHub URL into this tree** is read through `_own_github_paths_gone`.
  The repo is the GitHub repo that `origin`'s configured URL names
  (`github_urls.own_repo`), read on the first line holding a GitHub URL. A URL
  at the default branch is reported when the path it names is not in the
  tree. `--moves` asks its bare filenames here and nowhere else in this tree
  (`bare_names`), and only as the URL's whole path. Every `check_patterns` run
  asks it, so the `--pattern` sweep asks each repo about its own links.
- **`--pattern` with `--registry`** asks every other listed repo what it asks
  this tree (`patterns_across_repos`). Each repo runs `check_patterns` with the
  registry's `ListedRepos`, and so does this tree. The resolver drops every hit
  inside a URL, so `ListedRepos` is what reads a GitHub URL into another listed
  repo. The sweep skips what the local run read, and that tree's copy in a
  worktree's main checkout (`read_here`). The `--name` sweep skips the same.
- **`--moves` with `--registry`** reports a hit in another repo only when the
  path it names sits inside a listed repo and is not there
  (`_reaches_a_gone_path_in`). git chose those paths, bare basenames among
  them, and this rule is what makes a bare basename safe to sweep. The repo
  the paths moved in is always a listed repo, under its directory's name where
  the registry omits it. Whether its path is gone is asked of the change's
  checkout (`MovedIn`), because a linked worktree's main checkout still holds
  what the change moved. A
  relative token spelling a moved path counts only where its block names that
  repo (`_names_a_moved_path`). A GitHub URL reaches the listed repo whose
  entry's `owner` and `name` match its own, and counts only where its ref is
  that repo's default branch (`github_urls.py`). A move lands there, so
  another branch, a sha or a tag names a tree the move leaves alone. An
  entry's `owner` is never defaulted from the registry's top-level `owner`.
- **`--name`** resolves nothing. The shape is the whole judgment, and the
  shapes that count depend on whether the line is prose, shell or code
  (`NameShapes.names_it`). Shell is what a file declares by suffix or shebang,
  never the fallback (`kind_of_file`). A markdown file's frontmatter reads as
  code. A hyphenated name counts as a whole word on every line. So does an
  environment variable with an underscore, and a code identifier such as
  `OldName` or `old_name`. Any other tool's name in running
  prose is matched only as a possessive with no determiner ahead of it.

In markdown, a fence tagged with another language is never read as shell. An
untagged fence is shell.

A bare filename is too generic to be evidence inside one repo, so `--moves`
drops it there. The sweep asks it anyway, because an absolute path settles it.
An old filename cited alone is asked only with `--registry`. It is asked only
once no file in this tree or a listed repo holds that name (`held_filenames`).

Learned rules detect nothing. They feed only the "Possible matches" line under
a broken `source` or `bash` reference.

## Every external effect has one door

Anything that leaves the process goes through one named function, and every
caller uses it. That function is where a timeout, an environment change or a
test stub attaches, once.

- **git** runs only through `git.run`. Each caller decides what a failure
  means for its own question. No other module imports `subprocess` to run a
  program. ruff's TID251 refuses a process start outside `git.py` and the
  test files `pyproject.toml` names one by one.
- **Which repository holds a path** is answered only by `repository.root`,
  which looks for the `.git` entry git's own discovery looks for. It needs no
  process, and inside a hook it answers about the directory asked rather than
  the repository `GIT_DIR` names.
- **The one file refcheck writes** is the rules file, at the path
  `rules.get_rules_path` gives. `rules.write_rules` replaces it whole through a
  temporary file, `rules.clear_rules` deletes it, and
  `rules._adopt_the_earlier_layout` moves an earlier release's copy into place.
  Every other file is read.
- **The terminal** gets every report line and message through
  `output.print_plain`, which strips control sequences. A scanned file, a file
  name, a config key and git's stderr can each hold one. Findings and the
  `--json` document keep the text as it was read.
- **The network** is reached only by pyselfupdate: the `update` command and
  the once-a-day release check `notify` runs at a terminal. Importing
  pyselfupdate loads the HTTP and TLS stack, so it is imported inside those two
  paths and `selfupdate.update_config`, never at the top of a module.

## Existence and containment take different forms of one path

The existence test asks the kernel about the path as written. That is the path
a program reading the line would open. The containment test compares
`os.path.realpath` forms on both sides, the token and every repo home.
Flattening before the existence test reports a file that is on disk. Comparing
an unwalked path places a real file outside the repo holding it.
`ReferenceChecker.root_dir` stays as given, because every file the walk yields
is built from it. `physical_root` is the walked-out copy.

The repo maps split the same way. `homes_by_path` and `homes_by_name` hold
every listed repo on disk, retired ones included. A live repo's path into a
retired one is still broken, and the fix lands in the live repo. The walk list
drops retired repos. A repo absent from this machine is in neither map, since
every reference into it would hit. `homes_by_name` is built on its own rather
than inverted, because two declared paths can resolve to one directory.

A token shaped `<repo-name>/path` names another repo only when the scanned
repo has no directory of that first segment (`_is_this_repos_own`). Registry
names and ordinary directory names such as `docs` collide constantly.

Every narrowing flag reaches every swept repo. Each swept repo still reads its
own `.refcheck.toml`. The registry is always named with `--registry`. The tool
never discovers one, because one machine's registry lists a different set of
repos from another's.

## Exclusions match two ways and prune during the walk

`ScanScope` in `scan_scope.py` decides what a scan reads. `BUILTIN_LAYERS`
there is the one list of built-in exclusions: the checker builds its scope from
it, `config show` prints it, and the sweep's filename index skips each
directory it excludes whole. A layer that a list cannot hold carries its
predicate as `excludes_directory`, and every walk applies it from there.
`_matches_exclusion` reads every pattern two ways, `Path.match`'s and
`fnmatch`'s. Each way is compiled once into one alternation, because every
file the walk yields is asked against every pattern. `Path.match` is
right-anchored, which fits `*.log` and `CHANGELOG.md`. It reads `**` as one
component. Alone, it lets `build/reports/**` exclude `build/reports/top.json`
and scan `build/reports/a/b.json`. `fnmatch` over the POSIX path covers
subtrees. `should_skip_directory` matches a subtree pattern with a trailing
slash, so `build/**` prunes `build` itself.

The built-in list holds what is true of any repository: version control and
dependency directories, tool caches, compiled Python files, Cargo's build
directory, any directory named `site`, logs, changelogs, backups, coverage
output and recorded fixtures. A documentation build writes to `site`, and the
name is skipped at every depth. Most of the list records what a path was, so a
hit there is history. A directory one repo generates belongs in
that repo's `.refcheck.toml`, never in the built-ins. `find_repo_config` stops
at the git root, so a checkout never inherits an enclosing tree's config.

## The suite runs inside a git hook

`task test` runs the suite (`uv run pytest`). `task --list` shows the rest:
`setup`, `lint`, `format`, `typecheck` and `build`.

pre-commit runs `uv run pytest` on any commit staging a file a test imports or
reads. The pytest hook's `files:` pattern in `.pre-commit-config.yaml` lists
them. Git
exports `GIT_DIR` and `GIT_INDEX_FILE` to its hooks. Both outrank directory
discovery. Left in place, a fixture's `git init` reinitializes the repository
being committed, and its `git add` replaces that repository's index. The
session fixture `detached_from_the_calling_git` in `tests/conftest.py` strips
every `GIT_` and `PRE_COMMIT_` variable. `tests/test_suite_isolation.py` holds
it in place.

- **The CLI tests run `refcheck` from `PATH`, and the build under test is
  first on it.** The session fixture `refcheck_under_test` puts the bin
  directory beside the interpreter ahead of the rest. A `pytest` with no
  refcheck there stops rather than testing an installed release.
- **Fixtures build their trees under `tmp_path`, with `HOME` pointed there.**
  A test reading a directory on the machine makes its result a property of
  that machine. A check and every rules command may write under the state
  directory, so the autouse `config_follows_home` gives each test a HOME of
  its own and unsets `$XDG_CONFIG_HOME` and `$XDG_STATE_HOME`, which would
  otherwise outrank it.
- **A fixture or docstring names a placeholder tool, never a real one.** A real
  tool's old name written here is a hit in every cross-repo sweep for that
  rename.
- **A test must fail when its fix is reverted.** A test can pass for a reason
  other than the one it names. A fixture line two patterns match tests only
  the first. An assertion its caller's filter already satisfies tests nothing.

## This repo is checked by a released refcheck

The refcheck hook in `.pre-commit-config.yaml` runs the release that file pins,
fetched from GitHub. A change to the checker does not check its own commit.

That hook reads this repo's markdown, the README included. A `source` or `bash`
example in prose or a shell fence is checked like code. An illustrative path
in one uses a leading directory this repo lacks, such as `scripts/`, so the
leading-directory guard reads it as another project's tree. A sample of
refcheck's own output goes in a `text` fence, which is never read as shell.

`.pre-commit-config.yaml`, `validate.yml` and the tool configs whose first line
is a marker comment are generated outside this repo. Only their `# > custom:`
sections are this repo's, and the pytest hook lives in one. In
`pyproject.toml`, the tool keys the managed-key record lists belong to the same
generator.

## Releases come from commits on main

`release.yml` runs `validate.yml` and then python-semantic-release, through a
shared reusable workflow. There is no changelog file. Release notes live in the
GitHub release body. The release tag is the version: hatchling reads it through
uv-dynamic-versioning at build time, and `refcheck --version` reads the
installed metadata through `importlib.metadata`. The read goes through
`hatch_build.py`, which removes every `GIT_` variable first. pre-commit builds
the hook inside a commit, where git exports the committing repo's `GIT_DIR`,
and git would otherwise describe that repo. `tests/test_build_version.py`
builds the wheel with each variable pointed at another repo.

The release rewrites the `rev:` line in the README's pre-commit example, so
that pin is never bumped by hand. A consumer pins a rev, so a change to
`.pre-commit-hooks.yaml` reaches nobody until they bump. A test in
`tests/test_commands.py` runs the hook's entry against a broken `source`, so
an entry the CLI no longer accepts fails the suite.

The hook sets `pass_filenames: false` and `always_run: true`. A reference
breaks in the file that was not edited, so a scan of the staged files would
miss the whole class of bug.

## Each runtime dependency does one job the standard library cannot

`[project] dependencies` in `pyproject.toml` is the list. The hook's
`language: python` builds a virtualenv in every consumer, so each one is
installed wherever the hook runs.

- **Typer** builds the command tree: the `config` and `rules` namespaces, the
  help panels, and the shared `--json` option. argparse needs subparsers and
  hand-written help groups for the same surface.
- **pyselfupdate** is the `update` command and the once-a-day release check.
  The network code and the install's step order live in that library rather
  than in this one.

## Typer's private Click is imported on purpose

`main.py` imports `Context`, `NoSuchOption` and `TyperGroup` from
`typer._click` and `typer.core`. Typer bundles its own copy of Click. It
exports no public path to these names, so a Typer upgrade can move them.
`RootGroup` uses them to answer a `check` flag given at the root with the call
that runs it.
