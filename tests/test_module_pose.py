"""Synthetic ground-plane projections. All pose tests use in-memory panoramas."""

import pytest
import test_module_motion as motion
import test_module_tracking as base
from PIL import Image, ImageDraw

from core.automation.module_tracking import Tracker
from core.services.combat_stats import forecasts

np = pytest.importorskip("numpy")
CAMERA = motion.CAMERA
BOARD = Image.fromarray(np.random.default_rng(44).integers(48, 200, (640, 1056), np.uint8))
INFO = forecasts()["16-16"]["analysis"]


def panorama(pose, *, labels=INFO, point=None, text=True, background=None):
    """Invert the test camera into a ground-plane checker texture and draw markers separately."""
    dx, dy, zoom = background or pose
    cx, cy, cz = CAMERA
    cos, sin = motion.COS, motion.SIN
    focal = motion.FOCAL * zoom
    scale = cos * focal - sin * 360
    ox = (14.5 + cx + dx + 14) * 16
    oy = (3.5 - cy + dy + 14) * 16
    m = -cz * 16 / scale
    matrix = (
        m,
        ox * sin / scale,
        ox - 640 * m,
        0,
        oy * sin / scale + m * cos,
        oy - (sin * focal + cos * 360) * m,
        0,
        sin / scale,
    )
    if text:
        image = BOARD.transform(
            (1280, 720), Image.Transform.PERSPECTIVE, matrix, Image.Resampling.BILINEAR
        ).convert("RGB")
    else:
        image = Image.new("RGB", (1280, 720), (156, 158, 144))
    draw = ImageDraw.Draw(image)
    dx, dy, zoom = pose

    def project(tile):
        x, y = tile
        u, v = x - 14.5 - cx - dx, 3.5 - y - cy + dy
        ratio = motion.FOCAL * zoom / (sin * v - cos * cz)
        return round(640 + u * ratio), round(360 - (cos * v + sin * cz) * ratio)

    rx, ry = round(28 * zoom), round(26 * zoom)
    for name, colour in [("starts", (230, 45, 43)), ("ends", (35, 122, 220))]:
        for tile in labels[name]:
            x, y = project(tile)
            draw.rectangle((x - rx, y - ry, x + rx, y + ry), outline=colour, width=round(7 * zoom))
    if point:
        x, y = project(point)
        draw.rectangle((x - 23, y + 6, x + 23, y + 14), fill=(15, 20, 22))
        draw.rectangle((x - 22, y + 8, x + 19, y + 11), fill=base.ORANGE)
    return image


def tracker(info=INFO):
    return Tracker(info, camera=CAMERA, moving=True, extended=True)


@pytest.mark.parametrize(
    "pose",
    [
        (0.0, 0.0, 1.0),
        (0.0, 0.0, 0.70),
        (18.0, 0.0, 1.30),
        (0.47, 0.0, 1.0),
        (17.50, 0.0, 1.0),
        (18.0, -0.75, 1.0),
        (17.7, 0.33, 1.10),
        (18.4, -0.65, 0.85),
    ],
)
def test_fit_and_recheck_require_stationary_projected_view(pose):
    t = tracker()
    im = panorama(pose)
    for n in range(3):
        t.observe(im, n)
        if n < 2:
            assert t.calibrated_pose() is None
    fix = t.calibrated_pose()
    assert fix[:2] == pytest.approx(pose[:2], abs=0.025)
    assert fix[2] == pytest.approx(pose[2], abs=0.004)
    assert t.pose_fresh(im, fix)
    assert not t.pose_fresh(im, (0.1, 0.3, 1))
    assert not t.pose_fresh(im, list(fix))
    assert not t.pose_fresh(im, fix, 5)
    assert not t.pose_fresh(panorama((pose[0] - 0.15, *pose[1:])), fix)
    assert not t.pose_fresh(panorama(pose, labels=INFO | {"ends": []}), fix)
    assert t.calibrated_pose() == fix
    # Never leak a rounded fallback to the older command channel.
    assert t.calibrated_shift(2) is None
    assert not t.calibrated_fresh(im, round(pose[0]), 2)
    t.reset()
    assert t.calibrated_pose(2) is None


