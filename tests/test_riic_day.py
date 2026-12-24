"""Time-controlled day run tests. No real network, scheduler or emulator."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core.automation import riic_watch as watch
from core.automation.riic_day import DaySession, assignment, linkage
from core.automation.safety import SafetyViolationError
from core.automation.session import ActionBlocked
from core.config import AccountConfig, EmulatorConfig
from core.services import skland


def person(name, mood):
    return {"name": name, "mood": mood}


def test_relief_and_dorm_priority():
    roster = {"甲": [], "乙": []}
    room = [person("甲", 17), person("乙", 3)]
    counts = (1, 3, 2)
    assert assignment("制造站1", room, 2, roster, "Pure Gold", counts, False, {}) == (["乙"], 1)
    assert assignment("办公室", room[:1], 1, roster, "", counts, False, {}) == ([], 0)
    assert assignment(
        "宿舍1", [person("甲", 24), person("乙", 3)], 2, roster, "", counts, True, {"丙": 2}
    ) == (["甲"], 1)
    assert not watch.needs_relief({"rooms": [{"label": "宿舍1", "staff": room}]})
    assert watch.needs_relief({"rooms": [{"label": "制造站1", "staff": room}]})


def test_never_borrow_from_work_or_unrecovered_dorm():
    s = DaySession.__new__(DaySession)
    s.pool = set("甲乙丙丁戊己庚")
    s.counts = (1, 3, 2)
    s.field = {"办公室": ["甲"], "宿舍1": ["乙", "丙"]}
    s.moods = {"甲": 23, "乙": 24, "丙": 5}
    s.banned = {"己"}
    s.released = {"戊": 20}
    assert s.candidates(
        "贸易站1", "LMD", {k: [] for k in s.pool}, dict.fromkeys(s.pool), set("甲乙丙丁戊己"), {}
    ) == ["乙", "丁"]


def test_linkage_nonstack_and_partial_evidence():
    center = {"room": "control", "id": "control_tra_spd[000]", "status": "生效"}
    trade = {
        "room": "trading",
        "id": "trade_ord_spd[000]",
        "status": "生效",
        "name": "交际",
        "fixed": 30,
    }
    roster = {"甲": [center], "乙": [center], "丙": [trade]}
    snap = {
        "rooms": [
            {"label": "控制中枢", "staff": [person("甲", 10), person("乙", 10)]},
            {
                "label": "贸易站1",
                "staff": [person("丙", 24)],
                "product": "LMD",
                "efficiency": "+37%",
            },
        ]
    }
    row = linkage(snap, roster, (1, 3, 2))[0]
    assert row["matched"] and row["center"] == 7
    snap["rooms"][1]["efficiency"] = None
    assert linkage(snap, roster, (1, 3, 2))[0]["matched"] is None


@pytest.fixture
def simulated(tmp_path, monkeypatch):
    acc = AccountConfig(
        id="fixture", name="fixture", server="official", emulator=EmulatorConfig(type="none")
    )
    acc.autopilot.expected_uid = "123456789"
    clock = [100000]
    monkeypatch.setattr(
        watch, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0])
    )
    monkeypatch.setattr(watch, "exclusive_run", lambda *_: nullcontext())
    job = watch.DayRun(
        acc, tmp_path, {}, None, SimpleNamespace(assert_can_apply=lambda: None), lambda: None
    )
    job.wait_until = lambda when: clock.__setitem__(0, when)
    monkeypatch.setattr(watch, "once", lambda *args: None)
    return job, clock


def test_real_time_windows_no_replay(simulated):
    job, clock = simulated
    job.run()
    report = watch.read_report(job.data, job.account)
    assert report["state"] == "completed" and clock[0] == report["ends"] == 186400
    assert len(report["cycles"]) == 13
    assert [c["at"] - 100000 for c in report["cycles"] if c["full"]] == [0, 28800, 57600]


def test_first_cycle_not_repeated(simulated):
    job, clock = simulated
    initial = {
        "at": 99500,
        "verified_at": 99900,
        "full": True,
        "index": 1,
        "revision": skland.scope(job.account),
        "before": [15, 20],
        "after": [16, 20],
        "observed": {"rooms": [{}]},
    }
    job.run(first=initial)
    assert len(job.report["cycles"]) == 13 and clock[0] == 185900
    assert job.report["cycles"][1]["at"] == 106700


def test_no_catch_up_after_long_sleep(simulated):
    job, clock = simulated
    job.wait_until = lambda when: clock.__setitem__(0, when + 3600)
    with pytest.raises(ActionBlocked):
        job.run()
    assert job.report["state"] == "blocked" and not job.report["cycles"]


def test_stop_blocks_future_actions(simulated):
    job, _ = simulated
    job.wait_until = lambda _: job.stop.set()
    with pytest.raises(SafetyViolationError):
        job.run()
    assert job.report["state"] == "stopped" and not job.report["cycles"]
