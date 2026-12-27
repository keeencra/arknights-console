"""Synthetic Chinese OCR lines, fake taps and per-test role-bound plans. No live services."""

from datetime import datetime
from pathlib import Path

import pytest
import test_battles as battle
import test_cert_rotation as cert
import test_continuity as batch
import test_live_autopilot as live
import test_material_daily as mat
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import cert_policy, operator_policy
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import AutopilotAccountPolicy, DailyPolicy
from core.planners.monthly_card import game_date
from core.planners.training import item_name

NAME = tr.OP["name"]
ALL = ["level", "elite", "skill", "mastery"]
MAX = tr.GOAL | {"elite": 2, "level": 1, "skill": 7, "mastery": [1, 0, 0]}
MASTER = tr.OP | {"elite": 2, "level": 1, "skill_level": 7}
COST = {
    "level": {"4001": 11027, "2001": 0, "2002": 0, "2003": 0, "2004": 5},
    "elite": {"3223": 3, "30064": 6, "30043": 10, "4001": 120000},
    "skill": {"3302": 6, "30012": 4},
    "mastery": {"3303": 5, "30014": 3, "30093": 4},
    "finish": {},
}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def setup(tmp_path, *, op=tr.OP, goal=tr.GOAL, actions=ALL, **opts):
    return tr.setup(
        tmp_path,
        op=op,
        goal=goal,
        material_craft=False,
        material_farm=False,
        operator_training=True,
        training_actions=actions,
        **({"training_limit": 8, "training_lmd_limit": 200000} | opts),
    )


def home():
    return battle.frame(
        "UID:" + live.UID, "理智", "任务", "仓库", "终端", ("干员", 1020, 390), ("基建", 940, 500)
    )


def money(kind, result=False):
    items = []
    for i, (key, cost) in enumerate(COST[kind].items()):
        stock = 250000 if key == "4001" else 15
        token = str(stock - cost) if result else f"{stock}/{cost}"
        items.append((item_name(key) + token, 522, 192 + i * 55))
    return items


def path(kind="skill"):
    roster = tr.page("干员列表", (NAME, 402, 377))
    if kind == "level":
        before = [NAME, "精英阶段1", "当前等级69"]
        after = [NAME, "精英阶段1", "当前等级70", "当前经验0", "升级成功"]
        labels = ["当前经验0", "目标等级70", "目标经验0"]
        entry, button = "升级", "确认升级"
    elif kind == "elite":
        before = [NAME, "精英阶段1", "当前等级70"]
        after = [NAME, "精英阶段2", "当前等级1", "精英化成功"]
        labels = ["目标精英阶段2"]
        entry, button = "精英化", "确认精英化"
    else:
        before = [NAME, "精英阶段1", "当前等级70", "技能等级3"]
        after = [NAME, "精英阶段1", "当前等级70", "技能等级4", "技能升级成功"]
        labels = ["目标技能等级4"]
        entry, button = "技能升级", "确认技能升级"
    return [
        roster,
        tr.page(*before, "信赖", "潜能", (entry, 924, 373)),
        tr.page(*before, *labels, *money(kind), (button, 1000, 624)),
        tr.page(*after, *money(kind, True)),
        home(),
    ]


def room(kind="mastery"):
    base = tr.page("控制中枢", ("训练室", 646, 330))
    identity = [NAME, "精英阶段2", "当前等级1", "技能等级7", "技能序号1"]
    current = [*identity, "专精等级0", "目标专精1"]
    if kind == "waiting":
        return [base, tr.page("训练室", *current, "专精训练中", "01:45:00"), home()]
    if kind == "finish":
        return [
            base,
            tr.page("训练室", *current, "训练完成", ("完成训练", 1000, 624)),
            tr.page(*identity, "专精等级1", "专精成功"),
            home(),
        ]
    return [
        base,
        tr.page("训练室", ("训练位空闲", 450, 338)),
        tr.page("选择受训干员", (NAME, 425, 399)),
        tr.page("选择专精技能", NAME, ("技能1", 775, 300)),
        tr.page(*current, *money(kind), ("开始训练", 1000, 624)),
        tr.page(*current, "专精训练中", "08:00:00", *money(kind, True)),
        home(),
    ]


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "batch"])
def test_skill_execution(tmp_path, device, mode, monkeypatch):
    cfg = setup(tmp_path, actions=["skill"])
    cfg.safety.allow_spend_currency = False
    device.frames = [home(), *path()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        row = plan["actions"][0]
        assert (
            row["step"] == "operator_training"
            and row["uses_resources"]
            and not row["spends_currency"]
        )
        assert (
            NAME in str(row["targets"]) and "固源岩 × 4" in str(row["targets"]) and not device.taps
        )
        if mode == "daily":
            result = combat.submit(
                client, client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            )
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
        elif mode == "batch":
            result = batch.execute(client, batch.options(client), spend=True)
        else:
            assert live.run(client, plan, confirm_rotation=True).status_code == 403
            result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1 and len(device.taps) == 5
        assert not rot.preview(client)["executable_actions"]
        assert (
            client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]["training_steps"]
            == 1
        )


