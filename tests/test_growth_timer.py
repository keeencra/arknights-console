"""Drive the in-process, single-account timer without a clock thread or device."""

import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.automation import rotation
from core.automation.ledger import Ledger
from core.automation.safety import AutopilotSafetyGuard
from core.config import AppConfig, save_config
from server.rotation import RotationTimer

START = datetime.fromisoformat("2031-01-01T03:57:00+08:00")
RESET = START + timedelta(minutes=3)
END = START + timedelta(days=2)
PLAN = {
    "rotation": None,
    "growth": {"account_id": "sample", "days": 2, "until": END.isoformat()},
    "actions": [{"step": "growth_sanity", "account_id": "sample", "spends_currency": True}],
}
ORDINARY = {"rotation": {"slots": [RESET.isoformat()], "queue": [{"id": "other"}]}}
WAIT = {"next_at": RESET.isoformat(), "reason": "每日限额已用完，等待重置。"}


@pytest.fixture
def timer(tmp_path, monkeypatch):
    clock = Mock(return_value=START)
    monkeypatch.setattr(rotation, "utc_now", clock)
    monkeypatch.setattr(RotationTimer, "_start", lambda *_: None)
    config = AppConfig(data_dir=str(tmp_path / "data"))
    save_config(config, tmp_path / "config.json")
    state = SimpleNamespace(
        safety_guard=Mock(spec=AutopilotSafetyGuard), data_dir=tmp_path / "data",
        release=False, probation=False, draining=False,
        autopilot_mgr=Mock(), config=config,
        clock=clock, valid=Mock(return_value=True),
    )
    state.autopilot_mgr.status.return_value = {
        "state": "completed", "pending": [], "last_error": None, "growth_wait": WAIT,
    }
    return RotationTimer(state, threading.Lock())


def arm(timer, plan=PLAN):
    timer.arm(timer.state.config, plan, timer.state.valid)
    return timer.grant


def dispatch(timer):
    g = arm(timer)
    timer.tick(g)
    assert timer.device_lock.locked() and timer.status()["next_slot"] is None
    args = timer.state.autopilot_mgr.start_growth_due.call_args.args
    assert args[:4] == (g.config, timer.state.data_dir, timer.state.safety_guard, g.plan)
    return g, args[4], args[5]


def test_deadline_can_pass_while_configuration_is_being_checked(timer):
    _, finish, valid = dispatch(timer)

    def slow_check():
        timer.state.clock.return_value = END
        return True

    timer.state.valid.side_effect = slow_check
    assert not valid()
    finish()
    assert not timer.grant and not timer.device_lock.locked()


def test_one_absolute_wake_and_recheck_across_reset(timer):
    s = timer.state
    g, finish, valid = dispatch(timer)
    assert valid() and timer.status()["accounts"] == ["sample"]
    assert timer.status()["growth"] and timer.status()["until"] == END.isoformat()
    timer.tick(g)
    assert s.autopilot_mgr.start_growth_due.call_count == 1
    finish()
    assert not timer.device_lock.locked()
    assert timer.status()["message"] == WAIT["reason"]
    assert timer.status()["next_slot"] == RESET.isoformat()
    s.clock.return_value = RESET - timedelta(seconds=1)
    timer.tick(g)
    assert s.autopilot_mgr.start_growth_due.call_count == 1

    s.clock.return_value = RESET
    timer.tick(g)
    assert timer.device_lock.locked()
    assert s.autopilot_mgr.start_growth_due.call_count == 2
    finish()  # Repeating the first completion cannot release the new worker's lock.
    assert timer.device_lock.locked()
    s.autopilot_mgr.status.return_value.pop("growth_wait")
    s.autopilot_mgr.start_growth_due.call_args.args[4]()
    assert g.stop.is_set() and not timer.status()["armed"] and not timer.device_lock.locked()
    timer.tick(g)
    assert s.autopilot_mgr.start_growth_due.call_count == 2
    s.autopilot_mgr.start_due.assert_not_called()
    s.safety_guard.assert_can_apply.assert_any_call(spends_currency=True)
    audits = [c.kwargs["outcome"] for c in s.safety_guard.record_audit.call_args_list]
    assert audits[:4] == ["armed", "due", "waiting", "due"]


def test_sleep_or_busy_never_backfills_multiple_runs(timer):
    s = timer.state
    g, finish, _ = dispatch(timer)
    finish()
    with timer.device_lock:
        s.clock.return_value = RESET
        timer.tick(g)
        s.clock.return_value = RESET + timedelta(days=1)
        timer.tick(g)
        assert timer.status()["next_slot"] == RESET.isoformat()
    timer.tick(g)
    timer.tick(g)
    assert s.autopilot_mgr.start_growth_due.call_count == 2
    s.autopilot_mgr.status.return_value["growth_wait"] = None
    s.autopilot_mgr.start_growth_due.call_args.args[4]()
    assert not timer.grant and not timer.device_lock.locked()


