"""Synthetic training and preset battles only, including a stub for the native worker."""

import hashlib
import json
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_module_navigation as maps
import test_sanity_daily as combat
from PIL import ImageDraw

from core.automation import copilot, module_guided
from core.automation.sanity_screen import CombatScreen
from core.automation.session import ActionBlocked


def detail(stage, cost=0, *extra):
    page = combat.detail(
        35, "教学关卡" if "TR-" in stage else "固定编队", "未通关", *extra, stage=stage, cost=cost
    )
    page.image.paste("black", (1045, 571, 1240, 616))
    return page


def preset(stage, name="阿米娅", *extra):
    return battle.frame(stage, "固定编队", (name, 435, 211), ("开始行动", 1100, 515), *extra)


def example(stage, *pages, cost=0, steps=30, enabled=True):
    templates = {"StageSanityCost": combat.SAMPLES["StageSanityCost"].convert("L")}
    route = maps.route(*pages, templates=templates)
    route.s.account.autopilot.daily = maps.policy(
        module_push=True,
        module_tutorial=enabled,
        module_fixed=enabled,
        module_tutorial_steps=steps,
    )
    facts = {"stage": stage, "stage_id": "fixture", "kind": "prerequisite"}
    node = {"type": "tutorial" if "TR-" in stage else "fixed", "cost": cost, "id": "fixture"}
    return route, facts, node


def run(group, first, choice=None, submit=None):
    r, f, node = group
    page = CombatScreen(first, r.templates)
    return module_guided.run(
        r, page, f, node, choice, submit or (lambda: r.s.begin(f["stage"], f.copy()))
    )


def pilot(stage):
    job = json.dumps(
        {
            "stage_name": stage,
            "opers": [{"name": "阿米娅", "skill": 1}],
            "actions": [
                {"type": "Deploy", "name": "阿米娅", "location": [3, 5], "direction": "Up"}
            ],
        }
    ).encode()
    return {"team": [["阿米娅", 1]], "sha256": hashlib.sha256(job).hexdigest()}, job


@pytest.fixture
def worker(monkeypatch):
    calls = []

    def start(s, stage, recheck, *, job_data, formation, submit):
        assert formation is False and not s.claims
        assert job_data == pilot(stage)[1]
        recheck()
        submit()
        assert s.claims
        calls.append(stage)

    monkeypatch.setattr(copilot, "run_copilot", start)
    return calls


@pytest.mark.parametrize("stage", ["TR-9", "BI-TR-1"])
def test_explicit_tutorial_prompts_and_marked_swipes(stage):
    drag = battle.frame("请将干员拖动至高亮区域")
    ImageDraw.Draw(drag.image).rectangle((930, 574, 1010, 696), outline="yellow", width=4)
    turn = battle.frame("高亮格向右滑动")
    press = battle.frame("点击高亮区域")
    for step in [drag, turn, press]:
        ImageDraw.Draw(step.image).rectangle((405, 260, 505, 360), outline="white", width=4)
    final = combat.detail(35, stage=stage, cost=0)
    group = example(
        stage,
        detail(stage),
        battle.frame("教学引导", ("点击继续", 980, 600)),
        drag,
        turn,
        press,
        battle.settled(stage),
        final,
    )
    page, e = run(group, battle.frame((stage, 478, 300)))
    r, f, _ = group
    assert f["method"] == "guided" and page.frame is final
    assert e == {"stars": 3, "cleared": True, "after": 35}
    assert r.s.actions[0] == ("tap", 478, 300) and r.s.actions[1] == r.s.claims[0]
    assert r.s.actions[-2] == ("tap", 455, 310)
    assert [a.args[1:] for a in r.s.swipe.call_args_list] == [
        (970, 635, 455, 310),
        (455, 310, 545, 310),
    ]


def test_explicit_tutorial_skip_still_requires_exact_stage_readback():
    follow = battle.frame("教学引导", ("跳过教学", 1140, 55))
    cleared = battle.frame(combat.ap(35), ("TR-9", 433, 321), ("已通关", 434, 355))
    group = example("TR-9", follow, cleared)
    page, e = run(group, detail("TR-9"))
    assert page.frame is cleared and e["cleared"] and e["stars"] == 0
    assert group[0].s.actions[-1] == ("tap", 1140, 55)


@pytest.mark.parametrize(
    "trigger",
    [
        battle.frame("教学引导", ("点击继续", 980, 600), "支付"),
        battle.frame("教学引导", ("点击继续", 980, 600), "使用至纯源石"),
        battle.frame("教学引导", ("点击继续", 980, 600), "TR-8"),
        battle.frame("教学引导", ("点击继续", 980, 600), ("点击继续", 1020, 600)),
        battle.frame("点击高亮区域"),
        battle.frame("快捷编队", ("开始行动", 1100, 515)),
        battle.frame("教学引导", "是否消耗"),
        battle.settled("TR-9", stars=2),
        battle.settled("TR-10"),
    ],
)
def test_uncertain_tutorial_remains_pending(trigger):
    group = example("TR-9", trigger)
    with pytest.raises(ActionBlocked):
        run(group, detail("TR-9"))
    s = group[0].s
    assert len(s.claims) == 1 and not s.outcomes and len(s.actions) == 2
    assert not s.swipe.called


@pytest.mark.parametrize("repeated", [False, True])
def test_stale_or_over_budget_tutorial_cannot_repeat(repeated):
    step = battle.frame("教学引导", ("点击继续", 980, 600))
    group = example(
        "TR-9",
        step,
        step if repeated else battle.frame("教学关卡", ("点击继续", 870, 585)),
        steps=2 if repeated else 1,
    )
    with pytest.raises(ActionBlocked, match="未推进|上限"):
        run(group, detail("TR-9"))
    assert len(group[0].s.actions) == 3


