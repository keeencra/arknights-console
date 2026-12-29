"""An isolated virtual controller checks a synthetic recipe bill and restores its empty seat."""

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_growth_daily as budget
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_growth_training as growth
import test_live_autopilot as live
import test_mastery_timing as timing
import test_module_daily as mod
import test_operator_daily as op
import test_workshop_staff as picker

from core.automation import base_policy, staff_live, training_supply, workshop_journal
from core.automation.ledger import Ledger
from core.config import EmulatorConfig
from core.planners.monthly_card import game_date
from core.services import growth_staff, workshop_data
from core.services.overview import resolve_account_dir

ACTOR = picker.WORKER


def staff(*args, **kwargs):
    return {
        "people": {ACTOR: {"name": ACTOR, "room": "", "mood": 16, "duty": "", "tired": False,
                           "skills": [{"id": "workshop_formula_lolxh[000]", "room": "workshop", "status": "生效"}]}},
        "rooms": {"加工站": {"staff": [], "limit": 1}},
    }


def stock(money=260300):
    return flow.warehouse({"糖聚块": 2, "模组数据块": 100, "糖组": 2, "异铁组": 1, "轻锰矿": 1}, money)


def craft(bonus=False):
    pages = flow.replace(budget.craft(260000)[:8], {
        "龙门币50300": "龙门币260300", "持有5": "持有2", "持有6": "持有3",
    })
    for index, mood in [(2, 16), (4, 15)]:
        pages[index].lines.extend(battle.frame(
            ("加工干员:" + ACTOR, 271, 174), (f"心情:{mood}/24", 268, 229), ("消耗心情:1", 277, 280),
        ).lines)
    if bonus:
        pages[3].lines.extend(battle.frame(("副产品:糖组×1", 732, 370)).lines)
        flow.replace([pages[4]], {"糖组0/2": "糖组1/2"})
    return pages


def inspect(name, mood):
    return [picker.hub(), picker.room(name, mood), op.home()]


@pytest.fixture
def controller(tmp_path, monkeypatch):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    cfg = budget.setup(tmp_path, mastery=None, growth_resources=True, growth_auto_train=True,
                       growth_workshop=True, base_shift=True, **growth.MOD, **linked.LINK)
    cfg.safety.max_actions_per_run = 8
    monkeypatch.setattr(staff_live, "binding", lambda *_: "workshop-fake")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", staff)
    assert workshop_data.effect(staff()["people"][ACTOR], "糖聚块")["mood"] == 1
    device.frames = [
        op.home(), *stock(), *inspect("", None),
        *picker.route("", ACTOR, mood=16), *stock(), *inspect(ACTOR, 16),
    ]
    return cfg, clock, device


@pytest.mark.parametrize("fee", [0, 300])
def test_budget_endpoint_and_checklist_use_same_staffed_fee_without_device(controller, tmp_path, monkeypatch, fee):
    cfg, clock, device = controller
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    account.emulator = EmulatorConfig(type="none")
    p = account.autopilot.daily
    people = staff()
    if not fee:
        people["people"][ACTOR]["skills"][0]["id"] = "workshop_formula_free[000]"
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: people)
    supply = training_supply.load(account, data, clock.instant)
    counts = {"糖聚块": 2, "模组数据块": 100, "糖组": 2, "异铁组": 1, "轻锰矿": 1, "龙门币": 50000}
    depot = {key: counts.get(name, 0) for name, key in supply["item_ids"].items()}
    path = resolve_account_dir(account, data) / "latest_DepotData.json"
    export = {"done": True, "syncTime": clock.instant.isoformat(), "data": depot}
    path.write_text(json.dumps(export), encoding="utf8")
    reject = Mock(side_effect=AssertionError("budget preview must remain offline"))
    for item in ("server.app.create_emulator_adapter", "server.app.sync_all_exports",
                 "socket.create_connection", "subprocess.Popen"):
        monkeypatch.setattr(item, reject)
    with live.client_for(tmp_path, cfg) as client:
        params = {"priority": p.growth_priority, "first": p.growth_first, "craft": True}
        response = client.get("/api/accounts/fixture/growth-budget", params=params)
        response.raise_for_status()
        doc = response.json()
        lmd = next(t for t in doc["totals"] if t["id"] == "4001")
        assert doc["workshop"]["jobs"] and doc["workshop"]["fees"] == fee
        assert (lmd["required"], lmd["available"], lmd["gap"]) == (40000 + fee, 40000, fee)
        assert "加工站" in doc["checklist"] and ("预计减免" in doc["checklist"]) == (fee == 0)
        assert not device.taps and not reject.called


