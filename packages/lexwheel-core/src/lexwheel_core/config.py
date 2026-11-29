"""Layered configuration: package defaults, app file or dict, environment.

A key listed under ``[locks].keys`` by an earlier layer cannot be set by a later one.
"""

from __future__ import annotations

import json
import os
import tomllib
import warnings
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

from .errors import ConfigError, ConfigLockedError

ENV_PREFIX = "LEXWHEEL_"
ENV_CONFIG_PATH = "LEXWHEEL_CONFIG"
_THRESHOLD_PREFIXES = ("lexwheel.bands.", "lexwheel.retirement.")
_warned = False


class DefaultThresholdsWarning(UserWarning):
    """Band or retirement thresholds are still the library defaults."""


class ConfigEntry(NamedTuple):
    """One effective configuration key, its value and the layer that set it."""

    key: str
    value: Any
    source: str


def _flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        key = f"{prefix}{k}"
        if isinstance(v, Mapping):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _load_defaults() -> dict[str, Any]:
    text = resources.files("lexwheel_core").joinpath("defaults.toml").read_text("utf-8")
    return _flatten(tomllib.loads(text))


_DEFAULTS = _load_defaults()


def _coerce(key: str, value: Any, *, from_env: bool) -> Any:
    default = _DEFAULTS[key]
    if from_env:
        text = str(value).strip()
        try:
            if isinstance(default, bool):
                if text.lower() not in {"1", "0", "true", "false", "yes", "no"}:
                    raise ValueError(text)
                return text.lower() in {"1", "true", "yes"}
            if isinstance(default, int):
                return int(text)
            if isinstance(default, float):
                return float(text)
            if isinstance(default, list):
                parsed = json.loads(text) if text.startswith("[") else [
                    p.strip() for p in text.split(",") if p.strip()
                ]
                value = parsed
        except ValueError as exc:
            raise ConfigError(f"{key}: cannot parse {text!r} from environment") from exc
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, float):
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        value = float(value) if ok else value
    elif isinstance(default, list):
        ok = isinstance(value, list) and all(isinstance(i, str) for i in value)
    else:
        ok = isinstance(value, str)
    if not ok:
        raise ConfigError(f"{key}: expected {type(default).__name__}, got {value!r}")
    return value


def _env_layer(environ: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, raw in environ.items():
        if not name.startswith(ENV_PREFIX) or name == ENV_CONFIG_PATH:
            continue
        rest = name[len(ENV_PREFIX):].lower()
        if "__" in rest:
            section, _, key = rest.partition("__")
            candidates = [f"lexwheel.{section}.{key}", f"{section}.{key}"]
        else:
            candidates = [rest]
        match = next((c for c in candidates if c in _DEFAULTS), None)
        if match is None:
            raise ConfigError(f"unknown configuration environment variable {name}")
        out[match] = (name, raw)
    return out


class Config:
    """Effective configuration with per-key provenance."""

    def __init__(self, entries: dict[str, ConfigEntry]) -> None:
        self._entries = entries

    @classmethod
    def load(
        cls,
        source: str | Path | Mapping[str, Any] | None = None,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> Config:
        """Build a config from defaults, an optional file or dict, then the environment."""
        env = os.environ if environ is None else environ
        entries = {k: ConfigEntry(k, v, "defaults") for k, v in _DEFAULTS.items()}
        locked: set[str] = set()

        def apply(layer: dict[str, Any], label: str, from_env: bool = False) -> None:
            for key in layer:
                if key not in _DEFAULTS:
                    raise ConfigError(f"unknown configuration key {key!r} in {label}")
                if key in locked and key != "locks.keys":
                    raise ConfigLockedError(f"{key} is locked and cannot be set by {label}")
            for key, raw in layer.items():
                src = label
                if from_env:
                    src, raw = raw
                    src = f"env:{src}"
                value = _coerce(key, raw, from_env=from_env)
                if key == "locks.keys":
                    unknown = [k for k in value if k not in _DEFAULTS]
                    if unknown:
                        raise ConfigError(f"locks.keys names unknown keys: {unknown}")
                    value = sorted(locked | set(value))
                entries[key] = ConfigEntry(key, value, src)
            locked.update(entries["locks.keys"].value)

        path = source
        if path is None and env.get(ENV_CONFIG_PATH):
            path = env[ENV_CONFIG_PATH]
        if isinstance(path, Mapping):
            apply(_flatten(path), "dict")
        elif path is not None:
            p = Path(path)
            with p.open("rb") as fh:
                apply(_flatten(tomllib.load(fh)), f"file:{p}")
        apply(_env_layer(env), "env", from_env=True)
        cfg = cls(entries)
        cfg._validate()
        return cfg

    def _validate(self) -> None:
        direct, indicator = self.bands
        if not 0.0 < indicator < direct <= 1.0:
            raise ConfigError("lexwheel.bands: need 0 < indicator < direct <= 1")
        if not 0.0 < self.get("lexwheel.retirement.decay_factor") <= 1.0:
            raise ConfigError("lexwheel.retirement.decay_factor must be in (0, 1]")
        for key in (
            "lexwheel.retirement.inactivity_days",
            "lexwheel.retirement.declining_days",
            "lexwheel.retirement.recovery_min_matches",
            "lexwheel.retention.match_events_days",
        ):
            if self.get(key) < 1:
                raise ConfigError(f"{key} must be at least 1")

    def get(self, key: str) -> Any:
        """Return the effective value of a dotted key."""
        try:
            return self._entries[key].value
        except KeyError:
            raise ConfigError(f"unknown configuration key {key!r}") from None

    @property
    def bands(self) -> tuple[float, float]:
        """The (direct, indicator) weight thresholds."""
        return (self.get("lexwheel.bands.direct"), self.get("lexwheel.bands.indicator"))

    def explain(self) -> list[ConfigEntry]:
        """Every effective key with its value and the layer it came from."""
        return [self._entries[k] for k in sorted(self._entries)]

    def default_threshold_keys(self) -> list[str]:
        """Band and retirement keys that still carry their library default."""
        return sorted(
            k for k, e in self._entries.items()
            if k.startswith(_THRESHOLD_PREFIXES) and e.source == "defaults"
        )

    def warn_if_defaults(self) -> None:
        """Emit DefaultThresholdsWarning once per process unless acknowledged."""
        global _warned
        if _warned or self.get("acknowledge_defaults"):
            return
        keys = self.default_threshold_keys()
        if not keys:
            return
        _warned = True
        warnings.warn(
            DefaultThresholdsWarning(
                "lexwheel is using default thresholds tuned on clinical text only: "
                + ", ".join(keys)
                + ". Set them explicitly or set acknowledge_defaults = true."
            ),
            stacklevel=4,
        )


def _reset_warning_state() -> None:
    """Forget that the default-thresholds warning fired (for tests)."""
    global _warned
    _warned = False
