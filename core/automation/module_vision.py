"""Read a single battle HUD. Never capture, click or infer victory from the kill count."""

from __future__ import annotations

import re
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFont

from core.automation.battles import _BATTLE_CODE
from core.automation.ledger import game_label
from core.automation.session import Frame

# 1280x720 reference regions, cross-checked against MAA's BattleHasStarted,
# BattleKillsFlag, BattleHpFlag and BattleCostData in resource/tasks/tasks.json.
_TOP = (150, 0, 1060, 76)
_COST = (1198, 490, 1280, 543)
_PAUSE = (1165, 20, 1240, 85)
_COUNTER = re.compile(r"(?:击杀数?|歼灭数?|已歼灭敌人|敌人|KILLS)?:?([0-9]{1,3})/([0-9]{1,3})")
_LIFE = re.compile(r"(?:生命(?:值)?|耐久(?:值)?|HP)?:?([0-9]{1,2})")
_DP = re.compile(r"(?:部署费用|费用|DP)?:?([0-9]{1,3})")
_WIN = {"行动结束", "作战完成", "MISSIONRESULTS", "可以使用代理指挥"}
_LOSS = "作战失败"
_BLOCK = (
    "暂停",
    "PAUSE",
    "继续游戏",
    "继续作战",
    "放弃",
    "撤离",
    "是否",
    "确认",
    "重试",
    "重新开始",
    "重新登录",
    "重新连接",
    "断开连接",
    "网络",
    "连接中断",
    "登录失效",
    "恢复理智",
    "补充理智",
    "理智不足",
    "源石",
    "购买",
    "支付",
    "开始行动",
    "敌方情报",
    "快捷编队",
    "突袭",
    "演习",
)


@dataclass(frozen=True, slots=True)
class Hud:
    kills: int
    dp: int
    life: int
    # Set only for scripted stages with two distinct, reviewed counter values.
    actual_total: int | None = None


@dataclass(frozen=True, slots=True)
class _Word:
    text: str
    x: float
    y: float
    width: float


def _words(lines, size, region=(0, 0, 1280, 720)):
    left, top, right, bottom = region
    sx = (right - left) / size[0]
    sy = (bottom - top) / size[1]
    for line in lines:
        x, y, w, h = (line[k] for k in ("x", "y", "w", "h"))
        if not (w > 0 and h > 0 and 0 <= x < x + w <= size[0] and 0 <= y < y + h <= size[1]):
            raise ValueError("识别区域超出画面。")
        yield _Word(
            game_label(line["text"]), left + (x + w / 2) * sx, top + (y + h / 2) * sy, w * sx
        )


def _patch(image, region):
    w, h = image.size
    x1, y1, x2, y2 = region
    return image.crop(
        (round(x1 * w / 1280), round(y1 * h / 720), round(x2 * w / 1280), round(y2 * h / 720))
    )


def unchanged(frame, fresh):
    """Check the running marker and bright HUD digits again after OCR latency."""
    if fresh.size != frame.image.size or not _running(fresh):
        return False

    def digits(image):
        return (
            _patch(image, _TOP)
            .convert("L")
            .resize((910, 76))
            .point(lambda x: 255 if x > 218 else 0)
        )

    diff = ImageChops.difference(digits(frame.image), digits(fresh))
    return diff.histogram()[255] < 42


