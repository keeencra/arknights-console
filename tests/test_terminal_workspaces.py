"""All device and remote operations are disabled in these fixtures."""

import json
import sys
import time
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, save_config
from core.planners.riic import parse_external_riic_json
from core.services import skland, snapshots
from server.app import create_app

A = "/api/accounts/alpha/skland"
B = "/api/accounts/beta/skland"
LOCAL = {"X-Ark-Local": "skland"}
CID = "char_248_mgllan"
MID = "uniequip_002_mgllan"


def make_role(a):
    return {
        "uid": a.autopilot.expected_uid,
        "official": a.id == "alpha",
        "channel": "官服" if a.id == "alpha" else "B服",
        "name": a.name,
        "info": {
            "status": {
                "uid": a.autopilot.expected_uid,
                "name": a.name + "#1234",
                "ap": {"current": 23, "max": 140},
            },
            "currentTs": int(time.time()),
            "charInfoMap": {CID: {"name": "麦哲伦"}},
            "building": {"control": {"chars": [{"charId": CID, "ap": 360000}]}},
            "chars": [
                {
                    "charId": CID,
                    "mainSkillLvl": 7,
                    "level": 60,
                    "evolvePhase": 2,
                    "favorPercent": 125,
                    "skills": [{"specializeLevel": 2}],
                    "equip": [{"id": MID, "locked": False, "level": 1}],
                }
            ],
        },
    }


@pytest.fixture
def scene(tmp_path, monkeypatch):
    accounts = []
    root = tmp_path / "data"
    for i, name in enumerate(("alpha", "beta")):
        acc = AccountConfig(
            id=name,
            name=name,
            server="bilibili" if i else "official",
            emulator=EmulatorConfig(type="none"),
            autopilot={"expected_uid": str(7000000 + i)},
        )
        accounts.append(acc)
        folder = root / "accounts" / name
        folder.mkdir(parents=True)
        export = {
            "done": True,
            "syncTime": datetime.now(UTC).isoformat(),
            "own_opers": [
                {
                    "id": CID,
                    "own": True,
                    "name": "麦哲伦",
                    "level": 60,
                    "elite": 2,
                    "potential": 2,
                    "rarity": 6,
                },
                {
                    "id": "char_00_unknown",
                    "name": "未知",
                    "level": 1,
                    "elite": 0,
                    "potential": 1,
                    "rarity": 3,
                },
            ],
        }
        (folder / "latest_OperBoxData.json").write_text(json.dumps(export))
    cfg = AppConfig(data_dir=str(root), accounts=accounts)
    path = save_config(cfg, tmp_path / "config.json")
    reject = Mock(side_effect=AssertionError("No external transport"))
    monkeypatch.setattr("subprocess.Popen", reject)
    monkeypatch.setattr("server.app.create_emulator_adapter", reject)
    monkeypatch.setattr("urllib.request.urlopen", reject)
    session = {
        "token": "fake-secret",
        "did": "fake-id",
        "cred": "fake-cred",
        "userId": "dummy",
        "refreshed": int(time.time()),
    }
    result = {"session": session, "state": "ready", "records": [make_role(a) for a in accounts]}

    def fake(payload):
        if payload["action"] == "start":
            return {"scanId": "hidden", "scanUrl": "https://example.invalid", "did": "fake-id"}
        return result

    network = Mock(side_effect=fake)
    monkeypatch.setattr(skland, "bridge", network)
    app = create_app(config_path=path)
    with TestClient(app, base_url="http://127.0.0.1:7890") as client:
        yield client, root, app.state.config, network, result
    reject.assert_not_called()


def post(client, action, rev, **kwargs):
    return client.post(A, json={"action": action, "revision": rev, **kwargs}, headers=LOCAL)


def scan(client, *, both=False):
    rev = client.get(A).json()["revision"]
    more = {"second": "beta", "second_revision": client.get(B).json()["revision"]} if both else {}
    result = post(client, "start", rev, **more)
    assert (
        result.status_code == 200
        and "hidden" not in result.text
        and result.headers["cache-control"] == "no-store"
    )
    return post(client, "poll", rev, ticket=result.json()["ticket"], **more)


