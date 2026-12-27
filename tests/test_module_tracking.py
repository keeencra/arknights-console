"""Synthetic lowland lanes in a fixed 16:9 view. No screenshots or emulator."""

import pytest
from PIL import Image, ImageDraw

from core.automation import module_tracking as tracking

CAMERA = [0, -4.8, -8]
ORANGE = (255, 139, 32)
BOSS = (205, 53, 45)


def route(idx=7, row=1, *, air=False):
    return {"id": idx, "air": air, "path": [[x, row] for x in reversed(range(6))]}


def level(*routes):
    return {"width": 6, "height": 5, "ends": [[0, 1], [0, 3]], "routes": list(routes) or [route()]}


def frame(*positions, color=ORANGE, fill=44, thickness=4, resolution=(1280, 720)):
    # Precomputed projections for the two road rows, also exercise scaling.
    screen = Image.new("RGB", (1280, 720), (136, 139, 132))
    draw = ImageDraw.Draw(screen)
    for x, row in positions:
        scale, y = {1: (100.6, 267), 3: (112, 450)}[row]
        left = round(640 + (x - 2.5) * scale) - 22
        draw.rectangle((left - 1, y - 4, left + 45, y + thickness), fill=(15, 20, 22))
        draw.rectangle((left, y - 2, left + fill - 1, y - 3 + thickness), fill=color)
    return screen.resize(resolution)


def run(t, *xs, start=0, **options):
    result = []
    for i, x in enumerate(xs, start):
        result = t.observe(frame((x, 1), **options), i)
    return result


def test_only_the_normal_fixed_camera_is_accepted():
    assert tracking.camera({"view": [CAMERA, [1, 2, -3]]}) == CAMERA
    for bad in ([], None, [False, -4, -8], [0, 0, 0], [0, -5, float("nan")]):
        assert tracking.camera({"view": [bad]}) is None
        assert not tracking.supported(level(), camera=bad)
    for bad in (
        level() | {"dynamic_camera": True},
        level() | {"ends": []},
        level() | {"routes": []},
        level(route() | {"path": [[4, 1], [0, 1]]}),
        level(route() | {"path": [[-1, 1], [0, 1]]}),
    ):
        with pytest.raises(ValueError):
            tracking.Tracker(bad, camera=CAMERA)


@pytest.mark.parametrize("resolution", [(960, 540), (1280, 720), (1920, 1080)])
@pytest.mark.parametrize("color", [ORANGE, BOSS])
def test_warning_requires_approach_and_confirmation(resolution, color):
    t = tracking.Tracker(level(), camera=CAMERA)
    options = {"resolution": resolution, "color": color}
    assert not run(t, 3.9, 3.5, **options)
    (far,) = run(t, 3.1, start=2, fill=26, **options)
    assert far.incoming and not far.warning
    (near,) = run(t, 2.7, start=3, fill=21, **options)
    assert near.routes == (7,) and near.warning and near.id == far.id
    assert near.point == pytest.approx((2.7, 1), abs=0.04)
    assert near.remaining == pytest.approx(2.7, abs=0.04)
    assert near.ahead == ((2, 1), (1, 1))
    assert not t.stale(frame((2.7, 1), **options), near.id)
    assert t.stale(frame((2.3, 1), **options), near.id)
    assert t.stale(frame(), near.id)
    assert t.stale(frame((2.7, 1)), 999)
    (stopped,) = run(t, 2.7, start=4, **options)
    assert not stopped.warning and not stopped.incoming


@pytest.mark.parametrize(
    "options",
    [
        {"color": (18, 175, 246)},
        {"color": (121, 205, 26)},
        {"thickness": 1},
        {"thickness": 14},
        {"resolution": (800, 600)},
    ],
)
def test_ignore_allied_bars_lines_oversized_areas_and_wrong_shape(options):
    assert not run(tracking.Tracker(level(), camera=CAMERA), 3.5, 3.0, 2.5, **options)


def test_static_effects_and_reverse_motion_are_not_threats():
    t = tracking.Tracker(level(), camera=CAMERA)
    assert not run(t, 2.5, 2.5, 2.5, 2.5)
    assert not run(t, 1.1, 1.4, 1.8, 2.2)
    assert not t.observe(frame((2.2, 3)), 4)


def test_occlusion_ambiguity_and_timing_reset_identity():
    t = tracking.Tracker(level(), camera=CAMERA, confirm=2)
    (prior,) = run(t, 3.2, 2.6)
    assert not t.observe(frame(), 2)
    assert t.stale(frame((2.6, 1)), prior.id)
    assert not run(t, 2.4, start=3)
    (next_track,) = run(t, 2.0, start=4)
    assert next_track.id != prior.id
    assert t.stale(frame((1.7, 1), (2.3, 1)), next_track.id)
    assert not t.observe(frame((1.7, 1), (2.3, 1)), 5)
    assert not run(t, 2.8, start=14)
    assert not run(t, 2.3, start=14)
    t.reset()
    assert not run(t, 2.0, start=15)


def test_separate_lanes_with_shared_paths_do_not_duplicate_enemies():
    t = tracking.Tracker(level(route(), route(8), route(9, 3, air=True)), camera=CAMERA)
    for i, x in enumerate((3.5, 3.1, 2.7)):
        result = t.observe(frame((x, 1), (x, 3)), i)
    assert len(result) == 2 and all(p.warning for p in result)
    assert result[0].routes == (7, 8) and not result[0].air
    assert result[1].routes == (9,) and result[1].air
    mixed = tracking.Tracker(level(route(), route(8, air=True)), camera=CAMERA)
    assert not run(mixed, 3.5, 3.1, 2.7)


