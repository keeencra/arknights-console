"""Match an official CN SideStory announcement to one PRTS EventShopList."""

import re
from datetime import date, datetime, timedelta

from core.planners.monthly_card import BEIJING_TZ

_NAME = r"[\u3400-\u9fffA-Za-z0-9·“”、，！？\-]{1,40}"
_TITLE = re.compile(
    rf"\[活动预告\](?:辞旧迎新，)?SideStory「({_NAME})」(限时活动|复刻)?即将开启"
)
_SECTION = re.compile(r"[一二三四五六七八九十百]{1,4}、")
_STAGE = re.compile(r"◆「[^「」]{1,64}」(?:&「[^「」]{1,64}」){0,5}(?:开启时间)?:(.+)")
_BILL = re.compile(
    rf"兑换说明:活动期间，玩家可通过[^「」]{{1,96}}(?:获取|收集)「({_NAME})」，"
    r"消耗「\1」来?(?:交易|兑换)(.+?)(?:中|内)物品。?"
)
_STAMP = r"(?:([0-9]{4})年)?([0-9]{1,2})月([0-9]{1,2})日([0-9]{1,2}):([0-9]{2})"
_PERIOD = re.compile(rf"{_STAMP}(?:[-~—–至]|——){_STAMP}")


def _exclusive(end):
    return end + timedelta(minutes=1) if end.minute == 59 else end


def _period(text, published):
    match = _PERIOD.fullmatch(text)
    if match:
        sy, sm, sd, sh, si, ey, em, ed, eh, ei = match.groups()
        for year in ([int(sy)] if sy else [published.year, published.year + 1]):
            try:
                start = datetime(year, int(sm), int(sd), int(sh), int(si), tzinfo=BEIJING_TZ)
                last = int(ey) if ey else year + (int(em) < int(sm))
                end = datetime(last, int(em), int(ed), int(eh), int(ei), tzinfo=BEIJING_TZ)
            except ValueError:
                continue
            if (0 <= (start.date() - published).days <= 62 and start < end
                    and _exclusive(end) - start <= timedelta(days=31)):
                return start, _exclusive(end)
    raise ValueError("活动时间无效")


def _detail(rows, published):
    # Shop and stage periods have separate meanings. Other features in the same
    # section may have their own 开放时间, so bind the shop to its exchange bill.
    event, = [r for r in rows if r.startswith("活动时间:")]
    start, shop_end = _period(event.removeprefix("活动时间:"), published)
    marker, = [i for i, r in enumerate(rows) if r in ("活动关卡将进行分段式开启:", "活动关卡开启时间:")]
    bill, = [i for i, r in enumerate(rows) if r.startswith("兑换说明:")]
    if bill <= marker + 3:
        raise ValueError("未确认关卡和商店")
    stages = []
    for row in rows[marker + 1:bill - 2]:
        if stage := _STAGE.fullmatch(row):
            stages.append(_period(stage[1], published))
        elif not stages or row.startswith("◆「"):
            raise ValueError("关卡时间不完整")
    if (not stages or stages[0][0] != start or stages[0][1] >= shop_end
            or any(s < start or e != stages[0][1] for s, e in stages)):
        raise ValueError("关卡开放日期不一致")
    heading = re.fullmatch(rf"【({_NAME})】", rows[bill - 2])
    opening = rows[bill - 1]
    exchange = _BILL.fullmatch(rows[bill])
    if (not heading or not opening.startswith("开放时间:")
            or _period(opening.removeprefix("开放时间:"), published) != (start, shop_end)
            or not exchange or exchange[2] not in (heading[0], heading[1])):
        raise ValueError("商店或兑换说明不符")
    return start, stages[0][1], shop_end, heading[1], exchange[1]


def _wiki(name, rerun, year):
    if not rerun:
        return name
    # PRTS separates a trailing digit from the rerun year with a space.
    return name + ("_" if name[-1].isdigit() else "") + str(year)