def test_local_access_and_scope(scene):
    c, root, cfg, net, _ = scene
    assert c.get(A, headers={"Host": "example.org"}).status_code == 403
    assert c.get(A, headers={"Origin": "http://example.org"}).status_code == 403
    assert c.get("/api/accounts/disabled/skland").status_code == 404
    rev = c.get(A).json()["revision"]
    assert c.post(A, json={"revision": rev, "action": "start"}).status_code == 403
    assert post(c, "start", "old").status_code == 409
    assert post(c, "start", rev, second="beta", second_revision="old").status_code == 409
    assert post(c, "refresh", rev).status_code == 409
    assert post(c, "timer", rev).status_code == 422
    assert not skland.vault(root).exists()
    assert cfg.safety.read_only_mode and cfg.scheduler.sandbox_mode
    net.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_binding_isolated_and_encrypted(scene):
    c, root, cfg, net, result = scene
    archive = root / "accounts/alpha/latest_OperBoxData.json"
    before = archive.read_bytes()
    assert scan(c).json() == {"state": "ready", "count": 1}
    state = c.get(A).json()
    assert state["linked"] and state["fresh"] and not state["automatic"]
    assert state["snapshot"]["rooms"][0]["staff"][0]["mood"] == 1
    assert not c.get(B).json()["linked"]
    assert b"fake-secret" not in skland.vault(root).read_bytes()
    assert "fake-secret" not in json.dumps(state)
    assert "private/skland.win.json" not in snapshots._current(cfg, root)
    training = c.get("/api/accounts/alpha/training").json()
    assert training["options"][CID]["mastery"][0] == 2 and training["skland"]["count"] == 1
    assert c.get("/api/accounts/beta/training").json()["skland"] is None
    modules = c.get("/api/accounts/alpha/modules").json()
    assert modules["options"][MID]["current"] == 1
    assert modules["options"][MID]["current_trust"] == 125
    target = {"module": MID, "level": 2, "priority": 1}
    plan = {
        "account_id": "alpha",
        "revision": modules["revision"],
        "targets": [target],
        "reserve": 0,
    }
    response = c.post("/api/accounts/alpha/modules/preview", json=plan)
    assert response.json()["steps"][0]["trust"] != 125
    assert archive.read_bytes() == before
    rev = state["revision"]
    assert post(c, "enable", rev).is_success and c.get(A).json()["automatic"]
    assert post(c, "pause", rev).is_success and not c.get(A).json()["automatic"]
    net.assert_called()
    result["records"][0]["info"]["currentTs"] -= 1200
    assert post(c, "refresh", rev).status_code == 409
    assert c.get(A).json()["snapshot"] == state["snapshot"]
    cfg.accounts[0].autopilot.expected_uid = "7999999"
    assert not c.get(A).json()["linked"] and post(c, "refresh", rev).status_code == 409


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_two_roles_atomic_and_unlink(scene):
    c, root, _, net, result = scene
    result["records"][1]["channel"] = "官服"
    assert scan(c, both=True).status_code == 409
    assert not skland.vault(root).exists()
    result["records"][1]["channel"] = "B服"
    assert scan(c, both=True).json()["count"] == 2
    a, b = c.get(A).json(), c.get(B).json()
    assert post(c, "refresh", a["revision"]).is_success
    assert len(net.call_args.args[0]["targets"]) == 1
    assert post(c, "unlink", a["revision"]).is_success
    assert not c.get(A).json()["linked"] and c.get(B).json()["linked"]
    assert len(skland.read(root)["sessions"]) == 1
    assert c.post(B, headers=LOCAL, json={"action": "unlink", "revision": b["revision"]}).is_success
    assert skland.read(root) == {"links": {}, "sessions": {}}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_cancel_and_wrong_role_cannot_resume(scene):
    c, _, _, net, _ = scene
    rev = c.get(A).json()["revision"]
    ticket = post(c, "start", rev).json()["ticket"]
    assert (
        c.post(
            B,
            headers=LOCAL,
            json={"action": "poll", "revision": c.get(B).json()["revision"], "ticket": ticket},
        ).json()["state"]
        == "expired"
    )
    assert post(c, "cancel", rev, ticket=ticket).json()["state"] == "cancelled"
    assert post(c, "poll", rev, ticket=ticket).json()["state"] == "expired"
    assert net.call_count == 1


def test_stale_level_or_conflicting_sources(scene, monkeypatch):
    _, root, cfg, _, result = scene
    a = cfg.accounts[0]
    snap = skland.project(a, result["records"], 0, time.time())
    link = {"snapshot": snap}
    monkeypatch.setattr(skland, "read", lambda _: {"links": {skland.scope(a): link}})
    op = {
        "level": 59,
        "elite": 2,
        "char_id": CID,
        "skill_level": 5,
        "skills": [0],
        "modules": {MID: 3},
    }
    box = {"麦哲伦": op}
    assert skland.attach(a, root, box) is None
    op["level"] = 60
    assert skland.attach(a, root, box)["count"] == 1
    assert (op["skill_level"], op["skills"], op["modules"]) == (5, [0], {MID: 3})
    snap["ts"] -= 901
    assert skland.attach(a, root, box) is None


def test_export_minimal_and_fresh(scene):
    c, root, _, net, _ = scene
    url = "/api/riic/alpha/roster"
    result = c.get(url).json()
    assert result["skipped"] == 1
    assert result["entries"] == [
        {
            "id": CID,
            "own": True,
            "name": "麦哲伦",
            "level": 60,
            "elite": 2,
            "potential": 2,
            "rarity": 6,
        }
    ]
    path = root / "accounts/alpha/latest_OperBoxData.json"
    raw = json.loads(path.read_bytes())
    raw["syncTime"] = "2020-12-01T11:10:00"
    path.write_text(json.dumps(raw))
    assert c.get(url).status_code == 409
    assert c.get("/api/riic/beta/roster").is_success
    net.assert_not_called()


def test_demo_guides_no_network(scene):
    _, _, _, net, _ = scene
    with TestClient(create_app(force_demo=True), base_url="http://localhost") as c:
        url = "/api/accounts/demo-doctor/skland"
        assert c.get(url).json()["demo"]
        assert (
            c.post(url, headers=LOCAL, json={"action": "start", "revision": "demo"}).status_code
            == 403
        )
        assert len(c.get("/api/riic/demo-doctor/roster").json()["entries"]) > 50
        assert c.get(A).status_code == 404
    net.assert_not_called()


def test_external_midnight_periods_and_dynamic_groups():
    def review(end):
        doc = {
            "plans": [
                {"period": [[start, stop]], "rooms": {"control": [{"operatorsA": ["示例"]}]}}
                for start, stop in (("00:00", end), ("08:00", "15:59"), ("16:00", "23:59"))
            ]
        }
        return parse_external_riic_json(doc, account_id="alpha", box={})["review"]

    report = review("07:59")
    assert report["inclusive"] and report["minutes"] == 1440 and not report["overlap"]
    assert any("动态" in i for i in report["issues"])
    assert review("07:58")["minutes"] < 1440
