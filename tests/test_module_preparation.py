"""Isolated end-to-end preparation, grants and ledger receipts on synthesized screens."""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
import test_module_copilot as pilot
import test_module_daily as mod
import test_module_forms as forms
import test_module_navigation as maps
import test_module_stories as stories
import test_module_unlock as unlock
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import copilot, module_jobs, module_policy
from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.training import item_name
from core.services import module_conditions, modules


@pytest.mark.parametrize(
    "bad",
    [
        {"module_chapter_limit": 0},
        {"module_unlock_kinds": ["special"]},
        {"module_unlock_kinds": ["side"]},
        {"module_crystal_reserve": -1},
        {"module_push": 1},
        {"module_push_limit": 21},
        {"module_push_story": "true"},
        {"module_switch_form": 1},
        {"module_restore_form": "false"},
    ],
)
def test_preparation_grants(bad):
    with pytest.raises(ValidationError):
        DailyPolicy(**bad)


def usage(client):
    return client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]


def receipts(cfg):
    rows = Ledger(Path(cfg.data_dir)).training_history(cfg.accounts[0], step=module_policy.STEP)
    result = {}
    for row in rows:
        f, e = json.loads(row["facts"]), json.loads(row["evidence"])
        assert module_policy.settled(row["target"], f, e)
        assert not module_policy.settled(row["target"], f, e | {"home": False})
        result[f["kind"]] = (f, e)
    return result


def chapter(title):
    return [
        battle.frame(("曲谱", 300, 660)),
        battle.frame(("乐章收录", 1110, 95)),
        battle.frame("曲谱", (title, 610, 260)),
    ]


