"""The environment of a ``tuvl`` command that Insight or the dev server starts (a job, a project check).

The dev server's own environment holds the dev key (``TUVL_DEV_API_KEY``, which opens every ``/dev`` route
and is a superuser on the API in dev), and everything the project's ``.env`` loaded. A child gets neither
the dev server's credentials nor a copy of the ``.env``: the command reads the project's ``.env`` itself
(``-d`` / ``use_project``), so leaving those names out loses nothing and keeps them out of whatever the
command starts in turn. A list of named secrets is left out too, wherever they came from.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Credentials of the server and its stores; a ``tuvl`` command that needs one reads it from the project's .env.
SECRET_NAMES = frozenset(
    {
        "TUVL_SIGNING_KEY",
        "TUVL_SIGNING_KEY_FILE",
        "TUVL_OIDC_RSA_KEY",
        "TUVL_BUNDLE_DECRYPT_KEY",
        "TUVL_BUNDLE_SIGN_KEY",
        "TUVL_BOOTSTRAP_ADMIN_PASSWORD",
        "TUVL_IAM_PASSWORD",
        "TUVL_IAM_NEW_PASSWORD",
        "TUVL_CLIENT_TOKEN",
        "TUVL_NEST_ENTRY_SECRET",
        "TUVL_TOKEN",
        "POSTGRES_PASSWORD",
        "DATABASE_URL",
        "REDIS_PASSWORD",
        "REDIS_URL",
    }
)


def _from_env_file(project: Path) -> dict[str, str]:
    from dotenv import dotenv_values

    path = project / ".env"
    if not path.is_file():
        return {}
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def for_command(project: Path, **extra: str) -> dict[str, str]:
    """This process's environment without the dev key, named secrets, or what the project's ``.env`` supplied.

    ``TUVL_DEV_MODE`` stays: it is a mode, not a credential, and the commands read it.
    """
    from tuvl.core import env as runtime_env

    file = _from_env_file(project)
    loaded = runtime_env.env_file_names()
    kept: dict[str, str] = {}
    for name, value in os.environ.items():
        if name.startswith("TUVL_DEV_") and name != "TUVL_DEV_MODE":
            continue
        if name in SECRET_NAMES or name in loaded or file.get(name) == value:
            continue
        kept[name] = value
    return {**kept, **extra}
