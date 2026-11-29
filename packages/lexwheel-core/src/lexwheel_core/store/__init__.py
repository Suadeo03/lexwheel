"""Storage backends and the Store protocol."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from ..models import Change, Term


class Store(Protocol):
    """Persistence boundary. All methods are synchronous; the async API runs them in a thread.

    ``transaction()`` makes a group of calls atomic. Writes outside a transaction are
    atomic one call at a time.
    """

    def transaction(self) -> AbstractContextManager[None]:
        """Atomic group of writes; rolls back if the block raises."""

    def get_term(self, term_id: str) -> Term | None:
        """Return a copy of the term or None."""

    def list_terms(self) -> list[Term]:
        """Return copies of every term, in no particular order."""

    def find_identity(self, norm_text: str, label: str, lang: str | None) -> str | None:
        """Return the id of the term with this identity, if any."""

    def id_used(self, term_id: str) -> bool:
        """True if the id belongs to a current term or appears in the change log."""

    def put_term(self, term: Term) -> None:
        """Insert or replace a term (including its tags)."""

    def delete_term(self, term_id: str) -> None:
        """Hard-delete a term. Its match events and change log rows stay."""

    def add_match(self, term_id: str, at: datetime) -> None:
        """Store one match event."""

    def count_matches(self, term_id: str, since: datetime) -> int:
        """Number of match events for the term at or after ``since``."""

    def delete_matches_before(self, before: datetime) -> int:
        """Delete match events older than ``before``; return how many."""

    def add_change(self, change: Change) -> None:
        """Append a change log row."""

    def list_changes(self, term_id: str | None, since: datetime | None) -> list[Change]:
        """Change rows in write order, optionally filtered."""

    def get_version(self) -> int:
        """Current catalog version."""

    def bump_version(self) -> int:
        """Increment and return the catalog version."""

    def close(self) -> None:
        """Release resources."""


def store_from_url(url: str) -> Store:
    """Open a store from ``memory://`` or ``sqlite:///path`` (``sqlite:////abs/path``)."""
    from .memory import MemoryStore
    from .sqlite import SqliteStore

    if url == "memory://":
        return MemoryStore()
    if url.startswith("sqlite://"):
        rest = url[len("sqlite://"):]
        if rest in ("", "/:memory:", ":memory:"):
            return SqliteStore(":memory:")
        if not rest.startswith("/"):
            raise ValueError(f"bad sqlite url {url!r}; use sqlite:///relative.db or sqlite:////abs.db")
        return SqliteStore(rest[1:])
    raise ValueError(f"unsupported store url {url!r}; use memory:// or sqlite:///path")


__all__ = ["Store", "store_from_url"]