@pytest.mark.parametrize("case", ["complete", "resume", "manual"])
def test_one_confirmed_worker_one_craft_and_unlock_then_restore_empty_slot(tmp_path, controller, case):
    cfg, clock, device = controller
    if case == "resume":
        cfg.safety.max_actions_per_run = 3
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(data)
    bonus = {"糖组": 1} if case == "complete" else {}
    device.frames += [
        *craft(bool(bonus)), *flow.warehouse({"糖聚块": 3, "模组数据块": 100, **bonus}, 260000),
        *flow.replace(mod.advance(), {"糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0"}),
    ]
    restore = [*inspect(ACTOR, 15), *picker.route(ACTOR, "", current=15)]
    if case == "complete":
        device.frames.extend(restore)
    elif case == "manual":
        device.frames.extend(inspect("", None))
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps
        result = linked.tick(client, timer)
        if case == "manual":
            assert not result["pending"] and not timer.grant
            assert workshop_journal.snapshot(account, data)["restore"] == {"original": "", "current": ACTOR}
            assert (980, 625) not in device.taps and len(device.taps) == len(device.frames) - 1
            assert len(ledger.review(account)["receipts"]) == 3
            return
        if case == "resume":
            assert result["growth_wait"] and result["results"][0]["verified_count"] == 3, result["results"]
            assert workshop_journal.snapshot(account, data)["restore"] == {"original": "", "current": ACTOR}
            timing.wake_at(client, timer, device, clock, clock.instant + timedelta(minutes=1))
            device.frames = [op.home(), *restore]
            result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], (result["results"], device.taps[-5:])
        assert len(device.taps) == len(device.frames) - 1, (result["results"], device.taps[-5:])
        assert not timer.grant and result["results"][0]["verified_count"] == (1 if case == "resume" else 4)
        receipts = list(reversed(ledger.review(account)["receipts"]))
        assert [r["step"] for r in receipts] == ["base_shift", "material_craft", "module_training", "base_shift"]
        assert receipts[0]["facts"]["plan"] == [ACTOR] and receipts[-1]["facts"]["plan"] == []
        usage = ledger.daily_usage(account, game_date())
        assert usage["crafted"] == 1 and usage["craft_lmd"] == 300 and usage["combat"]["spent"] == 0
        view = workshop_journal.snapshot(account, data)
        assert view["restore"] is None and len(view["receipts"]) == 1
        row = view["receipts"][0]
        assert row["drops"] == bonus
        assert row["worker"] == ACTOR and row["cost"] == 300 and row["use"] == 1
        assert not client.post(linked.URL).json()["plan"]["executable_actions"]


def test_no_charge_skill_at_zero_budget_still_consumes_one_daily_unit(tmp_path, controller, monkeypatch):
    cfg, _, device = controller
    account = cfg.accounts[0]
    account.autopilot.daily.craft_lmd_limit = 0
    people = staff()
    people["people"][ACTOR]["skills"][0]["id"] = "workshop_formula_free[000]"
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: people)
    bill = flow.replace(craft(), {"龙门币260300": "龙门币260000", "消耗300": "消耗0",
                                  "消耗心情:1": "消耗心情:4", "心情:15/24": "心情:12/24"})
    device.frames = [
        op.home(), *stock(260000), *inspect("", None), *picker.route("", ACTOR, mood=16),
        *stock(260000), *inspect(ACTOR, 16), *bill,
        *flow.warehouse({"糖聚块": 3, "模组数据块": 100}, 260000),
        *flow.replace(mod.advance(), {"糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0"}),
        *inspect(ACTOR, 12), *picker.route(ACTOR, "", current=12),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = linked.tick(client, linked.arm(client))
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 4
        usage = Ledger(Path(cfg.data_dir)).daily_usage(account, game_date())
        assert usage["crafted"] == 1 and usage["craft_lmd"] == 0
        brief = client.get("/api/accounts/fixture/briefing").json()
        assert brief["workshop"]["receipts"][0]["cost"] == 0 and not brief["workshop"]["restore"]


@pytest.mark.parametrize("case", ["fee", "worker", "mood", "bonus", "stock"])
def test_conflicts_stop_before_the_next_payment_and_keep_the_original(tmp_path, controller, case):
    cfg, _, device = controller
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(data)
    mapping = {
        "fee": {"消耗300": "消耗400"},
        "worker": {"加工干员:" + ACTOR: "加工干员:他人"},
        "mood": {"心情:15/24": "心情:13/24"},
        "bonus": {"副产品:糖组×1": "副产品:糖组×2"},
        "stock": {"糖组1/2": "糖组0/2"},
    }
    device.frames.extend(flow.replace(craft(True), mapping[case]))
    with live.client_for(tmp_path, cfg) as client:
        result = linked.tick(client, linked.arm(client))
        submitted = case in ("mood", "bonus", "stock")
        assert device.taps.count((1000, 650)) == int(submitted), result["results"]
        assert bool(result["pending"]) == submitted and len(ledger.pending()) == int(submitted)
        assert (1030, 612) not in device.taps and (980, 625) not in device.taps
        view = workshop_journal.snapshot(account, data)
        assert view["restore"] == {"original": "", "current": ACTOR} and not view["receipts"]
