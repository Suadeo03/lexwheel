import os
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from conftest import ACK, T0, Clock
from lexwheel_core import Catalog

GRAVITY = Path(os.environ.get(
    "UNSAID_GRAVITY_DIR", Path(__file__).resolve().parents[5] / "unsaid_1.1" / "config" / "gravity"))


def codes(cat, rule=None):
    return [(i.code, i.severity) for i in cat.check([rule] if rule else None)]


def test_band_mismatch(cat):
    cat.add("ok", label="x", weight=0.80, tags={"declared:direct"})
    cat.add("edge", label="x", weight=0.75, tags={"declared:direct"})
    cat.add("low", label="x", weight=0.74, tags={"declared:direct"})
    cat.add("high", label="x", weight=0.80, tags={"declared:indicator"})
    cat.add("none", label="x", weight=0.10)
    issues = cat.check(["band-mismatch"])
    assert sorted(cat.get(i.term_ids[0]).text for i in issues) == ["high", "low"]
    assert {i.severity for i in issues} == {"error"}


def test_duplicate_across_labels(cat):
    a = cat.add("same thing", label="x", weight=.5)
    b = cat.add("Same  Thing", label="y", weight=.5)
    cat.add("same thing", label="z", weight=.5, lang="fr")      # different lang: not a duplicate
    [i] = cat.check(["duplicate-across-labels"])
    assert i.severity == "warning" and set(i.term_ids) == {a.term_id, b.term_id}


def test_deny_listed_and_short_token(store):
    cat = Catalog(store, config={**ACK, "lexwheel": {"checks": {"deny_list": ["Broke", "ppd"]}}}, clock=Clock())
    cat.add("broke", label="x", weight=.5)
    cat.add("wic", label="x", weight=.5)
    cat.add("a b", label="x", weight=.5)            # two words: not a short token
    cat.add("abcd", label="x", weight=.5)
    assert codes(cat, "deny-listed-token") == [("deny-listed-token", "warning")]
    assert codes(cat, "short-token") == [("short-token", "warning")]
    plain = Catalog("memory://", config=ACK)
    plain.add("broke", label="x", weight=.5)
    assert plain.check(["deny-listed-token"]) == []        # ships empty


def test_template_unresolved(cat):
    cat.add("{a} and {b} and {c}", label="x", weight=.5, kind="template", payload={"slots": {"a": ["1"]}})
    cat.add("B", label="x", weight=.5, kind="synonym_group", payload={"values": ["1"]})
    cat.add("{a}", label="x", weight=.5, kind="template", payload={"slots": {"a": ["1"]}})
    cat.add("{b}", label="other", weight=.5, kind="template")          # group is under another label
    issues = cat.check(["template-unresolved"])
    msgs = sorted(i.message for i in issues)
    assert len(issues) == 2 and "['c']" in msgs[0] and "['b']" in msgs[1]
    assert {i.severity for i in issues} == {"error"}


def test_cross_rule_unknown_label(cat):
    cat.add("rule1", label="food", weight=.9, kind="cross_rule",
            payload={"triggers": ["a"], "secondary_labels": {"money": 0.7, "ghost": 0.7}})
    cat.add("a phrase", label="money", weight=.5)
    [i] = cat.check(["cross-rule-unknown-label"])
    assert "ghost" in i.message and i.severity == "warning"


def test_expired_active(cat, clock):
    cat.add("a b", label="x", weight=.5, expires_at=T0 + timedelta(days=1))
    assert cat.check(["expired-active"]) == []
    clock.now = T0 + timedelta(days=2)
    assert codes(cat, "expired-active") == [("expired-active", "info")]
    cat.sweep()
    assert cat.check(["expired-active"]) == []


def test_unknown_rule_and_retired_ignored(cat):
    with pytest.raises(ValueError):
        cat.check(["nope"])
    t = cat.add("wic", label="x", weight=.5)
    cat.retire(t.term_id)
    assert cat.check() == []


def test_plugin_fixture_passes_and_fails(pytester):
    pytester.makefile(".yaml", good="lexwheel: 1\nterms:\n  - {text: a b, label: x, weight: 0.5}\n",
                      bad="lexwheel: 1\nterms:\n  - {text: a b, label: x, weight: 0.5}\n"
                          "  - {text: c d, label: x, weight: 0.8, tags: ['declared:indicator']}\n")
    pytester.makepyfile("""
        def test_good(lexwheel_check):
            assert lexwheel_check("good.yaml") == []
        def test_bad(lexwheel_check):
            lexwheel_check("bad.yaml")
    """)
    res = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    res.assert_outcomes(passed=1, failed=1)
    assert "band-mismatch" in res.stdout.str()


@pytest.mark.skipif(not GRAVITY.is_dir(), reason="Unsaid dictionaries not found")
def test_unsaid_band_mismatches_match_spec_f1():
    """Spec 23 finding F1: sub-0.75 entries under `direct`, >=0.75 entries under `indicator`."""
    phrases = yaml.safe_load((GRAVITY / "domain_phrases.yaml").read_text())
    expect_low = sum(1 for d in phrases.values() for e in d.get("direct", []) if e["weight"] < 0.75)
    expect_high = sum(1 for d in phrases.values() for e in d.get("indicator", []) if e["weight"] >= 0.75)
    expect_oblique = sum(1 for d in phrases.values() for e in d.get("oblique", []) if e["weight"] >= 0.40)
    expect_ind_low = sum(1 for d in phrases.values() for e in d.get("indicator", []) if e["weight"] < 0.40)
    cat = Catalog("memory://", config=ACK, clock=Clock())
    cat.import_yaml(GRAVITY, format="unsaid")
    issues = cat.check(["band-mismatch"])
    literal_mismatches = [i for i in issues if cat.get(i.term_ids[0]).kind == "literal"]
    print(f"\nband-mismatch issues: {len(issues)} total; {len(literal_mismatches)} in domain_phrases.yaml "
          f"(direct<0.75: {expect_low}, indicator>=0.75: {expect_high}, "
          f"oblique>=0.40: {expect_oblique}, indicator<0.40: {expect_ind_low})")
    assert len(literal_mismatches) == expect_low + expect_high + expect_oblique + expect_ind_low
    assert len(issues) >= len(literal_mismatches)
