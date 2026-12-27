"""Synthetic PRTS responses, formation screens, receipts and intercepted worker handshakes."""

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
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
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy, ModuleRoute
from core.planners import prts
from core.planners.monthly_card import game_date

ROUTE = mod.ROUTE | {"mode": "prts", "skill": 2}
UNIT = {"name": mod.NAME, "skill": 2, "requirements": {"elite": 2, "level": 60, "skill_level": 7}}
DEPLOY = {"type": "Deploy", "name": "先锋组", "location": [3, 4], "direction": "Left"}
JOB = {
    "stage_name": "1-7",
    "groups": [{"name": "先锋组", "opers": [{"name": "缺失"}, UNIT]}],
    "actions": [DEPLOY, {"type": "Skill", "name": "先锋组"}],
}
ROW = {"id": 101, "content": JOB, "not_enough_rating": False}


@pytest.fixture
def device(tmp_path, monkeypatch):
    d = mat.device.__wrapped__(tmp_path, monkeypatch)
    d.queries, d.started, d.rows = [], [], [ROW]

    def fetch(url):
        d.queries.append(url)
        if url.endswith("/arknights/level"):
            return {
                "data": [
                    {"cat_three": "1-7", "stage_id": "main_01-07#f#"},
                    {"cat_three": "1-7", "stage_id": "main_01-07"},
                ]
            }
        assert "levelKeyword=main_01-07&" in url
        return {"data": {"data": d.rows}}

    def start(s, stage, recheck, *, job_data, formation_index, submit):
        assert stage == "1-7" and not s.pending
        recheck()
        submit()
        assert s.pending
        d.started.append((json.loads(job_data), formation_index))
        d.tap_px(777, 333)  # Synthetic transition made by the fake worker.

    monkeypatch.setattr(prts, "_level_cache", {"at": 0, "list": []})
    monkeypatch.setattr(jobs, "_fetch", fetch)
    monkeypatch.setattr(copilot, "run_copilot", start)
    return d


def setup(tmp_path, route=ROUTE, actions=("mission",), **kw):
    cfg = mod.setup(tmp_path, actions=actions, module_routes=[route], **kw)
    (Path(cfg.accounts[0].maa_dir) / "MaaCore.dll").touch()
    return cfg


def screens(after="1/1", before="0/1", replace=False):
    entry = combat.detail(35, *(("代理指挥未解锁",) if not replace else ()))
    entry.image.paste("black", (1045, 571, 1240, 616))
    result = battle.settled("1-7")
    if replace:
        result.lines.extend(battle.frame(("覆盖代理指挥记录", 802, 392)).lines)
    return [
        op.home(),
        *mod.inspect(0, before),
        op.home(),
        combat.recent(35),
        entry,
        battle.frame("快捷编队", "1-7", ("开始行动", 1100, 514)),
        result,
        combat.detail(29),
        tr.page("本次行动配置不可更改", "1-7", (mod.NAME, 435, 211), ("开始行动", 1100, 515)),
        combat.detail(29),
        combat.menu(),
        op.home(),
        *mod.inspect(0, after),
        op.home(),
    ]


@pytest.mark.parametrize("mode", ["daily", "now", "timed", "replace"])
def test_generate_and_unlock(tmp_path, device, mode, monkeypatch):
    replace = mode == "replace"
    cfg = setup(
        tmp_path, ROUTE | {"mode": "replace" if replace else "prts"}, mod.FULL, module_prts_slot=3
    )
    device.frames = [*screens(replace=replace), *mod.advance()]
    with live.client_for(tmp_path, cfg) as client:
        client.get("/api/accounts/fixture/briefing")
        assert not device.queries
        if mode == "daily":
            plan = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
        else:
            plan = rot.preview(client, "timed" if mode == "timed" else "now")
        row = plan["actions"][0]
        assert plan["executable_actions"], row
        assert "#101" in str(row["targets"]) and mod.NAME in str(row["targets"])
        assert "actions" not in str(row["targets"]) and not device.started and not device.taps
        assert all(live.UID not in u and mod.NAME not in u for u in device.queries)
        device.rows = []
        if mode == "timed":
            assert (
                live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 202
            )
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        elif mode == "daily":
            result = combat.submit(client, plan)
        else:
            result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert len(device.queries) == 2 and len(device.started) == 1
        job, slot = device.started[0]
        assert slot == 3 and job["opers"] == [UNIT] and "groups" not in job
        assert all(a["name"] == mod.NAME for a in job["actions"])
        assert ((802, 392) in device.taps) == replace
        assert (1100, 515) not in device.taps
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert u["module_runs"] == u["module_prts_runs"] == 1 and u["combat"]["spent"] == 6


