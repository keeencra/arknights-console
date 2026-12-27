"""Reviewed tutorial, preset squad, chapter and profession routes, without a device."""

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
import test_module_guided as guided
import test_module_preparation as prep
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import copilot, module_jobs
from core.config import DailyPolicy
from core.planners import prts
from core.services import module_conditions, modules


@pytest.mark.parametrize(
    "options",
    [
        {"module_tutorial": True},
        {"module_tutorial_steps": 101},
        {"module_fixed": True},
        {"module_cross_limit": 0},
        {"module_cross_chapter": "yes"},
        {"module_unlock_roles": ["CASTER"]},
        {"module_push": True, "module_switch_form": True, "module_unlock_roles": ["MEDIC"]},
        {"module_push": True, "module_unlock_roles": ["WARRIOR"]},
        {
            "module_push": True,
            "module_switch_form": True,
            "module_unlock_roles": ["WARRIOR", "WARRIOR"],
        },
    ],
)
def test_guards(options):
    with pytest.raises(ValidationError):
        DailyPolicy(**options)


def test_chapter_routes():
    data = module_conditions.index()
    nodes = data["prerequisite_stages"]
    assert nodes["1-2"]["type"] == "fixed" and nodes["TR-9"]["type"] == "tutorial"
    assert nodes["14-22"]["parents"] == ["14-21"]
    assert nodes["14-21"]["id"] == "main_14-19"
    assert nodes["R8-1"]["gate"] == "7-20" and nodes["9-1"]["gate"] == "3-8"
    assert nodes["4-1"]["gate"] == "3-8" and nodes["DM-1"]["cross_parents"] == ["1-10"]
    for code, earlier in data["cross_paths"].items():
        assert code not in earlier and not set(earlier).intersection(data["paths"][code])
        assert len(set(earlier)) == len(earlier)
        for prev in earlier:
            assert nodes[prev]["episode"] < nodes[code].get("episode", 100)
            assert not nodes[prev]["id"].startswith(("easy_", "tough_"))


def stub(d, cfg, monkeypatch, actors):
    (Path(cfg.accounts[0].maa_dir) / "MaaCore.dll").touch()
    mapping = {module_conditions.index()["prerequisite_stages"][k]["id"]: k for k in actors}
    d.started = []

    def fetch(url):
        if url.endswith("/level"):
            return {"data": [{"stage_id": sid, "cat_three": code} for sid, code in mapping.items()]}
        code = mapping[parse_qs(urlsplit(url).query)["levelKeyword"][0]]
        name = actors[code]
        job = {
            "stage_name": code,
            "opers": [{"name": name, "skill": 2}],
            "actions": [pilot.DEPLOY | {"name": name}],
        }
        return {"data": {"data": [pilot.ROW | {"content": job}]}}

    def run(s, stage, recheck, *, job_data, submit, formation=True, formation_index=0):
        assert json.loads(job_data)["stage_name"] == stage and not s.pending
        recheck()
        submit()
        assert s.pending
        d.started.append((stage, formation))
        d.tap_px(777, 333)

    monkeypatch.setattr(prts, "_level_cache", {"at": 0, "list": []})
    monkeypatch.setattr(module_jobs, "_fetch", fetch)
    monkeypatch.setattr(copilot, "run_copilot", run)


def ordinary(stage, name, first=True):
    cost = module_conditions.index()["prerequisite_stages"][stage]["cost"]
    entry = combat.detail(
        35, "代理指挥未解锁", "未通关" if first else "普通", stage=stage, cost=cost
    )
    entry.image.paste("black", (1045, 571, 1240, 616))
    return [
        combat.recent(35, stage),
        entry,
        battle.frame("快捷编队", stage, ("开始行动", 1100, 514)),
        battle.settled(stage),
        combat.detail(35 - cost, stage=stage, cost=cost),
        tr.page("本次行动配置不可更改", stage, (name, 435, 211), ("开始行动", 1100, 515)),
        combat.detail(35 - cost, stage=stage, cost=cost),
        combat.menu(),
        op.home(),
    ]


