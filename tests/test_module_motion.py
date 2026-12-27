"""Synthetic silhouettes, texture registration and large map cuts. No game or device I/O."""

import math

import pytest
import test_module_tracking as base
from PIL import Image, ImageDraw

from core.automation import module_tracking as tracking
from core.services.combat_stats import forecasts

np = pytest.importorskip("numpy")

# One repeatable textured panorama. Translate the field and all the moving
# elements together so that stationary units never turn into new targets.
rng = np.random.default_rng(345)
BOARD = (
    Image.fromarray(rng.integers(55, 220, size=(180, 640), dtype=np.uint8))
    .resize((2560, 720))
    .convert("RGB")
)


def screen(x=None, scroll=0, kind="body", flat=False, color=(86, 54, 46), row=1):
    im = (
        Image.new("RGB", (1280, 720), (165, 169, 150))
        if flat
        else BOARD.crop((640 - scroll, 0, 1920 - scroll, 720))
    )
    if x is None:
        return im
    px = round(640 + (x - 2.5) * 100.6) + scroll
    y = 257 if row == 1 else 440
    d = ImageDraw.Draw(im)
    if kind in ("body", "both", "friend"):
        d.ellipse((px - 12, y - 61, px + 12, y - 33), fill=(59, 54, 58))
        d.rounded_rectangle((px - 14, y - 36, px + 14, y - 5), radius=3, fill=color)
        d.rectangle((px - 10, y - 5, px - 2, y), fill=(30, 30, 30))
        d.rectangle((px + 2, y - 5, px + 10, y), fill=(30, 30, 30))
        d.rectangle((px - 9, y - 50, px + 6, y - 42), fill=(179, 160, 130))
    if kind in ("bar", "both", "friend"):
        d.rectangle((px - 23, y + 6, px + 23, y + 14), fill=(15, 20, 22))
        d.rectangle(
            (px - 22, y + 8, px + 19, y + 11),
            fill=base.ORANGE if kind != "friend" else (55, 165, 240),
        )
    return im


def tracker(*, moving=False, barless=True, **options):
    return tracking.Tracker(
        base.level() | {"dynamic_camera": moving},
        camera=base.CAMERA,
        moving=moving,
        barless=barless,
        **options,
    )


def sequence(observer, *, step=0, positions=(4.5, 4, 3.5, 3, 2.5), **kwargs):
    for i, x in enumerate(positions):
        image = screen(x, scroll=i * step, **kwargs)
        tracks = observer.observe(image, i)
    return tracks, image


@pytest.mark.parametrize("moving", [True, False])
@pytest.mark.parametrize("kind", ["body", "both", "bar"])
def test_compensate_camera_and_deduplicate_hp(moving, kind):
    observer = tracker(moving=moving)
    records, image = sequence(observer, step=25 if moving else 0, kind=kind)
    (track,) = records
    assert track.barless is (kind == "body")
    assert track.routes == (7,) and track.point == pytest.approx((2.5, 1), abs=0.1)
    assert track.warning and not observer.stale(image, track.id)
    assert observer.camera_valid and observer.camera_shifted is moving
    assert (observer.pan_count > 0) is moving
    assert observer.camera_fresh(image) is not moving
    assert observer.stale(screen(None, scroll=100 if moving else 0), track.id)


@pytest.mark.parametrize("kind", ["body", "bar"])
def test_camera_movement_is_not_enemy_motion(kind):
    observer = tracker(moving=True)
    for i in range(7):
        assert observer.observe(screen(2.5, scroll=i * (-38), kind=kind), i) == []
    assert observer.camera_valid and observer.camera_shifted


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "friend"},
        {"positions": (1.1, 1.5, 1.9, 2.35, 2.8)},
        {"positions": (3.1, 3.1, 3.1, 3.1, 3.1)},
        {"row": 3},
    ],
)
def test_exclude_allies_wrong_way_stationary_and_unmapped_motion(change):
    assert not sequence(tracker(), **change)[0]