@pytest.mark.parametrize("suffix,category", [("003_mostma", "intermezzi"), ("002_almond", "side")])
def test_chapter_payment_reopen_and_run(tmp_path, monkeypatch, suffix, category):
    d, cfg, stage, info = stories.story(
        tmp_path, monkeypatch, suffix, grants={"module_unlock_kinds": [category]}
    )
    cfg.safety.allow_spend_currency = True
    frames = stories.screens(stage, info)
    title = info["title"]
    d.frames = [
        *frames[:6],
        *chapter(title),
        unlock.panel(title),
        unlock.bill(title),
        maps.title(title, ("事相结晶2/3", 1090, 60)),
        combat.menu(),
        op.home(),
        *frames[1:],
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and "事相结晶" in str(plan["actions"]), plan["actions"]
        assert live.run(client, plan, confirm_rotation=True).status_code == 403
        assert not d.taps
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        u = usage(client)
        assert u["module_chapters"] == u["module_crystals"] == u["module_runs"] == 1
        assert u["module_lmd"] == 0
        f, e = receipts(cfg)["chapter"]
        assert f["chapter"] == title and f["before"] == 3 and e["after"] == 2
        assert not rot.preview(client)["executable_actions"]


def locked(frames, stage):
    return [
        *frames[:7],
        battle.frame((stage, 335, 350), ("未解锁", 340, 390)),
        combat.menu(),
        op.home(),
    ]


def test_locked_story_then_target(tmp_path, monkeypatch):
    d, cfg, stage, info = stories.story(
        tmp_path, monkeypatch, "002_amgoat", grants={"module_push": True, "module_push_story": True}
    )
    frames = stories.screens(stage, info)
    title = info["title"]
    d.frames = [
        *locked(frames, stage),
        *chapter(title),
        maps.title(title),
        battle.frame(("OF-ST3", 430, 260)),
        battle.frame(("跳过", 1160, 68)),
        battle.frame(("OF-ST3", 430, 260), ("已阅读", 430, 285)),
        combat.menu(),
        op.home(),
        *frames[1:],
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert "OF-ST3" in str(plan["actions"]), plan["actions"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        u = usage(client)
        assert u["module_stories"] == u["module_runs"] == 1 and not u["module_pushes"]
        assert receipts(cfg)["story"][1]["stage"] == "OF-ST3"


def push_setup(tmp_path, monkeypatch):
    d, cfg, stage, info = stories.story(
        tmp_path,
        monkeypatch,
        "003_mostma",
        grants={"module_push": True, "module_prts_runs": 2, "module_mission_runs": 2},
    )
    index = module_conditions.index()["prerequisite_stages"]
    codes = {index[code]["id"]: code for code in ("DM-1", "DM-2", stage)}

    def fetch(url):
        if url.endswith("/level"):
            return {"data": [{"cat_three": code, "stage_id": sid} for sid, code in codes.items()]}
        code = codes[parse_qs(urlsplit(url).query)["levelKeyword"][0]]
        return {
            "data": {
                "data": [
                    pilot.ROW
                    | {
                        "content": {
                            "stage_name": code,
                            "opers": [{"name": mod.NAME, "skill": 2}],
                            "actions": [pilot.DEPLOY | {"name": mod.NAME}],
                        }
                    }
                ]
            }
        }

    def start(s, code, recheck, *, job_data, formation_index, submit):
        assert not s.pending
        recheck()
        submit()
        assert s.pending
        d.started.append(code)
        d.tap_px(777, 333)

    monkeypatch.setattr(module_jobs, "_fetch", fetch)
    monkeypatch.setattr(copilot, "run_copilot", start)
    return d, cfg, stage, stories.screens(stage, info)


@pytest.mark.parametrize("open_target", [True, False])
def test_only_locked_target_spends_sanity_on_parent(tmp_path, monkeypatch, open_target):
    d, cfg, stage, frames = push_setup(tmp_path, monkeypatch)
    code = "DM-2"
    entry = combat.detail(35, "代理指挥未解锁", "首通奖励未领取", stage=code, cost=9)
    entry.image.paste("black", (1045, 571, 1240, 616))
    d.frames = (
        frames
        if open_target
        else [
            *locked(frames, stage),
            combat.recent(35, code),
            entry,
            battle.frame("快捷编队", code, ("开始行动", 1100, 514)),
            battle.settled(code),
            combat.detail(26, stage=code, cost=9),
            tr.page("本次行动配置不可更改", code, (mod.NAME, 435, 211), ("开始行动", 1100, 515)),
            combat.detail(26, stage=code, cost=9),
            combat.menu(),
            op.home(),
            *frames[1:],
        ]
    )
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and "DM-2" in str(plan["actions"]), plan["actions"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert d.started == ([stage] if open_target else [code, stage])
        u = usage(client)
        assert u["module_runs"] == u["module_prts_runs"] == len(d.started)
        assert u["module_pushes"] == int(not open_target)
        assert u["combat"]["spent"] == module_conditions.index()["stages"][stage]["cost"] + 9 * int(
            not open_target
        )
        if not open_target:
            f, e = receipts(cfg)["prerequisite"]
            assert f["locked_chain"] == [stage] and e["stage"] == code
            assert e["recorded"] and not e["replaced"]


def amiya(tmp_path, monkeypatch, restore=True):
    d = mat.device.__wrapped__(tmp_path, monkeypatch)
    mid = "uniequip_002_amiya3"
    cfg = mat.setup(
        tmp_path,
        stages=[mat.stage("1-7", 6, "30024")],
        material_farm=False,
        material_mode="modules",
        material_goals=[],
        module_training=True,
        module_actions=["mission"],
        module_routes=[{"module": mid, "mission": 1, "stage": "1-7"}],
        module_switch_form=True,
        module_restore_form=restore,
    )
    tr.export(
        cfg,
        op=op.MASTER | {"level": 60, "id": "char_002_amiya", "name": "阿米娅", "modules": {mid: 0}},
    )
    mod.save(cfg, [mod.GOAL | {"module": mid}])
    monkeypatch.setattr(mod, "NAME", "阿米娅")
    monkeypatch.setattr(mod, "CODE", modules.catalog()[mid]["code"])
    return d, cfg


@pytest.mark.parametrize("restore", [True, False])
def test_amiya_form_ledger_round_trip(tmp_path, monkeypatch, restore):
    d, cfg = amiya(tmp_path, monkeypatch, restore)
    d.frames = [*forms.frames("CASTER", "MEDIC"), *mod.replay(name="阿米娅")]
    if restore:
        d.frames += forms.frames("MEDIC", "CASTER")[1:]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and "医疗" in str(plan["actions"]), plan["actions"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        r = receipts(cfg)
        assert r["form"][0]["from_role"] == "CASTER" and r["form"][1]["role"] == "MEDIC"
        assert ("restore" in r) is restore
        assert usage(client)["module_forms"] == 1 + int(restore)
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize("level,progress,reason", [
    (0, "0/1", "暂无可执行关卡"),
    (1, "已完成", "信赖不足"),
])
def test_growth_blocked_after_switch_restores_once_then_stops(
    tmp_path, monkeypatch, level, progress, reason,
):
    d, cfg = amiya(tmp_path, monkeypatch)
    mid = "uniequip_002_amiya3"
    cfg.safety.allow_spend_currency = True
    cfg.safety.max_actions_per_run = 8
    p = cfg.accounts[0].autopilot.daily
    p.material_mode = "growth"
    p.growth_resources = p.growth_auto_train = True
    p.module_actions = ["upgrade" if level else "unlock"]
    p.module_lmd_limit = 150000
    p.module_routes = []
    tr.export(cfg, op=op.MASTER | {
        "level": 60, "id": "char_002_amiya", "name": "阿米娅", "modules": {mid: level},
    })
    mod.save(cfg, [mod.GOAL | {"module": mid, "level": level + 1}])
    costs = modules.catalog()[mid]["costs"][level]
    stock = [
        (f"{item_name(key)}×{260000 if key == '4001' else 100}", 150 + i * 240, 300)
        for i, key in enumerate(costs)
    ]
    d.frames = [
        op.home(), mat.warehouse(), mat.warehouse(*stock, "已到底"),
        *forms.frames("CASTER", "MEDIC"),
        *mod.inspect(level, progress, trust=0), op.home(),
        *forms.frames("MEDIC", "CASTER")[1:],
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        row = result["results"][0]
        assert result["state"] == "partial" and not result["pending"], result["results"]
        assert reason in row["message"] and "已核实阿米娅原职业" in row["message"]
        assert row["verified_count"] == 2 and d.taps.count((972, 611)) == 2
        assert len(d.taps) == len(d.frames) - 1
        assert list(receipts(cfg)) == ["form", "restore"]
        u = usage(client)
        assert u["module_forms"] == 2 and u["module_steps"] == u["module_runs"] == 0


@pytest.mark.parametrize("observed", ["MEDIC", "CASTER", "WARRIOR"])
def test_resume_restores_only_verified_role_without_job_service(tmp_path, monkeypatch, observed):
    d, cfg = amiya(tmp_path, monkeypatch)
    d.frames = [*forms.frames("CASTER", "MEDIC"), battle.frame("未知干员界面")]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] != "completed" and not result["pending"]
        assert list(receipts(cfg)) == ["form"]

    cfg.safety.allow_spend_currency = False
    p = cfg.accounts[0].autopilot.daily
    p.module_actions = ["mission", "unlock"]
    p.module_lmd_limit = 0
    p.module_routes[0].mode = "prts"
    monkeypatch.setattr(module_jobs, "_fetch", lambda *_: pytest.fail("Unexpected network access"))
    d.taps.clear()
    d.frames = forms.frames(observed, "CASTER")
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"], plan["actions"]
        row = plan["actions"][0]
        assert row["summary"] == "恢复阿米娅原职业" and not row["spends_currency"]
        result = rot.submit(client, plan)
        if observed == "WARRIOR":
            assert result["state"] != "completed" and len(d.taps) == 2
            assert "restore" not in receipts(cfg)
        else:
            assert result["state"] == "completed", result["results"]
            assert receipts(cfg)["restore"][1]["role"] == "CASTER"
            assert usage(client)["module_forms"] == 1 + int(observed == "MEDIC")


@pytest.mark.parametrize("mark", ["首次掉落", "首通奖励已领取", "已通过"])
def test_no_first_clear_without_positive_proof(tmp_path, monkeypatch, mark):
    d, cfg, stage, frames = push_setup(tmp_path, monkeypatch)
    d.frames = [
        *locked(frames, stage),
        combat.recent(35, "DM-2"),
        combat.detail(35, "代理指挥未解锁", mark, stage="DM-2", cost=9),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] != "completed" and not result["pending"]
        assert not d.started and not usage(client)["module_pushes"]


def test_caster_role_and_mastery_are_bound_to_the_actual_form():
    from core.config import ModuleRoute

    route = ModuleRoute(module="uniequip_002_amiya", mission=1, stage="1-7", mode="prts")
    p = DailyPolicy(module_switch_form=True)
    rule = module_conditions.maps(route, p)[1]
    own = op.MASTER | {
        "id": "char_002_amiya",
        "name": "阿米娅",
        "level": 60,
        "currentTmpl": "char_1001_amiya2",
        "skills": [3, 3, 3],
    }
    box = module_jobs.roster([own])
    unit = {"name": "阿米娅", "role": "caster", "skill": 3}
    assert module_jobs._usable(unit, box, "阿米娅", 0, rule)
    assert not module_jobs._usable(unit | {"role": "guard"}, box, "阿米娅", 0, rule)
    assert not module_jobs._usable(
        unit | {"requirements": {"skill_mastery": 1}}, box, "阿米娅", 0, rule
    )


def test_public_graph_only_traces_own_chapter():
    table = module_conditions.index()
    nodes = table["prerequisite_stages"]
    assert table["paths"]["DM-3"] == ["DM-1", "DM-2"]
    assert nodes["OF-5"]["parents"] == ["OF-ST3"] and nodes["OF-ST3"]["type"] == "story"
    assert nodes["TR-9"]["type"] == "tutorial"
    for target, path in table["paths"].items():
        assert target not in path and len(path) == len(set(path))
        passed = set()
        for code in [*path, target]:
            assert set(nodes[code]["parents"]) <= passed
            assert nodes[code]["title"] == nodes[target]["title"]
            passed.add(code)


@pytest.mark.parametrize("fault", ["balance", "wrong_uid", "form", "first_clear"])
def test_uncertain_preparation_blocks_replay(tmp_path, monkeypatch, fault):
    if fault == "form":
        d, cfg = amiya(tmp_path, monkeypatch)
        d.frames = forms.frames("CASTER", "MEDIC")
        d.frames[-2] = forms.detail("WARRIOR")
    elif fault == "first_clear":
        d, cfg, stage, frames = push_setup(tmp_path, monkeypatch)
        entry = combat.detail(35, "代理指挥未解锁", "未通关", stage="DM-2", cost=9)
        entry.image.paste("black", (1045, 571, 1240, 616))
        d.frames = [
            *locked(frames, stage),
            combat.recent(35, "DM-2"),
            entry,
            battle.frame("快捷编队", "DM-2", ("开始行动", 1100, 514)),
            battle.settled("DM-2", stars=2),
        ]
    else:
        d, cfg, stage, info = stories.story(
            tmp_path, monkeypatch, "003_mostma", grants={"module_unlock_kinds": ["intermezzi"]}
        )
        cfg.safety.allow_spend_currency = True
        title = info["title"]
        balance = "事相结晶1/3" if fault == "balance" else "事相结晶2/3"
        d.frames = [
            *stories.screens(stage, info)[:6],
            *chapter(title),
            unlock.panel(title),
            unlock.bill(title),
            maps.title(title, (balance, 1090, 60)),
            combat.menu(),
            tr.reward.home(uid="99999998"),
        ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "pending", result["results"]
        assert not rot.preview(client)["executable_actions"]
        assert not receipts(cfg)
        if fault == "form":
            assert d.taps.count((972, 611)) == 1
        elif fault == "first_clear":
            assert d.started == ["DM-2"]
        else:
            assert d.taps.count((809, 500)) == 1


def test_locked_parent_walks_back_one_more_step_and_stops_at_daily_limit(tmp_path, monkeypatch):
    d, cfg, stage, frames = push_setup(tmp_path, monkeypatch)
    cfg.accounts[0].autopilot.daily.module_push_limit = 1
    entry = combat.detail(35, "代理指挥未解锁", "未通关", stage="DM-1", cost=9)
    entry.image.paste("black", (1045, 571, 1240, 616))
    d.frames = [
        *locked(frames, stage),
        combat.recent(35, "DM-2"),
        battle.frame(("DM-2", 335, 350), ("未解锁", 340, 390)),
        combat.menu(),
        op.home(),
        combat.recent(35, "DM-1"),
        entry,
        battle.frame("快捷编队", "DM-1", ("开始行动", 1100, 514)),
        battle.settled("DM-1"),
        combat.detail(26, stage="DM-1", cost=9),
        tr.page("本次行动配置不可更改", "DM-1", (mod.NAME, 435, 211), ("开始行动", 1100, 515)),
        combat.detail(26, stage="DM-1", cost=9),
        combat.menu(),
        op.home(),
        *locked(frames, stage)[1:],
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert "前置推图额度" in str(result["results"]), result["results"]
        assert not result["pending"] and d.started == ["DM-1"]
        assert receipts(cfg)["prerequisite"][0]["locked_chain"] == ["DM-3", "DM-2"]
        assert usage(client)["module_pushes"] == 1
