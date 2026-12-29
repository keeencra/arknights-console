"""Public matrix caching and isolated polling with a synthetic clock and accounts."""

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import test_growth_resources as resources
from fastapi.testclient import TestClient

from core.automation import penguin_cache, rotation
from core.automation.ledger import Ledger
from core.config import AppConfig, save_config
from core.services import limited_activities, official_openings, penguin_stats
from server import app as server
from server.openings import NoticeSync

API = "/api/growth/penguin"
NOW = datetime(2026, 12, 4, 1, tzinfo=UTC)
ROW = {
    "stage_id": "main_01-07", "stage": "1-7", "cost": 6, "item_id": "30012", "name": "固源岩",
    "times": 2_300_000_001, "quantity": 2_900_000_002, "start": 1556676000000, "end": None,
}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected public data request")

    for source in (penguin_stats, limited_activities, official_openings):
        monkeypatch.setattr(source, "fetch", forbidden)
    timer = SimpleNamespace(instant=NOW)
    monkeypatch.setattr(rotation, "utc_now", lambda: timer.instant)
    return timer


def config(tmp_path):
    role = resources.account(growth_sanity=True, sanity_clear=True, growth_penguin=True)
    return AppConfig(data_dir=str(tmp_path / "data"), accounts=[role])


def service(tmp_path):
    state = SimpleNamespace(config=config(tmp_path), data_dir=tmp_path / "data")
    return NoticeSync(state, penguin=True)


def test_detail_rechecks_windows_counts_distinct_stages_and_never_mutates_shared_rows(tmp_path):
    ledger = Ledger(tmp_path)
    assert ledger.penguin_notice(NOW, detail=True)["rows"] == [] and not ledger.path.exists()
    start = NOW + timedelta(minutes=2)
    end = start + timedelta(minutes=5)
    stage = ROW | {
        "stage_id": "act23side_01", "stage": "AB-1", "cost": 12,
        "start": int(start.timestamp() * 1000), "end": int(end.timestamp() * 1000),
    }
    rows = [stage, stage | {"item_id": "30011", "name": "源岩"}]
    assert ledger.save_penguin_notice(NOW, rows, "合成样本")["state"] == "none"
    assert ledger.penguin_notice(start - timedelta(milliseconds=1), detail=True)["rows"] == []
    detail = ledger.penguin_notice(start, detail=True)
    assert detail["stage_count"] == 1 and len(detail["rows"]) == 2
    detail["rows"][0]["times"] = 1
    assert all(r["times"] == ROW["times"] for r in ledger.penguin_notice(start, detail=True)["rows"])
    assert ledger.penguin_notice(end - timedelta(milliseconds=1))["stage_count"] == 1
    assert ledger.penguin_notice(end)["state"] == "none"
    assert ledger.penguin_notice(end, detail=True)["rows"] == []


def test_failed_refresh_keeps_the_last_verified_matrix_without_extending_its_lifetime(tmp_path):
    ledger = Ledger(tmp_path)
    first = ledger.save_penguin_notice(NOW, [ROW], "合成样本")
    assert first["state"] == "ready" and first["stage_count"] == 1
    assert ledger.penguin_notice(NOW - timedelta(seconds=1), detail=True)["state"] == "stale"
    failure = NOW + timedelta(hours=23, minutes=59)
    cached = ledger.save_penguin_notice(failure, None, "同步失败")
    assert cached["state"] == "ready" and cached["checked_at"] == first["checked_at"]
    assert datetime.fromisoformat(cached["attempted_at"]) == failure
    assert ledger.penguin_notice(failure, detail=True)["rows"] == [ROW]
    expired = ledger.penguin_notice(NOW + timedelta(hours=24), detail=True)
    assert expired["state"] == "stale" and expired["stage_count"] == 0 and expired["rows"] == []


@pytest.mark.parametrize("corrupt", ["not json", json.dumps([ROW | {"times": 2}]), json.dumps([ROW, ROW])])
def test_changed_payload_is_revalidated_even_at_the_same_timestamp(corrupt):
    with sqlite3.connect(":memory:") as db:
        penguin_cache.save(db, NOW, [ROW], "合成样本")
        assert penguin_cache.read(db, NOW)["state"] == "ready"
        db.execute("UPDATE growth_penguin SET payload=?", (corrupt,))
        damaged = penguin_cache.read(db, NOW, detail=True)
        assert damaged["state"] == "error" and damaged["rows"] == []


