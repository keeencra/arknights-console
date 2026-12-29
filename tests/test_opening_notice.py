"""Only explicit statements and the dates in their own notice section may pair."""

from datetime import date

import pytest

from core.automation.opening_notice import parse_windows

PUBLISHED = date(2026, 9, 25)
HEADER = "二、【资源收集】关卡限时全天开放"
DATES = "活动时间：09月29日 16:00 - 10月20日 03:59"
NOTE = "活动说明：活动期间内“资源收集”所有关卡将进行全天开放"
WINDOW = {"start": "2026-09-29T16:00", "end": "2026-10-20T04:00", "scope": "both"}


def test_only_the_resource_section_time_is_used():
    notice = f"""
    一、关卡活动
    活动时间：09月29日16:00—10月13日03:59
    {HEADER}

    {DATES}
    {NOTE}
    三、限定寻访
    活动时间：09月29日16:00—10月06日03:59
    """
    assert parse_windows(notice, PUBLISHED) == [WINDOW]


@pytest.mark.parametrize("statement", [
    "活动说明：活动时间内“物资筹备”以及“芯片搜索”内所有关卡将进行限时全天开放",
    "活动说明：活动期间内“物资筹备”以及“芯片搜索”的所有关卡将进行全天开放。",
    "活动说明：活动期间内，「芯片搜索」与「物资筹备」全部关卡限时全天开放。",
    "活动内容：资源收集全关卡开放",
    "活动时间内资源收集所有关卡将进行全天开放",
])
def test_older_two_category_names_and_newer_combined_name(statement):
    title = "五、「六周年庆典」，“资源收集”关卡限时全天开放"
    assert parse_windows(f"{title}\n{DATES}\n{statement}", PUBLISHED) == [WINDOW]


def test_scope_is_limited_to_declared_stages_and_exact_hour_excluded():
    text = """
    一、物资筹备所有关卡限时全天开放
    开放时间：２０２６年９月２９日１６：００ ～ ２０２６年１０月２０日０４：００
    二、芯片搜索全开放
    活动时间：09月30日 04:00至10月01日 23:59
    """
    assert parse_windows(text, PUBLISHED) == [
        WINDOW | {"scope": "supplies"},
        {"start": "2026-09-30T04:00", "end": "2026-10-02T00:00", "scope": "chips"},
    ]


def test_inline_fields_and_split_time_label():
    text = HEADER + "活动时间：\n9月29日16:00~10月20日03:59" + NOTE
    assert parse_windows(text, PUBLISHED) == [WINDOW]


def test_general_title_does_not_broaden_a_single_specific_scope():
    text = HEADER + "\n" + DATES + "\n活动说明：活动期间仅芯片搜索所有关卡全天开放"
    assert parse_windows(text, PUBLISHED) == [WINDOW | {"scope": "chips"}]


def test_excluded_stage_invalidates_an_otherwise_complete_claim():
    text = HEADER + "\n" + DATES + "\n" + NOTE + "\n注意：本次不包含粉碎防御。"
    assert parse_windows(text, PUBLISHED) == []


def test_adjustment_labels_must_unambiguously_replace_the_earlier_interval():
    heading = "一、「洪炉示岁」辞旧迎新，“物资筹备”“芯片搜索”限时全天开放"
    correction = "\n".join((
        heading,
        "原计划活动时间：09月26日04:00 - 10月02日03:59",
        "调整后" + DATES,
        NOTE,
    ))
    assert parse_windows(correction, PUBLISHED) == [WINDOW]
    assert parse_windows(correction.replace("调整后", ""), PUBLISHED) == []


@pytest.mark.parametrize(("published", "dates", "start", "end"), [
    (date(2026, 12, 25), "12月30日16:00—1月6日03:59", "2026-12-30T16:00", "2027-01-06T04:00"),
    (date(2027, 1, 2), "12月30日16:00至2027年01月06日04:00", "2026-12-30T16:00", "2027-01-06T04:00"),
    (date(2026, 12, 28), "1月1日04:00~1月7日04:00", "2027-01-01T04:00", "2027-01-07T04:00"),
    (date(2024, 2, 20), "2024年2月29日16:00-3月1日03:59", "2024-02-29T16:00", "2024-03-01T04:00"),
])
def test_year_is_derived_from_publication_not_system_time(published, dates, start, end):
    assert parse_windows("活动时间：" + dates + "\n" + NOTE, published) == [
        {"start": start, "end": end, "scope": "both"},
    ]


@pytest.mark.parametrize("dates", [
    "09月29日16:00-09月29日16:00",
    "09月29日16:00-09月28日16:00",
    "09月29日16:00-12月31日03:59",
    "09月31日16:00-10月05日04:00",
    "09月29日24:00-10月05日04:00",
    "09月29日16:00-10月05日04:60",
    "09月29日16:00-10月05日",
    "01月29日16:00-02月05日04:00",
    "2025年09月29日16:00-2025年10月05日04:00",
    "09月29日16:00起另行通知",
])
def test_reject_unresolved_or_unreasonable_dates(dates):
    assert parse_windows(f"{HEADER}\n活动时间：{dates}\n{NOTE}", PUBLISHED) == []


@pytest.mark.parametrize("text", [
    "", "资源收集", HEADER + "\n" + DATES,
    "一、限时商店\n" + DATES + "\n" + HEADER + "\n" + NOTE,
    HEADER + "\n" + NOTE + "\n三、签到\n" + DATES,
    HEADER + "\n" + DATES + "\n" + DATES + "\n" + NOTE,
    HEADER + "\n" + DATES + "\n原计划" + DATES + "\n" + NOTE,
    HEADER + "\n" + DATES + "\n活动说明：物资筹备部分关卡将全天开放",
    HEADER + "\n" + DATES + "\n活动说明：资源收集所有关卡将不再全天开放",
    HEADER + "\n" + DATES + "\n活动说明：物资筹备所有关卡幸运掉落",
    HEADER + "\n" + DATES + "\n" + NOTE + "\n注意：周五除外",
    "一、芯片搜索所有关卡全天开放\n" + DATES + "\n物资筹备所有关卡全天开放",
    "一、寻访\n" + DATES + "\n" + NOTE,
    "物资筹备所有关卡全天开放\n兑换时间：09月29日16:00至10月20日03:59",
    "资源收集所有关卡将进行全天开放\n原计划" + DATES,
])
def test_reject_partial_negative_contradictory_and_unrelated_notices(text):
    assert parse_windows(text, PUBLISHED) == []
