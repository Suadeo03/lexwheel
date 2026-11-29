from __future__ import annotations

from datetime import UTC, datetime

import pytest

from lexwheel_core import Catalog
from lexwheel_core.config import _reset_warning_state
from lexwheel_core.store import Store
from lexwheel_core.store.memory import MemoryStore
from lexwheel_core.store.sqlite import SqliteStore

T0 = datetime(2026, 1, 1, tzinfo=UTC)
ACK = {"acknowledge_defaults": True}


class Clock:
    """Mutable clock for catalogs under test."""

    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def _fresh_warning() -> None:
    _reset_warning_state()


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path) -> Store:  # type: ignore[no-untyped-def]
    s: Store = MemoryStore() if request.param == "memory" else SqliteStore(str(tmp_path / "t.db"))
    yield s  # type: ignore[misc]
    s.close()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def cat(store: Store, clock: Clock) -> Catalog:
    c = Catalog(store, config=ACK, clock=clock)
    yield c  # type: ignore[misc]
