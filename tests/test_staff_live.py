"""Role-locked synthetic helper selection and targeted use of the existing RIIC picker."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_base_daily as base
import test_battles as battle
import test_operator_daily as op

from core.automation import base_daily, base_policy, daily_policy, staff_live
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.planners.monthly_card import game_date

ASSIST = {"kind": "assistant", "room": "训练室", "name": "协助甲", "trainee": "受训乙", "min_morale": 6, "replace": ""}
WORK = {"kind": "factory", "room": "制造站1", "name": "生产甲", "trainee": "", "min_morale": 10, "replace": "困倦乙"}
REST = {"kind": "dorm", "room": "宿舍1", "name": "困倦乙", "trainee": "", "min_morale": 0, "replace": ""}


class Live(battle.Session):
    def __init__(self, *frames):
        super().__init__(*frames)
        self.account.autopilot.daily = self.account.autopilot.daily.model_copy(update={
            "growth_staff": True, "base_shift": True, "growth_sanity": True,
            "growth_auto_train": True, "operator_training": True, "growth_factory": True,
            "training_actions": ["mastery"], "growth_station": 1, "full_rotation": False,
        })
        self.home.return_value = op.home()
        self.remaining = 6
        self.step, self.daily_digest, self.base_period = "growth_sanity", "parent", ""
        self.growth_binding = {"staff": "fixture"}
        self.growth_wait = None
        self.pending = False
        self.pending_id = "fixture"
        self.verified_count = 0
        self.finish_requested = lambda: False
        self.usage = {"base": base_policy.initial()}
        self.ledger = SimpleNamespace(data_dir=None, daily_usage=lambda *_: self.usage)

    def begin(self, target, facts):
        assert self.step == "base_shift" and self.daily_digest == facts["templates"] == "fixture"
        daily_policy.authorize(self.account.autopilot.daily, self.usage, game_date(), self.step, target, facts)
        self.pending = True
        super().begin(target, facts)

    def verified(self, evidence):
        _, target, facts = self.claims[-1]
        assert self.pending and daily_policy.settled(self.step, target, facts, evidence)
        base_policy.record(self.usage["base"], self.step, facts)
        self.pending = False
        self.verified_count += 1
        super().verified(evidence)


@pytest.fixture(autouse=True)
def inputs(monkeypatch):
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture")


def test_linked_binding_survives_own_morale_updates_but_not_a_different_recipe(tmp_path, monkeypatch):
    account = base.config(tmp_path, base_shift=True).accounts[0]
    box, snapshot, _ = base.adjust.sample.__wrapped__()
    monkeypatch.setattr(base_daily, "find_spec", lambda _: True)
    monkeypatch.setattr(base_daily, "local_roster", lambda *_: (snapshot, box))

    def digest(linked):
        return base_daily.inputs(account, tmp_path, "base_shift", linked=linked)[0]

    normal, linked = digest(False), digest(True)
    row = snapshot["rooms"][1]
    row["staff"][0]["mood"] = 10
    assert digest(True) == linked and digest(False) != normal
    row["product"] = "赤金"
    assert digest(True) != linked


def room(*labels):
    return battle.frame("训练室", ("返回", 75, 30), ("训练位空闲", 541, 278), *labels)


def path(status="待命", mood=18, after="协助甲"):
    return [
        battle.frame("控制中枢", ("训练室", 520, 380)),
        room(("添加协助干员", 796, 412)),
        battle.frame("选择协助干员", ("协助甲", 456, 287)),
        battle.frame("训练室协助", "协助干员:协助甲", status, f"心情{mood}/24", ("确认进驻", 999, 624)),
        room("协助干员:" + after, f"协助心情{mood}/24"), op.home(),
    ]


@pytest.mark.parametrize(("status", "mood"), [("待命", 6), ("休息中", 24)])
def test_select_helper_once_verify_identity_before_training_and_restore_parent(status, mood):
    s = Live(*path(status, mood))
    assert staff_live.apply(s, [ASSIST])
    assert not s.pending and s.usage["base"]["rooms"] == ["训练室"]
    assert s.growth_assistant == ASSIST and (s.step, s.daily_digest, s.base_period) == ("growth_sanity", "parent", "")
    _, target, facts = s.claims[0]
    with pytest.raises(SafetyViolationError):
        daily_policy.authorize(s.account.autopilot.daily, s.usage, game_date(), "base_shift", target, facts)
    assert not base_policy.settled("base_shift", target, facts, s.outcomes[0][1] | {"home": False})
    frames = path(status, mood)
    s.capture.side_effect = [frames[0], *frames[-2:]]
    assert not staff_live.apply(s, [ASSIST])
    assert len(s.claims) == 1
    s.capture.side_effect = [frames[0], room("协助干员:他人", "心情24/24")]
    with pytest.raises(ActionBlocked, match="不符"):
        staff_live.op._room(s, staff_live.op.UnitPage(op.home(), {}), {"name": ASSIST["trainee"], "kind": "mastery"})


@pytest.mark.parametrize(("status", "mood"), [("待命", 5), ("工作中", 24), ("休息中", 23), ("待命", 25)])
def test_never_submit_unavailable_or_low_morale_helper(status, mood):
    s = Live(*path(status, mood))
    with pytest.raises(ActionBlocked):
        staff_live.apply(s, [ASSIST])
    assert not s.claims and s.step == "growth_sanity"


def test_helper_mismatch_after_confirmation_stays_pending_and_blocks_replay():
    s = Live(*path(after="他人"))
    with pytest.raises(ActionBlocked):
        staff_live.apply(s, [ASSIST])
    assert s.pending and len(s.claims) == 1 and not s.outcomes
    with pytest.raises(ActionBlocked):
        staff_live.apply(s, [ASSIST])
    assert len(s.claims) == 1


def test_running_course_defers_without_choosing_helper():
    s = Live(path()[0], battle.frame("训练室", "训练中", "02:00:00", ("返回", 75, 30)), op.home())
    assert not staff_live.apply(s, [ASSIST])
    assert not s.claims and s.growth_wait and "复查训练室" in s.growth_wait["reason"]


@pytest.mark.parametrize("change", ["grant", "layout", "target", "same", "repeated", "remaining"])
def test_no_taps_without_matching_binding_and_unique_authorized_seat(change):
    s, requests = Live(), [ASSIST]
    if change == "grant":
        s.account.autopilot.daily.growth_staff = False
    elif change == "layout":
        s.growth_binding["staff"] = "stale"
    elif change == "target":
        requests = [WORK | {"room": "制造站2"}]
    elif change == "same":
        requests = [ASSIST | {"trainee": ASSIST["name"]}]
    elif change == "remaining":
        s.remaining = 1
        requests = [WORK, REST]
    else:
        requests = [WORK, WORK]
    with pytest.raises(ActionBlocked):
        staff_live.apply(s, requests)
    assert not s.actions


def shift(monkeypatch, s):
    """Exercise the ordinary picker checks, selection, final capture and room readback."""
    station, dorm = WORK["room"], REST["room"]
    labels = {station: (127, "作战记录"), dorm: (225, "")}
    rows = {station: {"product": "Battle Record", "limit": 1}, dorm: {"product": "", "limit": 5}}
    moods = {WORK["name"]: 17, REST["name"]: 3}
    b = object.__new__(staff_live.Targeted)
    b.live, b.account, b.day = s, s.account, game_date()
    b.ledger = s.ledger
    b.check, b.identified, b.token, b.validate_commit = Mock(), True, None, None
    b.data, b.period, b.full, b.usage = None, s.base_period, False, s.usage["base"]
    b.requests = {station: WORK, dorm: REST}
    b.field = {station: [REST["name"]], dorm: []}
    b.moods, b.cloud_moods, b.released, b.changes = {}, {}, {}, []
    b.done, b.matched, b.pool, b.banned = set(), set(), set(moods), set()
    b.counts = (1, 1, 1)
    b.roster = {name: [] for name in moods}
    monkeypatch.setattr(base_daily.riic_field, "store", Mock())
    monkeypatch.setattr(base_daily.skland, "scope", lambda _: "fixture")

    def picker(im, label, *args):
        selected = {b.requests[label]["name"]} if im == "picked" else set(b.field[label])
        if im == "removed":
            selected.clear()
        return 884, dict.fromkeys(moods, (440, 150)), selected, set(moods) - selected

    def touch(im, x, y, delay, *, tag):
        if tag.startswith("提交"):
            b.validate_commit(im, x, y)
            b.validate_commit = None
        if tag == "下岗选择":
            return "removed"
        return "picked" if tag == "上岗选择" else "picker"

    def person(name):
        return {"name": name, "mood": moods[name], "skill": "测试"}

    b.reader = SimpleNamespace(cards=lambda _: labels, room_picker=picker, verify_choice=lambda _, n: person(n),
                               efficiency=lambda *_: "+15%")
    b.room_readback = lambda im, label, roster: (im, [person(b.requests[label]["name"])])
    b.touch = touch
    return b, rows, moods


@pytest.mark.parametrize("capacity", [1, 3])
def test_targeted_station_then_dorm_only_move_scanned_candidate_and_released_worker(monkeypatch, capacity):
    s = Live()
    s.step, s.daily_digest, s.base_period = "base_shift", "fixture", base_policy.period()
    b, rows, moods = shift(monkeypatch, s)
    rows["制造站1"]["limit"] = capacity
    for label, row in rows.items():
        staff = [{"name": n, "mood": moods[n]} for n in b.field[label]]
        b.staff_room("detail", label, row, staff, b.roster)
    assert b.matched == set(b.requests)
    assert b.field == {"制造站1": [WORK["name"]], "宿舍1": [REST["name"]]}
    assert [f["staff"] for _, _, f in s.claims] == [WORK, REST]
    assert s.verified_count == 2 and not s.pending
    assert s.usage["base"]["rooms"] == ["制造站1", "宿舍1"]
    b.staff_room("detail", "制造站1", rows["制造站1"], [{"name": WORK["name"], "mood": 17}], b.roster)
    assert len(s.claims) == 2
    b.field["制造站1"] = []
    with pytest.raises(ActionBlocked, match="本班"):
        b.staff_room("detail", "制造站1", rows["制造站1"], [], b.roster)


@pytest.mark.parametrize("case", ["busy", "low", "different", "healthy"])
def test_targeted_shift_never_substitutes_a_different_worker(monkeypatch, case):
    s = Live()
    s.step, s.daily_digest, s.base_period = "base_shift", "fixture", base_policy.period()
    b, rows, moods = shift(monkeypatch, s)
    if case == "busy":
        b.field["控制中枢"] = [WORK["name"]]
    elif case == "low":
        moods[WORK["name"]] = 9
        b.cancel_choice = lambda *args: "detail"
    elif case == "different":
        b.requests["制造站1"] = WORK | {"replace": "未知"}
    else:
        moods[REST["name"]] = 7
    with pytest.raises(ActionBlocked):
        b.staff_room("detail", "制造站1", rows["制造站1"], [{"name": REST["name"], "mood": moods[REST["name"]]}], b.roster)
    assert not s.claims
