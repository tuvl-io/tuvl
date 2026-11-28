"""Which model a task runs on: a tier from the step's engine, mapped to a model per coding agent.

The developer maps tiers once (`tuvl use agent claude --tier light=haiku --tier deep=opus`); an
unmapped tier uses the agent's own default model. A task that keeps failing moves up a tier.
"""

from __future__ import annotations

TIERS = ("light", "standard", "deep")

#: engines whose step is mostly filling in a full contract
_LIGHT = frozenset({"code", "tool", "pending"})
#: engines that need judgement: open-ended investigation or decision rules
_DEEP = frozenset({"loop", "decide"})
#: failed attempts after which a task moves up one tier
ESCALATE_AFTER = 2


def tier_for(engine: str, attempt: int = 1) -> str:
    base = 0 if engine in _LIGHT else 2 if engine in _DEEP else 1
    if attempt > ESCALATE_AFTER:
        base = min(base + 1, len(TIERS) - 1)
    return TIERS[base]


def parse(pairs: list[str]) -> dict[str, str]:
    """``["light=haiku", "deep=opus"]`` → ``{"light": "haiku", "deep": "opus"}``. Raises ValueError."""
    out: dict[str, str] = {}
    for pair in pairs:
        tier, sep, model = pair.partition("=")
        tier, model = tier.strip().lower(), model.strip()
        if not sep or tier not in TIERS or not model:
            raise ValueError(f"'{pair}': use TIER=MODEL with TIER one of {', '.join(TIERS)}")
        out[tier] = model
    return out


def model_for(
    engine: str, attempt: int, mapping: dict[str, str], explicit: str | None
) -> str | None:
    """The model for this attempt: an explicit ``--model`` wins, then the tier map, then the agent's default."""
    if explicit:
        return explicit
    return mapping.get(tier_for(engine, attempt))