def test_level_elite_start_wait_finish_without_double_spend(tmp_path, device):
    cfg = setup(tmp_path, op=tr.OP | {"level": 69, "skill_level": 7}, goal=MAX)
    device.frames = [home(), *path("level"), *path("elite"), *room()]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 3
        assert device.taps.count((1000, 624)) == 3
        assert "完成专精" in str(rot.preview(client)["actions"][0]["targets"])
    for kind in ("waiting", "finish"):
        device.frames = [home(), *room(kind)]
        device.taps.clear()
        with live.client_for(tmp_path, cfg) as client:
            result = mat.execute(client)
            assert result["state"] == "completed", result["results"]
            assert device.taps.count((1000, 624)) == int(kind == "finish")
            usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
            assert usage["training_lmd"] == 131027 and usage["training_steps"] == 3 + int(
                kind == "finish"
            )
            assert rot.preview(client)["executable_actions"] == int(kind == "waiting")


@pytest.mark.parametrize(
    "issue", ["fee", "stock", "exp", "target", "level", "name", "extra", "amount", "limit"]
)
def test_no_charge_on_unsafe_level_previews(tmp_path, device, issue):
    cfg = setup(
        tmp_path, op=tr.OP | {"level": 69}, training_lmd_limit=11026 if issue == "limit" else 12000
    )
    device.frames = [home(), *path("level")]
    page = device.frames[3]
    changes = {
        "fee": (6, "龙门币250000/11030"),
        "stock": (6, "龙门币12026/11027"),
        "exp": (5, "目标经验1"),
        "target": (4, "目标等级71"),
        "level": (2, "当前等级68"),
        "name": (0, "其他干员"),
        "amount": (10, "高级作战记录15/6"),
    }
    if issue in changes:
        i, text = changes[issue]
        page.lines[i]["text"] = text
    if issue == "extra":
        page.lines += battle.frame("购买至纯源石").lines
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"] and not result["results"][0]["verified_count"]
        assert (1000, 624) not in device.taps


@pytest.mark.parametrize("kind", ["level", "elite", "skill", "mastery"])
def test_uncertain_upgrade_not_retried(tmp_path, device, kind):
    op = {"level": tr.OP | {"level": 69}, "mastery": MASTER}.get(kind, tr.OP)
    cfg = setup(tmp_path, op=op, goal=MAX if kind in ("mastery", "elite") else tr.GOAL)
    device.frames = [home(), *(room() if kind == "mastery" else path(kind))]
    device.frames[-2] = battle.frame("网络连接中断")
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "pending", result["results"]
        assert not rot.preview(client)["executable_actions"]
        assert device.taps.count((1000, 624)) == 1


def test_step_not_authorized_cannot_promote_or_start_mastery(tmp_path, device):
    cfg = setup(tmp_path, op=tr.OP | {"level": 69}, goal=MAX, actions=["mastery", "elite"])
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"] and not device.taps


def test_defaults_and_action_ranges():
    p = DailyPolicy()
    assert not p.operator_training and not p.training_actions and p.training_lmd_limit == 0
    for bad in (
        {"operator_training": True},
        {"training_actions": ["level", "level"]},
        {"training_actions": ["auto"]},
        {"training_priority": 0},
        {"training_limit": 21},
        {"training_lmd_limit": True},
    ):
        with pytest.raises(ValidationError):
            DailyPolicy(**bad)
    p = AutopilotAccountPolicy()
    assert (p.green_cert_quantity, p.green_cert_count_limit, p.green_cert_max_tier) == (
        "stock",
        0,
        3,
    )
    for bad in (
        {"green_cert_quantity": "infinite"},
        {"green_cert_max_tier": 4},
        {"green_cert_count_limit": True},
        {"green_cert_count_limit": 101},
    ):
        with pytest.raises(ValidationError):
            AutopilotAccountPolicy(**bad)


