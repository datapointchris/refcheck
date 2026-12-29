"""The shape of the command surface: `check`, the `config` and `rules` namespaces and `update`.

Self-update is a subcommand rather than a flag for the same reason `check` is
a verb: it does work of its own and modifies none of the others, and
`--update` would read as a modifier of whichever command it sat on. Bare
`refcheck` runs `check`, the one read the tool exists for, and every flag of the
scan stays on `check`.
"""

import re
import shlex
import subprocess
from pathlib import Path

import pytest
import typer
import yaml

from refcheck.main import ScanFlagOutsideCheck
from refcheck.main import app

REPO = Path(__file__).parent.parent

# Rich styles the help, and whether it does depends on the terminal it thinks it
# has: a local run pipes into a non-tty and gets plain text, while CI forces
# color on. So `Usage: refcheck` arrives with escape sequences between the two
# words, and `--check` arrives with them between the dashes and the name.
ANSI = re.compile(r'\x1b\[[0-9;]*m')


def run(*args, cwd=None) -> subprocess.CompletedProcess:
    result = subprocess.run(['refcheck', *args], capture_output=True, text=True, cwd=cwd)
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        ANSI.sub('', result.stdout),
        ANSI.sub('', result.stderr),
    )


@pytest.mark.parametrize('args', [('check',), ()], ids=['check', 'bare'])
def test_check_and_bare_refcheck_scan(tmp_path, args):
    (tmp_path / 'run.sh').write_text('#!/usr/bin/env bash\nsource lib/gone.sh\n')

    result = run(*args, cwd=tmp_path)

    assert result.returncode == 1
    assert 'lib/gone.sh' in result.stdout


# A command printed for a person to run: in rich bold, a code span or single
# quotes in the source, or on a line of a shell fence in the README.
# A word running into a `/` or a `.` is a path argument, not a subcommand.
WORDS = r'((?: [a-z][\w-]*(?![\w/.-]))+)'
PRINTED_IN_SOURCE = re.compile(rf"(?:\[b\]|`|')refcheck{WORDS}")
SHELL_FENCE = re.compile(r'^```(?:bash|sh)\n(.*?)^```', re.MULTILINE | re.DOTALL)
PRINTED_IN_FENCE = re.compile(rf'^refcheck{WORDS}', re.MULTILINE)


def printed_commands():
    for source in sorted((REPO / 'src' / 'refcheck').glob('*.py')):
        for match in PRINTED_IN_SOURCE.finditer(source.read_text()):
            yield source.name, match.group(1).split()
    readme = (REPO / 'README.md').read_text()
    for fence in SHELL_FENCE.finditer(readme):
        for match in PRINTED_IN_FENCE.finditer(fence.group(1)):
            yield 'README.md', match.group(1).split()
    for match in PRINTED_IN_SOURCE.finditer(readme):
        yield 'README.md', match.group(1).split()


def test_every_command_it_prints_is_in_the_command_tree():
    """A hint naming a command that was renamed sends its reader to an error."""
    tree = typer.main.get_command(app)
    missing = []
    walked = 0
    for source, words in printed_commands():
        walked += 1
        command = tree
        for word in words:
            subcommands = getattr(command, 'commands', None)
            if subcommands is None:
                break
            if word not in subcommands:
                missing.append(f'{source}: refcheck {" ".join(words)}')
                break
            command = subcommands[word]

    assert walked > 20
    assert missing == []


def test_version_is_a_root_option(tmp_path):
    """It belongs to refcheck itself, so it answers without naming a command."""
    result = run('--version', cwd=tmp_path)

    assert result.returncode == 0
    assert result.stdout.startswith('refcheck ')


def test_the_pre_commit_hook_entry_fails_a_consumer_repo_holding_a_broken_source(tmp_path):
    """pre-commit runs the manifest's entry as argv in the consumer's root."""
    hooks = yaml.safe_load((REPO / '.pre-commit-hooks.yaml').read_text())
    (tmp_path / 'deploy.sh').write_text('#!/usr/bin/env bash\nsource lib/gone.sh\n')

    result = subprocess.run(shlex.split(hooks[0]['entry']), capture_output=True, text=True, cwd=tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr


def refusal(*args: str) -> Exception:
    """The usage error the root command raises for this call, before any command runs."""
    with pytest.raises(Exception) as refused:
        typer.main.get_command(app).main(list(args), prog_name='refcheck', standalone_mode=False)
    return refused.value


@pytest.mark.parametrize(
    ('args', 'corrected_call'),
    [
        pytest.param(('--moves-since', 'origin/main'), ['refcheck', 'check', '--moves-since', 'origin/main'], id='the whole call'),
        pytest.param(('--moves', 'rules', 'learn'), ['refcheck', 'check', '--moves'], id='only the flag beside a command'),
    ],
)
def test_a_scan_flag_at_the_root_names_the_call_under_check(args, corrected_call):
    """The scan flags belong to check, so refcheck refuses them and spells the call that runs them.

    With a command in the call, the rest of it is not all check's, so only the flag is moved.
    """
    refused = refusal(*args)

    assert isinstance(refused, ScanFlagOutsideCheck)
    assert (refused.exit_code, refused.corrected_call) == (2, corrected_call)


def test_a_flag_no_command_takes_gets_the_plain_refusal():
    refused = refusal('--no-such-flag')

    assert not isinstance(refused, ScanFlagOutsideCheck)
    assert getattr(refused, 'exit_code', None) == 2
