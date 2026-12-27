"""Verify tracking permissions, position binding and special script counters offline."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
import test_module_live as live
import test_module_tactics as tactics
import test_module_tracking as tracking
import test_module_vision as vision
from pydantic import ValidationError

from core.automation import (
    module_interception,
    module_jobs,
    module_live,
    module_steps,
    module_vision,
)
from core.automation.module_tracking import Track
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.services import combat_stats, stage_view


def config(**kw):
    return DailyPolicy(
        **(
            tactics.POLICY.model_dump()
            | live.LIVE
            | {
                "module_tracking": True,
                "module_intercept": True,
                "module_reposition": True,
                "module_special": True,
            }
            | kw
        )
    )


@pytest.mark.parametrize(
    "invalid",
    [
        {"module_special": 1},
        {"module_tracking": False},
        {"module_live_deploy": False},
        {"module_tracking": "on"},
        {"module_track_frames": 1},
        {"module_track_frames": 6},
        {"module_intercept_distance": 0},
        {"module_intercept_distance": 6},
        {"module_intercept_limit": 7},
        {"module_intercept_limit": 0},
        {"module_shift_radius": 0},
        {"module_shift_radius": 4},
        {"module_field_limit": 0},
        {"module_field_limit": 13},
        {"module_field_reserve": -1},
        {"module_field_reserve": 51},
        {"module_field_stages": ["1-12", "1-12"]},
        {"module_field_stages": ["missing"]},
        {"module_mechanism": True, "module_special": False},
        {"module_roadblock": True, "module_special": False},
        {"module_device_card": True, "module_special": False},
        {"module_motion_threshold": 15},
        {"module_motion_threshold": 65},
        {"module_motion_actions": True},
        {
            "module_barless": True,
            "module_motion_actions": True,
            "module_intercept": False,
            "module_reposition": False,
        },
        {
            "module_moving_camera": True,
            "module_tracking": False,
            "module_intercept": False,
            "module_reposition": False,
        },
        {
            "module_complex": False,
            "module_live": False,
            "module_live_deploy": False,
            "module_live_skill": False,
            "module_live_rescue": False,
            "module_tracking": False,
            "module_intercept": False,
            "module_reposition": False,
            "module_optimize": False,
        },
    ],
)
def test_permissions_and_bounds(invalid):
    with pytest.raises(ValidationError):
        config(**invalid)


def test_old_grants_do_not_expand_and_modified_limits_expire():
    old = DailyPolicy(**(tactics.POLICY.model_dump() | live.LIVE))
    assert not any(
        (old.module_special, old.module_tracking, old.module_intercept, old.module_reposition)
    )
    p = config()
    assert not any(
        (
            p.module_barless,
            p.module_motion_actions,
            p.module_mechanism,
            p.module_device_card,
            p.module_roadblock,
            p.module_moving_camera,
        )
    )
    job = live.director(module_tracking=True, module_intercept=True, module_reposition=True)
    meta = job.meta
    meta["plan"]["special"] = {"hud_min": 16, "hud_max": 20}
    assert module_live.authorized(p, meta)
    assert not module_live.authorized(old, meta)
    for key, value in {
        "module_special": False,
        "module_shift_radius": 1,
        "module_track_frames": 2,
        "module_intercept": False,
        "module_reposition": False,
        "module_intercept_distance": 5,
        "module_intercept_limit": 1,
        "module_barless": True,
        "module_motion_threshold": 25,
        "module_moving_camera": True,
        "module_mechanism": True,
        "module_roadblock": True,
        "module_device_card": True,
        "module_field_limit": 2,
        "module_field_reserve": 5,
        "module_field_stages": ["1-12"],
    }.items():
        assert not module_live.authorized(config(**{key: value}), meta)


def test_only_two_known_counter_values_and_never_switch_between_them():
    assert module_vision.read(vision.screen(total=19), "1-7", 20, alternate_total=16) is None
    job = live.director()
    meta = job.meta
    meta["plan"]["special"] = {"hud_min": 16, "hud_max": 20}
    c = module_live.Director(
        "1-7",
        meta,
        module_jobs.encode(job.job),
        config(module_tracking=False, module_reposition=False, module_intercept=False),
    )
    for i, total in enumerate([16, 20, 16]):
        assert not c.sample(Mock(), vision.screen(total=total, dp=50), i)
    assert c.sample(Mock(), vision.screen(total=16, dp=50), 3)
    for i in (4, 5):
        assert not c.sample(Mock(), vision.screen(total=20, dp=50), i)
    assert c.frames == 1
    assert not c.sample(Mock(), vision.screen(kills=16, total=16, dp=50), 6)


def worker():
    moves = [
        {"name": name, "costs": 10, "location": [1, y], "direction": "Right"}
        for name, y in (("芬", 1), ("香草", 3))
    ]
    alt = {"location": [2, 1], "direction": "Up"}
    return {
        "moves": moves,
        "skills": [0],
        "first": True,
        "deploy": True,
        "radius": 2,
        "alternatives": [[alt], [alt]],
    }


def test_shifted_skill_cannot_use_old_or_another_operators_position():
    plan = worker()
    orders = module_steps.Orders(plan)
    for packet in (b"P", b"P\x00", b"P\x01\x00", b"P\x00\x00\x01", b"P\x00\x01", b"P\x20\x00"):
        with pytest.raises(RuntimeError):
            orders.actions(packet)
    (move,) = orders.actions(b"P\x00\x00")
    assert move["location"] == [2, 1] and move["direction"] == "Up"
    assert plan["moves"][0]["location"] == [1, 1]
    (action,) = orders.actions(b"S\x00")
    assert action["location"] == [2, 1] and action["skill_usage"] == 1
    for packet in (b"P\x00\x00", b"P\x01\x00", b"D\x00"):
        with pytest.raises(RuntimeError):
            orders.actions(packet)


@pytest.mark.parametrize(
    "change",
    [
        {"location": [-1, 1]},
        {"location": [4, 1]},
        {"location": [1, 3]},
        {"location": [1, 1]},
        {"direction": "click"},
        {"location": [True, 1]},
    ],
)
def test_worker_rejects_unapproved_positions(change):
    plan = worker()
    plan["alternatives"][0][0].update(change)
    with pytest.raises(RuntimeError):
        module_steps.Orders(plan).actions(b"P\x00\x00")
    with pytest.raises(RuntimeError):
        module_steps.Orders(worker() | {"deploy": False}).actions(b"P\x00\x00")


def test_camera_and_forecast_binding(monkeypatch):
    job = live.director(module_tracking=True, module_reposition=True, module_intercept=True)
    policy = job.policy
    level = {"view": [tracking.CAMERA]}
    analysis = tracking.level()
    for a, view in [(analysis, None), (analysis, {}), (analysis | {"dynamic_camera": True}, level)]:
        module_interception.bind_tracking(policy, a, view)
        assert not policy["camera"]
    module_interception.bind_tracking(policy, analysis, level)
    assert policy["camera"] == tracking.CAMERA
    record = {"analysis": analysis}
    monkeypatch.setattr(combat_stats, "forecasts", lambda: {"1-7": record})
    job.meta["forecast"] = module_jobs.digest(record)
    director = module_live.Director("1-7", job.meta, module_jobs.encode(job.job), config())
    assert director.monitor and director.summary()["tracked"] == 0
    altered = deepcopy(job.meta)
    altered["forecast"] = "0" * 64
    with pytest.raises(ActionBlocked):
        module_live.Director("1-7", altered, module_jobs.encode(job.job), config())
    good = director.summary()
    for key in ("tracked", "warnings", "interceptions", "repositions"):
        assert not module_live.valid_report(job.meta, good | {key: 1}, False)
    assert module_live.valid_report(job.meta, good, False)


def test_branch_map_and_route_conditions_are_visible_without_mutating_archive():
    stages = 0
    branches = 0
    for row in combat_stats.forecasts().values():
        a = row["analysis"]
        view = stage_view.describe(a)
        if not view["special"]:
            continue
        stages += 1
        rules = view["special"]
        assert rules["tags"] and 0 <= rules["hostile_total"] <= rules["normal_total"]
        for b in view["branches"]:
            for r in b["routes"]:
                assert r["path"] and 0 <= r["safe_from"] <= len(r["path"])
                branches += 1
        assert all(r["path"] for r in view["routes"])
    assert (stages, branches) == (280, 253)


def test_early_skill_requires_a_threat_in_range_and_obeys_intercept_limit(monkeypatch):
    options = {
        "module_tracking": True,
        "module_intercept": True,
        "module_intercept_limit": 1,
        "module_live_deploy": False,
    }
    director = live.director(**options)
    policy = director.policy
    monkeypatch.setattr(module_interception, "_tracker", lambda *_: Mock())
    m = module_interception.Monitor("1-7", director.meta, policy)
    director.monitor = m
    i = next(i for i, n in enumerate(director.names) if director.gates.get(n, 0) > 0)
    director.placed.add(i)
    post = director.posts[i]
    post.update(group="fire", lanes=[0], coverage=[[2, 1]], air=False)

    def approach(key, lane=0, point=(2, 1), air=False):
        return Track(key, (lane,), (2.7, 1), 2.7, True, True, air, (point,))

    for wrong in (approach(1, 1), approach(2, point=(3, 1)), approach(3, air=True)):
        m.tracks = [wrong]
        assert m.choose(director, 4, [], [i], None) is None
    m.tracks = [approach(4)]
    command = m.choose(director, 5, [], [i], None)
    assert command == ("skill", [i], "intercept")
    director.accepted(Mock(), command, 5)
    m.tracks = [approach(5)]
    assert m.choose(director, 10, [], [i], None) is None
    assert m.summary()["interceptions"] == director.adjustments == 1


def test_motion_only_needs_separate_permission_and_camera_alignment(monkeypatch):
    director = live.director(
        module_tracking=True, module_intercept=True, module_barless=True, module_moving_camera=True
    )
    tracker = Mock(camera_valid=True, camera_shifted=True, pan_count=1)
    tracker.observe.return_value = [
        Track(7, (0,), (2.7, 1), 2.7, True, True, False, ((2, 1),), barless=True)
    ]
    tracker.camera_fresh.return_value = False
    monkeypatch.setattr(module_interception, "_tracker", lambda *_: tracker)
    p = director.policy
    p.update(dynamic_camera=True, camera=[0, -4.8, -8])
    director.monitor = m = module_interception.Monitor("1-7", director.meta, p)
    i = next(i for i, n in enumerate(director.names) if director.gates.get(n, 0) > 0)
    director.placed.add(i)
    director.posts[i].update(group="fire", lanes=[0], coverage=[[2, 1]], air=False)
    for n in range(5):
        assert director.sample(Mock(), vision.screen(dp=50, total=20), n) is None
    report = director.summary()
    assert report["barless_tracks"] == report["warnings"] == report["camera_pans"] == 1
    assert module_live.valid_report(director.meta, report, False)
    for spoof in ({"barless_tracks": 2}, {"camera_pans": 100}, {"devices": 1}):
        assert not module_live.valid_report(director.meta, report | spoof, False)
    tracker.camera_shifted = False
    assert m.choose(director, 5, [], [i], None) is None
    p["motion_actions"] = True
    assert m.choose(director, 5, [], [i], None) == ("skill", [i], "intercept")
    assert not m.fresh(vision.screen().image)
    tracker.camera_valid = False
    assert m.choose(director, 5, [], [i], None) is None


def test_an_already_planned_interception_uses_no_extra_budget(monkeypatch):
    director = live.director(module_tracking=True, module_intercept=True)
    monkeypatch.setattr(module_interception, "_tracker", lambda *_: Mock())
    m = module_interception.Monitor("1-7", director.meta, director.policy)
    for i in (0, 1):
        director.posts[i].update(group="block", lanes=[0], coverage=[], air=False)
        director.moves[i]["location"] = [2 - i, 1]
    m.tracks = [Track(1, (0,), (2.7, 1), 2.7, True, True, False, ((2, 1), (1, 1)))]
    assert m.choose(director, 3, [0, 1], [], 0) == ("deploy", [0], "plan")
    assert m.trigger is None
