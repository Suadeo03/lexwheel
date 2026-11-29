from datetime import timedelta

import pytest

from conftest import ACK, T0, Clock
from lexwheel_core import Catalog


def day(n):
    return T0 + timedelta(days=n)


def test_decline_at_day_61_not_60(cat):
    t = cat.add("a b", label="x", weight=0.8)
    assert cat.sweep(day(60)) == []
    [tr] = cat.sweep(day(61))
    assert (tr.from_status, tr.to_status, tr.reason) == ("active", "declining", "inactive")
    d = cat.get(t.term_id)
    assert d.status == "declining" and d.weight == 0.6 and d.original_weight == 0.8
    assert d.status_changed_at == day(61)


def test_decline_counts_from_last_match(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.record_match(t.term_id, at=day(30))
    assert cat.sweep(day(90)) == []
    assert len(cat.sweep(day(91))) == 1


def test_retire_at_day_91_of_declining_not_90(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.sweep(day(61))
    assert cat.sweep(day(61 + 90)) == []
    [tr] = cat.sweep(day(61 + 91))
    assert (tr.to_status, tr.reason) == ("retired", "inactive")
    assert cat.get(t.term_id).status == "retired"
    assert cat.terms() == [] and len(cat.terms(statuses=("retired",))) == 1


def test_expiry(cat):
    t = cat.add("a b", label="x", weight=0.8, expires_at=day(10))
    assert cat.sweep(day(10) - timedelta(seconds=1)) == []
    [tr] = cat.sweep(day(10))
    assert (tr.to_status, tr.reason) == ("retired", "expired")
    assert cat.get(t.term_id).status == "retired"


def test_expired_terms_never_decline(cat):
    t = cat.add("a b", label="x", weight=0.8, expires_at=day(500))
    assert cat.sweep(day(400)) == []
    assert cat.get(t.term_id).status == "active"


def test_expiry_beats_recovery_and_retire(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.sweep(day(61))
    cat.update(t.term_id, expires_at=day(70))
    cat.record_match(t.term_id, at=day(65))
    [tr] = cat.sweep(day(71))
    assert tr.reason == "expired"


@pytest.mark.parametrize("needed,matches,recovers", [(1, 1, True), (1, 0, False), (3, 2, False), (3, 3, True)])
def test_recovery_min_matches(store, needed, matches, recovers):
    cfg = {**ACK, "lexwheel": {"retirement": {"recovery_min_matches": needed}}}
    cat = Catalog(store, config=cfg, clock=Clock())
    t = cat.add("a b", label="x", weight=0.8)
    cat.sweep(day(61))
    for i in range(matches):
        cat.record_match(t.term_id, at=day(62 + i))
    cat.sweep(day(70))
    got = cat.get(t.term_id)
    if recovers:
        assert (got.status, got.weight, got.status_changed_at) == ("active", 0.8, day(70))
    else:
        assert got.status == "declining" and got.weight == 0.6


def test_matches_before_decline_do_not_recover(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.record_match(t.term_id, at=day(1))
    cat.sweep(day(62))
    assert cat.get(t.term_id).status == "declining"
    cat.sweep(day(63))
    assert cat.get(t.term_id).status == "declining"


def test_idempotent_for_fixed_now(cat):
    cat.add("a b", label="x", weight=0.8)
    cat.add("c d", label="x", weight=0.8, expires_at=day(5))
    first = cat.sweep(day(70))
    v = cat.version()
    assert len(first) == 2
    assert cat.sweep(day(70)) == [] and cat.version() == v


def test_transitions_are_logged(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.sweep(day(61))
    c = cat.changes(t.term_id)[-1]
    assert (c.action, c.reason) == ("sweep", "inactive")
    assert c.before["status"] == "active" and c.after["status"] == "declining"


def test_sweep_bumps_version_only_on_change(cat):
    cat.add("a b", label="x", weight=0.8)
    v = cat.version()
    cat.sweep(day(1))
    assert cat.version() == v
    cat.sweep(day(61))
    assert int(cat.version()) > int(v)


def test_match_event_retention(store):
    store_cat = Catalog(store, config={**ACK, "lexwheel": {"retention": {"match_events_days": 10}}}, clock=Clock())
    t = store_cat.add("a b", label="x", weight=0.8)
    store_cat.record_match(t.term_id, at=day(0))
    store_cat.record_match(t.term_id, at=day(20))
    store_cat.sweep(day(25))
    assert store.count_matches(t.term_id, day(-1)) == 1


def test_manual_weight_change_survives_decline_and_recovery(cat):
    t = cat.add("a b", label="x", weight=0.8)
    cat.update(t.term_id, weight=0.9)
    cat.sweep(day(61))
    assert cat.get(t.term_id).weight == 0.675
