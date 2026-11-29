"""Data models: Term, Transition, Change, Issue, ImportReport, plus normalisation helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_serializer,
    field_validator,
    model_validator,
)

Kind = Literal["literal", "template", "synonym_group", "anchor", "cross_rule"]
Status = Literal["active", "declining", "retired"]
Flag = Literal["excluded", "alert_on_negated"]
Band = Literal["direct", "indicator", "oblique"]
Severity = Literal["error", "warning", "info"]

KINDS: tuple[str, ...] = ("literal", "template", "synonym_group", "anchor", "cross_rule")
STATUSES: tuple[str, ...] = ("active", "declining", "retired")

_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]{0,63}$")
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
_CURLY = str.maketrans({"’": "'", "‘": "'"})
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def normalise_text(value: str) -> str:
    """Strip whitespace and replace curly apostrophes with ``'``."""
    return value.strip().translate(_CURLY)


def fold_text(value: str) -> str:
    """Identity form of text: normalised, lowercase, internal whitespace collapsed."""
    return " ".join(normalise_text(value).lower().split())


def normalise_lang(value: str) -> str:
    """Normalise a BCP 47 tag (``fr-ca`` -> ``fr-CA``, ``zh-hant`` -> ``zh-Hant``)."""
    value = value.strip()
    if not _LANG_RE.match(value):
        raise ValueError(f"invalid BCP 47 language tag: {value!r}")
    first, *rest = value.split("-")
    parts = [first.lower()]
    for sub in rest:
        if len(sub) == 4 and sub.isalpha():
            parts.append(sub.title())
        elif (len(sub) == 2 and sub.isalpha()) or (len(sub) == 3 and sub.isdigit()):
            parts.append(sub.upper())
        else:
            parts.append(sub.lower())
    return "-".join(parts)


def to_utc(value: datetime | date | str) -> datetime:
    """Coerce a datetime, date or ISO string to an aware UTC datetime.

    Dates without a time mean 00:00 UTC that day; naive datetimes are taken as UTC.
    """
    if isinstance(value, str):
        text = value.strip()
        try:
            value = date.fromisoformat(text) if len(text) == 10 else datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"invalid date or datetime: {value!r}") from exc
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    raise ValueError(f"invalid date or datetime: {value!r}")


def iso(value: datetime) -> str:
    """Format a datetime as fixed-width ISO 8601 UTC with ``Z`` (sorts lexicographically)."""
    return to_utc(value).strftime(TIME_FORMAT)


def parse_iso(value: str) -> datetime:
    """Parse the output of :func:`iso`."""
    return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=UTC)


def _str_list(value: Any, where: str) -> None:
    if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
        raise ValueError(f"{where} must be a list of strings")


def _validate_payload(kind: str, payload: dict[str, Any] | None) -> None:
    if kind in ("literal", "anchor"):
        if payload is not None:
            raise ValueError(f"{kind} terms take no payload")
    elif kind == "template":
        if payload is None:
            return
        if set(payload) - {"slots"} or not isinstance(payload.get("slots", {}), dict):
            raise ValueError('template payload must be {"slots": {name: [values]}}')
        for name, values in payload.get("slots", {}).items():
            _str_list(values, f"template slot {name!r}")
    elif kind == "synonym_group":
        if payload is None or set(payload) != {"values"}:
            raise ValueError('synonym_group payload must be {"values": [...]}')
        _str_list(payload["values"], "synonym_group values")
    elif kind == "cross_rule":
        allowed = {"triggers", "co_occurring", "requires_both", "secondary_labels"}
        if payload is None or set(payload) - allowed or "triggers" not in payload:
            raise ValueError(f"cross_rule payload needs 'triggers' and allows only {sorted(allowed)}")
        _str_list(payload["triggers"], "cross_rule triggers")
        _str_list(payload.get("co_occurring", []), "cross_rule co_occurring")
        if not isinstance(payload.get("requires_both", False), bool):
            raise ValueError("cross_rule requires_both must be a bool")
        sec = payload.get("secondary_labels", {})
        if not isinstance(sec, dict):
            raise ValueError("cross_rule secondary_labels must be a mapping")
        for lab, w in sec.items():
            if not _LABEL_RE.match(str(lab)):
                raise ValueError(f"invalid secondary label {lab!r}")
            if isinstance(w, bool) or not isinstance(w, int | float) or not 0.0 <= w <= 1.0:
                raise ValueError(f"secondary weight for {lab!r} must be in [0, 1]")


