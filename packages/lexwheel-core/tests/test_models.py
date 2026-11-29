import pytest
from pydantic import ValidationError

from conftest import T0
from lexwheel_core import Term
from lexwheel_core.models import normalise_lang


def make(**kw):
    base = dict(term_id="t_aaaaaaaaaaaa", text="hello", label="greet", weight=0.5,
                status_changed_at=T0, created_at=T0, updated_at=T0)
    base.update(kw)
    return Term(**base)


@pytest.mark.parametrize("w,band", [(0.75, "direct"), (0.7499, "indicator"), (0.40, "indicator"),
                                    (0.3999, "oblique"), (0.0, "oblique"), (1.0, "direct")])
def test_band_boundaries(w, band):
    assert make(weight=w).band == band


def test_band_uses_configured_thresholds():
    assert make(weight=0.6).with_bands(0.6, 0.2).band == "direct"


def test_band_is_not_input_or_stored():
    with pytest.raises(ValidationError):
        make(band="direct")
    assert "band" not in make().snapshot()


def test_text_rules():
    assert make(text="  can’t afford  ").text == "can't afford"
    for bad in ("", "   ", "x" * 201):
        with pytest.raises(ValueError):
            make(text=bad)
    assert len(make(text="x" * 200).text) == 200


@pytest.mark.parametrize("label", ["Food", "-a", "a b", "", "a" * 65])
def test_bad_labels(label):
    with pytest.raises(ValueError):
        make(label=label)


def test_weight_range_and_original_default():
    with pytest.raises(ValueError):
        make(weight=1.01)
    with pytest.raises(ValueError):
        make(weight=-0.1)
    assert make(weight=0.3).original_weight == 0.3


@pytest.mark.parametrize("raw,out", [("fr-ca", "fr-CA"), ("zh-hant", "zh-Hant"), ("EN", "en"),
                                     ("zh-hant-tw", "zh-Hant-TW"), ("es-419", "es-419")])
def test_lang_normalisation(raw, out):
    assert normalise_lang(raw) == out
    assert make(lang=raw).lang == out


@pytest.mark.parametrize("bad", ["e", "english-", "en_US", "", "12"])
def test_invalid_lang(bad):
    with pytest.raises(ValueError):
        make(lang=bad)


def test_tags():
    assert make(tags=["Industry:Logistics"]).tags == {"industry:logistics"}
    with pytest.raises(ValueError):
        make(tags=["bad tag"])


def test_naive_datetimes_are_utc():
    from datetime import datetime
    assert make(expires_at=datetime(2026, 5, 1)).expires_at.tzinfo is not None
    assert make(expires_at="2026-12-01").expires_at.hour == 0


def test_payload_shapes():
    make(kind="synonym_group", payload={"values": ["a"]})
    make(kind="template", text="{x} y", payload={"slots": {"x": ["a"]}})
    make(kind="template", text="{x} y")
    make(kind="cross_rule", payload={"triggers": ["a"], "requires_both": True,
                                     "secondary_labels": {"other": 0.5}})
    for kind, payload in [("synonym_group", None), ("literal", {"a": 1}), ("anchor", {"a": 1}),
                          ("template", {"slots": {"x": "notalist"}}), ("cross_rule", {}),
                          ("cross_rule", {"triggers": ["a"], "secondary_labels": {"o": 2}})]:
        with pytest.raises(ValueError):
            make(kind=kind, payload=payload)
