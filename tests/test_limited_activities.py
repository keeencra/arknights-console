"""Offline source joins and the opt-in public activity poller."""

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import test_activity_shop_data as sample
import test_growth_resources as resources
import test_official_openings as public
from fastapi.testclient import TestClient

from core.automation import rotation
from core.automation.ledger import Ledger
from core.config import AppConfig, save_config
from core.services import activity_stages, limited_activities, official_openings
from server.app import create_app
from server.openings import NoticeSync

API = "/api/growth/activities"
NOW = datetime(2026, 12, 4, 1, tzinfo=UTC)
STAMP = datetime(2026, 11, 27, 5, tzinfo=UTC)
ARTICLE = official_openings.ARTICLE + "0023"
WIKI = "https://prts.wiki/index.php?title=" + quote("风间驿站") + "&action=raw"
STAGE = {
    "stage": "FW-4", "drops": ["固源岩"], "cost": 12, "gain": 12,
    "start": "2026-12-02T12:00:00+08:00", "end": "2026-12-16T04:00:00+08:00",
}


def event():
    return {**sample.primary(), "url": ARTICLE, "offers": sample.ITEMS, "stages": [STAGE]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network attempt")

    monkeypatch.setattr(official_openings, "build_opener", forbidden)
    monkeypatch.setattr(activity_stages, "fetch", forbidden)


def sources(monkeypatch, *, wiki=sample.WIKI, body=sample.NOTICE):
    pages = {
        official_openings.INDEX + "1": public.index(
            public.entry("0023", STAMP, title=sample.TITLE, url="https://example.invalid"),
            public.entry("3", STAMP, title="[活动预告]其他公告"),
            public.entry("4", NOW - timedelta(days=51), title=sample.TITLE), end=False,
        ),
        ARTICLE: public.article("<p>" + body.replace("\n", "</p><p>") + "</p>",
                                sample.TITLE, "2026 // 11 / 27"),
        WIKI: wiki,
    }
    calls = []

    def read(url, deadline):
        calls.append(url)
        assert url in pages
        if isinstance(pages[url], Exception):
            raise pages[url]
        return pages[url]

    monkeypatch.setattr(official_openings, "_read_text", read)
    return calls


def test_join_by_exact_official_id_and_skip_unrelated_or_old_articles(monkeypatch):
    calls = sources(monkeypatch)

    def stages(notices):
        assert len(notices) == 1 and notices[0]["id"] == "0023"
        return {"0023": [STAGE], "23": [STAGE | {"stage": "ZZ-1"}]}

    monkeypatch.setattr(activity_stages, "fetch", stages)
    events, message = limited_activities.fetch(NOW)
    assert events == [event()] and message
    assert calls == [official_openings.INDEX + "1", ARTICLE, WIKI]


@pytest.mark.parametrize("side", ["stages", "shop", "both"])
def test_each_source_is_independent_but_total_failure_does_not_clear_cache(monkeypatch, side):
    sources(monkeypatch, wiki=sample.WIKI if side == "shop" else TimeoutError())

    def stages(notices):
        if side == "stages":
            return {"0023": [STAGE]}
        raise OSError

    monkeypatch.setattr(activity_stages, "fetch", stages)
    if side == "both":
        with pytest.raises(ValueError):
            limited_activities.fetch(NOW)
        return
    rows, message = limited_activities.fetch(NOW)
    missing = "offers" if side == "stages" else "stages"
    assert rows == [event() | {missing: []}] and "部分" in message


def test_ambiguous_announcement_does_not_enable_secondary_sources(monkeypatch):
    calls = sources(monkeypatch, body=sample.NOTICE.replace("兑换说明", "其他"))
    with pytest.raises(ValueError):
        limited_activities.fetch(NOW)
    assert calls == [official_openings.INDEX + "1", ARTICLE]


def test_no_stage_fetch_in_exchange_only_period_or_after_shop_closes(monkeypatch):
    calls = sources(monkeypatch)
    rows, _ = limited_activities.fetch(datetime.fromisoformat(event()["end"]))
    assert rows == [event() | {"stages": []}]
    calls.clear()
    assert limited_activities.fetch(datetime.fromisoformat(event()["shop_end"]))[0] == []
    assert calls == [official_openings.INDEX + "1", ARTICLE]


def _config(tmp_path):
    account = resources.account(
        growth_sanity=True, sanity_clear=True, growth_special=True, growth_activity=True,
    )
    return AppConfig(data_dir=str(tmp_path / "data"), accounts=[account])


def test_read_only_status_refresh_cooldown_and_failed_check_preserves_ttl(tmp_path, monkeypatch):
    now = NOW
    calls = []

    def fetch(stamp):
        calls.append(stamp)
        if len(calls) > 1:
            raise TimeoutError
        return [event()], "已核实"

    monkeypatch.setattr(rotation, "utc_now", lambda: now)
    monkeypatch.setattr(limited_activities, "fetch", fetch)
    path = save_config(_config(tmp_path), tmp_path / "config.json")
    with TestClient(create_app(config_path=path, start_background_collector=False)) as client:
        sync = client.app.state.activities
        assert sync.worker is None and not sync.revision
        empty = client.get(API).json()
        assert empty["state"] == "empty" and empty["events"] == [] and not calls
        assert empty["attempted_at"] is None and empty["checked_at"] is None
        first = client.post(API + "/refresh").json()
        assert first["state"] == "ready" and first["events"][0]["battle_open"]
        assert first["events"][0]["offers"] == sample.ITEMS
        assert client.get(API).json() == first and calls == [NOW]
        assert not client.app.state.notices.revision
        now += timedelta(seconds=59)
        assert client.post(API + "/refresh").json() == first
        now += timedelta(seconds=1)
        failed = client.post(API + "/refresh").json()
        assert failed["checked_at"] == first["checked_at"]
        assert failed["attempted_at"] != first["attempted_at"]
        assert failed["events"] == first["events"]
        assert client.post(API + "/refresh").json() == failed and len(calls) == 2
        now = NOW + timedelta(hours=6)
        expired = client.get(API).json()
        assert expired["state"] == "stale" and expired["events"] == [] and len(calls) == 2
    assert sync.stopped


def test_demo_and_version_switch_do_not_fetch(monkeypatch):
    def forbidden(*args):
        pytest.fail("demo or update requested remote activity data")

    monkeypatch.setattr(limited_activities, "fetch", forbidden)
    with TestClient(create_app(force_demo=True, start_background_collector=False)) as client:
        empty = client.get(API).json()
        assert empty["state"] == "empty" and empty["events"] == []
        assert client.post(API + "/refresh").json() == empty
        client.app.state.draining = True
        assert client.post(API + "/refresh").status_code == 503


@pytest.mark.parametrize("issue", ["read", "shape", "time"])
def test_damaged_cache_falls_back_and_background_can_replace_it(tmp_path, monkeypatch, issue):
    state = SimpleNamespace(config=_config(tmp_path), data_dir=tmp_path / "data")
    sync = NoticeSync(state, activities=True)
    sync.enabled = True
    monkeypatch.setattr(rotation, "utc_now", lambda: NOW)
    monkeypatch.setattr(limited_activities, "fetch", lambda now: ([event()], "已核实"))
    empty = sync.view()
    assert empty["state"] == "empty" and not Ledger(state.data_dir).path.exists()

    def broken(self, now):
        if issue == "read":
            raise ValueError("模拟损坏")
        if issue == "time":
            return empty | {"attempted_at": "invalid"}
        return {"events": "invalid"}

    with monkeypatch.context() as damaged:
        damaged.setattr(Ledger, "activity_notice", broken)
        assert sync.view()["state"] == "error" and sync.view()["events"] == []
        assert sync.refresh(manual=False)["state"] == "ready"
    assert sync.view()["events"][0]["id"] == "0023"


def test_invalid_at_save_records_a_failure_and_worker_retries(tmp_path, monkeypatch):
    state = SimpleNamespace(config=_config(tmp_path), data_dir=tmp_path / "data")
    sync = NoticeSync(state, activities=True)
    now = NOW
    monkeypatch.setattr(rotation, "utc_now", lambda: now)
    monkeypatch.setattr(limited_activities, "fetch", lambda now: ([{"id": "broken"}], "测试"))
    finished = threading.Event()
    refresh = sync.refresh

    def observe(**kwargs):
        result = refresh(**kwargs)
        finished.set()
        return result

    monkeypatch.setattr(sync, "refresh", observe)
    try:
        sync.configure()
        assert finished.wait(3)
        assert sync.view()["state"] == "error" and sync.worker.is_alive()
        now += timedelta(minutes=15)
        monkeypatch.setattr(limited_activities, "fetch", lambda now: ([event()], "已核实"))
        finished.clear()
        sync.wake.set()
        assert finished.wait(3)
        assert sync.view()["state"] == "ready" and sync.revision == 2
    finally:
        sync.stop()
        if sync.worker:
            sync.worker.join(timeout=2)
            assert not sync.worker.is_alive()


def test_background_opt_in_is_independent_and_inflight_result_discarded(tmp_path, monkeypatch):
    state = SimpleNamespace(config=_config(tmp_path), data_dir=tmp_path / "data")
    p = state.config.accounts[0].autopilot.daily
    sync = NoticeSync(state, activities=True)
    entered, release = threading.Event(), threading.Event()

    def fetch(now):
        entered.set()
        assert release.wait(5)
        return [event()], "测试"

    monkeypatch.setattr(limited_activities, "fetch", fetch)
    p.growth_activity = False
    p.growth_auto_open = True
    sync.configure()
    assert sync.worker is None
    p.growth_activity = True
    p.growth_auto_open = False
    try:
        sync.configure()
        assert entered.wait(3)
        p.growth_activity = False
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