def test_reuse_verified_locked_replay(tmp_path, device):
    cfg = setup(tmp_path, module_mission_runs=3)
    device.frames = [*screens("1/2", "0/2"), *mod.replay("1/2", "2/2")]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert len(device.started) == device.taps.count((1100, 515)) == 1
        assert not rot.preview(client)["executable_actions"]
        assert len(device.queries) == 2


@pytest.mark.parametrize(
    "issue",
    [
        "missing",
        "wrong_map",
        "not_deployed",
        "unverified",
        "duplicate",
        "wrong_skill",
        "overlevel",
        "mastery",
        "module",
        "potential",
        "unsafe",
        "raid",
        "unknown",
        "team",
        "duplicate_key",
        "pin",
        "offline",
        "native",
        "invalid",
    ],
)
def test_no_unapproved_worker(tmp_path, device, issue, monkeypatch):
    cfg = setup(tmp_path, ROUTE | {"job_id": 777 if issue == "pin" else 0}, module_prts_team=1)
    changes = {
        "wrong_map": {"stage_name": "1-8"},
        "not_deployed": {"actions": [{"type": "SkillDaemon"}]},
        "duplicate": {"opers": [UNIT]},
        "unsafe": {"actions": [DEPLOY, {"type": "Click"}]},
        "raid": {"difficulty": 2},
        "unknown": {"support_unit_usage": 1},
        "team": {"opers": [{"name": "其他"}]},
    }
    units = {
        "missing": {"name": "未持有"},
        "wrong_skill": {"skill": 1},
        "overlevel": {"requirements": {"level": 61}},
        "mastery": {"requirements": {"skill_level": 8}},
        "module": {"requirements": {"module": 1}},
        "potential": {"requirements": {"potential": 2}},
    }
    job = JOB | changes.get(issue, {})
    if issue in units:
        job["groups"] = [{"name": "先锋组", "opers": [UNIT | units[issue]]}]
    device.rows = [ROW | {"content": job, "not_enough_rating": issue == "unverified"}]
    if issue == "duplicate_key":
        device.rows[0]["content"] = '{"stage_name":"1-8",' + json.dumps(JOB)[1:]
    if issue == "offline":
        monkeypatch.setattr(jobs, "_fetch", Mock(side_effect=OSError("offline")))
    if issue == "invalid":
        device.rows = [{"id": 8, "content": None}]
    if issue == "native":
        (Path(cfg.accounts[0].maa_dir) / "MaaCore.dll").unlink()
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["executable_actions"] and "PRTS" in plan["actions"][0]["blocked_reason"]
        assert not device.started and not device.taps