def test_authorization_priority_and_stale_plan(tmp_path, device):
    cfg = setup(tmp_path, goal=tr.GOAL | {"priority": 2}, training_priority=1)
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        tr.save(cfg)
        plan = rot.preview(client)
        assert plan["executable_actions"]
        tr.save(cfg, reserve=10000)
        assert live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 409
        assert not device.taps


def test_limit_and_plus_selects_exact_level(tmp_path, device):
    cfg = setup(
        tmp_path,
        op=tr.OP | {"level": 69, "skill_level": None},
        actions=["level"],
        goal=MAX,
        training_limit=1,
    )
    before = tr.page(NAME, "精英阶段1", "当前等级69", "目标等级69", ("+", 720, 456))
    device.frames = [home(), *path("level")]
    device.frames.insert(3, before)
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert device.taps.count((720, 456)) == device.taps.count((1000, 624)) == 1
        assert not rot.preview(client)["executable_actions"]


def test_shared_quota_cannot_promote_after_level(tmp_path, device):
    cfg = setup(tmp_path, op=tr.OP | {"level": 69}, goal=MAX, training_limit=1)
    device.frames = [home(), *path("level")]
    with live.client_for(tmp_path, cfg) as client:
        assert mat.execute(client)["state"] == "completed"
        assert not rot.preview(client)["executable_actions"]
    assert (
        operator_policy.prepare(cfg.accounts[0], Path(cfg.data_dir))["jobs"][0]["kind"] == "elite"
    )


@pytest.mark.parametrize("issue", ["skill", "inventory", "uid", "multiple_names"])
def test_uncertain_or_ambiguous_skill_step(tmp_path, device, issue):
    cfg = setup(tmp_path, actions=["skill"])
    device.frames = [home(), *path()]
    if issue == "uid":
        device.frames[-1] = tr.reward.home(uid="99999998")
    if issue == "skill":
        device.frames[-2].lines[3]["text"] = "技能等级5"
    if issue == "inventory":
        device.frames[-2].lines[5]["text"] = "技巧概要·卷214"
    if issue == "multiple_names":
        device.frames[3].lines.extend(battle.frame("能天使").lines)
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert bool(result["pending"]) == (issue != "multiple_names"), result["results"]
        assert device.taps.count((1000, 624)) == int(issue != "multiple_names")


