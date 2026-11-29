"""pytest plugin: fixture ``lexwheel_check(path)`` fails a test on error-severity issues."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from .catalog import Catalog
from .models import Issue


@pytest.fixture
def lexwheel_check() -> Callable[..., list[Issue]]:
    """Return a function that loads a native YAML catalog and fails on any error issue.

    Pass ``format="unsaid"`` for Unsaid dictionaries. Returns the non-error issues.
    """

    def run(path: str | Path, *, format: str = "native") -> list[Issue]:
        with Catalog("memory://", config={"acknowledge_defaults": True}) as cat:
            cat.import_yaml(path, format=format)  # type: ignore[arg-type]
            issues = cat.check()
        errors = [i for i in issues if i.severity == "error"]
        if errors:
            pytest.fail(
                f"{len(errors)} lexwheel error(s) in {path}:\n"
                + "\n".join(f"  [{i.code}] {i.message}" for i in errors),
                pytrace=False,
            )
        return issues

    return run
