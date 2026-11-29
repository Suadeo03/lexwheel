import os
from pathlib import Path

import pytest
import yaml

from conftest import ACK, Clock
from lexwheel_core import Catalog, DuplicateTermError, ImportFormatError

GRAVITY = Path(os.environ.get(
    "UNSAID_GRAVITY_DIR", Path(__file__).resolve().parents[5] / "unsaid_1.1" / "config" / "gravity"))
needs_unsaid = pytest.mark.skipif(not GRAVITY.is_dir(), reason=f"Unsaid dictionaries not found at {GRAVITY}")

NATIVE = """
lexwheel: 1
terms:
  - text: "can't afford groceries"
    label: food-insecurity
    weight: 0.92
    lang: en
    tags: [setting:primary-care]
    expires_at: 2027-03-31
    kind: literal
    flags: [alert_on_negated]
    notes: "PRAPARE"
  - {text: "old phrase", label: food-insecurity, weight: 0.5, status: retired, term_id: t_ignored00000}
  - {text: "declining one", label: food-insecurity, weight: 0.5, status: declining}
"""


def test_native_import_fields(tmp_path):
    p = tmp_path / "in.yaml"
    p.write_text(NATIVE)
    cat = Catalog("memory://", config=ACK, clock=Clock())
    r = cat.import_yaml(p, actor="me")
    assert (r.total, r.added, r.skipped) == (3, 3, [])
    t = next(t for t in cat.terms() if t.text.startswith("can't"))
    assert t.lang == "en" and t.expires_at.isoformat().startswith("2027-03-31T00:00") and t.created_by == "me"
    assert t.flags == {"alert_on_negated"} and t.tags == {"setting:primary-care"} and t.notes == "PRAPARE"
    [old] = cat.terms(statuses=("retired",))
    assert old.text == "old phrase" and old.term_id != "t_ignored00000"
    assert {t.text: t.status for t in cat.terms()}["declining one"] == "active"   # only 'retired' is honoured


@pytest.mark.parametrize("doc", ["terms: []", "lexwheel: 2\nterms: []", "lexwheel: 1\nterms: {}",
                                 "lexwheel: 1\nterms: [{text: a, label: b}]",
                                 "lexwheel: 1\nterms: [{text: a, label: b, weight: 1, bogus: 1}]",
                                 "lexwheel: 1\nterms: [{text: a, label: B, weight: 1}]", "a: [unclosed"])
def test_bad_native_files(tmp_path, doc):
    p = tmp_path / "bad.yaml"
    p.write_text(doc)
    cat = Catalog("memory://", config=ACK)
    with pytest.raises(ImportFormatError):
        cat.import_yaml(p)
    assert cat.terms() == []


def test_duplicate_merges_tags(tmp_path):
    p = tmp_path / "in.yaml"
    p.write_text(
        "lexwheel: 1\nterms:\n"
        "  - {text: a b, label: x, weight: 0.5, tags: [declared:direct]}\n"
        "  - {text: a b, label: x, weight: 0.5, tags: [declared:indicator]}\n"
    )
    cat = Catalog("memory://", config=ACK)
    r = cat.import_yaml(p)
    assert (r.added, len(r.skipped)) == (1, 1)
    assert cat.terms()[0].tags == {"declared:direct", "declared:indicator"}
    v = cat.version()
    cat.import_yaml(p)                                    # second import changes nothing
    assert cat.version() == v


def test_duplicate_modes(tmp_path):
    p = tmp_path / "in.yaml"
    p.write_text("lexwheel: 1\nterms:\n  - {text: a b, label: x, weight: 0.5}\n  - {text: A  B, label: x, weight: 0.9}\n")
    skip = Catalog("memory://", config=ACK)
    r = skip.import_yaml(p)
    assert (r.added, len(r.skipped), skip.terms()[0].weight) == (1, 1, 0.5)
    assert r.skipped[0].existing_term_id == skip.terms()[0].term_id
    mx = Catalog("memory://", config=ACK)
    r = mx.import_yaml(p, on_duplicate="max_weight")
    assert (r.added, r.updated, mx.terms()[0].weight, mx.terms()[0].original_weight) == (1, 1, 0.9, 0.9)
    err = Catalog("memory://", config=ACK)
    with pytest.raises(DuplicateTermError):
        err.import_yaml(p, on_duplicate="error")
    assert err.terms() == [] and err.version() == "0"          # rolled back
    with pytest.raises(ValueError):
        err.import_yaml(p, on_duplicate="bogus")  # type: ignore[arg-type]


