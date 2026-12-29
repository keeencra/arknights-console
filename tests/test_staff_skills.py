"""Synthetic role and facility readings; no bridge, service, device or live player files."""

import json
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from core.automation.ledger import Ledger, identity
from core.config import AccountConfig, EmulatorConfig
from core.planners import staff_skills
from core.services import growth_staff, riic_field, skland

NOW = datetime.fromisoformat("2026-12-28T15:00:00+08:00")
TS = int(NOW.timestamp())
OPS = [
    ("char_136_hsguma", "星熊", 2), ("char_107_liskam", "雷蛇", 1),
    ("char_118_yuki", "白雪", 1), ("char_128_plosis", "白面鸮", 2),
    ("char_130_doberm", "杜宾", 1), ("char_237_gravel", "砾", 1),
    ("char_002_amiya", "阿米娅", 2),
]


@pytest.fixture
def base(tmp_path, monkeypatch):
    account = AccountConfig(
        id="staff", name="示例", maa_dir=None,
        emulator=EmulatorConfig(type="none", adb_endpoint="fixture-staff"),
    )
    account.autopilot.expected_uid = "123456789"
    path = tmp_path / "accounts" / "staff" / "latest_OperBoxData.json"
    path.parent.mkdir(parents=True)
    ops = [{"id": key, "name": name, "elite": e, "level": 1} for key, name, e in OPS]
    raw = {"own_opers": ops, "done": True, "syncTime": NOW.isoformat()}
    path.write_text(json.dumps(raw), encoding="utf8")

    def room(slot, kind, product="", *staff):
        return {"slot": slot, "kind": kind, "level": 2, "product": product,
                "staff": [{"name": name, "mood": mood} for name, mood in staff]}

    snap = {
        "ts": TS - 10, "riic_ts": TS - 40, "chars": ops, "tired": [],
        "rooms": [
            room("slot_12", "制造站", "赤金", ("砾", 9)),
            room("slot_31", "制造站", "中级作战记录", ("白雪", 8.5)),
            room("main", "控制中枢"), room("grid", "发电站"), room("trade", "贸易站", "龙门币"),
            room("bed", "宿舍", "", ("星熊", 24)), room("school", "训练室"),
        ],
    }
    link = {"automatic": False, "snapshot": snap}
    links = {skland.scope(account): link}
    monkeypatch.setattr(skland, "read", lambda _: {"links": links})
    monkeypatch.setattr(skland, "time", SimpleNamespace(time=lambda: TS))
    monkeypatch.setattr(skland, "bridge", lambda *_: pytest.fail("offline projection"))
    return account, snap, path


def test_read_only_exact_skills_product_and_station_matching(tmp_path, base):
    a, snap, path = base
    original = deepcopy(snap)
    view = growth_staff.snapshot(a, tmp_path, NOW)
    assert view["at"] == (NOW - timedelta(seconds=40)).isoformat()
    assert view["rooms"]["制造站1"]["slot"] == "slot_31"
    p = view["people"]
    assert p["白雪"]["mood"] == 8.5 and p["白雪"]["room"] == "制造站1"
    assert p["雷蛇"]["mood"] is None
    assert staff_skills.training(p["星熊"], p["雷蛇"]) == (60, "般若")
    assert staff_skills.training(p["星熊"], p["星熊"]) == (0, "")
    assert staff_skills.training(p["星熊"], p["白雪"]) == (0, "")
    assert staff_skills.training(p["杜宾"], p["白雪"]) == (25, "教官")
    assert staff_skills.training(p["杜宾"], p["阿米娅"]) == (25, "教官")
    assert not p["阿米娅"]["role"]
    assert staff_skills.factory(p["白雪"], "Battle Record") == (30, "作战指导录像")
    assert staff_skills.factory(p["白面鸮"], "Pure Gold") == (25, "莱茵科技·β")
    assert staff_skills.factory(p["砾"], "Pure Gold") == (35, "金属工艺·β")
    assert staff_skills.factory(p["砾"], "Battle Record") == (0, "")
    assert staff_skills.factory(p["白面鸮"]) == (0, "")
    assert staff_skills.factory(p["白面鸮"] | {"tired": True}, "Pure Gold") == (0, "")
    assert staff_skills.training(p["星熊"] | {"mood": 0}, p["雷蛇"]) == (0, "")
    assert "123456789" not in json.dumps(view)
    assert original == snap and not Ledger(tmp_path).path.exists()
    raw = json.loads(path.read_text("utf8"))
    raw["own_opers"][0]["elite"] = snap["chars"][0]["elite"] = 1
    path.write_text(json.dumps(raw), encoding="utf8")
    p = growth_staff.snapshot(a, tmp_path, NOW)["people"]
    assert staff_skills.training(p["星熊"], p["雷蛇"]) == (30, "重装专精·α")


