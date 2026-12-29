"""Synthetic room timers must never authorize a second payment or prove completion."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_training as growth
import test_live_autopilot as live
import test_operator_daily as op
import test_training_daily as tr

from core.automation import depot, growth_rest, growth_schedule, operator_policy, training_supply
from core.automation.ledger import Ledger
from core.planners.training import item_name
from core.services import growth_budget


@pytest.fixture
def device(tmp_path, monkeypatch):
    return linked.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    clock = linked.clock.__wrapped__(monkeypatch)
    clock.instant = datetime(2026, 11, 7, 15, 24, 11, tzinfo=UTC)
    return clock


@pytest.fixture
def observations(monkeypatch):
    seen = []
    original = getattr(Ledger, "observe_growth_room", None)

    def record(ledger, account, kind, station, status, seconds=None, **kwargs):
        assert not ledger.pending()
        assert (account.id, kind, station) == ("fixture", "training", 0)
        seen.append((status, seconds))
        if original:
            return original(ledger, account, kind, station, status, seconds=seconds, **kwargs)

    monkeypatch.setattr(Ledger, "observe_growth_room", record, raising=False)
    return seen


def setup(tmp_path):
    cfg = resources.setup(
        tmp_path, op=op.MASTER, goal=op.MAX | {"deadline": "2026-11-09T13:00"}, reserve=0,
        **(linked.LINK | growth.AUTO | {"training_actions": ["mastery"], "growth_days": 3}),
    )
    return cfg, Ledger(Path(cfg.data_dir))


def stocked_home():
    stock = {item_name(key): 15 for key in op.COST["mastery"]}
    return [op.home(), *growth.warehouse(stock)]


def start_frames():
    frames = [*stocked_home(), *op.room()]
    for line in frames[-2].lines:
        if line["text"] == "08:00:00":
            line["text"] = "剩余时间：06:11:23"
    return frames


def wake_at(client, timer, device, clock, due):
    assert datetime.fromisoformat(timer.status()["next_slot"]) == due
    assert timer.device_lock.acquire(False)
    timer.device_lock.release()
    previous = client.app.state.autopilot_mgr._worker
    clock.instant = due - timedelta(seconds=1)
    timer.tick(timer.grant)
    assert client.app.state.autopilot_mgr._worker is previous
    assert len(device.taps) == len(device.frames) - 1
    device.taps.clear()
    clock.instant = due


def test_live_remaining_time_and_a_second_read_survive_reset_without_repaying(
    tmp_path, device, clock, observations,
):
    cfg, ledger = setup(tmp_path)
    account = cfg.accounts[0]
    seconds = 6 * 3600 + 11 * 60 + 23
    device.frames = start_frames()
    with live.client_for(tmp_path, cfg) as client:
        preview = linked.preview(client)["actions"][0]["materials"]["schedule"]
        projected, = preview["work"]["tasks"]
        assert projected["kind"] == "mastery" and projected["seconds"] == 8 * 3600
        assert preview["expected_sanity"] is None and not preview["days"]
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert observations == [("idle", None), ("busy", seconds)]
        first, = ledger.training_history(account)
        facts, evidence = json.loads(first["facts"]), json.loads(first["evidence"])
        assert evidence["training_seconds"] == seconds and facts["paid"] == op.COST["mastery"]
        receipt = depot.view(account, ledger, clock.instant)["schedule"]
        with pytest.raises(training_supply.TrainingInProgress) as paid:
            training_supply.load(account, ledger.data_dir, clock.instant)
        assert receipt["expected_sanity"] == 0 and receipt["days"] == []
        task, = receipt["work"]["tasks"]
        assert task["status"] == "active" and task["seconds"] == seconds
        assert datetime.fromisoformat(receipt["work"]["finish"]) == clock.instant + timedelta(seconds=seconds)
        p = account.autopilot.daily
        budget = growth_budget.report(account, ledger.data_dir, priority=p.growth_priority, first=p.growth_first,
                                      craft=p.growth_expand)
        assert budget["schedule"]["work"] == receipt["work"]
        assert "材料最晚备齐 已支付" in budget["checklist"] and "训练倒计时" in budget["checklist"]
        legacy = evidence.copy()
        legacy.pop("training_seconds")
        assert operator_policy.settled(first["target"], facts, legacy)
        for change in ({"training_seconds": True}, {"training_seconds": 0}, {"in_training": False}):
            assert not operator_policy.settled(first["target"], facts, evidence | change)
        wake_at(client, timer, device, clock, clock.instant + timedelta(seconds=seconds))

        # Time elapsed, but the same trainee is still busy. Only a new observation is allowed.
        device.frames = [op.home(), *op.room("waiting")]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and result["results"][0]["verified_count"] == 0
        assert len(ledger.training_history(account)) == 1 and not ledger.pending()
        assert observations[-1] == ("busy", 6300)
        # Outside the original worker a stale export cannot grant fresh work.
        with pytest.raises(ValueError, match="本游戏日"):
            depot.view(account, ledger, clock.instant)
        refreshed = growth_schedule.paid_report(account, ledger, clock.instant, paid.value.order)["schedule"]
        assert datetime.fromisoformat(refreshed["work"]["finish"]) == clock.instant + timedelta(seconds=6300)
        wake_at(client, timer, device, clock, clock.instant + timedelta(seconds=6300))

        device.frames = [op.home(), *op.room("finish")]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and not result["growth_wait"]
        assert observations[-1] == ("idle", None)
        assert len(device.taps) == len(device.frames) - 1
        _, last = ledger.training_history(account)
        assert json.loads(last["facts"])["paid"] == {}
        assert json.loads(last["evidence"])["complete"] is True


def test_occupied_room_defers_without_replacing_or_adopting_the_trainee(
    tmp_path, device, clock, observations,
):
    cfg, ledger = setup(tmp_path)
    device.frames = [
        *stocked_home(), op.room()[0], tr.page("训练室", "能天使", "训练中", "00:12:34"), op.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 0 and (450, 338) not in device.taps
        assert observations == [("busy", 754)] and not ledger.training_history(cfg.accounts[0])
        wake_at(client, timer, device, clock, clock.instant + timedelta(seconds=754))
        timer.cancel()


def test_unrelated_clock_cannot_schedule_or_prove_an_idle_slot(tmp_path, device, clock, observations):
    cfg, ledger = setup(tmp_path)
    room = tr.page("训练室", "能天使", "训练中", ("助战剩余", 220, 300), ("00:12:34", 370, 300))
    device.frames = [*stocked_home(), op.room()[0], room, op.home()]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not timer.grant and not result["pending"]
        assert not result["growth_wait"] and observations == [("busy", None)]
        assert not ledger.training_history(cfg.accounts[0])


@pytest.mark.parametrize("timer_text", ["00:00:00", "01:65:00", ""])
def test_paid_mastery_without_a_valid_timer_waits_for_reset(
    tmp_path, device, clock, observations, timer_text,
):
    cfg, ledger = setup(tmp_path)
    device.frames = start_frames()
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        linked.tick(client, timer)
        wake_at(client, timer, device, clock, clock.instant + timedelta(hours=6, minutes=11, seconds=23))
        device.frames = [op.home(), *op.room("waiting")]
        for line in device.frames[-2].lines:
            if line["text"] == "01:45:00":
                line["text"] = timer_text
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert observations[-1] == ("busy", None)
        assert len(ledger.training_history(cfg.accounts[0])) == 1
        assert datetime.fromisoformat(timer.status()["next_slot"]) == growth_rest.next_reset(clock.instant)
        timer.cancel()


def test_two_timers_after_submission_keep_the_claim_pending(tmp_path, device, clock, observations):
    cfg, ledger = setup(tmp_path)
    device.frames = start_frames()
    device.frames[-2].lines.extend(tr.page("00:10:00").lines)
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["pending"] and not timer.grant and not result["growth_wait"]
        assert observations == [("idle", None)]
        assert not ledger.training_history(cfg.accounts[0])
        assert device.taps.count((1000, 624)) == 1
