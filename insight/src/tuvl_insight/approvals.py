"""Approvals for outward actions (deploy): a person approves one exact artefact, once, for a short time.

An approval is an ``action.approved`` ledger event naming the action, the target and the sha256 of
what will be sent. The gated command finds a matching, current approval, records ``action.consumed``
against it, and proceeds. A different artefact has a different digest, so it needs a new approval.
An approval counts only while the ledger verifies up to the head recorded outside the project
(:mod:`tuvl_insight.audit.ledger`): a line added by hand, a cut tail or a rewritten chain is refused.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

from tuvl_insight import audit

TTL_SECONDS = 30 * 60
SHORT = 12


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def short(digest: str) -> str:
    return digest[:SHORT]


def record(
    project: Path,
    action: str,
    digest: str,
    target: str,
    *,
    by: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return audit.append(
        project,
        "action.approved",
        command=f"approve {action}",
        entities=[short(digest)],
        detail=by,
        refs={
            "action": action,
            "digest": digest,
            "target": target,
            "expires": time.time() + TTL_SECONDS,
            **(extra or {}),
        },
    )


def ledger_trusted(project: Path) -> bool:
    from tuvl_insight.audit import ledger

    return ledger.recorded_head(project) is not None and ledger.verify(project).ok


def find(project: Path, action: str, digest: str, target: str) -> dict[str, Any] | None:
    """The newest current, unused approval for exactly this action, artefact and target.

    None when the ledger does not verify or no head is recorded for it.
    """
    if not ledger_trusted(project):
        return None
    events = audit.read_events(project)
    used = {
        e.get("refs", {}).get("approval")
        for e in events
        if e.get("kind") == "action.consumed" and e.get("result") == "ok"
    }
    now = time.time()
    for event in reversed(events):
        refs = event.get("refs", {})
        if (
            event.get("kind") == "action.approved"
            and event.get("result") == "ok"
            and refs.get("action") == action
            and refs.get("digest") == digest
            and refs.get("target") == target
            and float(refs.get("expires", 0)) > now
            and event.get("id") not in used
        ):
            return event
    return None


def consume(project: Path, approval: dict[str, Any]) -> None:
    refs = approval.get("refs", {})
    audit.append(
        project,
        "action.consumed",
        command=str(refs.get("action", "")),
        entities=[short(str(refs.get("digest", "")))],
        refs={"approval": approval.get("id"), "target": refs.get("target")},
    )