class Term(BaseModel):
    """A catalog term. Band is derived from weight and never stored (D10)."""

    model_config = ConfigDict(extra="forbid")

    term_id: str
    text: str
    kind: Kind = "literal"
    label: str
    weight: float = Field(ge=0.0, le=1.0)
    original_weight: float = Field(ge=0.0, le=1.0)
    lang: str | None = None
    tags: frozenset[str] = frozenset()
    status: Status = "active"
    status_changed_at: datetime
    expires_at: datetime | None = None
    last_matched_at: datetime | None = None
    flags: frozenset[Flag] = frozenset()
    notes: str | None = None
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime
    payload: dict[str, Any] | None = None

    _bands: tuple[float, float] = PrivateAttr(default=(0.75, 0.40))

    @model_validator(mode="before")
    @classmethod
    def _default_original_weight(cls, data: Any) -> Any:
        if isinstance(data, dict) and "original_weight" not in data and "weight" in data:
            data = {**data, "original_weight": data["weight"]}
        return data

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        v = normalise_text(v)
        if not v:
            raise ValueError("text must not be empty")
        if len(v) > 200:
            raise ValueError("text must be at most 200 characters")
        return v

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        if not _LABEL_RE.match(v):
            raise ValueError(f"label must match {_LABEL_RE.pattern}: {v!r}")
        return v

    @field_validator("lang")
    @classmethod
    def _lang(cls, v: str | None) -> str | None:
        return None if v is None else normalise_lang(v)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, v: Any) -> Any:
        if v is None:
            return frozenset()
        if isinstance(v, str):
            v = [v]
        out = frozenset(str(t).strip().lower() for t in v)
        for t in out:
            if not _TAG_RE.match(t):
                raise ValueError(f"tag must match {_TAG_RE.pattern}: {t!r}")
        return out

    @field_validator("flags", mode="before")
    @classmethod
    def _flags(cls, v: Any) -> Any:
        if v is None:
            return frozenset()
        return frozenset([v] if isinstance(v, str) else v)

    @field_validator(
        "status_changed_at", "expires_at", "last_matched_at", "created_at", "updated_at",
        mode="before",
    )
    @classmethod
    def _utc(cls, v: Any) -> Any:
        return None if v is None else to_utc(v)

    @model_validator(mode="after")
    def _payload(self) -> Term:
        _validate_payload(self.kind, self.payload)
        return self

    @field_serializer(
        "status_changed_at", "expires_at", "last_matched_at", "created_at", "updated_at",
        when_used="json",
    )
    def _ser_dt(self, v: datetime | None) -> str | None:
        return None if v is None else iso(v)

    @field_serializer("tags", "flags", when_used="json")
    def _ser_set(self, v: frozenset[str]) -> list[str]:
        return sorted(v)

    @property
    def norm_text(self) -> str:
        """Lowercase, whitespace-collapsed text used for identity."""
        return fold_text(self.text)

    @property
    def identity(self) -> tuple[str, str, str | None]:
        """Term identity: (normalised text, label, lang)."""
        return (self.norm_text, self.label, self.lang)

    @property
    def band(self) -> Band:
        """Derived strength band; thresholds come from ``lexwheel.bands.*`` config."""
        direct, indicator = self._bands
        if self.weight >= direct:
            return "direct"
        if self.weight >= indicator:
            return "indicator"
        return "oblique"

    def with_bands(self, direct: float, indicator: float) -> Term:
        """Attach band thresholds (used by the catalog) and return self."""
        self._bands = (direct, indicator)
        return self

    def snapshot(self) -> dict[str, Any]:
        """JSON-safe dict of the stored fields, as written to the change log."""
        return self.model_dump(mode="json")


@dataclass(frozen=True)
class Transition:
    """A status change applied by ``sweep``."""

    term_id: str
    from_status: Status
    to_status: Status
    reason: str
    at: datetime
    weight_before: float
    weight_after: float


@dataclass(frozen=True)
class Change:
    """One row of the change log."""

    change_id: str
    term_id: str | None
    action: str
    actor: str | None
    reason: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    at: datetime


@dataclass(frozen=True)
class Issue:
    """A finding from ``Catalog.check``."""

    code: str
    severity: Severity
    term_ids: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class SkippedDuplicate:
    """An import entry skipped because its identity already existed."""

    text: str
    label: str
    lang: str | None
    existing_term_id: str


@dataclass
class ImportReport:
    """Outcome of ``import_yaml``. ``total == added + updated + len(skipped)``."""

    total: int = 0
    added: int = 0
    updated: int = 0
    skipped: list[SkippedDuplicate] = field(default_factory=list)
    by_kind: dict[str, int] = field(default_factory=dict)
