"""No devices or real data. Check plan isolation, staffing and stock conservation."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, save_config
from core.planners.riic_review import bonus, review, skills
from core.planners.training import catalog
from server.app import create_app

URL = "/api/accounts/alpha/training"
RIIC = "/api/riic/alpha/"
LAP = "char_140_whitew"
AMI = "char_002_amiya"


def dump(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def write_box(folder, **extra):
    lap = {
        "id": LAP,
        "name": "拉普兰德",
        "elite": 1,
        "level": 65,
        "skillLevel": 6,
        "skills": [0, 0],
    }
    data = [
        {**lap, **extra},
        {"id": AMI, "name": "阿米娅", "elite": 1, "level": 55},
        {"name": "未持有", "own": False, "level": 2},
        {"name": "名单错误", "id": LAP, "level": 75},
    ]
    dump(folder / "latest_OperBoxData.json", {"done": True, "own_opers": data})


@pytest.fixture
def client(tmp_path, monkeypatch):
    reject = Mock(side_effect=AssertionError("no external effects"))
    for target in (
        "server.app.create_emulator_adapter",
        "subprocess.Popen",
        "urllib.request.urlopen",
        "server.app.sync_all_exports",
    ):
        monkeypatch.setattr(target, reject)
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        accounts=[
            AccountConfig(id=key, name=key, emulator=EmulatorConfig(type="none"))
            for key in ("alpha", "beta")
        ],
    )
    folder = Path(cfg.data_dir) / "accounts/alpha"
    folder.mkdir(parents=True)
    write_box(folder)
    dump(
        folder / "latest_DepotData.json",
        {
            "done": True,
            "data": {
                "4001": 240000,
                "2001": 50,
                "2002": 0,
                "2003": 0,
                "2004": 50,
                "3223": 1,
                "3222": 3,
                "3303": 8,
            },
        },
    )
    path = save_config(cfg, tmp_path / "config.json")
    original = path.read_bytes()
    with TestClient(create_app(config_path=path, start_background_collector=False)) as c:
        yield c
    assert original == path.read_bytes()
    assert not (tmp_path / "data/state/autopilot.sqlite3").exists()
    assert not (tmp_path / "data/riic").exists()
    reject.assert_not_called()


def draft(client, **changes):
    goal = {
        "operator": LAP,
        "priority": 2,
        "elite": 2,
        "level": 30,
        "skill": 7,
        "mastery": [0, 1, 0],
    }
    return {
        "targets": [{**goal, **changes}],
        "account_id": "alpha",
        "craft": False,
        "exp_reserve": 20000,
        "reserve": 50000,
        "revision": client.get(URL).json()["revision"],
    }


def by_id(rows):
    return {row["id"]: row for row in rows}


def test_training_steps_stock_revision_and_binding(client, tmp_path):
    assert set(client.get(URL).json()["options"]) == {AMI, LAP}
    body = draft(client)
    result = client.post(URL + "/preview", json=body).json()
    assert client.get(URL).json()["plan"]["targets"] == []
    steps = result["rows"][0]["steps"]
    assert len(steps) == 5 and steps[-1]["seconds"] == 8 * 3600
    stock = by_id(result["totals"])
    assert stock["4001"]["required"] == 200345 and stock["4001"]["gap"] == 10345
    assert stock["exp"]["required"] == 96696 and stock["exp"]["gap"] == 6696
    assert stock["3303"]["gap"] == 3 and stock["30064"]["gap"] is None
    saved = client.put(URL, json=body).json()
    assert saved["saved_at"] and client.get(URL).json() == saved
    assert client.put(URL, json=body).status_code == 409
    assert client.get(URL.replace("alpha", "beta")).json()["plan"]["targets"] == []
    assert client.put(URL.replace("alpha", "beta"), json=body).status_code == 409
    assert client.get(URL.replace("alpha", "unknown")).status_code == 404
    config = tmp_path / "config.json"
    with TestClient(create_app(config_path=config, start_background_collector=False)) as other:
        assert other.get(URL).json() == saved
    body["revision"] = saved["revision"]
    folder = tmp_path / "data/accounts/alpha"
    dump(folder / "latest_DepotData.json", {"done": True, "data": {"4001": 0, "2001": 4}})
    assert client.put(URL, json=body).status_code == 409
    updated = by_id(client.get(URL).json()["totals"])
    assert updated["exp"]["available"] is None and updated["4001"]["available"] == 0
    dump(folder / "latest_OperBoxData.json", {"done": False, "own_opers": []})
    pending = client.get(URL).json()
    assert pending["rows"][0]["uncertain"] and not pending["totals"]
    assert not pending["options"][LAP]["owned"]


def test_craft_only_known_shortfall_and_priority(client):
    body = draft(client)
    body["craft"] = True
    body["targets"].append({**body["targets"][0], "operator": AMI, "priority": 1})
    view = client.post(URL + "/preview", json=body).json()
    assert view["plan"]["targets"][0]["operator"] == AMI
    costs = by_id(view["totals"])
    assert costs["3223"]["required"] == 1
    assert costs["3222"]["required"] == 4 and costs["3222"]["gap"] == 1
    assert costs["32001"]["required"] == 2 and costs["32001"]["gap"] is None
    assert costs["30064"]["gap"] is None
    assert view["rows"][0]["uncertain"] and not view["rows"][1]["uncertain"]
    assert by_id(view["rows"][1]["steps"][0]["materials"])["4001"]["available"] < 190000


def test_unknowns_and_manual_evidence(client, tmp_path):
    folder = tmp_path / "data/accounts/alpha"
    write_box(folder, skillLevel=None, skills=None, elite=2, level=30)
    body = draft(client, mastery=[0, 3, 0])
    preview = URL + "/preview"
    report = client.post(preview, json=body).json()
    assert len(report["rows"][0]["uncertain"]) == 2 and not report["totals"]
    approximate = client.post(preview, json={**body, "estimate_unknown": True}).json()
    assert len(approximate["rows"][0]["steps"]) == 9
    body["targets"][0].update(current_skill=7, current_mastery=[None, 1, None])
    saved = client.put(URL, json=body).json()
    assert not saved["rows"][0]["uncertain"] and len(saved["rows"][0]["steps"]) == 2
    write_box(folder, skillLevel=7, skills=[0, {"specializeLevel": 3}], elite=2, level=30)
    assert not client.get(URL).json()["totals"]


@pytest.mark.parametrize(
    "changes",
    [
        {"level": 81},
        {"elite": 1},
        {"skill": 6},
        {"mastery": [0, 0, 1]},
        {"operator": "char_017_huang"},
        {"current_mastery": [1, -1, 0], "mastery": [0, 1, 0]},
    ],
)
def test_bad_goals(client, changes, tmp_path):
    write_box(tmp_path / "data/accounts/alpha", skills=None)
    assert client.put(URL, json=draft(client, **changes)).status_code == 409


def test_bad_limits(client):
    body = draft(client)
    assert client.put(URL, json={**body, "targets": body["targets"] * 2}).status_code == 409
    assert client.put(URL, json={**body, "targets": body["targets"] * 41}).status_code == 422
    assert client.put(URL, json=draft(client, level=True)).status_code == 422


def test_riic_rejects_unknown_input_and_handles_vacancies(client):
    result = client.post(RIIC + "generate?preview_only=true").json()
    assert result["review"]["issues"] and result["review"]["daily"] is None
    assert client.post(RIIC + "generate?layout=999").status_code == 422
    assert client.post(RIIC + "generate?shift_mode=other").status_code == 422
    assert client.post(RIIC + "generate?first_shift_time=24:30").status_code == 422
    assert client.post("/api/riic/other/import", json=result["schedule"]).status_code == 404
    for obj in (
        {"plans": [1]},
        {"plans": [{"period": [["15:00", "25:00"]]}]},
        {"plans": [{"rooms": {"trading": [{"operators": [None]}]}}]},
        {"plans": [{}], "title": "x" * (512 * 1024)},
    ):
        assert client.post(RIIC + "import", json=obj).status_code == 400


def test_generated_rotations_and_candidate_review(client, tmp_path):
    rows = [
        {"name": op["name"], "id": k, "elite": len(op["caps"]) - 1, "level": 1}
        for k, op in list(catalog()["operators"].items())[:120]
    ]
    dump(
        tmp_path / "data/accounts/alpha/latest_OperBoxData.json", {"done": True, "own_opers": rows}
    )
    for layout in ("243", "252", "153"):
        for mode in ("2shift", "3shift"):
            data = client.post(
                RIIC + "generate",
                params={
                    "layout": layout,
                    "shift_mode": mode,
                    "first_shift_time": "22:55",
                    "preview_only": True,
                },
            ).json()
            report = data["review"]
            assert not data["saved_path"] and not report["issues"] and report["daily"]
            assert report["minutes"] == 1440 and not report["overlap"]
            teams = []
            for shift in report["shifts"]:
                names = [n for room in shift["rooms"] for n in room["operators"]]
                assert len(names) == len(set(names)) == (31 if layout == "252" else 29)
                teams.append(set(names))
            assert not set.intersection(*teams)
            assert client.post(RIIC + "import", json=data["schedule"]).json()["review"] == report
    changed = data["schedule"]
    room = changed["plans"][1]["rooms"]["manufacture"][0]
    room.update(product="Battle Record", candidates=["未确认"], autofill=True)
    room["operators"][1] = room["operators"][0]
    changed["plans"][0]["period"] = [["23:00", "07:00"]]
    response = client.post(RIIC + "import", json=changed).json()
    failed = response["review"]
    assert not response["recommended_tasks"] and not failed["daily"] and failed["overlap"] == 5
    assert all(
        any(word in msg for msg in failed["issues"])
        for word in ("空档", "重复进驻", "未在本号", "候补", "配方")
    )


def test_skill_thresholds_pairs_and_duration_weighting():
    roster = skills({"拉普兰德": {"elite": 1, "level": 70}, "砾": {"elite": 1, "level": 1}})
    assert [s["status"] for s in roster["拉普兰德"]] == ["生效", "未解锁"]
    assert bonus(roster["砾"][-1], "Pure Gold") == 35 and not bonus(
        roster["砾"][-1], "Battle Record"
    )
    teams = [["拉普兰德", "德克萨斯", "甲"], ["乙", "丙", "丁"]]
    box = {n: {"elite": 2, "level": 1} for team in teams for n in team}
    plans = [
        {"period": [t], "rooms": {"trading": [{"operators": names}]}}
        for names, t in zip(teams, [["00:00", "06:00"], ["06:00", "24:00"]], strict=True)
    ]
    result = review({"plans": plans}, box)
    assert "德克萨斯" in result["partners"]["拉普兰德"]
    assert result["skills"]["拉普兰德"][0]["status"] == "已替换"
    assert result["daily"]["龙门币"] == pytest.approx(10265 * (1.68 / 4 + 1.03 * 0.75), abs=0.01)
    teams[1][0] = "甲"
    assert review({"plans": plans}, box)["daily"] is None


@pytest.mark.parametrize(
    ("control", "power_count", "trade", "gold"),
    [
        ([], 2, 131, 157),
        (["阿米娅"], 2, 138, 157),
        (["阿米娅", "望"], 2, 138, 157),
        (["望"], 2, 138, 157),
        (["望"], 3, 138, 157),
        (["望"], 1, 131, 159),
        (["望", "凯尔希", "阿米娅"], 1, 138, 159),
    ],
)
def test_control_skill_threshold_and_non_stacking(control, power_count, trade, gold):
    box = {n: {"elite": 0, "level": 1} for n in [*control, "月见夜", "香草", "夜烟"]}
    facilities = {
        "control": [{"operators": control}],
        "trading": [{"operators": ["月见夜"]}],
        "manufacture": [
            {"operators": ["香草", "夜烟"], "product": "Pure Gold"},
            {"product": "Pure Gold"},
            {"product": "Battle Record"},
        ],
        "power": [{} for _ in range(power_count)],
    }
    doc = {"plans": [{"period": [["08:00", "16:00"]], "rooms": facilities}]}
    shift = review(doc, box)["shifts"][0]
    assert [r["percent"] for r in shift["rooms"][1:3]] == [trade, gold]
    if "望" in control:
        assert shift["linkage"][0] == f"权变 · 外势 {power_count + 1} / 实地 3"
        del facilities["power"]
        result = review(doc, box)
        assert result["daily"] is None and any("无法判断权变" in x for x in result["issues"])


def test_duration_only_external_schedule_respects_selected_start(client):
    doc = client.post(RIIC + "generate?layout=132&shift_mode=3shift").json()["schedule"]
    for plan in doc["plans"]:
        del plan["period"]
        plan["duration"] = 480
        plan["drones"] = {"enable": True}
        plan["rooms"]["recycle"] = [{"operators": []}]
    endpoint = RIIC + "import?first_shift_time=09:15"
    response = client.post(endpoint, json=doc).json()
    check = response["review"]
    assert not response["recommended_tasks"] and not response["saved_path"]
    assert check["duration_start"] == "09:15" and check["developing"]
    assert check["minutes"] == 1440 and not check["overlap"]
    assert [s["period"][0] for s in check["shifts"]] == [
        ["09:15", "17:15"], ["17:15", "01:15"], ["01:15", "09:15"]
    ]
    assert all(any(key in msg for msg in check["notes"]) for key in ("无人机", "回收站", "时长"))
    for bad in (True, -1, 0, "480", 481, 479):
        doc["plans"][0]["duration"] = bad
        assert client.post(endpoint, json=doc).status_code == 400
    doc["plans"][0]["duration"] = 480
    doc["plans"][0]["period"] = [["09:15", "17:15"]]
    assert client.post(endpoint, json=doc).status_code == 400


def test_spaced_ocr_keeps_partial_bases_unknown():
    from core.automation.vision import riic_screen_counts

    rows = [{"text": "进 驻 总 览"}, {"text": "控 制 中 枢"}]
    for i, label in enumerate(["贸 易 站", "制 造 站", "发 电 站", "制 造 站", "制 造 站", "发 电 站"]):
        rows.append({"text": label, "x": 100 + (i % 3) * 260, "y": 390 + (i // 3) * 160})
    assert riic_screen_counts(rows, 1920, 1080) == (1, 3, 2)
    assert riic_screen_counts(rows[1:], 1920, 1080) is None
    assert riic_screen_counts(rows[:-1], 1920, 1080) is None
    rows[2]["x"] = 5
    assert riic_screen_counts(rows, 1920, 1080) is None
    rows.extend([{"text": "贸 易 站"}, {"text": "制 造 站"}, {"text": "发 电 站"}])
    assert riic_screen_counts(rows, 1920, 1080) == (2, 4, 3)


def test_developing_base_preview_only(client, tmp_path):
    spec = catalog()["operators"]
    names = ["阿米娅", "望", "香草", "夜烟", "月见夜"]
    base = [k for k, v in spec.items() if v["name"] in names]
    others = [k for k, v in spec.items() if v["rarity"] <= 4 and k not in base][:50]
    rows = [{"id": k, "name": spec[k]["name"], "elite": 0, "level": 1} for k in base + others]
    dump(
        tmp_path / "data/accounts/alpha/latest_OperBoxData.json", {"done": True, "own_opers": rows}
    )
    res = client.post(RIIC + "generate?layout=132&shift_mode=2shift").json()
    check = res["review"]
    assert not res["saved_path"] and not res["recommended_tasks"]
    assert check["developing"] and not check["issues"] and check["daily"] is None
    doc = res["schedule"]
    doc["title"] = "外部班表"
    imported = client.post(RIIC + "import", json=doc).json()
    assert imported["review"] == check and not imported["recommended_tasks"]
    doc["plans"][0]["rooms"]["power"].pop()
    assert client.post(RIIC + "import", json=doc).status_code == 400
    doc["plans"][0]["rooms"]["control"].append({})
    assert client.post(RIIC + "import", json=doc).status_code == 400
    assert check["minutes"] == 1440 and check["overlap"] == 0
    for s in check["shifts"]:
        assert s["count"] == 13
        assert [len(r["operators"]) for r in s["rooms"]] == [1, 2, 1, 1, 3, 1, 1, 2, 1]
        assert "贸易站订单 +7%" in s["linkage"]
