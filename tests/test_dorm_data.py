"""Synthetic linked snapshots and consecutive local, whole-point observations."""

from copy import deepcopy

import pytest
import test_staff_skills as fixtures

from core.planners.riic_review import skills
from core.services import dorm_recovery, growth_staff, riic_field, skland

NOW, TS = fixtures.NOW, fixtures.TS
ROOM, DEER = "宿舍1", "九色鹿"


@pytest.fixture
def linked(tmp_path, monkeypatch):
    return fixtures.base.__wrapped__(tmp_path, monkeypatch)


def person(name, elite=0, *, level=1, mood=None, room=""):
    available = skills({name: {"elite": elite, "level": level}})[name]
    return {"name": name, "room": room, "mood": mood, "duty": "", "tired": False, "skills": available}


def state(*occupants):
    room = {"staff": [op["name"] for op in occupants], "limit": 5, "level": 5, "comfort": 5000}
    people = {DEER: person(DEER, 2, mood=6, room="加工站")}
    people.update({op["name"]: op | {"room": ROOM} for op in occupants})
    return {"people": people, "rooms": {ROOM: room}}


@pytest.mark.parametrize("value,expected", [(0, 0), (1705, 1705), (5000, 2000),
                                            (-1, None), (True, None), ("1200", None), (5001, None)])
def test_skland_uses_real_comfort_and_never_rounds_dorm_mood_up(linked, value, expected):
    account, _, _ = linked
    actor = {"charId": "fixture", "ap": 8640000 - 1}
    beds = [{"slotId": "bed", "level": 2, "chars": [actor], "comfort": value}]
    uid = account.autopilot.expected_uid
    record = {"uid": uid, "official": True, "channel": "官服", "name": "demo",
              "info": {"status": {"uid": uid, "name": "demo"}, "currentTs": TS,
                       "building": {"dormitories": beds}}}
    room, = skland.project(account, [record], 0, TS)["rooms"]
    assert room.get("comfort") == expected
    assert room["staff"][0]["mood"] == 23.9


def test_bound_role_skills_and_dorm_comfort_are_read_only(linked, tmp_path):
    account, snap, _ = linked
    snap["rooms"][-2]["comfort"] = 1138
    original = deepcopy(snap)
    view = growth_staff.snapshot(account, tmp_path, NOW)
    assert snap == original
    assert "阿米娅" in dorm_recovery.candidates(view)
    quote = dorm_recovery.estimate(view, ROOM, DEER, helper="阿米娅")
    assert quote["rate"] == 2.3052 and quote["helpers"] == ["阿米娅"]
    assert quote["comfort"] == 1138 and quote["base"] == 1.7 and quote["bonus"] == 0.15


@pytest.mark.parametrize("level,gain", [(1, 0.20), (30, 0.25)])
def test_one_active_group_skill_per_bedroom_plus_unambiguous_target(level, gain):
    view = state(person("杜林", level=level, mood=24), person("阿米娅", 2, mood=24))
    view["people"]["闪灵"] = person("闪灵", 2)
    old = deepcopy(view)
    quote = dorm_recovery.estimate(view, ROOM, DEER, helper="闪灵")
    assert quote["rate"] == pytest.approx(4 + gain + 0.75)
    assert set(quote["helpers"]) == {"杜林", "闪灵"} and view == old
    # A second non-full or unknown resident can take the single-target effect.
    for mood in (23, None):
        view["people"]["阿米娅"]["mood"] = mood
        quote = dorm_recovery.estimate(view, ROOM, DEER, helper="闪灵")
        assert quote["bonus"] == gain and quote["helpers"] == ["杜林"]


def test_power_skill_uses_confirmed_facilities_and_does_not_stack_with_weaker_group():
    view = state(person("流明", 2, mood=16), person("夜莺", 2, mood=12))
    view["rooms"].update({f"发电站{i}": {"staff": []} for i in (1, 2, 3)})
    quote = dorm_recovery.estimate(view, ROOM, DEER)
    assert quote["helpers"] == ["流明"] and quote["rate"] == 4.3


