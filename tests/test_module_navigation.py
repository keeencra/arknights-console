"""Synthetic archive/episode navigation without a live client or a device."""

from unittest.mock import Mock

import pytest
import test_battles as battle
import test_rewards as rewards

from core.automation import module_navigation as nav
from core.automation.sanity_daily import StageRoute
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.services.module_conditions import index


def policy(**changes):
    return DailyPolicy(
        **(
            {
                "module_stage_kinds": ["side", "intermezzi", "special"],
                "module_allow_ex": True,
                "module_allow_zero_cost": True,
            }
            | changes
        )
    )


def route(*frames, templates=None):
    session = battle.Session(*frames)
    session.step = "module_training"
    session.swipe = Mock()
    return StageRoute(session, templates or {})


def enter(r, stage, **changes):
    return nav.enter(r, stage, index()["stages"][stage], policy(**changes))


def title(name, *extra):
    return battle.frame((name, 785, 160), ("进入活动", 1115, 607), *extra)


def test_archive_with_different_default_section_and_two_bounded_swipes():
    # Ignore the homepage banner and a recent map when that shortcut is disabled.
    info = index()["stages"]["DM-EX-1"]
    terminal = battle.frame(("曲谱", 305, 645), ("生于黑夜", 745, 120), ("DM-EX-1", 1150, 515))
    first = battle.frame("默认进度", "其他章节")
    section = battle.frame(("DM-EX-5", 370, 310))
    detail = battle.detail(("突袭模式", 90, 660), stage="DM-EX-1")
    r = route(
        terminal,
        battle.frame(("乐章收录", 1120, 68)),
        first,
        battle.frame("默认进度", ("生于黑夜", 760, 360)),
        title("生于黑夜"),
        battle.frame(("DM-1", 430, 315), (info["zone"], 1100, 665)),
        section,
        battle.frame(("DM-EX-1", 310, 560)),
        detail,
    )
    assert enter(r, "DM-EX-1", module_nav_swipes=2).frame is detail
    assert [call.args[0] for call in r.s.swipe.call_args_list] == [first, section]
    assert r.s.actions[1:] == [
        ("tap", 305, 645),
        ("tap", 1120, 68),
        ("tap", 760, 360),
        ("tap", 1115, 607),
        ("tap", 1100, 665),
        ("tap", 310, 560),
    ]
    assert not r.s.claims


@pytest.mark.parametrize("stage, tab", [("OF-5", "别传"), ("GT-HX-3", "别传"), ("DM-3", "插曲")])
def test_legacy_permanent_tab_accepts_only_full_title_and_exact_code(stage, tab):
    name = index()["stages"][stage]["title"]
    detail = battle.detail(("突袭模式", 95, 655), stage=stage)
    r = route(
        battle.frame(("主题曲", 295, 650), (tab, 512, 655)),
        battle.frame(tab, (name + "后日谈", 230, 120), (name, 230, 330)),
        title(name),
        battle.frame((stage + "0", 350, 290), (stage, 666, 330)),
        detail,
    )
    assert enter(r, stage).frame is detail
    assert r.s.actions[1:3] == [("tap", 512, 655), ("tap", 230, 330)]
    assert r.s.actions[-1] == ("tap", 666, 330)


def test_r8_uses_chapter_eight_template_and_stays_on_the_r8_branch():
    sample = rewards.pattern(709, (54, 35), True)
    chapter = battle.frame("曲谱")
    chapter.image.paste(sample, (620, 230))
    r = route(
        battle.frame(("主题曲", 298, 650)),
        chapter,
        battle.frame("怒号光明", ("前往章节", 1120, 620)),
        battle.frame(("M8-2", 310, 480), ("R8-2", 645, 265)),
        battle.detail(stage="R8-2"),
        templates={"08@EnterEpisodeNew": sample.convert("L")},
    )
    enter(r, "R8-2")
    assert r.s.actions[2] == ("tap", 647, 247)
    assert r.s.actions[-1] == ("tap", 645, 265)


@pytest.mark.parametrize(
    "stage,changes",
    [
        ("DM-3", {"module_stage_kinds": ["side"]}),
        ("OF-5", {"module_allow_zero_cost": False}),
        ("GT-HX-3", {"module_allow_ex": False}),
        ("DM-EX-1", {"module_allow_ex": False}),
        ("R8-2", {"module_stage_kinds": []}),
        ("R8-8", {"sanity_cost_limit": 1}),
    ],
)
def test_recent_shortcut_cannot_override_map_authorization(stage, changes):
    r = route()
    with pytest.raises(ActionBlocked):
        enter(r, stage, module_nav_recent=True, **changes)
    assert not r.s.actions


def test_wrong_map_metadata_stops_before_terminal():
    r = route()
    info = index()["stages"]["DM-3"] | {"title": "其他活动"}
    with pytest.raises(ActionBlocked):
        nav.enter(r, "DM-3", info, policy())
    assert not r.s.actions


@pytest.mark.parametrize("bad", ["复刻", "购买", "使用事相结晶", ("DM-5", 1075, 580)])
def test_recent_entry_must_not_be_a_live_event_or_an_ambiguous_button(bad):
    r = route(battle.frame("常态事务", ("DM-3", 1100, 515), bad))
    with pytest.raises(ActionBlocked):
        enter(r, "DM-3", module_nav_recent=True)
    assert len(r.s.actions) == 1


def test_recent_can_skip_catalog_but_must_still_verify_the_detail():
    detail = battle.detail(stage="DM-3")
    r = route(battle.frame("常态事务", ("DM-3", 1100, 515)), detail)
    assert enter(r, "DM-3", module_nav_recent=True).frame is detail
    assert r.s.actions[-1] == ("tap", 1100, 515)
    assert not r.s.claims


@pytest.mark.parametrize(
    "bad", ["复刻", "活动商店", "活动已结束", "购买", "消耗事相结晶", "未解锁"]
)
def test_never_enter_a_live_event_or_unlock_an_archive(bad):
    r = route(
        battle.frame(("插曲", 375, 625)),
        battle.frame("插曲", ("生于黑夜", 140, 170)),
        title("生于黑夜", bad),
    )
    with pytest.raises(ActionBlocked):
        enter(r, "DM-3")
    assert r.s.actions[-1] == ("tap", 140, 170)


@pytest.mark.parametrize(
    "page",
    [
        battle.frame(("DM-3", 500, 235), ("DM-3", 545, 385)),
        battle.frame(("DM-EX-3", 500, 235)),
        battle.frame(("TW-1", 730, 340), ("DM-3", 500, 235)),
        battle.detail(stage="DM-4"),
        battle.detail(("普通模式", 96, 662), stage="DM-3"),
        battle.detail("连续代理3次", stage="DM-3"),
    ],
)
def test_recent_shortcut_requires_unambiguous_normal_map_or_detail(page):
    r = route(battle.frame("常态事务", ("DM-3", 1100, 551)), page)
    with pytest.raises(ActionBlocked):
        enter(r, "DM-3", module_nav_recent=True)
    assert r.s.actions[-1] == ("tap", 1100, 551)
    r.s.swipe.assert_not_called()


def test_map_swipe_budget_is_shared_with_catalog():
    r = route(
        battle.frame(("插曲", 375, 625)),
        battle.frame("插曲", "其他章节"),
        battle.frame("插曲", ("生于黑夜", 193, 470)),
        title("生于黑夜"),
        battle.frame(("DM-1", 320, 315)),
    )
    with pytest.raises(ActionBlocked, match="滑动上限"):
        enter(r, "DM-3", module_nav_swipes=1)
    r.s.swipe.assert_called_once()