def test_opt_in_and_threshold():
    assert not sequence(tracker(barless=False))[0]
    for invalid in (True, 1, 15, 65, 34.5):
        with pytest.raises(ValueError):
            tracker(motion_threshold=invalid)
    for invalid in (1, None, "false"):
        with pytest.raises(ValueError):
            tracker(barless=invalid)
    assert not tracking.supported(
        base.level() | {"dynamic_camera": True}, camera=base.CAMERA, barless=True
    )
    ordinary = tracker(barless=False)
    assert ordinary.camera_valid and not ordinary.camera_shifted and not ordinary.pan_count


def test_ordinary_hp_tracking_has_no_numpy_requirement(monkeypatch):
    monkeypatch.setattr(tracking, "find_spec", lambda name: None)
    assert tracking.supported(base.level(), camera=base.CAMERA, moving=True)
    assert not tracking.supported(base.level(), camera=base.CAMERA, barless=True)
    assert not tracking.supported(
        base.level() | {"dynamic_camera": True}, camera=base.CAMERA, moving=True
    )


@pytest.mark.parametrize("size", [(960, 540), (1920, 1080)])
def test_resolution_change_and_gap_require_fresh_history(size):
    obj = tracker(moving=True)
    assert sequence(obj)[0]
    for i in range(5):
        image = screen(4.5 - 0.5 * i, scroll=21 * i).resize(size)
        result = obj.observe(image, i + 11)
        if i < 4:
            assert not result
    (record,) = result
    assert record.barless and record.point == pytest.approx((2.5, 1), abs=0.1)
    assert obj.camera_shifted and not obj.stale(image, record.id)


def test_stationary_view_does_not_accumulate_subpixel_drift():
    from core.automation.module_motion import _registration, _sample

    image = screen(2.5, kind="bar")
    crop = _sample(image)
    np.testing.assert_array_equal(_registration(crop, crop), np.eye(3))
    obj = tracker(moving=True)
    for now in range(12):
        assert not obj.observe(image, now)
    assert obj.camera_valid and not obj.camera_shifted and not obj.pan_count


def test_barless_needs_two_prior_frames_and_three_consistent_footprints():
    obj = tracker(confirm=2)
    for i in range(4):
        assert not obj.observe(screen(4.5 - 0.5 * i), i)
    (record,) = obj.observe(screen(2.5), 4)
    assert record.barless and not obj.stale(screen(2.5), record.id)
    assert obj.stale(screen(2.5, color=(170, 25, 98)), record.id)
    assert obj.stale(screen(1.8), record.id)
    assert not obj.observe(screen(), 5)
    assert not obj.observe(screen(2.0), 6)
    assert not obj.observe(screen(1.5), 15)
    obj.reset()
    assert not obj.observe(screen(1.1), 16)


def test_effects_and_friendly_colours_never_stand_in_for_silhouettes():
    obj = tracker()
    for i in range(9):
        image = screen()
        draw = ImageDraw.Draw(image)
        x = 810 - 32 * i
        draw.ellipse((x - 15, 206, x + 15, 257), fill=(255, 212, 115))
        draw.rectangle((x - 20, 183, x + 40, 186), fill=(57, 40, 22))
        draw.rectangle((x - 15, 315, x + 15, 356), fill=(24, 184, 234))
        assert not obj.observe(image, i)


def test_recheck_and_discontinuity_do_not_guess_a_pose():
    t = tracker(moving=True, barless=False)
    assert not t.camera_valid and t.camera_shifted
    assert not t.observe(screen(3.8, kind="bar"), 0)
    assert not t.observe(screen(3.5, kind="bar"), 1)
    (record,) = t.observe(screen(3.1, kind="bar"), 2)
    assert t.camera_valid and not t.camera_shifted
    assert t.camera_fresh(screen(3.1, kind="bar"))
    assert not t.camera_fresh(screen(3.1, scroll=30, kind="bar"))
    assert t.camera_valid and not t.camera_shifted and not t.pan_count
    for i in range(3, 6):
        assert not t.observe(screen(3.1, kind="bar", flat=True), i)
        assert not t.camera_valid and t.camera_shifted
        assert t.stale(screen(3.1, kind="bar"), record.id)
    assert not t.observe(screen(2.1, kind="bar", scroll=36), 10)
    assert t.camera_valid and t.camera_shifted
    t.reset()
    assert not t.camera_fresh(screen(2, kind="bar", scroll=36))
    assert not t.observe(screen(1.9, kind="bar", scroll=36), 12)
    assert t.camera_shifted
    assert not t.observe(screen(1.8, kind="bar"), 13)
    assert t.camera_valid and not t.camera_shifted


