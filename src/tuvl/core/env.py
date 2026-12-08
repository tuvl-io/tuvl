"""The environment the engine reads its configuration from.

Directory-based commands use ``os.environ``. An embedding host (a bundle runtime) installs an
explicit mapping instead, so secrets reach the engine without ever being written to
``os.environ``. The mapping is process-wide: one installed environment at a time.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, overload
from urllib.parse import unquote, urlsplit

_installed: Mapping[str, str] | None = None
_host_mode = False
_secret_values: frozenset[str] = frozenset()
_declared_values: frozenset[str] = frozenset()
_from_env_files: set[str] = set()

#: Shorter values are not redacted from logs: they would match ordinary text.
_MIN_SECRET_LENGTH = 6


def environ() -> Mapping[str, str]:
    """The active environment: the installed mapping, else ``os.environ``."""
    return _installed if _installed is not None else os.environ


@overload
def get(name: str) -> str | None: ...
@overload
def get(name: str, default: str) -> str: ...
@overload
def get(name: str, default: None) -> str | None: ...
def get(name: str, default: str | None = None) -> str | None:
    return environ().get(name, default)


def load_env_file(path: Path) -> None:
    """Load a ``.env`` into ``os.environ`` (a variable already set wins), remembering what it added."""
    from dotenv import load_dotenv

    before = set(os.environ)
    load_dotenv(path, override=False)
    _from_env_files.update(set(os.environ) - before)


def from_env_file(name: str) -> bool:
    """Whether a ``.env`` (rather than the environment the process started with) supplied *name*."""
    return name in _from_env_files


def env_file_names() -> frozenset[str]:
    return frozenset(_from_env_files)


def own(name: str) -> str | None:
    """*name* from the environment the process started with; a value a project's ``.env`` added does not count."""
    return None if name in _from_env_files else os.environ.get(name)


def drop_env_file_values(prefix: str = "") -> None:
    """Take out of ``os.environ`` what a ``.env`` added, for settings a file in a directory must not
    supply (bundle keys, the environment of a served bundle)."""
    for name in [n for n in _from_env_files if n.startswith(prefix)]:
        os.environ.pop(name, None)
        _from_env_files.discard(name)


def installed() -> bool:
    return _installed is not None


def install(
    env: Mapping[str, str],
    *,
    secret_names: Iterable[str] = (),
    guessed_names: Iterable[str] = (),
) -> None:
    """Read configuration from *env* (a snapshot is taken) instead of ``os.environ``.

    *secret_names* are known secrets; *guessed_names* only look like secrets by name, so their
    values are kept out of logs, errors and traces but not taken out of data (see :func:`redact`).
    """
    global _installed, _secret_values, _declared_values
    if _installed is not None:
        raise RuntimeError("an environment is already installed in this process")
    snapshot = MappingProxyType(dict(env))
    _installed = snapshot
    passwords = list(_url_passwords(snapshot.values()))
    _declared_values = _values(snapshot, secret_names, passwords)
    _secret_values = _declared_values | _values(snapshot, guessed_names, [])


def _values(env: Mapping[str, str], names: Iterable[str], extra: list[str]) -> frozenset[str]:
    out: set[str] = set()
    for value in [env.get(name) or "" for name in names] + extra:
        if len(value) >= _MIN_SECRET_LENGTH:
            # as written, and as repr() escapes it inside an exception's text
            out.update({value, repr(value)[1:-1]})
    return frozenset(out)


def uninstall() -> None:
    global _installed, _secret_values, _declared_values
    _installed = None
    _secret_values = _declared_values = frozenset()


def _url_passwords(values: Iterable[str]) -> Iterable[str]:
    """Passwords inside connection URLs, whatever the variable holding one is called."""
    for value in values:
        if "://" not in value:
            continue
        try:
            password = urlsplit(value).password
        except ValueError:
            continue
        if password:
            yield password
            yield unquote(password)


def secret_values() -> frozenset[str]:
    """The installed environment's secret values, and the passwords in its URLs."""
    return _secret_values


def redact(value: Any, *, declared_only: bool = False) -> Any:
    """*value* with every secret value replaced by ``*****``, at any depth. Unchanged when no
    environment is installed. *declared_only* leaves the values only guessed to be secret, for data
    an agent works with (a guess such as ``SORT_KEY=created_at`` would change it)."""
    secrets = _declared_values if declared_only else _secret_values
    if not secrets:
        return value
    # longest first, so a secret that contains another is replaced whole
    return _replace(value, sorted(secrets, key=len, reverse=True))


def _replace(value: Any, secrets: list[str]) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "*****")
        return value
    if isinstance(value, Mapping):
        return {k: _replace(v, secrets) for k, v in value.items()}
    if isinstance(value, list | tuple):
        items = [_replace(v, secrets) for v in value]
        return items if isinstance(value, list) else tuple(items)
    # an exception or other object is rendered by whoever writes it out
    text = repr(value)
    return _replace(text, secrets) if any(s in text for s in secrets) else value


def enter_host_mode() -> None:
    """An embedding host supplies the environment: engine modules imported from now on do not
    read ``os.environ`` or ``.env`` when they load (``settings`` starts from its defaults)."""
    global _host_mode
    _host_mode = True


def host_mode() -> bool:
    return _host_mode
