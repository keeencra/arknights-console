"""Calibration geometry shared by the client and single-step worker. No device I/O."""

import pytest

from core.automation import module_calibration as cal


@pytest.fixture
def level():
    # Synthetic heights at selected landmarks, with the public 16-16 camera pair.
    tiles = [[{"heightType": 0} for _ in range(30)] for _ in range(8)]
    for x, y in [(3, 2), (21, 2), (21, 3)]:
        tiles[y][x]["heightType"] = 1
    return {
        "width": 30,
        "height": 8,
        "view": [[-9, -7.1, -11.5], [-7.75680216, -7.60186289, -12.36070121]],
        "tiles": tiles,
    }


def test_alias_agrees_in_both_cameras_on_low_and_high_ground(level):
    geom = cal.geometry(level)
    assert cal.valid(geom)
    assert cal.equivalent(geom, [22, 4], 0, deploy=True) is None
    for pos, alias, normal, side in (
        ([22, 4], [4, 4], (528, 363), (602, 372)),
        ([21, 2], [3, 2], (462, 225), (536, 252)),
    ):
        assert cal._pixel(geom, *pos, 18, False) == normal
        assert cal._pixel(geom, *pos, 18, True) == side
        for deploy in [True, False]:
            assert cal.equivalent(geom, pos, 18, deploy=deploy) == alias
            assert cal.equivalent(geom, alias, 0, deploy=deploy) == alias
    level["tiles"][2][3]["heightType"] = 0
    level["view"][0][0] = 0
    assert geom["heights"][2][3] == 1 and geom["camera"][0] == -9


@pytest.mark.parametrize("deploy", [False, True])
def test_wrong_height_outside_view_and_non_integral_commands_blocked(level, deploy):
    geom = cal.geometry(level)
    for location in (
        [21, 3],
        [29, 7],
        [0, 3],
        [-1, 4],
        [31, 4],
        [22, 8],
        [22, -1],
        [22.0, 4],
        [22, True],
        {},
        [],
    ):
        assert cal.equivalent(geom, location, 18, deploy=deploy) is None
    for dx in (True, None, 18.0, 18.125, -1, 9000, "18"):
        assert cal.equivalent(geom, [22, 4], dx, deploy=deploy) is None


def test_side_visibility_is_independently_verified(level):
    geom = cal.geometry(level)
    geom["side"][0] = 10
    assert cal.equivalent(geom, [22, 4], 18, deploy=False) == [4, 4]
    assert cal.equivalent(geom, [22, 4], 18, deploy=True) is None


def test_incomplete_elevations_or_invalid_cameras_never_become_a_plan(level):
    for views in ([], level["view"][:1], [[0, 0, -9], [True, 1, -9]], [[0, 0, -9], {}]):
        assert cal.geometry(level | {"view": views}) is None
    geom = cal.geometry(level)
    for corrupt in (
        None,
        {},
        {"size": [30, 8]},
        geom | {"extra": 1},
        geom | {"side": [0, 0, 0]},
        geom | {"camera": [float("nan"), -8, -9]},
        geom | {"size": [True, 8]},
        geom | {"heights": geom["heights"][:-1]},
    ):
        assert not cal.valid(corrupt)
        assert cal.equivalent(corrupt, [22, 4], 18, deploy=True) is None
    for height in (None, 2, 0.0, False, "1"):
        level["tiles"][7][-1] = {"heightType": height}
        assert cal.geometry(level) is None
        geom["heights"][7][-1] = height
        assert not cal.valid(geom)
    level["tiles"][7][-1] = {}
    assert cal.geometry(level) is None
