"""Read-only, same-frame checks for the Chinese 16:9 store and its payment dialogs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

from PIL import Image, ImageDraw, ImageFont, ImageOps

from core.automation import cert_policy
from core.automation.cert_policy import compact
from core.automation.session import ActionBlocked, Frame
from core.automation.vision import run_windows_ocr

# All geometry below uses a common reference canvas. Never tap an unscaled coordinate.
Rect = tuple[int, int, int, int]
Point = tuple[int, int]
FULL = (0, 0, 1920, 1080)
YELLOW_PACKS = cert_policy.YELLOW_PACKS
SIDEBARS = {"green": "资质凭证区", "yellow": "高级凭证区", "red": "采购凭证区"}
PAYMENT_MARKS = (
    "购买物品",
    "总计支付",
    "购买数量",
    "确认购买",
    "是否花费",
    "确认兑换",
    "兑换确认",
    "取消",
)
DANGER = (
    "至纯源石",
    "恢复理智",
    "源石兑换",
    "源石不足",
    "人民币",
    "¥",
    "充值确认",
    "重新登录",
    "连接中断",
    "登录失效",
    "网络错误",
    "支付失败",
    "购买失败",
    "余额不足",
    "凭证不足",
    "无法购买",
    "返回标题",
    "切换账号",
)
CN = timezone(timedelta(hours=8))


def require(condition: object, message: str) -> None:
    if not condition:
        raise ActionBlocked(message)


def _pixels(image: Image.Image):
    if hasattr(image, "get_flattened_data"):
        return image.get_flattened_data()
    return image.getdata()


@dataclass(frozen=True)
class Label:
    text: str
    x: int
    y: int
    left: int

    def inside(self, area: Rect) -> bool:
        x1, y1, x2, y2 = area
        return x1 <= self.x <= x2 and y1 <= self.y <= y2

    @property
    def point(self) -> Point:
        return self.x, self.y


def _read_digits(region: Image.Image, *, dark_ink: bool) -> int | None:
    """Retry an omitted numeric field, never override a conflicting full-screen reading."""
    # WinRT often drops isolated single digits. Supply a known prefix outside the crop
    # and require exactly one unambiguous number, including that prefix.
    mask = region.convert("L").point(lambda n: 255 if (n < 115 if dark_ink else n > 155) else 0)
    bounds = mask.getbbox()
    if not bounds or bounds[0] <= 0 or bounds[2] >= mask.width or bounds[2] - bounds[0] < 2:
        return None
    glyphs = ImageOps.invert(mask.crop(bounds))
    glyphs = glyphs.resize((round(glyphs.width * 40 / glyphs.height), 40))
    sample = Image.new("RGB", (112 + glyphs.width, 88), "white")
    try:
        font = ImageFont.truetype("arial.ttf", 53)
    except OSError:
        font = ImageFont.load_default(size=53)
    ImageDraw.Draw(sample).text((24, 24), "99", fill="black", font=font, anchor="lt")
    sample.paste(glyphs, (86, 24))
    lines = run_windows_ocr(sample)
    if len(lines) == 1 and (m := re.fullmatch(r"99(0|[1-9][0-9]{0,6})", compact(lines[0]["text"]))):
        return int(m[1])
    return None


class Page:
    """An immutable observation, including the location of each recognized control."""

    def __init__(self, frame: Frame):
        self.frame = frame
        width, height = frame.image.size
        require(
            width >= 1280 and width * 9 == height * 16, "商店仅支持 1280×720 及以上的 16:9 画面。"
        )
        self.image = frame.image.convert("RGB").resize((1920, 1080))
        self.rows: list[Label] = []
        for line in frame.lines:
            word = compact(line.get("text", ""))
            if not word:
                continue
            x, y, w, h = (line.get(k, 0) for k in ("x", "y", "w", "h"))
            require(
                0 <= x < x + w <= width + 1 and 0 <= y < y + h <= height + 1,
                "文字区域不可信，已中止商店操作。",
            )
            self.rows.append(
                Label(
                    word,
                    round((x + w / 2) * 1920 / width),
                    round((y + h / 2) * 1080 / height),
                    round(x * 1920 / width),
                )
            )
        self.text = "".join(r.text for r in self.rows)
        require(
            self.rows and not any(s in self.text for s in DANGER), "画面无法核实或出现风险提示。"
        )

    def clear(self) -> None:
        require(
            not any(s in self.text for s in PAYMENT_MARKS), "存在未核实的付款弹窗，不继续操作。"
        )

    def pixel(self, point: Point) -> Point:
        width, height = self.frame.image.size
        return round(point[0] * width / 1920), round(point[1] * height / 1080)

    def at(self, text: str, area: Rect = FULL, *, optional: bool = False) -> Point | None:
        hits = [r.point for r in self.rows if r.text == compact(text) and r.inside(area)]
        if not hits and optional:
            return None
        require(len(hits) == 1, f"未能唯一定位「{text}」。")
        return hits[0]

    def region(self, area: Rect) -> str:
        rows = sorted((r for r in self.rows if r.inside(area)), key=lambda r: r.left)
        return "".join(r.text for r in rows)

    def number(self, area: Rect, *, dark_ink: bool = False) -> int:
        words = [r.text for r in self.rows if r.inside(area)]
        if not words:
            result = _read_digits(self.image.crop(area), dark_ink=dark_ink)
            require(result is not None, "未识别到独立的数字。")
            self.frame.numeric_regions.append((*self.pixel(area[:2]), *self.pixel(area[2:])))
            return result
        require(
            len(words) == 1 and re.fullmatch(r"0|[1-9][0-9]{0,6}", words[0]), "金额或数量不唯一。"
        )
        return int(words[0])

    def balance(self, currency: str) -> int:
        if currency == "event":
            return self.number((1670, 12, 1920, 106))
        if currency == "red":
            # Require a textual currency identity. The order of icons is not evidence.
            labels = [
                r for r in self.rows
                if "采购凭证" in r.text and r.inside((500, 12, 1920, 106))
            ]
            require(len(labels) == 1, "采购凭证余额标识缺失或重复。")
            label = labels[0]
            amount = re.fullmatch(r"采购凭证(?:余额)?[:×xX]?(0|[1-9][0-9]{0,6})?", label.text)
            require(amount, "采购凭证余额不是精确数字。")
            if amount[1]:
                return int(amount[1])
            adjacent = [
                r.text for r in self.rows
                if 0 < r.x - label.x <= 185 and abs(r.y - label.y) <= 14
            ]
            require(len(adjacent) == 1 and re.fullmatch(r"0|[1-9][0-9]{0,6}", adjacent[0]),
                    "采购凭证余额缺失或有歧义。")
            return int(adjacent[0])
        # Icons shift with digit count. Locate the right edges of this icon and
        # its neighbour, then cross-check how many digits fit between them.
        palette = ((76, 98, 12), (98, 89, 9), (39, 71, 94))
        idx = ("green", "yellow").index(currency)
        edges = []
        for color in palette[idx : idx + 2]:
            hits = []
            for x in range(500, 1880):
                rgb = self.image.getpixel((x, 65))
                if max(rgb) > 75 or max(rgb) - min(rgb) > 22:
                    continue
                previous = self.image.getpixel((x - 1, 65))
                if all(abs(p - c) <= 8 for p, c in zip(previous, color)):
                    hits.append(x)
            require(len(hits) == 1, "凭证余额图标缺失或重复。")
            edges.append(hits[0])
        span = edges[1] - edges[0] - 136
        length = round(span / 21.1)
        require(1 <= length <= 7 and abs(span - 21.1 * length) < 4, "凭证余额位数不明。")
        amount = self.number((edges[0] + 7, 35, edges[0] + span + 28, 83))
        require(len(str(amount)) == length, "凭证余额与数位不符。")
        return amount

    def event_store(self, name: str) -> datetime:
        self.clear()
        self.at(name, (0, 0, 1920, 348))
        header = "".join(r.text for r in self.rows if r.y < 348)
        dates = re.findall(
            r"关闭时间:?([0-9]{4})[./-](\d{1,2})[./-](\d{1,2})(?:日)?(\d{2}):(\d{2})", header
        )
        require(len(dates) == 1, "商店关闭时间缺失或不唯一。")
        try:
            expiry = datetime(*map(int, dates[0]), tzinfo=CN)
        except ValueError as exc:
            raise ActionBlocked("商店关闭时间格式异常。") from exc
        require(expiry > datetime.now(UTC) + timedelta(minutes=1), "商店已关闭或即将关闭。")
        return expiry

    def selected(self, currency: str) -> bool:
        self.clear()
        self.at("凭证交易所", (1080, 115, 1410, 202))
        _, y = self.at(SIDEBARS[currency], (20, 220, 355, 970))
        side = self.image.crop((170, y - 48, 337, y + 48))
        return sum(min(pixel) > 175 for pixel in _pixels(side)) > side.width * side.height * 0.72

    def green_tier(self) -> int:
        require(self.selected("green"), "未选中资质凭证区。")
        active = []
        for tier, y in enumerate((354, 596, 838), 1):
            strip = self.image.crop((392, y - 100, 455, y + 100))
            blue = grey = 0
            for r, g, b in _pixels(strip):
                blue += r < 23 and abs(g - 156) < 23 and abs(b - 226) < 23
                grey += max(r, g, b) - min(r, g, b) < 15 and 70 < r < 149
            if blue > strip.width * strip.height * 0.85:
                active.append(tier)
            else:
                require(grey > strip.width * strip.height * 0.85, "绿票商店层级标志不清。")
        require(len(active) == 1, "无法核实当前绿票层级。")
        return active[0]


def _cert_colors(page: Page, currency: str) -> None:
    """Require a matching coloured icon AND a separate amount on each price line."""
    for y in (325, 777):
        area = page.image.crop((1320, y - 34, 1540, y + 34))
        cols = [0] * area.width
        wrong = 0
        for i, (r, g, b) in enumerate(_pixels(area)):
            green = g > 145 and g - r > 22 and r > 95 and b < 95
            yellow = r > 175 and g > 145 and 7 < r - g < 65 and b < 90
            cols[i % area.width] += green if currency == "green" else yellow
            wrong += yellow if currency == "green" else green
        gap = any(
            not any(cols[x : x + 6]) and sum(cols[:x]) >= 60 and sum(cols[x + 6 :]) >= 50
            for x in range(1, area.width - 6)
        )
        require(sum(cols) > 180 and wrong < 15 and gap, "凭证图标与金额颜色不符。")


@dataclass(frozen=True)
class Offer:
    name: str
    currency: str
    tier: int
    point: Point
    stock: int | None = None
    unit_price: int | None = None
    infinite: bool = False


@dataclass(frozen=True)
class Bill:
    price: int
    quantity: int
    total: int
    per_pack: int
    confirm: Point
    maximum: Point | None


def _value(page: Page, area: Rect, caption: str, crop: Rect) -> int:
    fields = sorted((r for r in page.rows if r.inside(area)), key=lambda r: r.x)
    require(1 <= len(fields) <= 2, f"未核实「{caption}」的唯一金额。")
    if len(fields) == 2:
        require(fields[0].text.rstrip(":") == caption, f"「{caption}」金额位置异常。")
    text = "".join(r.text for r in fields)
    if text.rstrip(":") == caption:
        return page.number(crop)
    value = re.fullmatch(caption + r":?([1-9][0-9]{0,4})", text)
    require(value, f"「{caption}」金额不明。")
    return int(value[1])


def _red_value(page: Page, area: Rect, caption: str) -> int:
    text = page.region(area)
    value = re.fullmatch(caption + r":?(?:采购凭证:?([1-9]\d{0,4})|([1-9]\d{0,4})采购凭证)", text)
    require(value, f"「{caption}」未标明采购凭证及唯一金额。")
    return int(value[1] or value[2])


def read_bill(page: Page, offer: Offer, balance: int) -> Bill:
    """Validate item, currency, pack size, unit price, quantity, total and button together."""
    require(
        not any(s in page.text for s in ("售罄", "已售完", "支付失败", "是否花费", "确认购买")),
        "出现额外支付提示或商品已售罄。",
    )
    event = offer.currency == "event"
    names = {offer.name}
    if offer.name == "十连寻访凭证":
        names.add("批量寻访凭证")
    title = page.region((190, 205, 949, 350)).strip('“”"「」')
    require(title in names, "弹窗商品名称与所选商品不符。")
    require(page.balance(offer.currency) == balance, "弹窗余额已变化。")
    require(page.region((1190, 515, 1540, 605)) == "购买数量", "缺少购买数量栏。")
    quantity_area = (1320, 614, 1436, 678)
    field = page.image.crop(quantity_area).convert("L")
    ink = field.point(lambda x: 255 if x < 115 else 0).getbbox()
    require(
        sum(field.histogram()[190:]) > 0.65 * field.width * field.height
        and ink
        and abs((ink[0] + ink[2]) / 2 - field.width / 2) < 14
        and 15 <= ink[3] - ink[1] <= 42,
        "购买数量框未识别或数字被遮挡。",
    )
    quantity = page.number(quantity_area, dark_ink=True)
    require(1 <= quantity <= 999, "购买数量异常。")
    maximum = page.at("最多", (1520, 580, 1680, 692), optional=True)
    if event:
        require(
            not any(t in page.text for t in ("凭证区", "阶段", "信用交易所", "源石")),
            "不是活动商店付款页。",
        )
        price = _value(page, (1080, 240, 1600, 350), "售价", (1404, 250, 1531, 334))
        total = _value(page, (1100, 777, 1650, 912), "总计支付", (1454, 840, 1541, 902))
        button = [
            r.point
            for r in page.rows
            if r.inside((1140, 777, 1600, 912)) and r.text.startswith("总计支付")
        ]
        require(len(button) == 1, "活动商店支付按钮无法核实。")
        confirm = button[0]
        per_pack = 1
        require(offer.unit_price == price, "活动商店卡面和弹窗价格不一致。")
        require(
            offer.stock is not None and (offer.infinite or quantity <= offer.stock),
            "可兑换份数不符。",
        )
        if offer.infinite:
            require(offer.name == "龙门币" and quantity == 1, "无限池仅允许单份龙门币。")
    elif offer.currency == "red":
        content = page.region((1080, 398, 1680, 520))
        require(quantity == 1 and re.fullmatch("商品内容:?" + re.escape(offer.name) + "[xX×]1", content),
                "采购凭证只允许兑换一件指定商品。")
        per_pack = 1
        price = _red_value(page, (1140, 276, 1625, 375), "售价")
        total = _red_value(page, (1130, 742, 1625, 815), "总计支付")
        require(offer.unit_price == price, "采购凭证商品卡和弹窗价格不一致。")
        confirm = page.at("购买物品", (1240, 827, 1535, 912))
        remaining = page.region((1200, 688, 1560, 738))
        if remaining:
            expected = r"(?:∞|无限|不限)" if offer.infinite else str(offer.stock)
            require(re.fullmatch("剩余:?" + expected, remaining), "采购凭证商品剩余份数变化。")
    else:
        _cert_colors(page, offer.currency)
        content = page.region((1080, 398, 1680, 520))
        match = re.fullmatch(r"商品内容:?(.+?)[xX×]([1-9][0-9]{0,3})", content)
        require(match and match[1] in names, "凭证商品内容或包内件数不符。")
        per_pack = int(match[2])
        if offer.currency == "green" and offer.name in ("寻访凭证", "招聘许可"):
            require(per_pack == 1, "绿票单张凭证包内数量不符。")
        price = _value(page, (1140, 276, 1540, 375), "售价", (1408, 290, 1540, 360))
        total = _value(page, (1130, 742, 1625, 815), "总计支付", (1408, 742, 1540, 815))
        confirm = page.at("购买物品", (1240, 827, 1535, 912))
        button = page.image.crop((1230, 839, 1525, 903))
        lit = sum(r > 90 and g > 145 and b < 95 for r, g, b in _pixels(button))
        require(lit > button.width * button.height * 0.48, "凭证购买按钮未激活。")
        remaining = page.region((1200, 688, 1560, 738))
        if remaining.startswith("剩余"):
            stock = re.fullmatch(r"剩余:?([0-9]+)", remaining)
            require(stock and quantity <= int(stock[1]), "当前档位剩余数量不明或不足。")
    require(0 < price <= 50000 and price * quantity == total, "单价、份数与总价不符。")
    return Bill(price, quantity, total, per_pack, confirm, maximum)
