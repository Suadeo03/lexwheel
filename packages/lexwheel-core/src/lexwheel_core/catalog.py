"""The term catalog: ``AsyncCatalog`` (async) and ``Catalog`` (sync wrapper)."""

from __future__ import annotations

import asyncio
import secrets
import threading
from collections.abc import Callable, Coroutine, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, ParamSpec, TypeVar

from . import checks as _checks
from . import yaml_io
from .config import Config
from .errors import DuplicateTermError, ImportFormatError
from .models import (
    KINDS,
    STATUSES,
    Change,
    ImportReport,
    Issue,
    SkippedDuplicate,
    Term,
    Transition,
    fold_text,
    normalise_lang,
    to_utc,
)
from .store import Store, store_from_url
from .sweep import RetirementPolicy, decide

P = ParamSpec("P")
R = TypeVar("R")
Timeish = datetime | str | None
_UPDATABLE = {"text", "label", "weight", "kind", "lang", "tags", "expires_at", "flags", "notes", "payload"}
_DUP_MODES = ("skip", "error", "max_weight")


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _Core:
    """Synchronous implementation shared by both public classes."""

    def __init__(
        self,
        store: Store | str | None,
        config: str | Path | Mapping[str, Any] | Config | None,
        clock: Callable[[], datetime] | None,
    ) -> None:
        self.config = config if isinstance(config, Config) else Config.load(config)
        self.config.warn_if_defaults()
        if store is None:
            store = self.config.get("lexwheel.store.url")
        self.store: Store = store_from_url(store) if isinstance(store, str) else store
        self.clock = clock or _utcnow
        self.lock = threading.RLock()
        self.bands = self.config.bands
        self.policy = RetirementPolicy(
            inactivity_days=self.config.get("lexwheel.retirement.inactivity_days"),
            declining_days=self.config.get("lexwheel.retirement.declining_days"),
            decay_factor=self.config.get("lexwheel.retirement.decay_factor"),
            recovery_min_matches=self.config.get("lexwheel.retirement.recovery_min_matches"),
        )

    # -- helpers ---------------------------------------------------------------------------
    def _out(self, term: Term) -> Term:
        return term.with_bands(*self.bands)

    def _log(
        self, term_id: str | None, action: str, actor: str | None, reason: str | None,
        before: Term | None, after: Term | None, at: datetime,
    ) -> None:
        self.store.add_change(Change(
            change_id="c_" + secrets.token_hex(6), term_id=term_id, action=action, actor=actor,
            reason=reason, before=before.snapshot() if before else None,
            after=after.snapshot() if after else None, at=at,
        ))

    def _require(self, term_id: str) -> Term:
        term = self.store.get_term(term_id)
        if term is None:
            raise KeyError(term_id)
        return term

    def _new_term(self, *, actor: str | None, now: datetime, status: str = "active", **fields: Any) -> Term:
        term_id = "t_" + secrets.token_hex(6)
        while self.store.id_used(term_id):
            term_id = "t_" + secrets.token_hex(6)
        return Term(
            term_id=term_id, status=status, status_changed_at=now, created_by=actor,
            created_at=now, updated_at=now, **fields,
        )

    def _check_identity(self, term: Term) -> None:
        existing = self.store.find_identity(*term.identity)
        if existing is not None and existing != term.term_id:
            raise DuplicateTermError(
                existing, f"term {term.text!r} ({term.label}, lang={term.lang}) already exists as {existing}"
            )

    # -- writes ----------------------------------------------------------------------------
    def add(
        self, text: str, *, label: str, weight: float, kind: str = "literal", lang: str | None = None,
        tags: Iterable[str] = (), expires_at: Timeish = None, flags: Iterable[str] = (),
        notes: str | None = None, payload: dict[str, Any] | None = None, actor: str | None = None,
    ) -> Term:
        with self.lock, self.store.transaction():
            now = self.clock()
            term = self._new_term(
                actor=actor, now=now, text=text, label=label, weight=weight, kind=kind, lang=lang,
                tags=tags, expires_at=expires_at, flags=flags, notes=notes, payload=payload,
            )
            self._check_identity(term)
            self.store.put_term(term)
            self._log(term.term_id, "add", actor, None, None, term, now)
            self.store.bump_version()
            return self._out(term)

    def get(self, term_id: str) -> Term:
        return self._out(self._require(term_id))

    def update(self, term_id: str, /, *, actor: str | None = None, **changes: Any) -> Term:
        bad = set(changes) - _UPDATABLE
        if bad:
            raise ValueError(
                f"cannot update {sorted(bad)}; term_id, status and band are not editable "
                f"(use retire/reactivate), updatable: {sorted(_UPDATABLE)}"
            )
        with self.lock, self.store.transaction():
            old = self._require(term_id)
            now = self.clock()
            data = old.model_dump()
            data.update(changes)
            if "weight" in changes:
                data["original_weight"] = changes["weight"]
            data["updated_at"] = now
            new = Term.model_validate(data)
            before, after = old.snapshot(), new.snapshot()
            before.pop("updated_at"), after.pop("updated_at")
            if before == after:
                return self._out(old)
            self._check_identity(new)
            self.store.put_term(new)
            self._log(term_id, "update", actor, None, old, new, now)
            self.store.bump_version()
            return self._out(new)

    def remove(self, term_id: str, *, actor: str | None = None) -> None:
        with self.lock, self.store.transaction():
            old = self._require(term_id)
            self.store.delete_term(term_id)
            self._log(term_id, "remove", actor, None, old, None, self.clock())
            self.store.bump_version()

    def _set_status(
        self, term_id: str, status: str, action: str, actor: str | None, reason: str | None
    ) -> Term:
        with self.lock, self.store.transaction():
            old = self._require(term_id)
            if old.status == status:
                return self._out(old)
            now = self.clock()
            new = old.model_copy(update={"status": status, "status_changed_at": now, "updated_at": now})
            if status == "active":
                new.weight = old.original_weight
            self.store.put_term(new)
            self._log(term_id, action, actor, reason, old, new, now)
            self.store.bump_version()
            return self._out(new)

    def retire(self, term_id: str, *, actor: str | None = None, reason: str | None = None) -> Term:
        return self._set_status(term_id, "retired", "retire", actor, reason)

    def reactivate(
        self, term_id: str, *, actor: str | None = None, expires_at: Timeish = None
    ) -> Term:
        with self.lock, self.store.transaction():
            old = self._require(term_id)
            if old.status == "active" and expires_at is None:
                return self._out(old)
            now = self.clock()
            data = old.model_dump()
            data.update(
                status="active", status_changed_at=now, updated_at=now, expires_at=expires_at,
                weight=old.original_weight,
            )
            new = Term.model_validate(data)
            self.store.put_term(new)
            self._log(term_id, "reactivate", actor, None, old, new, now)
            self.store.bump_version()
            return self._out(new)

    def _set_excluded(self, term_id: str, excluded: bool, actor: str | None) -> Term:
        with self.lock, self.store.transaction():
            old = self._require(term_id)
            if ("excluded" in old.flags) == excluded:
                return self._out(old)
            now = self.clock()
            flags = old.flags | {"excluded"} if excluded else old.flags - {"excluded"}
            new = old.model_copy(update={"flags": flags, "updated_at": now})
            self.store.put_term(new)
            self._log(term_id, "exclude" if excluded else "include", actor, None, old, new, now)
            self.store.bump_version()
            return self._out(new)

    def exclude(self, term_id: str, *, actor: str | None = None) -> Term:
        return self._set_excluded(term_id, True, actor)

    def include(self, term_id: str, *, actor: str | None = None) -> Term:
        return self._set_excluded(term_id, False, actor)

    # -- reads -----------------------------------------------------------------------------
    def terms(
        self, label: str | None = None, *, tags: Iterable[str] | None = None, tags_only: bool = False,
        lang: str | None = None, include_neutral: bool = True, kinds: Iterable[str] | None = None,
        statuses: Iterable[str] = ("active", "declining"),
    ) -> list[Term]:
        want_status = set(statuses)
        if want_status - set(STATUSES):
            raise ValueError(f"unknown statuses {sorted(want_status - set(STATUSES))}")
        want_kinds = None if kinds is None else set(kinds)
        if want_kinds is not None and want_kinds - set(KINDS):
            raise ValueError(f"unknown kinds {sorted(want_kinds - set(KINDS))}")
        want_tags = {t.strip().lower() for t in tags} if tags else set()
        req = None if lang is None else normalise_lang(lang)
        out = []
        for t in self.store.list_terms():
            if t.status not in want_status or "excluded" in t.flags:
                continue
            if label is not None and t.label != label:
                continue
            if want_kinds is not None and t.kind not in want_kinds:
                continue
            if want_tags and not (t.tags & want_tags) and (tags_only or t.tags):
                continue
            if req is not None:
                if t.lang is None:
                    if not include_neutral:
                        continue
                elif not (
                    t.lang == req or req.startswith(t.lang + "-") or t.lang.startswith(req + "-")
                ):
                    continue
            out.append(t)
        out.sort(key=lambda t: (t.label, t.norm_text, t.lang or "", t.term_id))
        return [self._out(t) for t in out]

    def terms_for(
        self, tenant_id: str | None = None, *, tags: Iterable[str] | None = None, lang: str | None = None
    ) -> list[Term]:
        if tenant_id is not None:
            raise ValueError("lexwheel-core is single tenant; tenant_id must be None")
        return self.terms(tags=tags, lang=lang)

    def version(self) -> str:
        return str(self.store.get_version())

    def changes(self, term_id: str | None = None, since: Timeish = None) -> list[Change]:
        return self.store.list_changes(term_id, None if since is None else to_utc(since))

    # -- matches and sweep -----------------------------------------------------------------
    def record_matches(self, term_ids: Iterable[str], at: Timeish = None) -> None:
        ids = list(term_ids)
        with self.lock, self.store.transaction():
            when = self.clock() if at is None else to_utc(at)
            loaded = {tid: self._require(tid) for tid in ids}
            for term in loaded.values():
                if term.last_matched_at is None or term.last_matched_at < when:
                    self.store.put_term(term.model_copy(update={"last_matched_at": when}))
            for tid in ids:
                self.store.add_match(tid, when)

    def record_match(self, term_id: str, at: Timeish = None) -> None:
        self.record_matches([term_id], at)

    def sweep(self, now: Timeish = None) -> list[Transition]:
        with self.lock, self.store.transaction():
            moment = self.clock() if now is None else to_utc(now)
            done: list[Transition] = []
            for term in self.store.list_terms():          # insertion order: stable across runs
                if term.status == "retired":
                    continue
                count = (
                    self.store.count_matches(term.term_id, term.status_changed_at)
                    if term.status == "declining" else 0
                )
                tr = decide(term, moment, count, self.policy)
                if tr is None:
                    continue
                new = term.model_copy(update={
                    "status": tr.to_status, "status_changed_at": moment, "updated_at": moment,
                    "weight": tr.weight_after,
                })
                self.store.put_term(new)
                self._log(term.term_id, "sweep", None, tr.reason, term, new, moment)
                done.append(tr)
            keep_days = self.config.get("lexwheel.retention.match_events_days")
            self.store.delete_matches_before(moment - timedelta(days=keep_days))
            if done:
                self.store.bump_version()
            return done

    # -- checks and YAML -------------------------------------------------------------------
    def check(self, rules: Iterable[str] | None = None) -> list[Issue]:
        return _checks.run_checks(
            [self._out(t) for t in self.store.list_terms()], rules=rules,
            deny_list=self.config.get("lexwheel.checks.deny_list"), now=self.clock(),
        )

    def import_yaml(
        self, path: str | Path, *, actor: str | None = None,
        on_duplicate: Literal["skip", "error", "max_weight"] = "skip",
        format: Literal["native", "unsaid"] = "native",
    ) -> ImportReport:
        if on_duplicate not in _DUP_MODES:
            raise ValueError(f"on_duplicate must be one of {_DUP_MODES}")
        if format not in ("native", "unsaid"):
            raise ValueError("format must be 'native' or 'unsaid'")
        p = Path(path)
        entries = yaml_io.parse_native(p) if format == "native" else yaml_io.parse_unsaid(p)
        report = ImportReport(total=len(entries))
        with self.lock, self.store.transaction():
            now = self.clock()
            changed = False
            for entry in entries:
                fields = dict(entry)
                status = fields.pop("status", "active")
                try:
                    term = self._new_term(actor=actor, now=now, status=status, **fields)
                except ValueError as exc:
                    raise ImportFormatError(f"{p}: entry {entry.get('text')!r}: {exc}") from exc
                existing_id = self.store.find_identity(*term.identity)
                if existing_id is not None:
                    existing = self._require(existing_id)
                    if on_duplicate == "error":
                        raise DuplicateTermError(
                            existing_id, f"{term.text!r} ({term.label}) already exists as {existing_id}"
                        )
                    if on_duplicate == "max_weight" and term.weight > existing.weight:
                        new = existing.model_copy(update={
                            "weight": term.weight, "original_weight": term.weight, "updated_at": now,
                        })
                        self.store.put_term(new)
                        self._log(existing_id, "import", actor, "max_weight", existing, new, now)
                        report.updated += 1
                        changed = True
                    else:
                        report.skipped.append(
                            SkippedDuplicate(term.text, term.label, term.lang, existing_id)
                        )
                    # a duplicate still contributes its tags (e.g. a second ``declared:`` bucket)
                    current = self._require(existing_id)
                    if not term.tags <= current.tags:
                        merged = current.model_copy(
                            update={"tags": current.tags | term.tags, "updated_at": now}
                        )
                        self.store.put_term(merged)
                        self._log(existing_id, "import", actor, "merge_tags", current, merged, now)
                        changed = True
                    continue
                self.store.put_term(term)
                self._log(term.term_id, "import", actor, None, None, term, now)
                report.added += 1
                report.by_kind[term.kind] = report.by_kind.get(term.kind, 0) + 1
                changed = True
            if changed:
                self.store.bump_version()
        return report

    def export_yaml(self, path: str | Path, statuses: Iterable[str] = STATUSES) -> None:
        want = set(statuses)
        if want - set(STATUSES):
            raise ValueError(f"unknown statuses {sorted(want - set(STATUSES))}")
        yaml_io.dump_native(Path(path), [t for t in self.store.list_terms() if t.status in want])

    def close(self) -> None:
        self.store.close()


