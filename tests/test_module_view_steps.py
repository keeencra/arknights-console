"""No DLLs, devices, accounts or production maps. Exercise the actual worker loop."""

import json
import struct
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_module_camera_steps as camera
import test_module_live as live

from core.automation import copilot, module_forecast, module_generate
from core.automation import module_calibration as cal
from core.automation.module_steps import Orders, view_packet
from core.automation.module_view_resource import ViewResource

RIGHT = (17.75, 0.3, 1.072)
WIDE = (18, 0, 1)


def advanced(**options):
    p = camera.plan()
    # Right mine: the world tile is low, the tile at the equivalent X is raised.
    p["calibration"]["heights"][3][8] = 1
    p["view_options"] = {
        "fractional": True,
        "vertical": True,
        "zoom": True,
        "height": True,
        "zoom_pct": 15,
        "max_y": 2,
        **options,
    }
    return p


def mines(**options):
    row = {
        "kind": "device",
        "id": "trap_270_spawnp",
        "action": "Skill",
        "name": "隐蔽矿道",
        "costs": 0,
        "kills": 30,
    }
    return advanced(**options) | {
        "field": [
            row | {"location": [9, 2]},
            row | {"location": [22, 6], "pan": 18},
            row | {"location": [26, 3], "pan": 18},
        ],
        "field_size": [30, 8],
        "field_limit": 3,
        "pan_device": True,
    }


def test_view_encoder_bounds_unknown_and_batched_commands():
    for pose in (
        (-31.01, 0, 1),
        (1, 4.01, 1),
        (True, 1, 1),
        (0, float("nan"), 1),
        (0, 0, 0.699),
        (0, 0, 1.301),
        (1, 1, 1.0001),
        (1.001, 1, 1),
        (0, 0),
        [0, 0, 1],
    ):
        with pytest.raises(RuntimeError):
            view_packet(b"D\x00", pose)
    for step in (b"F\x00\x00", b"P\x00", b"Click", b"S\x00\x01", b"D\x00\x01", b""):
        with pytest.raises(RuntimeError):
            view_packet(step, RIGHT)
    plan = advanced()
    worker = Orders(plan)
    good = view_packet(b"P\x00\x00", RIGHT)
    assert len(good) == 10
    for bad in (
        good[1:],
        good[:-1],
        good + b"\x00",
        b"C2P\x00\x00",
        b"P\x00\x00",
        b"V" + struct.pack(">hhH", 1800, -401, 1000) + b"D\x00",
        b"V" + struct.pack(">hhH", 1800, 0, 0) + b"D\x00",
        b"V" + struct.pack(">hhH", 1800, 0, 1000) + b"S\x00\x00",
        b"V" + struct.pack(">hhH", 1800, 0, 1000) + b"X\x00",
    ):
        with pytest.raises(RuntimeError):
            worker.actions(bad)
    assert not worker.placed
    with pytest.raises(RuntimeError):
        Orders(camera.plan()).actions(good)
    for change in (
        {"stage": "3-7"},
        {"calibration": None},
        {"view_options": None},
        {"view_options": {"fractional": True}},
        {"view_options": plan["view_options"] | {"height": 1}},
    ):
        with pytest.raises(RuntimeError):
            Orders(plan | change)


@pytest.mark.parametrize(
    "option,pose",
    [
        ({"fractional": False}, (17.5, 0, 1)),
        ({"fractional": False}, (18, 0.3, 1)),
        ({"vertical": False}, (18, 1, 1)),
        ({"max_y": 1}, (18, 1.01, 1)),
        ({"zoom": False}, (18, 0, 1.001)),
        ({"zoom_pct": 10}, (18, 0, 0.899)),
    ],
)
def test_pose_grants_are_checked_independently_inside_worker(option, pose):
    worker = Orders(advanced(**option))
    with pytest.raises(RuntimeError):
        worker.actions(view_packet(b"D\x00", pose))
    assert not worker.placed
    worker.actions(view_packet(b"D\x00", WIDE))
    with pytest.raises(RuntimeError):
        worker.actions(view_packet(b"S\x00", pose))