@pytest.mark.parametrize("stage", ["14-22", "TR-9", "1-2"])
def test_preset_job_never_opens_formation_or_proxy(stage, worker):
    cost = 6 if stage == "1-2" else 0
    team = preset(stage)
    notice = (
        [battle.frame("阿米娅", "医疗", "升变解锁", ("点击继续", 1000, 610))]
        if stage == "14-22"
        else []
    )
    final = combat.detail(35 - cost, stage=stage, cost=cost)
    group = example(stage, team, team, battle.settled(stage), *notice, final, cost=cost)
    choice = pilot(stage)
    page, e = run(group, detail(stage, cost), choice)
    assert worker == [stage] and page.frame is final
    assert group[1]["method"] == "preset" and group[1]["sanity"] == cost
    assert e == {"after": 35 - cost, "stars": 3, "cleared": True, "job_sha256": choice[0]["sha256"]}


def test_unrated_preset_success_needs_matching_cleared_map(worker):
    team = preset("14-22")
    result = battle.frame("14-22", "作战成功")
    for label in ["已通关", "未通关"]:
        back = battle.frame(combat.ap(35), ("14-22", 488, 290), (label, 488, 330))
        group = example("14-22", team, team, result, back)
        if label == "已通关":
            assert run(group, detail("14-22"), pilot("14-22"))[1]["stars"] == 0
        else:
            with pytest.raises(ActionBlocked):
                run(group, detail("14-22"), pilot("14-22"))
            assert len(group[0].s.claims) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "empty",
        "disabled",
        "digest",
        "different_stage",
        "proxy",
        "changed",
        "cost",
        "existing",
        "unknown",
        "assist",
        "low",
    ],
)
def test_unapproved_or_changed_preparations_do_not_start(worker, bad):
    info = detail("14-22", 1 if bad == "cost" else 0, *{"existing": ["已通关"]}.get(bad, []))
    if bad == "proxy":
        info.image.paste("white", (1045, 571, 1240, 616))
    team = preset("14-22")
    refreshed = {
        "different_stage": preset("14-21"),
        "changed": preset("14-22", "其他干员"),
        "unknown": battle.squad("14-22", "阿米娅"),
        "assist": preset("14-22", "阿米娅", "助战"),
    }.get(bad, team)
    group = example("14-22", team, refreshed, enabled=bad != "disabled")
    if bad == "low":
        group[0].s.account.autopilot.daily.sanity_reserve = 36
    choice = pilot("14-22")
    if bad == "digest":
        choice[0]["sha256"] = "0" * 64
    with pytest.raises(ActionBlocked):
        run(group, info, None if bad == "empty" else choice)
    assert not worker and not group[0].s.claims


def test_worker_explicitly_disables_formation_and_slot(tmp_path):
    engine, pipe = Mock(), Mock()
    engine.AsstAppendTask.return_value = 1
    engine.AsstRunning.return_value = False
    pipe.recv_bytes.return_value = b"start"
    copilot._drive_core(engine, pipe, tmp_path, tmp_path, "fake", "fake", formation=False)
    params = json.loads(engine.AsstAppendTask.call_args.args[-1])
    assert params["formation"] is False and "formation_index" not in params
    assert (
        not params["add_trust"]
        and not params["support_unit_usage"]
        and not params["use_sanity_potion"]
    )


def scripted(*pages):
    group = example("14-22", *pages)
    group[0].s.account.autopilot.daily = maps.policy(
        module_push=True,
        module_switch_form=True,
        module_fixed=True,
        module_unlock_roles=["MEDIC"],
    )
    group[1]["unlock_role"] = "MEDIC"
    return group


@pytest.mark.parametrize("with_preparation", [True, False])
def test_medic_unlock_script_accepts_hidden_amiya_without_reforming(worker, with_preparation):
    fixed = battle.frame("14-22", "固定编队", ("开始行动", 1100, 515))
    dialogue = battle.frame("阿米娅", "剧情", ("点击继续", 1000, 635))
    notice = battle.frame("阿米娅", "医疗", "升变解锁", ("点击继续", 1000, 610))
    final = combat.detail(35, stage="14-22", cost=0)
    group = scripted(
        *([fixed] if with_preparation else []), dialogue, battle.settled("14-22"), notice, final
    )
    page, e = run(group, detail("14-22"))
    s = group[0].s
    assert not worker and page.frame is final and e["cleared"] and e["after"] == 35
    assert s.actions[0] == s.claims[0] and len(s.claims) == 1
    assert s.claims[0][2]["method"] == "scripted" and "copilot" not in s.claims[0][2]
    assert ("tap", 1000, 635) in s.actions


@pytest.mark.parametrize(
    "fault", ["unrelated", "wrong_role", "cost", "other_stage", "dialogue", "wrong_notice"]
)
def test_medic_script_uses_only_the_authorized_free_stage(worker, fault):
    speech = battle.frame("剧情", "选择奖励", ("点击继续", 1000, 635))
    notice = battle.frame("阿米娅", "近卫", "升变解锁", ("点击继续", 1000, 610))
    group = scripted(*([speech] if fault == "dialogue" else [battle.settled("14-22"), notice]))
    if fault == "unrelated":
        group[1]["stage"] = "14-21"
    elif fault == "wrong_role":
        group[1]["unlock_role"] = "WARRIOR"
    elif fault == "cost":
        group[2]["cost"] = 1
    with pytest.raises(ActionBlocked):
        run(group, detail("14-21" if fault == "other_stage" else "14-22"))
    assert not worker
    assert len(group[0].s.claims) == int(fault in ("dialogue", "wrong_notice"))
