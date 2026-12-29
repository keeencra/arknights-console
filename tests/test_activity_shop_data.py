"""Synthetic announcement and wiki pairs. No network or player data."""

from datetime import date

import pytest

from core.services.activity_shop_data import parse_notice, parse_shop

PUBLISHED = date(2026, 11, 27)
TITLE = "[活动预告] SideStory「风间驿站」限时活动即将开启"
NOTICE = """一、全新SideStory「风间驿站」，活动关卡开启
活动时间：12月02日 12:00 - 12月23日 03:59
活动关卡将进行分段式开启：
◆「投递」开启时间：12月02日 12:00 - 12月16日 03:59
◆「回信」开启时间：12月09日 16:00 - 12月16日 03:59
【邮局委托】
开放时间：12月02日 12:00 - 12月16日 03:59
【驿站柜台】
开放时间：12月02日 12:00 - 12月23日 03:59
兑换说明：活动期间，玩家可通过活动关卡作战及【邮局委托】获取「小邮票」，消耗「小邮票」来交易【驿站柜台】中物品
二、限时寻访
活动时间：12月02日 12:00 - 12月15日 03:59
"""
WIKI = """{{活动信息
|类型=支线故事
|名称=SideStory「风间驿站」
|名称缩短=风间驿站
|活动开始时间=2026-12-02 12:00
|活动结束时间=2026-12-16 03:59
|兑换结束时间=2026-12-23 03:59
|官网链接=0023
}}
==邮局委托==
{{道具图标|模组数据块|2|50px}}
==驿站柜台==
* 兑换说明
{{#invoke:EventShopList|list
|token_alias=带框_小邮票
|data=
X;;普通商品
1;;{{道具图标|数据增补条||30px}} 数据增补条;;15;;5;;紫
0;;{{道具图标|中级作战记录||30px}} 中级作战记录<small>'''×2'''</small>;;20;;3;;
1;;{{道具图标|代币||30px}} '''阶段商品1：'''代币;;1;;10;;金
0;;{{家具|信箱|px=30}} 信箱;;1;;12;;灰
X;;无限库存区
0;;{{道具图标|龙门币||30px}} 龙门币<small>'''×20'''</small>;;∞;;1;;
}}
==其他==
1;;{{道具图标|数据增补仪||30px}} 数据增补仪;;20;;2;;金
"""
ITEMS = [
    {"name": "数据增补条", "pack": 1, "stock": 15, "price": 5},
    {"name": "中级作战记录", "pack": 2, "stock": 20, "price": 3},
]


def primary():
    return parse_notice(NOTICE, TITLE, PUBLISHED, "0023")


def test_normal_shop_and_stage_end_are_distinct():
    info = primary()
    assert info == {
        "id": "0023", "name": "风间驿站", "wiki": "风间驿站", "rerun": False,
        "start": "2026-12-02T12:00:00+08:00", "end": "2026-12-16T04:00:00+08:00",
        "shop_end": "2026-12-23T04:00:00+08:00", "shop": "驿站柜台", "currency": "小邮票",
    }
    assert parse_shop(WIKI, info) == ITEMS


@pytest.mark.parametrize("name,slug", [("风间驿站", "风间驿站2027"), ("驿站7", "驿站7_2027")])
def test_rerun_year_and_currency_must_match_the_specific_edition(name, slug):
    title = f"[活动预告]SideStory「{name}」复刻即将开启"
    text = f"""一、SideStory「{name}」限时复刻开启
活动时间：12月22日 04:00 - 2028年01月05日 03:59
活动关卡开启时间：
◆「投递」&「回信」：12月22日 04:00 - 01月01日 03:59
【驿站柜台】
开放时间：12月22日 04:00 - 01月05日 03:59
兑换说明：活动期间，玩家可通过活动收集「小邮票」，消耗「小邮票」兑换驿站柜台内物品"""
    info = parse_notice(text, title, date(2027, 12, 18), "0042")
    assert info["rerun"] and info["wiki"] == slug and info["name"] == name
    assert info["end"] == "2028-01-01T04:00:00+08:00"
    assert info["shop_end"] == "2028-01-05T04:00:00+08:00"
    with pytest.raises(ValueError):
        parse_shop(WIKI, info)
    edition = (WIKI.replace("风间驿站", name).replace("」\n", "」复刻\n")
               .replace(f"名称缩短={name}", f"名称缩短={name}·复刻")
               .replace("2026-12-02 12:00", "2027-12-22 04:00")
               .replace("2026-12-16", "2028-01-01").replace("2026-12-23", "2028-01-05")
               .replace("0023", "0042"))
    assert parse_shop(edition, info) == ITEMS


