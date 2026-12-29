"""Combined growth budgets using saved plans and synthetic local exports only."""

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_growth_resources_daily as resources
import test_penguin_daily as penguin
import test_training_daily as regular
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, save_config
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services import growth_budget, plan_data
from core.services.modules import plan_file
from server.app import create_app

ACCOUNT = "/api/accounts/alpha"
BUDGET = ACCOUNT + "/growth-budget"
MODULE = "uniequip_002_mgllan"
LAP = {
    "name": "拉普兰德", "id": "char_140_whitew", "elite": 1, "level": 65,
    "skillLevel": 6, "skills": [0, 0],
}
MAG = {
    "name": "麦哲伦", "id": "char_248_mgllan", "elite": 2, "level": 60,
    "modules": {MODULE: 0},
}


def export(folder, filename, **fields):
    (folder / filename).write_text(json.dumps({"done": True, **fields}), encoding="utf8")


@pytest.fixture
def archive(tmp_path):
    folder = tmp_path / "isolated/accounts/alpha"
    folder.mkdir(parents=True)
    export(folder, "latest_OperBoxData.json", own_opers=[LAP, MAG])
    export(folder, "latest_DepotData.json", data={
        "4001": 260000, "2001": 50, "2002": 0, "2003": 0, "2004": 50,
        "30115": 4, "mod_unlock_token": 0,
    })
    return folder


@pytest.fixture
def client(tmp_path, archive, monkeypatch):
    reject = Mock(side_effect=AssertionError("budget must stay offline"))
    for target in (
        "subprocess.Popen", "socket.create_connection", "urllib.request.urlopen",
        "server.app.create_emulator_adapter", "server.app.sync_all_exports",
    ):
        monkeypatch.setattr(target, reject)
    cfg = AppConfig(
        data_dir=str(tmp_path / "isolated"),
        accounts=[
            AccountConfig(
                id=key, name=f"private-{key}", enabled=key != "disabled",
                maa_dir=None, emulator=EmulatorConfig(type="none"),
            )
            for key in ("alpha", "beta", "disabled")
        ],
    )
    path = save_config(cfg, tmp_path / "config.json")
    original = path.read_bytes()
    app = create_app(config_path=path, start_background_collector=False, release=True)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c
    assert path.read_bytes() == original
    assert not (app.state.data_dir / "state/autopilot.sqlite3").exists()
    reject.assert_not_called()


def save(client, kind, targets, reserve, **fields):
    url = f"{ACCOUNT}/{kind}"
    edit = {
        "account_id": "alpha", "revision": client.get(url).json()["revision"],
        "targets": targets, "reserve": reserve, **fields,
    }
    response = client.put(url, json=edit)
    assert response.status_code == 200, response.text
    return response.json()


def save_plans(client, *, mastery=1, priority=1, module_reserve=20000):
    goal = {
        "operator": LAP["id"], "priority": priority, "elite": 2,
        "level": 30, "skill": 7, "mastery": [0, mastery, 0],
    }
    training = save(client, "training", [goal], 50000, exp_reserve=20000, craft=False)
    steps = [
        {"module": MODULE, "priority": 1, "level": 1},
        {"module": MODULE, "priority": 4, "level": 3},
    ]
    modules = save(client, "modules", steps, module_reserve)
    return training, modules


def budget(client, **params):
    response = client.get(BUDGET, params=params)
    assert response.status_code == 200, response.text
    assert "private-alpha" not in response.text
    root = client.app.state.data_dir
    assert json.dumps(str(root), ensure_ascii=False)[1:-1] not in response.text
    assert root.as_posix() not in response.text
    return response.json()


def costs(report):
    rows = report.get("totals", report.get("materials"))
    return {row["id"]: row for row in rows}