@pytest.mark.parametrize("problem", ["stale", "future", "uid", "level", "invalid", "duplicate",
                                     "mood", "duty", "export", "conflict"])
def test_no_forecast_with_unusable_evidence(tmp_path, base, problem):
    a, snap, path = base
    if problem == "stale":
        snap["riic_ts"] = TS - 901
    if problem == "future":
        snap["riic_ts"] = TS + 1
    if problem == "uid":
        a.autopilot.expected_uid = "123456780"
    if problem == "level":
        snap["chars"][0]["level"] += 1
    if problem == "invalid":
        snap["field_invalid"] = True
    if problem == "duplicate":
        snap["rooms"][2]["staff"] = snap["rooms"][0]["staff"]
    if problem == "mood":
        snap["rooms"][0]["staff"][0]["mood"] = True
    if problem == "duty":
        snap["rooms"][-1]["staff"] = [{"name": "杜宾", "mood": 24}]
    if problem in ("export", "conflict"):
        doc = json.loads(path.read_text("utf8"))
        if problem == "export":
            doc["syncTime"] = (NOW - timedelta(days=1)).isoformat()
        else:
            doc["own_opers"][0]["charId"] = "wrong"
        path.write_text(json.dumps(doc), encoding="utf8")
    assert growth_staff.snapshot(a, tmp_path, NOW) == {}


@pytest.mark.parametrize(("value", "expected"), [("+32.5%", 32.5), ("0.26", 26), ("2O%", None)])
def test_exact_field_reading_does_not_refresh_training_clock(tmp_path, base, value, expected):
    a, snap, _ = base
    observed = []
    labels = [("制造站2", "Pure Gold"), ("制造站1", "Battle Record"), ("控制中枢", ""),
              ("发电站1", ""), ("贸易站1", "LMD"), ("宿舍1", "")]
    for room, (label, product) in zip(snap["rooms"][:-1], labels, strict=True):
        staff = [{"name": op["name"], "mood": int(op["mood"])} for op in room["staff"]]
        observed.append({"label": label, "product": product, "staff": staff, "slot": room["slot"],
                         "level": room["level"], "efficiency": value})
    snap["riic_ts"] = TS - 2000
    riic_field.store(tmp_path, a, skland.scope(a), {"at": TS, "rooms": observed, "drones": [0, 0]})
    view = growth_staff.snapshot(a, tmp_path, NOW)
    assert view["rooms"]["制造站1"].get("efficiency") == expected
    assert view["people"]["白雪"]["mood"] == 8
    assert "efficiency" not in view["rooms"]["宿舍1"]
    assert "训练室" not in view["rooms"]


def test_verified_assistant_displaces_older_dorm_but_not_a_newer_reading(tmp_path, base):
    a, snap, _ = base
    ledger = Ledger(tmp_path)
    staff = [{"name": "星熊", "mood": 23, "skill": "般若"}]
    facts = {"kind": "shift", "room": "训练室", "before": [], "plan": ["星熊"], "incoming": staff,
             "staff": {"kind": "assistant", "room": "训练室", "name": "星熊", "trainee": "雷蛇",
                       "min_morale": 10}}
    proof = {"kind": "shift", "room": "训练室", "after": ["星熊"], "staff": staff, "home": True}
    with ledger._open(write=True) as db:
        db.execute("""INSERT INTO actions (id,owner,account_id,step,target,outcome,facts,evidence,resolved_at)
                      VALUES ('helper',?,?,'base_shift','训练室','verified',?,?,?)""",
                   (identity(a), a.id, json.dumps(facts), json.dumps(proof),
                    (NOW - timedelta(seconds=10)).isoformat()))
    view = growth_staff.snapshot(a, tmp_path, NOW)
    assert view["people"]["星熊"]["duty"] == "协助" and view["people"]["星熊"]["mood"] == 23
    assert view["rooms"]["训练室"]["staff"] == ["星熊"] and not view["rooms"]["宿舍1"]["staff"]
    snap["riic_ts"] = TS
    snap["rooms"][-1]["staff"] = [{"name": "雷蛇", "duty": "受训", "mood": 24}]
    fresh = growth_staff.snapshot(a, tmp_path, NOW)
    assert fresh["people"]["雷蛇"]["duty"] == "受训"
    assert fresh["rooms"]["宿舍1"]["staff"] == ["星熊"]
    with ledger._open(write=True) as db:
        db.execute("UPDATE actions SET outcome='pending'")
    assert not growth_staff.snapshot(a, tmp_path, NOW)