def test_routes_never_expose_matrix_and_manual_checks_are_throttled(tmp_path, monkeypatch, clock):
    calls = []

    def fetch(now):
        calls.append(now)
        return [ROW]

    monkeypatch.setattr(penguin_stats, "fetch", fetch)
    path = save_config(config(tmp_path), tmp_path / "config.json")
    with TestClient(server.create_app(config_path=path, start_background_collector=False)) as client:
        sync = client.app.state.penguin
        assert sync.worker is None and client.get(API).json() == penguin_cache.result() and not calls
        result = client.post(API + "/refresh").json()
        assert result.keys() == {"state", "checked_at", "attempted_at", "message", "stage_count", "source"}
        assert result["stage_count"] == 1 and result["source"] == "https://penguin-stats.io/"
        assert result["state"] == "ready" and client.get(API).json() == result
        clock.instant += timedelta(seconds=59)
        assert client.post(API + "/refresh").json() == result and calls == [NOW]
        clock.instant += timedelta(seconds=1)
        assert client.post(API + "/refresh").json()["checked_at"] != result["checked_at"]
        assert calls == [NOW, clock.instant] and sync.revision == 2
        assert not client.app.state.notices.revision and not client.app.state.activities.revision
    assert sync.stopped


def test_demo_and_version_switch_never_refresh():
    with TestClient(server.create_app(force_demo=True, start_background_collector=False)) as client:
        status = client.get(API).json()
        assert status["state"] == "empty" and status["stage_count"] == 0
        assert client.post(API + "/refresh").json() == status
        client.app.state.probation = True
        assert client.post(API + "/refresh").status_code == 503


def test_background_waits_six_hours_and_retries_failures_after_fifteen_minutes(tmp_path, monkeypatch, clock):
    sync = service(tmp_path)
    sync.enabled = True
    calls = []

    def fetch(now):
        calls.append(now)
        if len(calls) == 1:
            raise TimeoutError
        if len(calls) == 3:
            return [ROW | {"cost": 0}]
        return [ROW]

    monkeypatch.setattr(penguin_stats, "fetch", fetch)
    assert sync.refresh(manual=False)["state"] == "error"
    for minutes in (15, 360, 15):
        previous = len(calls)
        clock.instant += timedelta(minutes=minutes, seconds=-1)
        sync.refresh(manual=False)
        assert len(calls) == previous
        clock.instant += timedelta(seconds=1)
        status = sync.refresh(manual=False)
        assert len(calls) == previous + 1 and status["state"] == "ready"
        assert datetime.fromisoformat(status["attempted_at"]) == clock.instant
        assert (status["checked_at"] != status["attempted_at"]) == (len(calls) == 3)


def test_background_opt_in_does_not_follow_activity_or_opening_flags(tmp_path, monkeypatch):
    sync = service(tmp_path)
    daily = sync.state.config.accounts[0].autopilot.daily
    daily.growth_penguin = False
    daily.growth_auto_open = True
    sync.configure()
    assert not sync.enabled and not sync.worker
    entered, release = threading.Event(), threading.Event()

    def fetch(now):
        entered.set()
        assert release.wait(5)
        return [ROW]

    monkeypatch.setattr(penguin_stats, "fetch", fetch)
    daily.growth_auto_open = False
    daily.growth_penguin = True
    try:
        sync.configure()
        assert entered.wait(3)
        daily.growth_penguin = False
        sync.configure()
        release.set()
        with sync.lock:
            assert not sync.revision and sync.view()["state"] == "empty"
    finally:
        release.set()
        sync.stop()
        if sync.worker:
            sync.worker.join(timeout=2)
            assert not sync.worker.is_alive()


def test_startup_and_saved_opt_out_configure_the_same_independent_poller(tmp_path, monkeypatch):
    # Exercise the real application lifecycle without starting any other service.
    monkeypatch.setattr(server.skland.Skland, "start", lambda *args: None)
    monkeypatch.setattr(server.BackgroundCollector, "start_loop", lambda *args: None)
    monkeypatch.setattr(server, "run_auto_collect", lambda *args, **kwargs: {})
    entered = threading.Event()

    def fetch(now):
        entered.set()
        return [ROW]

    monkeypatch.setattr(penguin_stats, "fetch", fetch)
    path = save_config(config(tmp_path), tmp_path / "config.json")
    with TestClient(server.create_app(config_path=path, start_background_collector=True)) as client:
        sync = client.app.state.penguin
        assert entered.wait(3)
        with sync.lock:
            assert sync.revision == 1 and sync.enabled
        assert not client.app.state.notices.worker and not client.app.state.activities.worker
        updated = client.get("/api/config").json()["config"]
        updated["accounts"][0]["autopilot"]["daily"]["growth_penguin"] = False
        response = client.put("/api/config", json=updated)
        assert response.status_code == 200, response.text
        assert client.app.state.penguin is sync and not sync.enabled
    sync.worker.join(timeout=2)
    assert sync.stopped and not sync.worker.is_alive()
