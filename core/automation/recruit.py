"""Conservative 9h recruitment. Never refresh, expedite or dismiss a rare tag."""

from __future__ import annotations

import re
from itertools import combinations

from PIL import ImageStat

from core.automation.daily_policy import PROTECTED
from core.automation.daily_screen import DailyScreen, Route
from core.automation.shop_screen import require

EMPTY = "开始招募"
FINISHED = "聘用候选人"
RUNNING = "立即招募"


def choose_tags(pool, labels: list[str]) -> tuple[int, list[str]] | None:
    if PROTECTED.intersection(labels):
        return None
    # At nine hours 1/2-star operators are excluded. A six-star needs the
    # protected top-operator tag. Prefer the shortest combination on ties.
    best = 3, []
    for size in range(1, 4):
        for tags in combinations(labels, size):
            matches = [r for r, op in pool if 3 <= r <= 5 and op.issuperset(tags)]
            if not matches:
                continue
            floor = min(matches)
            if floor >= 5:
                return None
            if floor > best[0]:
                best = floor, list(tags)
    return best


def _roster(page: DailyScreen):
    page.label({"公开招募"}, (50, 100, 280, 200))
    page.back()
    require("招募时限" not in page.text and not page.popup(), "无法核实公招列表。")


def _area(slot: int):
    x, y = (slot - 1) % 2 * 640, (slot - 1) // 2 * 250
    return x, 300 + y, x + 640, 470 + y


def _state(page: DailyScreen, slot: int):
    entries = [
        (t, page.xy(x, y))
        for t, x, y in page.inside(_area(slot))
        if t in (EMPTY, FINISHED, RUNNING)
    ]
    require(len(entries) <= 1, "公招槽位状态不唯一。")
    return entries[0] if entries else (None, None)


def _hire(route: Route, page: DailyScreen, slot: int):
    button = page.control("RecruitFinish", _area(slot))
    route.begin(f"公招位 {slot}", kind="hire", slot=slot, permits=0)
    page = route.tap(page, button, delay=2.5)
    for _ in range(2):
        page = route.tap(page, page.control("RecruitSkip"), delay=2)
        if "公开招募" in page.text:
            break
    _roster(page)
    require(_state(page, slot)[0] == EMPTY, "未核实聘用后原槽位空闲。")
    route.verified(kind="hire", slot=slot, empty=True, hired=True)
    return page


def _form(page: DailyScreen, pool):
    page.label({"招募时限"}, (200, 180, 360, 270))
    page.back()
    hour = int(page.single((410, 195, 495, 255), r"0[1-9]", "招募小时数")[0])
    page.single((575, 195, 660, 255), "00", "招募分钟数")
    count = page.single((300, 600, 490, 710), r"(?:招聘许可)?([0-9]{1,5})(?:/1)?", "招聘许可余量")
    tags = page.inside((375, 360, 855, 480))
    known = PROTECTED.union(*(tags for _, tags in pool))
    require(
        len(tags) == len({t for t, _, _ in tags}) == 5 and all(t in known for t, _, _ in tags),
        "未识别出五个不同且已知的公招标签，停止招募。",
    )
    choices, selected = {}, set()
    for name, x, y in tags:
        box = (round(x) - 44, round(y) - 17, round(x) + 44, round(y) + 17)
        choices[name] = page.point(box)
        r, g, b = ImageStat.Stat(page.rgb.crop(box)).mean
        if b > r + 55 and g > r + 25:
            selected.add(name)
        else:
            require(max(r, g, b) - min(r, g, b) < 25, "公招标签选中状态不明。")
    return hour, int(count[1]), choices, selected


def _start(route: Route, page: DailyScreen, slot: int, entry: tuple[int, int]):
    page = route.tap(page, entry)
    hour, before, buttons, selected = _form(page, route.pool)
    require(not selected and hour in (1, 9), "公招页已手动设置，请先核对。")
    result = choose_tags(route.pool, list(buttons))
    if not result or before <= route.policy.permit_reserve:
        reason = "保护稀有标签或组合" if not result else "已达许可保留量"
        page = route.tap(page, page.back())
        _roster(page)
        require(_state(page, slot)[0] == EMPTY, "返回后公招槽位异常。")
        return page, reason
    rarity, tags = result
    # Re-read all five labels, the selected set, both digits and the permit
    # balance after each edit. Never confirm based on a presumed click.
    changes = ([None] if hour == 1 else []) + tags
    expected = set()
    for tag in changes:
        button = buttons[tag] if tag else page.control("RecruitTimerDecrement")
        if tag:
            expected.add(tag)
        page = route.tap(page, button, delay=0.7)
        hours, count, fresh, selected = _form(page, route.pool)
        require(
            hours == 9 and count == before and selected == expected and fresh == buttons,
            "招募时间、许可或标签变化与预期不符。",
        )
        buttons = fresh
    confirm = page.control("RecruitConfirm")
    x, y = (round(c / page.scale) for c in confirm)
    r, g, b = ImageStat.Stat(page.rgb.crop((x - 40, y - 17, x + 40, y + 17))).mean
    require(b > r + 55 and g > r + 25, "公招确认按钮未激活。")
    route.begin(
        f"公招位 {slot}",
        kind="start",
        slot=slot,
        before=before,
        permits=1,
        minutes=540,
        rarity=rarity,
        tags=tags,
    )
    page = route.tap(page, confirm, delay=2)
    _roster(page)
    left, top, right, bottom = _area(slot)
    timers = [
        t
        for t, _, _ in page.inside((left, top - 80, right, bottom))
        if re.fullmatch(r"\d{1,2}:\d\d:\d\d", t)
    ]
    require(
        _state(page, slot)[0] == RUNNING
        and len(timers) == 1
        and re.fullmatch(r"0?(?:9:00:00|8:59:[0-5]\d)", timers[0]),
        "未核实原公招槽位开始九小时倒计时。",
    )
    route.verified(kind="start", slot=slot, running=True, minutes=540, tags=tags)
    return page, ""


def recruit(route: Route) -> str:
    page = route.open("公开招募")
    _roster(page)
    hired = started = 0
    notes = []
    for slot in range(1, 5):
        state, _ = _state(page, slot)
        if state == FINISHED and slot not in route.usage["hired"] and route.session.remaining:
            page = _hire(route, page, slot)
            hired += 1
    for slot in range(1, 5):
        if not route.session.remaining or len(route.usage["started"]) >= route.policy.recruit_limit:
            break
        state, entry = _state(page, slot)
        if state == EMPTY and slot not in route.usage["started"]:
            page, reason = _start(route, page, slot, entry)
            if reason:
                notes.append(f"{slot} 号位{reason}")
                if reason == "已达许可保留量":
                    break
            else:
                started += 1
    route.return_home(page)
    return f"已核实聘用 {hired} 人、新开 {started} 个九小时公招位。" + "，".join(notes)
