"""In-process client, synthetic CN game screens and private per-test plans."""

from datetime import datetime
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_material_daily as mat
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import module_policy as policy
from core.automation import training_supply
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from core.planners.training import item_name
from core.services import modules

MID = "uniequip_002_whitew"
SPEC = modules.catalog()[MID]
CODE = SPEC["code"]
NAME = op.NAME
ROUTE = {"module": MID, "mission": 1, "stage": "1-7"}
GOAL = {"module": MID, "priority": 1, "level": 1}
FULL = ["mission", "unlock", "upgrade"]


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def save(cfg, goals, confirmed=None, reserve=10000):
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    edit = modules.Edit(
        account_id=a.id,
        revision=modules.module_report(a, data)["revision"],
        targets=goals,
        reserve=reserve,
        confirmed=confirmed or {},
    )
    return modules.module_report(a, data, edit, save=True)


def setup(
    tmp_path, *, current=0, level=1, goals=None, confirmed=None, actions=("unlock", "upgrade"), **kw
):
    cfg = mat.setup(
        tmp_path,
        stages=[mat.stage("1-7", 6, "30024")],
        **(
            {
                "material_farm": False,
                "material_mode": "modules",
                "material_goals": [],
                "module_training": True,
                "module_actions": list(actions),
                "module_routes": [ROUTE] if "mission" in actions else [],
                "module_limit": 3,
                "module_lmd_limit": 160000,
                "module_block_reserve": 2,
            }
            | kw
        ),
    )
    cfg.safety.allow_spend_currency = True
    tr.export(
        cfg, op=op.MASTER | {"level": 60, "modules": {MID: current} if current is not None else {}}
    )
    save(cfg, goals or [GOAL | {"level": level}], confirmed)
    return cfg


def read(n=0, progress="已完成", trust=120):
    return [
        NAME,
        "精英阶段2",
        "当前等级60",
        CODE,
        "模组等级" + str(n),
        f"信赖{trust}%",
        "任务1:" + progress,
        "任务2:已完成",
    ]


def inspect(n=0, progress="已完成", trust=120):
    return [
        tr.page("干员列表", (NAME, 410, 299)),
        tr.page(NAME, "精英阶段2", "当前等级60", "信赖", "潜能", ("模组", 1050, 415)),
        tr.page(NAME, "模组列表", (CODE, 603, 372)),
        tr.page(
            "模组详情", *read(n, progress, trust), ("解锁模组" if not n else "升级模组", 990, 604)
        ),
    ]


def amounts(n, result=False):
    cost = SPEC["costs"][n]
    values = []
    for i, (key, count) in enumerate(cost.items()):
        before = (260000 if key == "4001" else 100) - sum(c.get(key, 0) for c in SPEC["costs"][:n])
        values.append(
            (
                item_name(key) + (str(before - count) if result else f"{before}/{count}"),
                550,
                221 + i * 51,
            )
        )
    return values


def advance(n=0):
    return [
        *inspect(n),
        tr.page(
            *read(n),
            "目标模组等级" + str(n + 1),
            *amounts(n),
            ("确认解锁" if n == 0 else "确认升级", 1030, 612),
        ),
        tr.page(*read(n + 1), *amounts(n, True), "模组解锁成功" if n == 0 else "模组升级成功"),
        op.home(),
    ]


def replay(before="0/1", after="已完成", name=NAME):
    return [
        *inspect(0, before),
        op.home(),
        combat.recent(35),
        combat.detail(35),
        battle.squad("1-7", (name, 435, 211)),
        battle.settled("1-7"),
        combat.detail(29),
        combat.menu(),
        op.home(),
        *inspect(0, after),
        op.home(),
    ]


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "batch"])
def test_unlock_and_upgrade_daily(tmp_path, device, mode, monkeypatch):
    cfg = setup(tmp_path, level=3)
    device.frames = [op.home(), *advance(), *advance(1), *advance(2)]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        row = plan["actions"][0]
        assert row["step"] == "module_training" and row["uses_resources"] and row["spends_currency"]
        assert (
            "模组数据块" in str(row["targets"]) and CODE in str(row["targets"]) and not device.taps
        )
        if mode == "daily":
            result = combat.submit(
                client, client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            )
        elif mode == "batch":
            result = batch.execute(client, batch.options(client), spend=True)
        elif mode == "timed":
            timed = rot.preview(client, "timed")
            assert (
                live.run(client, timed, confirm_rotation=True, confirm_spend=True).status_code
                == 202
            )
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        else:
            assert live.run(client, plan, confirm_rotation=True).status_code == 403
            result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert device.taps.count((1030, 612)) == 3 and result["results"][0]["verified_count"] == 3
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert (u["module_lmd"], u["module_steps"], u["module_blocks"]) == (150000, 3, 6)
        assert not rot.preview(client)["executable_actions"]


