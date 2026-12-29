"""A deadline affects planning but cannot stand in for a verified material drop."""

from datetime import UTC, datetime, timedelta

import pytest
import test_growth_openings as weekly
import test_growth_resources_daily as resources
import test_growth_sanity as sanity
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_penguin_daily as penguin
import test_training_daily as tr

from core.planners.monthly_card import BEIJING_TZ, game_date


@pytest.fixture
def device(tmp_path, monkeypatch):
    return penguin.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    return penguin.clock.__wrapped__(monkeypatch)


def test_future_deadline_replans_a_miss_and_stops_when_stock_is_verified(tmp_path, device, clock):
    now = clock.instant
    due = (now.astimezone(BEIJING_TZ) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    cfg, ledger = penguin.setup(tmp_path, now, "enabled")
    tr.save(cfg, resources.PROMOTE | {"deadline": due}, reserve=0, craft=False)
    account, day = cfg.accounts[0], game_date(now)
    rows = ledger.penguin_notice(now, detail=True)["rows"]
    rates = {"1-7": 590, "1-8": 800}
    ledger.save_penguin_notice(now, [dict(row, quantity=rates[row["stage"]]) for row in rows], "模拟掉落")
    stock = {"近卫芯片": 4, "固源岩": 3, "装置": 3}
    ledger.save_material_scan(account, day, "a" * 64, stock | {"龙门币": 250000}, [])
    device.frames = [
        tr.home(), *flow.warehouse(stock), *mat.run(80, "1-8", 8),
        *flow.warehouse(stock), *mat.run(72, "1-7", 6),
        *flow.warehouse(stock | {"固源岩": 4}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        preview = sanity.preview(client)
        report = preview["actions"][0]["materials"]
        assert report["choice"]["stage"] == "1-8" and not device.taps
        schedule = report["schedule"]
        assert schedule["deadline"][:16] == due and schedule["goals"]
        assert schedule["status"] in {"planned", "risk", "unknown"}
        # A new as_of timestamp alone must not invalidate an otherwise identical plan.
        clock.instant += timedelta(seconds=2)
        reply = live.run(client, preview, confirm_growth=True, confirm_spend=True)
        assert reply.status_code == 202 and reply.json()["state"] == "armed", reply.text
        timer = client.app.state.rotation_timer
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and not result["growth_wait"]
        assert result["results"][0]["verified_count"] == 2
        assert len(device.taps) == len(device.frames) - 1
        assert weekly.targets(cfg) == ["1-8", "1-7"]
        assert ledger.daily_usage(account, day, clock.instant)["combat"]["spent"] == 14
        assert ledger.material_scan(account)["counts"]["固源岩"] == 4
        recent = ledger.growth_feedback(account, clock.instant)["recent"]
        assert [r["drops"]["固源岩"] for r in recent] == [1, 0]


def test_daily_slots_are_observed_until_reset_and_never_spent_after_external_refill(tmp_path, device, clock):
    clock.instant = datetime(2026, 11, 7, 18, tzinfo=UTC)  # 02:00 Beijing, two hours until reset.
    cfg, ledger = penguin.setup(tmp_path, clock.instant, "enabled")
    tr.save(cfg, resources.PROMOTE | {"deadline": "2026-11-08T08:00"}, reserve=0, craft=False)
    account = cfg.accounts[0]
    stock = {"近卫芯片": 4, "固源岩": 3, "装置": 3}
    ledger.observe_growth_energy(account, 1, 135)
    ledger.save_material_scan(account, game_date(clock.instant), "a" * 64, stock | {"龙门币": 250000}, [])
    device.frames = [tr.home(), *flow.warehouse(stock)]
    with live.client_for(tmp_path, cfg) as client:
        plan = sanity.preview(client)["actions"][0]["materials"]["schedule"]
        assert [d["runs"] for d in plan["days"]] == [0, 2] and plan["status"] == "planned"
        timer = sanity.arm(client)
        weekly.wait_for_opening(client, timer, device, clock, "2026-11-08T04:00:00+08:00")
        device.frames = [tr.home(), *flow.warehouse(stock | {"固源岩": 4})]
        weekly.finish(client, timer, device, 0)
        assert weekly.targets(cfg) == []


def test_crossing_deadline_before_confirmation_requires_a_fresh_preview(tmp_path, device, clock):
    due = (clock.instant.astimezone(BEIJING_TZ) + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
    cfg, _ = penguin.setup(tmp_path, clock.instant, "enabled")
    tr.save(cfg, resources.PROMOTE | {"deadline": due}, reserve=0, craft=False)
    with live.client_for(tmp_path, cfg) as client:
        preview = sanity.preview(client)
        assert preview["actions"][0]["materials"]["schedule"]["status"] == "unknown"
        clock.instant += timedelta(minutes=1)
        reply = live.run(client, preview, confirm_growth=True, confirm_spend=True)
        assert reply.status_code == 409
        assert not client.app.state.rotation_timer.grant and not device.taps
        assert sanity.preview(client)["actions"][0]["materials"]["schedule"]["status"] == "overdue"


def test_deadline_during_closure_keeps_the_next_opening_and_rechecks_stock(tmp_path, device, clock):
    clock.instant = datetime(2026, 11, 2, 5, tzinfo=UTC)  # Monday 13:00 Beijing
    cfg = resources.setup(tmp_path, goal=resources.PROMOTE | {"deadline": "2026-11-02T16:00"},
                          **weekly.POLICY)
    device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        weekly.wait_for_opening(client, timer, device, clock, "2026-11-03T04:00:00+08:00")
        assert not weekly.targets(cfg)
        # The money gap disappeared while both families were closed. The chip is still due.
        device.frames = [
            tr.home(), *resources.promotion(3, 1_020_000),
            *mat.run(90, "PR-D-1", 18), *resources.promotion(4, 1_020_000),
        ]
        weekly.finish(client, timer, device, 1)
        assert weekly.targets(cfg) == ["PR-D-1"]
