"""Full daily flow on synthetic level tables, simulated Copilot and generated screens."""

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
import test_module_copilot as pilot
import test_module_daily as mod
import test_module_fallbacks as fallback
import test_module_preparation as prep
import test_module_strategy as strategy
import test_module_waves as waves
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import copilot
from core.automation import module_forecast as fc
from core.automation import module_jobs as jobs
from core.automation import module_policy as policy
from core.config import DailyPolicy
from core.services import combat_stats

TEAM = ["芬", "蛇屠箱", "能天使", "克洛丝", "香草", "末药"]
GRANTS = {
    "module_wave_analysis": True,
    "module_generate": True,
    "module_complex": True,
    "module_optimize": True,
    "module_allow_air": True,
    "module_skill_timing": "burst",
    "module_mission_runs": 3,
    "module_prts_runs": 3,
    "module_generate_limit": 3,
}


def fixture_map(cfg, monkeypatch, code):
    entry = combat_stats.levels()[code]
    src = waves.level(code, entry["id"])
    # Enough time for the planner to gate some manual skills.
    src["waves"][1]["preDelay"] = 240
    page = src["mapData"]
    folder = Path(cfg.accounts[0].maa_dir) / "resource/Arknights-Tile-Pos"
    folder.mkdir(exist_ok=True, parents=True)
    name = entry["id"] + "-test.json"
    info = {"code": code, "stageId": entry["id"], "levelId": entry["path"], "width": 6, "height": 5}
    (folder / "overview.json").write_text(json.dumps({code: info | {"filename": name}}))

    def tile(i):
        raw = page["tiles"][i]
        return {"tileKey": raw["tileKey"], "buildableType": fc._BUILD[raw["buildableType"]]}

    data = info | {"tiles": [[tile(i) for i in row] for row in page["map"]]}
    path = folder / name
    path.write_text(json.dumps(data))
    samples = {**combat_stats.forecasts(), code: fc.extract(src, code, entry)}
    monkeypatch.setattr(combat_stats, "forecasts", lambda: samples)
    return path, src


def setup(tmp_path, monkeypatch, **kw):
    d = pilot.device.__wrapped__(tmp_path, monkeypatch)
    cfg = pilot.setup(tmp_path, **(GRANTS | kw))
    fallback.owned(cfg, *TEAM)
    d.rows = []
    d.tile, d.sample = fixture_map(cfg, monkeypatch, "1-7")
    return cfg, d


def winner():
    frames = pilot.screens()
    for i, name in enumerate(TEAM):
        frames[11].lines.extend(battle.frame((name, 226 + 88 * i, 410)).lines)
    return frames


@pytest.mark.parametrize(
    "bad",
    [
        {"module_wave_analysis": 1},
        {"module_complex": True},
        {"module_optimize": True},
        {"module_lane_limit": 0},
        {"module_lane_limit": 9},
        {"module_wave_limit": 21},
        {"module_allow_air": True},
        {"module_deploy": "any"},
        {"module_skill_timing": "manual"},
        {"module_skill_lead": 11},
        {"module_optimize_limit": 4},
        {"module_optimize_limit": False},
    ],
)
def test_explicit_limits(bad):
    with pytest.raises(ValidationError):
        DailyPolicy(**bad)


