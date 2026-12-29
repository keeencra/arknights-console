"""Targeted base controls. No recipe changes, order delivery or clue gifts."""

from __future__ import annotations

from PIL import ImageStat

from core.automation.base_policy import CLUES
from core.automation.daily_screen import DailyScreen
from core.automation.rewards import template_files
from core.automation.riic_screen import require

PRODUCTS = {
    "赤金": "InfrastMfgPureGoldFlag",
    "作战记录": "InfrastMfgDogFoodFlag",
    "龙门商法": "InfrastTradeMoneyFlag",
}
REGIONS = {
    "Return": (0, 0, 180, 80),
    "Reception": (378, 94, 1278, 680),
    "ReceptionFlag": (350, 0, 550, 100),
    "ClueNew": (1150, 100, 1280, 180),
    "GetClue1": (680, 540, 930, 620),
    "GetClue2": (800, 600, 1280, 720),
    "EndOfClueExchange": (0, 0, 400, 200),
    "CloseCluePage": (930, 50, 1050, 170),
    "InfrastClueQuickInsert": (1058, 572, 1206, 720),
    "UnlockClues": (200, 600, 900, 720),
    "DroneAssistMfg": (1180, 500, 1280, 600),
    "DroneAssistTrade": (250, 430, 710, 550),
    "DroneConfirm": (778, 501, 1155, 666),
    "DroneCancel": (85, 498, 537, 660),
    "DroneMax": (900, 300, 1020, 380),
    "InfrastMfgPureGoldFlag": (1000, 120, 1280, 400),
    "InfrastMfgDogFoodFlag": (1000, 120, 1280, 400),
    "InfrastTradeMoneyFlag": (900, 500, 1280, 720),
}
for i, (x, y) in enumerate(
    ((0, 120), (200, 195), (400, 100), (650, 150), (300, 420), (500, 350), (50, 380)), 1
):
    for prefix in ("ClueVacancy", "ClueVacancyNo"):
        REGIONS[prefix + str(i)] = (x, y, x + 500, y + 195)
CLUE_PATHS = [
    "Facilities/Reception",
    "Reception/ReceptionFlag",
    *["Clue/" + k for k in REGIONS if "Clue" in k],
]
NEW = {"self": (1150, 100, 1280, 180), "friends": (1150, 220, 1280, 300)}


def assist(product):
    return "DroneAssistTrade" if product == "龙门商法" else "DroneAssistMfg"


def load_controls(folder, step, product):
    paths = (
        CLUE_PATHS
        if step == "base_clue"
        else [
            "Product/" + PRODUCTS[product],
            "Drone/" + assist(product),
            "Drone/DroneConfirm",
            "Drone/DroneCancel",
            "Drone/DroneMax",
        ]
    )
    return template_files(folder, ["InfrastPic/" + path for path in paths], REGIONS)


class Page(DailyScreen):
    regions = REGIONS

    def visible(self, name, region=None, threshold=0.82):
        score, box = self.match(name, region=region)
        if score >= threshold:
            return self.point(box)
        return None


def read(base, modal=False):
    return Page(base.live.capture(), base.templates, bill=modal)


def tap(base, page, point, *, modal=False, wait=1.5):
    base.live.tap(page.frame, *point, wait=wait)
    return read(base, modal)


def facility(base, page, point, label):
    page = tap(base, page, point, wait=2)
    # Some clients first show the staffing tab. Open the left facility tab
    # only on a labelled workroom, never on the base map or an unknown page.
    if "进驻总览" not in page.text and any(
        t in page.text for t in ("进驻信息", "进驻干员", "干员进驻")
    ):
        require(label in page.text and not page.popup(), "无法核实基建设施。")
        page = tap(base, page, page.xy(32, 692), wait=2)
    return page


def return_map(base, page):
    require(not page.popup(), "存在未知物资弹窗。")
    page = tap(base, page, page.back())
    if "进驻总览" not in page.text and any(
        t in page.text for t in ("进驻信息", "进驻干员", "干员进驻")
    ):
        page = tap(base, page, page.back())
    base.reader.base(page.frame.image)
    return page