def test_shared_stock_same_priority_and_read_only(client, tmp_path):
    training, modules = save_plans(client)
    assert costs(training)["4001"]["gap"] == 0
    assert costs(modules["steps"][0])["4001"]["gap"] == 0

    def files():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    original = files()
    result = budget(client, priority=1)
    assert result["account_id"] == "alpha"
    assert "schedule" not in result and "【按日培养计划】" not in result["checklist"]
    assert result["sources"]["depot"]["source"] == "maa_export"
    assert (result["reserve"], result["exp_reserve"]) == (50000, 20000)
    first, second = result["targets"]
    assert (first["kind"], second["kind"]) == ("training", "modules")
    assert costs(first)["4001"]["available"] == 210000
    assert costs(second)["4001"]["available"] == 9655
    assert costs(second)["4001"]["gap"] == 70345
    lmd = costs(result)["4001"]
    assert (lmd["training"], lmd["modules"]) == (200345, 80000)
    assert (lmd["required"], lmd["available"], lmd["gap"]) == (280345, 210000, 70345)
    exp = costs(result)["exp"]
    assert (exp["required"], exp["available"], exp["gap"]) == (96696, 90000, 6696)

    flipped = budget(client, priority=1, first="modules")
    first, second = flipped["targets"]
    assert (first["kind"], second["kind"]) == ("modules", "training")
    assert costs(first)["4001"]["gap"] == 0
    assert costs(second)["4001"]["available"] == 130000
    assert costs(second)["4001"]["gap"] == 70345
    assert costs(flipped)["4001"] == lmd
    assert files() == original


def test_priority_precedes_tie_break_and_module_steps_are_incremental(client):
    save_plans(client, priority=2, module_reserve=60000)
    assert [t["kind"] for t in budget(client, priority=1)["targets"]] == ["modules"]
    full = budget(client)
    assert full["reserve"] == 60000
    assert [(t["priority"], t["kind"]) for t in full["targets"]] == [
        (1, "modules"), (2, "training"), (4, "modules"),
    ]
    last = costs(full["targets"][-1])["4001"]
    assert (last["required"], last["available"], last["gap"]) == (220000, 0, 220000)
    assert costs(full)["4001"]["modules"] == 300000
    assert costs(full)["mod_unlock_token"]["required"] == 12


def test_unknown_stock_survives_recipe_expansion_and_partial_exp_export(client, archive):
    save_plans(client)
    export(archive, "latest_DepotData.json", data={
        "2001": 50, "2002": 0, "2004": 50, "mod_unlock_token": 0, "30115": 1.5,
    })
    result = budget(client, priority=1, craft=True)
    materials = costs(result)
    for key in ("exp", "4001", "30115", "30064"):
        assert materials[key]["available"] is None and materials[key]["gap"] is None
    assert materials["mod_unlock_token"]["available"] == 0
    assert materials["mod_unlock_token"]["gap"] == 4
    assert not any(target["jobs"] for target in result["targets"])


@pytest.mark.parametrize("first", ["training", "modules"])
def test_crafting_uses_remaining_stock_and_charges_recipe_once(client, archive, first):
    # Either plan fits the four units in stock. Together they need six.
    lap = {**LAP, "elite": 2, "level": 30, "skillLevel": 7, "skills": [0, 2]}
    export(archive, "latest_OperBoxData.json", own_opers=[lap, MAG])
    save_plans(client, mastery=3)
    direct = costs(budget(client, priority=1, first=first))["30115"]
    assert (direct["training"], direct["modules"], direct["gap"]) == (4, 2, 2)
    result = budget(client, priority=1, first=first, craft=True)
    earlier, later = result["targets"]
    assert not earlier["jobs"]
    assert [(job["name"], job["count"]) for job in later["jobs"]] == [("聚合剂", 2)]
    materials = costs(result)
    assert materials["30115"]["required"] == 4
    assert materials["4001"]["required"] == 80800
    for key in ("30014", "30044", "30054"):
        assert materials[key]["required"] == 2
        assert materials[key]["gap"] is None
    assert costs(budget(client, priority=1))["30115"] == direct


def test_missing_skill_and_module_level_are_marked_uncertain(client, archive):
    save_plans(client)
    lap = {**LAP, "skillLevel": None, "skills": None}
    export(archive, "latest_OperBoxData.json", own_opers=[lap, {**MAG, "modules": {}}])
    training, module = budget(client, priority=1)["targets"]
    assert training["warnings"] and module["warnings"]
    assert "3303" not in costs(training)


def test_checklist_matches_selected_scope_and_separates_unknowns(client, archive):
    save_plans(client)
    export(archive, "latest_DepotData.json", data={"4001": 260000, "30064": 2})
    result = budget(client, priority=1, first="modules")
    text = result["checklist"]
    assert "仅 P1 · 同档模组优先 · 按成品核算" in text
    known, unknown = text.split("【库存待核实】")
    assert "龙门币 · 缺 70,345" in known and "改量装置 · 缺 4" in known
    assert "作战记录经验" not in known
    assert "作战记录经验 · 需要 96,696，库存未知" in unknown
    assert "数据增补仪" not in text and "alpha" not in text
    assert "数据增补仪" in budget(client)["checklist"]
    expanded = budget(client, priority=1, craft=True)["checklist"]
    assert "含加工费" in expanded and "改量装置 × 4" in expanded
    assert "改量装置 · 缺" not in expanded
    assert "龙门币 · 缺 71,545" in expanded


