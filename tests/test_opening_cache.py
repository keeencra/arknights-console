"""Synthetic public announcements. No real network or background device polling."""

import json
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_growth_priority as priority
import test_growth_resources as res
import test_growth_sanity as linked

from core.automation import (
    growth_priority,
    material_policy,
    opening_cache,
    rotation,
    stage_calendar,
)
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import AppConfig, DailyPolicy
from core.services import official_openings
from server.openings import NoticeSync

WINDOW = {
    "start": "2026-11-02T12:00", "end": "2026-11-02T17:00", "scope": "both",
    "published": "2026-10-28", "url": "https://ak.hypergryph.com/news/0123", "title": "模拟全开",
}


@pytest.fixture
def clock(monkeypatch):
    value = linked.clock.__wrapped__(monkeypatch)
    value.instant -= timedelta(days=5)  # Monday 13:00 in Beijing
    return value


@pytest.fixture
def sync(tmp_path, monkeypatch, clock):
    cfg = AppConfig(data_dir=str(tmp_path), accounts=[res.account(growth_auto_open=True)])
    monkeypatch.setattr(official_openings, "fetch", lambda now: [WINDOW])
    service = NoticeSync(SimpleNamespace(config=cfg, data_dir=tmp_path))
    yield service
    service.stop()
    if service.worker:
        service.worker.join(timeout=2)
        assert not service.worker.is_alive()


@pytest.mark.parametrize("bad", [
    {"growth_auto_open": 1}, {"growth_auto_open": "false"}, {"growth_auto_open": True},
])
def test_auto_requires_explicit_resource_policy(bad):
    assert not DailyPolicy().growth_auto_open
    with pytest.raises(ValueError):
        DailyPolicy(**bad)


def test_refresh_cooldown_ttl_and_failures_do_not_extend_openings(sync, clock, monkeypatch):
    ledger = Ledger(sync.state.data_dir)
    assert sync.view()["state"] == "empty" and not ledger.path.exists()
    assert sync.refresh()["windows"] == [WINDOW]
    assert not ledger.pending()
    assert ledger.opening_notice(clock.instant - timedelta(seconds=1))["state"] == "stale"
    assert ledger.opening_notice(clock.instant + timedelta(hours=6))["state"] == "stale"
    assert ledger.opening_notice(clock.instant + timedelta(hours=4))["state"] == "none"
    assert ledger.opening_notice(clock.instant + timedelta(hours=4))["windows"] == []

    def fail(now):
        raise TimeoutError("example")

    monkeypatch.setattr(official_openings, "fetch", fail)
    clock.instant += timedelta(seconds=59)
    assert sync.refresh()["state"] == "ready" and sync.revision == 1
    clock.instant += timedelta(seconds=1)
    assert sync.refresh()["state"] == "error" and sync.revision == 2
    assert sync.view()["windows"] == []
    monkeypatch.setattr(official_openings, "fetch", lambda now: [])
    clock.instant += timedelta(minutes=14)
    sync.enabled = True
    assert sync.refresh(manual=False)["state"] == "error"
    clock.instant += timedelta(minutes=1)
    assert sync.refresh(manual=False)["state"] == "none"
    clock.instant += timedelta(minutes=119)
    sync.refresh(manual=False)
    assert sync.revision == 3
    clock.instant += timedelta(minutes=1)
    sync.refresh(manual=False)
    assert sync.revision == 4


