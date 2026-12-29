"""Medicine selection on scripted images. The screen helper never confirms a bill."""

import pytest
import test_battles as battle
import test_sanity_daily as combat

from core.automation.medicine_screen import choose
from core.automation.sanity_screen import CombatScreen
from core.automation.session import ActionBlocked

TEMPLATES = {name: image.convert("L") for name, image in combat.SAMPLES.items()}


def screen(frame):
    return CombatScreen(frame, TEMPLATES, bill=True)


def session(*frames):
    s = battle.Session(*frames)
    s.finish_requested = lambda: False
    s.pending = False
    return s


def card(x=1080, gain=20, expiry="2小时", stock=4):
    return [(f"+{gain}", x, 263), (str(stock), x, 309), (expiry, x, 353)]


def panel(*rows, selected=False, target=55, quantity=1):
    labels = ["恢复理智", ("135", 486, 353), *rows]
    if selected:
        labels.extend([(str(quantity), 1050, 263), (str(target), 400, 430)])
    frame = combat.mark(battle.frame(*labels), "UseMedicine", 665, 80)
    if selected:
        combat.mark(frame, "MedicineReduceIcon", 1105, 210)
    return combat.mark(frame, "MedicineConfirm", 1070, 560)


def read(s, frame, *, gap=18, fallback=False):
    return choose(s, screen(frame), 35, 135, 35 + gap, 48, fallback)


@pytest.mark.parametrize(("expiry", "fallback", "minutes"), [
    ("1天", False, 2880), ("2天", False, None), ("2天", True, 4320),
    ("48小时", False, None), ("永久", True, None), ("过期", True, None),
])
def test_single_existing_selection_has_no_extra_taps(expiry, fallback, minutes):
    s = session()
    _, selected = read(s, combat.medicine(expiry=expiry), fallback=fallback)
    if minutes is None:
        assert selected is None
    else:
        assert selected == ((1091, 572), {
            "method": "medicine", "stock": 3, "minutes_left": minutes, "gain": 60, "capacity": 135,
        })
    assert not s.actions


@pytest.mark.parametrize("frame", [
    combat.medicine(stock=0), combat.medicine(target=136), combat.medicine(quantity=2),
    panel("暂无可用理智药"), panel(*card(stock=0)), panel(*card(gain=110)),
    combat.medicine(("1小时", 1080, 353), ("4", 1080, 309), ("+20", 1200, 263)),
])
def test_no_use_without_matching_quantity_stock_expiry_and_capacity(frame):
    s = session()
    page, selected = read(s, frame)
    assert not selected and page.frame is frame and not s.actions


@pytest.mark.parametrize("gap", [0, -2, 101])
def test_never_select_without_a_recoverable_gap(gap):
    s = session()
    _, selected = read(s, combat.medicine(*card()), gap=gap)
    assert selected is None and not s.actions


@pytest.mark.parametrize("frame", [
    combat.medicine("源石"), panel("暂无理智药", "源石"), combat.medicine("支付"),
    combat.mark(panel("暂无理智药"), "UseStone", 663, 218),
    combat.mark(combat.medicine(), "MedicineReduceIcon", 1080, 210),
    combat.medicine("暂无理智药"), battle.frame("恢复理智", "暂无理智药"),
])
def test_payment_ambiguous_and_unverified_panels_block_without_tapping(frame):
    s = session()
    with pytest.raises(ActionBlocked):
        read(s, frame)
    assert not s.actions


@pytest.mark.parametrize(("expiry", "gap", "gain"), [
    ("2小时", 40, 20),  # earlier expiry precedes a better sized, later bottle
    ("1天", 18, 20),   # same expiry, use the smaller sufficient dose
    ("1天", 65, 80),   # one dose can cover the next run
])
def test_choose_rechecks_deselection_and_new_single_preview(expiry, gap, gain):
    new_card = card(expiry=expiry, gain=gain)
    old_card = card(x=875, gain=60, expiry="1天", stock=3)
    after = panel(*old_card, *new_card[1:], selected=True, target=35 + gain)
    s = session(panel(*old_card, *new_card), after)
    page, selection = read(s, combat.medicine(*new_card), gap=gap)
    assert page.frame is after
    button, facts = selection
    assert button == (1091, 572) and facts["gain"] == gain and facts["stock"] == 4
    assert s.actions == [("tap", 921, 222), ("tap", 1080, 263)]
    assert all(c.kwargs == {"medicine_dialog": True} for c in s.capture.call_args_list)


def test_select_from_unselected_card_only_with_explicit_evidence():
    after = panel(*card()[1:], selected=True)
    s = session(after)
    page, (_, facts) = read(s, panel(*card()))
    assert page.frame is after and facts["minutes_left"] == 180
    assert s.actions == [("tap", 1080, 263)]


@pytest.mark.parametrize("changed", [
    panel(*card(stock=3)[1:], selected=True),
    panel(*card(expiry="1小时")[1:], selected=True),
    panel(*card()[1:], selected=True, target=65),
    panel(*card()[1:], selected=True, quantity=2),
    panel(*card()[1:], "暂无理智药", selected=True),
    panel(*card()[1:], *card(x=875, expiry="1小时"), selected=True),
    combat.medicine(*card()), combat.mark(panel(*card()), "UseStone", 780, 212),
])
def test_wrong_batch_or_changed_preview_never_returns_a_confirmation(changed):
    s = session(changed)
    with pytest.raises(ActionBlocked):
        read(s, panel(*card()))
    assert s.actions == [("tap", 1080, 263)]


def test_change_between_deselection_and_selection_stops_before_second_tap():
    s = session(panel(*card(stock=5)))
    with pytest.raises(ActionBlocked):
        read(s, combat.medicine(*card()))
    assert s.actions == [("tap", 921, 222)]