def test_shared_recovery_changes_category_without_double_counting():
    view = state(person("杜林", level=30, mood=24))
    op = view["people"]["冰酿"] = person("冰酿", 2)
    # Unknown idle mood may divide the benefit between two residents.
    assert dorm_recovery.estimate(view, ROOM, DEER, helper="冰酿")["rate"] == 4.4
    op["mood"] = 24
    quote = dorm_recovery.estimate(view, ROOM, DEER, helper="冰酿")
    assert quote["rate"] == 5.05 and set(quote["helpers"]) == {"杜林", "冰酿"}
    view["people"]["杜林"]["mood"] = None
    assert dorm_recovery.estimate(view, ROOM, DEER, helper="冰酿")["rate"] == 4.4


@pytest.mark.parametrize("issue", ["tired", "assigned", "another_room", "reserved", "unowned",
                                   "invalid_mood", "locked", "fake", "self", "swap"])
def test_candidates_protect_all_other_assignments(issue):
    view = state()
    name = {"swap": "菲亚梅塔", "self": "霜叶"}.get(issue, "闪灵")
    source = person(name, 2 if name != "霜叶" else 1)
    view["people"][name] = source
    if issue == "tired":
        source["tired"] = True
    if issue == "assigned":
        source["duty"] = "协助"
    if issue == "another_room":
        view["rooms"]["宿舍2"] = {"staff": [name]}
    if issue == "reserved":
        view["originals"] = {"制造站1": {"before": [name]}}
    if issue == "unowned":
        source["name"] = "其他"
    if issue == "invalid_mood":
        source["mood"] = 0
    if issue in ("locked", "fake"):
        for s in source["skills"]:
            s.update({"name": "无效技能"} if issue == "fake" else {"status": "未解锁"})
    assert name not in dorm_recovery.candidates(view)
    assert dorm_recovery.estimate(view, ROOM, DEER, helper=name)["rate"] is None


def scan(snap, stamp, mood):
    labels = [("制造站2", "Pure Gold"), ("制造站1", "Battle Record"), ("控制中枢", ""),
              ("发电站1", ""), ("贸易站1", "LMD"), ("宿舍1", "")]
    rooms = []
    for row, (label, product) in zip(snap["rooms"][:-1], labels, strict=True):
        staff = [{"name": op["name"], "mood": int(op["mood"])} for op in row["staff"]]
        if label == ROOM:
            staff[0]["mood"] = mood
        rooms.append({"label": label, "staff": staff, "slot": row["slot"],
                      "level": row["level"], "product": product})
    return {"at": stamp, "rooms": rooms, "drones": [0, 0]}


@pytest.mark.parametrize("issue", ["none", "disabled", "other_role", "other_device", "full",
                                   "brief", "stale", "room", "crew", "changed", "decline", "implausible"])
def test_actual_rate_requires_unchanged_scans_and_no_reassignment(tmp_path, linked, issue):
    account, snap, _ = linked
    account.autopilot.daily.growth_dorms = issue != "disabled"
    snap["riic_ts"] = TS - 40000
    snap["rooms"][-2]["comfort"] = 2000
    first = account.model_copy(deep=True)
    if issue == "other_role":
        first.autopilot.expected_uid = "11111111"
    if issue == "other_device":
        first.emulator.adb_endpoint = "fixture-other"
    delay = {"brief": 1200, "stale": 9 * 3600}.get(issue, 7200)
    old = scan(snap, TS - delay, 2 if issue != "full" else 19)
    if issue == "room":
        old["rooms"][-1]["level"] += 1
    if issue == "crew":
        old["rooms"][-1]["staff"].append({"name": "雷蛇", "mood": 15})
    riic_field.store(tmp_path, first, skland.scope(first), old)
    if issue in ("none", "decline"):
        mid = scan(snap, TS - 600, 9 if issue == "decline" else 6)
        riic_field.store(tmp_path, account, skland.scope(account), mid)
    if issue == "changed":
        riic_field.store(tmp_path, account, skland.scope(account), {"changed_at": TS - 100})
    latest = scan(snap, TS, {"full": 24, "implausible": 23}.get(issue, 7))
    original = deepcopy(latest)
    riic_field.store(tmp_path, account, skland.scope(account), latest)
    assert latest == original
    view = growth_staff.snapshot(account, tmp_path, NOW)
    result = dorm_recovery.estimate(view, ROOM, "星熊")
    assert result["comfort"] is None  # A new scan does not refresh cloud furniture.
    if issue == "none":
        assert result["rate"] == result["measured"] == 2.5
        quote = dorm_recovery.estimate(view, ROOM, "星熊", helper="阿米娅")
        assert quote["measured"] is None and quote["rate"] == 1.85
    else:
        assert result["rate"] == 1.7 and result["measured"] is None