@pytest.mark.parametrize("old,new", [
    ("全新SideStory", "故事集"), ("风间驿站", "风间驿站复刻"), ("12月16日", "12月32日"),
    ("12月09日", "12月01日"), ("回信", "回信」未开放"), ("12月16日", "12月23日"),
    ("12月16日 03:59\n◆", "12月15日 03:59\n◆"), ("【驿站柜台】\n", "【隔壁商店】\n"),
    ("【驿站柜台】中", "【其他】中"), ("消耗「小邮票」", "消耗「大邮票」"),
    ("【驿站柜台】\n开放时间", "二、【驿站柜台】\n开放时间"),
    ("开放时间：12月02日", "开放时间：12月03日"), ("【邮局委托】\n", "活动时间调整\n"),
    ("兑换说明：", "兑换说明：其他\n兑换说明："),
])
def test_no_cross_section_or_ambiguous_periods(old, new):
    assert old in NOTICE
    assert parse_notice(NOTICE.replace(old, new), TITLE, PUBLISHED, "0023") is None


def test_unverified_title_date_or_source():
    assert parse_notice(NOTICE, TITLE.replace("限时活动", "复刻"), PUBLISHED, "0023") is None
    assert parse_notice(NOTICE, TITLE, date(2026, 8, 1), "0023") is None
    assert parse_notice(NOTICE, TITLE, PUBLISHED, "0023?a=b") is None


@pytest.mark.parametrize("old,new", [
    ("官网链接=0023", "官网链接=23"), ("官网链接=0023", "官网链接=0023\n|官网链接=0024"),
    ("风间驿站」", "风间驿站」复刻"), ("名称缩短=风间驿站", "名称缩短=另一活动"),
    ("12-02 12:00", "12-02 16:00"), ("12-16 03:59", "12-15 03:59"),
    ("12-23 03:59", "12-22 03:59"), ("==驿站柜台==", "==其他=="),
    ("带框_小邮票", "带框_大邮票"), ("|data=", "|token_alias=带框_其他\n|data="),
    ("EventShopList", "UnknownList"), ("==其他==", "{{#invoke:EventShopList|list"),
])
def test_reject_wrong_edition_or_other_shop(old, new):
    assert old in WIKI
    with pytest.raises(ValueError):
        parse_shop(WIKI.replace(old, new), primary())


def test_page_slug_is_bound_to_the_edition():
    with pytest.raises(ValueError):
        parse_shop(WIKI, primary() | {"wiki": "风间驿站2026"})


@pytest.mark.parametrize("old,new", [
    (";;15;;5", ";;∞;;5"), (";;15;;5", ";;0;;5"), (";;15;;5", ";;15;;0"),
    (";;15;;5", ";;15;;5.1"), (" 数据增补条;;", " 数据增补仪;;"),
    (" 数据增补条;;", " 数据增补条×?;;"),
    ("X;;普通商品", "1;;{{道具图标|数据增补条||30px}} 数据增补条;;10;;8;;紫"),
])
def test_ambiguous_or_unbounded_offer_is_not_a_purchase_candidate(old, new):
    assert old in WIKI
    assert parse_shop(WIKI.replace(old, new), primary()) == ITEMS[1:]
