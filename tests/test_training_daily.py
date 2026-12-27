"""Training supply uses only temporary exports, virtual accounts and synthetic game pages."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_material_daily as mat
import test_rewards as reward
import test_rotation as rot
import test_sanity_daily as combat
from pydantic import ValidationError

from core.automation import daily_policy, depot, material_policy, training_supply
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from core.services import training
from core.services.overview import resolve_account_dir

CID = "char_140_whitew"
GOAL = {"operator": CID, "priority": 1, "elite": 1, "level": 70, "skill": 4, "mastery": [0, 0, 0]}
OP = {"id": CID, "name": "拉普兰德", "elite": 1, "level": 70, "skill_level": 3, "skills": [0, 0]}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def export(cfg, *, op=OP, delta=0, done=True):
    folder = resolve_account_dir(cfg.accounts[0], Path(cfg.data_dir))
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "done": done,
        "syncTime": (datetime.now(UTC) + timedelta(days=delta)).isoformat(),
        "own_opers": [op],
    }
    (folder / "latest_OperBoxData.json").write_text(json.dumps(payload), encoding="utf8")
    return folder


def save(cfg, goal=GOAL, *, reserve=1000, craft=True, approximate=False):
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    edit = training.Edit(
        account_id=a.id,
        revision=training.report(a, data)["revision"],
        targets=[goal],
        reserve=reserve,
        exp_reserve=0,
        craft=craft,
        estimate_unknown=approximate,
    )
    return training.report(a, data, edit, save=True)


def setup(tmp_path, *, op=OP, goal=GOAL, **options):
    cfg = mat.setup(
        tmp_path,
        stages=[mat.stage("1-7", 6, "30011")],
        material_goals=[],
        material_mode="training",
        **({"material_craft": True, "craft_lmd_limit": 400} | options),
    )
    cfg.safety.allow_spend_currency = True
    export(cfg, op=op)
    save(cfg, goal)
    return cfg


def home():
    return battle.frame("UID:" + live.UID, "理智", "任务", "仓库", "终端", ("基建", 950, 480))


def stock(rock=3, ore=3):
    return [
        mat.warehouse(),
        mat.warehouse(("固源岩×" + str(rock), 380, 344), ("源岩×" + str(ore), 550, 344), "已到底"),
        home(),
    ]


def page(*labels):
    f = battle.frame(*labels)
    f.image.paste(reward.IMAGES["Return"], (44, 20))
    return f


def base():
    return page("基建", ("加工站", 575, 410))


def listing():
    return page("加工站", ("养成材料", 199, 220), ("固源岩", 566, 410))


def bill(money=1100, rock=3, ore=3, price=100, qty=1, part="源岩"):
    return page(
        "加工站",
        ("固源岩", 880, 175),
        ("加工数量" + str(qty), 930, 388),
        ("龙门币" + str(money), 1100, 55),
        ("消耗" + str(price), 940, 533),
        ("持有" + str(rock), 931, 244),
        (part + str(ore) + "/3", 612, 452),
        ("开始加工", 1000, 650),
    )


def craft():
    return [
        base(),
        listing(),
        bill(),
        battle.frame("加工完成", ("固源岩×1", 642, 340)),
        bill(1000, 4, 0),
        listing(),
        base(),
        home(),
        *stock(4, 0),
    ]


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "batch"])
def test_farm_then_craft_and_verify_from_training_goal(tmp_path, device, mode, monkeypatch):
    cfg = setup(tmp_path)
    device.frames = [home(), *stock(3, 2), *mat.run(), *stock(), *stock(), *craft()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [r["step"] for r in plan["actions"]] == ["material_farm", "material_craft"]
        assert plan["executable_actions"] == 2, plan["actions"]
        assert plan["actions"][1]["spends_currency"] and plan["actions"][1]["uses_resources"]
        assert not device.taps
        if mode == "now":
            result = mat.execute(client, plan)
        elif mode == "daily":
            plan = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            result = combat.submit(client, plan)
        elif mode == "timed":
            timed = rot.preview(client, "timed")
            assert (
                live.run(client, timed, confirm_spend=True, confirm_rotation=True).status_code
                == 202
            )
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        else:
            result = batch.execute(client, batch.options(client), spend=True)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 1], result["results"]
        assert not result["pending"] and len(device.taps) == len(device.frames) - 1
        briefing = client.get("/api/accounts/fixture/briefing").json()["daily"]
        assert briefing["usage"]["craft_lmd"] == 100 and briefing["usage"]["crafted"] == 1
        assert briefing["usage"]["combat"]["spent"] == 6
        assert "备齐" in briefing["materials"]["reason"]
        assert not briefing["materials"]["next_craft"]
        assert rot.preview(client)["actions"][1]["blocked_code"] == "already_claimed"


def test_costs_across_elite_and_mastery_are_not_expanded_twice(tmp_path):
    cfg = setup(
        tmp_path,
        op=OP | {"skill_level": 7},
        goal=GOAL
        | {
            "elite": 2,
            "level": 1,
            "skill": 7,
            "mastery": [1, 2, 0],
        },
    )
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    assert [s["step"] for s in supply["orders"]] == [
        "精英化 2",
        "技能 1 · 专精 1",
        "技能 2 · 专精 1",
        "技能 2 · 专精 2",
    ]
    assert supply["lmd"] == 120000 and supply["reserve"] == 1000
    assert supply["orders"][0]["costs"]["近卫双芯片"] == 3
    assert supply["orders"][1]["costs"]["技巧概要·卷3"] == 5
    counts = dict.fromkeys(supply["names"], 60) | {"糖聚块": 3}
    result = training_supply.allocate(supply, [], counts)
    assert result["next_craft"]["name"] == "糖聚块"
    assert result["next_craft"]["floor"] == 121000
    assert result["training"]["jobs"][0]["count"] == 5
    assert result["training"]["fees"] == 1500


@pytest.mark.parametrize(
    "issue", ["stale", "future", "incomplete", "uncertain", "owner", "no_plan", "duplicate"]
)
def test_invalid_or_unconfirmed_training_cannot_spend(tmp_path, device, issue):
    cfg = setup(tmp_path)
    a = cfg.accounts[0]
    if issue == "uncertain":
        export(cfg, op=OP | {"skill_level": None})
        save(cfg, approximate=True)
    elif issue == "no_plan":
        save(cfg, goal=GOAL | {"skill": 3})
    elif issue == "owner":
        a.autopilot.expected_uid = "99999998"
    elif issue == "duplicate":
        f = export(cfg) / "latest_OperBoxData.json"
        f.write_text(json.dumps(json.loads(f.read_text()) | {"own_opers": [OP, OP]}))
    else:
        export(cfg, delta={"stale": -1, "future": 1}.get(issue, 0), done=issue != "incomplete")
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        data = client.get("/api/accounts/fixture/briefing").json()["daily"]
        assert data["usage"] is not None and not data["materials"]["choice"]
        assert not device.taps


@pytest.mark.parametrize(
    "issue", ["parts", "balance", "price", "amount", "other", "title", "popup", "short", "reserve"]
)
def test_no_submission_if_any_workshop_fact_mismatches(tmp_path, device, issue):
    cfg = setup(tmp_path, material_farm=False)
    args = {
        "parts": {"ore": 4},
        "price": {"price": 0},
        "amount": {"qty": 2},
        "other": {"part": "糖"},
        "short": {"rock": 2},
        "reserve": {"money": 1099},
    }
    page1 = bill(**args.get(issue, {}))
    if issue in ("title", "balance"):
        page1.lines[0 if issue == "title" else 3]["text"] = (
            "制造站" if issue == "title" else "龙门币1.1万"
        )
    if issue == "popup":
        page1.lines += battle.frame("确认购买").lines
    device.frames = [home(), *stock(), base(), listing(), page1]
    if issue == "reserve":
        device.frames.extend([listing(), base(), home()])
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"] and result["results"][0]["verified_count"] == 0
        assert (1000, 650) not in device.taps
        assert len(device.taps) == len(device.frames) - 1


@pytest.mark.parametrize(
    "issue", ["wrong_product", "wrong_lmd", "wrong_ore", "wrong_count", "wrong_uid", "lost"]
)
def test_inconclusive_craft_keeps_pending_and_prevents_replay(tmp_path, device, issue):
    cfg = setup(tmp_path, material_farm=False)
    device.frames = [home(), *stock(), *craft()]
    if issue == "wrong_product":
        device.frames[7] = battle.frame("加工完成", ("糖×1", 642, 340))
    elif issue == "lost":
        device.frames[7] = battle.frame("网络连接中断")
    elif issue == "wrong_uid":
        device.frames[11] = reward.home(uid="99999998")
    else:
        device.frames[8] = bill(
            999 if issue == "wrong_lmd" else 1000,
            5 if issue == "wrong_count" else 4,
            1 if issue == "wrong_ore" else 0,
        )
    with live.client_for(tmp_path, cfg) as client:
        state = mat.execute(client)
        assert state["state"] == "pending" and state["pending"][0]["target"] == "固源岩"
        assert not rot.preview(client)["executable_actions"]
        assert device.taps.count((1000, 650)) == 1
        assert not client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]["crafted"]


@pytest.mark.parametrize("issue", ["off", "zero", "global", "read_only", "estimate", "scan"])
def test_crafting_is_explicit_and_separately_authorized(tmp_path, device, issue):
    cfg = setup(
        tmp_path, material_farm=False, depot_scan=issue == "scan", material_craft=issue != "scan"
    )
    if issue == "off":
        save(cfg, craft=False)
    if issue == "zero":
        cfg.accounts[0].autopilot.daily.craft_lmd_limit = 0
    if issue == "global":
        cfg.safety.allow_spend_currency = False
    if issue == "read_only":
        cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        if issue == "scan":
            assert [a["step"] for a in plan["actions"]] == ["depot_scan"]
            device.frames = [home(), *stock()]
            assert rot.submit(client, plan)["state"] == "completed"
            assert len(device.taps) == 3
        else:
            if issue == "estimate":
                assert live.run(client, plan, confirm_rotation=True).status_code == 403
            else:
                assert not plan["executable_actions"]
            assert not device.taps


@pytest.mark.parametrize(
    "issue", ["revision", "box", "target", "parts", "floor", "stock", "replay", "balance", "amount"]
)
def test_ledger_rechecks_plan_inventory_quota_and_recipe(tmp_path, issue):
    cfg = setup(tmp_path, material_farm=False)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(data)
    day = game_date()
    supply = training_supply.load(a, data)
    choices = material_policy.catalog(a.autopilot.daily, a.maa_dir, supply)
    digest = depot.inputs(a, "material_craft", choices, supply)[0]
    counts = {"固源岩": 3, "源岩": 3}
    token = ledger.save_material_scan(a, day, digest, counts, choices)
    job = training_supply.allocate(supply, choices, counts)["next_craft"]
    facts = {
        **job,
        "before": 1100,
        "quantity": 1,
        "templates": digest,
        "game_day": day,
        "scan": token,
    }
    if issue == "revision":
        save(cfg, reserve=2000)
    if issue == "box":
        export(cfg, op=OP | {"skill_level": 4})
    if issue == "replay":
        claim = ledger.claim(a, "material_craft", "固源岩", facts)
        ledger.close(claim, "manual_not_applied", {"manual": True})
    facts.update(
        {
            "parts": {"parts": {"源岩": 2}},
            "stock": {"stock": {"源岩": 4}},
            "amount": {"quantity": True},
            "balance": {"before": 1099},
            "floor": {"floor": 0},
        }.get(issue, {})
    )
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, "material_craft", "糖" if issue == "target" else "固源岩", facts)
    assert not ledger.pending()


@pytest.mark.parametrize(
    "options",
    [
        {"material_craft": True},
        {"material_craft": True, "material_mode": "demand"},
        {"craft_limit": True},
        {"craft_limit": 0},
        {"craft_limit": 51},
        {"craft_lmd_limit": 20001},
        {"craft_lmd_limit": -1},
    ],
)
def test_invalid_limits_and_scope(options):
    with pytest.raises(ValidationError):
        DailyPolicy(**options)
    assert not DailyPolicy().material_craft and not DailyPolicy().uses_training()


def test_shares_ingredients_once_and_respects_priority(tmp_path):
    cfg = setup(tmp_path)
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    supply["orders"] = [
        {"priority": 1, "materials": {"固源岩": 3}},
        {"priority": 2, "materials": {"糖": 100, "固源岩": 1, "源岩": 3}},
    ]
    choices = [
        {"stage": "1-8", "drops": ["糖"], "cost": 6},
        {"stage": "1-7", "drops": ["源岩"], "cost": 6},
    ]
    result = training_supply.allocate(supply, choices, {"固源岩": 2, "源岩": 5, "糖": 0})
    assert result["choice"]["stage"] == "1-7" and not result["next_craft"]
    assert result["training"]["jobs"][0]["count"] == 2
    assert next(r for r in result["rows"] if r["name"] == "源岩")["gap"] == 4
    assert not training_supply.allocate(supply, choices, {"固源岩": 2, "糖": 0})["choice"]


def test_nested_recipe_orders_and_partial_stocks(tmp_path):
    cfg = setup(
        tmp_path,
        op=OP | {"elite": 2, "skill_level": 7},
        goal=GOAL
        | {
            "elite": 2,
            "skill": 7,
            "mastery": [1, 0, 0],
        },
    )
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    counts = {"提纯源岩": 2, "固源岩组": 3, "固源岩": 5, "研磨石": 4}
    plan = training_supply.allocate(supply, [], counts)
    assert [j["name"] for j in plan["training"]["jobs"]] == ["固源岩组", "提纯源岩"]
    assert plan["next_craft"]["name"] == "固源岩组"
    assert plan["training"]["fees"] == 500
    counts.update({"固源岩组": 4, "固源岩": 0})
    assert training_supply.allocate(supply, [], counts)["next_craft"]["name"] == "提纯源岩"


def test_claim_after_manual_confirmation_counts_toward_daily_budget(tmp_path):
    cfg = setup(tmp_path, material_farm=False, craft_limit=3, craft_lmd_limit=100)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    day = game_date()
    ledger = Ledger(data)
    supply = training_supply.load(a, data)
    choices = material_policy.catalog(a.autopilot.daily, a.maa_dir, supply)
    digest = depot.inputs(a, "material_craft", choices, supply)[0]
    counts = {"固源岩": 3, "源岩": 3}
    token = ledger.save_material_scan(a, day, digest, counts, choices)
    job = training_supply.allocate(supply, choices, counts)["next_craft"]
    facts = {
        **job,
        "before": 1100,
        "quantity": 1,
        "templates": digest,
        "game_day": day,
        "scan": token,
    }
    claim = ledger.claim(a, "material_craft", "固源岩", facts)
    ledger.close(claim, "manual_applied", {"manual": True})
    usage = ledger.daily_usage(a, day)
    assert (usage["crafted"], usage["craft_lmd"], usage["manual"]) == (1, 100, 1)
    assert not daily_policy.targets(a.autopilot.daily, "material_craft", usage)
    facts["scan"] = ledger.save_material_scan(a, day, digest, counts, choices)
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, "material_craft", "固源岩", facts)


def test_split_workshop_fields_and_two_verified_units(tmp_path, device):
    cfg = setup(tmp_path, material_farm=False, craft_limit=2)
    detail = bill(1200, 2, 6)
    detail.lines[2]["text"] = "加工数量"
    detail.lines[6]["text"] = "6/3"
    detail.lines[7]["text"] = "确认加工"
    detail.lines += battle.frame(("1", 1000, 388), ("源岩", 612, 394)).lines
    device.frames = [
        home(),
        *stock(2, 6),
        base(),
        listing(),
        detail,
        battle.frame("加工完成", ("固源岩×1", 642, 340)),
        bill(),
        listing(),
        base(),
        home(),
        *stock(),
        *craft(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert device.taps.count((1000, 650)) == 2
        assert not rot.preview(client)["executable_actions"]


def test_revision_change_between_preview_and_run_blocks_before_device(tmp_path, device):
    cfg = setup(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        save(cfg, reserve=9999)
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        assert not device.taps


def test_unfinished_farming_resumes_with_new_stock_and_craft_budget(tmp_path, device):
    cfg = setup(tmp_path, craft_limit=2)
    device.frames = [home(), *stock(3, 2), *mat.run(), battle.frame("未知页面")]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "partial" and result["checkpoint"] and not result["pending"]
    device.taps.clear()
    device.frames = [home(), *stock(), *stock(), *craft()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "resume")
        assert [row["step"] for row in plan["actions"]] == ["material_farm", "material_craft"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert [row["verified_count"] for row in result["results"]] == [0, 1]
        assert not result["checkpoint"] and not result["pending"]


def test_completed_goal_does_not_block_unrelated_tasks(tmp_path, device):
    cfg = setup(tmp_path)
    cfg.accounts[0].autopilot.reward_claims = ["daily"]
    export(cfg, op=OP | {"skill_level": 4})
    with live.client_for(tmp_path, cfg) as client:
        actions = rot.preview(client)["actions"]
        assert all(a.get("blocked_code") == "already_claimed" for a in actions[:2])
        assert actions[-1]["step"] == "claim_daily" and not actions[-1].get("blocked_reason")
        assert not device.taps


def test_only_craft_uses_local_ingredients_even_when_finished_product_can_drop(tmp_path):
    cfg = setup(tmp_path, material_farm=False)
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    options = [{"stage": "1-7", "cost": 6, "drops": ["固源岩"]}]
    state = training_supply.allocate(supply, options, {"固源岩": 3, "源岩": 3})
    assert state["next_craft"]["name"] == "固源岩" and not state["choice"]
    assert not training_supply.recipe("近卫双芯片") and not training_supply.recipe("技巧概要·卷3")
