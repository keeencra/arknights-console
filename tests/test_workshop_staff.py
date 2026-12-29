"""Synthetic workshop occupation, actual per-seat daily claims and safe restoration."""

import json
from unittest.mock import Mock

import pytest
import test_base_income as cloud
import test_battles as battle
import test_operator_daily as op
import test_production_return as staffing
import test_staff_live as picker

from core.automation import (
    base_policy,
    growth_staffing,
    growth_supply,
    staff_live,
    workshop_journal,
)
from core.automation import workshop_staff as seat
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.planners.monthly_card import game_date

ROOM = "加工站"
WORKER, OTHER = "生产甲", "困倦乙"
FLAGS = {"growth_staff": False, "growth_workshop": True, "growth_expand": True,
         "material_craft": True, "growth_auto_train": True, "growth_sanity": True, "base_shift": True}


def supply():
    people = {
        WORKER: {"room": "", "mood": None, "duty": "", "tired": False},
        OTHER: {"room": "", "mood": None, "duty": "", "tired": False},
    }
    rooms = {"宿舍1": {"staff": [], "limit": 5}}
    return {"revision": "fixture", "staff": {"people": people, "rooms": rooms}}


def room(name, mood):
    labels = (["加工干员:" + name, f"加工心情{mood}/24", ("更换加工干员", 920, 430), ("撤下加工干员", 915, 540)]
              if name else ["加工位空闲", ("添加加工干员", 902, 440)])
    return battle.frame(ROOM, ("返回", 40, 27), *labels)


def hub():
    return battle.frame("控制中枢", (ROOM, 410, 355))


def route(old=OTHER, name=WORKER, *, current=3, mood=18, status="待命", after=None, extra=""):
    screens = [hub(), room(old, current)]
    before = "原加工干员:" + old if old else "加工位空闲"
    if name:
        screens += [battle.frame("选择加工干员", (name, 552, 307)),
                    battle.frame("加工站进驻", before, "加工干员:" + name, status, f"心情{mood}/24",
                                 ("确认进驻", 980, 624), extra)]
    else:
        screens += [battle.frame("加工站撤岗", before, ("确认撤下", 980, 625), extra)]
    return [*screens, room(name if after is None else after, mood), op.home()]


@pytest.fixture(autouse=True)
def fixture_data(monkeypatch):
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture")
    monkeypatch.setattr(growth_supply, "revision", lambda *_: "fixture")


def session(*frames):
    s = picker.Live(*frames)
    s.account.autopilot.daily = s.account.autopilot.daily.model_copy(update=FLAGS)
    return s


def test_inspect_and_verify_seat_without_changing_or_filling_an_unknown_seat():
    s = session(hub(), room("LanCet-2", 15), op.home(), hub(), room("", 0), op.home())
    assert seat.inspect(s, {"people": {"Lancet-2": {}}}) == {"name": "Lancet-2", "mood": 15}
    assert seat.inspect(s) == {"name": "", "mood": None}
    assert not s.claims and (s.step, s.daily_digest, s.base_period) == ("growth_sanity", "parent", "")
    for labels in ([], ["加工干员:甲"], ["加工位空闲", "加工干员:乙"], ["加工干员:甲", "加工心情30/24"]):
        with pytest.raises(ActionBlocked):
            seat.inspect(session(hub(), battle.frame(ROOM, ("返回", 40, 27), *labels)))


@pytest.mark.parametrize("old", [OTHER, ""])
def test_real_ledger_reversible_seat_and_role_scoped_claim(tmp_path, monkeypatch, old):
    account, _, _ = cloud.base.__wrapped__(monkeypatch)
    account.autopilot.daily = account.autopilot.daily.model_copy(update=FLAGS)
    s = staffing.session(account, tmp_path)
    s.growth_binding["staff"] = "fixture"
    s.tap, s.home = Mock(), Mock(return_value=op.home())
    s.capture = Mock(side_effect=[*route(old), *route(WORKER, old, current=18, mood=20)])
    before = {"name": old, "mood": 3 if old else None}
    with workshop_journal.moving(account, "fixture", before, WORKER, False):
        assert seat.apply(s, supply(), s.ledger.daily_usage(account, game_date()), before, WORKER, 3)
    assert not s.pending and workshop_journal.snapshot(account, tmp_path)["restore"] == {
        "original": old, "current": WORKER,
    }
    with s.ledger._open() as db:
        saved = json.loads(db.execute("SELECT facts FROM actions").fetchone()[0])
    with pytest.raises(SafetyViolationError):
        s.ledger.claim(account, "base_shift", ROOM, saved)
    active = {"name": WORKER, "mood": 18}
    with workshop_journal.moving(account, "fixture", active, old, True):
        assert seat.apply(s, supply(), s.ledger.daily_usage(account, game_date()), active, old, 1, restoring=True)
    assert not s.pending and s.verified_count == 2
    assert workshop_journal.snapshot(account, tmp_path)["restore"] is None
    assert s.ledger.daily_usage(account, game_date())["base"]["rooms"] == [ROOM]