def test_export_then_reimport_roundtrips(tmp_path, store):
    cat = Catalog(store, config=ACK, clock=Clock())
    cat.add("zeta", label="b", weight=0.5)
    cat.add("alpha", label="b", weight=0.5, lang="fr-CA", tags={"k:v", "z"}, flags={"alert_on_negated"},
            notes="it\u2019s", expires_at="2030-01-01T06:30:00Z")
    cat.add("pattern {x}", label="a", weight=0.7, kind="template", payload={"slots": {"x": ["1", "2"]}})
    cat.add("sentence one", label="a", weight=0.4, kind="anchor")
    gone = cat.add("old", label="a", weight=0.4)
    cat.retire(gone.term_id)
    out = tmp_path / "out.yaml"
    cat.export_yaml(out)
    doc = yaml.safe_load(out.read_text())
    assert doc["lexwheel"] == 1
    keys = [(t["label"], t["text"], t.get("lang", "")) for t in doc["terms"]]
    assert keys == sorted(keys)
    assert all("status" in t and t["term_id"].startswith("t_") for t in doc["terms"])
    v = cat.version()
    r = cat.import_yaml(out, on_duplicate="skip")
    assert (r.added, len(r.skipped)) == (0, 5) and cat.version() == v      # no-op import
    # a fresh catalog reproduces the same export byte for byte, retired term included
    fresh = Catalog("memory://", config=ACK, clock=Clock())
    fresh.import_yaml(out)
    out2 = tmp_path / "out2.yaml"
    fresh.export_yaml(out2)
    strip = lambda s: "\n".join(l for l in s.splitlines() if "term_id" not in l)
    assert strip(out.read_text()) == strip(out2.read_text())
    only_active = tmp_path / "a.yaml"
    cat.export_yaml(only_active, statuses=("active",))
    assert "old" not in [t["text"] for t in yaml.safe_load(only_active.read_text())["terms"]]


def test_export_is_stable(tmp_path):
    cat = Catalog("memory://", config=ACK)
    for t in ("b b", "a a", "c c"):
        cat.add(t, label="x", weight=0.5)
    cat.export_yaml(tmp_path / "1.yaml")
    cat.export_yaml(tmp_path / "2.yaml")
    assert (tmp_path / "1.yaml").read_text() == (tmp_path / "2.yaml").read_text()


@needs_unsaid
def test_unsaid_import_counts_match_the_files():
    phrases = yaml.safe_load((GRAVITY / "domain_phrases.yaml").read_text())
    semantic = yaml.safe_load((GRAVITY / "domain_phrases_semantic.yaml").read_text())
    cross = yaml.safe_load((GRAVITY / "domain_phrases_cross.yaml").read_text())["cross_domain_patterns"]
    n_lit = sum(len(v) for d in phrases.values() for v in d.values())
    n_syn = sum(len(d.get("synonyms") or {}) for d in semantic.values())
    n_tpl = sum(len(d.get("templates") or []) for d in semantic.values())
    n_anc = sum(len(d.get("anchors") or []) for d in semantic.values())
    cat = Catalog("memory://", config=ACK, clock=Clock())
    r = cat.import_yaml(GRAVITY, format="unsaid")
    print(f"\nUnsaid import: total={r.total} added={r.added} skipped={len(r.skipped)} by_kind={r.by_kind}")
    for s in r.skipped:
        print("  skipped duplicate:", s)
    assert r.total == n_lit + n_syn + n_tpl + n_anc + len(cross)
    assert r.added + len(r.skipped) == r.total and r.updated == 0
    assert r.by_kind.get("cross_rule") == len(cross)
    all_terms = cat.terms(statuses=("active", "declining", "retired"))
    assert len(all_terms) == r.added and all(t.lang == "en" for t in all_terms)
    rule = next(t for t in all_terms if t.kind == "cross_rule" and t.text == "food_financial_cant_afford_food")
    assert rule.label == "food-insecurity" and rule.weight == 0.92
    assert rule.payload["secondary_labels"] == {"financial-strain": 0.7}
    assert rule.payload["requires_both"] is False
    both = next(t for t in all_terms if t.text == "food_financial_splitting_pills_skipping_meals")
    assert both.payload["requires_both"] is True and "food bank" in both.payload["co_occurring"]
    lit = next(t for t in all_terms if t.text == "skipping meals" and t.kind == "literal")
    assert lit.tags == {"declared:direct"}
    unresolved = cat.check(["template-unresolved"])
    print(f"template-unresolved issues in Unsaid dictionaries: {len(unresolved)}")
    for i in unresolved:
        print("  ", i.message)
    assert all(i.severity == "error" for i in unresolved)


@needs_unsaid
def test_unsaid_single_file_and_bad_path(tmp_path):
    cat = Catalog("memory://", config=ACK)
    r = cat.import_yaml(GRAVITY / "domain_phrases_cross.yaml", format="unsaid")
    assert set(r.by_kind) == {"cross_rule"}
    (tmp_path / "x.yaml").write_text("a: 1")
    with pytest.raises(ImportFormatError):
        cat.import_yaml(tmp_path / "x.yaml", format="unsaid")
    with pytest.raises(ImportFormatError):
        cat.import_yaml(tmp_path, format="unsaid")        # directory missing the three files


def test_unsaid_flags_retired_and_excluded(tmp_path):
    (tmp_path / "domain_phrases.yaml").write_text(
        "d:\n  direct:\n    - {phrase: aa bb, weight: 0.9, retired: true}\n"
        "    - {phrase: cc dd, weight: 0.9, excluded: true}\n  oblique:\n    - {phrase: ee ff, weight: 0.2}\n")
    cat = Catalog("memory://", config=ACK)
    cat.import_yaml(tmp_path / "domain_phrases.yaml", format="unsaid")
    assert [t.text for t in cat.terms(statuses=("retired",))] == ["aa bb"]
    assert cat.terms() == [cat.terms()[0]] and cat.terms()[0].text == "ee ff"
    assert [i.code for i in cat.check()] == []
