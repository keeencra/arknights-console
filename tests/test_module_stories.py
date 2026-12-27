"""Permanent story maps, profession-specific matching, and isolated module battle receipts."""

import json
from collections import Counter
from pathlib import Path

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
import test_module_copilot as pilot
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import copilot
from core.automation import module_jobs as jobs
from core.automation import module_policy as policy
from core.automation.ledger import Ledger
from core.config import DailyPolicy, ModuleRoute
from core.planners import prts
from core.planners.training import catalog
from core.services import module_conditions as rules
from core.services import modules

GRANTS = {
    "module_stage_kinds": ["side", "special", "intermezzi"],
    "module_allow_ex": True,
    "module_allow_zero_cost": True,
    "module_nav_recent": True,
    "sanity_cost_limit": 40,
}


def assert_compiles(route, stage, rule, p):
    """A minimal owned job exercises static eligibility, not actual mission success."""
    cid = modules.catalog()[route.module]["operator"]
    name = catalog()["operators"][cid]["name"]
    own = op.MASTER | {"id": cid, "name": name, "level": 60, "skills": [0, 0, 0]}
    unit = {"name": name, "skill": rule.get("skills", [1])[0]}
    if "profession" in rule:
        unit["role"] = rules.ROLES[rule["profession"]]
    raw = {"stage_name": stage, "opers": [unit], "actions": [pilot.DEPLOY | {"name": name}]}
    actual = route.model_copy(update={"stage": stage})
    row = {"id": 123, "verified": True, "content": raw}
    assert jobs.select([row], actual, name, jobs.roster([own]), p, None, rule), route.module


def test_extended_index_resolves_every_mission_including_all_form_skills():
    p = DailyPolicy(**GRANTS)
    counts = Counter()
    maps = set()
    for mid, entries in rules.index()["missions"].items():
        for n, entry in enumerate(entries, 1):
            assert not entry.get("unsupported")
            route = ModuleRoute(module=mid, mission=n, stage="AUTO", mode="prts")
            pool, rule = rules.maps(route, p)
            assert pool == [entry.get("stage", "1-7")] and rule == entry
            if "navigation" in entry:
                assert_compiles(route, pool[0], rule, p)
                info = rules.index()["stages"][pool[0]]
                assert entry["stage_id"] == info["id"] and info["title"] and info["zone"]
                counts[info["kind"]] += 1
                maps.add(pool[0])
                assert entry["navigation"]["cost"] == info["cost"]
                assert (
                    rules.navigation(
                        route.model_copy(update={"stage": pool[0], "mode": "proxy"}), p
                    )
                    == info
                )
                with pytest.raises(ValueError):
                    rules.maps(route, DailyPolicy())
            if entry.get("form") and "skills" in entry:
                assert_compiles(route, pool[0], rule, p)
                assert entry["skills"] == [2]
                counts["skill"] += 1
    assert counts == {"intermezzi": 43, "side": 130, "special": 2, "skill": 2}
    assert len(maps) == 126
    assert {code for code in maps if rules.index()["stages"][code]["cost"] == 0} == {
        "OF-3",
        "OF-5",
        "OF-7",
        "OF-8",
    }


@pytest.mark.parametrize(
    "kw",
    [
        {"module_stage_kinds": ["side", "side"]},
        {"module_stage_kinds": ["activity"]},
        {"module_nav_swipes": 0},
        {"module_nav_swipes": 17},
        {"module_allow_ex": 1},
        {"module_allow_zero_cost": "yes"},
        {"module_nav_recent": 1},
        {"module_fill_role": 1},
        {"module_stage_pool": ["DM-3"]},
        {"module_routes": [pilot.ROUTE | {"stage": "DM-3"}]},
    ],
)
def test_config_blocks_unbounded_and_unrelated_routes(kw):
    with pytest.raises(ValidationError):
        DailyPolicy(**kw)


