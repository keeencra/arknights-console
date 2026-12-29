"""Combined training and module supply on a virtual device with temporary plans and exports."""

from datetime import datetime
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import training_supply
from core.config import DailyPolicy
from core.services.plan_data import plan_file

# Both goals need three 糖聚块. Only the mastery needs RMA70-12.
OPER = op.MASTER | {"level": 60, "modules": {mod.MID: 0}}
MASTERY = op.MAX | {"level": 60, "mastery": [0, 1, 0]}
MODULE = mod.GOAL | {"priority": 2}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def setup(tmp_path, *, mastery=MASTERY, module=MODULE, **options):
    policy = {
        "material_goals": [],
        "material_mode": "growth",
        "growth_expand": True,
        "material_craft": True,
        "craft_limit": 3,
        "craft_lmd_limit": 900,
    } | options
    # A direct drop of the product replaces the ingredient stage in non-expanding mode.
    first = "30083" if policy["growth_expand"] else "30024"
    stages = [mat.stage("1-7", 6, first), mat.stage("1-8", 8, "30103")]
    cfg = mat.setup(tmp_path, stages=stages, **policy)
    cfg.safety.allow_spend_currency = True
    if "03:59" not in cfg.rotation.times:
        cfg.rotation.times.insert(0, "03:59")
    tr.export(cfg, op=OPER)
    if mastery:
        tr.save(cfg, mastery, reserve=1000, craft=False)
    if module:
        mod.save(cfg, [module], reserve=10000)
    return cfg


def stock(product=5, rma=3, manganese=1):
    counts = {"糖聚块": product, "RMA70-12": rma}
    if product < 6:
        counts.update({"糖组": 2, "异铁组": 1, "轻锰矿": manganese})
    labels = [
        (f"{name}×{n}", 160 + i * 220, 245)
        for i, (name, n) in enumerate(counts.items())
        if n is not None
    ]
    return [mat.warehouse(), mat.warehouse(*labels, "已到底"), tr.home()]


def listing():
    return tr.page("加工站", ("养成材料", 199, 220), ("糖聚块", 566, 410))


def bill(money, *, after=False):
    return tr.page(
        "加工站",
        ("糖聚块", 880, 175),
        ("加工数量1", 930, 388),
        (f"龙门币{money}", 1100, 55),
        ("消耗300", 940, 533),
        (f"持有{6 if after else 5}", 931, 244),
        (f"糖组{0 if after else 2}/2", 412, 452),
        (f"异铁组{0 if after else 1}/1", 620, 452),
        (f"轻锰矿{0 if after else 1}/1", 818, 452),
        ("开始加工", 1000, 650),
    )


def craft(after=50000):
    # 40,000 for the module + max(1,000, 10,000) in reserves + one 300 fee.
    return [
        tr.base(),
        listing(),
        bill(50300),
        battle.frame("加工完成", ("糖聚块×1", 642, 340)),
        bill(after, after=True),
        listing(),
        tr.base(),
        tr.home(),
        *stock(6),
    ]


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "batch"])
def test_farm_missing_ingredient_then_craft_only_the_combined_gap(
    tmp_path, device, monkeypatch, mode
):
    cfg = setup(tmp_path)
    device.frames = [tr.home(), *stock(manganese=0), *mat.run(), *stock(), *stock(), *craft()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [r["step"] for r in plan["actions"]] == ["material_farm", "material_craft"]
        assert plan["executable_actions"] == 2, plan["actions"]
        report = plan["actions"][0]["materials"]["training"]
        assert (report["mode"], report["first"], report["priority"]) == ("growth", "training", 4)
        assert [row["kind"] for row in report["orders"]] == ["training", "modules"]
        assert not device.taps
        if mode == "now":
            assert live.run(client, plan, confirm_rotation=True).status_code == 403
            result = mat.execute(client, plan)
        elif mode == "daily":
            plan = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            result = combat.submit(client, plan)
        elif mode == "timed":
            timed = rot.preview(client, "timed")
            response = live.run(client, timed, confirm_spend=True, confirm_rotation=True)
            assert response.status_code == 202
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        else:
            result = batch.execute(client, batch.options(client), spend=True)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 1]
        assert not result["pending"] and len(device.taps) == len(device.frames) - 1
        assert device.taps.count((1000, 650)) == 1
        daily = client.get("/api/accounts/fixture/briefing").json()["daily"]
        assert daily["usage"]["combat"]["spent"] == 6
        assert daily["usage"]["crafted"] == 1 and daily["usage"]["craft_lmd"] == 300
        materials = daily["materials"]
        assert {r["name"]: r["target"] for r in materials["rows"]} == {"糖聚块": 6, "RMA70-12": 3}
        assert all(r["gap"] == 0 for r in materials["rows"])
        assert not materials["choice"] and not materials["next_craft"]


