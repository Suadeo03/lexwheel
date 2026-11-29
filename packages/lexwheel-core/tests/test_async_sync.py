import asyncio
from datetime import timedelta

import pytest

from conftest import ACK, T0, Clock
from lexwheel_core import AsyncCatalog, Catalog, DuplicateTermError


def strip_ids(items):
    """Term ids are random; compare everything else."""
    out = []
    for t in items:
        d = t.snapshot() if hasattr(t, "snapshot") else dict(t)
        d.pop("term_id", None)
        out.append(d)
    return out


def sync_script(cat):
    log = []
    a = cat.add("black friday", label="campaign", weight=0.8, expires_at="2026-02-01", tags={"channel:web"})
    b = cat.add("free shipping", label="offer", weight=0.6, lang="fr-ca")
    log.append(cat.update(b.term_id, weight=0.9, notes="x"))
    try:
        cat.add("Free Shipping", label="offer", weight=0.1, lang="fr-CA")
    except DuplicateTermError:
        log.append("dup")
    cat.record_match(a.term_id, at=T0 + timedelta(days=1))
    cat.record_matches([a.term_id, b.term_id], at=T0 + timedelta(days=2))
    log.append(cat.exclude(b.term_id))
    log.append(cat.include(b.term_id))
    log.append([(t.term_id == a.term_id, t.to_status, t.weight_after) for t in cat.sweep(T0 + timedelta(days=70))])
    log.append(cat.terms())
    log.append(cat.terms(lang="fr"))
    log.append(cat.terms(statuses=("retired",)))
    log.append(cat.version())
    log.append([(c.action, c.reason) for c in cat.changes()])
    log.append([(i.code, i.severity) for i in cat.check()])
    return log


async def async_script(cat):
    log = []
    a = await cat.add("black friday", label="campaign", weight=0.8, expires_at="2026-02-01", tags={"channel:web"})
    b = await cat.add("free shipping", label="offer", weight=0.6, lang="fr-ca")
    log.append(await cat.update(b.term_id, weight=0.9, notes="x"))
    try:
        await cat.add("Free Shipping", label="offer", weight=0.1, lang="fr-CA")
    except DuplicateTermError:
        log.append("dup")
    await cat.record_match(a.term_id, at=T0 + timedelta(days=1))
    await cat.record_matches([a.term_id, b.term_id], at=T0 + timedelta(days=2))
    log.append(await cat.exclude(b.term_id))
    log.append(await cat.include(b.term_id))
    log.append([(t.term_id == a.term_id, t.to_status, t.weight_after) for t in await cat.sweep(T0 + timedelta(days=70))])
    log.append(await cat.terms())
    log.append(await cat.terms(lang="fr"))
    log.append(await cat.terms(statuses=("retired",)))
    log.append(await cat.version())
    log.append([(c.action, c.reason) for c in await cat.changes()])
    log.append([(i.code, i.severity) for i in await cat.check()])
    return log


def norm(log):
    out = []
    for item in log:
        if isinstance(item, list) and item and hasattr(item[0], "snapshot"):
            out.append(strip_ids(item))
        elif hasattr(item, "snapshot"):
            out.append(strip_ids([item]))
        else:
            out.append(item)
    return out


def run_sync_script():
    sync = Catalog("memory://", config=ACK, clock=Clock())
    try:
        return sync_script(sync)
    finally:
        sync.close()


async def test_async_and_sync_agree():
    s_log = await asyncio.to_thread(run_sync_script)       # sync API must run outside the loop
    acat = AsyncCatalog("memory://", config=ACK, clock=Clock())
    a_log = await async_script(acat)
    assert norm(s_log) == norm(a_log)
    assert len(s_log[-6]) >= 1                       # the script actually did something


def test_sync_rejects_running_loop():
    import asyncio

    async def inner():
        with Catalog("memory://", config=ACK) as c:
            with pytest.raises(RuntimeError):
                c.terms()
    asyncio.run(inner())


def test_closed_catalog_raises():
    c = Catalog("memory://", config=ACK)
    c.close()
    c.close()
    with pytest.raises(RuntimeError):
        c.terms()