def test_projected_actions_keep_the_owner_world_cell_and_independent_pan_permissions():
    worker = Orders(advanced())
    worker.actions(view_packet(b"D\x02", cal.ORIGIN))
    with pytest.raises(RuntimeError):
        worker.actions(view_packet(b"S\x02", RIGHT))
    assert worker.actions(view_packet(b"P\x00\x00", RIGHT))[0]["location"] == [22, 4]
    assert worker.actions(view_packet(b"S\x00", (18.1, -0.23, 0.93))) == [
        {"type": "SkillUsage", "location": [22, 4], "skill_usage": 1, "post_delay": 500}
    ]
    assert worker.locations == [[22, 4], [21, 2], [4, 4]]
    assert worker.actions(view_packet(b"S\x02", cal.ORIGIN))[0]["location"] == [4, 4]
    for key in ("pan_skill", "pan_deploy"):
        worker = Orders(advanced() | {key: False})
        worker.actions(view_packet(b"D\x02", cal.ORIGIN))
        cmd = b"S\x02" if key == "pan_skill" else b"D\x00"
        for pose in ((0, 0.1, 1), (0.01, 0, 1), (0, 0, 0.99)):
            with pytest.raises(RuntimeError, match="未授权"):
                worker.actions(view_packet(cmd, pose))


def test_second_mine_preserves_height_and_must_not_use_normal_or_distant_view():
    with pytest.raises(RuntimeError):
        Orders(mines(height=False))
    with pytest.raises(RuntimeError):
        Orders(mines() | {"pan_device": False})
    worker = Orders(mines())
    for index, pose in ((0, RIGHT), (0, (0, 0, 1.1)), (2, (19.01, 0, 1)), (1, cal.ORIGIN)):
        with pytest.raises(RuntimeError):
            worker.actions(view_packet(b"F" + bytes([index]), pose))
    assert not worker.field.used
    for index, pose, expected in [(0, cal.ORIGIN, [9, 2]), (1, WIDE, [22, 6]), (2, RIGHT, [26, 3])]:
        command = view_packet(b"F" + bytes([index]), pose)
        assert worker.actions(command) == [{"type": "Skill", "location": expected, "timeout": 1000}]
        with pytest.raises(RuntimeError):
            worker.actions(command)


def fixture_map(root, p, monkeypatch):
    folder = root / "resource" / "Arknights-Tile-Pos"
    folder.mkdir(parents=True)
    g = p["calibration"]
    key = {"stageId": "fake16", "code": "16-16", "levelId": "test", "height": 8, "width": 30}
    doc = {
        **key,
        "view": [g["camera"], g["side"]],
        "tiles": [
            [
                {"tileKey": "tile_wall" if h else "tile_road", "heightType": h, "buildableType": 1}
                for h in row
            ]
            for row in g["heights"]
        ],
    }
    doc["tiles"][3][0]["tileKey"] = "tile_start"
    doc["tiles"][7][28]["tileKey"] = "tile_end"
    overview = {"fixture": key | {"filename": "fake16-map.json"}}
    (folder / "overview.json").write_bytes(json.dumps(overview).encode())
    (folder / "fake16-map.json").write_bytes(json.dumps(doc).encode())

    def verify(stage, record, path):
        assert stage == "16-16" and Path(path) == root
        return module_generate.map_document(path, stage, "fake16")

    monkeypatch.setattr(module_forecast, "verify_map", verify)
    return doc


