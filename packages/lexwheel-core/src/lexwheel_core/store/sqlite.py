"""SQLite store (stdlib ``sqlite3``, WAL mode)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from ..errors import LexwheelError
from ..models import Change, Term, fold_text, iso, parse_iso

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE terms (
  term_id TEXT PRIMARY KEY, text TEXT NOT NULL, norm_text TEXT NOT NULL,
  kind TEXT NOT NULL, label TEXT NOT NULL, weight REAL NOT NULL, original_weight REAL NOT NULL,
  lang TEXT, status TEXT NOT NULL, status_changed_at TEXT NOT NULL, expires_at TEXT,
  last_matched_at TEXT, flags TEXT NOT NULL DEFAULT '[]', notes TEXT, payload TEXT,
  created_by TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX terms_identity ON terms(norm_text, label, IFNULL(lang, ''));
CREATE TABLE term_tags (term_id TEXT NOT NULL REFERENCES terms ON DELETE CASCADE, tag TEXT NOT NULL,
                        PRIMARY KEY (term_id, tag));
CREATE TABLE match_events (term_id TEXT NOT NULL, at TEXT NOT NULL);
CREATE INDEX match_events_term_at ON match_events(term_id, at);
CREATE TABLE changes (change_id TEXT PRIMARY KEY, term_id TEXT, action TEXT NOT NULL, actor TEXT,
                      reason TEXT, before TEXT, after TEXT, at TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_TERM_COLS = (
    "term_id", "text", "norm_text", "kind", "label", "weight", "original_weight", "lang",
    "status", "status_changed_at", "expires_at", "last_matched_at", "flags", "notes",
    "payload", "created_by", "created_at", "updated_at",
)


def _opt(value: datetime | None) -> str | None:
    return None if value is None else iso(value)


class SqliteStore:
    """SQLite-backed Store; one connection guarded by a lock."""

    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._depth = 0
        self._conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in SCHEMA.split(";\n"):
                        if stmt.strip():
                            self._conn.execute(stmt)
                    self._conn.execute(
                        "INSERT INTO meta(key, value) VALUES ('catalog_version', '0')"
                    )
                    self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
                self._conn.execute("COMMIT")
            elif version != SCHEMA_VERSION:
                raise LexwheelError(
                    f"database schema version {version} is not supported (expected {SCHEMA_VERSION})"
                )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Atomic group of writes; rolls back if the block raises."""
        with self._lock:
            if self._depth:
                yield
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    @staticmethod
    def _row_to_term(row: sqlite3.Row, tags: list[str]) -> Term:
        data: dict[str, Any] = {k: row[k] for k in _TERM_COLS if k != "norm_text"}
        data["flags"] = json.loads(data["flags"])
        data["payload"] = json.loads(data["payload"]) if data["payload"] is not None else None
        data["tags"] = tags
        for key in ("status_changed_at", "expires_at", "last_matched_at", "created_at", "updated_at"):
            if data[key] is not None:
                data[key] = parse_iso(data[key])
        return Term.model_validate(data)

    def get_term(self, term_id: str) -> Term | None:
        """Return the term or None."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM terms WHERE term_id = ?", (term_id,)).fetchone()
            if row is None:
                return None
            tags = [r[0] for r in self._conn.execute(
                "SELECT tag FROM term_tags WHERE term_id = ?", (term_id,))]
            return self._row_to_term(row, tags)

    def list_terms(self) -> list[Term]:
        """Return every term."""
        with self._lock:
            tags: dict[str, list[str]] = {}
            for r in self._conn.execute("SELECT term_id, tag FROM term_tags"):
                tags.setdefault(r[0], []).append(r[1])
            return [
                self._row_to_term(row, tags.get(row["term_id"], []))
                for row in self._conn.execute("SELECT * FROM terms")
            ]

    def find_identity(self, norm_text: str, label: str, lang: str | None) -> str | None:
        """Return the id of the term with this identity, if any."""
        with self._lock:
            row = self._conn.execute(
                "SELECT term_id FROM terms WHERE norm_text = ? AND label = ? AND IFNULL(lang, '') = ?",
                (norm_text, label, lang or ""),
            ).fetchone()
            return None if row is None else str(row[0])

    def id_used(self, term_id: str) -> bool:
        """True if the id belongs to a current term or appears in the change log."""
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM terms WHERE term_id = ? UNION SELECT 1 FROM changes WHERE term_id = ?",
                (term_id, term_id),
            ).fetchone() is not None

    def put_term(self, term: Term) -> None:
        """Insert or replace a term and its tags."""
        values = (
            term.term_id, term.text, fold_text(term.text), term.kind, term.label, term.weight,
            term.original_weight, term.lang, term.status, iso(term.status_changed_at),
            _opt(term.expires_at), _opt(term.last_matched_at), json.dumps(sorted(term.flags)),
            term.notes, None if term.payload is None else json.dumps(term.payload, sort_keys=True),
            term.created_by, iso(term.created_at), iso(term.updated_at),
        )
        updates = ", ".join(f"{c} = excluded.{c}" for c in _TERM_COLS if c != "term_id")
        with self._lock, self.transaction():
            self._conn.execute(
                f"INSERT INTO terms({', '.join(_TERM_COLS)}) VALUES ({', '.join('?' * len(_TERM_COLS))}) "
                f"ON CONFLICT(term_id) DO UPDATE SET {updates}",
                values,
            )
            self._conn.execute("DELETE FROM term_tags WHERE term_id = ?", (term.term_id,))
            self._conn.executemany(
                "INSERT INTO term_tags(term_id, tag) VALUES (?, ?)",
                [(term.term_id, t) for t in sorted(term.tags)],
            )

    def delete_term(self, term_id: str) -> None:
        """Hard-delete a term (tags cascade)."""
        with self._lock, self.transaction():
            self._conn.execute("DELETE FROM term_tags WHERE term_id = ?", (term_id,))
            self._conn.execute("DELETE FROM terms WHERE term_id = ?", (term_id,))

    def add_match(self, term_id: str, at: datetime) -> None:
        """Store one match event."""
        with self._lock:
            self._conn.execute("INSERT INTO match_events(term_id, at) VALUES (?, ?)", (term_id, iso(at)))

    def count_matches(self, term_id: str, since: datetime) -> int:
        """Number of match events for the term at or after ``since``."""
        with self._lock:
            return int(self._conn.execute(
                "SELECT COUNT(*) FROM match_events WHERE term_id = ? AND at >= ?",
                (term_id, iso(since)),
            ).fetchone()[0])

    def delete_matches_before(self, before: datetime) -> int:
        """Delete match events older than ``before``."""
        with self._lock:
            return self._conn.execute(
                "DELETE FROM match_events WHERE at < ?", (iso(before),)).rowcount

    def add_change(self, change: Change) -> None:
        """Append a change log row."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO changes(change_id, term_id, action, actor, reason, before, after, at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    change.change_id, change.term_id, change.action, change.actor, change.reason,
                    None if change.before is None else json.dumps(change.before, sort_keys=True),
                    None if change.after is None else json.dumps(change.after, sort_keys=True),
                    iso(change.at),
                ),
            )

    def list_changes(self, term_id: str | None, since: datetime | None) -> list[Change]:
        """Change rows in write order, optionally filtered."""
        sql, args = "SELECT * FROM changes WHERE 1=1", []
        if term_id is not None:
            sql += " AND term_id = ?"
            args.append(term_id)
        if since is not None:
            sql += " AND at >= ?"
            args.append(iso(since))
        sql += " ORDER BY rowid"
        with self._lock:
            return [
                Change(
                    change_id=r["change_id"], term_id=r["term_id"], action=r["action"],
                    actor=r["actor"], reason=r["reason"],
                    before=None if r["before"] is None else json.loads(r["before"]),
                    after=None if r["after"] is None else json.loads(r["after"]),
                    at=parse_iso(r["at"]),
                )
                for r in self._conn.execute(sql, args)
            ]

    def get_version(self) -> int:
        """Current catalog version."""
        with self._lock:
            return int(self._conn.execute(
                "SELECT value FROM meta WHERE key = 'catalog_version'").fetchone()[0])

    def bump_version(self) -> int:
        """Increment and return the catalog version."""
        with self._lock, self.transaction():
            self._conn.execute(
                "UPDATE meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
                "WHERE key = 'catalog_version'"
            )
            return self.get_version()

    def close(self) -> None:
        """Close the connection."""
        with self._lock:
            self._conn.close()