def test_fork_allows_only_ahead_tiles_in_both_paths():
    fork = route(10)
    fork["path"] = fork["path"][:5] + [[1, 2], [1, 3], [0, 3]]
    t = tracking.Tracker(level(route(), fork), camera=CAMERA, distance=5)
    (threat,) = run(t, 3.5, 3.1, 2.7)
    assert threat.warning and threat.routes == (7, 10)
    assert threat.remaining == pytest.approx(4.7, abs=0.02)
    assert threat.ahead == ((2, 1), (1, 1))


def test_no_warning_before_teleport_or_near_non_defence_endpoint():
    special = route() | {"jumps": [3]}
    t = tracking.Tracker(level(special), camera=CAMERA, distance=5)
    (enemy,) = run(t, 4.4, 3.9, 3.4)
    assert not enemy.warning
    assert not run(t, 1.95, start=3)
    assert not run(t, 1.5, start=4)
    (incoming,) = run(t, 1.1, start=5)
    assert incoming.warning
    away = route(12, 3)
    away["path"].pop()
    t = tracking.Tracker(level(route(), away), camera=CAMERA)
    for i, x in enumerate([3.5, 3.1, 2.7]):
        assert not t.observe(frame((x, 3)), i)


def test_branch_ids_match_the_planning_namespace():
    spawn = route() | {"route": 5}
    info = level(route(9, 3)) | {"branches": [{"spawns": [spawn]}]}
    (enemy,) = run(tracking.Tracker(info, camera=CAMERA), 3.5, 3.1, 2.7)
    assert enemy.routes == (517,)
    spawn["harmless"] = True
    assert not run(tracking.Tracker(info, camera=CAMERA), 3.5, 3.1, 2.7)


def test_depleting_boss_hp_without_motion_cannot_trigger_interception():
    t = tracking.Tracker(level(), camera=CAMERA)
    for now, length in enumerate((80, 64, 40, 21)):
        assert not run(t, 2.5, color=BOSS, fill=length, start=now)


def test_fresh_check_rejects_when_previous_intercept_cell_is_no_longer_ahead():
    t = tracking.Tracker(level(), camera=CAMERA)
    (enemy,) = run(t, 3.4, 2.9, 2.45)
    assert (2, 1) in enemy.ahead
    assert t.stale(frame((2.21, 1)), enemy.id)


def test_restrict_scripted_paths_to_verified_approach_only():
    lane = route() | {"safe_from": 2, "jumps": [2]}
    lane["path"].extend([[1, 1], [2, 1]])
    fixed = route(5, 3) | {"static": True}
    t = tracking.Tracker(level(lane, fixed), camera=CAMERA)
    assert not run(t, 4.8, 4.4, 4.1)
    assert not run(t, 2.9, 2.5, start=3)
    (near,) = run(t, 2.1, start=5)
    assert near.warning and near.ahead == ((1, 1),)
    assert near.remaining == pytest.approx(2.1, abs=0.02)
    for now, x in enumerate((2.9, 2.5, 2.1), 6):
        assert not t.observe(frame((x, 3)), now)
    assert not tracking.supported(level(fixed), camera=CAMERA)
    assert not tracking.supported(level(lane | {"safe_from": 5}), camera=CAMERA)
    assert not tracking.supported(level(lane | {"life_loss": 0}), camera=CAMERA)


def test_special_tracker_uses_the_same_difficulty_and_branch_filters_as_planning():
    rules = {
        "active_groups": [],
        "reserved": [],
        "dp_cap": 99,
        "hostile_total": 1,
        "normal_total": 1,
        "tags": [],
        "excluded": [],
    }
    spawn = {"count": 1, "at": 0}
    branch = route(514) | {"route": 2, "harmless": False, "count": 1, "delay": 0, "safe_from": 2}
    data = level(route(), route(9, 3)) | {
        "special": rules,
        "ground": [],
        "ranged": [],
        "max_dp": 99,
        "initial_dp": 10,
        "deploy_limit": 8,
        "waves": [
            {
                "spawns": [
                    spawn | {"route": 7, "hiddenGroup": "hard"},
                    spawn | {"route": 7, "life_loss": 0},
                    spawn | {"route": 9},
                ]
            }
        ],
        "sections": [],
        "branches": [{"delay": 0, "spawns": [branch]}],
    }
    t = tracking.Tracker(data, camera=CAMERA)
    assert not run(t, 4.5, 4.1, 3.7)
    (enemy,) = run(t, 2.9, 2.5, 2.1, start=3)
    assert enemy.routes == (514,)
    branch["life_loss"] = 0
    assert not run(tracking.Tracker(data, camera=CAMERA), 2.9, 2.5, 2.1)


def test_vertical_ray_projection_and_signed_travel_toward_goal():
    vertical = {"id": 3, "air": False, "path": [[2, y] for y in reversed(range(5))]}
    data = {"width": 5, "height": 5, "ends": [[2, 0]], "routes": [vertical]}
    t = tracking.Tracker(data, camera=CAMERA, distance=2)
    for now, y in enumerate((403, 352, 313)):
        screen = Image.new("RGB", (1280, 720), (42, 42, 42))
        ImageDraw.Draw(screen).rectangle((618, y - 2, 657, y + 1), fill=ORANGE)
        found = t.observe(screen, now)
    (enemy,) = found
    assert enemy.warning and enemy.ahead == ((2, 1),)
    assert enemy.point == pytest.approx((2, 1.55), abs=0.02)


def test_spawn_at_another_defence_tile_does_not_truncate_the_attack_path():
    data = level() | {"ends": [[5, 1], [0, 1]]}
    (enemy,) = run(tracking.Tracker(data, camera=CAMERA), 3.5, 3.1, 2.7)
    assert enemy.warning and enemy.ahead == ((2, 1), (1, 1))