def stations(page, trade):
    """Locate the coloured facility rails in the large base overview."""
    import cv2
    import numpy as np

    r, g, b = np.asarray(page.rgb, dtype=np.int16).transpose(2, 0, 1)
    mask = (
        ((b >= 225) & (r >= 21) & (r <= 150) & (g >= 150) & (g <= 234))
        if trade
        else ((r >= 225) & (g >= 174) & (g <= 234) & (b <= 100))
    )
    area = mask[200:720, :820].astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(area)[2][1:]
    bars = []
    for x, y, w, h, pixels in stats:
        if 9 <= w <= 19 and 80 <= h <= 123 and pixels >= w * h * 0.90:
            bars.append(tuple(map(int, (x, y + 200, x + w, y + 200 + h))))
    return sorted(bars, key=lambda box: (box[1], box[0]))


def select_station(base, product):
    trade = product == "龙门商法"
    label = "贸易站" if trade else "制造站"
    page = read(base)
    base.reader.base(page.frame.image)
    bars = stations(page, trade)
    require(0 < len(bars) <= 9, "未识别大图中的目标生产设施。")
    for bar in bars:
        require(stations(page, trade) == bars, "生产设施位置已变化。")
        page = facility(base, page, page.point(bar), label)
        require(label in page.text and "进驻总览" not in page.text, "未进入指定生产设施。")
        if page.visible(PRODUCTS[product]):
            return page, True
        page = return_map(base, page)
    return page, False


def amount(page):
    require(
        "无人机" in page.text
        and not any(
            t in page.text
            for t in ("购买", "补充", "至纯源石", "合成玉", "支付", "交付订单", "更换配方")
        ),
        "未确认无人机加速面板。",
    )
    page.control("DroneCancel")
    page.control("DroneMax")
    return int(
        page.single(
            (380, 265, 890, 414), r"(?:消耗)?(?:无人机)?[X×:]?([0-9]{1,3})(?:架)?", "本次无人机消耗"
        )[1]
    )


def drone_button(page):
    button = page.control("DroneConfirm")
    x, y = (round(v / page.scale) for v in button)
    r, g, b = ImageStat.Stat(page.rgb.crop((x - 55, y - 18, x + 55, y + 18))).mean
    require(b > r + 45 and g > r + 25, "无人机确认按钮未激活。")
    return button


def drone(base):
    product = base.policy.drone_product
    before, capacity = base.drones
    require(0 < capacity <= 200, "无人机容量不明确。")
    limit = min(base.policy.drone_limit, before - base.policy.drone_reserve)
    if limit <= 0:
        base.leave(base.capture())
        return "已达无人机保留量，未加速。"
    page, found = select_station(base, product)
    if not found:
        base.leave(page.frame.image)
        return "没有匹配的生产配方，未加速。"
    point = page.visible(assist(product))
    if not point:
        base.leave(return_map(base, page).frame.image)
        return "未找到唯一可用的加速入口，未提交。"
    page = tap(base, page, point, modal=True)
    # '最多' changes the proposed quantity only. If the stock is above the
    # allowed amount use a uniquely labelled +/- instead, checking every change.
    count = amount(page)
    if before <= limit and count < limit:
        page = tap(base, page, page.control("DroneMax"), modal=True, wait=0.7)
        count = amount(page)
    elif count != limit:
        delta = 1 if count < limit else -1
        allowed = {"+"} if delta > 0 else {"-", "−"}
        for _ in range(min(20, abs(limit - count))):
            keys = [(x, y) for name, x, y in page.inside((250, 265, 917, 414)) if name in allowed]
            if len(keys) != 1:
                break
            page = tap(base, page, page.xy(*keys[0]), modal=True, wait=0.45)
            new = amount(page)
            require(new == count + delta, "无人机数量调整结果异常，未确认。")
            count = new
    if not 1 <= count <= limit:
        page = tap(base, page, page.control("DroneCancel"))
        page.control(PRODUCTS[product])
        base.leave(return_map(base, page).frame.image)
        return "无法在授权额度内设置无人机数量，已取消。"
    button = drone_button(page)
    base.claim("accelerate", product, {"before": before, "cost": count})
    page = tap(base, page, button, wait=3.5)
    page.control(PRODUCTS[product])
    page = return_map(base, page)
    after, cap = base.reader.base(page.frame.image)
    require(cap == capacity and after == before - count, "无人机实际扣减与确认数不符，请核对。")
    base.drones = [after, cap]
    base.leave(page.frame.image)
    base.verified(
        "accelerate",
        {"confirmed": True, "product": product, "before": before, "after": after, "cost": count},
    )
    return f"已核实{product}加速，使用 {count} 架，剩余 {after} 架。"