@pytest.mark.parametrize(
    "issue",
    [
        "existing",
        "stage",
        "locked",
        "wrong_team",
        "stars",
        "after",
        "overwrite",
        "lost",
        "wrong_uid",
    ],
)
def test_do_not_overwrite_or_replay(tmp_path, device, issue):
    cfg = setup(tmp_path, ROUTE | {"mode": "replace" if issue == "lost" else "prts"})
    frames = screens()
    if issue in ("existing", "lost"):
        frames[7] = combat.detail(35)
        frames[7].image.paste("black", (1045, 571, 1240, 616))
    if issue == "stage":
        frames[8].lines[1]["text"] = "1-9"
    if issue == "locked":
        frames[8] = battle.squad()
    if issue == "wrong_team":
        frames[11].lines[2]["text"] = "其他"
    if issue == "stars":
        frames[9] = battle.settled("1-7", 2)
    if issue == "after":
        frames[10] = combat.detail(28)
    if issue == "overwrite":
        frames[9].lines.extend(battle.frame(("覆盖代理指挥记录", 802, 392)).lines)
    if issue == "wrong_uid":
        frames[-1] = tr.reward.home(uid="99999998")
    device.frames = frames
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        if issue in ("existing", "stage", "locked"):
            assert not device.started and result["state"] not in ("completed", "pending")
        else:
            assert result["state"] == "pending", result["results"]
            assert not rot.preview(client)["executable_actions"] and len(device.started) == 1
        assert (802, 392) not in device.taps and (1100, 515) not in device.taps


@pytest.mark.parametrize("issue", ["tamper", "removed", "roster"])
def test_review_binding(tmp_path, device, issue):
    cfg = setup(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        path = next((Path(cfg.data_dir) / "state/module_jobs").glob("*.json"))
        if issue == "tamper":
            data = json.loads(path.read_bytes())
            next(iter(data["jobs"].values()))["content"]["actions"][0]["direction"] = "Right"
            path.write_text(json.dumps(data), encoding="utf8")
        elif issue == "removed":
            path.unlink()
        else:
            folder = tr.resolve_account_dir(cfg.accounts[0], Path(cfg.data_dir))
            path = folder / "latest_OperBoxData.json"
            data = json.loads(path.read_bytes())
            data["own_opers"].append({"name": "其他"})
            path.write_text(json.dumps(data))
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        assert not device.taps and not device.started and len(device.queries) == 2


def test_cross_day_cannot_dispatch(tmp_path, device, monkeypatch):
    cfg = setup(tmp_path)
    cfg.rotation.times = ["04:00"]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "timed")
        assert live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 202
        timer = client.app.state.rotation_timer
        monkeypatch.setattr(
            rot.rotation, "utc_now", lambda: datetime.fromisoformat(timer.grant.slots[0])
        )
        timer.tick(timer.grant)
        assert not device.taps and not device.started and not timer.grant


def test_no_progress_stalls_and_no_remote_retry(tmp_path, device):
    cfg = setup(tmp_path, module_mission_runs=5, module_prts_runs=3)
    device.frames = screens("0/2", "0/2")
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed" and len(device.started) == 1
        assert not rot.preview(client)["executable_actions"] and len(device.queries) == 2
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert usage["module_stalled"] and usage["combat"]["spent"] == 6


def test_group_resolution_and_ranking(tmp_path, device):
    cfg = setup(tmp_path, module_prts_verified=False)
    p = cfg.accounts[0].autopilot.daily
    box = jobs.roster([op.MASTER | {"level": 60, "skills": [0, 3]}])
    box["另一个"] = box[mod.NAME]
    other = {"name": "另一个", "skill": 1}
    unit = UNIT | {"requirements": {"module": -1, "skill_level": 10}}
    job = JOB | {
        "difficulty": 1,
        "minimum_required": "v6.7.0",
        "groups": [
            {"name": "先锋组", "opers": [other, unit]},
            {"name": "第二组", "opers": [other]},
        ],
    }
    selected = jobs.select(
        [{"id": 2, "content": JOB, "verified": False}, {"id": 3, "content": job, "verified": True}],
        p.module_routes[0],
        mod.NAME,
        box,
        p,
        None,
    )
    assert selected["id"] == 3 and selected["content"]["opers"] == [unit, other]
    assert jobs._assign({"a": {"A": 1}, "b": {"B": 1, "C": 1}, "c": {"B": 1}}, "A", {"a"}) == {
        "a": "A",
        "b": "C",
        "c": "B",
    }