@pytest.mark.parametrize("mode", ["now", "daily", "timed"])
def test_verified_defeat_runs_another_sealed_plan_and_saves_replay(tmp_path, monkeypatch, mode):
    cfg, d = setup(tmp_path, monkeypatch)
    d.frames = [*strategy.lost(), *winner()[1:]]
    with live.client_for(tmp_path, cfg) as client:
        plan = (
            client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            if mode == "daily"
            else rot.preview(client, mode)
        )
        lines = str(plan["actions"][0]["targets"])
        assert plan["executable_actions"], plan["actions"]
        assert all(
            w in lines
            for w in ("3 条路线", "2 波", "防线", "空中 1", "战败优化候选", "≥", "就绪释放")
        )
        assert not d.taps and not d.started
        monkeypatch.setattr(jobs, "_fetch", Mock(side_effect=AssertionError))
        monkeypatch.setattr(fc, "_fetch", Mock(side_effect=AssertionError))
        if mode == "timed":
            assert (
                live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 202
            )
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            run = live.completed(client)
        elif mode == "daily":
            run = combat.submit(client, plan)
        else:
            run = mat.execute(client, plan)
        assert run["state"] == "completed", run["results"]
        assert len(d.started) == 2 and jobs.strategy(d.started[0][0]) != jobs.strategy(
            d.started[1][0]
        )
        report = client.get("/api/accounts/fixture/briefing").json()
        u = report["daily"]["usage"]
        assert (
            u["module_runs"]
            == u["module_prts_runs"]
            == u["module_generated_runs"]
            == u["module_complex_runs"]
            == 2
        )
        assert u["module_optimized_runs"] == u["module_failures"] == 1
        assert u["combat"]["spent"] == 6
        last, first = report["review"]["receipts"]
        assert first["evidence"]["failure"] == "defeat" and last["evidence"]["recorded"]
        assert first["facts"]["variant"] == 0 and last["facts"]["variant"] > 0
        assert all(last["facts"][k] for k in ("complex", "routes", "waves", "deployment"))
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize(
    "issue",
    ["refund", "unknown", "stalled", "quota", "exhausted", "rejected", "wrong_stage", "disabled"],
)
def test_only_verified_defeat_can_optimize(tmp_path, monkeypatch, issue):
    cfg, d = setup(
        tmp_path,
        monkeypatch,
        module_generate_limit=1 if issue == "quota" else 3,
        module_optimize=issue != "disabled",
    )
    d.frames = strategy.lost()
    if issue == "refund":
        d.frames[10] = combat.detail(29)
    if issue == "unknown":
        d.frames[9] = battle.frame("作战失败")
    if issue == "wrong_stage":
        d.frames = strategy.lost(stage="1-8")
    if issue == "stalled":
        d.frames = winner()
        d.frames[-2] = mod.inspect(0, "0/1")[-1]
    if issue == "exhausted":
        d.frames.extend(strategy.lost()[1:])
    if issue == "rejected":
        d.frames[8] = tr.page("快捷编队", "1-7", ("开始行动", 1100, 514))
        del d.frames[9]
        monkeypatch.setattr(
            copilot, "run_copilot", Mock(side_effect=copilot.JobRejected("fixture"))
        )
    with live.client_for(tmp_path, cfg) as client:
        run = mat.execute(client)
        if issue in ("refund", "unknown", "wrong_stage"):
            assert run["state"] == "pending", run["results"]
        else:
            assert run["state"] == ("completed" if issue == "stalled" else "partial"), run[
                "results"
            ]
            assert prep.usage(client)["module_optimized_runs"] == int(issue == "exhausted")
        assert len(d.started) == (0 if issue == "rejected" else 2 if issue == "exhausted" else 1)
        assert not rot.preview(client)["executable_actions"]


@pytest.mark.parametrize(
    "label,killed,mode", [("0/7", 0, "defense"), ("6/7", 6, "rush"), ("6/9", None, "defense")]
)
def test_replan_by_confirmed_defeat_counts(tmp_path, monkeypatch, label, killed, mode):
    cfg, d = setup(tmp_path, monkeypatch)
    first = strategy.lost()
    first[9].lines.extend(battle.frame(f"歼灭数 {label}").lines)
    d.frames = [*first, *winner()[1:]]
    with live.client_for(tmp_path, cfg) as client:
        run = mat.execute(client)
        assert run["state"] == "completed", run["results"]
        last, first = client.get("/api/accounts/fixture/briefing").json()["review"]["receipts"]
        assert first["facts"]["enemy_total"] == 7
        assert first["evidence"].get("defeated_enemies") == killed
        assert last["facts"]["deployment"] == mode
        assert len(d.started) == 2


def test_second_optimization_skips_already_tried_strategies(tmp_path, monkeypatch):
    cfg, d = setup(tmp_path, monkeypatch, module_optimize_limit=2)
    first = strategy.lost()
    first[9].lines.extend(battle.frame("击杀数 6/7").lines)
    d.frames = [*first, *strategy.lost()[1:], *winner()[1:]]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert len({jobs.strategy(j) for j, _ in d.started}) == len(d.started) == 3
        receipts = client.get("/api/accounts/fixture/briefing").json()["review"]["receipts"]
        assert [r["facts"]["deployment"] for r in receipts] == ["defense", "rush", "balanced"]


@pytest.mark.parametrize("changed", [False, True])
def test_fresh_run_after_defeat_is_bound_to_reviewed_family(tmp_path, monkeypatch, changed):
    cfg, d = setup(tmp_path, monkeypatch)
    cfg.safety.max_actions_per_run = 1
    d.frames = strategy.lost()
    d.frames[9].lines.extend(battle.frame("歼灭数 6/7").lines)
    with live.client_for(tmp_path, cfg) as client:
        mat.execute(client)
        assert prep.usage(client)["module_failures"] == len(d.started) == 1
    if changed:
        cfg.accounts[0].autopilot.daily.module_deploy = "defense"
    d.frames.extend(winner()[1:])
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        if changed:
            assert not plan["executable_actions"] and len(d.started) == 1
        else:
            assert plan["executable_actions"] and "本地优化方案 2" in str(plan["actions"])
            result = mat.execute(client, plan)
            assert result["state"] == "completed", result["results"]
            assert prep.usage(client)["module_optimized_runs"] == 1
            assert len({jobs.strategy(j) for j, _ in d.started}) == 2