def reception(page):
    page.control("ReceptionFlag")
    require(
        not page.popup()
        and not any(t in page.text for t in ("传递线索", "赠送线索给", "赠送确认")),
        "未核实会客室线索面板。",
    )


def active(page):
    return any(
        t in page.text for t in ("线索交流中", "正在进行线索交流", "交流剩余时间", "情报交流中")
    )


def receive(base, page, kind):
    reception(page)
    point = page.visible("ClueNew", NEW[kind])
    if not point:
        return page
    x, y = (v / page.scale for v in point)
    page = tap(base, page, page.xy(x - 36, y + 34))
    if "已达线索上限" in page.text or "无法获取新的线索" in page.text:
        return tap(base, page, page.control("CloseCluePage"))
    name = "GetClue1" if kind == "self" else "GetClue2"
    button = page.control(name)
    page.label({"领取"} if kind == "self" else {"全部收取"}, REGIONS[name])
    base.claim(kind, CLUES[kind], {"new": True})
    page = tap(base, page, button, wait=2)
    require(
        not any(t in page.text for t in ("上限", "无法获取", "失败", "已满"))
        and not page.visible(name),
        "未核实收取线索结果。",
    )
    close = page.visible("CloseCluePage")
    if close:
        page = tap(base, page, close)
    reception(page)
    require(not page.visible("ClueNew", NEW[kind]), "线索来源仍有新标记，请核实是否已收取。")
    base.verified(kind, {"received": True, "cleared": True})
    return page


def placed(page):
    if page.visible("UnlockClues", threshold=0.9):
        require("7/7" in page.text and "解锁线索" in page.text, "未核实七条线索已集齐。")
        return 7
    occupied = 0
    for i in range(1, 8):
        card = page.visible("ClueVacancy" + str(i), threshold=0.78)
        empty = page.visible("ClueVacancyNo" + str(i), threshold=0.78)
        if bool(card) == bool(empty):
            return None
        occupied += int(bool(card))
    return occupied


def clues(base):
    page = read(base)
    base.reader.base(page.frame.image)
    entry = page.control("Reception", threshold=0.87)
    page = facility(base, page, entry, "会客室")
    if page.visible("EndOfClueExchange"):
        page = tap(base, page, page.back())
    reception(page)
    for kind in ("friends", "self"):
        if base.live.remaining and kind not in base.usage["clues"]:
            page = receive(base, page, kind)
    reception(page)
    count = None if active(page) else placed(page)
    if (
        count is not None
        and count < 7
        and base.live.remaining
        and "insert" not in base.usage["clues"]
    ):
        pin = page.visible("InfrastClueQuickInsert")
        available = base.reader.line(page.frame.image, (937, 461, 959, 483), 0.92)
        if pin and available == str(7 - count):
            base.claim("insert", CLUES["insert"], {"placed": count})
            page = tap(base, page, pin, wait=2)
            reception(page)
            count = placed(page)
            require(count == 7, "未核实放入后七条线索齐全。")
            base.verified("insert", {"placed": count})
    if count == 7 and base.live.remaining and "exchange" not in base.usage["clues"]:
        unlock = page.control("UnlockClues", threshold=0.9)
        require("7/7" in page.text and "解锁线索" in page.text, "未确认解锁入口。")
        base.claim("exchange", CLUES["exchange"], {"placed": 7})
        page = tap(base, page, unlock, wait=5)
        reception(page)
        require(active(page) and not page.visible("UnlockClues"), "未看到交流进行中的回执。")
        base.verified("exchange", {"placed": 7, "active": True})
    note = "交流进行中。" if active(page) else "未核实满足开启条件，保留现有线索。"
    base.leave(return_map(base, page).frame.image)
    return f"核实 {base.live.verified_count} 项线索操作。{note}"
