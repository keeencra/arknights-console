"""Isolated SingleStep protocol tests with synthesized maps and no game process."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_module_live as live

from core.automation import copilot, module_steps


def plan():
    # Two equivalent flat posts and a high ground pair, across a wide battlefield.
    heights = [[0] * 30 for _ in range(8)]
    for x, y in ((21, 2), (3, 2), (21, 3)):
        heights[y][x] = 1
    return {
        "stage": "16-16",
        "moves": [
            {"name": "芬", "location": [23, 4], "direction": "Right", "costs": 10},
            {"name": "克洛丝", "location": [21, 2], "direction": "Down", "costs": 11},
            {"name": "香草", "location": [4, 4], "direction": "Right", "costs": 10},
        ],
        "skills": [0, 2],
        "first": False,
        "deploy": True,
        "radius": 2,
        "alternatives": [
            [{"location": [22, 4], "direction": "Left"}],
            [{"location": [21, 3], "direction": "Left"}],
            [],
        ],
        "calibration": {
            "size": [30, 8],
            "camera": [-9, -7.1, -11.5],
            "side": [-7.75680216, -7.60186289, -12.36070121],
            "heights": heights,
        },
        "pan_deploy": True,
        "pan_skill": True,
    }


def shift(delta, command):
    return b"C" + bytes([32 + delta]) + command


def test_calibrated_encoder_only_accepts_whole_tile_shift_and_single_steps():
    for offset in (0, 18, -1):
        for cmd in (b"D\x01", b"P\x01\x00", b"S\x00"):
            assert module_steps.calibrated_packet(cmd, offset) == shift(offset, cmd)
    assert module_steps.calibrated_packet(b"F\x00", 0) == shift(0, b"F\x00")
    assert module_steps.calibrated_packet(b"F\x00", 18) == shift(18, b"F\x00")
    for offset in (True, 1.0, 2.5, -32, 32, None):
        with pytest.raises(RuntimeError):
            module_steps.calibrated_packet(b"D\x00", offset)
    for cmd in (b"S\x01\x00", b"F\x00\x01", b"P\x00", b"Click"):
        with pytest.raises(RuntimeError):
            module_steps.calibrated_packet(cmd, 18)


@pytest.mark.parametrize("kind", ["assist", "barrier"])
def test_indirect_targets_are_never_sent_as_additional_field_taps(kind):
    code = "trap_014_tower" if kind == "assist" else "trap_020_roadblock"
    target = {
        "kind": kind,
        "id": code,
        "action": "Deploy",
        "actor": 0,
        "name": "芬",
        "location": [24, 4],
        "costs": 10,
        "kills": 0,
    }
    policy = plan() | {"field": [target], "field_size": [30, 8], "field_limit": 1}
    worker = module_steps.Orders(policy)
    assert worker.actions(shift(18, b"D\x00"))[0]["location"] == [5, 4]
    with pytest.raises(RuntimeError):
        worker.actions(shift(18, b"F\x00"))
    with pytest.raises(RuntimeError):
        worker.field.actions([0], {0})
    with pytest.raises(RuntimeError):
        module_steps.Orders(policy | {"field_size": [29, 8]})
    for change in [
        {"id": "trap_002_emp"},
        {"actor": True},
        {"actor": 2},
        {"name": "香草"},
        {"action": "Skill"},
        {"location": [23, 4]},
        {"location": [22, 4]},
        {"target": 2},
        {"kind": "device", "name": "机关", "action": "Skill"},
    ]:
        with pytest.raises(RuntimeError):
            module_steps.FieldOrders(policy | {"field": [target | change]})
    direct = target | {
        "id": "trap_002_emp",
        "kind": "device",
        "name": "震撼装置",
        "action": "Skill",
    }
    del direct["actor"]
    with pytest.raises(RuntimeError):
        module_steps.Orders(policy | {"field": [direct]})


def test_calibrated_device_can_only_be_used_once_in_its_original_view():
    device = {
        "kind": "device",
        "id": "trap_002_emp",
        "name": "震撼装置",
        "action": "Skill",
        "location": [5, 4],
        "costs": 10,
        "kills": 1,
    }
    policy = plan() | {"field": [device], "field_size": [30, 8], "field_limit": 1}
    worker = module_steps.Orders(policy)
    for packet in (b"F\x00", shift(1, b"F\x00"), shift(-1, b"F\x00"), shift(0, b"F\x01")):
        with pytest.raises(RuntimeError):
            worker.actions(packet)
    assert worker.actions(shift(0, b"F\x00")) == [
        {"type": "Skill", "location": [5, 4], "timeout": 1000}
    ]
    with pytest.raises(RuntimeError):
        worker.actions(shift(0, b"F\x00"))
    for change in [
        {"location": [24, 4]},
        {"name": "非法名称"},
        {"id": "trap_555_other"},
        {
            "kind": "card",
            "id": "trap_006_antidr",
            "name": "干扰装置",
            "action": "Deploy",
            "direction": "None",
        },
    ]:
        with pytest.raises(RuntimeError):
            module_steps.Orders(policy | {"field": [device | change]})


def test_second_mine_needs_its_own_view_and_grant():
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
    near = {**mine, "location": [9, 2], "pan": 0}
    p = plan() | {
        "pan_device": True,
        "pan_skill": False,
        "pan_deploy": False,
        "field_size": [30, 8],
        "field": [near, mine],
        "field_limit": 2,
    }
    worker = module_steps.Orders(p)
    for cmd in (
        shift(18, b"F\x00"),
        shift(0, b"F\x01"),
        shift(17, b"F\x01"),
        shift(18, b"D\x00"),
        b"F\x01",
    ):
        with pytest.raises(RuntimeError):
            worker.actions(cmd)
    assert not worker.field.used
    assert worker.actions(shift(0, b"F\x00"))[0]["location"] == [9, 2]
    assert worker.actions(shift(18, b"F\x01")) == [
        {"type": "Skill", "location": [4, 6], "timeout": 1000}
    ]
    assert mine["location"] == [22, 6]
    with pytest.raises(RuntimeError):
        worker.actions(shift(18, b"F\x01"))
    for change in (
        {"stage": "1-7"},
        {"pan_device": False},
        {"pan_device": 1},
        {"calibration": None},
    ):
        with pytest.raises(RuntimeError):
            module_steps.Orders(p | change)
    del p["pan_device"]
    with pytest.raises(RuntimeError):
        module_steps.Orders(p)
    p["pan_device"] = True
    p["calibration"]["heights"][3][8] = 1
    for changed in (
        {"pan": True},
        {"pan": 18.0},
        {"pan": 17},
        {"pan": 0},
        {"location": [26, 3]},
        {"location": [23, 6]},
        {"id": "trap_002_emp", "name": "震撼装置"},
    ):
        with pytest.raises(RuntimeError):
            module_steps.Orders(p | {"field": [near, mine | changed]})


def test_coils_require_one_prior_matching_card_and_never_replay():
    first = {
        "kind": "card",
        "id": "trap_019_electric",
        "name": "梅什科线圈",
        "action": "Deploy",
        "direction": "None",
        "location": [5, 4],
        "costs": 5,
        "kills": 0,
    }
    second = first | {"location": [5, 6], "requires_field": 0}
    policy = {"moves": [], "field": [first, second], "field_limit": 3, "field_size": [10, 8]}
    worker = module_steps.FieldOrders(policy)
    with pytest.raises(RuntimeError):
        worker.actions([1], set())
    assert worker.actions([0], set())[0]["location"] == [5, 4]
    assert worker.actions([1], set())[0]["location"] == [5, 6]
    with pytest.raises(RuntimeError):
        worker.actions([1], set())
    for req in (-1, 1, 2, False, None):
        with pytest.raises(RuntimeError):
            module_steps.FieldOrders(policy | {"field": [first, second | {"requires_field": req}]})
    for change in ({"name": "其他卡"}, {"id": "trap_006_antidr"}):
        with pytest.raises(RuntimeError):
            module_steps.FieldOrders(policy | {"field": [first | change, second]})
    with pytest.raises(RuntimeError):
        module_steps.FieldOrders(policy | {"field": [first, second, second | {"location": [7, 4]}]})


def test_camera_coordinates_are_local_to_one_action_and_never_replace_world_positions():
    policy = plan()
    worker = module_steps.Orders(policy)
    worker.actions(shift(0, b"D\x02"))
    assert worker.locations[2] == [4, 4]
    (deploy,) = worker.actions(shift(18, b"P\x00\x00"))
    assert deploy == {
        "name": "芬",
        "location": [4, 4],
        "direction": "Left",
        "type": "Deploy",
        "costs": 10,
    }
    assert worker.locations[0] == [22, 4] and policy["moves"][0]["location"] == [23, 4]
    with pytest.raises(RuntimeError):
        worker.actions(shift(0, b"S\x00"))
    for dx in (18, 19, 18):
        assert worker.actions(shift(dx, b"S\x00")) == [
            {"type": "SkillUsage", "location": [22 - dx, 4], "skill_usage": 1, "post_delay": 500}
        ]
    assert worker.actions(shift(0, b"S\x02"))[0]["location"] == [4, 4]
    with pytest.raises(RuntimeError):
        worker.actions(shift(19, b"D\x00"))


def test_calibrated_view_rejects_hidden_or_wrong_height_without_reserving_an_operator():
    worker = module_steps.Orders(plan())
    for delta, command in [(0, b"D\x00"), (18, b"D\x02"), (18, b"P\x01\x00"), (31, b"D\x00")]:
        with pytest.raises(RuntimeError):
            worker.actions(shift(delta, command))
        assert not worker.placed
    assert worker.actions(shift(18, b"D\x01"))[0]["location"] == [3, 2]
    with pytest.raises(RuntimeError):
        worker.actions(shift(18, b"S\x01"))


def test_shifted_controls_do_not_expand_authorization():
    worker = module_steps.Orders(plan() | {"pan_deploy": False, "pan_skill": False})
    worker.actions(shift(0, b"D\x02"))
    assert worker.actions(shift(0, b"S\x02"))[0]["location"] == [4, 4]
    for cmd in [shift(18, b"D\x00"), shift(18, b"P\x00\x00"), shift(1, b"S\x02")]:
        with pytest.raises(RuntimeError, match="未授权"):
            worker.actions(cmd)
    first = module_steps.Orders(plan() | {"first": True})
    with pytest.raises(RuntimeError):
        first.actions(shift(0, b"D\x02"))
    with pytest.raises(RuntimeError):
        first.actions(shift(18, b"S\x00"))
    assert first.actions(shift(18, b"D\x00"))[0]["location"] == [5, 4]
    with pytest.raises(RuntimeError):
        first.actions(shift(18, b"D\x00"))
    with pytest.raises(RuntimeError):
        first.actions(shift(18, b"S\x00\x02"))
    off = module_steps.Orders(plan() | {"pan_skill": False})
    off.actions(shift(18, b"D\x00"))
    with pytest.raises(RuntimeError, match="未授权"):
        off.actions(shift(18, b"S\x00"))


def test_shift_protocol_never_accepts_arbitrary_coordinates_or_plain_steps():
    p = plan()
    worker = module_steps.Orders(p)
    for packet in (
        b"D\x00",
        b"P\x00\x00",
        b"S\x00",
        b"F\x00",
        b"C",
        b"C\x00",
        b"C\x20D",
        shift(18, b"F\x00"),
        shift(18, b"C\x00"),
        shift(-32, b"D\x00"),
        shift(32, b"D\x00"),
        shift(18, b"D\x00\x01"),
        shift(18, b"P\x00"),
        shift(18, b"S\x00\x02"),
    ):
        with pytest.raises(RuntimeError):
            worker.actions(packet)
    basic = {k: v for k, v in p.items() if k not in {"pan_deploy", "pan_skill", "calibration"}}
    with pytest.raises(RuntimeError):
        module_steps.Orders(basic).actions(shift(18, b"D\x00"))
    for change in [
        {"calibration": None},
        {"calibration": {}},
        {"pan_skill": 1},
        {"pan_deploy": "yes"},
    ]:
        with pytest.raises(RuntimeError):
            module_steps.Orders(p | change)
    assert not worker.placed


@pytest.mark.parametrize("late", ["", "append", "running", "receipt"])
def test_native_calibration_is_time_limited_and_never_sends_raw_pixel_input(
    tmp_path, monkeypatch, late
):
    core, pipe = live.Core(""), Mock()
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(module_steps, "time", SimpleNamespace(monotonic=lambda: clock.now))
    append = core.AsstAppendTask

    def record(*args):
        number = append(*args)
        if late == "append" and number == 4:
            clock.now = 4
        return number

    def running(*args):
        if core.started == 4 and late in ("running", "receipt"):
            clock.now = 4
            return late == "running"
        return False

    core.AsstAppendTask = record
    core.AsstRunning.side_effect = running
    pipe.recv_bytes.side_effect = [b"start", shift(18, b"P\x00\x00"), shift(19, b"S\x00"), b"done"]

    def run():
        copilot._drive_core(core, pipe, tmp_path, tmp_path, "fixture", "fixture", 4, steps=plan())

    if late:
        with pytest.raises(RuntimeError, match="校准指令超时"):
            run()
        assert core.started == (3 if late == "append" else 4)
        assert [call.args[0] for call in pipe.send_bytes.call_args_list] == [b"ready", b"battle"]
    else:
        run()
        assert [call.args[0] for call in pipe.send_bytes.call_args_list] == [
            b"ready",
            b"battle",
            b"step",
            b"step",
            b"finished",
        ]
        assert [
            (a["type"], a["location"])
            for _, spec in core.tasks[3:]
            for a in spec["details"]["actions"]
        ] == [("Deploy", [4, 4]), ("SkillUsage", [3, 4])]
    core.AsstStop.assert_called_once()
    core.AsstDestroy.assert_called_once()
