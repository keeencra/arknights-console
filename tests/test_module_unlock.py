"""Offline chapter authorizations, positive locks, and passive story navigation."""

from unittest.mock import Mock, call

import pytest
import test_battles as battle
import test_module_navigation as maps

from core.automation import module_navigation as nav
from core.automation.sanity_screen import CombatScreen
from core.automation.session import ActionBlocked
from core.services.module_conditions import index


def policy(**values):
    return maps.policy(
        **(
            {
                "module_unlock_kinds": ["intermezzi", "side"],
                "module_crystal_reserve": 1,
                "module_push": True,
                "module_push_story": True,
            }
            | values
        )
    )


def panel(title, stock="事相结晶3/3", *extra):
    return battle.frame((title, 785, 160), (stock, 1090, 60), ("解锁活动", 1115, 607), *extra)


def bill(title, price="消耗事相结晶×1", *extra):
    return battle.frame((title, 610, 215), (price, 610, 325), ("确认解锁", 809, 500), *extra)


def catalog(title, *pages):
    return maps.route(
        battle.frame(("曲谱", 300, 660)),
        battle.frame(("乐章收录", 1110, 95)),
        battle.frame("曲谱", (title, 610, 260)),
        *pages,
    )


def enter(route, unlock, stage="DM-3", **kw):
    return nav.enter(route, stage, index()["stages"][stage], policy(**kw), unlock=unlock)


class Restart(Exception):
    pass


@pytest.mark.parametrize("stage,combined", [("DM-3", False), ("BI-2", True)])
def test_one_crystal_confirm_then_return_for_uid_check(stage, combined):
    title = index()["stages"][stage]["title"]
    confirm = (
        battle.frame((f"是否消耗1个事相结晶解锁《{title}》？", 640, 285), ("确定", 809, 500))
        if combined
        else bill(title)
    )
    result = maps.title(title, ("事相结晶2/3", 1090, 60))
    route = catalog(title, panel(title), confirm, result)
    unlock = Mock()

    def begin(before, cost):
        assert route.s.actions[-1] == ("tap", 1115, 607)
        assert (before, cost) == (3, 1)

    def verified(after, page):
        assert route.s.actions[-1] == ("tap", 809, 500)
        assert after == 2 and page.frame is result
        raise Restart

    unlock.begin.side_effect = begin
    unlock.verified.side_effect = verified
    with pytest.raises(Restart):
        enter(route, unlock, stage, module_crystal_reserve=2)
    assert len(unlock.method_calls) == 2 and unlock.method_calls[0] == call.begin(3, 1)


def test_open_archive_uses_no_crystal():
    detail = battle.detail(stage="DM-3")
    route = catalog("生于黑夜", maps.title("生于黑夜"), battle.frame(("DM-3", 300, 360)), detail)
    unlock = Mock()
    assert enter(route, unlock).frame is detail
    assert not unlock.method_calls


@pytest.mark.parametrize(
    "label,extra,settings",
    [
        ("事相结晶3/3", [], {"module_unlock_kinds": ["side"]}),
        ("事相结晶1/3", [], {}),
        ("事相结晶0/3", [], {"module_crystal_reserve": 0}),
        ("事相结晶×1", [], {"module_crystal_reserve": 0}),
        ("事相结晶3/3", ["事相结晶2/3"], {}),
        ("事相碎片3/3", [], {}),
        ("事相结晶3/3", ["复刻"], {}),
        ("事相结晶3/3", [("进入活动", 1110, 585)], {}),
        ("事相结晶3/3", ["使用源石"], {}),
    ],
)
def test_missing_or_ambiguous_balance_never_opens_dialog(label, extra, settings):
    title = "生于黑夜"
    route = catalog(title, panel(title, label, *extra))
    grant = Mock()
    with pytest.raises(ActionBlocked):
        enter(route, grant, **settings)
    assert route.s.actions[-1] == ("tap", 610, 260)
    assert not grant.method_calls


@pytest.mark.parametrize(
    "confirm",
    [
        bill("孤星"),
        bill("生于黑夜", "消耗事相碎片×1"),
        bill("生于黑夜", "消耗事相结晶×2"),
        bill("生于黑夜", "消耗事相结晶×10"),
        bill("生于黑夜", "消耗事相结晶×1", "购买"),
        bill("生于黑夜", "消耗事相结晶×1", ("孤星", 540, 280)),
        bill("生于黑夜", "消耗事相结晶×1", ("确认", 840, 480)),
        bill("生于黑夜", "消耗事相结晶×1", "额外消耗1"),
        battle.frame(("确认解锁", 809, 500), ("事相结晶×1", 644, 333)),
    ],
)
def test_reject_wrong_title_cost_and_mixed_offer(confirm):
    title = "生于黑夜"
    route = catalog(title, panel(title), confirm)
    grant = Mock()
    with pytest.raises(ActionBlocked):
        enter(route, grant)
    assert route.s.actions[-1] == ("tap", 1115, 607)
    assert not grant.method_calls


def test_failed_claim_cannot_consume_crystal():
    title = "生于黑夜"
    route = catalog(title, panel(title), bill(title))
    grant = Mock()
    grant.begin.side_effect = ActionBlocked("额度已用尽")
    with pytest.raises(ActionBlocked, match="额度"):
        enter(route, grant)
    assert route.s.actions[-1] == ("tap", 1115, 607)
    grant.verified.assert_not_called()