def locked(code):
    return [
        combat.recent(35, code),
        battle.frame((code, 335, 350), ("未解锁", 340, 390)),
        combat.menu(),
        op.home(),
    ]


@pytest.mark.parametrize(
    "goal,code,option",
    [
        ("1-7", "TR-9", "module_tutorial"),
        ("1-3", "1-2", "module_fixed"),
        ("1-1", "0-11", "module_cross_chapter"),
    ],
)
def test_first_clear_then_regular_mission(tmp_path, monkeypatch, goal, code, option):
    d = mat.device.__wrapped__(tmp_path, monkeypatch)
    cfg = pilot.setup(
        tmp_path,
        pilot.ROUTE | {"stage": goal},
        module_mission_runs=2,
        module_prts_runs=2,
        module_push=True,
        **{option: True},
    )
    actors = {goal: mod.NAME}
    if option == "module_tutorial":
        title = "黑暗时代·下"
        frames = [
            *prep.chapter(title),
            battle.frame((title, 785, 160), ("前往章节", 1110, 605)),
            battle.frame((code, 336, 260)),
            guided.detail(code),
            battle.frame("教学引导", ("点击继续", 1000, 590)),
            battle.settled(code),
            combat.detail(35, stage=code, cost=0),
            combat.menu(),
            op.home(),
        ]
    elif option == "module_fixed":
        actors[code] = "阿米娅"
        frames = [
            combat.recent(35, code),
            guided.detail(code),
            guided.preset(code),
            battle.settled(code),
            combat.detail(35, stage=code, cost=0),
            combat.menu(),
            op.home(),
        ]
    else:
        actors[code] = mod.NAME
        frames = ordinary(code, mod.NAME)
    stub(d, cfg, monkeypatch, actors)
    read = [*mod.inspect(0, "0/1"), op.home()]
    d.frames = [
        op.home(),
        *read,
        *locked(goal),
        *frames,
        *read,
        *ordinary(goal, mod.NAME, False),
        *mod.inspect(),
        op.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and code in str(plan["actions"]), plan["actions"]
        res = mat.execute(client, plan)
        assert res["state"] == "completed", res["results"]
        u = prep.usage(client)
        assert u["module_pushes"] == 1 and u["module_runs"] == 2
        assert u["module_prts_runs"] == len(d.started)
        assert (
            u[{"TR-9": "module_tutorials", "1-2": "module_fixed", "0-11": "module_cross"}[code]]
            == 1
        )
        assert d.started[-1] == (goal, True)
        if option == "module_fixed":
            assert d.started[0] == (code, False)
        assert prep.receipts(cfg)["prerequisite"][0]["stage"] == code


def promotion(tmp_path, monkeypatch, role):
    d, cfg = prep.amiya(tmp_path, monkeypatch)
    p = cfg.accounts[0].autopilot.daily
    p.module_push = True
    p.module_mission_runs = 4
    p.module_prts_runs = 3
    p.module_fixed = role == "MEDIC"
    p.module_unlock_roles = [role]
    p.module_nav_recent = True
    if role == "WARRIOR":
        mid = "uniequip_002_amiya2"
        p.module_routes[0].module = mid
        tr.export(
            cfg,
            op=op.MASTER
            | {"level": 60, "id": "char_002_amiya", "name": "阿米娅", "modules": {mid: 0}},
        )
        mod.save(cfg, [mod.GOAL | {"module": mid}])
        monkeypatch.setattr(mod, "CODE", modules.catalog()[mid]["code"])
    code = "JT8-2" if role == "WARRIOR" else "14-21"
    stub(d, cfg, monkeypatch, {code: "阿米娅"})
    return d, cfg, code


@pytest.mark.parametrize("role,auto", [("MEDIC", True), ("WARRIOR", False)])
def test_unlock_switch_mission_and_restore(tmp_path, monkeypatch, role, auto):
    d, cfg, code = promotion(tmp_path, monkeypatch, role)
    probe = forms.locked_frames(desired=role)
    d.frames = [*probe]
    if role == "MEDIC":
        d.frames += locked("14-22")
    d.frames += ordinary(code, "阿米娅")
    if role == "MEDIC":
        d.frames += [
            *probe[1:],
            combat.recent(35, "14-22"),
            guided.detail("14-22"),
            battle.settled("14-22"),
            combat.detail(35, stage="14-22", cost=0),
            combat.menu(),
            op.home(),
        ]
    d.frames += forms.verify_frames(desired=role, auto=auto)[1:]
    if not auto:
        d.frames += forms.frames("CASTER", role)[1:]
    d.frames += [*mod.replay(name="阿米娅"), *forms.frames(role, "CASTER")[1:]]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and code in str(plan["actions"]), plan["actions"]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert d.started == [(code, True)]
        u = prep.usage(client)
        assert u["module_role_unlocks"] == 1 and u["module_prts_runs"] == 1
        assert u["module_pushes"] == 1 + int(role == "MEDIC")
        receipts = prep.receipts(cfg)
        assert (
            receipts["restore"][1]["role"] == "CASTER" and receipts["prerequisite"][1]["unlocked"]
        )
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize("bad", ["wrong_role", "payment", "wrong_uid"])
def test_no_retry_after_uncertain_unlock(tmp_path, monkeypatch, bad):
    d, cfg, _ = promotion(tmp_path, monkeypatch, "MEDIC")
    frames = forms.verify_frames()
    if bad == "wrong_role":
        frames[3].lines[-1]["text"] = "医疗(未解锁)"
    if bad == "wrong_uid":
        frames[-1] = tr.reward.home(uid="99999998")
    notice = battle.frame("阿米娅", "医疗", "升变解锁", ("点击继续", 1000, 610))
    if bad == "payment":
        notice.lines.extend(battle.frame("支付源石").lines)
    d.frames = [
        *forms.locked_frames(),
        combat.recent(35, "14-22"),
        guided.detail("14-22"),
        battle.settled("14-22"),
        notice,
        combat.detail(35, stage="14-22", cost=0),
        combat.menu(),
        op.home(),
        *frames[1:],
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        result = mat.execute(client, plan)
        assert result["state"] == "pending", result["results"]
        assert not rot.preview(client)["executable_actions"]
        assert not d.started and not prep.usage(client)["module_role_unlocks"]


@pytest.mark.parametrize(
    "message,wrong",
    [("通关0-11后解锁", False), ("完成上一章以解锁", False), ("通关0-10后解锁", True)],
)
def test_only_matching_chapter_gate_authorizes_cross_chapter(tmp_path, monkeypatch, message, wrong):
    d = mat.device.__wrapped__(tmp_path, monkeypatch)
    cfg = pilot.setup(tmp_path, module_push=True, module_cross_chapter=True, module_mission_runs=1)
    stub(d, cfg, monkeypatch, {"0-11": mod.NAME, "1-7": mod.NAME})
    title = "黑暗时代·下"
    d.frames = [
        op.home(),
        *mod.inspect(0, "0/1"),
        op.home(),
        *prep.chapter(title),
        battle.frame((title, 730, 155), (message, 830, 520)),
        combat.menu(),
        op.home(),
        *ordinary("0-11", mod.NAME),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"]
        if wrong:
            assert not d.started and result["state"] != "completed"
        else:
            assert d.started == [("0-11", True)], result["results"]
            assert prep.usage(client)["module_cross"] == 1


def test_missing_fixed_squad_job_never_changes_team(tmp_path, monkeypatch):
    d = mat.device.__wrapped__(tmp_path, monkeypatch)
    cfg = pilot.setup(tmp_path, pilot.ROUTE | {"stage": "1-3"}, module_push=True, module_fixed=True)
    stub(d, cfg, monkeypatch, {"1-3": mod.NAME})
    d.frames = [
        op.home(),
        *mod.inspect(0, "0/1"),
        op.home(),
        *locked("1-3"),
        combat.recent(35, "1-2"),
        guided.detail("1-2"),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not d.started and not result["pending"]
        assert result["state"] != "completed" and not prep.usage(client)["module_runs"]
