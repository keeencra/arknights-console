"""Label-anchored reads of the 16:9 lobby, warehouse, cert counter and weekly reward."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image

from core.adapters.emulator import EmulatorError, Resolution
from core.automation.ledger import game_label
from core.automation.vision import parse_certs_and_weekly_from_ocr, run_windows_ocr
from core.services.periods import weekly_ratio


def reader_for(maa_dir: str | None):
    if not maa_dir or not (Path(maa_dir) / "resource/PaddleOCR/rec/inference.onnx").is_file():
        return None
    from core.automation.riic_screen import BaseReader

    try:
        return BaseReader(maa_dir)
    except (RuntimeError, OSError, ValueError, ImportError) as exc:
        raise EmulatorError("无法读取本号 MAA 文字识别资源，请检查安装目录。") from exc


class Screen:
    """Use a single image for the anchors and values. Coordinates use a 768x432 grid."""

    def __init__(self, reader, image):
        if not Resolution(*image.size).is_standard_16_9():
            raise EmulatorError("识别画面须为横向 16:9。")
        self.reader = reader
        self.image = (
            image
            if image.size == (1920, 1080)
            else image.resize((1920, 1080), Image.Resampling.LANCZOS)
        )

    def text(self, box):
        return game_label(self.reader.line(self.image, tuple(x * 1.25 for x in box), 0.90))

    def number(self, first, second):
        value = self.text(first)
        if re.fullmatch(r"0|[1-9][0-9]{0,8}", value) and self.text(second) == value:
            return int(value)
        return None

    def depot(self):
        return (
            self.text((502, 8, 563, 35)) == "基础物品"
            and self.text((594, 9, 651, 36)) == "养成材料"
            and self.text((686, 8, 751, 36)) == "特别纪念"
            and self.text((685, 386, 742, 420)) == "保险库"
        )

    def home(self, uid):
        return self.reader.home(self.image, uid)

    def lmd(self):
        return self.number((425, 32, 507, 63), (426, 31, 505, 64))

    def store(self):
        return (
            self.text((462, 48, 546, 79)) == "凭证交易所"
            and self.text((577, 49, 655, 78)) == "家具商店"
            and self.text((686, 50, 759, 78)) == "信用交易所"
        )

    def certs(self):
        if not self.store() or self.text((49, 98, 139, 133)) != "资质凭证区":
            return {}
        values = {
            "green_certs": self.number((394, 13, 447, 35), (393, 12, 448, 36)),
            "yellow_certs": self.number((484, 13, 527, 34), (485, 12, 528, 35)),
            "red_certs": self.number((645, 12, 694, 35), (647, 14, 694, 34)),
        }
        return {key: value for key, value in values.items() if value is not None}

    def terminal(self):
        return (
            self.text((38, 384, 73, 415)) == "终端" and self.text((615, 71, 667, 100)) == "合成玉"
        )

    def weekly(self):
        if self.terminal():
            boxes = [(675, 66, 746, 100), (676, 65, 746, 98), (668, 66, 748, 100)]
        elif (
            self.text((61, 370, 161, 394)) == "每周报酬合成玉"
            and self.text((667, 371, 739, 399)) == "情报汇总"
        ):
            boxes = [(61, 387, 155, 424), (57, 389, 146, 422), (61, 387, 135, 424)]
        elif (
            self.text((318, 177, 422, 219)) == "剿灭作战"
            and self.text((173, 130, 221, 153)) == "合成玉"
        ):
            boxes = [(124, 154, 221, 182), (130, 152, 220, 183), (142, 154, 220, 183)]
        else:
            return {}
        reads = [weekly_ratio(self.text(box), entire=True) for box in boxes]
        pairs = {pair for pair in reads if pair is not None}
        if len(pairs) != 1 or reads.count(None) > 1:
            return {}
        value, cap = pairs.pop()
        return {"annihilation_orundum": value, "annihilation_limit": cap}


def read_routine(image, maa_dir):
    reader = reader_for(maa_dir)
    if reader:
        page = Screen(reader, image)
        return page.certs() or page.weekly()
    return parse_certs_and_weekly_from_ocr(run_windows_ocr(image))