class AsyncCatalog:
    """Single-tenant term catalog with an async API. Blocking work runs in a worker thread."""

    def __init__(
        self,
        store: Store | str | None = None,
        *,
        config: str | Path | Mapping[str, Any] | Config | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._core = _Core(store, config, clock)

    @property
    def config(self) -> Config:
        """The effective configuration."""
        return self._core.config

    async def _run(self, fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
        return await asyncio.to_thread(fn, *args, **kwargs)

    async def add(
        self, text: str, *, label: str, weight: float, kind: str = "literal", lang: str | None = None,
        tags: Iterable[str] = (), expires_at: Timeish = None, flags: Iterable[str] = (),
        notes: str | None = None, payload: dict[str, Any] | None = None, actor: str | None = None,
    ) -> Term:
        """Add a term. Raises DuplicateTermError if (text, label, lang) already exists."""
        return await self._run(
            self._core.add, text, label=label, weight=weight, kind=kind, lang=lang, tags=tags,
            expires_at=expires_at, flags=flags, notes=notes, payload=payload, actor=actor,
        )

    async def get(self, term_id: str) -> Term:
        """Return a term; KeyError if absent."""
        return await self._run(self._core.get, term_id)

    async def update(self, term_id: str, /, *, actor: str | None = None, **changes: Any) -> Term:
        """Change editable fields; text, label or lang changes re-check identity."""
        return await self._run(self._core.update, term_id, actor=actor, **changes)

    async def remove(self, term_id: str, *, actor: str | None = None) -> None:
        """Hard-delete a term; the change log keeps the record."""
        await self._run(self._core.remove, term_id, actor=actor)

    async def retire(self, term_id: str, *, actor: str | None = None, reason: str | None = None) -> Term:
        """Retire a term now."""
        return await self._run(self._core.retire, term_id, actor=actor, reason=reason)

    async def reactivate(
        self, term_id: str, *, actor: str | None = None, expires_at: Timeish = None
    ) -> Term:
        """Make a term active again, clearing ``expires_at`` unless a new one is given."""
        return await self._run(self._core.reactivate, term_id, actor=actor, expires_at=expires_at)

    async def exclude(self, term_id: str, *, actor: str | None = None) -> Term:
        """Set the ``excluded`` flag so ``terms()`` stops returning the term."""
        return await self._run(self._core.exclude, term_id, actor=actor)

    async def include(self, term_id: str, *, actor: str | None = None) -> Term:
        """Clear the ``excluded`` flag."""
        return await self._run(self._core.include, term_id, actor=actor)

    async def terms(
        self, label: str | None = None, *, tags: Iterable[str] | None = None, tags_only: bool = False,
        lang: str | None = None, include_neutral: bool = True, kinds: Iterable[str] | None = None,
        statuses: Iterable[str] = ("active", "declining"),
    ) -> list[Term]:
        """List terms, filtered by label, tags, language, kind and status."""
        return await self._run(
            self._core.terms, label, tags=tags, tags_only=tags_only, lang=lang,
            include_neutral=include_neutral, kinds=kinds, statuses=statuses,
        )

    async def terms_for(
        self, tenant_id: str | None = None, *, tags: Iterable[str] | None = None, lang: str | None = None
    ) -> list[Term]:
        """``TermSource`` entry point; ``tenant_id`` must be None (single tenant)."""
        return await self._run(self._core.terms_for, tenant_id, tags=tags, lang=lang)

    async def version(self) -> str:
        """Catalog version; changes on every write that affects ``terms()``."""
        return await self._run(self._core.version)

    async def record_match(self, term_id: str, at: Timeish = None) -> None:
        """Record that a term matched."""
        await self._run(self._core.record_match, term_id, at)

    async def record_matches(self, term_ids: Iterable[str], at: Timeish = None) -> None:
        """Record matches for several terms in one transaction."""
        await self._run(self._core.record_matches, term_ids, at)

    async def sweep(self, now: Timeish = None) -> list[Transition]:
        """Apply expiry, recovery, retirement and decline rules; return the transitions."""
        return await self._run(self._core.sweep, now)

    async def changes(self, term_id: str | None = None, since: Timeish = None) -> list[Change]:
        """Change log rows, optionally for one term or since a time."""
        return await self._run(self._core.changes, term_id, since)

    async def check(self, rules: Iterable[str] | None = None) -> list[Issue]:
        """Run integrity checks; see ``lexwheel_core.checks.CODES``."""
        return await self._run(self._core.check, rules)

    async def import_yaml(
        self, path: str | Path, *, actor: str | None = None,
        on_duplicate: Literal["skip", "error", "max_weight"] = "skip",
        format: Literal["native", "unsaid"] = "native",
    ) -> ImportReport:
        """Import terms from YAML (native format or Unsaid dictionaries)."""
        return await self._run(
            self._core.import_yaml, path, actor=actor, on_duplicate=on_duplicate, format=format
        )

    async def export_yaml(self, path: str | Path, *, statuses: Iterable[str] = STATUSES) -> None:
        """Write terms to a native-format YAML file with stable ordering."""
        await self._run(self._core.export_yaml, path, statuses)

    async def close(self) -> None:
        """Release the store."""
        await self._run(self._core.close)


class Catalog:
    """Single-tenant term catalog with a sync API; wraps :class:`AsyncCatalog`."""

    def __init__(
        self,
        store: Store | str | None = None,
        *,
        config: str | Path | Mapping[str, Any] | Config | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._a = AsyncCatalog(store, config=config, clock=clock)
        self._loop: asyncio.AbstractEventLoop | None = asyncio.new_event_loop()

    @property
    def config(self) -> Config:
        """The effective configuration."""
        return self._a.config

    def _run(self, coro: Coroutine[Any, Any, R]) -> R:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            coro.close()
            raise RuntimeError("sync Catalog cannot run inside an event loop; use AsyncCatalog")
        if self._loop is None:
            coro.close()
            raise RuntimeError("catalog is closed")
        return self._loop.run_until_complete(coro)

    def add(
        self, text: str, *, label: str, weight: float, kind: str = "literal", lang: str | None = None,
        tags: Iterable[str] = (), expires_at: Timeish = None, flags: Iterable[str] = (),
        notes: str | None = None, payload: dict[str, Any] | None = None, actor: str | None = None,
    ) -> Term:
        """Add a term. Raises DuplicateTermError if (text, label, lang) already exists."""
        return self._run(self._a.add(
            text, label=label, weight=weight, kind=kind, lang=lang, tags=tags,
            expires_at=expires_at, flags=flags, notes=notes, payload=payload, actor=actor,
        ))

    def get(self, term_id: str) -> Term:
        """Return a term; KeyError if absent."""
        return self._run(self._a.get(term_id))

    def update(self, term_id: str, /, *, actor: str | None = None, **changes: Any) -> Term:
        """Change editable fields; text, label or lang changes re-check identity."""
        return self._run(self._a.update(term_id, actor=actor, **changes))

    def remove(self, term_id: str, *, actor: str | None = None) -> None:
        """Hard-delete a term; the change log keeps the record."""
        self._run(self._a.remove(term_id, actor=actor))

    def retire(self, term_id: str, *, actor: str | None = None, reason: str | None = None) -> Term:
        """Retire a term now."""
        return self._run(self._a.retire(term_id, actor=actor, reason=reason))

    def reactivate(
        self, term_id: str, *, actor: str | None = None, expires_at: Timeish = None
    ) -> Term:
        """Make a term active again, clearing ``expires_at`` unless a new one is given."""
        return self._run(self._a.reactivate(term_id, actor=actor, expires_at=expires_at))

    def exclude(self, term_id: str, *, actor: str | None = None) -> Term:
        """Set the ``excluded`` flag so ``terms()`` stops returning the term."""
        return self._run(self._a.exclude(term_id, actor=actor))

    def include(self, term_id: str, *, actor: str | None = None) -> Term:
        """Clear the ``excluded`` flag."""
        return self._run(self._a.include(term_id, actor=actor))

    def terms(
        self, label: str | None = None, *, tags: Iterable[str] | None = None, tags_only: bool = False,
        lang: str | None = None, include_neutral: bool = True, kinds: Iterable[str] | None = None,
        statuses: Iterable[str] = ("active", "declining"),
    ) -> list[Term]:
        """List terms, filtered by label, tags, language, kind and status."""
        return self._run(self._a.terms(
            label, tags=tags, tags_only=tags_only, lang=lang, include_neutral=include_neutral,
            kinds=kinds, statuses=statuses,
        ))

    def terms_for(
        self, tenant_id: str | None = None, *, tags: Iterable[str] | None = None, lang: str | None = None
    ) -> list[Term]:
        """``TermSource`` entry point; ``tenant_id`` must be None (single tenant)."""
        return self._run(self._a.terms_for(tenant_id, tags=tags, lang=lang))

    def version(self) -> str:
        """Catalog version; changes on every write that affects ``terms()``."""
        return self._run(self._a.version())

    def record_match(self, term_id: str, at: Timeish = None) -> None:
        """Record that a term matched."""
        self._run(self._a.record_match(term_id, at))

    def record_matches(self, term_ids: Iterable[str], at: Timeish = None) -> None:
        """Record matches for several terms in one transaction."""
        self._run(self._a.record_matches(term_ids, at))

    def sweep(self, now: Timeish = None) -> list[Transition]:
        """Apply expiry, recovery, retirement and decline rules; return the transitions."""
        return self._run(self._a.sweep(now))

    def changes(self, term_id: str | None = None, since: Timeish = None) -> list[Change]:
        """Change log rows, optionally for one term or since a time."""
        return self._run(self._a.changes(term_id, since))

    def check(self, rules: Iterable[str] | None = None) -> list[Issue]:
        """Run integrity checks; see ``lexwheel_core.checks.CODES``."""
        return self._run(self._a.check(rules))

    def import_yaml(
        self, path: str | Path, *, actor: str | None = None,
        on_duplicate: Literal["skip", "error", "max_weight"] = "skip",
        format: Literal["native", "unsaid"] = "native",
    ) -> ImportReport:
        """Import terms from YAML (native format or Unsaid dictionaries)."""
        return self._run(self._a.import_yaml(
            path, actor=actor, on_duplicate=on_duplicate, format=format
        ))

    def export_yaml(self, path: str | Path, *, statuses: Iterable[str] = STATUSES) -> None:
        """Write terms to a native-format YAML file with stable ordering."""
        self._run(self._a.export_yaml(path, statuses=statuses))

    def close(self) -> None:
        """Release the store and the private event loop. Safe to call more than once."""
        if self._loop is None:
            return
        self._a._core.close()
        loop, self._loop = self._loop, None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()

    def __enter__(self) -> Catalog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


__all__ = ["AsyncCatalog", "Catalog", "fold_text"]