def parse_notice(text: str, title: str, published: date, cid: str) -> dict | None:
    """Return half-open Beijing intervals only when all parts of the notice agree."""
    if (not isinstance(text, str) or not isinstance(title, str) or type(published) is not date
            or not isinstance(cid, str) or not re.fullmatch(r"[0-9]{1,12}", cid)):
        return None
    match = _TITLE.fullmatch("".join(title.split()))
    if not match:
        return None
    name, kind = match.groups()
    rerun = kind == "复刻"
    rows = ["".join(r.split()).replace("：", ":") for r in text.splitlines() if r.strip()]
    heading = (f"一、SideStory「{name}」限时复刻开启" if rerun
               else f"一、全新SideStory「{name}」，活动关卡开启")
    if not rows or rows[0] != heading:
        return None
    boundary = next((i for i, r in enumerate(rows[1:], 1) if _SECTION.match(r)), len(rows))
    first = rows[:boundary]
    if any(re.search("取消|暂停开放|延期|提前结束|时间调整|时间变更|更正", r) for r in first):
        return None
    try:
        start, end, shop_end, shop, currency = _detail(first, published)
    except (ValueError, OverflowError):
        return None
    return {
        "id": cid, "name": name, "rerun": rerun, "start": start.isoformat(),
        "end": end.isoformat(), "shop_end": shop_end.isoformat(), "shop": shop,
        "currency": currency, "wiki": _wiki(name, rerun, start.year),
    }


def _check_identity(lines, notice):
    header, = [i for i, line in enumerate(lines) if line == "{{活动信息"]
    fields = {}
    for line in lines[header + 1:lines.index("}}", header + 1)]:
        key, sep, value = line.removeprefix("|").partition("=")
        if sep and line.startswith("|"):
            key = key.strip()
            if key in fields:
                raise ValueError("活动信息字段重复")
            fields[key] = value.strip()
    name, rerun = notice["name"], notice["rerun"]
    short = name + ("·复刻" if rerun else "")
    if (type(rerun) is not bool or fields.get("类型", "支线故事") != "支线故事"
            or fields.get("名称") != f"SideStory「{name}」" + ("复刻" if rerun else "")
            or fields.get("名称缩短", short) != short or fields.get("官网链接") != notice["id"]):
        raise ValueError("PRTS 活动名、复刻标记或公告编号不符")
    for key, field in (("start", "活动开始时间"), ("end", "活动结束时间"), ("shop_end", "兑换结束时间")):
        stamp = datetime.strptime(fields.get(field, ""), "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING_TZ)
        if (stamp if key == "start" else _exclusive(stamp)).isoformat() != notice[key]:
            raise ValueError("PRTS 活动时间与公告不符")
        if key == "start" and notice["wiki"] != _wiki(name, rerun, stamp.year):
            raise ValueError("PRTS 活动页面与公告不符")


_PACK = re.compile(
    r"\{\{道具图标\|([\u3400-\u9fffA-Za-z0-9·\-]{1,40})\|\|[0-9]{1,3}px\}\}\s*\1"
    r"(?:<small>'''×([1-9][0-9]{0,3})'''</small>|×([1-9][0-9]{0,3}))?"
)


def _offers(rows):
    offers, duplicates = {}, set()
    unlimited = False
    for row in rows:
        parts = [p.strip() for p in row.split(";;")]
        if parts[0] == "X":
            unlimited = "无限" in row
            continue
        if (unlimited or not 4 <= len(parts) <= 6 or parts[0] not in ("0", "1")
                or not re.fullmatch(r"[1-9][0-9]{0,3}", parts[2])
                or not re.fullmatch(r"[1-9][0-9]{0,4}", parts[3]) or int(parts[3]) > 50000):
            continue
        item = _PACK.fullmatch(parts[1])
        if not item:
            continue
        name = item[1]
        if name in offers:
            duplicates.add(name)
        offers[name] = {
            "name": name, "price": int(parts[3]), "pack": int(item[2] or item[3] or 1),
            "stock": int(parts[2]),
        }
    return [offer for name, offer in offers.items() if name not in duplicates]


def parse_shop(raw: str, notice: dict) -> list[dict]:
    """Read the one matching shop. Stock is its published cap, never a live balance."""
    required = {"id", "name", "rerun", "start", "end", "shop_end", "shop", "currency", "wiki"}
    if not isinstance(raw, str) or not isinstance(notice, dict):
        raise TypeError("活动来源格式无效")
    if not required <= notice.keys():
        raise ValueError("缺少活动来源")
    lines = [r.strip() for r in raw.splitlines() if r.strip()]
    _check_identity(lines, notice)
    index, = [i for i, r in enumerate(lines) if r.startswith("{{#invoke:EventShopList")]
    label = next((r for r in reversed(lines[:index]) if r.startswith("==")), None)
    if (label != f"=={notice['shop']}==" or lines[index] != "{{#invoke:EventShopList|list"
            or lines[index + 1:index + 3] != [f"|token_alias=带框_{notice['currency']}", "|data="]):
        raise ValueError("PRTS 商店或活动币不符")
    section = lines[index + 3:lines.index("}}", index + 3)]
    if any(r.startswith(("|", "==")) for r in section):
        raise ValueError("PRTS 商店表不完整")
    return _offers(section)
