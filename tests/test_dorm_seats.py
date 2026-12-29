"""Synthetic picker and ledger transactions for the two extra dorm permissions."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_base_income as cloud
import test_operator_daily as op
import test_production_return as staffing
import test_staff_live as picker
import test_workshop_staff as bench

from core.automation import base_policy, growth_staffing, growth_supply, staff_live
from core.automation import workshop_journal as journal
from core.automation import workshop_staff as seats
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.planners.monthly_card import game_date
from core.planners.riic_review import skills

DEER, HELPER, BED = "九色鹿", "杜林", "宿舍1"
EMPTY = {"name": "", "mood": None}
FLAGS = bench.FLAGS | {"growth_karma": True, "growth_karma_shifts": True, "growth_dorms": True}


def usage(s):
    return s.ledger.daily_usage(s.account, game_date())


def roster(mood=4):
    skill = skills({HELPER: {"level": 30, "elite": 0}})[HELPER]
    people = {
        HELPER: {"name": HELPER, "skills": skill, "room": "", "duty": "", "tired": False, "mood": None},
        DEER: {"name": DEER, "skills": [], "room": BED, "duty": "", "tired": False, "mood": mood},
    }
    rooms = {BED: {"level": 5, "limit": 5, "staff": [DEER]}}
    return {"revision": "fixture", "growth_dorms": True, "dorm_goal": 8,
            "staff": {"people": people, "rooms": rooms}, "workshop": {"beds": {}}}


@pytest.fixture
def session(tmp_path, monkeypatch):
    account, _, _ = cloud.base.__wrapped__(monkeypatch)
    account.autopilot.daily = account.autopilot.daily.model_copy(update=FLAGS)
    s = staffing.session(account, tmp_path)
    s.growth_binding["staff"] = "fixture"
    s.tap, s.home, s.capture = Mock(), Mock(return_value=op.home()), Mock()
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture")
    monkeypatch.setattr(growth_supply, "revision", lambda *_: "fixture")
    return s


@pytest.fixture
def ui(session, monkeypatch):
    """Replace only screenshots, card coordinates and the enclosing base scans."""
    s = session
    view = SimpleNamespace(moods={DEER: 4, HELPER: 24}, crew=[DEER], skill="嗜睡",
                           busy=False, bad_receipt=False, changed=False, visits=0)

    def apply(controller, requests):
        request, = requests
        s.usage = usage(s)
        base, rows, _ = picker.shift(monkeypatch, s)
        base.roster = dict.fromkeys(view.moods, ())
        base.pool = set(base.roster)
        base.field = {BED: list(view.crew), "制造站1": [HELPER] if view.busy else []}
        base.requests = {BED: request}
        view.visits += 1

        def person(name):
            return {"name": name, "mood": view.moods[name],
                    "skill": view.skill if name == HELPER else ""}

        def select(im, *args):
            active = set(view.crew)
            if im in ("picked", "removed"):
                active ^= {request["name"]}
            return 884, dict.fromkeys(view.moods, (440, 150)), active, set(view.moods) - active

        def verify(im, name):
            if view.changed and s.pending:
                return person(name) | {"skill": "其他技能"}
            return person(name)

        def readback(im, *args):
            view.crew = sorted(set(view.crew) ^ {request["name"]})
            observed = [person(n) for n in view.crew]
            if view.bad_receipt:
                observed[0]["mood"] = 0
            return im, observed

        base.reader.room_picker = select
        base.reader.verify_choice = verify
        base.room_readback = readback
        base.staff_room("detail", BED, rows[BED], [person(n) for n in view.crew], base.roster)
        assert base.matched == {BED}

    monkeypatch.setattr(staff_live.Targeted, "__init__", lambda *_: None)
    monkeypatch.setattr(staff_live.Targeted, "apply", apply)
    return view


def snapshot(s):
    return journal.snapshot(s.account, s.ledger.data_dir, revision="fixture")


def test_rest_helper_early_return_and_removal_each_have_one_checked_receipt(session, ui):
    s = session
    plan = roster()
    staff = plan["staff"]
    actor = staff["people"][DEER]
    actor["room"] = seats.ROOM
    staff["rooms"][BED]["staff"] = ui.crew = []
    s.capture.side_effect = [*bench.route(DEER, "", current=4),
                             *bench.route("", DEER, mood=8, status="休息中")]
    actual = {"name": DEER, "mood": 4}
    with (journal.observed(s.account, "fixture", actual),
          journal.moving(s.account, "fixture", actual, "", False, staff)):
        assert seats.apply(s, plan, usage(s), actual, "", 8, bed=BED, relay=True)
    assert usage(s)["base"]["workshop_rests"] == {BED: [DEER]}
    plan["workshop"] = snapshot(s)
    assert plan["workshop"]["beds"][BED]["required"] == 8
    actor["room"] = BED
    staff["rooms"][BED]["staff"] = ui.crew
    plan.update(workshop_shifted=[BED], workshop_rests={BED: [DEER]})
    assert seats.assist(s, plan, usage(s), BED, HELPER)
    assert not usage(s)["base"]["workshop_rests"]
    plan["workshop"] = snapshot(s)
    assert plan["workshop"]["beds"][BED] == {
        "original": [], "current": sorted([DEER, HELPER]), "helpers": [HELPER], "required": 8,
    }
    staff["rooms"][BED]["staff"] = ui.crew
    actor["mood"] = 8
    with journal.moving(s.account, "fixture", EMPTY, DEER, True, staff):
        assert seats.apply(s, plan, usage(s), EMPTY, DEER, 8, restoring=True, returning=True)
    plan["workshop"] = snapshot(s)
    assert plan["workshop"]["beds"] == {BED: {"original": [], "current": [HELPER], "helpers": [HELPER]}}
    assert not plan["workshop"]["restore"]
    ui.crew = [HELPER]
    with journal.returning(s.account, "fixture", BED, [HELPER], []):
        assert seats.restore_bed(s, plan, usage(s), BED, [HELPER], [])
    assert not snapshot(s)["beds"] and not s.pending and s.verified_count == 5


def test_return_to_original_bed_preserves_wake_threshold_without_a_restore_debt(session, ui):
    s = session
    plan = roster(mood=8)
    staff = plan["staff"]
    actor = staff["people"][DEER]
    s.capture.side_effect = [*bench.route("", DEER, mood=8, status="休息中"),
                             *bench.route(DEER, "", current=4),
                             *bench.route("", DEER, mood=8, status="休息中")]
    with journal.moving(s.account, "fixture", EMPTY, DEER, False, staff):
        assert seats.apply(s, plan, usage(s), EMPTY, DEER, 8, returning=True)
    actor.update(room=seats.ROOM, mood=4)
    staff["rooms"][BED]["staff"] = ui.crew = []
    actual = {"name": DEER, "mood": 4}
    with (journal.observed(s.account, "fixture", actual),
          journal.moving(s.account, "fixture", actual, "", False, staff)):
        seats.apply(s, plan, usage(s), actual, "", 8, bed=BED, relay=True)
    state = snapshot(s)
    assert not state["beds"] and not state["restore"] and state["rest"] == {"room": BED, "required": 8}
    assert "rest" not in journal.snapshot(s.account, s.ledger.data_dir, revision="other")
    actor.update(room=BED, mood=8)
    staff["rooms"][BED]["staff"] = [DEER]
    with journal.moving(s.account, "fixture", EMPTY, DEER, False, staff):
        seats.apply(s, plan, usage(s), EMPTY, DEER, 8, returning=True)
    assert "rest" not in snapshot(s)
    assert snapshot(s)["beds"][BED] == {"original": [DEER], "current": []}


def test_helper_with_partial_mood_undo_only_recorded_seat_and_no_replay(session, ui):
    s = session
    plan = roster()
    ui.moods[HELPER] = 12
    assert seats.assist(s, plan, usage(s), BED, HELPER)
    with s.ledger._open() as db:
        f = json.loads(db.execute("SELECT facts FROM actions").fetchone()[0])
    assert f["staff"]["helper"] and f["incoming"][0]["skill"] == ui.skill
    assert not base_policy.allowed(s.account.autopilot.daily, usage(s)["base"], "base_shift", BED, f)
    assert not seats.valid_shift(BED, f | {"plan": [HELPER]})
    assert not seats.valid_shift(BED, f | {"mood_before": {DEER: 5}})
    with pytest.raises(ActionBlocked):
        seats.assist(s, plan, usage(s), BED, HELPER)
    plan["workshop"] = snapshot(s)
    with journal.returning(s.account, "fixture", BED, ui.crew, [DEER]):
        assert seats.restore_bed(s, plan, usage(s), BED, ui.crew, [DEER])
    assert not snapshot(s)["beds"] and s.verified_count == 2 and ui.crew == [DEER]


def test_completion_releases_only_the_recorded_temporary_deer(session, ui):
    s = session
    plan = roster()
    staff = plan["staff"]
    staff["people"][DEER]["room"] = seats.ROOM
    staff["rooms"][BED]["staff"] = ui.crew = []
    s.capture.side_effect = bench.route(DEER, "", current=4)
    actual = {"name": DEER, "mood": 4}
    with (journal.observed(s.account, "fixture", actual),
          journal.moving(s.account, "fixture", actual, "", False, staff)):
        seats.apply(s, plan, usage(s), actual, "", 8, bed=BED, relay=True)
    plan["workshop"] = snapshot(s)
    with journal.returning(s.account, "fixture", BED, [DEER], []):
        assert seats.restore_bed(s, plan, usage(s), BED, [DEER], [])
    assert not snapshot(s)["beds"] and not ui.crew and not s.pending
    # A stale plan alone cannot authorize dismissing a new resident.
    ui.crew = [DEER]
    with (journal.returning(s.account, "fixture", BED, [DEER], []), pytest.raises(SafetyViolationError)):
        seats.restore_bed(s, plan, usage(s), BED, [DEER], [])
    assert not s.pending and ui.crew == [DEER] and s.verified_count == 3


@pytest.mark.parametrize("problem", [
    "disabled", "wrong_person", "wrong_room", "occupied", "depleted", "unknown_skill", "wrong_skill",
    "room_changed", "deer_recovered", "duty", "no_gain", "skill_locked", "wrong_period", "pending",
])
def test_helper_never_replaces_a_resident_or_a_working_operator(session, ui, problem):
    s = session
    plan = roster()
    candidate = plan["staff"]["people"][HELPER]
    used = usage(s)
    if problem == "disabled":
        s.account.autopilot.daily.growth_dorms = False
    elif problem == "occupied":
        ui.busy = True
    elif problem == "depleted":
        ui.moods[HELPER] = 0
    elif problem == "unknown_skill":
        ui.skill = ""
    elif problem == "wrong_skill":
        ui.skill = "善解人意"
    elif problem == "room_changed":
        ui.crew = []
    elif problem == "deer_recovered":
        ui.moods[DEER] = 8
    elif problem == "duty":
        candidate["duty"] = "受训"
    elif problem == "no_gain":
        plan["dorm_goal"] = 4
    elif problem == "skill_locked":
        candidate["skills"] = []
    elif problem == "wrong_period":
        used["base"]["rooms"] = [BED]
    elif problem == "pending":
        s.finish_requested = lambda: True
    with pytest.raises(ActionBlocked):
        seats.assist(s, plan, used, "宿舍2" if problem == "wrong_room" else BED,
                     DEER if problem == "wrong_person" else HELPER)
    assert not s.pending and not s.verified_count and not snapshot(s)["beds"]


@pytest.mark.parametrize("fault", ["changed", "bad_receipt"])
def test_helper_failure_after_claim_prevents_retry(session, ui, fault):
    setattr(ui, fault, True)
    for _ in range(2):
        with pytest.raises(ActionBlocked):
            seats.assist(session, roster(), usage(session), BED, HELPER)
    assert session.pending and ui.visits == 1 and not session.verified_count
    assert len(session.ledger.pending()) == 1


def test_no_helper_claim_without_live_source_even_if_request_is_well_formed(session, ui):
    s = session
    assert seats.assist(s, roster(), usage(s), BED, HELPER)
    with s.ledger._open() as db:
        f = json.loads(db.execute("SELECT facts FROM actions").fetchone()[0])
    with (growth_staffing.verified_plan(s.account, [f["staff"]], templates="fixture", revision="fixture"),
          s.ledger._open() as db, pytest.raises(SafetyViolationError, match="宿舍恢复干员")):
        journal.track(s.account, s.ledger.data_dir, db, "detached", f)


@pytest.mark.parametrize("fault", ["short", "changed", "free", "lost", "revoked", "ordinary", "nondeer"])
def test_early_return_checks_both_source_and_confirmation_screen(session, fault):
    s = session
    plan = roster(mood=8)
    staff = plan["staff"]
    if fault == "lost":
        staff["rooms"][BED]["staff"] = []
    if fault == "revoked":
        s.account.autopilot.daily.growth_dorms = False
    name = HELPER if fault == "nondeer" else DEER
    s.capture.side_effect = bench.route("", name, mood=9 if fault == "changed" else 8,
                                       status="待命" if fault == "free" else "休息中")
    with (journal.moving(s.account, "fixture", EMPTY, name, False, staff), pytest.raises(ActionBlocked)):
        seats.apply(s, plan, usage(s), EMPTY, name, 9 if fault == "short" else 8, returning=fault != "ordinary")
    assert not s.pending and not s.verified_count
