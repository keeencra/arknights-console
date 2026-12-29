"""Exercise linked medicine, currency and module routes on synthetic screens only."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import test_growth_currency_battle as battle
import test_growth_currency_daily as coins
import test_growth_currency_shop as quote
import test_growth_factory as factory
import test_growth_sanity as linked
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_module_daily as mod
import test_operator_daily as op
import test_sanity_daily as combat

from core.automation import growth_rest
from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.monthly_card import game_date

MEDICINE = linked.LINK | {"expiring_medicine": True, "sanity_runs": 1}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return linked.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    return linked.clock.__wrapped__(monkeypatch)


def dose(before):
    return [
        combat.terminal(before), combat.medicine(target=before + 60, expiry="2小时"),
        combat.terminal(before + 60), combat.menu(), shop.home(),
    ]


def verify_dose(cfg, source, stage, cost, before, *, total=1):
    ledger = Ledger(Path(cfg.data_dir))
    account = cfg.accounts[0]
    doses = [r for r in ledger.review(account)["receipts"] if r["step"] == "expiring_medicine"]
    assert len(doses) == total
    last = doses[0]
    assert last["outcome"] == "verified" and last["evidence"]["after"] == before + 60
    facts = last["facts"]
    assert facts["before"] == before and facts["gain"] == 60 and facts["quantity"] == 1
    need = facts["need"]
    reserve = account.autopilot.daily.sanity_reserve
    assert need["source"] == source and need["stage"] == stage
    assert need["cost"] == cost and need["reserve"] == reserve
    assert need["gap"] == reserve + cost - before > 0
    usage = ledger.daily_usage(account, game_date())
    assert usage["combat"]["expiring_medicine"] == 1 and usage["combat"]["restored"] == 60
    return usage


@pytest.mark.parametrize("already_paid_in", [False, True])
def test_red_rechecks_live_price_and_balance_before_farming(tmp_path, device, clock, already_paid_in):
    cfg = coins.red_setup(tmp_path, **MEDICINE, growth_red_stages=["AP-5"], sanity_reserve=4)
    device.frames = [
        shop.home(), *flow.stock(), *quote.red_quote(amount=80),
        *battle.course(sanity=28)[:2], combat.menu(), shop.home(), *dose(28),
        *flow.stock(),
    ]
    # If the balance is now sufficient, the original stage decision is obsolete.
    if not already_paid_in:
        device.frames += [*quote.red_quote(amount=80), *coins.red_replay(before=88, balance=102)]
    device.frames += [
        *quote.red_quote(amount=102), *shop.red_route(before=102),
        *flow.stock(catalysts=1), *factory.route(station=2, product=2, packs=2), *flow.stock(3, 0),
        *flow.replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and not result["growth_wait"]
        runs = int(not already_paid_in)
        assert result["results"][0]["verified_count"] == 4 + runs
        assert len(device.taps) == len(device.frames) - 1 and device.taps.count((1100, 515)) == runs
        usage = verify_dose(cfg, "red", "AP-5", 30, 28)
        assert usage["special"].get("red_runs", 0) == runs and usage["combat"]["spent"] == 30 * runs
        assert usage["special"]["red"] == 90 and usage["special"]["factory"] == 1
        assert usage["training_steps"] == 1


def test_cheaper_authorized_stage_wins_over_medicine(tmp_path, device, clock):
    cfg = coins.red_setup(tmp_path, **MEDICINE, sanity_reserve=10)
    device.frames = [
        shop.home(), *flow.stock(), *quote.red_quote(amount=79),
        *battle.course(sanity=22)[:2], combat.menu(), shop.home(),
        *coins.red_replay(22, "AP-1", 10, 85), *quote.red_quote(amount=85),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        assert result["results"][0]["verified_count"] == 1 and not result["pending"]
        assert len(device.taps) == len(device.frames) - 1
        assert datetime.fromisoformat(timer.status()["next_slot"]) == growth_rest.next_reset(clock.instant)
        usage = Ledger(Path(cfg.data_dir)).daily_usage(cfg.accounts[0], game_date())
        assert usage["combat"]["expiring_medicine"] == 0 and usage["combat"]["spent"] == 10
        timer.cancel()


def event_pack(units, remaining):
    def card(amount):
        return quote.event_quote(amount=amount, units=2, remaining=remaining)

    return [
        shop.home(), *coins.event_stock(units), *card(5),
        *battle.course("event", "AB-4", 12, 8)[:3], combat.menu(), shop.home(), *dose(8),
        *coins.event_stock(units), *card(5),
        *battle.course("event", "AB-4", 12, 68), shop.home(), *card(10),
        *coins.event_stock(units), *card(10), *shop.event_route(before=10, units=2, remaining=remaining),
        *coins.event_stock(units + 2),
    ]


def test_daily_dose_and_event_quota_reset_then_finish_module(tmp_path, device, clock):
    cfg = coins.event_setup(tmp_path)
    a = cfg.accounts[0]
    a.autopilot.daily = DailyPolicy(**(a.autopilot.daily.model_dump() | MEDICINE | {
        "sanity_reserve": 2, "growth_event_limit": 8, "growth_event_price": 6,
    }))
    device.frames = [*event_pack(16, 3), *quote.event_quote(amount=5, units=2, remaining=2)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        first = linked.tick(client, timer)
        assert first["state"] == "completed" and first["growth_wait"], first["results"]
        assert first["results"][0]["verified_count"] == 3 and not first["pending"]
        assert len(device.taps) == len(device.frames) - 1
        usage = verify_dose(cfg, "event", "AB-4", 12, 8)
        assert usage["special"]["event_runs"] == 1 and usage["special"]["event"] == 5
        due = growth_rest.next_reset(clock.instant)
        assert datetime.fromisoformat(timer.status()["next_slot"]) == due
        clock.instant = due.astimezone(UTC)
        device.taps.clear()
        device.frames = [
            *event_pack(18, 2),
            *flow.replace(mod.advance(1), {"数据增补条100/20": "数据增补条20/20", "数据增补条80": "数据增补条0"}),
        ]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == 4 and not result["pending"]
        assert len(device.taps) == len(device.frames) - 1
        usage = verify_dose(cfg, "event", "AB-4", 12, 8, total=2)
        assert usage["special"]["event_runs"] == 1 and usage["special"]["event"] == 5
        assert usage["module_steps"] == 1 and usage["combat"]["spent"] == 12


def test_module_mission_rechecks_progress_after_medicine_then_unlocks(tmp_path, device, clock):
    cfg = mod.setup(tmp_path, actions=["mission", "unlock"], material_mode="growth",
                    material_farm=True, growth_resources=True, growth_auto_train=True,
                    module_mission_runs=1, **MEDICINE)

    def stock():
        return flow.warehouse({"糖聚块": 100, "模组数据块": 100}, 260000)

    replay = flow.replace(mod.replay(), {"35/135": "64/135", "29/135": "58/135"})
    device.frames = [
        op.home(), *stock(), *mod.inspect(0, "0/1"), op.home(),
        combat.recent(4), combat.detail(4), combat.menu(), op.home(), *dose(4),
        *stock(), *replay, *stock(), *mod.advance(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 3 and not timer.grant
        assert device.taps.count((1100, 515)) == 1 and len(device.taps) == len(device.frames) - 1
        usage = verify_dose(cfg, "module_mission", "1-7", 6, 4)
        assert usage["module_runs"] == 1 and usage["module_steps"] == 1
        assert usage["combat"]["spent"] == 6 and usage["combat"]["material_farm"] == 0