@pytest.mark.parametrize("size", [(960, 540), (1280, 720), (1920, 1080)])
def test_camera_cut_and_fine_adjustments_restart_frame_count(size):
    t = tracker()
    for i, pose in enumerate(
        [
            (0, 0, 1),
            (18, 0, 1),
            (17.7, 0.33, 1.10),
            (17.8, 0.33, 1.10),
            (17.8, 0.42, 1.10),
            (17.8, 0.42, 1.15),
            (0, 0, 1),
        ]
    ):
        image = panorama(pose).resize(size)
        for n in range(3):
            t.observe(image, i * 3 + n)
            if n < 2:
                assert t.calibrated_pose() is None
        assert t.calibrated_pose() == pytest.approx(pose, abs=0.025)
    assert t.pan_count > 0
    assert t.calibrated_pose(1) is None
    assert t.calibrated_pose(1.0) is None
    assert t.calibrated_pose(True) is None
    t.observe(image, 32)
    assert t.calibrated_pose(2) is None
    t.observe(image, 33)
    assert t.calibrated_pose(2) == (0, 0, 1)
    t.observe(None, 34)
    assert t.calibrated_pose(2) is None


def test_camera_model_corrects_enemy_positions_and_stale_checks():
    t = tracker()
    pose = (17.7, 0.33, 1.1)
    for i in range(5):
        frame = panorama(pose, point=(22, 2.9 + i * 0.4))
        tracks = t.observe(frame, i)
    (enemy,) = tracks
    assert enemy.point == pytest.approx((22, 4.5), abs=0.08)
    assert enemy.warning and 25 in enemy.routes
    assert not t.stale(frame, enemy.id)
    assert t.stale(panorama(pose), enemy.id)


def test_missing_texture_false_landmarks_and_out_of_range_zoom_are_rejected():
    t = tracker()
    origin = (18, 0, 1)
    no_goals = INFO | {"ends": []}
    for image in [
        panorama(origin, text=False),
        panorama(origin, labels=no_goals),
        panorama((18, 0, 1.39)),
        panorama((18, 0, 1.302)),
        panorama((0, 0, 0.698)),
        panorama((18, 0, 0.61)),
        Image.new("RGB", (200, 200)),
    ]:
        t.reset()
        for i in range(4):
            t.observe(image, i)
            assert t.calibrated_pose(2) is None
    for i in range(3):
        t.observe(panorama(origin), i + 10)
    assert t.calibrated_pose() == origin
    for i, dx in enumerate([17.92, 17.92, 17.5, 17.5, 17.5]):
        t.observe(panorama((dx, 0, 1), background=origin), i + 13)
        assert t.calibrated_pose(2) is None


def test_duplicate_marker_pairs_and_changing_poses_cannot_approve_a_move():
    duplicate = INFO | {"starts": [[22, 0], [19, 0]], "ends": [[24, 5], [21, 5]]}
    t = tracker(duplicate)
    art = INFO | {"starts": [[22, 0]], "ends": [[24, 5]]}
    for i in range(4):
        t.observe(panorama((17.7, 0.33, 1.1), labels=art), i)
        assert t.calibrated_pose(2) is None
    t = tracker()
    for i in range(10):
        t.observe(panorama((17.4 + i * 0.11, 0, 1)), i)
        assert t.calibrated_pose(2) is None


def test_extended_tracker_is_opt_in():
    t = Tracker(INFO, camera=CAMERA, moving=True)
    im = panorama((18, 0, 1))
    for i in range(4):
        t.observe(im, i)
    assert t.calibrated_shift(3) == 18
    assert t.calibrated_pose(2) is None
    assert not t.pose_fresh(im, (18, 0, 1))
    for v in [0, "yes", -1]:
        with pytest.raises(ValueError):
            Tracker(INFO, camera=CAMERA, moving=True, extended=v)