def test_deadlines_follow_selected_priorities_and_order_without_authorization(client):
    deadline = "2099-06-11T16:35"
    save(client, "training", [regular.GOAL | {"priority": 2, "deadline": deadline}],
         0, exp_reserve=0, craft=False)
    save(client, "modules", [{"module": MODULE, "priority": 2, "level": 1, "deadline": deadline}], 0)
    outside = budget(client, priority=1)
    assert "schedule" not in outside and "2099-06-11" not in outside["checklist"]
    report = budget(client, priority=2, first="modules")
    plan = report["schedule"]
    assert plan["status"] == "unknown" and "同步" in plan["message"]
    assert not plan["days"] and plan["expected_sanity"] is None and plan["available"] is None
    assert plan["targets"][0].startswith("麦哲伦 · ") and plan["targets"][1] == "拉普兰德"
    assert plan["deadline"] == "2099-06-11T16:35:00+08:00"
    text = report["checklist"].split("【按日培养计划】")[1]
    assert text.index("麦哲伦") < text.index("拉普兰德")
    assert "2099-06-11 16:35 截止" in text and "预计需要理智 待核实" in text
    assert "alpha" not in text


def test_dated_budget_uses_live_plan_math_from_the_last_unused_stock_read(tmp_path, monkeypatch):
    clock = penguin.clock.__wrapped__(monkeypatch)
    cfg, ledger = penguin.setup(tmp_path, clock.instant, "enabled")
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    account.emulator = EmulatorConfig(type="none")
    deadline = (clock.instant.astimezone(BEIJING_TZ) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    regular.save(cfg, resources.PROMOTE | {"deadline": deadline}, reserve=0, craft=False)
    counts = {"近卫芯片": 4, "固源岩": 3, "装置": 3, "龙门币": 250000}
    ledger.save_material_scan(account, game_date(clock.instant), "a" * 64, counts, [])
    ledger.observe_growth_energy(account, 80, 135)
    reject = Mock(side_effect=AssertionError("a budget preview must not start external work"))
    for fn in ("subprocess.Popen", "socket.create_connection", "urllib.request.urlopen",
               "server.app.create_emulator_adapter", "server.app.sync_all_exports"):
        monkeypatch.setattr(fn, reject)

    def preview(*, priority=4, first="training", craft=False):
        return growth_budget.report(account, data, priority=priority, first=first, craft=craft)

    def snapshot():
        return {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    original = snapshot()
    result = preview()
    plan = result["schedule"]
    assert plan["status"] == "planned" and plan["available"] == 80 and plan["capacity"] == 135
    assert plan["expected_sanity"] == 16 and plan["shortfall"] == 0
    day, = plan["days"]
    assert day["stages"] == [{"stage": "1-8", "cost": 8, "runs": 2}]
    assert (day["runs"], day["spent"], day["medicine"]) == (2, 16, 0)
    text = result["checklist"]
    assert "预计需要理智 16" in text and "1-8 × 2 场（单场 8 理智）" in text
    assert "本号仓库识别" in text and deadline.replace("T", " ") + " 截止" in text
    assert account.autopilot.expected_uid not in text and str(tmp_path) not in text
    assert preview()["schedule"] == plan
    for change in ({"priority": 3}, {"first": "modules"}, {"craft": True}):
        report = preview(**change)
        missing = report["schedule"]
        assert "同步" in missing["message"] and not missing["days"]
        assert missing["expected_sanity"] is None and "1-8 × 2" not in report["checklist"]
    assert snapshot() == original
    assert ledger.material_scan(account)["counts"] == counts
    assert not ledger.material_scan(account)["used"]

    # A previous battle has consumed this scan. It cannot price the next battle.
    with ledger._open(write=True) as db:
        db.execute("UPDATE material_scan SET used=1")
    original = snapshot()
    missing = preview()["schedule"]
    assert missing["expected_sanity"] is None and not missing["days"]
    assert snapshot() == original
    reject.assert_not_called()


@pytest.mark.parametrize("training", [False, True])
def test_account_scope_and_damaged_plan_never_leak_or_overwrite(client, training):
    save_plans(client)
    state = client.app.state
    account = state.config.accounts[0]
    path = state.data_dir / plan_file(account, training=training)
    original = path.read_bytes()
    account.autopilot.expected_uid = "123456789"
    assert not budget(client)["targets"]
    assert path.read_bytes() == original
    account.autopilot.expected_uid = ""
    path.write_bytes(b"private-broken-plan")
    response = client.get(BUDGET)
    assert response.status_code == 409 and "private-broken-plan" not in response.text
    assert path.read_bytes() == b"private-broken-plan"
    assert not client.get(BUDGET.replace("alpha", "beta")).json()["targets"]
    assert client.get(BUDGET.replace("alpha", "disabled")).status_code == 404


def test_invalid_queries_and_writes_are_rejected(client):
    for query in ("priority=0", "priority=5", "first=both", "craft=unknown"):
        assert client.get(f"{BUDGET}?{query}").status_code == 422
    assert client.put(BUDGET, json={}).status_code == 405
    assert not (client.app.state.data_dir / "state").exists()


def test_draft_does_not_affect_saved_budget_and_snapshot_read_once(client, monkeypatch):
    saved, _ = save_plans(client)
    draft = {**saved["plan"], "account_id": "alpha", "revision": saved["revision"], "targets": []}
    response = client.post(ACCOUNT + "/training/preview", json=draft)
    assert response.status_code == 200 and not response.json()["rows"]
    read = Mock(wraps=plan_data.read_account_snapshot)
    monkeypatch.setattr(plan_data, "read_account_snapshot", read)
    result = budget(client)
    read.assert_called_once()
    assert result["plans"]["training"]["count"] == 1
    assert costs(result)["4001"]["training"] == 200345


@pytest.mark.parametrize("archived", [False, True])
def test_overlapping_export_and_implicit_archive_blocked_before_read(
    client, archive, monkeypatch, archived
):
    saved, _ = save_plans(client)
    beta = client.app.state.config.accounts[1]
    beta.archived = archived
    beta.maa_export_dir = str(archive)
    original = plan_data.read_account_snapshot
    reject = Mock(side_effect=AssertionError("overlapping account sources"))
    monkeypatch.setattr(plan_data, "read_account_snapshot", reject)
    for path in (BUDGET, ACCOUNT + "/training", ACCOUNT + "/modules"):
        response = client.get(path)
        assert response.status_code == 409 and "独立目录" in response.json()["detail"]
        if not archived:
            assert client.get(path.replace("alpha", "beta")).status_code == 409
    edit = {**saved["plan"], "account_id": "alpha", "revision": saved["revision"], "targets": []}
    assert client.put(ACCOUNT + "/training", json=edit).status_code == 409
    reject.assert_not_called()
    beta.maa_export_dir = None
    monkeypatch.setattr(plan_data, "read_account_snapshot", original)
    assert budget(client)["plans"]["training"]["count"] == 1


def test_unlisted_fees_are_visible_even_without_any_known_costs(client, archive):
    mid = "uniequip_002_mcnist"
    export(archive, "latest_OperBoxData.json", own_opers=[
        {**MAG, "id": "char_4230_mcnist", "name": "测试干员", "modules": {mid: 0}},
    ])
    save(client, "modules", [{"module": mid, "level": 1, "priority": 2}], 0)
    assert not budget(client, priority=1)["targets"]
    result = budget(client)
    assert not result["totals"]
    assert result["targets"][0]["warnings"] == ["部分等级未列费用，仅计入已知材料。"]
    assert "未列费用" in result["checklist"].split("【目标待核实】")[1]


def test_forced_demo_uses_only_example_plans(client, monkeypatch):
    save_plans(client)
    reject = Mock(side_effect=AssertionError("demo must not open account exports"))
    monkeypatch.setattr("core.services.accounts._read_source", reject)
    demo = create_app(
        config_path=client.app.state.config_path, force_demo=True, start_background_collector=False,
    )
    with TestClient(demo) as c:
        assert c.get(BUDGET).status_code == 404
        result = c.get(BUDGET.replace("alpha", "demo-doctor")).json()
        assert result["account_id"] == "demo-doctor"
        assert result["sources"]["depot"]["source"] == "demo"
        assert {t["kind"] for t in result["targets"]} == {"training", "modules"}
        assert result["drops"]["items"]["30064"][0]["stage"] == "AB-2"
        assert "演示样例" in result["checklist"]
        assert "改量装置 · AB-2 · 获得 1 个 · 3 场 · 54 理智" in result["checklist"]
    reject.assert_not_called()
