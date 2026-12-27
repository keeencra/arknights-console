"""Observe sealed battlefield actions. No device access or direct input here."""

import math
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

from core.automation import module_calibration as cal
from core.automation.module_steps import FieldOrders
from core.automation.session import ActionBlocked
from core.services.local_files import checked_path


def project(location, size, camera, height=0):
    """Project a tile in MAA's normal 16:9 view (TileCalc2.hpp), never the drag view."""
    x, y = location
    w, h = size
    cx, cy, cz = camera
    dx = x - (w - 1) / 2 - cx
    dy = (h - 1) / 2 - y - cy
    dz = -0.4 * height - cz
    cosine = math.cos(math.radians(30))
    depth = dy * 0.5 + dz * cosine
    if depth <= 0:
        raise ActionBlocked("场地目标不在可见地图内。")
    factor = 360 / math.tan(math.radians(20)) / depth
    return round(640 + dx * factor), round(360 - (dy * cosine - dz * 0.5) * factor)


def _normal(image):
    w, h = image.size
    if w < 960 or h < 540 or abs(w * 9 - h * 16) > 16:
        raise ActionBlocked("场地目标分辨率异常。")
    if (w, h) != (1280, 720):
        image = image.resize((1280, 720), Image.Resampling.BILINEAR)
    return image if image.mode == "RGB" else image.convert("RGB")


def _changed(a, b, threshold=40):
    return sum(ImageChops.difference(a, b).histogram()[threshold:])


def _tile(image, point):
    x, y = point
    if not 32 <= x <= 1248 or not 118 <= y <= 566:
        return None
    # Cover the body above the tile rather than a health bar at its feet.
    return image.crop((x - 28, y - 40, x + 28, y + 10)).convert("L").resize((28, 25))


def _edges(tile):
    # Exclude the unfiltered border from PIL's edge detector.
    return sum(tile.filter(ImageFilter.FIND_EDGES).crop((1, 1, 27, 24)).histogram()[45:])


def _unlit(tile):
    # NL beacons require a dark tile. Skip uncertain illumination rather than
    # consuming a card on a cell that has already been revealed.
    return (
        tile is not None and ImageStat.Stat(tile).mean[0] < 65 and sum(tile.histogram()[92:]) < 70
    )


def _ready(image, point):
    # The BattleSkillReady region is relative to the projected tile. Only
    # accept a compact gold indicator, never a field-wide colour cast.
    x, y = point
    if y - 140 < 74 or x < 28 or x > 1244:
        return None
    red, green, blue = image.crop((x - 28, y - 140, x + 36, y - 76)).split()
    mask = ImageChops.darker(
        red.point(lambda v: 255 if v >= 183 else 0),
        green.point(lambda v: 255 if v >= 135 else 0),
    )
    mask = ImageChops.darker(
        mask, ImageChops.subtract(red, blue).point(lambda v: 255 if v > 86 else 0)
    )
    mask = ImageChops.darker(
        mask, ImageChops.subtract(green, blue).point(lambda v: 255 if v > 48 else 0)
    )
    mask = mask.filter(ImageFilter.MedianFilter(3))
    if not 80 <= mask.histogram()[255] <= 1380:
        return None
    l, t, r, b = mask.getbbox()
    if not (10 <= r - l <= 49 and 10 <= b - t <= 49 and 35 <= l + r <= 93 and 25 <= t + b <= 103):
        return None
    return mask


def _bits(image):
    # Each normalized row fits in one Python integer. Match only the thin role
    # strip. No OCR calls, OpenCV dependency or bundled game graphics.
    width, height = image.size
    stride = (width + 7) // 8
    data = image.convert("L").point(lambda p: 255 if p >= 143 else 0, "1").tobytes()
    return [
        int.from_bytes(data[i : i + stride], "big") >> (stride * 8 - width)
        for i in range(0, height * stride, stride)
    ]


def _role(root):
    if not root:
        return None
    try:
        path = checked_path(Path(root), "resource/template/Battle/OperRole/BattleOperRoleDrone.png")
        if not path.is_file() or path.stat().st_size > 32768:
            return None
        with Image.open(path, formats=["PNG"]) as icon:
            width, height = icon.size
            if not 16 <= width <= 31 or not 16 <= height <= 25:
                return None
            rows = _bits(icon)
            count = sum(row.bit_count() for row in rows)
            if 0.12 <= count / (width * height) <= 0.88:
                return width, rows
    except (TypeError, ValueError, OSError, Image.DecompressionBombError):
        pass
    return None


