"""In-memory store for tests."""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from ..models import Change, Term


class MemoryStore:
    """Dict-backed Store with snapshot-and-restore transactions."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._terms: dict[str, Term] = {}
        self._matches: list[tuple[str, datetime]] = []
        self._changes: list[Change] = []
        self._version = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Atomic group of writes; rolls back if the block raises."""
        with self._lock:
            if self._depth:
                yield
                return
            saved = (
                copy.deepcopy(self._terms), list(self._matches),
                list(self._changes), self._version,
            )
            self._depth = 1
            try:
                yield
            except BaseException:
                self._terms, matches, changes, self._version = saved
                self._matches[:] = matches
                self._changes[:] = changes
                raise
            finally:
                self._depth = 0

    def get_term(self, term_id: str) -> Term | None:
        """Return a copy of the term or None."""
        with self._lock:
            t = self._terms.get(term_id)
            return t.model_copy(deep=True) if t else None

    def list_terms(self) -> list[Term]:
        """Return copies of every term."""
        with self._lock:
            return [t.model_copy(deep=True) for t in self._terms.values()]

    def find_identity(self, norm_text: str, label: str, lang: str | None) -> str | None:
        """Return the id of the term with this identity, if any."""
        with self._lock:
            for t in self._terms.values():
                if t.identity == (norm_text, label, lang):
                    return t.term_id
            return None

    def id_used(self, term_id: str) -> bool:
        """True if the id belongs to a current term or appears in the change log."""
        with self._lock:
            return term_id in self._terms or any(c.term_id == term_id for c in self._changes)

    def put_term(self, term: Term) -> None:
        """Insert or replace a term."""
        with self._lock:
            self._terms[term.term_id] = term.model_copy(deep=True)

    def delete_term(self, term_id: str) -> None:
        """Hard-delete a term."""
        with self._lock:
            self._terms.pop(term_id, None)

    def add_match(self, term_id: str, at: datetime) -> None:
        """Store one match event."""
        with self._lock:
            self._matches.append((term_id, at))

    def count_matches(self, term_id: str, since: datetime) -> int:
        """Number of match events for the term at or after ``since``."""
        with self._lock:
            return sum(1 for tid, at in self._matches if tid == term_id and at >= since)

    def delete_matches_before(self, before: datetime) -> int:
        """Delete match events older than ``before``."""
        with self._lock:
            keep = [m for m in self._matches if m[1] >= before]
            n = len(self._matches) - len(keep)
            self._matches[:] = keep
            return n

    def add_change(self, change: Change) -> None:
        """Append a change log row."""
        with self._lock:
            self._changes.append(change)

    def list_changes(self, term_id: str | None, since: datetime | None) -> list[Change]:
        """Change rows in write order, optionally filtered."""
        with self._lock:
            return [
                c for c in self._changes
                if (term_id is None or c.term_id == term_id) and (since is None or c.at >= since)
            ]

    def get_version(self) -> int:
        """Current catalog version."""
        with self._lock:
            return self._version

    def bump_version(self) -> int:
        """Increment and return the catalog version."""
        with self._lock:
            self._version += 1
            return self._version

    def close(self) -> None:
        """No resources to release."""
