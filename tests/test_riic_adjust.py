"""Static preview only, with synthetic Skland snapshots and local files."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, save_config
from core.planners.riic import parse_external_riic_json
from core.planners.riic_adjust import adjust_riic
from core.planners.training import catalog
from core.services import skland
from server.app import create_app


@pytest.fixture
def sample():
    box = {
        op["name"]: {"char_id": key, "level": 1, "elite": 0}
        for key, op in list(catalog()["operators"].items())[:65]
    }
    names = list(box)

    def room(kind, product="", level=1, *pairs):
        return {
            "kind": kind,
            "level": level,
            "slot": kind + product,
            "product": product,
            "staff": [{"name": names[i], "mood": value} for i, value in pairs],
        }

    snapshot = {
        "ts": 17,
        "tired": [names[0]],
        "chars": [
            {"id": op["char_id"], "name": n, "elite": 0, "level": 1} for n, op in box.items()
        ],
        "rooms": [
            room("控制中枢", "", 3),
            room("制造站", "基础作战记录", 1, (0, 0)),
            room("制造站", "赤金", 2, (1, 8.5), (2, 14)),
            room("发电站", "", 1, (3, None)),
            room("贸易站", "龙门币"),
            room("宿舍", "", 2, (4, 24)),
            room("训练室", "", 1, (5, 24)),
        ],
    }
    plan = {
        "duration": 480,
        "drones": {"enable": True, "rule": "all"},
        "Fiammetta": {"enable": True},
        "rooms": {
            "control": [{"operators": names[6:11]}],
            "trading": [{"operators": [names[4]]}],
            "manufacture": [
                {"product": "Pure Gold", "operators": names[1:3]},
                {"product": "Battle Record", "operators": [names[0]]},
            ],
            "power": [{"operators": [names[3]], "candidates": [names[5]]}],
            "recycle": [{"operators": [names[12]]}],
            "dormitory": [{"autofill": True, "operators": [names[5]]}],
        },
    }
    doc = {"plans": [deepcopy(plan) for _ in range(3)]}
    return box, snapshot, doc


def adjust(sample, minute=0):
    box, snapshot, doc = sample
    preview = parse_external_riic_json(doc, box=box, account_id="test")
    return adjust_riic(preview, box, snapshot, minute)


@pytest.mark.parametrize("minute,index", [(0, 2), (479, 2), (480, 0), (960, 1), (1439, 1)])
def test_static_adjust_is_local_and_covers_the_day(sample, minute, index):
    before = deepcopy(sample)
    result = adjust(sample, minute)
    assert before == sample
    names = list(sample[0])
    report, info = result["review"], result["adjustment"]
    assert info["active"] == index and info["tired"] == names[:1]
    assert report["minutes"] == 1440 and not report["issues"] and not report["overlap"]
    assert report["daily"] is None and result["recommended_tasks"] == []
    work = []
    for plan in result["schedule"]["plans"]:
        assert plan["drones"] == {"enable": False} and "Fiammetta" not in plan
        rooms = plan["rooms"]
        assert "recycle" not in rooms and "training" not in rooms
        assert [r["product"] for r in rooms["manufacture"]] == ["Battle Record", "Pure Gold"]
        assert [len(r["operators"]) for r in rooms["manufacture"]] == [1, 2]
        assert len(rooms["control"][0]["operators"]) == 3
        assert names[0] in rooms["dormitory"][0]["operators"]
        for group in rooms.values():
            for room in group:
                assert room["autofill"] is False and "candidates" not in room
                assert not set(room["operators"]).intersection([names[3], names[5]])
        staff = [n for k, g in rooms.items() if k != "dormitory" for r in g for n in r["operators"]]
        assert names[0] not in staff and names[1] not in staff
        work.extend(staff)
    assert work.count(names[2]) == 1
    assert info["checks"][index]["unknown"]
    assert names[4] not in info["checks"][index]["unknown"]
    assert max(work.count(n) for n in set(work)) <= 2


@pytest.mark.parametrize("bad", ["slot", "level", "staff", "product", "tired", "chars", "time"])
def test_missing_evidence_blocks_adjustment(sample, bad):
    _, snapshot, doc = sample
    if bad in ("chars", "tired"):
        snapshot[bad] = [] if bad == "chars" else None
    elif bad == "time":
        doc["plans"][0]["duration"] = 400
    else:
        snapshot["rooms"][1][bad] = None
    with pytest.raises(ValueError):
        adjust(sample)


def test_scarce_roster_does_not_force_unsafe_shifts(sample):
    sample[1]["chars"] = sample[1]["chars"][:6]
    r = adjust(sample)
    assert any("人手不足" in msg for msg in r["review"]["issues"])
    assert r["saved_path"] is None and r["recommended_tasks"] == []


def test_two_shifts_rotate_beds_before_reusing_them(sample):
    box, snap, doc = sample
    names = list(box)
    doc["plans"].pop()
    for plan in doc["plans"]:
        plan["duration"] = 720
    # Five need beds initially, a sixth will come off a twelve-hour shift.
    snap["tired"] = [names[n] for n in (0, 1, 12, 13, 14)]
    result = adjust(sample, 480)
    checks = result["adjustment"]["checks"]
    assert all(not c["unplaced"] for c in checks)
    assert set(snap["tired"]) <= set(checks[0]["resting"])
    assert names[2] in checks[1]["resting"]
    for plan in result["schedule"]["plans"]:
        rooms = plan["rooms"]
        assert not plan["drones"]["enable"]
        assert len(rooms["dormitory"][0]["operators"]) == 5
        for kind, group in rooms.items():
            if kind != "dormitory":
                assert not any(set(r["operators"]) & set(snap["tired"]) for r in group)


def test_actual_bed_shortage_is_visible_and_rotates(sample):
    box, snap, _ = sample
    snap["tired"] = list(box)[10:16]
    result = adjust(sample, 480)
    assert result["adjustment"]["checks"][0]["unplaced"]
    assert any("床位不足" in issue for issue in result["review"]["issues"])
    assert set(snap["tired"]) <= {name for check in result["adjustment"]["checks"]
                                  for name in check["resting"]}


def test_adjust_endpoint_is_loopback_scoped_and_fresh(sample, tmp_path, monkeypatch):
    import server.app as api

    box, snap, doc = sample
    a = AccountConfig(
        id="test", name="test", server="official", emulator=EmulatorConfig(type="none")
    )
    a.autopilot.expected_uid = "123456789"
    cfg = AppConfig(data_dir=str(tmp_path / "data"), accounts=[a])
    path = save_config(cfg, tmp_path / "config.json")
    monkeypatch.setattr(
        api,
        "read_account_snapshot",
        lambda *_: (
            {
                "box": {
                    "source": "maa_export",
                    "present": True,
                    "updated_at": None,
                    "synced_at": None,
                }
            },
            box,
        ),
    )
    state = {
        "linked": True,
        "fresh": True,
        "riic_fresh": True,
        "error": None,
        "account_id": "test",
        "revision": skland.scope(a),
        "snapshot": snap,
    }
    monkeypatch.setattr(skland.Skland, "status", lambda *_: state)
    url = "/api/riic/test/adjust?revision="
    with TestClient(
        create_app(config_path=path, start_background_collector=False), base_url="http://127.0.0.1"
    ) as c:
        rev = state["revision"]
        assert c.post(url + rev, json=doc).status_code == 403
        c.headers.update({"X-Ark-Local": "skland"})
        assert (
            c.post(url + rev, json=doc, headers={"Origin": "https://example.com"}).status_code
            == 403
        )
        assert c.post(url + "wrong", json=doc).status_code == 409
        assert c.post(url.replace("/test/", "/other/") + rev, json=doc).status_code == 404
        response = c.post(url + rev, json=doc)
        assert response.status_code == 200 and response.json()["adjustment"]["at"] == 17
        assert response.headers["cache-control"] == "no-store"
        for k, v in [
            ("fresh", False),
            ("riic_fresh", False),
            ("account_id", "other"),
            ("error", "failed"),
            ("linked", False),
        ]:
            old = state[k]
            state[k] = v
            assert c.post(url + rev, json=doc).status_code == 409
            state[k] = old
    assert not (tmp_path / "data/riic").exists()


@pytest.mark.parametrize(
    "mood,expected", [(24, 162), (21, 162), (20, 157), (16, 152), (None, None)]
)
def test_totter_uses_mood_steps_and_shows_a_range_when_unknown(mood, expected):
    from core.planners.riic_review import review

    box = {n: {"elite": 0, "level": 1} for n in ["铅踝", "夜烟"]}
    plan = {
        "period": [["00:00", "12:00"]],
        "rooms": {"manufacture": [{"product": "Pure Gold", "operators": ["夜烟", "铅踝"]}]},
    }
    doc = {"plans": [plan, {"period": [["12:00", "00:00"]], "rooms": plan["rooms"]}]}
    result = review(doc, box, active_mood=(0, {"铅踝": mood}), limits={"manufacture": [2]})
    first, following = [s["rooms"][0] for s in result["shifts"]]
    assert first["percent"] == expected
    assert following["percent"] is None and following["percent_range"] == [132, 162]
    assert "模糊视线" in first["effect"]


def test_room_positions_not_skland_list_order(sample):
    _, snap, _ = sample
    rows = snap["rooms"]
    rows[1]["slot"] = "slot_15"
    rows[2]["slot"] = "slot_25"
    rows.append({**rows[2], "slot": "slot_14", "level": 1, "staff": []})
    result = adjust(sample)
    for shift in result["review"]["shifts"]:
        line = [r for r in shift["rooms"] if r["kind"] == "manufacture"]
        assert [r["slot"] for r in line] == ["slot_25", "slot_14", "slot_15"]
        assert [r["limit"] for r in line] == [2, 1, 1]
        assert [r["product"] for r in line] == ["Pure Gold", "Pure Gold", "Battle Record"]


@pytest.mark.parametrize(
    "stamp,expected", [(None, False), (0, False), (100, False), (1900, True), (2010, False)]
)
def test_old_facility_data_despite_new_response(tmp_path, monkeypatch, stamp, expected):
    a = AccountConfig(
        id="test", name="demo", server="official", emulator=EmulatorConfig(type="none")
    )
    a.autopilot.expected_uid = "123456789"
    rooms = {"tradings": [{"lastUpdateTime": 1999}], "manufactures": [{"lastUpdateTime": stamp}]}
    record = {
        "uid": a.autopilot.expected_uid,
        "official": True,
        "channel": "官方",
        "name": "demo",
        "info": {
            "status": {"uid": a.autopilot.expected_uid, "name": "demo"},
            "currentTs": 2000,
            "building": rooms,
        },
    }
    snap = skland.project(a, [record], 0, 2000)
    link = {"automatic": False, "snapshot": snap}
    monkeypatch.setattr(skland, "read", lambda _: {"links": {skland.scope(a): link}})
    monkeypatch.setattr(skland.time, "time", lambda: 2000)
    state = skland.Skland().status(a, tmp_path)
    assert state["fresh"] and state["riic_fresh"] is expected


def test_observations_are_bound_and_expire(sample, tmp_path):
    from core.services import riic_field

    box, snapshot, _ = sample
    snapshot["riic_ts"] = 16
    a = AccountConfig(
        id="test",
        name="test",
        server="official",
        emulator=EmulatorConfig(type="none", adb_endpoint="127.0.0.1:18401"),
    )
    a.autopilot.expected_uid = "123456789"
    revision = skland.scope(a)
    rooms = [
        {
            "slot": r["slot"],
            "staff": deepcopy(r["staff"]),
            "level": r["level"],
            "label": name,
            "product": product,
        }
        for r, (name, product) in zip(
            snapshot["rooms"][:-1],
            [
                ("控制中枢", ""),
                ("制造站1", "Battle Record"),
                ("制造站2", "Pure Gold"),
                ("发电站1", ""),
                ("贸易站1", "LMD"),
                ("宿舍1", ""),
            ],
            strict=True,
        )
    ]
    for r in rooms:
        for p in r["staff"]:
            p["mood"] = 10
    obs = {"at": 1600, "rooms": rooms, "drones": [24, 24]}
    riic_field.store(tmp_path, a, revision, obs)

    def read(acc=a, now=2000):
        return riic_field.overlay(tmp_path, acc, skland.scope(acc), snapshot, now, 900)

    assert read()["field_at"] == 1600 and read()["riic_ts"] == 16 and read()["ts"] == 17
    assert not read()["tired"] and snapshot["tired"] and "field_at" not in snapshot
    assert read()["rooms"][1]["stock"] is None
    assert read(now=2501) == read(now=1599) == snapshot
    other = a.model_copy(deep=True)
    other.emulator.adb_endpoint = "127.0.0.1:18402"
    assert read(other) == snapshot
    other = a.model_copy(deep=True)
    other.autopilot.expected_uid = "987654321"
    assert read(other) == snapshot
    for key, val in (
        ("level", 3),
        ("label", "贸易站1"),
        ("slot", "wrong"),
        ("product", "LMD"),
        ("staff", [rooms[2]["staff"][0]]),
        ("staff", [{"name": list(box)[1], "mood": 25}]),
    ):
        bad = deepcopy(obs)
        bad["rooms"][1][key] = val
        assert riic_field.merge(snapshot, bad, 2000, 900) == snapshot
    snapshot["riic_ts"] = 1601
    assert read() == snapshot
    riic_field.store(tmp_path, a, revision, {"changed_at": 1800})
    assert read()["field_invalid"]
    snapshot["riic_ts"] = 1801
    assert read() == snapshot


def test_day_api_bound_confirmation_and_stop(sample, tmp_path, monkeypatch):
    import threading

    import core.automation.riic_watch as watch
    import server.app as api

    box, snap, _ = sample
    acc = AccountConfig(
        id="fixture", name="fixture", server="official", emulator=EmulatorConfig(type="none")
    )
    acc.autopilot.expected_uid = "123456789"
    cfg = AppConfig(data_dir=str(tmp_path / "data"), accounts=[acc])
    cfg.safety.read_only_mode = False
    path = save_config(cfg, tmp_path / "config.json")
    monkeypatch.setattr(
        api,
        "read_account_snapshot",
        lambda *_: (
            {
                "box": {
                    "source": "maa_export",
                    "present": True,
                    "updated_at": None,
                    "synced_at": None,
                }
            },
            box,
        ),
    )
    monkeypatch.setattr(skland.Skland, "status", lambda *_: {"linked": True, "snapshot": snap})
    arrived = threading.Event()

    def fake(*args):
        assert args[0].id == "fixture" and args[6] is True
        arrived.set()

    monkeypatch.setattr(watch, "once", fake)
    rev = skland.scope(acc)
    base = "/api/riic/fixture/"
    request = {"revision": rev, "action": "day"}
    app = create_app(config_path=path, start_background_collector=False)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.headers.update({"X-Ark-Local": "skland"})
        assert c.post(base + "device", json={**request, "drones": True}).status_code == 422
        preview = c.post(base + "device", json=request).json()
        assert not arrived.is_set() and preview["dry_run"] and not preview["drones"]
        commit = {**request, "dry_run": False, "confirm": True, "token": preview["token"]}
        assert c.post(base + "device", json=commit).json()["started"]
        assert arrived.wait(3)
        assert c.get(base + "day?revision=other").status_code == 409
        assert c.get(base + "day?revision=" + rev).json()["active"]
        assert c.post(base + "device", json=commit).status_code == 403
        assert c.post(base + "day/stop?revision=other").status_code == 409
        assert c.post(base + "day/stop?revision=" + rev).status_code == 200
        app.state.base_thread.join(3)
        state = c.get(base + "day?revision=" + rev).json()
        assert not state["active"] and state["report"]["state"] == "stopped"
        assert c.post(base + "device", json=commit).status_code == 403


def test_preview_bound_and_default_read_only(sample, tmp_path, monkeypatch):
    import server.app as api

    box, _, _ = sample
    a = AccountConfig(
        id="test", name="test", server="official", emulator=EmulatorConfig(type="none")
    )
    a.autopilot.expected_uid = "123456789"
    cfg = AppConfig(data_dir=str(tmp_path / "data"), accounts=[a])
    cfg.safety.read_only_mode = True
    path = save_config(cfg, tmp_path / "config.json")
    monkeypatch.setattr(
        api,
        "read_account_snapshot",
        lambda *_: (
            {
                "box": {
                    "source": "maa_export",
                    "present": True,
                    "updated_at": None,
                    "synced_at": None,
                }
            },
            box,
        ),
    )
    url = "/api/riic/test/device"
    with TestClient(
        create_app(config_path=path, start_background_collector=False), base_url="http://127.0.0.1"
    ) as c:
        req = {"action": "orders", "revision": skland.scope(a)}
        assert c.post(url, json=req).status_code == 403
        c.headers.update({"X-Ark-Local": "skland"})
        assert c.post(url, json={**req, "drones": True}).status_code == 422
        assert c.post(url, json={**req, "revision": "bad"}).status_code == 409
        preview = c.post(url, json=req).json()
        assert preview["dry_run"] and not preview["drones"]
        apply = {**req, "confirm": True, "dry_run": False, "token": preview["token"]}
        assert c.post(url, json={**apply, "action": "harvest"}).status_code == 403
        assert c.post(url, json=apply).status_code == 403
        apply["token"] = c.post(url, json=req).json()["token"]
        assert c.post(url, json=apply).status_code == 403
        assert (
            c.post(url, json={**req, "action": "rotate", "crews": [["X"], ["X"]]}).status_code
            == 409
        )