def test_registration_rejects_a_flat_background_and_only_moving_units():
    obj = tracker(moving=True)
    records, _ = sequence(obj, step=24, kind="bar", flat=True)
    assert not records and not obj.camera_valid


def test_ambiguous_repeating_floor_cannot_verify_camera_position():
    obj = tracker(moving=True)
    tile = np.random.default_rng(4).integers(55, 220, size=(20, 20), dtype=np.uint8)
    repeating = Image.fromarray(np.tile(tile, (9, 18))).resize((1440, 720))
    for i in range(3):
        assert not obj.observe(repeating.crop((80 * i, 0, 1280 + 80 * i, 720)), i)
        assert obj.camera_shifted and not obj.camera_valid


# 16-16 is a 30x8 map. Render the common floor-plane projection, then
# move the camera horizontally both continuously and with a large scene cut.
CAMERA = [-9, -7.1, -11.5]
FOCAL = 360 / math.tan(math.radians(20))
COS = math.cos(math.radians(30))
SIN = 0.5


def project(pos, shift):
    x, y = pos
    dx = x - 14.5 - CAMERA[0] - shift
    dy = 3.5 - y - CAMERA[1]
    depth = SIN * dy - COS * CAMERA[2]
    return round(640 + dx * FOCAL / depth), round(
        360 - (dy * COS + CAMERA[2] * SIN) * FOCAL / depth
    )


def wide(info, shift, point=None, markers=True):
    b = SIN * shift / (-CAMERA[2])
    c = (COS * FOCAL - SIN * 360) * shift / (-CAMERA[2])
    image = BOARD.transform(
        (1280, 720), Image.Transform.AFFINE, (1, b, c, 0, 1, 0), Image.Resampling.BILINEAR
    )
    d = ImageDraw.Draw(image)
    if markers:
        for cells, shade in [(info["starts"], (230, 45, 43)), (info["ends"], (35, 122, 220))]:
            for tile in cells:
                x, y = project(tile, shift)
                d.rectangle((x - 28, y - 26, x + 29, y + 26), outline=shade, width=7)
    if point:
        px, y = project(point, shift)
        d.rectangle((px - 23, y + 6, px + 23, y + 14), fill=(15, 20, 22))
        d.rectangle((px - 22, y + 8, px + 19, y + 11), fill=base.ORANGE)
    return image


def test_scripted_camera_scene_cut_requires_both_landmarks_and_reconfirmation():
    info = forecasts()["16-16"]["analysis"]
    assert not tracking.supported(info, camera=CAMERA)
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    for now in range(2):
        assert not obj.observe(wide(info, 0), now)
    assert obj.camera_valid and not obj.camera_shifted
    assert not obj.observe(wide(info, 18, markers=False), 2)
    assert obj.camera_shifted and not obj.camera_valid
    assert not obj.observe(wide(info, 18), 3)
    assert not obj.camera_valid
    for now in range(4, 7):
        image = wide(info, 18, (22, 3.7 + (now - 4) * 0.4))
        records = obj.observe(image, now)
    (record,) = records
    assert record.warning and record.point == pytest.approx((22, 4.5), abs=0.08)
    assert 25 in record.routes and not obj.stale(image, record.id)
    assert obj.pan_count > 0 and obj.camera_valid and obj.camera_shifted
    assert not obj.camera_fresh(image)


def test_continuous_perspective_pan_keeps_the_same_moving_track():
    info = forecasts()["16-16"]["analysis"]
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    keys = []
    for now in range(10):
        image = wide(
            info, 2 * now, (22, 4.5 + (now - 9) * 0.4) if now >= 6 else None, markers=False
        )
        keys.extend(obj.observe(image, now))
    assert len(keys) == 2 and keys[0].id == keys[1].id
    assert keys[-1].point == pytest.approx((22, 4.5), abs=0.2)
    assert keys[-1].warning and obj.camera_shifted


