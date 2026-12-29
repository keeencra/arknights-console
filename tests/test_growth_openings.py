"""Game-day openings, live depot counts and shop balances on a scripted device."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_growth_currency_daily as coins
import test_growth_currency_shop as quote
import test_growth_dose as dose
import test_growth_factory as factory
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_medicine_screen as medicine
import test_operator_daily as op
import test_sanity_daily as combat
import test_training_daily as tr

from core.automation import growth_rest
from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.monthly_card import game_date

POLICY = linked.LINK | {"expiring_medicine": True}
THURSDAY = "2026-11-05T04:00:00+08:00"


@pytest.mark.parametrize("start,end", [
    ("2026-11-02T12:00", ""), ("", "2026-11-02T16:00"),
    ("2026-11-02T12:00", "2026-11-02T12:00"), ("2026-11-02T12:00", "2026-11-02T11:59"),
    ("2026-02-29T04:00", "2026-03-01T04:00"), ("2026-11-02T12:00Z", "2026-11-02T19:00"),
    ("2026-11-02T12:00", "2026-11-02T24:00"), (True, "2026-11-02T20:00"),
])
def test_override_requires_beijing_minutes_and_a_valid_interval(start, end):
    with pytest.raises(ValueError):
        DailyPolicy(material_mode="growth", growth_resources=True, material_farm=True,
                    growth_open_from=start, growth_open_until=end)


def test_override_requires_growth_resources():
    with pytest.raises(ValueError):
        DailyPolicy(growth_open_from="2026-11-02T12:00", growth_open_until="2026-11-02T16:00")


@pytest.fixture
def device(tmp_path, monkeypatch):
    return linked.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    clock = linked.clock.__wrapped__(monkeypatch)
    clock.instant = datetime(2026, 11, 2, 5, 0, tzinfo=UTC)  # Monday 13:00 in Beijing
    return clock


def wait_for_opening(client, timer, device, clock, opening, *, completed=0):
    result = linked.tick(client, timer)
    assert result["state"] == "completed" and not result["pending"], result["results"]
    assert result["results"][0]["verified_count"] == completed
    assert len(device.taps) == len(device.frames) - 1
    due = datetime.fromisoformat(opening).astimezone(UTC)
    assert result["growth_wait"] and datetime.fromisoformat(timer.status()["next_slot"]) == due
    assert timer.device_lock.acquire(False)
    timer.device_lock.release()
    previous = client.app.state.autopilot_mgr._worker
    clock.instant = due - timedelta(seconds=1)
    timer.tick(timer.grant)
    assert client.app.state.autopilot_mgr._worker is previous
    assert len(device.taps) == len(device.frames) - 1
    assert dose.USE not in device.taps
    clock.instant = due
    device.taps.clear()


def finish(client, timer, device, completed):
    result = linked.tick(client, timer)
    assert result["state"] == "completed" and not result["pending"], result["results"]
    assert result["results"][0]["verified_count"] == completed
    assert not timer.grant and not result["growth_wait"]
    assert len(device.taps) == len(device.frames) - 1


def targets(cfg):
    rows = Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]
    assert all(r["outcome"] == "verified" and r["step"] != "expiring_medicine" for r in rows)
    return [r["target"] for r in reversed(rows) if r["step"] == "material_farm"]


@pytest.mark.parametrize("chip_count,expected", [(3, ["PR-D-1"]), (4, [])])
def test_monday_both_closed_recheck_before_tuesday_battle(tmp_path, device, clock, chip_count, expected):
    cfg = resources.setup(tmp_path, **POLICY)
    device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        wait_for_opening(client, timer, device, clock, "2026-11-03T04:00:00+08:00")
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]
        # Money was acquired while waiting. Never replay the original CE order.
        device.frames = [tr.home(), *resources.promotion(chip_count, 1_020_000)]
        if expected:
            device.frames += [*mat.run(90, "PR-D-1", 18), *resources.promotion(4, 1_020_000)]
        finish(client, timer, device, len(expected))
        assert targets(cfg) == expected


def test_wednesday_farm_chips_now_then_lmd_on_thursday(tmp_path, device, clock):
    clock.instant += timedelta(days=2)
    cfg = resources.setup(tmp_path, **POLICY)
    device.frames = [
        tr.home(), *resources.promotion(3, 1_000_000),
        *mat.run(90, "PR-D-1", 18), *resources.promotion(4, 1_000_000),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        wait_for_opening(client, timer, device, clock, THURSDAY, completed=1)
        assert targets(cfg) == ["PR-D-1"]
        device.frames = [
            tr.home(), *resources.promotion(4, 1_000_000),
            *mat.run(120, "CE-6", 36), *resources.promotion(4, 1_020_000),
        ]
        finish(client, timer, device, 1)
        assert targets(cfg) == ["PR-D-1", "CE-6"]


def redeem_make_and_promote():
    return [
        *quote.red_quote(amount=102), *shop.red_route(before=102),
        *flow.stock(catalysts=1), *factory.route(station=2, product=2, packs=2), *flow.stock(3, 0),
        *flow.replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
    ]


@pytest.mark.parametrize("balance", ["enough", "short", "replenished"])
def test_ap_closed_only_defers_the_battle_not_redemption_or_training(tmp_path, device, clock, balance):
    clock.instant += timedelta(days=1)  # AP closed on both Tuesday and Wednesday.
    cfg = coins.red_setup(tmp_path, **POLICY, growth_red_stages=["AP-5"])
    device.frames = [shop.home(), *flow.stock()]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        if balance != "enough":
            device.frames += quote.red_quote(amount=80)
            wait_for_opening(client, timer, device, clock, THURSDAY)
            assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]
            device.frames = [shop.home(), *flow.stock()]
        if balance == "short":
            device.frames += [*quote.red_quote(amount=80), *coins.red_replay(before=88, balance=102)]
        device.frames += redeem_make_and_promote()
        runs = int(balance == "short")
        finish(client, timer, device, 3 + runs)
        usage = Ledger(Path(cfg.data_dir)).daily_usage(cfg.accounts[0], game_date())
        assert usage["special"].get("red_runs", 0) == runs
        assert usage["combat"]["expiring_medicine"] == 0 and usage["combat"]["spent"] == runs * 30
        assert usage["special"]["red"] == 90 and usage["special"]["factory"] == 1
        assert usage["training_steps"] == 1


@pytest.mark.parametrize("delayed", [False, True])
def test_reviewed_full_opening_window_is_rechecked_when_waking(tmp_path, device, clock, delayed):
    cfg = resources.setup(tmp_path, **POLICY, growth_open_from="2026-11-02T15:00",
                          growth_open_until="2026-11-02T17:00")
    device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        wait_for_opening(client, timer, device, clock, "2026-11-02T15:00:00+08:00")
        if delayed:
            # A wake exactly at the exclusive end must not reuse the original opening.
            clock.instant += timedelta(hours=2)
            device.frames = [tr.home(), *resources.promotion(3, 1_000_000)]
            wait_for_opening(client, timer, device, clock, "2026-11-03T04:00:00+08:00")
        device.frames = [
            tr.home(), *resources.promotion(3, 1_000_000), *mat.run(120, "CE-6", 36),
            *resources.promotion(3, 1_020_000), *mat.run(84, "PR-D-1", 18),
            *resources.promotion(4, 1_020_000),
        ]
        finish(client, timer, device, 2)
        assert targets(cfg) == ["CE-6", "PR-D-1"]


@pytest.mark.parametrize("daily_cap", [False, True])
def test_ap_closed_farm_missing_chip_pack_then_resume_catalyst_order(
    tmp_path, device, clock, monkeypatch, daily_cap,
):
    clock.instant += timedelta(days=1)
    pack = mat.stage("PR-D-2", 36, "3222", "3282") | {"stageId": "pro_d_2"}
    monkeypatch.setattr(resources, "PR", pack)
    options = {"material_runs": 1, "growth_open_from": "2026-11-03T14:00",
               "growth_open_until": "2026-11-03T15:00"} if daily_cap else {}
    cfg = coins.red_setup(tmp_path, **POLICY, material_farm=True, growth_red_stages=["AP-5"], **options)
    device.frames = [
        shop.home(), *flow.stock(packs=1), *quote.red_quote(amount=80),
        *mat.run(40, "PR-D-2", 36), *flow.stock(packs=1 if daily_cap else 2), *quote.red_quote(amount=80),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        day = game_date()
        due = "2026-11-03T14:00:00+08:00" if daily_cap else THURSDAY
        wait_for_opening(client, timer, device, clock, due, completed=1)
        assert targets(cfg) == ["PR-D-2"]
        ledger = Ledger(Path(cfg.data_dir))
        first = ledger.daily_usage(cfg.accounts[0], day)
        assert first["combat"]["spent"] == 36 and first["special"].get("red_runs", 0) == 0
        device.frames = [
            shop.home(), *flow.stock(packs=2), *quote.red_quote(amount=80),
            *coins.red_replay(before=88, balance=102), *redeem_make_and_promote(),
        ]
        finish(client, timer, device, 4)
        assert targets(cfg) == ["PR-D-2"]
        final = ledger.daily_usage(cfg.accounts[0], game_date())
        assert final["special"]["red_runs"] == 1 and final["special"]["red"] == 90
        assert final["special"]["factory"] == 1 and final["training_steps"] == 1


@pytest.mark.parametrize("late", [False, True])
def test_short_opening_beats_recovery_even_after_empty_medicine_panel(tmp_path, device, clock, monkeypatch, late):
    clock.instant += timedelta(days=2)  # Wednesday. PR-D is open, CE opens briefly in ten minutes.
    cfg = resources.setup(tmp_path, **dose.DOSE, growth_open_from="2026-11-04T13:10",
                          growth_open_until="2026-11-04T13:15")
    device.frames = [
        tr.home(), *resources.promotion(3, 1_000_000), *linked.insufficient(25),
        *dose.terminal(25, 25, medicine.panel("暂无可用理智药")),
    ]
    if late:
        # Simulate a delayed return from the medicine screen after the window starts.
        recover = growth_rest.recovery

        def delay(*args, **kwargs):
            if not kwargs.get("source"):
                clock.instant += timedelta(minutes=11)
            return recover(*args, **kwargs)

        monkeypatch.setattr(growth_rest, "recovery", delay)
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        due = "2026-11-04T13:11:01+08:00" if late else "2026-11-04T13:10:00+08:00"
        wait_for_opening(client, timer, device, clock, due)
        device.frames = [tr.home(), *resources.promotion(4, 1_020_000)]
        finish(client, timer, device, 0)
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]


def test_observed_closure_overrides_open_day_before_medicine_and_reroutes(tmp_path, device, clock):
    clock.instant += timedelta(days=1)
    cfg = resources.setup(tmp_path, **POLICY)
    # Tuesday normally allows both. The 24 sanity can only fund the chip run.
    device.frames = [
        tr.home(), *resources.promotion(3, 1_000_000),
        combat.recent(24, "CE-6"), combat.detail(24, "未开放", stage="CE-6", cost=36),
        combat.menu(), tr.home(), *resources.promotion(3, 1_000_000),
        *mat.run(24, "PR-D-1", 18), *resources.promotion(4, 1_000_000),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        wait_for_opening(client, timer, device, clock, THURSDAY, completed=1)
        assert targets(cfg) == ["PR-D-1"]
        device.frames = [
            tr.home(), *resources.promotion(4, 1_000_000),
            *mat.run(90, "CE-6", 36), *resources.promotion(4, 1_020_000),
        ]
        finish(client, timer, device, 1)
        assert targets(cfg) == ["PR-D-1", "CE-6"]