def _slot(image, role):
    # MAA BattleOperRoleRange and BattleOperAvailable are relative to
    # BattleOpersFlag. Role is a prefilter only. MAA still resolves the name.
    if not role:
        return None
    width, rows = role
    bits = _bits(image.crop((0, 594, 1280, 631)))
    mask = (1 << width) - 1
    # Test the most distinctive scanline first.
    anchor = min(range(len(rows)), key=lambda y: abs(2 * rows[y].bit_count() - width))
    for y in range(len(bits) - len(rows) + 1):
        line = bits[y + anchor]
        for x in range(1228, -1, -1):
            shift = 1280 - width - x
            if ((line >> shift & mask) ^ rows[anchor]).bit_count() > width // 6:
                continue
            diff = sum(((bits[y + j] >> shift & mask) ^ r).bit_count() for j, r in enumerate(rows))
            if diff > width * len(rows) * 0.115:
                continue
            patch = image.crop((x + 40, 588 + y, x + 50, 598 + y)).convert("HSV")
            if ImageStat.Stat(patch).mean[2] >= 100:
                return x
    return None


def _portrait(image, x):
    return image.crop((x, 622, min(x + 75, 1280), 715)).resize((24, 30)).convert("L")


def _supply_price(image, slot, ocr):
    """Read only the card's cost next to the Drone role icon, never the DP counter."""
    if not ocr:
        return None
    from core.automation.module_vision import _words

    crop = image.crop((slot + 28, 598, slot + 65, 624)).resize((148, 104), Image.Resampling.LANCZOS)
    sheet = Image.new("RGB", (556, 134))
    sheet.paste(crop, (206, 15))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=52)
    draw.text((206, 66), "COST", font=font, anchor="rm", fill="white")
    draw.text((354, 66), "END", font=font, anchor="lm", fill="white")
    try:
        words = sorted(_words(ocr(sheet), sheet.size, (0, 0, *sheet.size)), key=lambda w: w.x)
        match = re.fullmatch(r"COST([0-9]{1,2})END", "".join(w.text for w in words))
    except (ValueError, TypeError, KeyError):
        return None
    return int(match[1]) if match else None


@dataclass
class _Attempt:
    index: int
    start: float
    dp: int
    tile: Image.Image
    signal: Image.Image
    digits: Image.Image
    slot: int | None
    price_patch: Image.Image | None = None
    confirmations: int = 0
    debit_at: float | None = None


@dataclass
class _Barrier:
    before: Image.Image
    start: float
    after: Image.Image | None = None
    matches: int = 0

    def cleared(self, tile, now):
        if (
            tile is None
            or now - self.start < 1
            or _changed(self.before, tile) < 120
            or _edges(tile) > _edges(self.before) * 0.64
        ):
            self.matches = 0
            self.after = None
            return False
        if self.after is None or _changed(self.after, tile) > 60:
            self.after = tile
            self.matches = 1
        else:
            self.matches += 1
        return self.matches >= 3