@pytest.mark.parametrize("suffix, role", [("amiya2", "guard"), ("amiya3", "medic")])
def test_patch_uses_correct_profession_and_skill(suffix, role):
    route = ModuleRoute(module="uniequip_002_" + suffix, mission=1, stage="1-7", mode="prts")
    own = op.MASTER | {"id": "char_002_amiya", "name": "阿米娅", "level": 60, "skills": [3, 3, 3]}
    box = jobs.roster([own])

    def match(fill, unit):
        p = DailyPolicy(module_fill_role=fill)
        rule = rules.maps(route, p)[1]
        data = {
            "stage_name": "1-7",
            "opers": [{"name": "阿米娅", "skill": 2} | unit],
            "actions": [pilot.DEPLOY | {"name": "阿米娅"}],
        }
        return jobs.select(
            [{"id": 22, "verified": True, "content": data}], route, "阿米娅", box, p, None, rule
        )

    assert not match(False, {})
    assert not match(True, {"role": "caster"})
    assert not match(True, {"skill": 1})
    assert not match(True, {"requirements": {"skill_mastery": 1}})
    assert match(False, {"role": role.upper()})["content"]["opers"][0]["role"] == role
    assert match(True, {})["content"]["opers"][0]["role"] == role
    box["阿米娅"]["currentTmpl"] = "char_002_amiya"
    assert not match(True, {"role": role})


def story(tmp_path, monkeypatch, suffix, *, mode="prts", grants=None, mismatch=False):
    d = mat.device.__wrapped__(tmp_path, monkeypatch)
    mid = "uniequip_" + suffix
    spec = modules.catalog()[mid]
    stage = rules.conditions(mid)[1]["stage"]
    info = rules.index()["stages"][stage]
    cid = spec["operator"]
    name = catalog()["operators"][cid]["name"]
    d.queries, d.started = [], []

    def fetch(url):
        d.queries.append(url)
        sid = info["id"]
        if url.endswith("/level"):
            return {
                "data": [
                    {"cat_three": stage, "stage_id": sid + "#f#"},
                    {"cat_three": stage, "stage_id": "other" if mismatch else sid},
                ]
            }
        assert f"levelKeyword={sid}&" in url
        content = {
            "stage_name": stage,
            "opers": [{"name": name, "skill": 2}],
            "actions": [pilot.DEPLOY | {"name": name}],
        }
        return {"data": {"data": [pilot.ROW | {"content": content}]}}

    def start(session, code, recheck, *, job_data, formation_index, submit):
        assert code == stage and not session.pending
        recheck()
        submit()
        assert session.pending
        d.started.append(json.loads(job_data))
        d.tap_px(777, 333)

    monkeypatch.setattr(prts, "_level_cache", {"at": 0, "list": []})
    monkeypatch.setattr(jobs, "_fetch", fetch)
    monkeypatch.setattr(copilot, "run_copilot", start)
    route = {
        "module": mid,
        "mission": 2,
        "mode": mode,
        "stage": stage if mode == "proxy" else "AUTO",
    }
    cfg = mat.setup(
        tmp_path,
        stages=[mat.stage("1-7", 6, "30024")],
        material_farm=False,
        material_mode="modules",
        material_goals=[],
        module_training=True,
        module_actions=["mission"],
        module_routes=[route],
        **(GRANTS | (grants or {})),
    )
    a = cfg.accounts[0]
    root = Path(a.maa_dir)
    (root / "MaaCore.dll").touch()
    combat.SAMPLES["01@EnterEpisodeNew"].save(
        root / "resource/template/StageNavigation/Episode/08@EnterEpisodeNew.png"
    )
    tr.export(cfg, op=op.MASTER | {"level": 60, "id": cid, "name": name, "modules": {mid: 0}})
    mod.save(cfg, [mod.GOAL | {"module": mid}])
    monkeypatch.setattr(mod, "CODE", spec["code"])
    monkeypatch.setattr(mod, "NAME", name)
    return d, cfg, stage, info


