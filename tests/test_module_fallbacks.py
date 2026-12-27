"""Exercise adaptive module jobs end to end with a fake worker, map and account."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
import test_module_adapt as adapt
import test_module_copilot as pilot
import test_module_daily as mod
import test_module_generate as terrain
import test_module_preparation as prep
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import copilot, module_jobs, module_policy
from core.automation.ledger import Ledger
from core.config import DailyPolicy

SWAP = {"source": "芬", "replacement": "香草"}
LOAN = "能天使"


@pytest.fixture
def device(tmp_path, monkeypatch):
    return pilot.device.__wrapped__(tmp_path, monkeypatch)


def row(name, number=101, stage="1-7"):
    units = [pilot.UNIT | {"name": mod.NAME}, {"name": name, "skill": 1}]
    return pilot.ROW | {
        "id": number,
        "content": {
            "stage_name": stage,
            "opers": units,
            "actions": [
                pilot.DEPLOY | {"name": u["name"], "location": [i, 3]} for i, u in enumerate(units)
            ],
        },
    }


def owned(cfg, *names):
    folder = tr.resolve_account_dir(cfg.accounts[0], Path(cfg.data_dir))
    path = folder / "latest_OperBoxData.json"
    doc = json.loads(path.read_bytes())
    doc["own_opers"].extend(adapt.roster(*names).values())
    path.write_text(json.dumps(doc), encoding="utf8")


def reviewed(cfg):
    return Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"][0]["facts"]


@pytest.mark.parametrize(
    "bad",
    [
        {"module_low_cost": 1},
        {"module_low_rarity": 2},
        {"module_substitute": "auto"},
        {"module_substitute": "manual"},
        {"module_substitute_limit": 7},
        {"module_substitutions": [SWAP, SWAP]},
        {"module_substitutions": [SWAP | {"source": "香草"}]},
        {"module_substitutions": [SWAP | {"replacement": "未知名字"}]},
        {"module_support": "true"},
        {"module_support_names": [""]},
        {"module_support_names": [LOAN, LOAN]},
        {"module_support_limit": 0},
        {"module_generate": 1},
        {"module_generate_limit": 21},
        {"module_generate_team": 13},
    ],
)
def test_strict(bad):
    with pytest.raises(ValidationError):
        DailyPolicy(**bad)


def test_worker_limits_loan_to_one_missing_member(tmp_path):
    core, pipe = Mock(), Mock()
    core.AsstAppendTask.return_value = 1
    core.AsstRunning.return_value = False
    pipe.recv_bytes.return_value = b"start"
    copilot._drive_core(core, pipe, tmp_path, tmp_path, "fake", "test", 4, support=LOAN)
    params = json.loads(core.AsstAppendTask.call_args.args[-1])
    assert params["support_unit_usage"] == 1 and "support_unit_name" not in params
    assert params["formation"] and params["formation_index"] == 4
    assert params["loop_times"] == 1 and not params["use_sanity_potion"]
    assert not params["ignore_requirements"] and not params["add_trust"]
    with pytest.raises(ValueError):
        copilot.run_copilot(Mock(step="event_clear"), "1-7", Mock(), support=LOAN)


def test_full_detail_can_demote_a_summary_to_a_loan(tmp_path, device, monkeypatch):
    cfg = pilot.setup(tmp_path, module_support=True)
    owned(cfg, "香草")
    summary = {
        "stage_name": "1-7",
        "groups": [
            {"name": "组一", "opers": [pilot.UNIT, {"name": LOAN, "skill": 1}]},
            {"name": "组二", "opers": [pilot.UNIT, {"name": "香草", "skill": 1}]},
        ],
    }
    device.rows = [pilot.ROW | {"content": summary}, row("香草", 102)]
    old = module_jobs._fetch

    def fetch(url):
        if url.endswith("/copilot/get/101"):
            device.queries.append(url)
            return {
                "data": pilot.ROW
                | {"content": summary | {"actions": [pilot.DEPLOY | {"name": "组二"}]}}
            }
        return old(url)

    monkeypatch.setattr(module_jobs, "_fetch", fetch)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"]
        assert "#102" in str(plan["actions"]) and "#101" not in str(plan["actions"])
        assert device.queries[-1].endswith("/101")


@pytest.mark.parametrize(
    "invalid", [{}, {"id": 123, "content": "not-json"}, {"id": 123, "content": {}}]
)
def test_invalid_public_page_is_not_a_generation_request(tmp_path, device, invalid):
    cfg = pilot.setup(tmp_path, module_generate=True)
    terrain.write_map(cfg.accounts[0].maa_dir)
    device.rows = [invalid]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["executable_actions"] and not device.started and not device.taps


@pytest.mark.parametrize("mode", ["manual", "similar", "low"])
def test_owned_preferred_and_replacements_bound(tmp_path, device, mode):
    cfg = pilot.setup(
        tmp_path,
        module_low_cost=True,
        module_support=True,
        module_substitute="off" if mode == "low" else mode,
        module_substitutions=[SWAP] if mode == "manual" else [],
    )
    owned(cfg, "香草", LOAN)
    device.rows = [row(LOAN, 100), row("芬" if mode != "low" else "香草")]
    device.frames = pilot.screens()
    device.frames[11].lines.extend(battle.frame(("香草", 590, 256)).lines)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and "#101" in str(plan["actions"]), plan["actions"]
        assert "香草" in str(plan["actions"]) and "合计" in str(plan["actions"])
        assert all("香草" not in u and "芬" not in u for u in device.queries)
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert prep.usage(client)["module_replacements"] == int(mode != "low")
    assert len(device.started) == 1
    job = device.started[0][0]
    assert job["opers"][-1]["name"] == job["actions"][-1]["name"] == "香草"
    f, e = prep.receipts(cfg)["mission"]
    assert e["recorded"] and not f["copilot"].get("support")
    if mode != "low":
        assert reviewed(cfg)["replacements"] == [["芬", "香草"]]
        state = {"recordings": {"1-7": f["copilot"]}}
        p = cfg.accounts[0].autopilot.daily
        route = p.module_routes[0]
        assert module_jobs.receipt(state, route, p)
        for edit in ({"module_substitute": "off"}, {"module_substitute_limit": 1}):
            assert not module_jobs.receipt(state, route, p.model_copy(update=edit))


def loan_worker(monkeypatch, d):
    def borrow(s, stage, recheck, *, job_data, formation_index, submit, support):
        assert support == LOAN and not s.pending
        assert json.loads(job_data)["opers"][-1]["name"] == support
        recheck()
        submit()
        assert s.pending
        d.started.append(stage)
        d.tap_px(777, 333)

    monkeypatch.setattr(copilot, "run_copilot", borrow)


@pytest.mark.parametrize("fault", ["", "unknown", "wrong", "overwrite", "bill", "missing_progress"])
def test_assist_never_saves_or_replays(tmp_path, device, monkeypatch, fault):
    cfg = pilot.setup(
        tmp_path,
        module_support=True,
        module_support_names=[LOAN],
        module_mission_runs=2,
        module_prts_runs=2,
    )
    loan_worker(monkeypatch, device)
    device.rows = [row(LOAN)]
    device.frames = pilot.screens("1/2", "0/2")
    if fault != "unknown":
        device.frames[9].lines.extend(battle.frame("本次使用助战干员，无法保存代理指挥").lines)
    if fault == "wrong":
        device.frames[9].lines.extend(battle.frame("助战干员：芬").lines)
    if fault == "overwrite":
        device.frames[9].lines.extend(battle.frame(("覆盖代理指挥记录", 802, 392)).lines)
    if fault == "bill":
        device.frames[10] = combat.detail(28)
    if fault == "missing_progress":
        device.frames[-2] = battle.frame("模组详情")
    del device.frames[11:13]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and f"借用助战 {LOAN}" in str(plan["actions"]), plan[
            "actions"
        ]
        result = mat.execute(client, plan)
        assert device.started == ["1-7"] and (802, 392) not in device.taps
        if fault:
            assert result["state"] == "pending", result["results"]
            assert not rot.preview(client)["executable_actions"]
            return
        assert result["state"] == "completed", result["results"]
        u = prep.usage(client)
        assert u["module_support_runs"] == u["module_prts_runs"] == 1 and u["combat"]["spent"] == 6
        assert not rot.preview(client)["executable_actions"]
    f, e = prep.receipts(cfg)["mission"]
    assert reviewed(cfg)["support"] == LOAN
    assert e["support_used"] and e["support_request"] == LOAN and not e["recorded"]
    assert "locked" not in e
    assert not module_policy.allowed(cfg.accounts[0].autopilot.daily, u, "test", f)
    for forged in (
        {"recorded": True},
        {"replaced": True},
        {"support_request": "芬"},
        {"support_used": False},
    ):
        assert not module_policy.settled(
            module_policy.title(f["job"], "mission", 1, "1-7"), f, e | forged
        )


@pytest.mark.parametrize(
    "issue", ["whitelist", "pin", "network", "ambiguous", "bad_map", "uncertain", "wrong_id"]
)
def test_no_unapproved_fallback(tmp_path, device, monkeypatch, issue):
    cfg = pilot.setup(
        tmp_path,
        pilot.ROUTE | {"job_id": 999 if issue == "pin" else 0},
        module_support=True,
        module_support_names=["芬"] if issue == "whitelist" else [],
        module_generate=issue not in ("whitelist", "uncertain"),
    )
    device.rows = [row(LOAN)] if issue in ("whitelist", "uncertain") else []
    if issue == "uncertain":
        owned(cfg, LOAN)
        owned(cfg, LOAN)
    if issue != "bad_map":
        terrain.write_map(cfg.accounts[0].maa_dir)
    if issue == "network":
        monkeypatch.setattr(module_jobs, "_fetch", Mock(side_effect=TimeoutError))
    if issue in ("ambiguous", "wrong_id"):
        ids = ("other",) if issue == "wrong_id" else ("main_01-07", "other")
        monkeypatch.setattr(
            module_jobs,
            "_fetch",
            lambda _: {"data": [{"cat_three": "1-7", "stage_id": sid} for sid in ids]},
        )
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["executable_actions"], plan["actions"]
        assert not device.started and not device.taps


@pytest.mark.parametrize("issue", ["", "cache", "terrain", "public", "ineligible"])
def test_local_plan_rebuilt_before_dispatch(tmp_path, device, issue):
    cfg = pilot.setup(tmp_path, module_generate=True, module_low_cost=True, module_generate_team=1)
    path = terrain.write_map(cfg.accounts[0].maa_dir)
    assert copilot._matches_stage("main_01-07", "1-7", cfg.accounts[0].maa_dir)
    device.rows = [pilot.ROW] if issue == "public" else [row(LOAN)] if issue == "ineligible" else []
    device.frames = pilot.screens()
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"], plan["actions"]
        generated = issue != "public"
        assert ("部署顺序" in str(plan["actions"])) == generated
        assert "PRTS #0" not in str(plan["actions"])
        if issue in ("cache", "terrain"):
            if issue == "cache":
                file = next((Path(cfg.data_dir) / "state/module_jobs").glob("*.json"))
                doc = json.loads(file.read_bytes())
                next(iter(doc["jobs"].values()))["content"]["actions"][0]["location"] = [4, 3]
                file.write_text(json.dumps(doc), encoding="utf8")
            else:
                path.write_text("{}", encoding="utf8")
            assert (
                live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 409
            )
            assert not device.started and not device.taps
            return
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        u = prep.usage(client)
        assert u["module_generated_runs"] == int(generated)
        assert u["module_prts_runs"] == 1 and u["combat"]["spent"] == 6
    assert len(device.started) == 1
    f, e = prep.receipts(cfg)["mission"]
    assert e["recorded"] and bool(f["copilot"].get("generated")) == generated
    assert ("job_id" in reviewed(cfg)) != generated
    if generated:
        assert reviewed(cfg)["generated"]
        assert not module_policy.allowed(cfg.accounts[0].autopilot.daily, u, "test", f)


@pytest.mark.parametrize("loan", [True, False])
def test_locked_parent_uses_same_grants(tmp_path, monkeypatch, loan):
    d, cfg, stage, frames = prep.push_setup(tmp_path, monkeypatch)
    account = cfg.accounts[0]
    p = account.autopilot.daily
    p.module_generate = not loan
    p.module_support = loan
    code = "DM-2"
    if not loan:
        owned(cfg, "芬")
    terrain.write_map(account.maa_dir, code)
    old = module_jobs._fetch

    def fetch(url):
        if "levelKeyword=act9d0_02&" in url:
            return {"data": {"data": [row(LOAN, 102, code)] if loan else []}}
        return old(url)

    monkeypatch.setattr(module_jobs, "_fetch", fetch)
    if loan:
        loan_worker(monkeypatch, d)
    entry = combat.detail(35, "代理指挥未解锁", "首通奖励未领取", stage=code, cost=9)
    entry.image.paste("black", (1045, 571, 1240, 616))
    result = battle.settled(code)
    extra = [
        tr.page(
            "本次行动配置不可更改",
            code,
            (mod.NAME, 435, 211),
            ("芬", 391, 322),
            ("开始行动", 1100, 515),
        ),
        combat.detail(26, stage=code, cost=9),
    ]
    if loan:
        result.lines.extend(battle.frame("助战干员：" + LOAN).lines)
        extra = []
    p.module_mission_runs = 1
    d.frames = [
        *prep.locked(frames, stage),
        combat.recent(35, code),
        entry,
        battle.frame("快捷编队", code, ("开始行动", 1100, 514)),
        result,
        combat.detail(26, stage=code, cost=9),
        *extra,
        combat.menu(),
        op.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"], plan["actions"]
        run = mat.execute(client, plan)
        assert run["state"] == "completed", run["results"]
        u = prep.usage(client)
        assert u["module_pushes"] == 1 and u["module_support_runs"] == int(loan)
        assert u["module_generated_runs"] == int(not loan)
        assert d.started == [code]
    f, e = prep.receipts(cfg)["prerequisite"]
    assert f["stage"] == code and e["recorded"] is not loan