@pytest.mark.parametrize(
    "field", ["method", "job_id", "slot", "overwrite", "sha256", "team", "mission"]
)
def test_forged_claim_rejected_inside_ledger(tmp_path, device, field):
    cfg = setup(tmp_path)
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    state = policy.prepare(account, data, refresh=True)
    job = state["jobs"][0]
    meta = next(iter(state["copilots"].values()))[0]
    facts = {
        "job": job,
        "templates": state["digest"],
        "game_day": game_date(),
        "name": mod.NAME,
        "code": mod.CODE,
        "trust": 120,
        "current": 0,
        "quantity": 1,
        "before": 35,
        "sanity": 6,
        "cost": 0,
        "kind": "mission",
        "stage": "1-7",
        "mission": 1,
        "squad": mod.NAME,
        "previous": "empty",
        "method": "copilot",
        "difficulty": "normal",
        "copilot": meta.copy(),
        "progress": [[0, 1], [1, 1]],
    }
    target = policy.title(job, "mission", 1, "1-7")
    assert policy.check(state, account.autopilot.daily, target, facts)
    if field == "method":
        facts["method"] = "auto_deploy"
    elif field == "mission":
        facts["mission"] = 2
    elif field == "overwrite":
        facts["previous"] = "existing"
    else:
        facts["copilot"]["id" if field == "job_id" else field] = 123
    with pytest.raises(SafetyViolationError):
        Ledger(data).claim(account, policy.STEP, target, facts)
    assert len(device.queries) == 2


def test_strict_settings_and_native_params(tmp_path):
    assert ModuleRoute(**mod.ROUTE).mode == "proxy"
    for kw in (
        {"module_prts_runs": 0},
        {"module_prts_verified": 0},
        {"module_prts_pages": 5},
        {"module_prts_team": 13},
        {"module_prts_slot": False},
    ):
        with pytest.raises(ValidationError):
            DailyPolicy(**kw)
    for kw in ({"mode": "auto"}, {"mode": "proxy"}, {"job_id": -1}, {"skill": 4}):
        with pytest.raises(ValidationError):
            ModuleRoute(**(ROUTE | kw))
    core, pipe = Mock(), Mock()
    core.AsstAppendTask.return_value = 1
    core.AsstRunning.return_value = False
    pipe.recv_bytes.return_value = b"start"
    copilot._drive_core(core, pipe, tmp_path, tmp_path, "fake", "test", 4)
    params = json.loads(core.AsstAppendTask.call_args.args[-1])
    assert params["formation"] and params["formation_index"] == 4
    assert (
        not params["use_sanity_potion"]
        and not params["support_unit_usage"]
        and not params["add_trust"]
    )
    assert not params["ignore_requirements"] and params["loop_times"] == 1


def test_page_limit_pin_and_api_stays_off_by_default(tmp_path, device, monkeypatch):
    plain = mod.setup(tmp_path, actions=["mission"])
    with live.client_for(tmp_path, plain) as client:
        assert rot.preview(client)["executable_actions"] and not device.queries
    cfg = setup(tmp_path, ROUTE | {"job_id": 202}, module_prts_pages=2)
    monkeypatch.setattr(prts, "JOB_LIMIT", 1)
    query = jobs._fetch

    def fetch(url):
        result = query(url)
        if "page=2" in url:
            return {"data": {"data": [ROW | {"id": 202, "content": json.dumps(JOB)}]}}
        return result

    monkeypatch.setattr(jobs, "_fetch", fetch)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert "#202" in str(plan["actions"][0]["targets"])
        assert len(device.queries) == 3 and not device.taps


