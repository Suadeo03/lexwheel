"""YAML parsing and writing: native lexwheel format and Unsaid dictionaries (spec R12, R13)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from .errors import ImportFormatError
from .models import Term, to_utc

NATIVE_VERSION = 1
UNSAID_FILES = ("domain_phrases.yaml", "domain_phrases_semantic.yaml", "domain_phrases_cross.yaml")
NEUTRAL_WEIGHT = 0.5  # synonym groups and anchors carry no weight in Unsaid (decision D24)
UNSAID_LANG = "en"


def _load(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise ImportFormatError(f"{path}: invalid YAML: {exc}") from exc


def parse_native(path: Path) -> list[dict[str, Any]]:
    """Read a native lexwheel YAML file into add-kwargs dicts (plus ``status``)."""
    doc = _load(path)
    if not isinstance(doc, dict) or doc.get("lexwheel") != NATIVE_VERSION:
        raise ImportFormatError(f"{path}: missing or unsupported 'lexwheel: {NATIVE_VERSION}' header")
    entries = doc.get("terms")
    if not isinstance(entries, list):
        raise ImportFormatError(f"{path}: 'terms' must be a list")
    allowed = {"text", "label", "weight", "lang", "tags", "expires_at", "kind", "flags",
               "notes", "payload", "status", "term_id"}
    out = []
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            raise ImportFormatError(f"{path}: terms[{i}] must be a mapping")
        extra = set(e) - allowed
        missing = {"text", "label", "weight"} - set(e)
        if extra or missing:
            raise ImportFormatError(
                f"{path}: terms[{i}] unknown keys {sorted(extra)} / missing {sorted(missing)}"
            )
        status = e.get("status", "active")
        if status not in ("active", "declining", "retired"):
            raise ImportFormatError(f"{path}: terms[{i}] invalid status {status!r}")
        item = {k: v for k, v in e.items() if k not in ("term_id", "status")}
        item["status"] = "retired" if status == "retired" else "active"
        out.append(item)
    return out


def _need(cond: bool, path: Path, where: str, what: str) -> None:
    if not cond:
        raise ImportFormatError(f"{path}: {where}: {what}")


def _unsaid_phrases(path: Path) -> list[dict[str, Any]]:
    doc = _load(path)
    _need(isinstance(doc, dict), path, "top level", "expected domain mapping")
    out = []
    for domain, buckets in doc.items():
        _need(isinstance(buckets, dict), path, str(domain), "expected bucket mapping")
        for bucket, entries in buckets.items():
            _need(bucket in ("direct", "indicator", "oblique"), path, str(domain),
                  f"unknown bucket {bucket!r}")
            _need(isinstance(entries, list), path, f"{domain}.{bucket}", "expected a list")
            for e in entries:
                _need(isinstance(e, dict) and "phrase" in e and "weight" in e, path,
                      f"{domain}.{bucket}", f"bad entry {e!r}")
                out.append({
                    "text": str(e["phrase"]), "label": str(domain), "weight": e["weight"],
                    "lang": UNSAID_LANG, "tags": {f"declared:{bucket}"},
                    "flags": {"excluded"} if e.get("excluded") else set(),
                    "status": "retired" if e.get("retired") else "active",
                })
    return out


def _unsaid_semantic(path: Path) -> list[dict[str, Any]]:
    doc = _load(path)
    _need(isinstance(doc, dict), path, "top level", "expected domain mapping")
    out = []
    for domain, body in doc.items():
        _need(isinstance(body, dict), path, str(domain), "expected mapping")
        for name, values in (body.get("synonyms") or {}).items():
            _need(isinstance(values, list), path, f"{domain}.synonyms.{name}", "expected a list")
            out.append({"text": str(name), "label": str(domain), "weight": NEUTRAL_WEIGHT,
                        "kind": "synonym_group", "lang": UNSAID_LANG,
                        "payload": {"values": [str(v) for v in values]}})
        for t in body.get("templates") or []:
            _need(isinstance(t, dict) and "pattern" in t and "weight" in t, path,
                  f"{domain}.templates", f"bad entry {t!r}")
            tags = {f"declared:{t['strength']}"} if t.get("strength") else set()
            out.append({"text": str(t["pattern"]), "label": str(domain), "weight": t["weight"],
                        "kind": "template", "lang": UNSAID_LANG, "tags": tags})
        for a in body.get("anchors") or []:
            out.append({"text": str(a), "label": str(domain), "weight": NEUTRAL_WEIGHT,
                        "kind": "anchor", "lang": UNSAID_LANG})
    return out


def _unsaid_cross(path: Path) -> list[dict[str, Any]]:
    doc = _load(path)
    _need(isinstance(doc, dict) and isinstance(doc.get("cross_domain_patterns"), list), path,
          "top level", "expected 'cross_domain_patterns' list")
    out = []
    for p in doc["cross_domain_patterns"]:
        _need(isinstance(p, dict) and {"id", "trigger_phrases", "primary_domain", "weight"} <= set(p),
              path, "cross_domain_patterns", f"bad pattern {p!r}")
        sec_w = p.get("secondary_weight", round(p["weight"] * 0.7, 4))
        out.append({
            "text": str(p["id"]), "label": str(p["primary_domain"]), "weight": p["weight"],
            "kind": "cross_rule", "lang": UNSAID_LANG,
            "notes": " ".join(str(p["description"]).split()) if p.get("description") else None,
            "payload": {
                "triggers": [str(x) for x in p["trigger_phrases"]],
                "co_occurring": [str(x) for x in p.get("co_occurring_phrases") or []],
                "requires_both": bool(p.get("requires_both", False)),
                "secondary_labels": {str(d): sec_w for d in p.get("secondary_domains") or []},
            },
        })
    return out


def parse_unsaid(path: Path) -> list[dict[str, Any]]:
    """Read Unsaid dictionaries: a directory holding all three files, or one of them."""
    parsers = dict(zip(UNSAID_FILES, (_unsaid_phrases, _unsaid_semantic, _unsaid_cross), strict=True))
    if path.is_dir():
        out: list[dict[str, Any]] = []
        for name, parser in parsers.items():
            f = path / name
            if not f.is_file():
                raise ImportFormatError(f"{path}: missing Unsaid file {name}")
            out.extend(parser(f))
        return out
    if path.name not in parsers:
        raise ImportFormatError(f"{path}: not an Unsaid dictionary file (expected one of {UNSAID_FILES})")
    return parsers[path.name](path)


def _fmt_expiry(value: datetime) -> str:
    v = to_utc(value)
    if v.time() == datetime.min.time():
        return date(v.year, v.month, v.day).isoformat()
    return v.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def dump_native(path: Path, terms: Iterable[Term]) -> None:
    """Write terms in the native format, sorted by label, text, lang."""
    rows = []
    for t in sorted(terms, key=lambda t: (t.label, t.text, t.lang or "")):
        row: dict[str, Any] = {"text": t.text, "label": t.label, "weight": t.weight}
        if t.kind != "literal":
            row["kind"] = t.kind
        if t.lang:
            row["lang"] = t.lang
        if t.tags:
            row["tags"] = sorted(t.tags)
        if t.expires_at:
            row["expires_at"] = _fmt_expiry(t.expires_at)
        if t.flags:
            row["flags"] = sorted(t.flags)
        if t.notes:
            row["notes"] = t.notes
        if t.payload is not None:
            row["payload"] = t.payload
        row["status"] = t.status
        row["term_id"] = t.term_id
        rows.append(row)
    text = yaml.safe_dump(
        {"lexwheel": NATIVE_VERSION, "terms": rows}, sort_keys=False, allow_unicode=True, width=100
    )
    path.write_text(text, encoding="utf-8")