@pytest.mark.parametrize("bad", ["busy", "resting", "low", "stale", "other", "cost", "revoked", "bound",
                                 "quota", "bed", "room", "full", "duplicate", "tired", "unknown"])
def test_no_claim_for_unconfirmed_or_unsafe_candidate(bad):
    setup = {"busy": {"status": "工作中"}, "resting": {"status": "休息中"}, "low": {"mood": 4},
             "stale": {"current": 5}, "other": {"old": "换过的干员"}, "cost": {"extra": "消耗源石"}}
    s = session(*route(**setup.get(bad, {})))
    plan = supply()
    worker = plan["staff"]["people"][WORKER]
    if bad == "revoked":
        s.account.autopilot.daily.growth_workshop = False
    if bad == "bound":
        s.growth_binding["staff"] = "wrong"
    if bad == "quota":
        s.remaining = 1
    if bad == "bed":
        s.usage["base"]["rooms"] = ["宿舍1"]
    if bad == "room":
        worker["room"] = "训练室"
    if bad == "full":
        plan["staff"]["rooms"]["宿舍1"]["staff"] = list("甲乙丙丁戊")
    if bad == "duplicate":
        plan["staff"]["people"][WORKER + " "] = worker
    if bad == "tired":
        worker["tired"] = True
    if bad == "unknown":
        del plan["staff"]["people"][WORKER]
    with pytest.raises(ActionBlocked):
        seat.apply(s, plan, s.usage, {"name": OTHER, "mood": 3}, WORKER, 6, bed="宿舍1")
    assert not s.pending and not s.claims and s.step == "growth_sanity"


def test_workshop_and_vacant_bed_use_both_receipts_under_one_grant(monkeypatch):
    s = session(*route(status="休息中", mood=24))
    plan = supply()
    plan["staff"]["people"][WORKER].update(room="宿舍1", mood=24)
    plan["staff"]["rooms"]["宿舍1"]["staff"] = [WORKER]
    original = {"name": OTHER, "mood": 3}
    base, rows, _ = picker.shift(monkeypatch, s)
    base.field["制造站1"] = []
    base.period = s.usage["base"]["period"]

    def apply(requests):
        rest, = requests
        assert s.verified_count == 1
        base.requests = {"宿舍1": rest}
        base.staff_room("picker", "宿舍1", rows["宿舍1"], [], base.roster)
        growth_staffing.authorize(s.account, None, s.claims[-1][2])

    monkeypatch.setattr(staff_live, "Targeted", lambda _: Mock(apply=apply))
    assert seat.apply(s, plan, s.usage, original, WORKER, 6, bed="宿舍1")
    assert not s.pending and s.verified_count == 2 and s.usage["base"]["rooms"] == [ROOM, "宿舍1"]
    assert s.outcomes[1][1]["after"] == [OTHER]
    facts = s.claims[-1][2]
    with (growth_staffing.verified_plan(s.account, [facts["staff"]], templates="fixture", revision="fixture"),
          pytest.raises(SafetyViolationError)):
        growth_staffing.authorize(s.account, None, facts)


def test_bad_receipt_keeps_pending_and_cannot_replay():
    s = session(*route(after=OTHER))
    for _ in range(2):
        with pytest.raises(ActionBlocked):
            seat.apply(s, supply(), s.usage, {"name": OTHER, "mood": 3}, WORKER, 5)
    assert len(s.claims) == 1 and s.pending and not s.outcomes


