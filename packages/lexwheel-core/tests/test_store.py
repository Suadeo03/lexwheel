"""One suite, run against MemoryStore and SqliteStore."""
from datetime import timedelta

import pytest

from conftest import T0
from lexwheel_core import Change, Term
from lexwheel_core.store import store_from_url
from lexwheel_core.store.memory import MemoryStore
from lexwheel_core.store.sqlite import SqliteStore


def term(tid="t_000000000001", **kw):
    base = dict(term_id=tid, text="Hello  World", label="g", weight=0.5, status_changed_at=T0,
                created_at=T0, updated_at=T0, tags={"a:b", "c"}, flags={"excluded"}, lang="fr-CA",
                notes="n", payload=None, expires_at=T0 + timedelta(days=3), last_matched_at=T0)
    base.update(kw)
    return Term(**base)


def test_roundtrip_all_fields(store):
    t = term(kind="cross_rule", payload={"triggers": ["a"], "secondary_labels": {"o": 0.5}})
    store.put_term(t)
    assert store.get_term(t.term_id) == t
    assert store.list_terms() == [t]
    assert store.get_term("nope") is None


def test_get_returns_copies(store):
    store.put_term(term())
    got = store.get_term("t_000000000001")
    got.weight = 0.9
    assert store.get_term("t_000000000001").weight == 0.5


def test_put_replaces_including_tags(store):
    store.put_term(term())
    store.put_term(term(tags={"z"}, weight=0.9))
    got = store.get_term("t_000000000001")
    assert got.tags == {"z"} and got.weight == 0.9 and len(store.list_terms()) == 1


def test_find_identity(store):
    store.put_term(term())
    assert store.find_identity("hello world", "g", "fr-CA") == "t_000000000001"
    assert store.find_identity("hello world", "g", None) is None
    store.put_term(term("t_000000000002", lang=None))
    assert store.find_identity("hello world", "g", None) == "t_000000000002"


def test_delete_and_id_used(store):
    store.put_term(term())
    assert store.id_used("t_000000000001")
    store.delete_term("t_000000000001")
    assert store.get_term("t_000000000001") is None and not store.id_used("t_000000000001")
    store.add_change(Change("c_1", "t_000000000001", "add", None, None, None, None, T0))
    assert store.id_used("t_000000000001")


def test_matches(store):
    for d in (0, 5, 10):
        store.add_match("t_1", T0 + timedelta(days=d))
    assert store.count_matches("t_1", T0 + timedelta(days=5)) == 2
    assert store.delete_matches_before(T0 + timedelta(days=6)) == 2
    assert store.count_matches("t_1", T0) == 1


def test_changes_order_and_filters(store):
    for i, tid in enumerate(["a", "b", "a"]):
        store.add_change(Change(f"c_{i}", tid, "update", "me", "r", {"x": 1}, None, T0 + timedelta(days=i)))
    assert [c.change_id for c in store.list_changes(None, None)] == ["c_0", "c_1", "c_2"]
    assert [c.change_id for c in store.list_changes("a", None)] == ["c_0", "c_2"]
    assert [c.change_id for c in store.list_changes(None, T0 + timedelta(days=1))] == ["c_1", "c_2"]
    assert store.list_changes("a", None)[0].before == {"x": 1}


def test_version(store):
    assert store.get_version() == 0
    assert store.bump_version() == 1 and store.get_version() == 1


def test_transaction_rolls_back(store):
    store.put_term(term())
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.put_term(term("t_000000000002", text="other"))
            store.delete_term("t_000000000001")
            store.add_match("t_1", T0)
            store.add_change(Change("c_1", "x", "add", None, None, None, None, T0))
            store.bump_version()
            raise RuntimeError
    assert [t.term_id for t in store.list_terms()] == ["t_000000000001"]
    assert store.count_matches("t_1", T0) == 0 and store.list_changes(None, None) == []
    assert store.get_version() == 0


def test_nested_transaction_commits_with_outer(store):
    with store.transaction():
        with store.transaction():
            store.bump_version()
        store.bump_version()
    assert store.get_version() == 2


def test_sqlite_schema_and_persistence(tmp_path):
    path = tmp_path / "x.db"
    s = SqliteStore(str(path))
    assert s._conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert s._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    s.put_term(term())
    s.close()
    s2 = SqliteStore(str(path))
    assert s2.get_term("t_000000000001") == term()
    s2._conn.execute("PRAGMA user_version = 9")
    s2.close()
    from lexwheel_core import LexwheelError
    with pytest.raises(LexwheelError):
        SqliteStore(str(path))


def test_sqlite_unique_identity_index(tmp_path):
    import sqlite3
    s = SqliteStore(str(tmp_path / "x.db"))
    s.put_term(term())
    with pytest.raises(sqlite3.IntegrityError):
        s.put_term(term("t_000000000002"))


def test_store_from_url(tmp_path):
    assert isinstance(store_from_url("memory://"), MemoryStore)
    assert isinstance(store_from_url(f"sqlite:///{tmp_path}/a.db"), SqliteStore)  # tmp_path is absolute
    assert isinstance(store_from_url("sqlite:///:memory:"), SqliteStore)
    for bad in ("postgres://x", "sqlite:rel.db"):
        with pytest.raises(ValueError):
            store_from_url(bad)
