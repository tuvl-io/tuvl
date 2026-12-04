"""The environment the engine reads its configuration from.

Directory-based commands use ``os.environ``. An embedding host (a bundle runtime) installs an
explicit mapping instead, so secrets reach the engine without ever being written to
``os.environ``. The mapping is process-wide: one installed environment at a time.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import overload

_installed: Mapping[str, str] | None = None
_host_mode = False
_secret_values: frozenset[str] = frozenset()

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


def installed() -> bool:
    return _installed is not None


def install(env: Mapping[str, str], *, secret_names: Iterable[str] = ()) -> None:
    """Read configuration from *env* (a snapshot is taken) instead of ``os.environ``."""
    global _installed, _secret_values
    if _installed is not None:
        raise RuntimeError("an environment is already installed in this process")
    snapshot = MappingProxyType(dict(env))
    _installed = snapshot
    _secret_values = frozenset(
        value
        for name in secret_names
        if len(value := snapshot.get(name) or "") >= _MIN_SECRET_LENGTH
    )


def uninstall() -> None:
    global _installed, _secret_values
    _installed = None
    _secret_values = frozenset()


def secret_values() -> frozenset[str]:
    """Values of the installed environment's secret variables, for log redaction."""
    return _secret_values


def enter_host_mode() -> None:
    """An embedding host supplies the environment: engine modules imported from now on do not
    read ``os.environ`` or ``.env`` when they load (``settings`` starts from its defaults)."""
    global _host_mode
    _host_mode = True


def host_mode() -> bool:
    return _host_mode
