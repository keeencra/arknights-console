"""Exercise real shift claims, receipts, durable recovery and retries without a device."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_base_income as cloud
import test_production_staff as setup

from core.automation import (
    growth_staffing,
    growth_supply,
    production_journal,
    production_recovery,
    production_staff,
    staff_live,
)
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked, Budget, LiveSession
from core.planners.monthly_card import game_date
from core.services import growth_staff

ROOM, PRODUCT, SLOT = "制造站1", "中级作战记录", "slot_31"


def session(account, data):
    # No real adapter, guard, process checks, home or device calls. Keep the real
    # begin/verified pair and all transaction-time policy and journal checks.
    s = object.__new__(LiveSession)
    s.account, s.ledger, s.budget = account, Ledger(data), Budget(8)
    s._check_idle, s.adapter, s.check, s.authorize = (Mock() for _ in range(4))
    s.guard = SimpleNamespace(
        assert_can_apply=Mock(), record_audit=Mock(), emergency_stop=SimpleNamespace(check=Mock())
    )
    s.serial = s.adapter.bound_serial.return_value = "fixture-only"
    s._day, s._identified = game_date(), True
    s.finish_requested = lambda: False
    s.verified_count, s._claim = 0, None
    s.rotation_event = s.cert_month = s.growth_grant = s.growth_wait = None
    s.growth_binding = {"staff": "roster", "income": "station"}
    s.step, s.daily_digest, s.base_period = "growth_sanity", "outer", ""
    return s


@pytest.fixture
def rotation(tmp_path, monkeypatch):
    account, _, project = cloud.base.__wrapped__(monkeypatch)
    multi = setup.multi(account)
    s = session(account, tmp_path)
    people = {
        "原岗": {"room": ROOM, "mood": 16, "skills": [], "tired": False},
        "替班": {
            "room": "宿舍1",
            "mood": 24,
            "tired": False,
            "skills": [
                {
                    "id": "skill",
                    "name": "录像",
                    "room": "manufacture",
                    "fixed": 30,
                    "products": ["F_EXP"],
                    "status": "生效",
                },
            ],
        },
    }
    rooms = {
        ROOM: {"slot": SLOT, "staff": ["原岗"], "formula": PRODUCT, "limit": 2},
        "宿舍1": {"slot": "bed", "staff": ["替班"], "limit": 5},
    }
    staff = {"people": people, "rooms": rooms}
    revision = "fixture-revision"
    supply = {"staff": staff, "revision": revision}
    ui = SimpleNamespace(wrong=False, requests=[])
    monkeypatch.setattr(growth_supply, "revision", lambda *_: revision)
    monkeypatch.setattr(staff_live, "binding", lambda *_: s.growth_binding["staff"])
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *_: staff)

    class Picker:
        def __init__(self, live):
            assert live is s and s.step == "base_shift"

        def apply(self, assignments):
            (move,) = assignments
            assert move["room"] == ROOM
            old, name = move["replace"], move["name"]
            assert rooms[ROOM]["staff"] == move["before"]
            incoming = {"name": name, "mood": people[name]["mood"], "skill": ""}
            facts = {
                "kind": "shift",
                "room": ROOM,
                "staff": move,
                "game_day": game_date(),
                "period": s.base_period,
                "templates": s.daily_digest,
                "full": multi.full_rotation,
                "before": move["before"],
                "plan": move["after"],
                "incoming": [incoming],
                "mood_before": {old: people[old]["mood"]},
            }
            s.begin(ROOM, facts)
            ui.requests.append(move)
            assert s.pending and len(s.ledger.pending()) == 1
            actual = ["人工变动"] if ui.wrong else [name]
            s.verified({"kind": "shift", "room": ROOM, "after": actual, "staff": [incoming]})
            rooms[ROOM]["staff"] = [name]
            rooms["宿舍1"]["staff"] = []
            people[name]["room"], people[old]["room"] = ROOM, ""

    monkeypatch.setattr(staff_live, "Targeted", Picker)
    usage = s.ledger.daily_usage(account, game_date())
    jobs = [{"room": ROOM, "product": PRODUCT, "station": 1}]
    assert production_staff.prepare(s, supply, jobs, usage, {})
    assert not s.ledger.pending() and s.verified_count == 1
    current = production_journal.state(account, tmp_path, revision=revision)[ROOM]
    assert (
        current["before"] == ["原岗"] and current["after"] == ["替班"] and current["slot"] == SLOT
    )
    return s, multi, ui, staff, project


def test_real_same_period_receipts_match_the_original_and_close_once(rotation):
    s, _, ui, staff, _ = rotation
    assert "已核实恢复" in production_recovery.finish(s, "培养已达标。")
    assert s.verified_count == 2 and not s.pending and not s.ledger.pending()
    assert [m["restoring"] for m in ui.requests] == [False, True]
    assert not production_journal.state(s.account, s.ledger.data_dir)
    assert staff["rooms"][ROOM]["staff"] == ["原岗"]
    with s.ledger._open() as db:
        receipts = list(
            db.execute(
                "SELECT a.outcome,a.facts,a.evidence FROM actions a JOIN production_edits e ON e.token=a.id ORDER BY a.rowid"
            )
        )
    assert len(receipts) == 2
    for (state, facts, evidence), request in zip(receipts, ui.requests, strict=True):
        assert state == "verified" and json.loads(facts)["staff"] == request
        assert json.loads(evidence)["after"] == request["after"]
    production_recovery.finish(s, "再次检查")
    assert s.verified_count == 2


def test_failed_restore_readback_retains_original_and_blocks_replay(rotation):
    s, _, ui, _, _ = rotation
    ui.wrong = True
    with pytest.raises(ActionBlocked, match="回读"):
        production_recovery.finish(s, "已达标")
    assert s.pending and s.ledger.pending()[0]["facts"]["staff"]["restoring"]
    assert production_journal.state(s.account, s.ledger.data_dir)[ROOM]["before"] == ["原岗"]
    with pytest.raises(ActionBlocked, match="暂停恢复"):
        production_recovery.finish(s, "再次检查")
    assert len(ui.requests) == 2 and s.verified_count == 1


@pytest.mark.parametrize(
    "problem", ["revoke", "station", "human", "working", "revision", "device", "slot"]
)
def test_changed_scope_or_manual_edit_keeps_the_record_without_a_second_claim(
    rotation, monkeypatch, problem
):
    s, policy, ui, staff, project = rotation
    if problem == "revoke":
        policy.growth_staff = False
    elif problem == "station":
        policy.growth_factories = [2]
    elif problem == "human":
        staff["rooms"][ROOM]["staff"] = ["其他人"]
    elif problem == "working":
        staff["people"]["原岗"]["room"] = "控制中枢"
    elif problem == "revision":
        monkeypatch.setattr(growth_supply, "revision", lambda *_: "different-plan")
    elif problem == "device":
        s.account.emulator.adb_endpoint = "different-fixture"
    elif problem == "slot":
        snap = project()
        next(r for r in snap["rooms"] if r["slot"] == SLOT)["slot"] = "slot_32"
    with pytest.raises(SafetyViolationError):
        production_recovery.finish(s, "已达标")
    assert len(ui.requests) == 1 and not s.ledger.pending()
    with s.ledger._open() as db:
        assert db.execute("SELECT count(*) FROM production_edits").fetchone()[0] == 1


def test_restore_waits_for_morale_and_submission_quota(rotation):
    s, _, ui, staff, _ = rotation
    staff["people"]["原岗"].update(room="宿舍1", mood=23)
    staff["rooms"]["宿舍1"]["staff"] = ["原岗"]
    production_recovery.finish(s, "已达标")
    assert "心情" in s.growth_wait["reason"]
    staff["people"]["原岗"]["mood"] = 24
    s.growth_wait = None
    s.budget.remaining = 0
    production_recovery.finish(s, "已达标")
    assert "上限" in s.growth_wait["reason"] and len(ui.requests) == 1
    s.growth_wait = None
    s.budget.remaining = 1
    production_recovery.finish(s, "已达标")
    assert len(ui.requests) == 2 and not production_journal.state(s.account, s.ledger.data_dir)


def test_missing_goal_completion_grant_rolls_back_the_attempt(rotation):
    s, _, ui, _, _ = rotation
    old = ui.requests[0]
    inverse = {
        **old,
        "before": old["after"],
        "after": old["before"],
        "restoring": True,
        "replace": old["name"],
        "name": old["replace"],
    }
    with (
        growth_staffing.verified_plan(
            s.account, [inverse], templates="roster", revision="fixture-revision"
        ),
        pytest.raises(SafetyViolationError, match="达标"),
    ):
        staff_live.apply(s, [inverse])
    assert not s.ledger.pending() and s.verified_count == 1
    assert production_journal.state(s.account, s.ledger.data_dir)[ROOM]["before"] == ["原岗"]
