"""Integrity checks over a catalog's terms (spec R14)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime

from .models import Issue, Term, fold_text

CODES = (
    "band-mismatch",
    "duplicate-across-labels",
    "deny-listed-token",
    "short-token",
    "template-unresolved",
    "cross-rule-unknown-label",
    "expired-active",
)
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def placeholders(text: str) -> list[str]:
    """Names of ``{placeholder}`` slots in a template pattern."""
    return _PLACEHOLDER.findall(text)


def _band_mismatch(terms: list[Term], **_: object) -> list[Issue]:
    out = []
    for t in terms:
        for tag in sorted(t.tags):
            if tag.startswith("declared:") and tag[9:] in ("direct", "indicator", "oblique"):
                if t.band != tag[9:]:
                    out.append(Issue(
                        "band-mismatch", "error", (t.term_id,),
                        f"{t.text!r} ({t.label}) declared {tag[9:]} but weight {t.weight} is {t.band}",
                    ))
    return out


def _duplicates(terms: list[Term], **_: object) -> list[Issue]:
    groups: dict[tuple[str, str | None], list[Term]] = defaultdict(list)
    for t in terms:
        if t.kind == "literal":
            groups[(t.norm_text, t.lang)].append(t)
    return [
        Issue(
            "duplicate-across-labels", "warning", tuple(sorted(t.term_id for t in g)),
            f"{g[0].text!r} appears under labels {sorted({t.label for t in g})}",
        )
        for _, g in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))
        if len({t.label for t in g}) > 1
    ]


def _deny(terms: list[Term], deny_list: Iterable[str] = (), **_: object) -> list[Issue]:
    deny = {fold_text(d) for d in deny_list}
    return [
        Issue("deny-listed-token", "warning", (t.term_id,), f"{t.text!r} is on the deny list")
        for t in terms if t.kind == "literal" and t.norm_text in deny
    ]


def _short(terms: list[Term], **_: object) -> list[Issue]:
    return [
        Issue("short-token", "warning", (t.term_id,), f"{t.text!r} is a very short single word")
        for t in terms if t.kind == "literal" and len(t.text.split()) == 1 and len(t.text) <= 3
    ]


def _template_unresolved(terms: list[Term], **_: object) -> list[Issue]:
    groups = {(t.label, t.norm_text) for t in terms if t.kind == "synonym_group"}
    out = []
    for t in terms:
        if t.kind != "template":
            continue
        slots = (t.payload or {}).get("slots", {})
        missing = [
            p for p in placeholders(t.text) if p not in slots and (t.label, fold_text(p)) not in groups
        ]
        if missing:
            out.append(Issue(
                "template-unresolved", "error", (t.term_id,),
                f"template {t.text!r} has unresolved placeholders {missing}",
            ))
    return out


def _cross_unknown(terms: list[Term], **_: object) -> list[Issue]:
    by_label: dict[str, set[str]] = defaultdict(set)
    for t in terms:
        by_label[t.label].add(t.term_id)
    out = []
    for t in terms:
        if t.kind != "cross_rule":
            continue
        for lab in sorted((t.payload or {}).get("secondary_labels", {})):
            if not by_label.get(lab, set()) - {t.term_id}:
                out.append(Issue(
                    "cross-rule-unknown-label", "warning", (t.term_id,),
                    f"cross rule {t.text!r} names secondary label {lab!r} that has no other terms",
                ))
    return out


def _expired(terms: list[Term], now: datetime | None = None, **_: object) -> list[Issue]:
    assert now is not None
    return [
        Issue("expired-active", "info", (t.term_id,), f"{t.text!r} expired {t.expires_at} but is not swept")
        for t in terms if t.expires_at is not None and t.expires_at <= now
    ]


_RULES: dict[str, Callable[..., list[Issue]]] = {
    "band-mismatch": _band_mismatch,
    "duplicate-across-labels": _duplicates,
    "deny-listed-token": _deny,
    "short-token": _short,
    "template-unresolved": _template_unresolved,
    "cross-rule-unknown-label": _cross_unknown,
    "expired-active": _expired,
}


def run_checks(
    terms: list[Term], *, rules: Iterable[str] | None, deny_list: Iterable[str], now: datetime
) -> list[Issue]:
    """Run the selected rules (all when ``rules`` is None) over non-retired terms."""
    selected = list(CODES if rules is None else rules)
    unknown = [r for r in selected if r not in _RULES]
    if unknown:
        raise ValueError(f"unknown check codes {unknown}; known: {list(CODES)}")
    live = sorted((t for t in terms if t.status != "retired"), key=lambda t: t.term_id)
    issues: list[Issue] = []
    for code in CODES:
        if code in selected:
            issues.extend(_RULES[code](live, deny_list=deny_list, now=now))
    return issues