def test_occupied_room_is_not_reassigned(tmp_path, device):
    cfg = setup(tmp_path, op=MASTER, goal=MAX, actions=["mastery"])
    device.frames = [
        home(),
        room()[0],
        tr.page("训练室", "训练中", "其他干员", ("训练位空闲", 450, 338)),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed" and "未替换" in result["results"][0]["message"]
        assert (450, 338) not in device.taps
        assert rot.preview(client)["executable_actions"] == 1


@pytest.mark.parametrize(
    "issue", ["forged_job", "price", "stale", "reset", "identity", "quantity", "insufficient"]
)
def test_ledger_recomputes_exact_next_step(tmp_path, device, issue):
    cfg = setup(tmp_path)
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    state = operator_policy.prepare(account, data)
    job = state["jobs"][0]
    target = operator_policy.title(job)
    f = {
        "job": dict(job),
        "templates": state["digest"],
        "title": target,
        "quantity": 1,
        "paid": dict(job["costs"]),
        "stock": {"3302": 10, "30012": 10},
        "cost": 0,
        "game_day": game_date(),
    }
    assert operator_policy.check_bill(state, target, f)
    if issue == "forged_job":
        f["job"]["to"] = 5
    elif issue == "price":
        f["paid"]["3302"] = 1
    elif issue == "stale":
        tr.save(cfg, reserve=9999)
    elif issue == "reset":
        f["game_day"] = "1999-12-31"
    elif issue == "identity":
        f["job"]["operator"] = "char_999_empty"
    elif issue == "quantity":
        f["quantity"] = True
    else:
        f["stock"]["3302"] = 5
    ledger = Ledger(data)
    with pytest.raises(SafetyViolationError):
        ledger.claim(account, operator_policy.STEP, target, f)
    assert not ledger.pending()


@pytest.mark.parametrize("limit", ["tier", "count"])
def test_green_limit_stops_before_next_page_and_survives_restart(tmp_path, device, limit):
    cfg = cert.config(tmp_path)
    p = cfg.accounts[0].autopilot
    p.green_cert_mode = "custom"
    p.green_cert_items.append("tier2_headhunt")
    if limit == "tier":
        p.green_cert_max_tier = 1
    else:
        p.green_cert_count_limit = 1
    device.frames = cert.green_pages(before=220, after=160)
    device.frames[4].lines.extend(cert.shop.frame(("进入下一层", 890, 920)).lines)
    with live.client_for(tmp_path, cfg) as client:
        targets = rot.preview(client)["actions"][0]["targets"]
        assert ("tier2_headhunt" in targets) == (limit == "count")
        assert cert.submit(client)["state"] == "completed"
        assert (890, 920) not in device.taps
    with live.client_for(tmp_path, cfg) as client:
        assert cert.progress(client)["green_spent"] == 60
        assert not rot.preview(client)["executable_actions"]
    with pytest.raises(SafetyViolationError):
        Ledger(Path(cfg.data_dir)).claim(
            cfg.accounts[0], "cert_redeem", "寻访凭证", cert.facts(tier=2)
        )


def test_only_single_pack_even_with_sufficient_balance(tmp_path, device):
    cfg = cert.config(tmp_path)
    p = cfg.accounts[0].autopilot
    p.green_cert_quantity = "single"
    device.frames = cert.green_pages(before=220, after=160)
    device.frames[2].lines.extend(cert.shop.frame(("剩余:2", 750, 478)).lines)
    device.frames[3].lines.extend(cert.shop.frame(("最多", 1590, 644)).lines)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert "每种只换一份" in str(plan["actions"][0]["targets"])
        assert cert.submit(client, plan)["state"] == "completed"
        assert (1590, 644) not in device.taps and cert.progress(client)["green_spent"] == 60


def test_single_rule_enforced_in_transaction_and_tier_scope(tmp_path):
    cfg = cert.config(tmp_path)
    p = cfg.accounts[0].autopilot
    p.green_cert_mode = "all"
    p.green_cert_max_tier = 2
    p.green_cert_items += ["tier1_furniture", "tier2_recruit", "tier3_orundum"]
    assert cert_policy.allowed_green(p, "家具零件", 1)
    assert cert_policy.allowed_green(p, "招聘许可", 2)
    assert not cert_policy.allowed_green(p, "合成玉", 3)
    f = cert.facts(before=220, cost=120) | {"quantity": 2, "unit_price": 60}
    month = cert_policy.usage(None, "", f["cert_period"])
    cert_policy.authorize(p, month, "寻访凭证", f)
    p.green_cert_quantity = "single"
    with pytest.raises(SafetyViolationError):
        cert_policy.authorize(p, month, "寻访凭证", f)


@pytest.mark.parametrize("mode", ["now", "batch"])
def test_farm_and_craft_then_consume_materials_once(tmp_path, device, mode):
    cfg = tr.setup(tmp_path, operator_training=True, training_actions=["skill"])
    craft = tr.craft()
    craft[-1] = home()
    skill = path()
    skill[2].lines[6]["text"] = "固源岩4/4"
    skill[3].lines[6]["text"] = "固源岩0"
    device.frames = [
        tr.home(),
        *tr.stock(3, 2),
        *mat.run(),
        *tr.stock(),
        *tr.stock(),
        *craft,
        *skill,
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [r["step"] for r in plan["actions"]] == [
            "material_farm",
            "material_craft",
            "operator_training",
        ]
        assert plan["executable_actions"] == 3
        result = (
            mat.execute(client, plan)
            if mode == "now"
            else batch.execute(client, batch.options(client), spend=True)
        )
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 1, 1]
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert usage["training_steps"] == 1 and usage["crafted"] == 1
        assert usage["combat"]["spent"] == 6 and usage["craft_lmd"] == 100
        assert not rot.preview(client)["executable_actions"]