def test_configure_polls_only_after_opt_in_and_discard_inflight_after_opt_out(sync, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    p = sync.state.config.accounts[0].autopilot.daily

    def blocking(now):
        entered.set()
        assert release.wait(3)
        return [WINDOW]

    monkeypatch.setattr(official_openings, "fetch", blocking)
    p.growth_auto_open = False
    sync.configure()
    assert sync.worker is None
    p.growth_auto_open = True
    sync.configure()
    try:
        assert entered.wait(2) and sync.view()["state"] == "empty"
        p.growth_auto_open = False
        sync.configure()
    finally:
        release.set()
    with sync.lock:
        assert sync.view()["state"] == "empty" and not sync.revision


def test_background_load_uses_shared_cache_and_demo_cannot_fetch(sync, monkeypatch):
    complete = threading.Event()
    original = sync.refresh

    def finish(**kwargs):
        result = original(**kwargs)
        complete.set()
        return result

    monkeypatch.setattr(sync, "refresh", finish)
    sync.state.config.demo_mode = True
    sync.configure()
    assert not sync.worker and original()["state"] == "empty" and not sync.revision
    sync.state.config.demo_mode = False
    sync.configure()
    assert complete.wait(2)
    assert sync.view()["windows"] == [WINDOW]
    assert Ledger(sync.state.data_dir).opening_notice(rotation.utc_now())["windows"] == [WINDOW]


@pytest.mark.parametrize("damage", [
    {"url": "https://other.example/news/123"}, {"scope": "all"}, {"end": "2027-01-01T12:00"},
    {"title": ""}, {"start": "bad"}, {"start": "2026-11-02T17:00"}, {"extra": 1},
])
def test_invalid_cache_cannot_supply_a_new_open_day(sync, damage):
    sync.refresh()
    ledger = Ledger(sync.state.data_dir)
    with ledger._open(write=True) as db:
        db.execute("UPDATE official_openings SET windows=?", (json.dumps([WINDOW | damage]),))
    assert sync.view()["windows"] == [] and sync.view()["state"] == "error"


def test_manual_override_screen_closure_and_separate_scopes(clock):
    p = res.account(growth_auto_open=True).autopilot.daily
    windows = [WINDOW | {"scope": "chips"}, WINDOW | {"scope": "supplies", "start": "2026-11-02T15:00"}]
    assert stage_calendar.status(p, "PR-D-1", clock.instant, windows=windows)["official"]
    assert stage_calendar.status(p, "CE-6", clock.instant, windows=windows)["next_at"] == "2026-11-02T15:00:00+08:00"
    assert not stage_calendar.status(p, "PR-D-1", clock.instant, {"PR-D"}, windows)["open"]
    p.growth_open_from, p.growth_open_until = "2026-11-02T14:00", "2026-11-02T15:00"
    assert not stage_calendar.status(p, "PR-D-1", clock.instant, windows=windows)["open"]
    assert stage_calendar.status(p, "CE-6", clock.instant + timedelta(hours=1), windows=windows)["override"]
    assert not stage_calendar.status(p, "CE-6", clock.instant + timedelta(hours=2), windows=windows)["open"]
    p.growth_open_from = p.growth_open_until = ""
    p.growth_auto_open = False
    assert not stage_calendar.status(p, "PR-D-1", clock.instant, windows=windows)["open"]


@pytest.mark.parametrize("withdraw", [False, True])
def test_claim_rechecks_withdrawn_or_ended_notice_without_consuming_scan(tmp_path, clock, withdraw):
    ledger = Ledger(tmp_path)
    with ledger._open(write=True) as db:
        args = priority.claim_args(db, [res.step({"3303": 1})], {"技巧概要·卷3": 0})
        p = args["p"]
        p.growth_open_from = p.growth_open_until = ""
        p.growth_auto_open = True
        opening_cache.save(db, clock.instant, [WINDOW | {"end": "2026-11-02T13:01"}])
        growth_priority.authorize(**args, step="material_farm")
        if withdraw:
            opening_cache.save(db, clock.instant, [])
        else:
            clock.instant += timedelta(minutes=1)
        with pytest.raises(SafetyViolationError):
            growth_priority.authorize(**args, step="material_farm")
        with pytest.raises(SafetyViolationError):
            material_policy.consume(db, args["owner"], args["day"], p, "CA-5",
                                    args["facts"] | {"cost": 20}, args["supply"], choices=args["choices"])
        assert not material_policy.latest(db, args["owner"])["used"]
