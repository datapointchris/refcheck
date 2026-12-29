"""The repos on this machine, read from a registry the caller names.

refcheck never goes looking for this file. The path arrives as `--registry`,
because a check is two halves — the code measuring and the thing measured — and
resolving the second from a variable or a `$HOME` path measures whatever the
environment answers at that moment. One machine's registry lists one set of
repos and another's lists a different set, so the subject is named at the call
site and the sweep reads what it was handed.
"""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

# A scheme and `://`, as RFC 3986 spells the start of a URL.
WEB_ADDRESS = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*://')


# The shape `load` reads, for every error and help line that has to name it.
REGISTRY_SHAPE = 'a JSON array of objects that each name a "path", or an object holding that array under "repos" or "stores"'


class RegistryError(Exception):
    """The named registry is not a registry, said so it can be acted on.

    `unusable` holds why each entry could not be read, where entries were the
    reason no repo was left.
    """

    def __init__(self, message: str, unusable: list[str] | None = None):
        super().__init__(message)
        self.unusable = unusable or []


@dataclass(frozen=True)
class Repo:
    """One repo the registry lists, at the path this machine keeps it.

    `owner` is the GitHub account the repo lives under, where its own entry
    declares one. Without it, no GitHub URL is read as naming this repo. A
    registry's top-level `owner` is never read as an entry's, because another
    reader may give that key a meaning of its own.
    """

    name: str
    path: Path
    status: str
    owner: str | None = None

    @property
    def is_swept(self) -> bool:
        """A retired repo is not going to be edited, so a finding in one is noise.

        Dormant is not the same thing and is swept: dormant work gets picked up,
        and a reference that broke while it was quiet is exactly what nobody
        would otherwise find. Visibility decides nothing — a private repo's
        broken reference is as broken as a public one's.
        """
        return self.status != 'retired'

    @property
    def is_on_disk(self) -> bool:
        return self.path.is_dir()


@dataclass(frozen=True)
class Registry:
    """What a registry file listed, and what in it could not be read.

    An entry naming no path is a third outcome beside the repos that were fine
    and the ones that were not, so it travels rather than being dropped where
    nothing can count it. Six entries of which four are unusable would otherwise
    sweep two repos and print a tick, and the caller has no way to tell that
    from a machine holding two.
    """

    repos: list[Repo]
    unusable: list[str]


def load(registry_path: Path) -> Registry:
    """Every repo the registry lists, minus the paths it excludes itself.

    A registry is a bare array of entries, or an object holding them under
    `repos` or `stores`. `exclude_paths` is the registry's own declaration of
    what it keeps but does not own — third-party clones read for reference — so
    it is applied here rather than left to a flag. An entry whose path is a web
    address is a service, which keeps no file on any disk, so it is left out
    rather than counted as a directory the sweep could not read.
    """
    try:
        document = json.loads(registry_path.read_text(encoding='utf-8'))
    except FileNotFoundError as error:
        raise RegistryError(f'{registry_path} does not exist') from error
    except OSError as error:
        raise RegistryError(f'cannot read {registry_path}: {error.strerror or error}') from error
    except json.JSONDecodeError as error:
        raise RegistryError(f'{registry_path} is not valid JSON: {error}') from error

    if isinstance(document, dict):
        entries = document.get('repos', document.get('stores'))
        excluded = [expand(path) for path in document.get('exclude_paths', [])]
    else:
        entries = document
        excluded = []

    if not isinstance(entries, list):
        raise RegistryError(f'{registry_path} holds no list of repos')

    repos = []
    unusable = []
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            unusable.append(f'entry {position} is a {type(entry).__name__}, not an object')
            continue
        if not entry.get('path'):
            unusable.append(f'{entry.get("name") or f"entry {position}"} names no path')
            continue
        if WEB_ADDRESS.match(entry['path']):
            continue
        path = expand(entry['path'])
        if any(path == home or path.is_relative_to(home) for home in excluded):
            continue
        owner = entry.get('owner')
        repos.append(
            Repo(
                name=entry.get('name') or path.name,
                path=path,
                status=entry.get('status', ''),
                owner=owner if isinstance(owner, str) else None,
            )
        )

    if not repos:
        if unusable:
            raise RegistryError(f'{registry_path} names no repo refcheck can read: {"; ".join(unusable)}', unusable)
        raise RegistryError(f'{registry_path} names no repos')

    return Registry(repos=repos, unusable=unusable)


def load_all(registry_paths: list[Path]) -> Registry:
    """Every repo the named registries list between them, each directory once.

    A machine declares its repos in one file and its content directories in
    another, and a rename reaches both. Merging here rather than at the call site
    keeps one directory from being walked twice when both files list it, which
    would report every finding in it twice. The first listing of a directory wins,
    so its name is the one the report uses.

    An unusable entry is prefixed with its file once there is more than one, since
    `entry 3 names no path` is otherwise ambiguous between them.
    """
    if len(registry_paths) == 1:
        return load(registry_paths[0])

    repos: list[Repo] = []
    unusable: list[str] = []
    seen: set[Path] = set()
    for registry_path in registry_paths:
        listed = load(registry_path)
        unusable.extend(f'{registry_path}: {description}' for description in listed.unusable)
        for repo in listed.repos:
            physical = Path(os.path.realpath(repo.path))
            if physical not in seen:
                seen.add(physical)
                repos.append(repo)

    return Registry(repos=repos, unusable=unusable)


# The defaults the XDG base-directory spec gives each variable when it is unset.
# A registry spelling `$XDG_DATA_HOME/...` means that directory on every machine,
# and expandvars leaves an unset variable as literal text, which names a relative
# path nothing holds.
XDG_DEFAULTS = {
    'XDG_CONFIG_HOME': '~/.config',
    'XDG_DATA_HOME': '~/.local/share',
    'XDG_STATE_HOME': '~/.local/state',
    'XDG_CACHE_HOME': '~/.cache',
}


def expand(path: str) -> Path:
    for variable, default in XDG_DEFAULTS.items():
        if not os.environ.get(variable):
            path = path.replace(f'${{{variable}}}', default).replace(f'${variable}', default)
    return Path(os.path.expandvars(os.path.expanduser(path)))