@pytest.mark.parametrize(("mood", "minimum"), [(0, 1), (3, 4), (9, 10)])
def test_only_worker_can_take_the_vacant_bed_and_return(tmp_path, monkeypatch, mood, minimum):
    account, _, _ = cloud.base.__wrapped__(monkeypatch)
    account.autopilot.daily = account.autopilot.daily.model_copy(update=FLAGS)
    s = staffing.session(account, tmp_path)
    s.growth_binding["staff"] = "fixture"
    s.tap, s.home = Mock(), Mock(return_value=op.home())
    s.capture = Mock(side_effect=[*route(OTHER, "", current=mood),
                                  *route("", OTHER, mood=24, status="休息中")])
    s.usage = s.ledger.daily_usage(account, game_date())
    base, rows, moods = picker.shift(monkeypatch, s)
    moods[OTHER] = mood
    base.period = s.usage["base"]["period"]
    base.field["制造站1"] = []
    plan = supply()
    del plan["staff"]["people"][WORKER]
    plan["staff"]["people"][OTHER].update(room=ROOM, mood=mood)

    def to_dorm(requests):
        rest, = requests
        base.requests = {"宿舍1": rest}
        base.staff_room("picker", "宿舍1", rows["宿舍1"], [], base.roster)

    monkeypatch.setattr(staff_live, "Targeted", lambda _: Mock(apply=to_dorm))
    actual = {"name": OTHER, "mood": mood}
    with workshop_journal.moving(account, "fixture", actual, "", False):
        assert seat.apply(s, plan, s.usage, actual, "", minimum, bed="宿舍1")
    assert s.verified_count == 2 and not s.pending
    assert workshop_journal.snapshot(account, tmp_path)["restore"] == {"original": OTHER, "current": ""}
    with s.ledger._open() as db:
        release, dorm = (json.loads(raw) for raw, in db.execute("SELECT facts FROM actions ORDER BY rowid"))
    assert release["plan"] == [] and dorm["plan"] == [OTHER]
    assert not seat.valid_shift(ROOM, release | {"mood_before": {OTHER: minimum}})
    assert not seat.valid_shift(ROOM, release | {"mood_before": {OTHER: True}})
    assert not seat.valid_shift(ROOM, release | {"staff": release["staff"] | {"bed": ""}})
    assert not seat.authorized(account.autopilot.daily, [release["staff"]])
    for change in ({"name": WORKER}, {"room": "宿舍2"}, {"required": minimum + 1}):
        assert not seat.authorized(account.autopilot.daily, [release["staff"], dorm["staff"] | change])
    plan["staff"]["people"][OTHER].update(room="宿舍1", mood=24)
    plan["staff"]["rooms"]["宿舍1"]["staff"] = [OTHER]
    empty = {"name": "", "mood": None}
    with workshop_journal.moving(account, "fixture", empty, OTHER, True, staff=plan["staff"]):
        assert seat.apply(s, plan, s.ledger.daily_usage(account, game_date()), empty, OTHER, 1, restoring=True)
    assert s.verified_count == 3 and not workshop_journal.snapshot(account, tmp_path)["restore"]
    assert not workshop_journal.snapshot(account, tmp_path)["beds"]


@pytest.mark.parametrize("bad", [
    "empty", "no_bed", "busy", "full", "wrong_room", "budget", "enough", "unknown", "zero", "excess", "bool",
])
def test_lone_operator_stays_at_work_unless_the_entire_rest_plan_is_confirmed(bad):
    s = session()
    plan = supply()
    bed = {"no_bed": "", "wrong_room": "发电站1"}.get(bad, "宿舍1")
    if bad == "busy":
        s.usage["base"]["rooms"].append("宿舍1")
    if bad == "full":
        plan["staff"]["rooms"]["宿舍1"]["staff"] = list("甲乙丙丁戊")
    if bad == "budget":
        s.remaining = 1
    old = "" if bad == "empty" else OTHER
    mood = {"enough": 4, "unknown": None}.get(bad, 3)
    minimum = {"zero": 0, "excess": 11, "bool": True}.get(bad, 4)
    with pytest.raises(ActionBlocked):
        seat.apply(s, plan, s.usage, {"name": old, "mood": mood}, "", minimum, bed=bed)
    assert not s.pending and not s.actions


def test_ordinary_staff_grant_does_not_allow_workshop_or_unverified_dismissal():
    s = session(*route())
    assert seat.apply(s, supply(), s.usage, {"name": OTHER, "mood": 3}, WORKER, 6)
    p, facts, evidence = s.account.autopilot.daily, s.claims[0][2], s.outcomes[0][1]
    assert not base_policy.settled("base_shift", ROOM, facts, evidence | {"home": False})
    assert not base_policy.settled("base_shift", ROOM, facts, evidence | {"staff": []})
    assert not base_policy.allowed(p, s.usage["base"], "base_shift", ROOM, facts | {"plan": []})
    assert not base_policy.allowed(p, s.usage["base"], "base_shift", ROOM,
                                   facts | {"staff": facts["staff"] | {"restoring": 1}})
    p.growth_workshop, p.growth_staff = False, True
    assert not base_policy.allowed(p, s.usage["base"], "base_shift", ROOM, facts)
    with (growth_staffing.verified_plan(s.account, [facts["staff"]], templates="fixture", revision="fixture"),
          pytest.raises(SafetyViolationError)):
        growth_staffing.authorize(s.account, None, facts)


