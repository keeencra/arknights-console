"""A private daily controller with a virtual clock and scripted devices only."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_growth_currency_battle as battle
import test_growth_currency_daily as coins
import test_growth_currency_shop as quote
import test_growth_daily as budget
import test_growth_factory as factory
import test_growth_resources_daily as resources
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_growth_training as growth
import test_growth_training_flow as combined
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import (
    autopilot,
    daily_policy,
    growth_rest,
    growth_training,
    ledger,
    material_policy,
    module_policy,
    rotation,
    training_supply,
)
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners import monthly_card
from core.planners.training import item_name

LINK = {"growth_sanity": True, "sanity_clear": True, "growth_days": 2}
URL = live.BASE + "dry-run?growth_account_id=fixture"


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        # Saturday and Sunday both allow CE, PR-D and AP.
        instant = datetime(2026, 11, 7, 5, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    for module in (monthly_card, rotation, tr, training_supply, ledger, autopilot, material_policy,
                   growth_training, module_policy):
        monkeypatch.setattr(module, "datetime", Clock)
    return Clock


def preview(client):
    response = client.post(URL)
    assert response.status_code == 200, response.text
    result = response.json()["plan"]
    assert result["growth"]["account_id"] == "fixture"
    assert [r["step"] for r in result["actions"]] == ["growth_sanity"]
    assert result["executable_actions"] == 1, result["actions"][0].get("blocked_reason")
    return result


def arm(client):
    plan = preview(client)
    result = live.run(client, plan, confirm_growth=True, confirm_spend=True)
    assert result.status_code == 202 and result.json()["state"] == "armed", result.text
    return client.app.state.rotation_timer


def tick(client, timer):
    previous = client.app.state.autopilot_mgr._worker
    timer.tick(timer.grant)
    assert client.app.state.autopilot_mgr._worker is not previous, timer.status()
    return live.completed(client)


@pytest.mark.parametrize("bad", [
    {"sanity_clear": False}, {"sanity_stage": "1-7"}, {"growth_days": 0}, {"growth_days": 8},
    {"growth_days": True}, {"material_farm": False}, {"growth_resources": False},
    {"material_mode": "fixed"}, {"growth_sanity": 1},
])
def test_no_implicit_or_conflicting_grants(bad):
    base = {"material_mode": "growth", "material_farm": True, "growth_resources": True}
    with pytest.raises(ValidationError):
        DailyPolicy(**(LINK | base | bad))
    assert not DailyPolicy(sanity_clear=True, sanity_stage="1-7").growth_sanity


@pytest.mark.parametrize("missing", ["confirm_growth", "confirm_spend"])
def test_confirmation_is_scoped_to_growth_only(tmp_path, device, clock, missing):
    cfg = resources.setup(tmp_path, **LINK, annihilation=True, expiring_medicine=True)
    with live.client_for(tmp_path, cfg) as client:
        assert client.post(URL + "&rotation=timed").status_code == 409
        assert client.post(URL + "&daily_account_id=fixture").status_code == 409
        p = preview(client)
        result = live.run(client, p, **({"confirm_growth": True, "confirm_spend": True} | {missing: False}))
        assert result.status_code == 403
        assert not device.taps and not client.app.state.rotation_timer.grant


@pytest.mark.parametrize("mode", ["daily", "cross"])
def test_only_actual_deficits_and_stop_at_full_stock(tmp_path, device, clock, mode):
    cfg = resources.setup(tmp_path, **LINK)
    cfg.safety.max_actions_per_run = 2
    device.frames = [
        tr.home(), *resources.promotion(3, 1_000_000), *mat.run(120, "CE-6", 36),
        *resources.promotion(3, 1_020_000), *mat.run(84, "PR-D-1", 18),
        *resources.promotion(4, 1_020_000),
    ]
    with live.client_for(tmp_path, cfg) as client:
        if mode == "daily":
            p = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            assert [r["step"] for r in p["actions"]] == ["growth_sanity"]
            result = combat.submit(client, p)
        else:
            result = tick(client, arm(client))
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert len(device.taps) == len(device.frames) - 1
        assert not result["pending"] and not result["rotation_timer"]["armed"]
        assert not result["growth_wait"]
        final = ledger.Ledger(Path(cfg.data_dir)).material_scan(cfg.accounts[0])
        assert not final["used"] and final["counts"]["近卫芯片"] == 4


def insufficient(n):
    return [combat.recent(n, "PR-D-1"), combat.detail(n, stage="PR-D-1", cost=18),
            combat.menu(), tr.home()]


def test_impossible_reserve_does_not_schedule_endless_wakeups(tmp_path, device, clock):
    cfg = resources.setup(tmp_path, **LINK, sanity_reserve=990)
    device.frames = [tr.home(), *resources.promotion(3, 1_020_000), *insufficient(15)]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        result = tick(client, timer)
        assert result["state"] == "completed" and not timer.grant and not result["growth_wait"]
        assert "超过自然恢复上限" in str(result["results"])
        assert result["results"][0]["verified_count"] == 0 and not result["pending"]
        assert len(device.taps) == len(device.frames) - 1


def test_near_reset_waits_without_starting_a_stage(tmp_path, device, clock):
    due = growth_rest.next_reset(clock.instant)
    clock.instant = due.astimezone(UTC) - timedelta(minutes=5)
    cfg = resources.setup(tmp_path, **LINK)
    device.frames = [tr.home()]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        result = tick(client, timer)
        assert result["state"] == "completed" and not device.taps
        assert datetime.fromisoformat(timer.status()["next_slot"]) == due
        timer.cancel()


@pytest.mark.parametrize("reason", ["recovery", "quota", "reserve"])
def test_releases_device_then_rechecks_stock_without_replaying(tmp_path, device, clock, reason):
    cfg = resources.setup(tmp_path, **LINK, sanity_runs=1, sanity_reserve=10)
    first = resources.promotion(3, 1_020_000)
    device.frames = [tr.home(), *first]
    if reason == "quota":
        device.frames.extend([*mat.run(90, "PR-D-1", 18), *resources.promotion(3, 1_020_000)])
    else:
        device.frames.extend(insufficient(25))
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        until = timer.status()["until"]
        result = tick(client, timer)
        assert result["state"] == "completed" and timer.status()["armed"], result["results"]
        assert len(device.taps) == len(device.frames) - 1
        due = datetime.fromisoformat(timer.status()["next_slot"])
        assert due == (growth_rest.next_reset(clock.instant) if reason == "quota"
                       else clock.instant + timedelta(minutes=18))
        assert timer.device_lock.acquire(False)
        timer.device_lock.release()
        old_taps = len(device.taps)
        timer.tick(timer.grant)
        assert len(device.taps) == old_taps
        clock.instant = due.astimezone(UTC)
        if reason == "quota":
            with pytest.raises(ValueError, match="本游戏日"):
                training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
        device.taps.clear()
        # External inventory growth while waiting must suppress the now-unneeded replay.
        device.frames = [tr.home(), *resources.promotion(4 if reason == "reserve" else 3, 1_020_000)]
        if reason != "reserve":
            device.frames += [*mat.run(28, "PR-D-1", 18), *resources.promotion(4, 1_020_000)]
        assert timer.status()["until"] == until
        result = tick(client, timer)
        assert not result["pending"] and result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == int(reason != "reserve")
        assert not timer.status()["armed"] and len(device.taps) == len(device.frames) - 1


@pytest.mark.parametrize("cross_day", [False, True])
def test_currency_wait_requotes_then_manufactures_and_promotes(tmp_path, device, clock, cross_day):
    cfg = coins.red_setup(tmp_path, **LINK, sanity_runs=1, growth_red_stages=["AP-5"])
    device.frames = [
        shop.home(), *flow.stock(), *quote.red_quote(amount=80),
        *battle.course(sanity=28)[:2], combat.menu(), shop.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        result = tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        clock.instant = (growth_rest.next_reset(clock.instant).astimezone(UTC) if cross_day
                         else clock.instant + timedelta(minutes=12))
        device.taps.clear()
        device.frames = [
            shop.home(), *flow.stock(), *quote.red_quote(amount=80),
            *coins.red_replay(before=30, balance=102), *quote.red_quote(amount=102),
            *shop.red_route(before=102),
            *flow.stock(catalysts=1), *factory.route(station=2, product=2, packs=2),
            *flow.stock(3, 0),
            *flow.replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
        ]
        result = tick(client, timer)
        assert result["state"] == "completed" and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == 4
        assert len(device.taps) == len(device.frames) - 1
        assert not client.post(URL).json()["plan"]["executable_actions"]


def test_remaining_event_allowance_waits_then_requotes_and_upgrades(tmp_path, device, clock):
    cfg = coins.event_setup(tmp_path)
    a = cfg.accounts[0]
    a.autopilot.daily = DailyPolicy(**(a.autopilot.daily.model_dump() | LINK | {
        "growth_event_limit": 8, "growth_event_price": 6, "sanity_runs": 1,
    }))
    device.frames = [
        shop.home(), *coins.event_stock(16), *quote.event_quote(amount=5, units=2),
        *battle.course("event", "AB-4", 12), shop.home(), *quote.event_quote(amount=15, units=2),
        *coins.event_stock(16), *quote.event_quote(amount=15, units=2),
        *shop.event_route(before=15, units=2), *coins.event_stock(18),
        *quote.event_quote(amount=10, units=2, remaining=2),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        result = tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert len(device.taps) == len(device.frames) - 1
        due = growth_rest.next_reset(clock.instant)
        assert datetime.fromisoformat(timer.status()["next_slot"]) == due
        clock.instant = due.astimezone(UTC)
        device.taps.clear()
        device.frames = [
            shop.home(), *coins.event_stock(18), *quote.event_quote(amount=10, units=2, remaining=2),
            *shop.event_route(before=10, units=2, remaining=2), *coins.event_stock(20),
            *flow.replace(mod.advance(1), {"数据增补条100/20": "数据增补条20/20", "数据增补条80": "数据增补条0"}),
        ]
        result = tick(client, timer)
        assert result["state"] == "completed" and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert len(device.taps) == len(device.frames) - 1


@pytest.mark.parametrize("change", ["goal", "box", "cancel"])
def test_wait_does_not_transfer_authorization(tmp_path, device, clock, change):
    cfg = resources.setup(tmp_path, **LINK)
    device.frames = [tr.home(), *resources.promotion(3, 1_020_000), *insufficient(12)]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        assert tick(client, timer)["growth_wait"]
        grant = timer.grant
        previous = client.app.state.autopilot_mgr._worker
        device.taps.clear()
        clock.instant += timedelta(hours=1)
        if change == "goal":
            tr.save(cfg, resources.PROMOTE, reserve=5000, craft=False)
        elif change == "box":
            tr.export(cfg, op=resources.UNPROMOTED)
        else:
            timer.cancel()
        timer.tick(grant)
        assert not timer.grant and not timer.device_lock.locked() and not device.taps
        assert client.app.state.autopilot_mgr._worker is previous


def test_wait_for_same_mastery_across_resets_without_paying_twice(tmp_path, device, clock):
    cfg = resources.setup(
        tmp_path, op=op.MASTER, goal=op.MAX, reserve=0,
        **(LINK | growth.AUTO | {"training_actions": ["mastery"], "growth_days": 3}),
    )
    stock = {item_name(key): 15 for key in op.COST["mastery"]}
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        for phase in ("mastery", "waiting", "finish"):
            device.taps.clear()
            device.frames = [op.home()]
            if phase == "mastery":
                device.frames.extend(growth.warehouse(stock))
            device.frames.extend(op.room(phase))
            result = tick(client, timer)
            assert result["state"] == "completed" and not result["pending"], result["results"]
            assert len(device.taps) == len(device.frames) - 1
            assert result["results"][0]["verified_count"] == int(phase != "waiting")
            assert bool(timer.grant) == (phase != "finish")
            clock.instant = growth_rest.next_reset(clock.instant).astimezone(UTC)
        assert len(ledger.Ledger(Path(cfg.data_dir)).training_history(cfg.accounts[0])) == 2


def test_module_mission_waits_without_starting_an_unaffordable_stage(tmp_path, device, clock):
    cfg = mod.setup(tmp_path, actions=["mission", "unlock"], material_mode="growth", material_farm=True,
                    growth_resources=True, growth_auto_train=True, module_mission_runs=2, **LINK)
    device.frames = [
        op.home(), *flow.warehouse({"糖聚块": 100, "模组数据块": 100}, 260000),
        *mod.inspect(0, "0/1"), op.home(), combat.recent(4), combat.detail(4), combat.menu(), op.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        result = tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        assert datetime.fromisoformat(timer.status()["next_slot"]) == clock.instant + timedelta(minutes=12)
        assert result["results"][0]["verified_count"] == 0 and not result["pending"]
        assert len(device.taps) == len(device.frames) - 1
        timer.cancel()


def test_combined_cap_is_checked_at_claim_time():
    p = DailyPolicy(**LINK, material_mode="growth", growth_resources=True, material_farm=True,
                    sanity_runs=3, material_runs=10)
    usage = daily_policy.usage(None, "", monthly_card.game_date())
    usage["special"].update(red_runs=1, event_runs=1)
    usage["combat"]["material_farm"] = 1
    assert daily_policy.growth_remaining(p, usage) == 0
    for step in ["material_farm", "sanity_clear", "growth_special"]:
        with pytest.raises(SafetyViolationError, match="联动模式"):
            daily_policy.authorize(p, usage, "day", step, "1-7", {"action": "farm"})


def test_linked_farm_craft_then_unlock_after_a_submission_limit(tmp_path, device, clock):
    cfg = budget.setup(tmp_path, mastery=None, growth_resources=True, growth_auto_train=True,
                       **growth.MOD, **LINK)
    cfg.safety.max_actions_per_run = 2

    def stock(n):
        return flow.warehouse({"糖聚块": 2, "模组数据块": 100, "糖组": 2, "异铁组": 1, "轻锰矿": n}, 260300)

    def ready():
        return flow.warehouse({"糖聚块": 3, "模组数据块": 100}, 260000)

    craft = flow.replace(budget.craft(260000)[:8], {
        "龙门币50300": "龙门币260300", "持有5": "持有2", "持有6": "持有3",
    })
    device.frames = [op.home(), *stock(0), *mat.run(), *stock(1), *craft, *ready()]
    with live.client_for(tmp_path, cfg) as client:
        timer = arm(client)
        first = tick(client, timer)
        assert first["growth_wait"] and first["results"][0]["verified_count"] == 2, first["results"]
        assert len(device.taps) == len(device.frames) - 1
        clock.instant = growth_rest.next_reset(clock.instant).astimezone(UTC)
        device.taps.clear()
        unlock = flow.replace(mod.advance(), {"糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0"})
        device.frames = [op.home(), *ready(), *unlock]
        result = tick(client, timer)
        assert result["state"] == "completed" and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == 1 and not result["pending"]
        assert len(device.taps) == len(device.frames) - 1


def test_ready_p1_module_p2_skill_p3_upgrade_use_no_extra_sanity(tmp_path, device, clock):
    cfg = growth.mixed(tmp_path, priority=2, module_limit=3, material_farm=True, **LINK)
    mod.save(cfg, [mod.GOAL, mod.GOAL | {"priority": 3, "level": 2}])
    device.frames = [
        op.home(), *combined.mixed_stock(), *mod.advance(),
        *combined.mixed_stock(unlocked=True), *growth.skill_at_60(),
        *combined.mixed_stock(unlocked=True, skilled=True), *mod.advance(1),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = tick(client, arm(client))
        assert result["state"] == "completed" and not result["rotation_timer"]["armed"], result["results"]
        assert result["results"][0]["verified_count"] == 3
        assert len(device.taps) == len(device.frames) - 1
        module, skill = (1030, 612), (1000, 624)
        assert [tap for tap in device.taps if tap in (module, skill)] == [module, skill, module]