@pytest.mark.parametrize("reason", ["cancel", "stop", "disk", "expired", "release", "rollback", "shutdown"])
def test_running_worker_keeps_device_until_completion(timer, reason):
    s = timer.state
    g, finish, valid = dispatch(timer)
    if reason == "cancel":
        timer.cancel()
    elif reason == "stop":
        s.safety_guard.assert_can_apply.side_effect = RuntimeError("stop")
    elif reason == "disk":
        s.valid.return_value = False
    elif reason == "expired":
        s.clock.return_value = END
    elif reason == "release":
        s.release = True
    elif reason == "rollback":
        s.clock.return_value = START - timedelta(seconds=1)
    else:
        s.draining = True
    timer.tick(g)
    assert g.stop.is_set() and not timer.grant and not valid()
    assert timer.device_lock.locked()
    finish()
    assert not timer.device_lock.locked() and not timer.grant
    s.autopilot_mgr.status.assert_not_called()


@pytest.mark.parametrize("reason", ["pending", "dispatch", "ledger", "disk", "probation", "expired"])
def test_refused_or_failed_dispatch_releases_device(timer, monkeypatch, reason):
    s = timer.state
    g = arm(timer)
    if reason == "pending":
        monkeypatch.setattr(Ledger, "pending", lambda _: [{"id": "pending"}])
    elif reason == "ledger":
        monkeypatch.setattr(Ledger, "pending", Mock(side_effect=OSError("unreadable")))
    elif reason == "dispatch":
        s.autopilot_mgr.start_growth_due.side_effect = RuntimeError("changed")
    elif reason == "disk":
        s.valid.return_value = False
    elif reason == "probation":
        s.probation = True
    else:
        s.clock.return_value = END
    timer.tick(g)
    assert g.stop.is_set() and not timer.grant and not timer.device_lock.locked()
    assert s.autopilot_mgr.start_growth_due.call_count == int(reason == "dispatch")


@pytest.mark.parametrize("status", [
    {"growth_wait": None}, {"growth_wait": {}}, {"growth_wait": {"reason": ""}},
    {"growth_wait": WAIT | {"next_at": START.isoformat()}},
    {"growth_wait": WAIT | {"next_at": END.isoformat()}},
    {"growth_wait": WAIT | {"next_at": RESET.replace(tzinfo=None).isoformat()}},
    {"growth_wait": WAIT | {"next_at": "not a date"}},
    {"growth_wait": WAIT | {"reason": " "}},
    {"pending": [{}]}, {"state": "failed"}, {"state": "stopped"}, {"state": "pending"},
    {"last_error": "blocked"},
])
def test_no_reschedule_after_ambiguous_or_finished_outcome(timer, status):
    g, finish, _ = dispatch(timer)
    timer.state.autopilot_mgr.status.return_value.update(status)
    finish()
    assert not timer.grant and not timer.device_lock.locked()
    timer.tick(g)
    assert timer.state.autopilot_mgr.start_growth_due.call_count == 1


@pytest.mark.parametrize("phase", ["starting", "status", "audit"])
def test_callback_errors_do_not_leak_lock_or_rearm(timer, phase):
    s = timer.state
    if phase == "starting":
        def start(*args):
            args[4]()
            raise RuntimeError("late failure")

        s.autopilot_mgr.start_growth_due.side_effect = start
        timer.tick(arm(timer))
    else:
        _, finish, _ = dispatch(timer)
        if phase == "status":
            s.autopilot_mgr.status.side_effect = RuntimeError("invalid")
        else:
            s.safety_guard.record_audit.side_effect = OSError("unwritable")
        finish()
    assert not timer.grant and not timer.device_lock.locked()


@pytest.mark.parametrize("plan", [
    PLAN | ORDINARY, PLAN | {"batch": {"rounds": 1}}, PLAN | {"actions": PLAN["actions"] * 2},
    PLAN | {"actions": [{"step": "sanity_clear", "account_id": "sample"}]},
    *[PLAN | {"growth": PLAN["growth"] | patch} for patch in (
        {"days": 0}, {"days": 8}, {"days": True}, {"days": 1},
        {"until": "invalid"}, {"until": START.isoformat()}, {"account_id": "other"},
    )],
])
def test_growth_arm_checks_single_account_and_expiry(timer, plan):
    with pytest.raises(RuntimeError):
        arm(timer, plan)
    assert not timer.status()["armed"] and not timer.device_lock.locked()


def test_mutual_exclusion_and_restart_is_disarmed(timer):
    arm(timer, ORDINARY)
    with pytest.raises(RuntimeError):
        arm(timer)
    assert not timer.status()["growth"] and timer.status()["accounts"] == ["other"]
    timer.cancel()
    arm(timer)
    with pytest.raises(RuntimeError):
        arm(timer, ORDINARY)
    assert timer.status()["growth"]
    fresh = RotationTimer(timer.state, timer.device_lock)
    assert not fresh.status()["armed"] and not fresh.status()["accounts"]