def test_proxy_receipt_then_unlock(tmp_path, device):
    cfg = setup(tmp_path, actions=FULL)
    device.frames = [op.home(), *replay(), *advance()]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert device.taps.count((1100, 515)) == device.taps.count((1030, 612)) == 1
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert u["module_runs"] == 1 and u["combat"]["spent"] == 6 and u["module_lmd"] == 40000


def test_missions_only_partial_progress_to_completion(tmp_path, device):
    cfg = setup(tmp_path, actions=["mission"], module_mission_runs=4)
    cfg.safety.allow_spend_currency = False
    device.frames = [op.home(), *replay("0/2", "1/2"), *replay("1/2", "2/2")]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert device.taps.count((1100, 515)) == 2 and (1030, 612) not in device.taps
        assert not rot.preview(client)["executable_actions"]


def test_module_materials_then_unlock(tmp_path, device):
    cfg = setup(tmp_path, material_farm=True, module_expand=False)
    name = item_name("30024")

    def stock(n):
        return [
            mat.warehouse(),
            mat.warehouse((name + "×" + str(n), 415, 333), "已到底"),
            op.home(),
        ]

    device.frames = [op.home(), *stock(2), *mat.run(), *stock(3), *advance()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [a["step"] for a in plan["actions"]] == ["material_farm", "module_training"]
        assert plan["executable_actions"] == 2, plan["actions"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert [a["verified_count"] for a in result["results"]] == [1, 1]
        assert not rot.preview(client)["executable_actions"]


def test_mission_no_progress_does_not_repeat(tmp_path, device):
    cfg = setup(tmp_path, actions=["mission"], module_mission_runs=4)
    device.frames = [op.home(), *replay("0/3", "0/3")]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed" and "进度未变" in result["results"][0]["message"]
        assert device.taps.count((1100, 515)) == 1
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize(
    "issue",
    [
        "name",
        "tier",
        "stage",
        "wrong_team",
        "sanity",
        "trust",
        "insufficient",
        "extra",
        "blocks",
        "fee",
        "unfinished",
        "missing",
        "wrong_level",
    ],
)
def test_bad_evidence_cannot_submit(tmp_path, device, issue):
    mission = issue in ("wrong_team", "stage", "sanity")
    n = int(issue == "trust")
    cfg = setup(
        tmp_path,
        current=n,
        level=n + 1,
        actions=FULL if mission else ["unlock", "upgrade"],
        sanity_reserve=30 if issue == "sanity" else 0,
        module_block_reserve=99 if issue == "blocks" else 1,
    )
    device.frames = [
        op.home(),
        *(replay(name="其他干员" if issue == "wrong_team" else NAME) if mission else advance(n)),
    ]
    changes = {
        "name": (0, "其他干员"),
        "tier": (3, "LOR-Y"),
        "wrong_level": (8, "目标模组等级3"),
        "insufficient": (9, "龙门币41000/40000"),
        "fee": (9, "龙门币260000/20000"),
        "unfinished": (6, "任务1:0/1"),
        "missing": (7, "进行中"),
    }
    if issue in changes:
        index, text = changes[issue]
        device.frames[5].lines[index]["text"] = text
    if issue == "extra":
        device.frames[5].lines.extend(battle.frame("模组数据块2/3").lines)
    if issue == "stage":
        device.frames[7] = combat.detail(35, stage="1-8")
    if issue == "trust":
        device.frames[4] = inspect(1, trust=49)[-1]
        device.frames[5] = op.home()
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"] and not result["results"][0]["verified_count"]
        assert (1030, 612) not in device.taps and (1100, 515) not in device.taps


@pytest.mark.parametrize(
    "issue", ["charge", "disconnect", "identity", "failed", "regression", "after_uid"]
)
def test_uncertain_receipt_stays_pending(tmp_path, device, issue):
    mission = issue in ("failed", "regression")
    cfg = setup(tmp_path, actions=FULL)
    device.frames = [op.home(), *(replay("1/3", "0/3") if mission else advance())]
    if issue == "charge":
        device.frames[6].lines[8]["text"] = "龙门币210000"
    if issue == "disconnect":
        device.frames[6] = battle.frame("网络连接中断")
    if issue == "identity":
        device.frames[6].lines[3]["text"] = "LOR-Y"
    if issue == "failed":
        device.frames[9] = battle.settled("1-7", stars=2)
    if issue == "after_uid":
        device.frames[-1] = tr.reward.home(uid="99999998")
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "pending", result["results"]
        assert not rot.preview(client)["executable_actions"]
        assert device.taps.count((1100, 515) if mission else (1030, 612)) == 1


@pytest.mark.parametrize(
    "issue",
    [
        "stale",
        "unknown",
        "unconfirmed",
        "no_spend",
        "daily_cap",
        "prerequisite",
        "owner",
        "unowned",
        "ambiguous",
    ],
)
def test_missing_scope_or_permissions_block_before_navigation(tmp_path, device, issue):
    cfg = setup(
        tmp_path,
        current=None if issue == "unknown" else 0,
        module_lmd_limit=39999 if issue == "daily_cap" else 160000,
        actions=["upgrade"] if issue == "unconfirmed" else ["unlock"],
    )
    if issue == "stale":
        tr.export(cfg, op=op.MASTER | {"level": 60, "modules": {MID: 0}}, delta=-1)
    if issue == "prerequisite":
        tr.export(cfg, op=op.MASTER | {"level": 49, "modules": {MID: 0}})
    if issue == "ambiguous":
        tr.export(
            cfg,
            op=op.MASTER
            | {"level": 60, "modules": [{"id": MID, "level": 0}, {"id": MID, "level": 1}]},
        )
        save(cfg, [GOAL], {MID: 0})
    if issue == "no_spend":
        cfg.safety.allow_spend_currency = False
    if issue == "owner":
        cfg.accounts[0].autopilot.expected_uid = "99999998"
    if issue == "unowned":
        tr.export(cfg, op=op.MASTER | {"own": False})
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        assert not device.taps


def test_multi_priority_split_manual_level_and_materials_only(tmp_path, device):
    cfg = setup(
        tmp_path,
        current=None,
        confirmed={MID: 0},
        goals=[GOAL, GOAL | {"priority": 3, "level": 3}],
        module_training=False,
        actions=[],
        material_farm=True,
        module_max_level=2,
    )
    a = cfg.accounts[0]
    supply = training_supply.load(a, Path(cfg.data_dir))
    assert supply["lmd"] == 90000 and len(supply["orders"]) == 2 and supply["recipes"]
    assert item_name("mod_unlock_token") not in supply["names"]
    a.autopilot.daily.module_priority = 1
    supply = training_supply.load(a, Path(cfg.data_dir))
    assert supply["lmd"] == 40000 and len(supply["orders"]) == 1
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert [r["step"] for r in plan["actions"]] == ["material_farm"]
        assert not device.taps


def test_config_boundaries():
    defaults = DailyPolicy()
    assert (
        not defaults.module_training
        and not defaults.module_actions
        and not defaults.module_lmd_limit
    )
    for invalid in (
        {"module_training": True},
        {"module_actions": ["unlock", "unlock"]},
        {"module_actions": ["mission"], "module_training": True},
        {"module_max_level": 0},
        {"module_priority": 5},
        {"module_limit": True},
        {"module_block_reserve": -1},
        {"module_mission_runs": 0},
        {"module_routes": [ROUTE, ROUTE]},
        {"module_routes": [ROUTE | {"stage": "EX-1"}]},
        {"module_routes": [ROUTE | {"mission": 3}]},
        {"material_mode": "modules", "material_craft": True, "module_expand": False},
    ):
        with pytest.raises(ValidationError):
            DailyPolicy(**invalid)


def test_plan_edit_revokes_preview(tmp_path, device):
    cfg = setup(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        save(cfg, [GOAL], reserve=200000)
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        assert not device.taps


@pytest.mark.parametrize(
    "issue",
    ["job", "reserve", "replay", "tier", "grant", "manual", "progress", "budget", "inventory"],
)
def test_claim_rebuilds_plan_and_checks_exact_bill(tmp_path, device, issue):
    cfg = setup(tmp_path)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    state = policy.prepare(a, data)
    ledger = Ledger(data)
    job = state["jobs"][0]
    f = {
        "name": NAME,
        "code": CODE,
        "current": 0,
        "kind": "unlock",
        "quantity": 1,
        "trust": 100,
        "progress": [[1, 1], [1, 1]],
        "templates": state["digest"],
        "job": job,
        "game_day": game_date(),
        "paid": dict(job["costs"]),
        "stock": {"4001": 50000, "30024": 3, policy.BLOCK: 4},
        "cost": 40000,
    }
    title = policy.title(job, "unlock")
    assert policy.check(state, a.autopilot.daily, title, f)
    if issue == "job":
        job["to"] = 2
    if issue == "reserve":
        f["stock"][policy.BLOCK] = 3
    if issue == "tier":
        f["code"] = "LOR-Y"
    if issue == "grant":
        a.autopilot.daily.module_actions = ["upgrade"]
    if issue == "progress":
        f["progress"] = [[0, 1], [1, 1]]
    if issue == "budget":
        f["stock"]["4001"] -= 1
    if issue == "inventory":
        f["paid"]["30024"] = True
    if issue == "manual":
        ledger.close(ledger.claim(a, policy.STEP, title, f), "manual_applied", {"manual": True})
    if issue == "replay":
        evidence = {
            "name": NAME,
            "code": CODE,
            "current": 1,
            "trust": 100,
            "progress": [[1, 1], [1, 1]],
            "stock": {"4001": 10000, "30024": 0, policy.BLOCK: 2},
            "home": True,
        }
        ledger.close(ledger.claim(a, policy.STEP, title, f), "verified", evidence)
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, policy.STEP, title, f)
    assert not ledger.pending()


def test_split_progress_and_locked_export(tmp_path, device):
    cfg = setup(tmp_path)
    tr.export(cfg, op=op.MASTER | {"level": 60, "modules": {MID: {"level": 0, "locked": True}}})
    device.frames = [op.home(), *advance()]
    for i in (4, 5, 6):
        page = device.frames[i]
        page.lines = [r for r in page.lines if not r["text"].startswith("任务1")]
        page.lines.extend(battle.frame(("任务1", 180, 436), ("3/3", 722, 436)).lines)
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert device.taps.count((1030, 612)) == 1


def test_different_module_id_under_matching_key_stays_unknown(tmp_path, device):
    cfg = setup(tmp_path)
    tr.export(
        cfg,
        op=op.MASTER | {"level": 60, "modules": {MID: {"id": "uniequip_003_whitew", "level": 0}}},
    )
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"] and not device.taps


def test_manual_level_reload_and_two_priorities_skip_paid_tier(tmp_path, device):
    cfg = setup(
        tmp_path,
        current=None,
        confirmed={MID: 1},
        goals=[GOAL, GOAL | {"level": 3, "priority": 2}],
        module_max_level=2,
        module_limit=1,
    )
    device.frames = [op.home(), *advance(1)]
    with live.client_for(tmp_path, cfg) as client:
        saved = client.get("/api/accounts/fixture/modules").json()
        assert saved["plan"]["confirmed"] == {MID: 1}
        assert saved["steps"][0]["start"] == 1
        plan = rot.preview(client)
        assert "升级至 2 级" in str(plan["actions"][0]["targets"])
        assert "升级至 3 级" not in str(plan["actions"][0]["targets"])
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert not rot.preview(client)["executable_actions"]


def test_task_two_independently_bound_and_no_first_task_replay(tmp_path, device):
    cfg = setup(tmp_path, actions=["mission"], module_routes=[ROUTE | {"mission": 2}])
    device.frames = [op.home(), *replay()]
    device.frames[4].lines[7]["text"] = "任务1:已完成"
    device.frames[4].lines[8]["text"] = "任务2:未完成"
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert "模组任务 2" in result["results"][0]["message"]
        assert not rot.preview(client)["executable_actions"]
