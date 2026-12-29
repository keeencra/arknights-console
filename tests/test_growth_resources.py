"""Combined-budget resource allocation on synthetic counts, without device access."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import test_training_daily as tr

from core.automation import growth_supply, training_supply
from core.automation.training_supply import NoMaterials, SupplyStep, allocate
from core.config import AccountConfig, AppConfig, DailyPolicy, EmulatorConfig, save_config


def account(**options):
    role = AccountConfig(
        id="fixture", name="示例", maa_dir=None, emulator=EmulatorConfig(type="none"),
    )
    role.autopilot.daily = DailyPolicy(**({
        "material_mode": "growth", "material_farm": True, "growth_resources": True,
        "growth_expand": True, "material_craft": True, "craft_lmd_limit": 900,
    } | options))
    return role


def step(cost, priority=1, kind="training"):
    return SupplyStep("示例干员", priority, "示例步骤", cost, kind)


def supply(*orders, reserve=0, exp_reserve=0, **options):
    role = account(**options)
    p = role.autopilot.daily
    result = training_supply.build_supply(
        role, "fixture", datetime.now(UTC), reserve, p.growth_expand, orders,
        exp_reserve=exp_reserve,
    )
    result.update(
        mode="growth", first=p.growth_first, priority=p.growth_priority,
        training_priority=p.growth_priority, module_priority=p.module_priority,
        module_max_level=p.module_max_level,
    )
    return result


def stage(code, *drops):
    return {"stage": code, "cost": 20, "drops": list(drops)}


CE = stage("CE-5", "龙门币")
LS = stage("LS-5", "高级作战记录", "中级作战记录")
CA = stage("CA-5", "技巧概要·卷1", "技巧概要·卷2", "技巧概要·卷3")
PACK = stage("PR-D-2", "近卫芯片组")
CHIP = stage("PR-D-1", "近卫芯片")
RECORDS = {"基础作战记录": 1, "初级作战记录": 1, "中级作战记录": 1, "高级作战记录": 1}


def test_legacy_authorization_does_not_expand_to_resources():
    old = supply(step({"30011": 1, "4001": 100, "3303": 2}), growth_resources=False)
    assert old["names"] == ["源岩"] and "item_ids" not in old
    result = allocate(old, [CE, CA], {"源岩": 1})
    assert not result["choice"] and not result["training"].get("resources")
    with pytest.raises(NoMaterials):
        supply(step({"4001": 100, "3303": 2}), growth_resources=False)
    with pytest.raises(NoMaterials):
        supply(reserve=10000, exp_reserve=2000)
    with pytest.raises(ValueError, match="无法核对"):
        supply(step({"4002": 1}))


def test_level_only_uses_all_records_and_stops_without_farming_extra_currency():
    cost = {"4001": 1_100_000, "exp": 4000}
    plan = supply(step(cost), reserve=100_000, exp_reserve=100)
    assert plan["orders"][0]["item_costs"] == cost
    assert plan["names"] == list(plan["item_ids"])
    assert set(plan["names"]) == {"龙门币", *RECORDS}
    stock = RECORDS | {"龙门币": 1_200_000}
    result = allocate(plan, [CE, LS], stock)
    assert result["choice"] == LS
    assert result["training"]["farm_gaps"] == {"作战记录经验": 500}
    assert result["training"]["exp_reserve"] == 100
    assert {"name": "作战记录经验", "target": 4100, "stock": 3600, "gap": 500} in result["rows"]
    stock["高级作战记录"] += 1
    result = allocate(plan, [CE, LS], stock)
    assert not result["choice"] and not result["next_craft"]
    assert all(row["gap"] == 0 for row in result["rows"])
    stock["龙门币"] -= 1
    result = allocate(plan, [CE, LS], stock)
    assert result["choice"] == CE and result["training"]["farm_gaps"] == {"龙门币": 1}


@pytest.mark.parametrize("value", [None, True, 1.0, -1, 1_000_000])
def test_unverified_record_blocks_battle_and_otherwise_affordable_craft(value):
    plan = supply(step({"exp": 1, "30012": 1, "3303": 1}))
    counts = RECORDS | {"基础作战记录": value, "固源岩": 0, "源岩": 3, "龙门币": 100, "技巧概要·卷3": 0}
    result = allocate(plan, [CA, LS], counts)
    assert not result["choice"] and not result["next_craft"]
    assert "待核实" in result["reason"] and "基础作战记录" in result["reason"]
    assert result["training"]["farm_gaps"] == {}


def test_craft_fees_recompute_once_and_preserve_all_direct_costs():
    plan = supply(step({"30013": 1}), step({"4001": 2000}, 2), reserve=100)
    stock = {"固源岩组": 0, "固源岩": 4, "源岩": 3, "龙门币": 2199}
    report = allocate(plan, [CE], stock)
    assert report["training"]["fees"] == 300
    assert report["training"]["farm_gaps"] == {"龙门币": 201}
    assert report["choice"] == CE and not report["next_craft"]
    stock["龙门币"] = 2400
    report = allocate(plan, [CE], stock)
    assert not report["choice"] and report["next_craft"]["name"] == "固源岩"
    assert report["next_craft"]["floor"] == 2100
    report = allocate(plan, [CE], {"固源岩组": 0, "固源岩": 5, "龙门币": 2300})
    assert report["training"]["fees"] == 200 and not report["choice"]
    assert report["next_craft"]["name"] == "固源岩组"
    report = allocate(plan, [CE], {"固源岩组": 1, "龙门币": 2100})
    assert report["training"]["fees"] == 0 and not report["choice"] and not report["next_craft"]


def test_priority_is_first_unfunded_step_not_largest_unrelated_balance():
    plan = supply(
        step({"4001": 100}), step({"3303": 1}, 2), step({"4001": 100000}, 3), reserve=10,
    )
    stock = {"龙门币": 109, "技巧概要·卷3": 0}
    assert allocate(plan, [CE, CA], stock)["choice"] == CE
    stock["龙门币"] += 1
    assert allocate(plan, [CE, CA], stock)["choice"] == CA
    stock["技巧概要·卷3"] = 1
    assert allocate(plan, [CE, CA], stock)["choice"] == CE


def test_double_chips_only_expand_missing_products_never_replace_finished_chips():
    plan = supply(step({"3223": 3, "3222": 1, "3221": 2}))
    assert plan["item_ids"] == {
        "近卫双芯片": "3223", "近卫芯片组": "3222", "近卫芯片": "3221", "芯片助剂": "32001",
    }
    stock = {"近卫双芯片": 1, "近卫芯片组": 4, "近卫芯片": 2, "芯片助剂": 1}
    choices = [CHIP, PACK, stage("1-7", "近卫双芯片", "芯片助剂")]
    report = allocate(plan, choices, stock)
    assert report["choice"] == PACK and not report["next_craft"]
    assert report["training"]["farm_gaps"] == {"近卫芯片组": 1}
    assert report["training"]["manual_gaps"] == {"近卫双芯片": 2, "芯片助剂": 1}
    assert "制造站" in report["reason"]
    stock.update({"近卫芯片组": 5, "芯片助剂": 2})
    report = allocate(plan, choices, stock)
    assert not report["choice"] and not report["next_craft"]
    assert report["training"]["manual_gaps"] == {"近卫双芯片": 2}
    report = allocate(plan, choices, {"近卫双芯片": 3, "近卫芯片组": 1, "近卫芯片": 2})
    assert not report["choice"] and not report["training"]["manual_gaps"]
    assert all(row["gap"] == 0 for row in report["rows"])


def test_shared_catalysts_and_unread_finished_stock():
    plan = supply(step({"3213": 2}), step({"3223": 1}, 2))
    stock = {"先锋芯片组": 4, "近卫双芯片": 0, "近卫芯片组": 1, "芯片助剂": 2}
    report = allocate(plan, [PACK], stock)
    assert not report["choice"] and "先锋双芯片" in report["reason"]
    report = allocate(plan, [PACK], stock | {"先锋双芯片": 0})
    assert report["choice"] == PACK and report["training"]["manual_gaps"]["芯片助剂"] == 1
    report = allocate(plan, [PACK], stock | {"先锋双芯片": 1})
    assert "芯片助剂" not in report["training"]["manual_gaps"]


def test_nonfarmable_module_stock_and_block_reserve_are_not_stage_drops():
    plan = supply(
        step({"mod_unlock_token": 2, "mod_update_token_1": 1, "mod_update_token_2": 2}, kind="modules"),
        step({"3221": 1}), module_block_reserve=2,
    )
    choices = [CHIP, stage("1-7", "模组数据块", "数据增补条", "数据增补仪")]
    stock = {"近卫芯片": 0, "模组数据块": 3, "数据增补条": 0}
    assert not allocate(plan, choices, stock)["choice"]
    stock["数据增补仪"] = 1
    report = allocate(plan, choices, stock)
    assert report["choice"] == CHIP
    assert report["training"]["manual_gaps"] == {"模组数据块": 1, "数据增补条": 1, "数据增补仪": 1}
    stock["近卫芯片"] = 1
    report = allocate(plan, choices, stock)
    assert not report["choice"] and "手动" in report["reason"] and "全部备齐" not in report["reason"]


def test_real_saved_level_only_plan_cap_and_revision_survive_completion(tmp_path):
    role = account(
        growth_auto_train=True, operator_training=True, training_actions=["level"],
        training_lmd_limit=20000, growth_priority=3, training_priority=2,
    )
    cfg = AppConfig(data_dir=str(tmp_path / "isolated"), accounts=[role])
    save_config(cfg, tmp_path / "config.json")
    data = Path(cfg.data_dir)
    tr.export(cfg, op=tr.OP | {"level": 69})
    goal = tr.GOAL | {"skill": 3, "priority": 3}
    tr.save(cfg, goal)
    with pytest.raises(NoMaterials):
        training_supply.load(role, data)
    tr.save(cfg, goal | {"priority": 2})
    plan = training_supply.load(role, data)
    assert plan["revision"] == growth_supply.revision(role, data, datetime.now(UTC))
    assert set(plan["orders"][0]["item_costs"]) == {"4001", "exp"}
    report = allocate(plan, [CE, LS], RECORDS | {"龙门币": 0})
    assert report["training"]["training_priority"] == 2
    tr.export(cfg, op=tr.OP)
    with pytest.raises(NoMaterials):
        training_supply.load(role, data)
    assert growth_supply.revision(role, data, datetime.now(UTC)) != plan["revision"]