@pytest.mark.parametrize(
    "after",
    [
        maps.title("生于黑夜", ("事相结晶3/3", 1090, 60)),
        maps.title("生于黑夜", ("事相结晶1/3", 1090, 60)),
        maps.title("生于黑夜"),
        maps.title("孤星", ("事相结晶2/3", 1090, 60)),
        panel("生于黑夜", "事相结晶2/3"),
    ],
)
def test_uncertain_receipt_remains_pending(after):
    title = "生于黑夜"
    route = catalog(title, panel(title), bill(title), after)
    grant = Mock()
    with pytest.raises(ActionBlocked):
        enter(route, grant)
    assert route.s.actions[-1] == ("tap", 809, 500)
    grant.begin.assert_called_once_with(3, 1)
    grant.verified.assert_not_called()


def test_locked_requires_positive_status_not_just_missing_map():
    route = maps.route(
        battle.frame("主题曲", ("DM-3", 1100, 580)),
        battle.frame(("DM-3", 335, 350), ("未解锁", 340, 390)),
    )
    with pytest.raises(nav.LockedStage) as caught:
        nav.enter(
            route, "DM-3", index()["stages"]["DM-3"], policy(module_nav_recent=True), locked=True
        )
    assert caught.value.stage == "DM-3"
    assert nav.stage_status(caught.value.page, "DM-3") == "locked"
    assert route.s.actions[-1] == ("tap", 1100, 580)


@pytest.mark.parametrize(
    "page",
    [
        battle.frame("未解锁"),
        battle.frame(("DM-2", 330, 420), ("未解锁", 355, 455)),
        battle.frame(("DM-2", 350, 370), ("DM-3", 430, 370), ("未解锁", 395, 395)),
        battle.frame(("DM-3", 430, 370), ("未解锁", 395, 395), ("已通关", 470, 390)),
        battle.frame("DM-3未解锁", "购买"),
        battle.frame("DM-3未解锁", "突袭模式"),
    ],
)
def test_unknown_or_challenge_is_not_a_push_signal(page):
    route = maps.route(battle.frame("主题曲", ("DM-3", 1100, 580)), page)
    with pytest.raises(ActionBlocked) as caught:
        nav.enter(
            route, "DM-3", index()["stages"]["DM-3"], policy(module_nav_recent=True), locked=True
        )
    assert not isinstance(caught.value, nav.LockedStage)


@pytest.mark.parametrize(
    "stage,kind,target", [("OF-ST1", "story", "OF-5"), ("TR-9", "tutorial", "1-7")]
)
def test_passive_step_returns_without_tapping_story_or_tutorial(monkeypatch, stage, kind, target):
    story = kind == "story"
    title = "火蓝之心" if story else "黑暗时代·下"
    step = {
        "id": "a003_st01" if story else "tr_09",
        "kind": "side" if story else "main",
        "episode": 1,
        "cost": 0,
        "title": title,
        "zone": "主舞台" if story else "第一章",
        "type": kind,
    }
    monkeypatch.setattr(
        nav, "index", lambda: {"paths": {target: [stage]}, "prerequisite_stages": {stage: step}}
    )
    node = battle.frame((stage, 430, 260), ("已通关", 432, 296))
    route = catalog(title, battle.frame((title, 785, 160), ("前往章节", 1110, 605)), node)
    page = nav.enter(route, stage, step, policy(), locked=True, prerequisite=target)
    assert page.frame is node and page.label({stage}, nav.MAP_REGION) == (430, 260)
    assert nav.stage_status(page, stage) == "cleared"
    assert route.s.actions[-1] == ("tap", 1110, 605)
    with pytest.raises(ActionBlocked):
        nav.enter(maps.route(), stage, step, policy(), prerequisite="1-9")


def test_story_scroll_uses_verified_order_of_different_kinds_of_nodes():
    node = battle.frame(("OF-ST3", 425, 375))
    title = "火蓝之心"
    route = catalog(title, maps.title(title), battle.frame(("OF-4", 643, 242)), node)
    story = index()["prerequisite_stages"]["OF-ST3"]
    result = nav.enter(route, "OF-ST3", story, policy(), prerequisite="OF-5", locked=True)
    assert result.frame is node
    assert route.s.swipe.call_args.args[1:] == (995, 370, 300, 370)


def test_mainline_locked_target_and_approved_prerequisite_use_recent(monkeypatch):
    target = {
        "id": "main_01-07",
        "kind": "main",
        "title": "黑暗时代·下",
        "zone": "第一章",
        "cost": 6,
        "type": "battle",
    }
    step = target | {"id": "main_01-01"}
    monkeypatch.setattr(
        nav,
        "index",
        lambda: {"paths": {"1-7": ["1-1"]}, "prerequisite_stages": {"1-1": step, "1-7": target}},
    )
    route = maps.route(
        battle.frame("主题曲", ("1-7", 1110, 534)), battle.frame(("1-7未解锁", 520, 360))
    )
    with pytest.raises(nav.LockedStage):
        nav.enter(route, "1-7", target, policy(), locked=True)
    route = maps.route(battle.frame("主题曲", ("1-1", 1110, 534)), battle.detail(stage="1-1"))
    assert isinstance(nav.enter(route, "1-1", step, policy(), prerequisite="1-7"), CombatScreen)
    with pytest.raises(ActionBlocked):
        nav.enter(maps.route(), "1-1", step, policy(module_push=False), prerequisite="1-7")