def bed_picker(monkeypatch, s, before, after, mood=24):
    base, rows, moods = picker.shift(monkeypatch, s)
    dorm = "宿舍1"
    base.field = {dorm: list(before)}
    base.period = s.usage["base"]["period"]
    moods.update(dict.fromkeys(moods, mood))
    base.room_readback = lambda im, label, roster: (im, [{"name": n, "mood": mood} for n in after])

    def apply(requests):
        row, = requests
        base.requests = {dorm: row}
        staff = [{"name": n, "mood": mood} for n in before]
        base.staff_room("picker", dorm, rows[dorm], staff, base.roster)
        assert base.matched == {dorm}

    monkeypatch.setattr(staff_live, "Targeted", lambda _: Mock(apply=apply))
    return base


@pytest.mark.parametrize("manual", [False, True])
def test_return_borrowed_worker_from_workshop_to_a_recorded_bed(tmp_path, monkeypatch, manual):
    from core.automation import workshop_cycle
    from core.services import growth_staff

    account, _, _ = cloud.base.__wrapped__(monkeypatch)
    account.autopilot.daily = account.autopilot.daily.model_copy(update=FLAGS)
    s = staffing.session(account, tmp_path)
    s.growth_binding["staff"] = "fixture"
    s.tap, s.home = Mock(), Mock(return_value=op.home())
    s.capture = Mock(side_effect=[*route("", WORKER, mood=24, status="休息中"),
                                  *route(WORKER, "", current=20)])
    plan = supply()
    plan["staff"]["people"][WORKER].update(room="宿舍1", mood=24)
    plan["staff"]["rooms"]["宿舍1"]["staff"] = [WORKER]
    empty = {"name": "", "mood": None}
    with workshop_journal.moving(account, "fixture", empty, WORKER, False, staff=plan["staff"]):
        assert seat.apply(s, plan, s.ledger.daily_usage(account, game_date()), empty, WORKER, 1)
    current = {"name": WORKER, "mood": 20}
    with workshop_journal.moving(account, "fixture", current, "", True):
        assert seat.apply(s, plan, s.ledger.daily_usage(account, game_date()), current, "", 1, restoring=True)
    s.usage = s.ledger.daily_usage(account, game_date())
    assert workshop_journal.snapshot(account, tmp_path)["beds"] == {
        "宿舍1": {"original": [WORKER], "current": []},
    }
    bed_picker(monkeypatch, s, [], [WORKER], mood=20)
    observed = supply()["staff"]
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: observed)
    if manual:
        observed["rooms"]["宿舍1"]["staff"] = [OTHER]
        with pytest.raises(ActionBlocked, match="名单已变化"):
            workshop_cycle.finish(s, "达标")
        assert workshop_journal.snapshot(account, tmp_path)["beds"] and s.verified_count == 2
        return
    assert "已恢复" in workshop_cycle.finish(s, "达标")
    assert not workshop_journal.snapshot(account, tmp_path)["beds"] and s.verified_count == 3
    assert not s.pending


def test_same_period_vacate_only_a_rested_temporary_worker(monkeypatch):
    s = session()
    s.usage["base"]["rooms"] = ["宿舍1"]
    bed_picker(monkeypatch, s, [OTHER], [])
    assert seat.restore_bed(s, supply(), s.usage, "宿舍1", [OTHER], [])
    facts = s.claims[0][2]
    assert facts["staff"]["name"] == OTHER and facts["incoming"] == [] and facts["plan"] == []
    assert not seat.valid_shift("宿舍1", facts | {"mood_before": {OTHER: 23}})


@pytest.mark.parametrize("bad", ["tired", "unmatched", "replace", "wrong", "unavailable", "revoked", "pending"])
def test_dorm_recovery_rejects_interference_before_claim(monkeypatch, bad):
    s = session()
    before, after = [OTHER], []
    base = bed_picker(monkeypatch, s, before, after, mood=23 if bad == "tired" else 24)
    if bad == "unmatched":
        base.field["宿舍1"] = [WORKER]
    if bad == "replace":
        after = [WORKER]
    if bad == "unavailable":
        base.pool.clear()
    if bad == "revoked":
        s.account.autopilot.daily.growth_workshop = False
    if bad == "pending":
        s.pending = True
    with pytest.raises(ActionBlocked):
        seat.restore_bed(s, supply(), s.usage, "制造站1" if bad == "wrong" else "宿舍1", before, after)
    assert not s.claims and s.step == "growth_sanity"


@pytest.mark.parametrize("known", [True, False])
def test_mismatched_resting_status_never_overwrites_a_bed(known):
    s = session(*route("", WORKER, status="待命" if known else "休息中", mood=24))
    plan = supply()
    if known:
        plan["staff"]["people"][WORKER].update(room="宿舍1", mood=24)
        plan["staff"]["rooms"]["宿舍1"]["staff"] = [WORKER]
    with pytest.raises(ActionBlocked, match="原宿舍"):
        seat.apply(s, plan, s.usage, {"name": "", "mood": None}, WORKER, 1)
    assert not s.claims
