"""Full resource-to-training transitions on synthetic screens and isolated receipts."""

from datetime import datetime
from pathlib import Path

import pytest
import test_continuity as batch
import test_growth_daily as budget
import test_growth_resources_daily as resources
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import growth_training
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.training import catalog, item_name

AUTO = {"growth_auto_train": True, "operator_training": True, "training_actions": ["skill"]}
MOD = {"module_training": True, "module_actions": ["unlock", "upgrade"], "module_lmd_limit": 150000}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def warehouse(stock):
    return [mat.warehouse(), resources.tab(stock), op.home()]


def skill_stock(n=15):
    return warehouse({"技巧概要·卷2": n, "固源岩": 15})


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "batch"])
def test_farm_books_then_level_skill_and_stop(tmp_path, device, mode, monkeypatch):
    cfg = resources.setup(tmp_path, op=tr.OP, goal=tr.GOAL, reserve=0, **AUTO)
    cfg.rotation.times.insert(0, "03:59")
    device.frames = [
        op.home(), *skill_stock(5), *resources.navigate(resources.CA, "空中威胁", 70),
        *skill_stock(), *skill_stock(), *op.path(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [a["step"] for a in plan["actions"]] == ["material_farm", "growth_auto_train"]
        assert plan["executable_actions"] == 2 and not device.taps, plan["actions"]
        if mode == "daily":
            result = combat.submit(client, client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"])
        elif mode == "batch":
            result = batch.execute(client, batch.options(client), spend=True)
        elif mode == "timed":
            timed = rot.preview(client, "timed")
            assert live.run(client, timed, confirm_spend=True, confirm_rotation=True).status_code == 202
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        else:
            assert live.run(client, plan, confirm_rotation=True).status_code == 403
            result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert [a["verified_count"] for a in result["results"]] == [1, 1], result["results"]
        assert not result["pending"] and device.taps.count((1000, 624)) == 1
        assert not rot.preview(client)["executable_actions"]
        info = client.get("/api/accounts/fixture/briefing").json()
        assert info["daily"]["usage"]["training_steps"] == 1
        assert info["daily"]["usage"]["combat"]["spent"] == 30


def mixed(tmp_path, *, priority=1, first="training", **opts):
    policy = AUTO | MOD | {"material_farm": False, "growth_first": first} | opts
    cfg = resources.setup(
        tmp_path, op=tr.OP | {"elite": 2, "level": 60, "modules": {mod.MID: 0}},
        goal=tr.GOAL | {"elite": 2, "level": 60, "priority": priority}, reserve=2000, **policy,
    )
    cfg.safety.allow_spend_currency = True
    mod.save(cfg, [mod.GOAL])
    return cfg


def mixed_stock(*, money=260000, books=15, blocks=100):
    return warehouse({
        "龙门币": money, "技巧概要·卷2": books, "固源岩": 15,
        "糖聚块": 100, item_name("mod_unlock_token"): blocks,
    })


def skill_at_60():
    frames = op.path()
    for page in frames:
        for line in page.lines:
            line["text"] = {"精英阶段1": "精英阶段2", "当前等级70": "当前等级60"}.get(line["text"], line["text"])
    return frames


@pytest.mark.parametrize("first,priority,module_first", [
    ("training", 1, False), ("modules", 1, True), ("training", 2, True),
])
def test_priority_interleaves_paid_receipts(tmp_path, device, first, priority, module_first):
    cfg = mixed(tmp_path, priority=priority, first=first)
    first_job, second_job = (mod.advance(), skill_at_60()) if module_first else (skill_at_60(), mod.advance())
    device.frames = [
        op.home(), *mixed_stock(), *first_job,
        *mixed_stock(money=220000 if module_first else 260000), *second_job,
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert len(plan["actions"]) == plan["executable_actions"] == 1, plan["actions"]
        assert plan["actions"][0]["spends_currency"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2, result["results"]
        assert (device.taps.index((1030, 612)) < device.taps.index((1000, 624))) == module_first
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert (usage["module_steps"], usage["module_lmd"], usage["training_steps"]) == (1, 40000, 1)
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize("first,stock", [
    ("modules", {"money": 49999}), ("modules", {"blocks": 1}), ("training", {"books": 5}),
])
def test_shortage_cannot_charge_or_skip_to_lower_priority(tmp_path, device, first, stock):
    cfg = mixed(tmp_path, first=first)
    device.frames = [op.home(), *mixed_stock(**stock)]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert not result["pending"] and "还缺" in result["results"][0]["message"]
        assert len(device.taps) == 3 and not result["results"][0]["verified_count"]


def test_confirm_page_must_match_scan_and_either_revision_can_revoke(tmp_path, device):
    cfg = mixed(tmp_path)
    device.frames = [op.home(), *mixed_stock(books=14), *skill_at_60()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        mod.save(cfg, [mod.GOAL], reserve=17000)
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        result = mat.execute(client)
        assert "不一致" in result["results"][0]["message"], result["results"]
        assert not result["pending"] and (1000, 624) not in device.taps


def test_claim_cannot_bypass_merged_queue_with_a_valid_single_plan(tmp_path):
    from core.automation import operator_policy
    from core.planners.monthly_card import game_date

    cfg = mixed(tmp_path, first="modules")
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    state = operator_policy.prepare(a, data)
    job = state["jobs"][0]
    target = operator_policy.title(job)
    facts = {
        "game_day": game_date(), "title": target, "quantity": 1, "job": job,
        "cost": 0, "paid": job["costs"], "stock": job["costs"], "templates": state["digest"],
    }
    ledger = Ledger(data)
    assert operator_policy.check_bill(state, target, facts)
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, operator_policy.STEP, target, facts)
    facts["growth"] = {"digest": growth_training.prepare(a, data)["digest"]}
    with pytest.raises(SafetyViolationError, match="优先级"):
        ledger.claim(a, operator_policy.STEP, target, facts)
    assert not ledger.pending()


@pytest.mark.parametrize("locked", [True, False])
def test_lower_mastery_cannot_spend_sugar_reserved_for_an_earlier_module(tmp_path, locked):
    level = 1 if locked else 60
    cfg = budget.setup(
        tmp_path, mastery=budget.MASTERY | {"priority": 2, "level": level}, module=mod.GOAL,
        growth_resources=True, growth_auto_train=True, operator_training=True, training_actions=["mastery"],
        **(MOD if locked else {}),
    )
    tr.export(cfg, op=budget.OPER | {"level": level})
    plan = growth_training.prepare(cfg.accounts[0], Path(cfg.data_dir))
    step, job = plan["queue"][0]
    assert step == growth_training.OP and job["priority"] == 2
    stock = {item_name(key): n for key, n in job["costs"].items()}
    assert "还缺糖聚块 × 3" in growth_training.shortage(job, plan["supply"], stock)
    stock["糖聚块"] += 3
    assert not growth_training.shortage(job, plan["supply"], stock)


def test_inexact_post_payment_evidence_freezes_the_combined_queue(tmp_path, device):
    cfg = mixed(tmp_path)
    pages = skill_at_60()
    for line in pages[-2].lines:
        if line["text"].startswith("固源岩"):
            line["text"] = "固源岩10"
    device.frames = [op.home(), *mixed_stock(), *pages]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["pending"] and device.taps.count((1000, 624)) == 1
        assert (1030, 612) not in device.taps
        assert not rot.preview(client)["executable_actions"]


def test_conditional_module_is_disclosed_then_unlocks_after_verified_level(tmp_path, device):
    cfg = mixed(tmp_path, training_actions=["level"], training_lmd_limit=100000)
    tr.export(cfg, op=budget.OPER | {"level": 49})
    tr.save(cfg, tr.GOAL | {"elite": 2, "level": 50}, craft=False)
    mod.save(cfg, [mod.GOAL | {"priority": 2}])
    db = catalog()
    experience = db["experience"][2][48]
    count = (experience + 1999) // 2000
    extra = count * 2000 - experience
    charge = db["lmd"][2][48] + db["lmd"][2][49] * extra // db["experience"][2][49]
    start = {"4001": 260000 + charge, "2001": 0, "2002": 0, "2003": 0, "2004": count}
    end = {**start, "2004": 0, "4001": 260000}
    before = [op.NAME, "精英阶段2", "当前等级49"]
    pages = [
        tr.page("干员列表", (op.NAME, 402, 377)),
        tr.page(*before, "信赖", "潜能", ("升级", 924, 373)),
        tr.page(*before, "当前经验0", "目标等级50", f"目标经验{extra}", ("确认升级", 1000, 624),
                *[(f"{item_name(k)}{v}/{v - end[k]}", 522, 192 + i * 55)
                  for i, (k, v) in enumerate(start.items())]),
        tr.page(op.NAME, "精英阶段2", "当前等级50", f"当前经验{extra}", "升级成功",
                *[(f"{item_name(k)}{v}", 522, 192 + i * 55) for i, (k, v) in enumerate(end.items())]),
        op.home(),
    ]
    unlock = mod.advance()
    for page in unlock:
        for line in page.lines:
            if line["text"] == "当前等级60":
                line["text"] = "当前等级50"
    device.frames = [
        op.home(), *warehouse({item_name(k): n for k, n in start.items()}), *pages,
        *mixed_stock(), *unlock,
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        text = " ".join(plan["actions"][0]["targets"])
        assert "升至精二" in text and "解锁至 1 级" in text and "跳过" not in text
        result = mat.execute(client, plan)
        assert result["results"][0]["verified_count"] == 2, result["results"]
        assert not rot.preview(client)["executable_actions"]
        # A later level target uses the actual carried-over XP from the paid step.
        tr.save(cfg, tr.GOAL | {"elite": 2, "level": 51}, craft=False)
        state = growth_training.prepare(cfg.accounts[0], Path(cfg.data_dir))
        job = state["queue"][0][1]
        assert job["costs"]["exp"] == db["experience"][2][49] - extra
        assert job["costs"] == state["supply"]["orders"][0]["item_costs"]


@pytest.mark.parametrize("options", [
    {"growth_resources": True},
    {"material_mode": "growth", "growth_auto_train": True, "growth_resources": True},
    {"material_mode": "growth", **AUTO},
    {"material_mode": "growth", "material_stages": ["CE-6"]},
    {"material_mode": "growth", "growth_resources": True, "material_stages": ["PR-A-3"]},
    {"material_mode": "growth", "growth_resources": 1},
])
def test_new_authorizations_are_explicit(options):
    with pytest.raises(ValidationError):
        DailyPolicy(**options)