class Field:
    """Issue at most one command per approved tile. Never infer success from an ACK."""

    def __init__(self, policy, moves):
        try:
            orders = FieldOrders({**policy, "moves": moves})
        except RuntimeError as exc:
            raise ActionBlocked(str(exc)) from exc
        self.rows = orders.rows
        self.geometry = policy.get("calibration")
        self.options = policy.get("view_options") if self.geometry else None
        camera = policy.get("field_camera") or policy.get("camera")
        heights = policy.get("field_heights", [0] * len(self.rows))
        if (
            not isinstance(camera, list)
            or len(camera) != 3
            or any(type(n) not in (float, int) or not -64 <= n <= 64 for n in camera)
            or camera[2] >= -1
            or policy.get("dynamic_camera")
            and not policy.get("calibration")
            or not isinstance(heights, list)
            or len(heights) != len(self.rows)
            or any(type(h) is not int or h not in (0, 1) for h in heights)
        ):
            raise ActionBlocked("场地操作缺少已核对的地图视角或高度。")
        self.points = [
            project(
                [r["location"][0] - r.get("pan", 0), r["location"][1]],
                policy["field_size"],
                camera,
                height,
            )
            for r, height in zip(self.rows, heights, strict=True)
        ]
        self.reserve = policy["reserve"]
        self.placed = set()
        self.sent = set()
        self.seed = {}
        self.watch = {}
        self.pending = None
        self.trigger = None
        self.start = None
        self.signals = {}
        self.offset = 0
        self.role = None
        self.role_checked = False
        self.counts = {"devices": 0, "cards": 0, "barrier_orders": 0, "barriers": 0}
        if any(r["kind"] == "assist" for r in self.rows):
            self.counts["assists"] = 0

    def summary(self):
        return self.counts.copy()

    def reset(self):
        self.trigger = None
        self.signals.clear()
        self.seed.clear()
        if self.pending:
            self.pending.confirmations = 0
            self.pending.debit_at = None
        for watch in self.watch.values():
            watch.matches = 0
            watch.after = None

    def deployed(self, i, now):
        if i in self.placed:
            return
        self.placed.add(i)
        for key, row in enumerate(self.rows):
            if row["kind"] == "assist" and row["actor"] == i:
                self.counts["assists"] += 1
            if row["kind"] == "barrier" and row["actor"] == i:
                self.counts["barrier_orders"] += 1
                if key in self.seed:
                    self.watch[key] = _Barrier(self.seed[key], now)

    def _obstacles(self, image, now, session):
        for i, row in enumerate(self.rows):
            if row["kind"] != "barrier":
                continue
            tile = _tile(image, self.points[i])
            if row["actor"] not in self.placed:
                if tile and _edges(tile) >= 48:
                    self.seed[i] = tile
                else:
                    self.seed.pop(i, None)
            elif i in self.watch and self.watch[i].cleared(tile, now):
                del self.watch[i]
                self.counts["barriers"] += 1
                session.log(f"路障格 {row['location']} 已连续观测到清除迹象。")

    def _confirm(self, image, hud, dp, now, session):
        attempt = self.pending
        if now - attempt.start > 12:
            raise ActionBlocked("未核实场地操作结果，暂停并保留本场待核实记录。")
        i = attempt.index
        row = self.rows[i]
        price = row["costs"]
        tile = _tile(image, self.points[i])
        if tile is None:
            return
        if row["kind"] == "device":
            good = _ready(image, self.points[i]) is None
            field = "devices"
        else:
            # Additional copies can stay in the same slot. In that case require
            # both payment and a visible change on the approved target tile.
            portrait = _changed(attempt.signal, _portrait(image, attempt.slot), 36) >= 145
            built = _changed(attempt.tile, tile) >= 90
            good = (portrait or built) if price else (portrait and built)
            field = "cards"
        if price and good:
            # dp includes the first HUD frame after reset. Remember a brief
            # debit as low-cost cards can recover by the second visual check.
            limit = attempt.dp - max(1, price // 2)
            if dp <= limit:
                attempt.debit_at = now
            good = (
                attempt.debit_at is not None
                and now - attempt.debit_at <= 1.2
                and hud.dp <= min(attempt.dp, limit + 2)
            )
        if not good:
            attempt.debit_at = None
        attempt.confirmations = attempt.confirmations + 1 if good else 0
        if attempt.confirmations >= 2:
            self.counts[field] += 1
            self.pending = None
            session.log(f"{row['name']} {row['location']} 已核实场地操作后的画面变化。")

    def _locate(self, pose):
        """Project a mine using its own height; do not search anywhere else on the field."""
        if not cal.allowed_pose(self.options, pose):
            raise ActionBlocked("镜头校准数据超出场地操作授权。")
        region = 0 if pose == cal.ORIGIN else 18 if abs(pose[0] - 18) <= 1 else None
        for i, row in enumerate(self.rows):
            point = (
                cal.target_pixel(self.geometry, self.options, row["location"], pose)
                if row.get("pan", 0) == region
                else None
            )
            if point is None:
                point = (-1, -1)
            # New evidence cannot complete an older action after the target moves.
            if math.dist(self.points[i], point) > 2:
                if self.pending and self.pending.index == i:
                    raise ActionBlocked("矿道位置已变化，保留待核实记录。")
                self.signals.pop(i, None)
            self.points[i] = point
        return region

    def sample(self, frame, hud, dp, now, session, *, enabled, ocr=None, offset=0):
        image = _normal(frame.image)
        if self.options:
            offset = self._locate(offset)
        if offset != self.offset:
            if self.pending:
                raise ActionBlocked("镜头切换前的机关结果未能核实，请检查本场作战。")
            self.signals.clear()
            self.offset = offset
        if self.start is None:
            self.start = now
        self.trigger = None
        if offset == 0:
            self._obstacles(image, now, session)
        if self.pending:
            self._confirm(image, hud, dp, now, session)
            return None
        previous, self.signals = self.signals, {}
        if not enabled:
            return None
        slot = None
        price = None
        searched = False
        for i, row in enumerate(self.rows):
            if (
                i in self.sent
                or row.get("pan", 0) != offset
                or row["kind"] in ("barrier", "assist")
                or row.get("requires_field") is not None
                and row["requires_field"] not in self.sent
                or row["kills"] > hud.kills
                or row.get("seconds", 0) > now - self.start
                or row.get("target") is not None
                and row["target"] not in self.placed
                or row["costs"]
                and dp < self.reserve + row["costs"]
            ):
                continue
            tile = _tile(image, self.points[i])
            if tile is None or row["id"] == "trap_049_candle" and not _unlit(tile):
                continue
            device = row["kind"] == "device"
            if not device and not searched:
                if not self.role_checked:
                    self.role = _role(session.account.maa_dir)
                    if not self.role:
                        session.log("未找到可核验的装置职业模板，本场跳过装置卡。")
                    self.role_checked = True
                slot = _slot(image, self.role)
                if slot is not None and any(r.get("supply") for r in self.rows):
                    price = _supply_price(image, slot, ocr)
                searched = True
            if not device and slot is None:
                continue
            if row.get("supply") and price != row["costs"]:
                continue
            location = None if device else slot
            signal = _ready(image, self.points[i]) if device else _portrait(image, slot)
            if signal is None:
                continue
            self.signals[i] = location, signal
            if (
                i not in previous
                or previous[i][0] != location
                or _changed(previous[i][1], signal) > (250 if device else 115)
            ):
                continue
            digits = image.crop((1198, 490, 1280, 543)).convert("L")
            self.trigger = _Attempt(i, now, hud.dp, tile, signal, digits, location)
            if row.get("supply"):
                self.trigger.price_patch = image.crop((slot + 28, 598, slot + 65, 624)).convert("L")
            return "field", [i], "field"
        return None

    def fresh(self, image):
        if self.trigger is None:
            return False
        image = _normal(image)
        a = self.trigger
        point = self.points[a.index]
        device = self.rows[a.index]["kind"] == "device"
        if not device and _slot(image, self.role) != a.slot:
            return False
        if a.price_patch is not None:
            price = image.crop((a.slot + 28, 598, a.slot + 65, 624)).convert("L")
            if _changed(a.price_patch, price, 55) > 20:
                return False
        current = _ready(image, point) if device else _portrait(image, a.slot)
        if current is None or _changed(a.signal, current) > (180 if device else 70):
            return False
        digits = image.crop((1198, 490, 1280, 543)).convert("L")
        tile = _tile(image, point)
        if self.rows[a.index]["id"] == "trap_049_candle" and not _unlit(tile):
            return False
        return (
            tile is not None and _changed(a.tile, tile) < 96 and _changed(a.digits, digits, 65) < 55
        )

    def accepted(self, session, command, now):
        a = self.trigger
        if (
            self.pending
            or a is None
            or a.index in self.sent
            or command != ("field", [a.index], "field")
        ):
            raise ActionBlocked("场地指令与预审结果不一致。")
        a.start = now
        self.sent.add(a.index)
        self.pending = a
        self.trigger = None
        row = self.rows[a.index]
        session.log(f"已下达 {row['name']} {row['location']} 场地操作，等待画面核实。")

    def finish(self):
        if self.pending:
            raise ActionBlocked("场地操作尚未核实，禁止重放本场指令。")
