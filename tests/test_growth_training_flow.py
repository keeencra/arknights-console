"""Cross-step growth flows using private plans, virtual taps and synthetic inventory."""

import json
from pathlib import Path

import pytest
import test_growth_daily as budget
import test_growth_resources_daily as resources
import test_growth_training as growth
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_training_daily as tr

from core.automation.ledger import Ledger
from core.planners.training import item_name


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def level_confirmation():
    # The synthetic LS settlement supplies just the five records needed at level 69.
    pages = op.path("level")
    for page, result in ((pages[2], False), (pages[3], True)):
        for line in page.lines:
            for name in resources.RECORDS:
                if line["text"].startswith(name):
                    count = 5 if name == "高级作战记录" else 0
                    line["text"] = name + ("0" if result else f"{count}/{count}")
    return pages


@pytest.mark.parametrize("available", [5, 4])
def test_ls_then_level_rechecks_records_before_paying(tmp_path, device, available):
    cfg = resources.setup(
        tmp_path,
        op=tr.OP | {"level": 69},
        goal=resources.LEVEL,
        reserve=2000,
        **(growth.AUTO | {"training_actions": ["level"], "training_lmd_limit": 12000}),
    )
    cfg.safety.allow_spend_currency = True
    device.frames = [
        op.home(),
        *growth.warehouse(resources.RECORDS | {"龙门币": 250000}),
        *resources.navigate(resources.LS, "战术演习", 70),
        *growth.warehouse(resources.RECORDS | {"高级作战记录": 5, "龙门币": 250000}),
        *growth.warehouse(resources.RECORDS | {"高级作战记录": available, "龙门币": 250000}),
    ]
    if available == 5:
        device.frames.extend(level_confirmation())
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [row["step"] for row in plan["actions"]] == ["material_farm", "growth_auto_train"]
        assert plan["executable_actions"] == 2 and not device.taps
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        paid = int(available == 5)
        assert [row["verified_count"] for row in result["results"]] == [1, paid]
        assert not result["pending"] and len(device.taps) == len(device.frames) - 1
        assert device.taps.count((1000, 624)) == paid
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert usage["combat"]["spent"] == 36
        assert (usage["training_steps"], usage["training_lmd"]) == (paid, 11027 * paid)
        if paid:
            assert not rot.preview(client)["executable_actions"]
        else:
            assert "还缺" in result["results"][1]["message"]


def test_mastery_start_wait_then_finish_never_repays_materials(tmp_path, device):
    cfg = resources.setup(
        tmp_path,
        op=op.MASTER,
        goal=op.MAX,
        reserve=0,
        material_farm=False,
        **(growth.AUTO | {"training_actions": ["mastery"], "training_limit": 4}),
    )
    stock = {item_name(key): 15 for key in op.COST["mastery"]}
    for phase, steps in (("mastery", 1), ("waiting", 1), ("finish", 2)):
        device.taps.clear()
        device.frames = [op.home()]
        if phase == "mastery":
            device.frames.extend(growth.warehouse(stock))
        device.frames.extend(op.room(phase))
        with live.client_for(tmp_path, cfg) as client:
            plan = rot.preview(client)
            assert plan["executable_actions"] == 1, plan["actions"]
            if phase != "mastery":
                assert "完成专精" in str(plan["actions"][0]["targets"])
            result = mat.execute(client, plan)
            assert result["state"] == "completed", result["results"]
            assert not result["pending"] and len(device.taps) == len(device.frames) - 1
            assert device.taps.count((1000, 624)) == int(phase != "waiting")
            assert device.taps.count((1030, 39)) == int(phase == "mastery")
            usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
            assert (usage["training_steps"], usage["training_lmd"]) == (steps, 0)
            assert rot.preview(client)["executable_actions"] == int(phase != "finish")
    history = Ledger(Path(cfg.data_dir)).training_history(cfg.accounts[0])
    facts = [json.loads(row["facts"]) for row in history]
    assert [f["job"]["kind"] for f in facts] == ["mastery", "finish"]
    assert [f["paid"] for f in facts] == [op.COST["mastery"], {}]


def mixed_stock(*, unlocked=False, skilled=False):
    parts = {
        "糖聚块": 97 if unlocked else 100,
        "三水锰矿": 100,
        "模组数据块": 98 if unlocked else 100,
        "数据增补条": 100,
        "技巧概要·卷2": 9 if skilled else 15,
        "固源岩": 11 if skilled else 15,
    }
    return [
        mat.warehouse(),
        resources.tab(parts),
        resources.tab({"龙门币": 220000 if unlocked else 260000}),
        op.home(),
    ]


def test_unlock_then_skill_then_upgrade_respects_distinct_tiers_of_one_module(tmp_path, device):
    cfg = growth.mixed(tmp_path, priority=2, module_limit=3)
    mod.save(cfg, [mod.GOAL, mod.GOAL | {"priority": 3, "level": 2}])
    device.frames = [
        op.home(),
        *mixed_stock(),
        *mod.advance(),
        *mixed_stock(unlocked=True),
        *growth.skill_at_60(),
        *mixed_stock(unlocked=True, skilled=True),
        *mod.advance(1),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert len(plan["actions"]) == plan["executable_actions"] == 1
        row = plan["actions"][0]
        start = row["growth_order"]["start"]
        assert row["growth_order"]["count"] == 3 and not device.taps
        assert [line.split()[0] for line in row["targets"][start : start + 3]] == ["P1", "P2", "P3"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert not result["pending"] and len(device.taps) == len(device.frames) - 1
        assert result["results"][0]["verified_count"] == 3
        module, skill = (1030, 612), (1000, 624)
        assert [tap for tap in device.taps if tap in (module, skill)] == [module, skill, module]
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert (usage["module_steps"], usage["module_lmd"], usage["module_blocks"]) == (2, 90000, 4)
        assert (usage["training_steps"], usage["training_lmd"]) == (1, 0)
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize("changed", [False, True])
def test_farm_then_workshop_then_exact_module_unlock(tmp_path, device, changed):
    cfg = budget.setup(
        tmp_path, mastery=None, growth_resources=True, growth_auto_train=True, **growth.MOD,
    )

    def stock(manganese=1, done=False):
        parts = {"糖聚块": 3 if done else 2, "模组数据块": 100}
        if not done:
            parts.update({"糖组": 2, "异铁组": 1, "轻锰矿": manganese})
        return [mat.warehouse(), resources.tab(parts),
                resources.tab({"龙门币": 260000 if done else 260300}), op.home()]

    craft = budget.craft(260000)[:8]
    unlock = mod.advance()
    mapping = {
        "龙门币50300": "龙门币260301" if changed else "龙门币260300",
        "持有5": "持有2", "持有6": "持有3",
        "糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0",
    }
    for page in craft + unlock:
        for line in page.lines:
            line["text"] = mapping.get(line["text"], line["text"])
    device.frames = [
        op.home(), *stock(0), *mat.run(), *stock(), *stock(), *craft,
        *stock(done=True), *stock(done=True), *unlock,
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [r["step"] for r in plan["actions"]] == [
            "material_farm", "material_craft", "growth_auto_train",
        ]
        result = mat.execute(client, plan)
        if changed:
            assert "余额不一致" in result["results"][1]["message"], result["results"]
            assert not result["pending"] and (1000, 650) not in device.taps
            assert (1030, 612) not in device.taps
            return
        assert [r["verified_count"] for r in result["results"]] == [1, 1, 1], result["results"]
        assert not result["pending"] and not rot.preview(client)["executable_actions"]
