from datetime import timedelta

import pytest

from conftest import T0
from lexwheel_core import Catalog, DuplicateTermError


def test_add_get_assigns_id_and_defaults(cat):
    t = cat.add("Free Shipping", label="offer", weight=0.6)
    assert t.term_id.startswith("t_") and len(t.term_id) == 14
    assert t.status == "active" and t.original_weight == 0.6 and t.created_at == T0
    assert cat.get(t.term_id) == t
    with pytest.raises(KeyError):
        cat.get("t_nope")


def test_identity_includes_lang(cat):
    a = cat.add("Hello  World", label="g", weight=0.5)
    with pytest.raises(DuplicateTermError) as exc:
        cat.add("hello world", label="g", weight=0.9)
    assert exc.value.existing_id == a.term_id
    cat.add("hello world", label="g", weight=0.5, lang="en")      # different lang: allowed
    cat.add("hello world", label="other", weight=0.5)             # different label: allowed
    with pytest.raises(DuplicateTermError):
        cat.add("Hello World", label="g", weight=0.5, lang="EN")


def test_update_rules(cat, clock):
    t = cat.add("a b", label="x", weight=0.5)
    other = cat.add("c d", label="x", weight=0.5)
    clock.now += timedelta(days=1)
    u = cat.update(t.term_id, weight=0.9, notes="n", actor="me")
    assert (u.weight, u.original_weight, u.notes) == (0.9, 0.9, "n")
    for field in ("term_id", "status", "band"):
        with pytest.raises(ValueError):
            cat.update(t.term_id, **{field: "x"})
    with pytest.raises(DuplicateTermError):
        cat.update(t.term_id, text="C  D")
    with pytest.raises(ValueError):
        cat.update(t.term_id, weight=3)
    assert cat.get(t.term_id).weight == 0.9
    assert cat.update(other.term_id, lang="fr-ca").lang == "fr-CA"


def test_update_noop_does_not_bump_version(cat):
    t = cat.add("a b", label="x", weight=0.5)
    v = cat.version()
    cat.update(t.term_id, weight=0.5)
    assert cat.version() == v


def test_remove_keeps_change_log(cat):
    t = cat.add("a b", label="x", weight=0.5)
    cat.remove(t.term_id, actor="me")
    with pytest.raises(KeyError):
        cat.get(t.term_id)
    log = cat.changes(t.term_id)
    assert [c.action for c in log] == ["add", "remove"]
    assert log[1].before["text"] == "a b" and log[1].after is None and log[1].actor == "me"
    cat.add("a b", label="x", weight=0.5)       # identity is free again


def test_retire_reactivate_restores_weight(cat):
    t = cat.add("a b", label="x", weight=0.8)
    assert cat.retire(t.term_id, reason="stale").status == "retired"
    assert cat.terms() == [] and len(cat.terms(statuses=("retired",))) == 1
    r = cat.reactivate(t.term_id)
    assert r.status == "active" and r.weight == 0.8


def test_reactivate_clears_or_resets_expiry(cat):
    t = cat.add("a b", label="x", weight=0.8, expires_at="2026-02-01")
    cat.retire(t.term_id)
    assert cat.reactivate(t.term_id).expires_at is None
    t2 = cat.add("c d", label="x", weight=0.8, expires_at="2026-02-01")
    cat.retire(t2.term_id)
    r = cat.reactivate(t2.term_id, expires_at="2030-01-01")
    assert r.status == "active" and r.expires_at.year == 2030