def test_recording_is_role_bound_across_runs(tmp_path, device):
    cfg = setup(tmp_path, module_mission_runs=3)
    device.frames = screens("1/2", "0/2")
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        data = Path(cfg.data_dir)
        account = cfg.accounts[0]
        state = policy.prepare(account, data)
        usage = Ledger(data).daily_usage(account, game_date())
        usage["module_prts_runs"] = 1
        assert not policy.actionable(state, account.autopilot.daily, usage)
        assert not policy.allowed(
            account.autopilot.daily,
            usage,
            "test",
            {
                "kind": "mission",
                "quantity": 1,
                "before": 35,
                "sanity": 6,
                "method": "copilot",
                "cost": 0,
            },
        )
        assert plan["executable_actions"]
        other = account.model_copy(deep=True)
        other.autopilot.expected_uid = "98765432"
        with pytest.raises(ValueError):
            policy.prepare(other, data)
        assert not device.taps


def test_single_worker_claim_then_replay_after_restart(tmp_path, device):
    cfg = setup(tmp_path, module_mission_runs=1)
    device.frames = screens("1/2", "0/2")
    with live.client_for(tmp_path, cfg) as client:
        assert mat.execute(client)["state"] == "completed"
        receipt = client.get("/api/accounts/fixture/briefing").json()["review"]["receipts"][0]
        assert receipt["facts"]["job_id"] == 101 and receipt["evidence"]["recorded"]
        assert "copilot" not in receipt["facts"]
    device.taps.clear()
    cfg.accounts[0].autopilot.daily.module_mission_runs = 2
    device.frames = [op.home(), *mod.replay("1/2", "2/2")]
    device.rows = []
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert "复用已核实代理" in str(plan["actions"][0]["targets"])
        assert mat.execute(client, plan)["state"] == "completed"
        assert len(device.started) == 1 and len(device.queries) == 2


def test_replace_turns_off_checked_proxy_before_formation(tmp_path, device):
    cfg = setup(tmp_path, ROUTE | {"mode": "replace"})
    device.frames = screens(replace=True)
    device.frames.insert(7, combat.detail(35))
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert device.taps.count((1120, 595)) == 1 and len(device.started) == 1
        receipt = client.get("/api/accounts/fixture/briefing").json()["review"]["receipts"][0]
        assert receipt["evidence"]["replaced"]


@pytest.mark.parametrize(
    "issue", ["ok", "wrong_id", "changed", "unsafe", "unrated", "no_deploy", "offline"]
)
def test_query_summary_is_not_an_executable_job(tmp_path, device, monkeypatch, issue):
    cfg = setup(tmp_path)
    index = Path(cfg.accounts[0].maa_dir) / "resource/Arknights-Tile-Pos/summary.json"
    index.parent.mkdir(exist_ok=True)
    index.write_text(json.dumps({"test": {"code": "1-7", "stageId": "main_01-07"}}))
    job = JOB | {"stage_name": "main_01-07"}
    summary = {k: v for k, v in job.items() if k != "actions"}
    device.rows = [
        ROW | {"id": 100, "content": {**summary, "groups": [], "opers": [{"name": "未持有"}]}},
        ROW | {"content": json.dumps(summary)},
    ]
    query = jobs._fetch

    def fetch(url):
        if "/copilot/get/" not in url:
            return query(url)
        device.queries.append(url)
        assert url.endswith("/101")
        if issue == "offline":
            raise TimeoutError
        doc = dict(job)
        if issue == "changed":
            doc["stage_name"] = "1-8"
        if issue == "unsafe":
            doc["actions"] = [DEPLOY, {"type": "Swipe"}]
        if issue == "no_deploy":
            doc["actions"] = [{"type": "SkillDaemon"}]
        return {
            "data": ROW
            | {
                "id": 999 if issue == "wrong_id" else 101,
                "not_enough_rating": issue == "unrated",
                "content": json.dumps(doc),
            }
        }

    monkeypatch.setattr(jobs, "_fetch", fetch)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not device.taps and not device.started
        if issue == "ok":
            assert plan["executable_actions"], plan["actions"]
            device.frames = screens()
            assert mat.execute(client, plan)["state"] == "completed"
            assert device.started[0][0]["stage_name"] == "main_01-07"
        else:
            assert not plan["executable_actions"]
        assert len(device.queries) == 3 and device.queries[-1].endswith("/copilot/get/101")