@pytest.mark.parametrize("count,size", [(2, (960, 540)), (3, (1280, 720)), (5, (1920, 1080))])
def test_camera_command_lock_requires_stationary_integer_offset_and_fresh_landmarks(count, size):
    info = forecasts()["16-16"]["analysis"]
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    now = 0
    for offset in (0, 18, 0):
        im = wide(info, offset).resize(size)
        for n in range(count):
            obj.observe(im, now)
            now += 1
            if n < count - 1:
                assert obj.calibrated_shift(count) is None
        assert obj.calibrated_shift(count) == offset
        assert obj.calibrated_fresh(im, offset, count)
        assert not obj.calibrated_fresh(im, offset + 1, count)
        assert not obj.calibrated_fresh(
            wide(info, offset, markers=False).resize(size), offset, count
        )
        # The same rounded column is not enough if the field is still sliding.
        assert not obj.calibrated_fresh(wide(info, offset + 0.075).resize(size), offset, count)
        assert obj.calibrated_shift(count) == offset
        assert obj.calibrated_shift(1) is None
        assert obj.calibrated_shift(6) is None


def test_tracking_continues_without_grant_during_pan_or_when_markers_disagree():
    info = forecasts()["16-16"]["analysis"]
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    for now in range(10):
        frame = wide(info, 2 * now)
        obj.observe(frame, now)
        assert obj.calibrated_shift(2) is None
    assert obj.camera_valid and obj.pan_count > 0
    obj.observe(frame, 10)
    assert obj.calibrated_shift(2) == 18
    obj.observe(frame, 11)
    assert obj.calibrated_shift() == 18
    assert not obj.calibrated_fresh(frame, 18.0)
    assert not obj.calibrated_fresh(Image.new("RGB", (100, 100)), 18)
    obj.reset()
    assert obj.calibrated_shift(2) is None
    # A trackable texture cannot replace a live pair of map landmarks.
    no_goals = info | {"ends": []}
    for now in range(12, 16):
        obj.observe(wide(no_goals, 18), now)
        assert obj.calibrated_shift(2) is None
    assert obj.camera_valid
    for now in range(16, 20):
        obj.observe(wide(info, 17.63), now)
        assert obj.calibrated_shift(2) is None
    assert obj.camera_valid


def test_marker_only_image_and_duplicate_spawn_goal_layout_are_not_a_lock():
    info = forecasts()["16-16"]["analysis"]
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    # Both marker colours but no distributed texture.
    im = Image.new("RGB", (1280, 720), (155, 156, 145))
    draw = ImageDraw.Draw(im)
    for tile, shade in (([22, 0], (230, 45, 43)), ([24, 5], (35, 122, 220))):
        x, y = project(tile, 18)
        draw.rectangle((x - 28, y - 26, x + 29, y + 26), outline=shade, width=7)
    for n in range(4):
        obj.observe(im, n)
    assert obj.calibrated_shift(2) is None
    repeated = info | {"starts": [[22, 0], [19, 0]], "ends": [[24, 5], [21, 5]]}
    obj = tracking.Tracker(repeated, camera=CAMERA, moving=True)
    art = wide(info | {"starts": [[22, 0]], "ends": [[24, 5]]}, 18)
    for n in range(4):
        obj.observe(art, n)
    assert obj.calibrated_shift(2) is None


def test_landmarks_recover_a_provisional_origin_after_initial_occlusion():
    info = forecasts()["16-16"]["analysis"]
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    for now in range(3):
        obj.observe(wide(info, 18, markers=False), now)
        assert obj.calibrated_shift(2) is None
    fresh = wide(info, 18)
    for now in range(3, 6):
        assert not obj.observe(fresh, now)
        if now < 5:
            assert obj.calibrated_shift() is None
    assert obj.calibrated_shift() == 18
    assert obj.calibrated_fresh(fresh, 18)


def test_new_frames_required_after_reset_gap_or_dropped_hud():
    info = forecasts()["16-16"]["analysis"]
    obj = tracking.Tracker(info, camera=CAMERA, moving=True)
    frame = wide(info, 18)
    for start in (0, 3, 10, 14):
        if start == 3:
            obj.reset()
        if start == 14:
            obj.observe(None, 13)
        for n in range(3):
            obj.observe(frame, start + n)
            assert obj.calibrated_shift() == (18 if n == 2 else None)
            assert obj.calibrated_fresh(frame, 18) == (n == 2)
            assert not obj.calibrated_fresh(frame, 0)