@pytest.mark.parametrize("bad", ["tile", "action", "wave", "variant", "policy"])
def test_drift_revokes_all_before_navigation(tmp_path, monkeypatch, bad):
    cfg, d = setup(tmp_path, monkeypatch)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"], plan["actions"]
        cache = next((Path(cfg.data_dir) / "state/module_jobs").glob("*.json"))
        data = json.loads(cache.read_bytes())
        backup = next(iter(data["backups"].values()))[0]
        if bad == "tile":
            doc = json.loads(d.tile.read_bytes())
            doc["tiles"][0][0]["buildableType"] = 1
            d.tile.write_text(json.dumps(doc))
        if bad == "action":
            backup["content"]["actions"][0]["costs"] = 0
        if bad == "wave":
            data["forecasts"]["1-7"]["analysis"]["routes"][0]["count"] = 123
        if bad == "variant":
            first = next(iter(data["jobs"]))
            data["jobs"][first] = backup
        if bad == "policy":
            client.app.state.config.accounts[0].autopilot.daily.module_deploy = "rush"
        cache.write_text(json.dumps(data))
        assert live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 409
        assert not d.started and not d.taps


@pytest.mark.parametrize(
    "kw",
    [
        {"module_lane_limit": 2},
        {"module_allow_air": False},
        {"module_wave_limit": 1},
        {"module_generate_team": 1},
    ],
)
def test_no_simple_fallback_around_tactical_limits(tmp_path, monkeypatch, kw):
    cfg, d = setup(tmp_path, monkeypatch, **kw)
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
        assert not d.taps and not d.started


def test_online_only_on_preview_and_public_job_wins(tmp_path, monkeypatch):
    cfg, d = setup(tmp_path, monkeypatch)
    d.rows = [pilot.ROW]
    d.frames = pilot.screens()
    fetch = Mock(return_value=d.sample)
    monkeypatch.setattr(combat_stats, "forecasts", dict)
    monkeypatch.setattr(fc, "_fetch", fetch)
    with live.client_for(tmp_path, cfg) as client:
        client.get("/api/accounts/fixture/briefing")
        assert not fetch.called
        plan = rot.preview(client)
        assert plan["executable_actions"] and "公开关卡资料" in str(plan["actions"])
        assert "#101" in str(plan["actions"]) and "本地优化方案" not in str(plan["actions"])
        assert fetch.call_count == 1 and fetch.call_args.args[0] == "obt/main/level_main_01-07"
        result = mat.execute(client, plan)
        assert result["state"] == "completed" and fetch.call_count == 1
        assert not prep.usage(client)["module_complex_runs"]


def test_no_public_level_never_invents_enemy_waves(tmp_path, monkeypatch):
    cfg, d = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(combat_stats, "forecasts", dict)
    monkeypatch.setattr(fc, "_fetch", Mock(side_effect=TimeoutError))
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"] and not d.started


def test_complex_parent_replans_without_claiming_clear_on_defeat(tmp_path, monkeypatch):
    d, cfg, stage, frames = prep.push_setup(tmp_path, monkeypatch)
    a = cfg.accounts[0]
    a.autopilot.daily = DailyPolicy(
        **(a.autopilot.daily.model_dump() | GRANTS | {"module_mission_runs": 2})
    )
    fallback.owned(cfg, *TEAM)
    code = "DM-2"
    fixture_map(cfg, monkeypatch, code)
    old = jobs._fetch
    monkeypatch.setattr(
        jobs,
        "_fetch",
        lambda url: {"data": {"data": []}} if "levelKeyword=act9d0_02&" in url else old(url),
    )
    monkeypatch.setattr(fc, "_fetch", Mock(side_effect=TimeoutError))

    def attempt(success):
        entry = combat.detail(35, "代理指挥未解锁", "未通关", stage=code, cost=9)
        entry.image.paste("black", (1045, 571, 1240, 616))
        team = tr.page("本次行动配置不可更改", code, (mod.NAME, 435, 211), ("开始行动", 1100, 515))
        for i, n in enumerate(TEAM):
            team.lines.extend(battle.frame((n, 226 + 88 * i, 410)).lines)
        end = (
            [
                battle.settled(code),
                combat.detail(26, stage=code, cost=9),
                team,
                combat.detail(26, stage=code, cost=9),
            ]
            if success
            else [
                battle.frame((code, 190, 75), "作战失败", ("返回关卡", 800, 551)),
                combat.detail(35, stage=code, cost=9),
            ]
        )
        return [
            *prep.locked(frames, stage),
            combat.recent(35, code),
            entry,
            battle.frame("快捷编队", code, ("开始行动", 1100, 514)),
            *end,
            combat.menu(),
            op.home(),
        ]

    d.frames = [*attempt(False), *attempt(True)[1:]]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and "本地优化方案" in str(plan["actions"]), plan[
            "actions"
        ]
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert d.started == [code, code]
        u = prep.usage(client)
        assert u["module_pushes"] == 2 and u["module_optimized_runs"] == u["module_failures"] == 1
        assert u["combat"]["spent"] == 9
        assert code in policy.snapshot(a, Path(cfg.data_dir))["cleared"]
