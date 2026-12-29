"""Resource calendars use synthetic times and no account, device or live scheduling."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import test_battles as battle
import test_sanity_daily as combat

from core.automation.sanity_daily import StageRoute
from core.automation.sanity_screen import (
    CombatScreen,
    StageClosed,
    check_resource_closure,
    verify_detail,
)
from core.automation.session import ActionBlocked
from core.automation.stage_calendar import family, status, summary

MONDAY = datetime.fromisoformat("2024-01-01T04:00:00+08:00")
NORMAL = SimpleNamespace(growth_open_from="", growth_open_until="")


@pytest.mark.parametrize(("prefix", "name", "last", "days"), [
    ("LS", "战术演习", 6, "1234567"),
    ("CE", "货物运送", 6, "2467"),
    ("CA", "空中威胁", 5, "2357"),
    ("AP", "粉碎防御", 5, "1467"),
    ("SK", "资源保障", 5, "1356"),
    ("PR-A", "固若金汤", 2, "1457"),
    ("PR-B", "摧枯拉朽", 2, "1256"),
    ("PR-C", "势不可挡", 2, "3467"),
    ("PR-D", "身先士卒", 2, "2367"),
])
def test_all_levels_and_each_game_day(prefix, name, last, days):
    for level in range(1, last + 1):
        code = f"{prefix}-{level}"
        assert family(code) == prefix
        for i in range(7):
            start = MONDAY + timedelta(days=i)
            now = start + timedelta(hours=23, minutes=59)
            due = start
            while str(due.isoweekday()) not in days:
                due += timedelta(days=1)
            assert status(NORMAL, code, now) == {
                "family": prefix, "name": name, "weekdays": list(map(int, days)),
                "open": due == start, "next_at": None if due == start else due.isoformat(),
                "override": False, "observed_closed": False,
            }
    assert family(f"{prefix}-0") is None and family(f"{prefix}-{last + 1}") is None


@pytest.mark.parametrize("code", [
    None, [], 1, "", "AP", "ce-1", "CE-01", " LS-4", "LS-4 ", "AP-2\n", "AP-５",
    "CA--1", "SK-5-1", "PR-A", "PR-A-01", "PR-E-1", "PR-A-2-EX", "1-7", "AB-4",
])
def test_unknown_stages_are_outside_weekly_policy(code):
    assert family(code) is None
    assert status(NORMAL, code, MONDAY) is None


def test_beijing_reset_not_local_midnight_or_utc_day():
    before = datetime(2024, 1, 1, 19, 59, 59, tzinfo=UTC)
    after = before + timedelta(seconds=1)
    assert status(NORMAL, "CE-6", before)["next_at"] == "2024-01-02T04:00:00+08:00"
    assert status(NORMAL, "CE-6", after)["open"]
    assert status(NORMAL, "AP-5", before)["open"]
    assert status(NORMAL, "AP-5", after)["next_at"] == "2024-01-04T04:00:00+08:00"
    assert status(NORMAL, "CE-6", datetime(2024, 1, 2, 4)) == status(NORMAL, "CE-6", after)


@pytest.mark.parametrize("stage", ["PR-A-2", "AP-5", "SK-5"])
def test_all_open_window_includes_start_and_excludes_end(stage):
    policy = SimpleNamespace(growth_open_from="2024-01-02T12:30", growth_open_until="2024-01-03T01:00")
    start = datetime.fromisoformat("2024-01-02T12:30:00+08:00")
    end = datetime.fromisoformat("2024-01-03T01:00:00+08:00")
    assert status(policy, stage, start - timedelta(seconds=1))["next_at"] == start.isoformat()
    for instant in (start, end - timedelta(microseconds=1)):
        row = status(policy, stage, instant.astimezone(UTC))
        assert row["open"] and row["override"] and row["next_at"] is None
    row = status(policy, stage, end)
    assert not row["open"] and not row["override"]
    assert datetime.fromisoformat(row["next_at"]) > end


def test_earliest_opening_respects_closure_until_next_game_day():
    policy = SimpleNamespace(growth_open_from="2024-01-01T12:00", growth_open_until="2024-01-03T11:00")
    # AP is normally open on Monday, then Thursday. A Monday closure blocks
    # every AP stage, even when a special period begins later that same day.
    for now in (MONDAY, MONDAY + timedelta(hours=9)):
        row = status(policy, "AP-5", now, {"AP"})
        assert not row["open"] and row["observed_closed"]
        assert row["next_at"] == "2024-01-02T04:00:00+08:00"
        assert row["override"] == (now != MONDAY)
    policy.growth_open_until = "2024-01-02T04:00"
    assert status(policy, "AP-1", MONDAY, {"AP"})["next_at"] == "2024-01-04T04:00:00+08:00"
    policy.growth_open_from = "2024-01-02T10:00"
    policy.growth_open_until = "2024-01-05T04:00"
    assert status(policy, "AP-1", MONDAY, {"AP"})["next_at"] == "2024-01-02T10:00:00+08:00"
    assert status(policy, "CE-1", MONDAY)["next_at"] == "2024-01-02T04:00:00+08:00"
    assert status(policy, "LS-6", MONDAY, {"LS"})["next_at"] == "2024-01-02T04:00:00+08:00"


def test_summary_groups_visible_candidates_preserving_preference():
    stages = ["PR-B-2", "1-7", "CE-6", "PR-B-1", "CE-6", "AP-5", "CE-1", "AB-3"]
    rows = summary(NORMAL, iter(stages), MONDAY, {"PR-B"})
    assert [r["family"] for r in rows] == ["PR-B", "CE", "AP"]
    assert [r["stages"] for r in rows] == [["PR-B-2", "PR-B-1"], ["CE-6", "CE-1"], ["AP-5"]]
    assert [r["open"] for r in rows] == [False, False, True]
    assert [r["observed_closed"] for r in rows] == [True, False, False]
    assert summary(NORMAL, ["1-7", "S2-12"], MONDAY) == []


@pytest.mark.parametrize(("stage", "notice"), [
    ("CE-6", "关卡未开放"), ("AP-5", "已关闭"),
    ("PR-C-2", "开放时间已过"), ("CA-5", "未开放"),
])
def test_explicit_closure_reaches_caller_without_starting_proxy(stage, notice):
    s = battle.Session(combat.recent(90, stage), combat.detail(90, notice, stage=stage))
    with pytest.raises(StageClosed) as caught:
        StageRoute(s, {}).enter(stage)
    assert caught.value.stage == stage
    assert len(s.actions) == 2 and not s.claims


@pytest.mark.parametrize("frame", [
    combat.detail(90, "未解锁", stage="CE-6"),
    combat.detail(90, "未开放", "尚未解锁", stage="CE-6"),
    combat.detail(90, "未开放", "已开放", stage="CE-6"),
    combat.detail(90, "已关闭", "AP-5", stage="CE-6"),
    combat.detail(90, "已关闭", "粉碎防御", stage="CE-6"),
    combat.detail(90, ("未开放", 1150, 597), stage="CE-6"),
    combat.detail(90, "未开放", stage="CE-5"),
    combat.detail(90, "CE-5已关闭", stage="CE-6"),
    combat.detail(90, "代理指挥未开放", stage="CE-6"),
    combat.detail(90, "已关闭", "连续代理×2", stage="CE-6"),
    battle.frame("未开放"),
])
def test_ambiguous_or_locked_detail_is_not_a_retriable_closure(frame):
    with pytest.raises(ActionBlocked) as caught:
        verify_detail(CombatScreen(frame, {}), "CE-6")
    assert not isinstance(caught.value, StageClosed)


def test_closure_needs_a_real_resource_stage_number():
    page = CombatScreen(combat.detail(80, "未开放", stage="CE-7"), {})
    with pytest.raises(ActionBlocked) as caught:
        verify_detail(page, "CE-7")
    assert not isinstance(caught.value, StageClosed)
    check_resource_closure(CombatScreen(battle.frame("未开放"), {}), "1-7")


@pytest.mark.parametrize(("target", "rows"), [
    ("PR-B-1", [("摧枯拉朽:今日未开放", 455, 248)]),
    ("AP-5", [("粉碎防御", 480, 220), ("已关闭", 485, 270)]),
    ("CE-6", [("CE-6", 980, 145), ("开放时间已过", 1110, 145)]),
])
def test_closure_on_a_card_without_a_start_button(target, rows):
    with pytest.raises(StageClosed) as caught:
        check_resource_closure(CombatScreen(battle.frame(*rows), {}), target)
    assert caught.value.stage == target


def test_closed_chip_card_stops_navigation_before_opening_it():
    terminal = combat.mark(combat.terminal(90), "StageResource", 447, 621)
    s = battle.Session(
        terminal, battle.frame(("芯片搜索", 920, 420)),
        battle.frame(("固若金汤", 505, 226), ("未开放", 510, 280)),
    )
    route = StageRoute(s, {"StageResource": combat.SAMPLES["StageResource"].convert("L")})
    with pytest.raises(StageClosed) as caught:
        route.enter("PR-A-1")
    assert caught.value.stage == "PR-A-1"
    assert len(s.actions) == 3 and not s.claims


def test_neighbouring_card_does_not_close_an_open_target():
    page = CombatScreen(battle.frame(
        ("货物运送", 485, 220), ("粉碎防御", 885, 220), ("已关闭", 885, 278),
    ), {})
    check_resource_closure(page, "CE-6")
    with pytest.raises(StageClosed):
        check_resource_closure(page, "AP-5")


@pytest.mark.parametrize("rows", [
    [("货物运送", 485, 220), ("粉碎防御", 535, 220), ("已关闭", 510, 278)],
    [("货物运送", 485, 220), ("未开放", 1120, 350)],
    [("CE-6", 485, 220), ("关卡未解锁", 485, 278)],
])
def test_unbound_card_status_is_not_a_retriable_closure(rows):
    with pytest.raises(ActionBlocked) as caught:
        check_resource_closure(CombatScreen(battle.frame(*rows), {}), "CE-6")
    assert not isinstance(caught.value, StageClosed)