def screens(stage, info, *, proxy=False, wrong_price=False):
    def read(progress):
        pages = mod.inspect()
        for line in pages[-1].lines:
            if line["text"] == "任务2:已完成":
                line["text"] = f"任务2:三星通关{stage}({progress}/1)"
        return pages

    def detail(n, *extra):
        switch = [("突袭模式", 95, 655)] if info["advanced"] else []
        return combat.detail(n, *extra, *switch, stage=stage, cost=info["cost"] + int(wrong_price))

    after = 35 - info["cost"]
    team = tr.page("本次行动配置不可更改", stage, (mod.NAME, 435, 211), ("开始行动", 1100, 515))
    if proxy:
        run = [detail(35), team, battle.settled(stage), detail(after)]
    else:
        entry = detail(35, "代理指挥未解锁")
        entry.image.paste("black", (1045, 571, 1240, 616))
        run = [
            entry,
            battle.frame("快捷编队", stage, ("开始行动", 1100, 514)),
            battle.settled(stage),
            detail(after),
            team,
            detail(after),
        ]
    path = [combat.recent(35, stage)]
    if stage == "DM-EX-1":
        path = [
            battle.frame(("曲谱", 300, 660)),
            battle.frame(("乐章收录", 1110, 91)),
            battle.frame("曲谱", (info["title"], 620, 240)),
            battle.frame((info["title"], 800, 140), ("前往章节", 1100, 605)),
            battle.frame(("DM-3", 300, 270), (info["zone"], 450, 585)),
            battle.frame((stage, 621, 385)),
        ]
    return [
        op.home(),
        *read(0),
        op.home(),
        *path,
        *run,
        combat.menu(),
        op.home(),
        *read(1),
        op.home(),
    ]


@pytest.mark.parametrize(
    "suffix, mode",
    [
        ("003_lisa", "prts"),
        ("002_aroma", "prts"),
        ("002_amgoat", "prts"),
        ("002_wintim", "prts"),
        ("002_almond", "prts"),
        ("002_amgoat", "proxy"),
        ("003_mostma", "proxy"),
    ],
)
def test_extended_preview_claim_and_result(tmp_path, monkeypatch, suffix, mode):
    d, cfg, stage, info = story(tmp_path, monkeypatch, suffix, mode=mode)
    d.frames = screens(stage, info, proxy=mode == "proxy")
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"], plan["actions"]
        assert info["title"] in str(plan["actions"][0]["targets"]) and not d.taps
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert len(d.started) == int(mode == "prts")
        assert len(d.queries) == (2 if mode == "prts" else 0)
        report = client.get("/api/accounts/fixture/briefing").json()
        usage = report["daily"]["usage"]
        assert usage["module_runs"] == 1 and usage["combat"]["spent"] == info["cost"]
        receipt = Ledger(Path(cfg.data_dir)).training_history(cfg.accounts[0], step=policy.STEP)[0]
        f, e = json.loads(receipt["facts"]), json.loads(receipt["evidence"])
        assert policy.settled(receipt["target"], f, e)
        assert e["stage_id"] == info["id"] and f["navigation"] == info
        assert not policy.settled(receipt["target"], f, e | {"stage_id": "wrong"})
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize(
    "suffix,grants,mode",
    [
        ("003_lisa", {"module_allow_ex": False}, "prts"),
        ("002_aroma", {"module_allow_ex": False}, "proxy"),
        ("002_amgoat", {"module_allow_zero_cost": False}, "proxy"),
        ("002_wintim", {"module_stage_kinds": ["side"]}, "prts"),
        ("002_almond", {"sanity_cost_limit": 1}, "prts"),
    ],
)
def test_no_grant_stops_before_query(tmp_path, monkeypatch, suffix, grants, mode):
    d, cfg, *_ = story(tmp_path, monkeypatch, suffix, grants=grants, mode=mode)
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        assert not d.queries and not d.taps


def test_catalog_id_mismatch_never_fetches_a_job(tmp_path, monkeypatch):
    d, cfg, *_ = story(tmp_path, monkeypatch, "002_amgoat", mismatch=True)
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        assert len(d.queries) == 1 and not d.taps


def test_no_zero_cost_inference_or_reserve_bypass(tmp_path, monkeypatch):
    d, cfg, stage, info = story(tmp_path, monkeypatch, "002_amgoat")
    p = cfg.accounts[0].autopilot.daily
    p.sanity_reserve = 12
    assert not policy.affordable(p, stage, 11, 0)
    assert not policy.affordable(p, "1-7", 35, 0)
    d.frames = screens(stage, info, wrong_price=True)
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] != "completed" and not d.started
