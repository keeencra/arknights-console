"""Run the live control loop against a synthetic 16-16 panorama and an in-memory worker."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_module_camera_steps as packets
import test_module_field as fixtures
import test_module_interception as settings
import test_module_vision as hud
from PIL import ImageDraw
from pydantic import ValidationError

from core.automation import module_calibration as calibration
from core.automation import (
    module_field_policy,
    module_forecast,
    module_jobs,
    module_live,
    module_steps,
)
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.services.combat_stats import forecasts


def _road():
    # Reduced fixture. Tile-Pos emits plain roads at three recommended crate sites.
    kinds = [
        ("forbidden", 0, 1),
        ("start", 0, 0),
        ("wall", 2, 1),
        ("road", 1, 0),
        ("floor", 0, 0),
        ("forbidden", 0, 0),
        ("end", 0, 0),
    ]
    rows = [
        "000100000000",
        "023333444341",
        "033333232040",
        "033533040230",
        "033333043340",
        "023333206031",
        "022233443340",
        "000000000000",
    ]

    def cell(c):
        key, kind, h = kinds[int(c)]
        return {"tileKey": "tile_" + key, "heightType": h, "buildableType": kind}

    return {
        "levelId": "obt/main/level_main_03-07",
        "view": [[0, -5.08, -8.04], [0.6461313484421196, -5.58, -8.917854334218152]],
        "width": 12,
        "height": 8,
        "tiles": [[cell(k) for k in row] for row in rows],
    }


def test_37_strict_terrain_alias_is_local_and_does_not_change_source_map(monkeypatch):
    doc = _road()
    before = deepcopy(doc)
    record = forecasts()["3-7"]
    monkeypatch.setattr(module_forecast.module_generate, "map_document", lambda *_: doc)
    assert module_forecast.verify_map("3-7", record, "fixture") == before
    assert doc == before
    assert not module_forecast._matches_terrain("3-8", doc, record["terrain"])
    for x, y in [(7, 2), (9, 4), (9, 6)]:
        doc["tiles"][y][x]["tileKey"] = "tile_rcm_crate"
        assert module_forecast.verify_map("3-7", record, "fixture") is doc
    # The base terrain digest omits height, even when all three labels already match.
    doc["tiles"][2][7]["heightType"] = 1
    with pytest.raises(ValueError):
        module_forecast.verify_map("3-7", record, "fixture")
    for x, y, key, bad in [
        (1, 1, "heightType", 0),
        (7, 2, "tileKey", "tile_hole"),
        (9, 4, "heightType", 1),
        (9, 6, "buildableType", 0),
        (7, 2, "isStart", True),
        (4, 1, "tileKey", "tile_rcm_crate"),
    ]:
        doc = deepcopy(before)
        doc["tiles"][y][x][key] = bad
        with pytest.raises(ValueError):
            module_forecast.verify_map("3-7", record, "fixture")


@pytest.mark.parametrize(
    "bad",
    [
        {"module_camera_fractional": True},
        {"module_camera_height": True},
        {"module_camera_vertical": True},
        {"module_camera_zoom": True},
        {"module_camera_max_y": 0},
        {"module_camera_max_y": 5},
        {"module_camera_zoom_pct": 4},
        {"module_camera_zoom_pct": 31},
        {"module_camera_frames": 1},
        {"module_camera_frames": 6},
        {"module_camera_calibration": True},
        {"module_pan_deploy": True},
        {"module_pan_device": True},
        {"module_pan_skill": True},
        {"module_field_ids": ["bogus"]},
        {"module_field_terrain": True},
        {"module_field_supply": True},
        {"module_field_ids": ["trap_002_emp"] * 2},
        {
            "module_moving_camera": True,
            "module_camera_calibration": True,
            "module_pan_skill": True,
            "module_live_skill": False,
        },
    ],
)
def test_grants_are_explicit(bad):
    with pytest.raises(ValidationError):
        settings.config(**bad)


def _pan_policy(**changes):
    return settings.config(
        **(
            {
                "module_moving_camera": True,
                "module_camera_calibration": True,
                "module_camera_frames": 3,
                "module_pan_deploy": True,
                "module_pan_skill": True,
                "module_live_rescue": False,
                "module_reposition": False,
                "module_intercept": False,
                "module_live_stall": 60,
            }
            | changes
        )
    )


def _pan_job(p):
    raw = packets.plan()
    record = forecasts()["16-16"]
    actor = raw["moves"][0] | {"type": "Deploy"}
    job = {"stage_name": "16-16", "actions": [actor]}
    view = raw["calibration"]
    policy = {
        **module_live.permissions(p),
        "posts": [{"phases": [], "group": "block", "core": True, "lanes": []}],
        "first": False,
        "max_life": 3,
        "max_dp": 99,
        "dynamic_camera": True,
        "camera": view["camera"],
        "calibration": view,
    }
    meta = {
        "route": {"stage": "16-16"},
        "generated": True,
        "id": 0,
        "complex": True,
        "sha256": module_jobs.digest(job),
        "forecast": module_jobs.digest(record),
        "plan": {"special": {"hud_min": 50}, "live": policy, "skills": [[actor["name"], 25]]},
        "enemy_total": 53,
    }
    return module_live.Director("16-16", meta, module_jobs.encode(job), p)


@pytest.mark.parametrize(
    "mode",
    [
        "both",
        "no_deploy",
        "no_skill",
        "stale",
        "fraction",
        "dark",
        "advanced",
        "advanced_stale",
        "advanced_no_skill",
        "excess_zoom",
        "no_vertical",
        "no_fractional",
    ],
)
def test_pan_after_relocation_runs_only_authorized_actions(monkeypatch, mode):
    import test_module_motion as motion

    advanced = mode.startswith("advanced") or mode in {
        "excess_zoom",
        "no_vertical",
        "no_fractional",
    }
    if advanced:
        from test_module_pose import panorama
    p = _pan_policy(
        module_pan_deploy=mode != "no_deploy",
        module_pan_skill=not mode.endswith("no_skill"),
        module_camera_fractional=advanced and mode != "no_fractional",
        module_camera_vertical=advanced and mode != "no_vertical",
        module_camera_zoom=advanced,
        module_camera_zoom_pct=5 if mode == "excess_zoom" else 15,
    )
    director = _pan_job(p)
    assert not module_live.authorized(
        p.model_copy(update={"module_camera_frames": 4}), director.meta
    )
    worker = module_steps.Orders(director.worker_plan())
    raw = forecasts()["16-16"]["analysis"]
    session = Mock()
    session.pending = True
    session.account.autopilot.daily = p
    pipe = Mock()
    pipe.poll.return_value = False
    actions = []

    def send(packet):
        if packet != b"done":
            assert packet[:1] == b"V" if advanced else packet[:2] == b"C2"
            actions.append(worker.actions(packet)[0])

    pipe.send_bytes.side_effect = send
    elapsed = 0.0

    def tick():
        nonlocal elapsed
        elapsed += 0.1
        return elapsed

    monkeypatch.setattr(module_live, "time", SimpleNamespace(monotonic=tick))
    offsets = iter([0] * 5 + [17.5 if mode == "fraction" else 18] * 13)

    def capture(*, battle_reader):
        dx = next(offsets, None)
        if dx is None:
            return battle.settled("16-16")

        def art(shift):
            f = hud.screen(total=50, kills=32 if dx else 5, dp=25 if actions else 35)
            strip = (0, 80, 1280, 592)
            if advanced:
                image = panorama((17.7 + shift - dx, 0.33, 1.10) if dx else calibration.ORIGIN)
            else:
                image = motion.wide(raw, shift, markers=mode != "dark")
            f.image.paste(image.crop(strip), strip)
            return f

        frame = art(dx)
        session.adapter.capture_screen = lambda: (
            art(dx - 1).image if mode.endswith("stale") else frame.image
        )
        return frame

    session.capture = capture
    director._loop(pipe, session, Mock(), Mock())
    report = director.summary()
    assert module_live.valid_report(director.meta, report, False)
    assert not module_live.valid_report(director.meta, report | {"pan_deployments": 2}, False)
    if mode in {"both", "no_skill", "advanced", "advanced_no_skill"}:
        assert actions and actions[0]["type"] == "Deploy" and report["pan_deployments"] == 1
        assert all(a["location"] == ([23, 4] if advanced else [5, 4]) for a in actions)
        if advanced:
            assert worker.pose == pytest.approx((17.7, 0.33, 1.10), abs=0.025)
        assert worker.locations[0] == [23, 4]
        assert report["pan_skill_checks"] == len(actions) - 1
        assert bool(report["pan_skill_checks"]) == (mode in {"both", "advanced"})
        assert all(a["type"] == "SkillUsage" for a in actions[1:])
    else:
        assert not actions, actions


def test_changed_drag_view_revokes_actions_before_start(monkeypatch):
    director = _pan_job(_pan_policy())
    geom = director.policy["calibration"]
    level = {
        "view": [geom["camera"], geom["side"].copy()],
        "width": 30,
        "height": 8,
        "tiles": [[{"heightType": h} for h in row] for row in geom["heights"]],
    }
    monkeypatch.setattr(module_forecast, "verify_map", lambda *_: level)
    director.verify_view("test")
    level["view"][1][1] += 0.1
    with pytest.raises(ActionBlocked):
        director.verify_view("test")
    del level["view"][1]
    with pytest.raises(ValueError, match="拖动视角"):
        module_forecast._pan_layout(forecasts()["16-16"]["analysis"], level, _pan_policy())
    director.policy.pop("calibration")
    with pytest.raises(ActionBlocked, match="不能启动"):
        director.verify_view("test")


def test_second_screen_mine_waits_for_local_marker_and_confirmed_disappearance():
    mine = {
        "id": "trap_270_spawnp",
        "name": "隐蔽矿道",
        "kind": "device",
        "action": "Skill",
        "location": [22, 6],
        "pan": 18,
        "costs": 0,
        "kills": 30,
    }
    view = packets.plan()["calibration"]
    policy = fixtures.plan(mine) | {
        "stage": "16-16",
        "calibration": view,
        "pan_device": True,
        "field_size": view["size"],
        "field_camera": view["camera"],
        "dynamic_camera": True,
    }
    field = fixtures.Field(policy, policy["moves"])
    session = Mock()
    yes, no = fixtures.screen(), fixtures.screen()
    x, y = fixtures.project([4, 6], view["size"], view["camera"])
    ImageDraw.Draw(yes.image).polygon(
        [(x - 8, y - 108), (x + 4, y - 120), (x + 16, y - 108), (x + 4, y - 96)],
        fill=(245, 205, 30),
    )

    def sample(n, frame, offset):
        return field.sample(
            frame, fixtures.Hud(32, 25, 3), 25, n, session, enabled=True, offset=offset
        )

    for i, offset in enumerate([0, 0, 18, 0, 18]):
        assert not sample(i, yes, offset)
    assert sample(5, yes, 18) == fixtures.CMD
    assert field.fresh(yes.image) and not field.fresh(no.image)
    field.accepted(session, fixtures.CMD, 5)
    assert not sample(6, no, 18) and field.summary()["devices"] == 0
    assert not sample(7, no, 18) and field.summary()["devices"] == 1
    assert not sample(8, yes, 18) and not sample(9, yes, 18)
    field.finish()


@pytest.mark.parametrize("pose", [(18, 0, 1), (17.75, 0.30, 1.072)])
def test_mine_height_uses_world_projection_for_marker_and_worker(pose):
    mine = fixtures.DEVICE | {
        "id": "trap_270_spawnp",
        "name": "隐蔽矿道",
        "location": [26, 3],
        "pan": 18,
        "costs": 0,
        "kills": 30,
    }
    view = packets.plan()["calibration"]
    view["heights"][3][8] = 1
    p = _pan_policy(
        module_camera_height=True,
        module_camera_zoom=True,
        module_camera_vertical=True,
        module_camera_fractional=True,
    )
    opts = calibration.options(p)
    policy = fixtures.plan(mine) | {
        "stage": "16-16",
        "calibration": view,
        "view_options": opts,
        "pan_device": True,
        "pan_deploy": False,
        "pan_skill": False,
        "field_size": view["size"],
        "field_camera": view["camera"],
        "dynamic_camera": True,
    }
    field = fixtures.Field(policy, policy["moves"])
    worker = module_steps.Orders(policy)
    session = Mock()
    frame = fixtures.screen()
    x, y = calibration.target_pixel(view, opts, [26, 3], pose)
    if pose == (18, 0, 1):
        assert (x, y) == fixtures.project([8, 3], view["size"], view["camera"], 0)
        assert (x, y) != fixtures.project([8, 3], view["size"], view["camera"], 1)
        assert not calibration.target_pixel(view, opts | {"height": False}, [26, 3], pose)
    ImageDraw.Draw(frame.image).polygon(
        [(x - 8, y - 108), (x + 4, y - 120), (x + 16, y - 108), (x + 4, y - 96)],
        fill=(245, 205, 30),
    )

    def read(n, f, offset):
        return field.sample(f, fixtures.Hud(32, 25, 3), 25, n, session, enabled=True, offset=offset)

    assert not read(1, frame, calibration.ORIGIN)
    assert not read(2, frame, pose)
    assert read(3, frame, pose) == fixtures.CMD
    assert field.fresh(frame.image)
    (action,) = worker.actions(module_steps.view_packet(b"F\x00", pose))
    assert action["location"] == [26, 3]
    camera, _ = calibration.projected_views(view, action["location"], worker.pose, deploy=False)
    assert fixtures.project([26, 3], view["size"], camera) == (x, y)
    field.accepted(session, fixtures.CMD, 3)
    assert not read(4, fixtures.screen(), pose)
    assert not read(5, fixtures.screen(), pose)
    assert field.summary()["devices"] == 1
    field.finish()


def test_card_supply_checks_price_and_fresh_role(tmp_path):
    folder = fixtures.role_path.__wrapped__(tmp_path)
    scene = fixtures.screen(card=True)
    field = fixtures.field(fixtures.CARD | {"supply": True})
    session = Mock()
    session.account.maa_dir = folder

    def sample(n, price):
        return field.sample(
            scene,
            fixtures.Hud(1, 25, 3),
            25,
            n,
            session,
            enabled=True,
            ocr=lambda _: [{"text": f"COST{price}END", "x": 1, "y": 1, "w": 10, "h": 10}],
        )

    for i, value in enumerate(("?", "?", 1, 1, 10)):
        assert not sample(i, value)
    assert sample(6, 10) == fixtures.CMD
    assert not field.fresh(fixtures.screen().image)
    assert field.fresh(scene.image)
    changed = scene.image.copy()
    changed.paste("white", (1102, 608, 1134, 621))
    assert not field.fresh(changed)


def test_target_allowlist_order_limits_and_assist_evidence():
    p = DailyPolicy()
    assert not any(
        (
            p.module_field_terrain,
            p.module_field_supply,
            p.module_pan_skill,
            p.module_pan_deploy,
            p.module_camera_calibration,
            p.module_field_ids,
        )
    )
    allowed = settings.config(module_field_ids=["trap_038_dsbell"], module_mechanism=True)
    policy = module_live.permissions(allowed)
    policy["field"] = [{"id": "trap_038_dsbell", "kind": "assist"}]
    assert module_field_policy.permitted(policy, "SV-4")
    facts = {
        "devices": 0,
        "cards": 0,
        "barrier_orders": 0,
        "barriers": 0,
        "assists": 1,
        "deployments": 1,
        "frames": 3,
    }
    assert module_field_policy.verify_report(policy, facts)
    assert not module_field_policy.verify_report(policy, facts | {"deployments": 0})
    assert not module_field_policy.verify_report(policy, facts | {"assists": 2})
    assert not module_field_policy.permitted(policy | {"field_ids": ["trap_002_emp"]}, "SV-4")