def test_exclude_include(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.exclude(t.term_id)
    assert cat.terms() == [] and "excluded" in cat.get(t.term_id).flags
    cat.include(t.term_id)
    assert len(cat.terms()) == 1


def test_terms_returns_copies(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.terms()[0].weight = 0.1
    cat.terms()[0].tags = frozenset({"zz"})
    assert cat.get(t.term_id).weight == 0.8 and cat.get(t.term_id).tags == frozenset()


def test_lang_filtering(cat):
    cat.add("bonjour", label="g", weight=.5, lang="fr")
    cat.add("allo", label="g", weight=.5, lang="fr-CA")
    cat.add("salut", label="g", weight=.5, lang="fr-FR")
    cat.add("hello", label="g", weight=.5, lang="en")
    cat.add("acme", label="g", weight=.5)
    texts = lambda **kw: sorted(t.text for t in cat.terms(**kw))
    assert texts(lang="fr-CA") == ["acme", "allo", "bonjour"]          # not en, not fr-FR
    assert texts(lang="fr") == ["acme", "allo", "bonjour", "salut"]
    assert texts(lang="fr", include_neutral=False) == ["allo", "bonjour", "salut"]
    assert len(texts()) == 5
    with pytest.raises(ValueError):
        cat.terms(lang="not a tag")


def test_tag_filtering(cat):
    cat.add("a b", label="x", weight=.5, tags={"industry:logistics"})
    cat.add("c d", label="x", weight=.5, tags={"industry:retail"})
    cat.add("e f", label="x", weight=.5)
    names = lambda **kw: sorted(t.text for t in cat.terms(**kw))
    assert names(tags={"industry:logistics"}) == ["a b", "e f"]
    assert names(tags={"industry:logistics"}, tags_only=True) == ["a b"]
    assert names(tags=set()) == ["a b", "c d", "e f"]
    assert names(tags={"industry:logistics", "industry:retail"}, tags_only=True) == ["a b", "c d"]


def test_kinds_and_label_filter(cat):
    cat.add("a b", label="x", weight=.5)
    cat.add("a sentence here", label="x", weight=.5, kind="anchor")
    cat.add("c d", label="y", weight=.5)
    assert [t.text for t in cat.terms("x", kinds=["anchor"])] == ["a sentence here"]
    assert len(cat.terms("x")) == 2


def test_terms_for_single_tenant(cat):
    cat.add("a b", label="x", weight=.5, tags={"k:v"})
    assert len(cat.terms_for()) == 1
    assert len(cat.terms_for(tags={"k:v"}, lang="en")) == 1
    with pytest.raises(ValueError):
        cat.terms_for("tenant-1")


def test_version_bumps_on_writes_but_not_matches(cat):
    v0 = cat.version()
    t = cat.add("a b", label="x", weight=.5)
    v1 = cat.version()
    assert int(v1) > int(v0)
    cat.record_match(t.term_id)
    assert cat.version() == v1
    cat.exclude(t.term_id)
    assert int(cat.version()) > int(v1)


def test_record_match_updates_last_matched_and_errors(cat, clock):
    t = cat.add("a b", label="x", weight=.5)
    clock.now += timedelta(days=3)
    cat.record_match(t.term_id)
    assert cat.get(t.term_id).last_matched_at == clock.now
    with pytest.raises(KeyError):
        cat.record_match("t_missing")
    with pytest.raises(KeyError):                       # all-or-nothing
        cat.record_matches([t.term_id, "t_missing"], at="2026-06-01")
    assert cat.get(t.term_id).last_matched_at == clock.now


def test_every_write_is_logged_in_same_transaction(cat):
    t = cat.add("a b", label="x", weight=.5)
    cat.update(t.term_id, notes="n")
    cat.exclude(t.term_id)
    cat.include(t.term_id)
    cat.retire(t.term_id)
    cat.reactivate(t.term_id)
    cat.remove(t.term_id)
    assert [c.action for c in cat.changes()] == [
        "add", "update", "exclude", "include", "retire", "reactivate", "remove"]
    assert all(c.change_id.startswith("c_") for c in cat.changes())
    assert cat.changes("t_other") == []
    assert len(cat.changes(since=T0 + timedelta(days=1))) == 0


def test_failed_write_leaves_nothing_behind(cat):
    cat.add("a b", label="x", weight=.5)
    v, n = cat.version(), len(cat.changes())
    with pytest.raises(DuplicateTermError):
        cat.add("a b", label="x", weight=.9)
    assert (cat.version(), len(cat.changes())) == (v, n)


def test_use_case_b_from_design_guide(tmp_path):
    cat = Catalog(store=f"sqlite:///{tmp_path}/t.db", config={"acknowledge_defaults": True})
    bf = cat.add("black friday", label="campaign", weight=0.8, expires_at="2026-12-01", tags={"channel:web"})
    cat.add("loyalty rewards", label="program", weight=0.7)
    cat.add("free shipping", label="offer", weight=0.6, tags={"channel:email"})
    cat.record_match(bf.term_id)
    cat.sweep()
    assert [t.text for t in cat.terms(tags={"channel:web"}) if t.tags] == ["black friday"]
    cat.export_yaml(tmp_path / "catalog.yaml")
    assert (tmp_path / "catalog.yaml").read_text().startswith("lexwheel: 1")
    cat.close()
