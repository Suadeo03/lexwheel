import warnings

import pytest

from lexwheel_core import Catalog, ConfigError, ConfigLockedError, DefaultThresholdsWarning
from lexwheel_core.config import Config, _reset_warning_state


def src(cfg, key):
    return {e.key: e.source for e in cfg.explain()}[key]


def test_defaults():
    c = Config.load(environ={})
    assert c.get("lexwheel.bands.direct") == 0.75 and c.get("lexwheel.retirement.inactivity_days") == 60
    assert c.get("lexwheel.store.url") == "sqlite:///lexwheel.db" and c.get("lexwheel.checks.deny_list") == []
    assert c.get("lexwheel.retention.match_events_days") == 400 and c.get("acknowledge_defaults") is False
    assert {e.source for e in c.explain()} == {"defaults"}


def test_layer_order_file_then_env(tmp_path):
    f = tmp_path / "lexwheel.toml"
    f.write_text("[lexwheel.retirement]\ninactivity_days = 45\ndeclining_days = 30\n")
    env = {"LEXWHEEL_RETIREMENT__INACTIVITY_DAYS": "30"}
    c = Config.load(f, environ=env)
    assert c.get("lexwheel.retirement.inactivity_days") == 30          # env beats file
    assert c.get("lexwheel.retirement.declining_days") == 30           # file beats default
    assert c.get("lexwheel.retirement.decay_factor") == 0.75
    assert src(c, "lexwheel.retirement.inactivity_days") == "env:LEXWHEEL_RETIREMENT__INACTIVITY_DAYS"
    assert src(c, "lexwheel.retirement.declining_days").startswith("file:")
    assert src(c, "lexwheel.retirement.decay_factor") == "defaults"


def test_dict_layer_and_config_path_env(tmp_path):
    assert Config.load({"lexwheel": {"bands": {"direct": 0.8}}}, environ={}).get("lexwheel.bands.direct") == 0.8
    f = tmp_path / "c.toml"
    f.write_text("[lexwheel.store]\nurl = 'memory://'\n")
    c = Config.load(environ={"LEXWHEEL_CONFIG": str(f)})
    assert c.get("lexwheel.store.url") == "memory://"
    explicit = Config.load({"lexwheel": {"store": {"url": "sqlite:///x.db"}}}, environ={"LEXWHEEL_CONFIG": str(f)})
    assert explicit.get("lexwheel.store.url") == "sqlite:///x.db"


def test_env_value_types():
    env = {"LEXWHEEL_ACKNOWLEDGE_DEFAULTS": "true", "LEXWHEEL_BANDS__DIRECT": "0.9",
           "LEXWHEEL_CHECKS__DENY_LIST": "broke, ppd", "LEXWHEEL_STORE__URL": "memory://"}
    c = Config.load(environ=env)
    assert (c.get("acknowledge_defaults"), c.get("lexwheel.bands.direct")) == (True, 0.9)
    assert c.get("lexwheel.checks.deny_list") == ["broke", "ppd"] and c.get("lexwheel.store.url") == "memory://"


def test_lock_violation_raises(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text("[lexwheel.bands]\ndirect = 0.8\n[locks]\nkeys = ['lexwheel.bands.direct']\n")
    assert Config.load(f, environ={}).get("lexwheel.bands.direct") == 0.8     # setting and locking in one layer is fine
    with pytest.raises(ConfigLockedError):
        Config.load(f, environ={"LEXWHEEL_BANDS__DIRECT": "0.9"})
    with pytest.raises(ConfigLockedError):
        Config.load({"locks": {"keys": ["lexwheel.store.url"]}, "lexwheel": {"store": {"url": "memory://"}}},
                    environ={"LEXWHEEL_STORE__URL": "memory://"})
    # unlocked keys still settable
    assert Config.load(f, environ={"LEXWHEEL_RETIREMENT__INACTIVITY_DAYS": "5"}).get(
        "lexwheel.retirement.inactivity_days") == 5


def test_lock_from_a_later_layer_cannot_unlock():
    c = Config.load({"locks": {"keys": ["lexwheel.store.url"]}}, environ={"LEXWHEEL_LOCKS__KEYS": "lexwheel.bands.direct"})
    assert sorted(c.get("locks.keys")) == ["lexwheel.bands.direct", "lexwheel.store.url"]


@pytest.mark.parametrize("bad", [
    {"lexwheel": {"bogus": {"x": 1}}}, {"lexwheel": {"bands": {"direct": "high"}}},
    {"lexwheel": {"bands": {"direct": 0.3}}}, {"lexwheel": {"retirement": {"inactivity_days": 0}}},
    {"lexwheel": {"retirement": {"decay_factor": 1.5}}}, {"locks": {"keys": ["nope"]}},
    {"lexwheel": {"retirement": {"inactivity_days": 1.5}}}])
def test_invalid_config(bad):
    with pytest.raises(ConfigError):
        Config.load(bad, environ={})


def test_bad_env():
    for env in ({"LEXWHEEL_BANDS__NOPE": "1"}, {"LEXWHEEL_RETIREMENT__INACTIVITY_DAYS": "x"}):
        with pytest.raises(ConfigError):
            Config.load(environ=env)


def test_default_thresholds_warning_fires_once_and_names_keys():
    with pytest.warns(DefaultThresholdsWarning) as rec:
        Catalog("memory://")
    msg = str(rec[0].message)
    assert "lexwheel.bands.direct" in msg and "lexwheel.retirement.inactivity_days" in msg
    assert issubclass(DefaultThresholdsWarning, UserWarning)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Catalog("memory://")                         # second open in the same process: silent


def test_warning_lists_only_keys_still_at_default():
    cfg = {"lexwheel": {"bands": {"direct": 0.8}}}
    with pytest.warns(DefaultThresholdsWarning) as rec:
        Catalog("memory://", config=cfg)
    msg = str(rec[0].message)
    assert "lexwheel.bands.direct" not in msg and "lexwheel.bands.indicator" in msg


def test_acknowledged_defaults_do_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Catalog("memory://", config={"acknowledge_defaults": True})
    _reset_warning_state()
    all_set = {"lexwheel": {"bands": {"direct": 0.75, "indicator": 0.4},
                            "retirement": {"inactivity_days": 60, "declining_days": 90,
                                           "decay_factor": 0.75, "recovery_min_matches": 1}}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Catalog("memory://", config=all_set)         # explicitly set, even to the default values


def test_catalog_uses_configured_bands_and_store(tmp_path):
    cfg = {"acknowledge_defaults": True, "lexwheel": {"bands": {"direct": 0.9, "indicator": 0.5},
                                                      "store": {"url": f"sqlite:///{tmp_path}/c.db"}}}
    cat = Catalog(config=cfg)
    assert cat.add("a b", label="x", weight=0.8).band == "indicator"
    assert (tmp_path / "c.db").exists()