def test_centered_zoom_out_keeps_the_skill_button_when_all_gates_fit(tmp_path, monkeypatch):
    root, work = tmp_path / "source", tmp_path / "worker"
    work.mkdir()
    p = advanced(zoom_pct=30)
    fixture_map(root, p, monkeypatch)
    geometry = p["calibration"]
    overlay = ViewResource(Mock(), "16-16", geometry, root, work)
    pose = (8.75, 2, 0.7)
    location = [20, 1]
    assert cal.approved(geometry, p["view_options"], location, pose, deploy=False)
    overlay.select({"type": "SkillUsage", "location": location}, pose)
    camera, side = json.loads((work / overlay.relative).read_bytes())["view"]
    assert camera[0] == -0.25
    assert side[0] == pytest.approx(geometry["side"][0] - geometry["camera"][0])


@pytest.mark.parametrize("bad", ["", "overlay", "unrecognized", "changed", "projection"])
def test_native_overlay_private_to_worker_and_required_before_start(tmp_path, monkeypatch, bad):
    root, work = tmp_path / "source", tmp_path / "worker"
    work.mkdir()
    p = mines()
    doc = fixture_map(root, p, monkeypatch)
    before = {f: f.read_bytes() for f in root.rglob("*.json")}
    if bad == "changed":
        p["calibration"]["heights"][3][26] = 1
    if bad == "projection":
        monkeypatch.setattr(cal, "projected_views", lambda *a, **k: None)
    core, pipe = live.Core(""), Mock()
    core.AsstLoadResource = Mock(side_effect=[1, bad != "overlay"])
    original_append = core.AsstAppendTask
    overlays = []

    def append(handle, task, raw):
        spec = json.loads(raw)
        if spec.get("subtype") == "stage":
            if bad == "unrecognized":
                return 0
            alias = spec["details"]["stage_name"]
            assert alias.startswith("akview")
            overlay = Path(core.AsstLoadResource.call_args.args[0].decode())
            assert overlay.is_relative_to(work)
            overlays.append((overlay, alias))
        if spec.get("subtype") == "action":
            folder, code = overlays[0]
            copy = module_generate.map_document(folder, code, code)
            assert copy["tiles"] == doc["tiles"]
            (action,) = spec["details"]["actions"]
            if action["type"] == "Output":
                assert copy["view"] == doc["view"]
            else:
                where, pose, kind = steps[len(core.tasks) - 3]
                assert action["type"] == kind and action["location"] == where
                assert copy["view"] == cal.projected_views(
                    p["calibration"], where, pose, deploy=kind == "Deploy"
                )
        return original_append(handle, task, raw)

    steps = [
        ([22, 4], RIGHT, "Deploy"),
        ([22, 4], (18.12, -0.3, 0.97), "SkillUsage"),
        ([26, 3], WIDE, "Skill"),
        ([9, 2], cal.ORIGIN, "Skill"),
    ]
    core.AsstAppendTask = append
    pipe.recv_bytes.side_effect = [
        b"start",
        *[
            view_packet(cmd, pose)
            for cmd, (_, pose, _) in zip(
                [b"P\x00\x00", b"S\x00", b"F\x02", b"F\x00"], steps, strict=True
            )
        ],
        b"done",
    ]

    def run():
        copilot._drive_core(core, pipe, root, work, "fixture", "fixture", 4, steps=p)

    if not bad:
        run()
        assert len(core.tasks) == 3 + len(steps)
        assert [call.args[0] for call in pipe.send_bytes.call_args_list] == [
            b"ready",
            b"battle",
            *([b"step"] * len(steps)),
            b"finished",
        ]
    elif bad == "projection":
        with pytest.raises(RuntimeError, match="投影"):
            run()
        assert core.started == 3
        assert [call.args[0] for call in pipe.send_bytes.call_args_list] == [b"ready", b"battle"]
    else:
        with pytest.raises(RuntimeError):
            run()
        assert not core.started and not pipe.send_bytes.called
    assert core.AsstLoadResource.call_count == (1 if bad == "changed" else 2)
    assert {f: f.read_bytes() for f in root.rglob("*.json")} == before
    with pytest.raises(RuntimeError, match="临时资源"):
        ViewResource(core, "16-16", p["calibration"], root, root)
