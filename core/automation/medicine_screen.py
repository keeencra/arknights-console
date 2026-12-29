"""Read and, when necessary, reselect a single bottle. Never confirm it here."""

import re
from dataclasses import dataclass

from core.automation.sanity_screen import CombatScreen, expiry_minutes
from core.automation.session import ActionBlocked
from core.automation.shop_screen import require

EMPTY = {
    "暂无理智药", "暂无可用理智药", "暂无可用的理智药", "没有理智药", "没有可用的理智药", "理智药不足",
    "暂无可用药剂", "暂无可用道具", "暂无可用的理智回复道具", "暂无理智恢复道具",
}
EXPIRY_ROW = (690, 327, 1260, 412)
STOCK = re.compile(r"(?:库存|持有)?[×X*]?([0-9]{1,4})")
GAIN = re.compile(r"(?:恢复(?:理智)?\+?|理智\+|\+)([1-9][0-9]{0,2})(?:点?理智)?")


@dataclass(frozen=True)
class Batch:
    x: float
    minutes: int
    stock: int
    gain: int


def _panel(page):
    require(
        not any(word in page.text for word in ("源石", "购买", "支付", "过期失效", "不足以恢复"))
        and page.match("UseStone", region=(0, 0, 1280, 720))[0] < 0.70,
        "出现源石或其他支付选项，禁止用药。",
    )
    page.control("UseMedicine", threshold=0.86)
    page.point(page.regions["UseStone"])
    page.point(page.regions["MedicineReduceIcon"])
    score, box = page.match("MedicineReduceIcon")
    require(score < 0.70 or score >= 0.89, "用药页预选标记不明确。")
    empty = any(word in EMPTY for word, _, _ in page.words)
    require(not empty or score < 0.70, "空药提示与预选状态冲突。")
    return (box if score >= 0.89 else None), empty


def _alternative(page, x, y, minutes):
    # Require the actual positive restoration label inside this card. A number
    # by itself could be a stock or selected quantity and is never a tap target.
    gains = [(int(m[1]), page.xy(a, b))
             for word, a, b in page.inside((x - 42, y - 124, x + 42, y - 68))
             if (m := GAIN.fullmatch(word))]
    stocks = [int(m[1]) for word, _, _ in page.inside((x - 31, y - 62, x + 31, y - 24))
              if (m := STOCK.fullmatch(word))]
    if len(gains) != 1 or len(stocks) != 1 or not stocks[0]:
        return None
    gain, point = gains[0]
    return Batch(x, minutes, stocks[0], gain), point


def observe_medicines(page, before=None, capacity=None):
    """Read visible batches without changing the selection or authorizing use."""
    try:
        box, empty = _panel(page)
        if empty:
            return []
        cap = int(page.single((435, 325, 595, 390), r"/?([1-9][0-9]{0,2})", "用药页理智上限")[1])
        if (capacity is not None and (type(capacity) is not int or cap != capacity)
                or before is not None and (type(before) is not int or not 0 <= before <= 999)):
            return []
        selected = None
        if box:
            page.point(box)
            if before is not None:
                selected = page.medicine(before, cap, 14_400_000 // 60)
        cards = page.inside(EXPIRY_ROW)
        batches = []
        for text, x, y in cards:
            upper = expiry_minutes(text)
            if not upper or sum(abs(x - other) < 85 for _, other, _ in cards) != 1:
                continue
            if box and box[0] - 55 <= x < box[0] + 10 and box[1] + 132 <= y < box[1] + 157:
                if not selected or selected[1]["minutes_left"] != upper:
                    continue
                count, gain = selected[1]["stock"], selected[1]["gain"]
                labels = [int(m[1]) for word, _, _ in page.inside((x - 42, y - 124, x + 42, y - 68))
                          if (m := GAIN.fullmatch(word))]
                if labels and labels != [gain]:
                    continue
            else:
                other = _alternative(page, x, y, upper)
                if not other or other[0].gain > cap:
                    continue
                count, gain = other[0].stock, other[0].gain
            # The countdown is truncated. "1天" can expire in 24h but may
            # remain ineligible for a 24h policy until almost 24h from now.
            unit = 1440 if "天" in text else 60 if "小时" in text else 1
            batches.append({"gain": gain, "count": count, "minutes_left": upper, "valid_for": upper - unit})
        return batches
    except (ActionBlocked, KeyError):
        return []


def _read(page, box, before, capacity, cutoff, gap):
    """Compare candidates on a single screen and keep the selected card on ties."""
    options = []
    unknown = []
    selected = None
    if box:
        x, y, _, _ = box
        use = page.single((x - 95, y + 28, x + 10, y + 88), r"[×X*]?([0-9]+)", "预选瓶数")
        if int(use[1]) != 1:
            return None
        selected = page.medicine(before, capacity, cutoff // 60)
        if selected:
            _, facts = selected
            options.append((Batch(x, facts["minutes_left"], facts["stock"], facts["gain"]), None))
    else:
        cap = page.single((435, 325, 595, 390), r"/?([1-9][0-9]{0,2})", "用药页理智上限")
        require(int(cap[1]) == capacity, "换选时理智上限变化。")
    columns = []
    for text, x, y in page.inside(EXPIRY_ROW):
        minutes = expiry_minutes(text)
        if not minutes or minutes > cutoff:
            continue
        require(all(abs(x - other) >= 85 for other in columns), "相邻批次有效期无法区分。")
        columns.append(x)
        if box and box[0] - 55 <= x < box[0] + 10 and box[1] + 132 <= y < box[1] + 157:
            continue
        other = _alternative(page, x, y, minutes)
        if not other:
            unknown.append(minutes)
        elif before + other[0].gain <= capacity:
            options.append(other)

    def rank(option):
        batch, _ = option
        return batch.minutes, batch.gain < gap, abs(batch.gain - gap)

    if not options:
        return None
    best, point = min(options, key=rank)
    if unknown and min(unknown) <= best.minutes:
        return None
    return best, point, selected


def _reselect(s, page, point):
    require(not s.finish_requested() and not s.pending, "已请求停止或有未核实记录，不换选药剂。")
    s.tap(page.frame, *point, wait=1)
    return CombatScreen(s.capture(medicine_dialog=True), page.templates, bill=True)


def choose(s, page, before, capacity, target, hours, fallback):
    """Return the latest page and either (confirmation point, facts) or None."""
    box, empty = _panel(page)
    if empty or not 0 <= before < target <= capacity:
        return page, None
    cutoff = 14_400_000 if fallback else hours * 60
    choice = _read(page, box, before, capacity, cutoff, target - before)
    if not choice:
        return page, None
    best, point, selected = choice
    if point is None:
        return page, selected
    if box:
        page = _reselect(s, page, page.point(box))
        require(_panel(page) == (None, False), "取消预选后药品清单或选中状态异常。")
        fresh = _read(page, None, before, capacity, cutoff, target - before)
        require(fresh and fresh[0] == best and fresh[1], "换选期间药品批次、库存或期限变化。")
        point = fresh[1]
    page = _reselect(s, page, point)
    box, _ = _panel(page)
    require(box and box[0] - 55 <= best.x < box[0] + 10, "未能确认选中的是目标批次。")
    verified = _read(page, box, before, capacity, cutoff, target - before)
    require(verified and verified[1] is None and verified[2], "换选后预选数量或批次优先级异常。")
    selected = verified[2]
    _, facts = selected
    require(
        facts["minutes_left"] == best.minutes and facts["stock"] == best.stock
        and facts["gain"] == best.gain,
        "换选后药品期限、库存或恢复预览不一致。",
    )
    return page, selected