def _running(image):
    # The two slanted white bars are visible when running. A play triangle,
    # white overlay, darkened modal or hidden HUD must not enable an input.
    button = _patch(image, _PAUSE).convert("L").resize((75, 65))
    if not 200 <= sum(button.histogram()[236:]) <= 1150:
        return False
    columns = []
    pixels = button.load()
    for x in range(75):
        ys = [y for y in range(65) if pixels[x, y] > 235]
        if len(ys) >= 12:
            columns.append((x, sum(ys) / len(ys)))
    runs = []
    for x, y in columns:
        if not runs or x != runs[-1][-1][0] + 1:
            runs.append([])
        runs[-1].append((x, y))
    if len(runs) != 2 or any(not 4 <= len(run) <= 18 for run in runs):
        return False
    a, b = [run[len(run) // 2] for run in runs]
    return 11 <= b[0] - a[0] <= 30 and abs(a[1] - b[1]) <= 6 and 18 <= a[1] <= 48


def _number(words, pattern):
    values = {int(m[1]) for word in words if (m := pattern.fullmatch(word.text))}
    if len(values) > 1:
        raise ValueError("同一计数区域有冲突。")
    return next(iter(values), None)


def _top(words, totals):
    items = sorted((w for w in words if 150 <= w.x <= 1060 and w.y <= 70), key=lambda w: w.x)
    scores = set()
    for i, word in enumerate(items):
        if "/" not in word.text:
            continue
        text = word.text
        # Allow split OCR only for adjacent fragments in the same row.
        for j in (i - 1, i + 1):
            if not (text.startswith("/") if j < i else text.endswith("/")):
                continue
            if not 0 <= j < len(items):
                raise ValueError
            part = items[j]
            gap = abs(part.x - word.x) - (word.width + part.width) / 2
            if abs(part.y - word.y) > 10 or gap > 16:
                raise ValueError
            text = part.text + text if j < i else text + part.text
        m = _COUNTER.fullmatch(text)
        if not m or not 170 <= word.x <= 870 or int(m[2]) not in totals or int(m[1]) > int(m[2]):
            raise ValueError("歼敌进度与演练关卡不符。")
        scores.add((int(m[1]), word.x, int(m[2])))
    if not scores:
        return None, None, None
    if len(scores) != 1:
        raise ValueError
    kills, x, actual = scores.pop()
    life = _number((w for w in items if w.x >= max(440, x + 65) and w.y <= 64), _LIFE)
    return kills, life, actual


def _cost(words):
    return _number((w for w in words if w.x >= _COST[0] and _COST[1] <= w.y <= _COST[3]), _DP)


def _zoom(image, ocr):
    # Windows OCR often ignores an isolated one- or two-digit cost. Surround
    # the exact crop with non-numeric sentinels, keeping it separate from the
    # kill and life strip. Both regions get a single bounded OCR pass.
    sheet = Image.new("RGB", (1820, 320))
    sheet.paste(_patch(image, _TOP).resize((1820, 152), Image.Resampling.LANCZOS))
    sheet.paste(_patch(image, _COST).resize((164, 106), Image.Resampling.LANCZOS), (240, 195))
    font = ImageFont.load_default(size=58)
    draw = ImageDraw.Draw(sheet)
    draw.text((240, 248), "COST", fill="white", font=font, anchor="rm")
    draw.text((404, 248), "END", fill="white", font=font, anchor="lm")
    top, bottom = [], []
    for word in _words(ocr(sheet), sheet.size, (0, 0, *sheet.size)):
        if word.y < 152:
            top.append(_Word(word.text, _TOP[0] + word.x / 2, word.y / 2, word.width / 2))
        elif 195 <= word.y <= 301 and word.x <= 600:
            bottom.append(word)
    line = "".join(w.text for w in sorted(bottom, key=lambda w: w.x))
    match = re.fullmatch(r"COST([0-9]{1,2})END", line)
    return top, int(match[1]) if match else None


def _stages(words):
    return {stage for word in words for stage in _BATTLE_CODE.findall(word.text)}


def _valid(image):
    w, h = image.size
    return w >= 960 and h >= 540 and abs(w * 9 - h * 16) <= 16


def read(frame: Frame, stage: str, total: int, *, ocr=None, alternate_total=None) -> Hud | None:
    """A stage-bound caller must verify entry first. Live HUDs often omit the stage name."""
    if type(total) is not int or not 1 <= total <= 999 or not _BATTLE_CODE.fullmatch(stage):
        return None
    totals = {total}
    if alternate_total is not None:
        if type(alternate_total) is not int or not 1 <= alternate_total <= total:
            return None
        totals.add(alternate_total)
    try:
        image = frame.image
        if not _valid(image) or not _running(image):
            return None
        text = game_label(frame.text)
        if any(s in text for s in (*_BLOCK, *_WIN, _LOSS, "代理指挥", "返回关卡", "保存", "理智")):
            return None
        words = list(_words(frame.lines, image.size))
        if _stages(words) - {stage}:
            return None
        kills, life, actual = _top(words, totals)
        dp = _cost(words)
        # Retry missing digits on a larger crop of the exact same frame. Never
        # combine the kill counter and life value across contradictory readings.
        if ocr is not None and None in (kills, life, dp):
            extra, cost = _zoom(image, ocr)
            if _stages(extra) - {stage}:
                return None
            retry, hp, other = _top(extra, totals)
            if any(
                a is not None and b is not None and a != b
                for a, b in ((kills, retry), (life, hp), (dp, cost), (actual, other))
            ):
                return None
            if kills is None or life is None:
                kills, life, actual = retry, hp, other
            if dp is None:
                dp = cost
        if kills is None or not life or dp is None or dp > 99:
            return None
        return Hud(kills, dp, life, actual if len(totals) > 1 else None)
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def end(frame: Frame, stage: str) -> bool:
    """Hand a result page back to the normal receipt verifier, never attest success here."""
    try:
        if not _valid(frame.image) or _running(frame.image):
            return False
        text = game_label(frame.text)
        if any(s in text for s in _BLOCK):
            return False
        words = list(_words(frame.lines, frame.image.size))
        if _stages(words) != {stage}:
            return False
        labels = {w.text for w in words}
        if _LOSS in labels:
            return not labels.intersection(_WIN) and any(
                w.text in ("返回关卡", "点击任意处继续", "点击屏幕继续") and w.y >= 432
                for w in words
            )
        return bool(labels.intersection(_WIN)) and any(
            w.x < 640 and w.y < 252 and stage in _BATTLE_CODE.findall(w.text) for w in words
        )
    except (ValueError, KeyError, TypeError, OverflowError):
        return False
