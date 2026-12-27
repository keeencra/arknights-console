"""Synthetic field actions only. No emulator, client or MaaCore library is opened."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from core.automation.module_field import Field, project
from core.automation.module_steps import Orders
from core.automation.module_vision import Hud
from core.automation.session import ActionBlocked

VIEW = [0, -4.8, -8]
SIZE = [6, 5]
MOVE = {"type": "Deploy", "name": "芬", "location": [4, 3], "direction": "Left", "costs": 10}
DEVICE = {
    "kind": "device",
    "action": "Skill",
    "location": [2, 1],
    "name": "震撼装置",
    "id": "trap_002_emp",
    "kills": 1,
    "costs": 10,
}
CARD = {
    "kind": "card",
    "action": "Deploy",
    "location": [2, 3],
    "name": "干扰装置",
    "id": "trap_006_antidr",
    "kills": 0,
    "costs": 10,
    "direction": "None",
}
ROAD = {
    "kind": "barrier",
    "action": "Deploy",
    "location": [4, 1],
    "name": "芬",
    "id": "trap_020_roadblock",
    "kills": 0,
    "costs": 10,
    "actor": 0,
}
CMD = ("field", [0], "field")


def plan(*rows):
    return {
        "moves": [MOVE],
        "skills": [],
        "deploy": False,
        "first": False,
        "field": list(rows),
        "field_size": SIZE,
        "field_camera": VIEW,
        "field_limit": 3,
        "reserve": 10,
    }


def field(*rows):
    return Field(plan(*rows), [MOVE])


def role_mark():
    marker = Image.new("L", (29, 24), 45)
    brush = ImageDraw.Draw(marker)
    for x in range(3, 26, 5):
        brush.rectangle((x, 3, x + 1, 19), fill=241)
    brush.rectangle((5, 8, 23, 13), fill=230)
    return marker


@pytest.fixture
def role_path(tmp_path):
    folder = tmp_path / "resource" / "template" / "Battle" / "OperRole"
    folder.mkdir(parents=True)
    role_mark().save(folder / "BattleOperRoleDrone.png")
    return str(tmp_path)


def screen(*, device=False, card=False, road=False, built=False, bg=45, scale=(1280, 720)):
    image = Image.new("RGB", (1280, 720), (bg, bg, bg))
    draw = ImageDraw.Draw(image)
    x, y = project(DEVICE["location"], SIZE, VIEW)
    if device:
        draw.polygon(
            [(x - 8, y - 108), (x + 4, y - 120), (x + 16, y - 108), (x + 4, y - 96)],
            fill=(245, 205, 30),
        )
    if card:
        draw.rectangle((1070, 611, 1150, 713), fill=(250, 238, 255))
        image.paste(role_mark(), (1071, 599))
        draw.rectangle((1111, 593, 1120, 602), fill=(220, 206, 210))
    if road:
        x, y = project(ROAD["location"], SIZE, VIEW)
        for v in range(x - 22, x + 24, 6):
            draw.rectangle((v, y - 38, v + 2, y + 2), fill=(218, 200, 180))
    if built:
        x, y = project(CARD["location"], SIZE, VIEW)
        draw.rectangle((x - 19, y - 30, x + 19, y + 4), fill=(182, 148, 209))
    return SimpleNamespace(image=image.resize(scale))


def observe(f, n, frame, dp=25, kills=1, enabled=True, root=""):
    s = Mock()
    s.account.maa_dir = root
    return f.sample(frame, Hud(kills, dp, 3), dp, n, s, enabled=enabled)


@pytest.mark.parametrize("resolution", [(960, 540), (1280, 720), (1920, 1080)])
def test_projected_ready_marker_and_payment_need_independent_confirmation(resolution):
    f = field(DEVICE)
    assert project([2, 1], SIZE, VIEW) == (590, 257)
    assert project([2, 1], SIZE, VIEW, 1) != (590, 257)
    yes = screen(device=True, scale=resolution)
    no = screen(scale=resolution)
    assert not observe(f, 1, yes, kills=0)
    assert not observe(f, 2, yes, dp=19)
    assert not observe(f, 3, yes, enabled=False)
    assert not observe(f, 4, yes)
    assert not observe(f, 5, no)
    assert not observe(f, 6, yes)
    assert observe(f, 7, yes) == CMD
    assert f.fresh(yes.image)
    assert not f.fresh(no.image)
    f.accepted(Mock(), CMD, 7.1)
    f.reset()
    assert f.pending
    with pytest.raises(ActionBlocked):
        f.finish()
    with pytest.raises(ActionBlocked):
        f.accepted(Mock(), CMD, 8)
    for n in (8, 9):
        assert not observe(f, n, yes, dp=15)
    for n in (10, 11):
        assert not observe(f, n, no)
    assert f.pending
    assert not observe(f, 12, no, dp=16)
    assert not observe(f, 13, no, dp=17)
    assert f.pending is None and f.summary()["devices"] == 1
    assert not observe(f, 14, yes) and not observe(f, 15, yes)
    f.finish()


def test_failed_activation_is_not_retried_or_cleared_by_reset():
    f = field(DEVICE)
    frame = screen(device=True)
    assert not observe(f, 0, frame)
    assert observe(f, 1, frame) == CMD
    f.accepted(Mock(), CMD, 2)
    f.reset()
    with pytest.raises(ActionBlocked, match="未核实"):
        observe(f, 15, frame)
    assert f.pending and not f.summary()["devices"]


def test_free_device_must_be_charged_before_each_verified_attempt():
    f = field(DEVICE | {"costs": 0, "seconds": 5})
    frame = screen(device=True)
    for i in range(6):
        assert not observe(f, i, frame, dp=1)
    assert observe(f, 6, frame, dp=1) == CMD
    f.accepted(Mock(), CMD, 6)
    for i in (7, 8):
        assert not observe(f, i, screen(), dp=1)
    assert f.summary()["devices"] == 1


@pytest.mark.parametrize("price", [0, 10])
def test_card_verification_rejects_empty_or_stale_deck(price, role_path):
    f = field(CARD | {"costs": price, "target": 0})
    frame = screen(card=True)
    assert not observe(f, 0, frame) and not observe(f, 1, frame)
    f.deployed(0, 2)
    assert not observe(f, 3, screen(), root=role_path) and not observe(f, 4, screen())
    assert not observe(f, 5, frame)
    assert observe(f, 6, frame) == CMD and f.fresh(frame.image)
    assert not f.fresh(screen().image)
    assert not f.fresh(screen(card=True, built=True).image)
    f.accepted(Mock(), CMD, 6)
    for i in (7, 8):
        assert not observe(f, i, screen(), dp=25)
    assert f.pending
    for i in (9, 10):
        assert not observe(f, i, screen(built=True), dp=25 - price)
    assert f.summary()["cards"] == 1
    assert not observe(f, 11, frame) and not observe(f, 12, frame)


def test_multiple_bright_operators_without_device_no_action(role_path):
    f = field(CARD)
    ordinary = screen()
    brush = ImageDraw.Draw(ordinary.image)
    for x in range(650, 1180, 90):
        brush.rectangle((x, 592, x + 80, 716), fill=(230, 209, 210))
        brush.rectangle((x + 4, 595, x + 30, 623), fill=(10, 14, 18))
    for n in range(3):
        assert not observe(f, n, ordinary, root=role_path)
    disabled = screen(card=True)
    ImageDraw.Draw(disabled.image).rectangle((1108, 589, 1123, 606), fill="black")
    for n in range(3, 6):
        assert not observe(f, n, disabled)
    assert not observe(f, 6, screen(card=True))
    assert observe(f, 7, screen(card=True)) == CMD
    assert not f.fresh(ordinary.image) and not f.fresh(disabled.image)
    missing = field(CARD)
    assert not observe(missing, 0, screen(card=True))
    assert not observe(missing, 1, screen(card=True))


def test_immediate_dp_recovery_requires_two_changes_and_observed_debit(role_path):
    f = field(CARD | {"costs": 3})
    yes = screen(card=True)
    assert not observe(f, 1, yes, root=role_path)
    assert observe(f, 2, yes) == CMD
    f.accepted(Mock(), CMD, 2.1)
    f.reset()
    after = screen(card=True, built=True)
    assert not observe(f, 2.4, after) and not observe(f, 2.7, after)
    assert f.pending
    assert not f.sample(after, Hud(1, 25, 3), 23, 3, Mock(), enabled=False)
    assert f.pending and not observe(f, 3.3, after)
    assert not f.pending and f.summary()["cards"] == 1


def test_costly_action_is_not_confirmed_after_single_unreliable_reading():
    f = field(DEVICE)
    observe(f, 0, screen(device=True))
    assert observe(f, 1, screen(device=True)) == CMD
    f.accepted(Mock(), CMD, 1)
    observe(f, 1.3, screen(), dp=15)
    for t in (1.6, 1.9):
        assert not observe(f, t, screen(), dp=25)
        assert f.pending


def test_roadblock_only_observes_original_actor_and_never_orders_a_second_deployment():
    f = field(ROAD)
    for n in (0, 1):
        assert not observe(f, n, screen(road=True), enabled=False)
    f.deployed(0, 1.2)
    f.deployed(0, 1.3)
    f.reset()
    assert f.summary()["barrier_orders"] == 1
    for n in (2, 3):
        assert not observe(f, n, screen())
    assert not observe(f, 4, screen(road=True)) and not f.summary()["barriers"]
    for n in (5, 6, 7):
        assert not observe(f, n, screen())
    assert f.summary()["barriers"] == 1 and not f.pending
    f.finish()
    uncertain = field(ROAD)
    uncertain.deployed(0, 1)
    uncertain.finish()
    assert uncertain.summary()["barrier_orders"] == 1 and not uncertain.summary()["barriers"]


def test_native_field_indices_are_separate_bounded_and_single_use():
    worker = Orders(plan(DEVICE, CARD | {"target": 0}, ROAD) | {"first": True})
    with pytest.raises(RuntimeError):
        worker.actions(b"F\x00")
    assert worker.actions(b"D\x00") == [MOVE]
    for packet in [b"F", b"F\x00\x01", b"F\xff", b"F\x02", b"FClick"]:
        with pytest.raises(RuntimeError):
            worker.actions(packet)
    assert worker.actions(b"F\x00") == [{"type": "Skill", "location": [2, 1], "timeout": 1000}]
    assert worker.actions(b"F\x01") == [
        {
            "type": "Deploy",
            "role": "Drone",
            "name": "干扰装置",
            "location": [2, 3],
            "costs": 10,
            "direction": "None",
        }
    ]
    for packet in (b"F\x00", b"F\x01", b"D\x00"):
        with pytest.raises(RuntimeError):
            worker.actions(packet)
    with pytest.raises(RuntimeError):
        Orders(plan(CARD | {"target": 0})).actions(b"F\x00")


@pytest.mark.parametrize(
    "invalid",
    [
        plan(DEVICE, DEVICE),
        plan(DEVICE) | {"field_limit": 0},
        plan(DEVICE, CARD) | {"field_limit": 1},
        plan(DEVICE | {"location": [6, 1]}),
        plan(CARD | {"location": [4, 3]}),
        plan(CARD | {"action": "Click"}),
        plan(CARD | {"target": True}),
        plan(CARD | {"costs": -2}),
        plan(CARD | {"direction": "Shoot"}),
        plan(DEVICE | {"id": "trap_020_roadblock"}),
        plan(ROAD | {"actor": 1}),
        plan(ROAD | {"action": "Retreat"}),
        plan(DEVICE) | {"alternatives": [[{"location": [2, 1]}]]},
    ],
)
def test_invalid_field_worker_plans_fail_before_battle(invalid):
    with pytest.raises(RuntimeError):
        Orders(invalid)
