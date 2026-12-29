"""Public notice refresh, the armed growth timer and a synthetic device."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_growth_currency_daily as coins
import test_growth_currency_shop as quote
import test_growth_openings as weekly
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_training_daily as tr

from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import official_openings

POLICY = weekly.POLICY | {"growth_auto_open": True}
OPENINGS = "/api/growth/openings"
MONDAY = "2026-11-02T15:00:00+08:00"
TUESDAY = "2026-11-03T04:00:00+08:00"


@pytest.fixture
def device(tmp_path, monkeypatch):
    return weekly.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    return weekly.clock.__wrapped__(monkeypatch)


@pytest.fixture
def refresh(monkeypatch):
    calls = []
    window = {
        "published": "2026-11-01", "title": "[活动预告]示例",
        "url": "https://ak.hypergryph.com/news/1234",
    }

    def fetch(now):
        calls.append(now)
        return [window.copy()]

    monkeypatch.setattr(official_openings, "fetch", fetch)

    def load(client, scope, day="2026-11-02"):
        window.update(scope=scope, start=day + "T15:00", end=day + "T17:00")
        assert client.get(OPENINGS).status_code == 200
        assert not calls
        response = client.post(OPENINGS + "/refresh")
        assert response.status_code == 200, response.text
        cached = client.get(OPENINGS)
        assert cached.status_code == 200 and window["url"] in cached.text
        assert len(calls) == 1

    return load


def test_notice_moves_tomorrows_wait_forward_without_touching_device(tmp_path, device, clock, refresh):
    cfg = resources.setup(tmp_path, **POLICY)
    device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        first = linked.tick(client, timer)
        assert first["state"] == "completed" and first["growth_wait"] and not first["pending"]
        assert datetime.fromisoformat(timer.status()["next_slot"]) == datetime.fromisoformat(TUESDAY)
        assert len(device.taps) == len(device.frames) - 1 and not weekly.targets(cfg)
        device.taps.clear()
        worker = client.app.state.autopilot_mgr._worker
        clock.instant += timedelta(minutes=5)
        refresh(client, "both")
        timer.tick(timer.grant)
        opening = datetime.fromisoformat(MONDAY).astimezone(UTC)
        assert datetime.fromisoformat(timer.status()["next_slot"]) == opening
        clock.instant = opening - timedelta(seconds=1)
        timer.tick(timer.grant)
        assert client.app.state.autopilot_mgr._worker is worker and not device.taps

        # LMD arrived while the device was idle. Only the chip gap remains.
        clock.instant = opening
        device.frames = [
            tr.home(), *resources.promotion(3, 1_020_000),
            *mat.run(90, "PR-D-1", 18), *resources.promotion(4, 1_020_000),
        ]
        weekly.finish(client, timer, device, 1)
        assert weekly.targets(cfg) == ["PR-D-1"]


@pytest.mark.parametrize("withdraw", ["none", "error"])
def test_withdrawal_reverts_scheduled_wake_to_weekly_without_device(
    tmp_path, device, clock, refresh, monkeypatch, withdraw,
):
    cfg = resources.setup(tmp_path, **POLICY)
    device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
    with live.client_for(tmp_path, cfg) as client:
        refresh(client, "both")
        timer = linked.arm(client)
        linked.tick(client, timer)
        assert datetime.fromisoformat(timer.status()["next_slot"]) == datetime.fromisoformat(MONDAY)
        taps = device.taps.copy()
        worker = client.app.state.autopilot_mgr._worker

        def remove(now):
            if withdraw == "error":
                raise TimeoutError
            return []

        monkeypatch.setattr(official_openings, "fetch", remove)
        clock.instant += timedelta(minutes=10)
        assert client.post(OPENINGS + "/refresh").json()["state"] == withdraw
        timer.tick(timer.grant)
        assert datetime.fromisoformat(timer.status()["next_slot"]) == datetime.fromisoformat(TUESDAY)
        clock.instant = datetime.fromisoformat(MONDAY).astimezone(UTC)
        timer.tick(timer.grant)
        assert client.app.state.autopilot_mgr._worker is worker and device.taps == taps
        timer.cancel()


@pytest.mark.parametrize("arrives", [True, False])
def test_notice_within_authorization_can_rescue_later_weekly_opening(
    tmp_path, device, clock, refresh, arrives,
):
    clock.instant += timedelta(days=1)  # AP next opens Thursday, after Wednesday's grant expiry.
    cfg = coins.red_setup(tmp_path, **(POLICY | {"growth_days": 1}), growth_red_stages=["AP-5"])
    device.frames = [shop.home(), *flow.stock(), *quote.red_quote(amount=80)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        linked.tick(client, timer)
        assert timer.status()["armed"] and timer.status()["next_slot"] is None
        taps = device.taps.copy()
        clock.instant += timedelta(minutes=1)
        if arrives:
            refresh(client, "supplies", day="2026-11-03")
            timer.tick(timer.grant)
            assert datetime.fromisoformat(timer.status()["next_slot"]) == datetime.fromisoformat(
                "2026-11-03T15:00:00+08:00"
            )
        clock.instant = timer.grant.growth_until
        timer.tick(timer.grant)
        assert timer.grant is None and device.taps == taps
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]


@pytest.mark.parametrize("late", [False, True])
def test_chip_window_never_opens_ce_and_expires_at_its_end(tmp_path, device, clock, refresh, late):
    cfg = resources.setup(tmp_path, **POLICY)
    device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
    with live.client_for(tmp_path, cfg) as client:
        refresh(client, "chips")
        timer = linked.arm(client)
        weekly.wait_for_opening(client, timer, device, clock, MONDAY)
        device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
        if late:
            clock.instant += timedelta(hours=2)
        else:
            device.frames += [*mat.run(90, "PR-D-1", 18), *resources.promotion(4, 1_000_000)]
        weekly.wait_for_opening(client, timer, device, clock, TUESDAY, completed=int(not late))
        assert weekly.targets(cfg) == ([] if late else ["PR-D-1"])
        # On Tuesday both are available on the regular calendar.
        device.frames = [
            tr.home(), *resources.promotion(4, 1_000_000),
            *mat.run(90, "CE-6", 36), *resources.promotion(4, 1_020_000),
        ]
        weekly.finish(client, timer, device, 1)
        assert weekly.targets(cfg) == (["CE-6"] if late else ["PR-D-1", "CE-6"])


def test_supply_notice_enables_ap_then_redeems_manufactures_and_promotes(tmp_path, device, clock, refresh):
    clock.instant += timedelta(days=1)  # Tuesday normally excludes AP.
    cfg = coins.red_setup(tmp_path, **POLICY, growth_red_stages=["AP-5"])
    device.frames = [shop.home(), *flow.stock(), *quote.red_quote(amount=80)]
    with live.client_for(tmp_path, cfg) as client:
        refresh(client, "supplies", day="2026-11-03")
        timer = linked.arm(client)
        weekly.wait_for_opening(client, timer, device, clock, "2026-11-03T15:00:00+08:00")
        ledger = Ledger(Path(cfg.data_dir))
        assert not ledger.review(cfg.accounts[0])["receipts"]
        device.frames = [
            shop.home(), *flow.stock(), *quote.red_quote(amount=80),
            *coins.red_replay(before=88, balance=102), *weekly.redeem_make_and_promote(),
        ]
        weekly.finish(client, timer, device, 4)
        usage = ledger.daily_usage(cfg.accounts[0], game_date())
        assert usage["special"]["red_runs"] == 1 and usage["special"]["red"] == 90
        assert usage["special"]["factory"] == usage["training_steps"] == 1
        assert usage["combat"]["spent"] == 30 and not usage["combat"]["expiring_medicine"]
