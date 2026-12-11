"""IAM maintenance on a bundle's database, for hosts that hold a bundle and no project folder."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from tuvl.bundle import tasks

if TYPE_CHECKING:
    from sqlmodel.ext.asyncio.session import AsyncSession

    from tuvl.bundle.runtime import PreparedBundle


async def reset_admin(
    prepared: PreparedBundle,
    *,
    env: Mapping[str, str],
    email: str,
    password: str,
    resources: Mapping[str, Any] | None = None,
) -> list[str]:
    """Create *email* or recover it as an active administrator with *password*; returns its role names.

    The password is validated by the IAM rules before anything is written. Raises the
    ``tuvl.core.auth.iam_service`` errors (``IamError``) for a rule it breaks, and the errors of
    :func:`tuvl.bundle.tasks.run` when the bundle cannot start or reach its datasource.
    *resources* is passed to ``PreparedBundle.start`` (see :func:`tuvl.bundle.tasks.run`).
    """

    async def task(session: AsyncSession) -> list[str]:
        from tuvl.core.auth import iam_service

        _user, roles = await iam_service.reset_admin(session, email=email, password=password)
        return roles

    return await tasks.run(prepared, env=env, task=task, resources=resources)
