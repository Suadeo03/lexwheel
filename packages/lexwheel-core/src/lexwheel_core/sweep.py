"""Retirement rules as pure functions (spec R7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import Term, Transition


@dataclass(frozen=True)
class RetirementPolicy:
    """Thresholds that drive ``sweep``."""

    inactivity_days: int
    declining_days: int
    decay_factor: float
    recovery_min_matches: int


def decide(
    term: Term, now: datetime, matches_since_status_change: int, policy: RetirementPolicy
) -> Transition | None:
    """Return the one transition a non-retired term undergoes at ``now``, or None.

    Order: expiry, recovery, retire, decline. The first rule that applies wins.
    """
    if term.status == "retired":
        return None

    def move(to: str, reason: str, weight: float) -> Transition:
        return Transition(
            term_id=term.term_id, from_status=term.status, to_status=to,  # type: ignore[arg-type]
            reason=reason, at=now, weight_before=term.weight, weight_after=weight,
        )

    if term.expires_at is not None and term.expires_at <= now:
        return move("retired", "expired", term.weight)
    if term.status == "declining":
        if matches_since_status_change >= policy.recovery_min_matches:
            return move("active", "recovered", term.original_weight)
        if now - term.status_changed_at > timedelta(days=policy.declining_days):
            return move("retired", "inactive", term.weight)
        return None
    if term.expires_at is None:
        last = term.last_matched_at or term.created_at
        if now - last > timedelta(days=policy.inactivity_days):
            return move("declining", "inactive", round(term.original_weight * policy.decay_factor, 4))
    return None