def test_reselect_stage_after_each_count_then_stop_before_run_limit(tmp_path, device):
    cfg = setup(tmp_path, growth_expand=False, material_craft=False)
    device.frames = [
        tr.home(),
        *stock(rma=2),
        *mat.run(35, "1-8", 8),  # P1 mastery
        *stock(),
        *mat.run(27, "1-7", 6),  # P2 module
        *stock(6),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [2]
        assert len(device.taps) == len(device.frames) - 1
        info = client.get("/api/accounts/fixture/briefing").json()
        assert [r["target"] for r in info["review"]["receipts"]] == ["1-7", "1-8"]
        assert info["daily"]["usage"]["combat"]["spent"] == 14


@pytest.mark.parametrize(
    "manganese, product", [(0, 5), (1, 6)], ids=["no_drop", "product_now_ready"]
)
def test_workshop_rechecks_stock_after_last_allowed_battle(tmp_path, device, manganese, product):
    cfg = setup(tmp_path, material_runs=1)
    device.frames = [
        tr.home(),
        *stock(manganese=0),
        *mat.run(),
        *stock(manganese=manganese),
        *stock(product, manganese=manganese),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 0]
        assert not result["pending"] and len(device.taps) == len(device.frames) - 1
        assert (1000, 650) not in device.taps
        daily = client.get("/api/accounts/fixture/briefing").json()["daily"]
        assert daily["usage"]["combat"]["spent"] == 6
        assert daily["usage"]["crafted"] == daily["usage"]["craft_lmd"] == 0
        rows = daily["materials"]["rows"]
        assert next(r["gap"] for r in rows if r["name"] == "糖聚块") == 6 - product


@pytest.mark.parametrize("issue", ["enough", "missing"])
def test_sufficient_stock_or_missing_ingredient_never_spends(tmp_path, device, issue):
    cfg = setup(tmp_path)
    current = {"product": 6} if issue == "enough" else {"manganese": None}
    device.frames = [tr.home(), *stock(**current), *stock(**current)]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [0, 0]
        assert not result["pending"] and (1000, 650) not in device.taps
        info = client.get("/api/accounts/fixture/briefing").json()
        assert not info["review"]["receipts"]
        materials = info["daily"]["materials"]
        assert not materials["choice"] and not materials["next_craft"]
        assert ("待核实" in materials["reason"]) == (issue == "missing")


@pytest.mark.parametrize("limit", ["reserve", "daily"])
def test_craft_respects_both_plan_costs_and_daily_allowance(tmp_path, device, limit):
    cfg = setup(tmp_path, material_farm=False, craft_lmd_limit=299 if limit == "daily" else 900)
    device.frames = [tr.home(), *stock()]
    if limit == "reserve":
        device.frames.extend([tr.base(), listing(), bill(50299), listing(), tr.base(), tr.home()])
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert not result["pending"] and result["results"][0]["verified_count"] == 0
        assert (1000, 650) not in device.taps and len(device.taps) == len(device.frames) - 1


def test_wrong_fee_receipt_freezes_both_steps(tmp_path, device):
    cfg = setup(tmp_path)
    device.frames = [tr.home(), *stock(), *stock(), *craft(after=49999)]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "pending" and result["pending"][0]["target"] == "糖聚块"
        assert not rot.preview(client)["executable_actions"]
        assert device.taps.count((1000, 650)) == 1
        assert not client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]["crafted"]


@pytest.mark.parametrize("kind", ["training", "modules"])
def test_changing_either_saved_plan_invalidates_preview(tmp_path, device, kind):
    cfg = setup(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        if kind == "training":
            tr.save(cfg, MASTERY, reserve=2000, craft=False)
        else:
            mod.save(cfg, [MODULE], reserve=10001)
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        assert not device.taps


@pytest.mark.parametrize("kind", ["training", "modules"])
@pytest.mark.parametrize("issue", ["unknown", "corrupt"])
def test_one_valid_plan_cannot_mask_an_unverified_second_plan(tmp_path, device, kind, issue):
    cfg = setup(tmp_path)
    if issue == "corrupt":
        path = Path(cfg.data_dir) / plan_file(cfg.accounts[0], training=kind == "training")
        assert path.is_file()
        path.write_text("{", encoding="utf8")
    else:
        tr.export(cfg, op=OPER | ({"skills": None} if kind == "training" else {"modules": {}}))
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        assert not device.taps


@pytest.mark.parametrize(
    "options, expected",
    [
        ({"mastery": None}, ["modules"]),
        ({"module": None}, ["training"]),
        ({"growth_priority": 1}, ["training"]),
        ({"module_priority": 1}, ["training"]),
        ({"module": MODULE | {"level": 3}, "module_max_level": 1}, ["training", "modules"]),
        ({"module": mod.GOAL, "growth_first": "modules"}, ["modules", "training"]),
    ],
)
def test_priority_caps_tie_break_and_single_saved_plan(tmp_path, options, expected):
    cfg = setup(tmp_path, **options)
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    assert [row["kind"] for row in supply["orders"]] == expected
    assert supply["lmd"] == (40000 if "modules" in expected else 0)


def test_growth_crafting_requires_explicit_expansion():
    assert not DailyPolicy(material_mode="growth").growth_expand
    with pytest.raises(ValidationError):
        DailyPolicy(material_mode="growth", material_craft=True, craft_lmd_limit=900)
