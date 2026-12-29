"""Resource runs use private plans, synthetic stage files, OCR and a virtual adapter."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr

from core.automation import material_policy as policy
from core.automation import sanity_policy
from core.config import DailyPolicy
from core.planners.training import item_name
from core.services.overview import resolve_account_dir

CE = {
    "code": "CE-6",
    "stageId": "wk_melee_6",
    "apCost": 36,
    "dropInfos": [{"dropType": "FURNITURE", "itemId": "furni"}],
}
LS = mat.stage("LS-6", 36, "2003", "2004") | {"stageId": "wk_kc_6"}
CA = mat.stage("CA-5", 30, "3301", "3302", "3303") | {"stageId": "wk_fly_5"}
PR = mat.stage("PR-D-1", 18, "3221", "3281") | {"stageId": "pro_d_1"}
PROMOTE = tr.GOAL | {"level": 1, "skill": 3}
UNPROMOTED = tr.OP | {"elite": 0, "level": 50}
LEVEL = tr.GOAL | {"skill": 3}
RECORDS = {"基础作战记录": 0, "初级作战记录": 0, "中级作战记录": 0, "高级作战记录": 0}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def setup(tmp_path, *, op=UNPROMOTED, goal=PROMOTE, reserve=1_000_000, **options):
    # These scripted routes test all stages independently of the host weekday.
    if not options.get("growth_sanity") and "growth_open_from" not in options:
        options.update(growth_open_from="2000-01-01T00:00", growth_open_until="2099-01-01T00:00")
    cfg = mat.setup(
        tmp_path,
        stages=[CE, LS, CA, PR],
        material_mode="growth",
        material_goals=[],
        growth_resources=True,
        **options,
    )
    tr.export(cfg, op=op)
    tr.save(cfg, goal, reserve=reserve, craft=False)
    return cfg


def tab(counts):
    labels = [(f"{k}×{n}", 130 + i * 210, 300) for i, (k, n) in enumerate(counts.items())]
    return mat.warehouse(*labels, "已到底")


def promotion(chips, money):
    return [
        mat.warehouse(),
        tab({"近卫芯片": chips, "固源岩": 4, "装置": 3}),
        tab({"龙门币": money}),
        tr.home(),
    ]


def records(stock, money="1200000"):
    page = tab(stock)
    page.lines += battle.frame((f"龙门币{money}", 570, 44)).lines
    return [mat.warehouse(), page, tr.home()]


def navigate(stage, title, sanity):
    code, cost = stage["code"], stage["apCost"]
    path = [combat.mark(combat.terminal(sanity), "StageResource", 447, 621)]
    if code.startswith("PR-"):
        path.append(battle.frame(("芯片搜索", 920, 420)))
    return [
        *path,
        battle.frame((title, 480, 220)),
        battle.frame((code, 410, 350)),
        combat.detail(sanity, stage=code, cost=cost),
        *combat.course(sanity, code, cost),
        combat.menu(),
        tr.home(),
    ]


def test_two_tabs_reselect_from_lmd_to_chips_and_repeat_only_after_zero_drop(tmp_path, device):
    cfg = setup(tmp_path)
    device.frames = [
        tr.home(),
        *promotion(3, 1_000_000),
        *navigate(CE, "货物运送", 120),
        *promotion(3, 1_020_000),
        *navigate(PR, "身先士卒", 84),
        *promotion(3, 1_020_000),
        *mat.run(66, "PR-D-1", 18),
        *promotion(4, 1_020_000),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not device.taps and plan["executable_actions"] == 1, plan["actions"]
        choices = plan["actions"][0]["materials"]["choices"]
        assert {c["stage"]: c["drops"] for c in choices} == {
            "CE-6": ["龙门币"],
            "PR-D-1": ["近卫芯片"],
        }
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [3]
        assert not result["pending"] and len(device.taps) == len(device.frames) - 1
        assert device.taps.count((870, 39)) == device.taps.count((1030, 39)) == 4
        info = client.get("/api/accounts/fixture/briefing").json()
        assert info["daily"]["usage"]["combat"]["spent"] == 72
        assert [r["target"] for r in info["review"]["receipts"]] == ["PR-D-1", "PR-D-1", "CE-6"]
        materials = info["daily"]["materials"]
        assert not materials["choice"] and all(r["gap"] == 0 for r in materials["rows"])


def test_level_only_uses_basic_tab_and_counts_all_four_record_tiers(tmp_path, device):
    cfg = setup(tmp_path, op=tr.OP | {"level": 69}, goal=LEVEL)
    device.frames = [
        tr.home(),
        *records(RECORDS),
        *navigate(LS, "战术演习", 70),
        *records(RECORDS | {"中级作战记录": 10}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1
        assert device.taps.count((870, 39)) == 2 and (1030, 39) not in device.taps
        daily = client.get("/api/accounts/fixture/briefing").json()["daily"]
        assert daily["usage"]["combat"]["spent"] == 36
        assert {r["name"]: r["stock"] for r in daily["materials"]["rows"]} == {
            "龙门币": 1_200_000,
            "作战记录经验": 10_000,
        }
        assert not daily["materials"]["choice"]


def test_books_and_money_on_one_screen_do_not_require_another_tab(tmp_path, device):
    cfg = setup(tmp_path, op=tr.OP, goal=tr.GOAL)
    stock = {"固源岩": 4, "龙门币": 1_000_000}
    device.frames = [
        tr.home(),
        mat.warehouse(),
        tab(stock | {"技巧概要·卷2": 5}),
        tr.home(),
        *navigate(CA, "空中威胁", 70),
        mat.warehouse(),
        tab(stock | {"技巧概要·卷2": 6}),
        tr.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1
        assert (870, 39) not in device.taps and len(device.taps) == len(device.frames) - 1
        info = client.get("/api/accounts/fixture/briefing").json()
        assert [r["target"] for r in info["review"]["receipts"]] == ["CA-5"]
        assert not info["daily"]["materials"]["choice"]


@pytest.mark.parametrize("issue", ["missing_record", "abbreviated", "oversized", "ambiguous"])
def test_uncertain_inventory_never_authorizes_resource_battle(tmp_path, device, issue):
    cfg = setup(tmp_path, op=tr.OP | {"level": 69}, goal=LEVEL)
    stock = RECORDS.copy()
    if issue == "missing_record":
        del stock["初级作战记录"]
    money = {"abbreviated": "120万", "oversized": "1000000000"}.get(issue, "1200000")
    device.frames = [tr.home(), *records(stock, money)]
    if issue == "ambiguous":
        device.frames[2].lines += battle.frame(("龙门币×100", 1060, 408)).lines
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"] and result["results"][0]["verified_count"] == 0
        assert len(device.taps) <= 3
        assert not client.get("/api/accounts/fixture/briefing").json()["review"]["receipts"]


@pytest.mark.parametrize("issue", ["closed", "locked", "wrong_stage", "price"])
def test_resource_detail_requires_open_stage_and_catalog_cost(tmp_path, device, issue):
    cfg = setup(tmp_path)
    page = combat.detail(
        80, stage="CE-5" if issue == "wrong_stage" else "CE-6", cost=35 if issue == "price" else 36
    )
    if issue == "closed":
        page.lines += battle.frame("关卡未开放").lines
    if issue == "locked":
        page.lines += battle.frame("未解锁").lines
    device.frames = [tr.home(), *promotion(4, 100), combat.recent(80, "CE-6"), page]
    if issue == "closed":
        device.frames += [combat.menu(), tr.home(), *promotion(4, 100)]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        if issue == "closed":
            assert result["state"] == "completed", result["results"]
            report = rot.preview(client)["actions"][0]["materials"]
            blocked = next(row for row in report["openings"] if row["family"] == "CE")
            assert blocked["observed_closed"] and not blocked["open"] and report["choice"] is None
        else:
            assert result["state"] == "not_executed", result["results"]
        assert not result["pending"] and result["results"][0]["verified_count"] == 0
        assert len(device.taps) == len(device.frames) - 1


def test_preview_matches_export_ids_but_fresh_stock_cancels_run(tmp_path, device):
    cfg = setup(tmp_path)
    folder = resolve_account_dir(cfg.accounts[0], Path(cfg.data_dir))
    exported = {
        "done": True,
        "syncTime": datetime.now(UTC).isoformat(),
        "data": {"3221": 4, "30012": 4, "30062": 3, "4001": 1_019_999},
    }
    (folder / "latest_DepotData.json").write_text(json.dumps(exported), encoding="utf8")
    device.frames = [tr.home(), *promotion(4, 1_020_000)]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["actions"][0]["materials"]["choice"]["stage"] == "CE-6" and not device.taps
        result = mat.execute(client, plan)
        assert result["state"] == "completed" and result["results"][0]["verified_count"] == 0
        assert len(device.taps) == len(device.frames) - 1


def test_catalog_rejects_conflicts_and_limits_resource_authorization(tmp_path):
    cfg = setup(tmp_path, material_stages=["CE-6", "CA-5", "LS-6", "PR-D-1", "PR-A-2", "1-7"])
    a = cfg.accounts[0]
    stages = [
        CE,
        CA | {"apCost": 37},
        LS,
        LS | {"apCost": 35},
        PR | {"stageId": "pro_a_1"},
        mat.stage("PR-A-2", 36, "3222"),  # Wrong profession.
        mat.stage("PR-B-1", 18, "3241"),
        mat.stage("1-7", 6, "30012", "4001"),
    ]
    (Path(a.maa_dir) / "resource/stages.json").write_text(json.dumps(stages), encoding="utf8")
    ids = {item_name(k): k for k in ("4001", "3302", "2003", "3221", "3222", "3241", "30012")}
    supply = {"names": list(ids), "item_ids": ids}
    p = a.autopilot.daily
    assert policy.catalog(p, a.maa_dir, supply) == [
        {"stage": "CE-6", "cost": 36, "drops": ["龙门币"]},
        {"stage": "1-7", "cost": 6, "drops": ["固源岩"]},
    ]
    facts = {
        "method": "auto_deploy",
        "difficulty": "normal",
        "quantity": 1,
        "cost": 36,
        "before": 84,
        "scan": "a" * 32,
    }
    usage = {"material_farm": 0}
    assert sanity_policy.allowed(p, usage, "material_farm", "CE-6", facts)
    assert not sanity_policy.allowed(p, usage, "material_farm", "PR-B-1", facts)
    for mode in ("growth", "modules", "training"):
        disabled = DailyPolicy(material_farm=True, material_mode=mode)
        assert not sanity_policy.allowed(disabled, usage, "material_farm", "CE-6", facts)


def test_chip_routes_keep_professions_and_tiers_separate_without_quantities(tmp_path):
    a = setup(tmp_path).accounts[0]
    roles = {
        "A": ("重装", "医疗"),
        "B": ("狙击", "术师"),
        "C": ("先锋", "辅助"),
        "D": ("近卫", "特种"),
    }
    stages, expected = [], {}
    for letter, pair in roles.items():
        for level, suffix in ((1, "芯片"), (2, "芯片组")):
            code = f"PR-{letter}-{level}"
            stage_id = f"pro_{letter.lower()}_{level}"
            stages.append(mat.stage(code, 18 * level) | {"stageId": stage_id})
            expected[code] = {role + suffix for role in pair}
    (Path(a.maa_dir) / "resource/stages.json").write_text(json.dumps(stages), encoding="utf8")
    ids = {item_name(k): k for i in range(1, 9) for k in (f"32{i}1", f"32{i}2", f"32{i}3")}
    supply = {"names": list(ids), "item_ids": ids}
    choices = policy.catalog(a.autopilot.daily, a.maa_dir, supply)
    assert {c["stage"]: set(c["drops"]) for c in choices} == expected


def test_resource_ties_honor_candidate_order_and_need_identity_for_empty_drops(tmp_path):
    from core.automation import training_supply

    cfg = setup(tmp_path, op=tr.OP | {"level": 69}, goal=LEVEL, reserve=0)
    a = cfg.accounts[0]
    p = a.autopilot.daily
    stages = [
        CE,
        CE | {"code": "CE-1", "stageId": "wk_melee_1", "apCost": 10},
        mat.stage("CE-5", 30),
    ]
    (Path(a.maa_dir) / "resource/stages.json").write_text(json.dumps(stages), encoding="utf8")
    supply = training_supply.load(a, Path(cfg.data_dir))
    counts = RECORDS | {"高级作战记录": 15, "龙门币": 0}
    for candidates, selected in (([], "CE-6"), (["CE-1", "CE-6"], "CE-1")):
        p.material_stages = candidates
        options = policy.catalog(p, a.maa_dir, supply)
        assert len(options) == 2
        assert policy.analyze(p, options, counts, supply)["choice"]["stage"] == selected
