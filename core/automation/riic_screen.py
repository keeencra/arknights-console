"""Local recognition of 1080p base screens. Model assets stay in the user's MAA folder."""

from __future__ import annotations

import re
from pathlib import Path

from core.automation.ledger import game_label
from core.automation.session import ActionBlocked


def require(ok, message):
    if not ok:
        raise ActionBlocked(message)


def crop(image, rect):
    return image.crop(tuple(round(v * 2) for v in rect))


class BaseReader:
    def __init__(self, maa_dir: str | None):
        require(maa_dir, "先为本号指定独立 MAA 目录，仅读取文字识别模型。")
        folder = Path(maa_dir) / "resource/PaddleOCR/rec"
        model, dictionary = folder / "inference.onnx", folder / "keys.txt"
        require(model.is_file() and dictionary.is_file(), "找不到 MAA 中文识别模型和字典。")
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as exc:
            raise ActionBlocked("请安装客户端的 riic 依赖或使用带基建识别的便携包。") from exc
        self.np = np
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.model = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self.input = self.model.get_inputs()[0].name
        self.keys = ["", *dictionary.read_text(encoding="utf-8").splitlines(), " "]

    def line(self, im, rect, threshold=0.85):
        np = self.np
        part = crop(im, rect).convert("RGB")
        width = max(12, int(part.width * 48 / part.height))
        pixels = np.asarray(part.resize((width, 48)), dtype=np.float32)[:, :, ::-1] / 127.5 - 1
        probs = self.model.run(None, {self.input: pixels.transpose((2, 0, 1))[None]})[0][0]
        require(probs.shape[1] == len(self.keys), "文字识别模型与字典版本不一致。")
        ids = probs.argmax(1)
        keep = (ids != 0) & (ids != np.r_[-1, ids[:-1]])
        if not any(keep) or probs.max(1)[keep].mean() < threshold:
            return ""
        return "".join(self.keys[n] for n in ids[keep]).strip().replace(" ", "")

    def home(self, im, uid):
        return (
            bool(re.fullmatch(r"[0-9]{6,16}", uid))
            and self.line(im, (692, 419, 782, 482)) == "基建"
            and self.line(im, (548, 315, 692, 404)) == "采购中心"
            and all(
                game_label(self.line(im, r, 0.9)) in ("ID:" + uid, "UID:" + uid)
                for r in [(42, 316, 124, 331), (41, 315, 125, 332)]
            )
        )

    def base(self, im):
        require(self.line(im, (24, 74, 117, 105)) == "进驻总览", "没有识别到基建进驻总览入口。")
        text = self.line(im, (572, 16, 651, 39), 0.92)
        require(re.fullmatch(r"[0-9]+/[0-9]+", text), "无法核对无人机数量。")
        current, limit = map(int, text.split("/"))
        require(0 <= current <= limit <= 999, "无人机读数异常。")
        return [current, limit]

    def bands(self, mask):
        np = self.np
        return [
            (int(start / 2), int(end / 2))
            for start, end in np.where(np.diff(np.r_[False, mask, False].astype(int)))[0].reshape(
                -1, 2
            )
        ]

    def cards(self, im):
        require(self.line(im, (24, 95, 153, 121)) == "进驻干员", "未识别到进驻界面。")
        grey = self.np.asarray(im.convert("L"))
        rows = {}
        for y, end in self.bands((grey[:, 1810:1830] < 145).mean(1) > 0.64):
            if y < 63 or y > 447 or not 92 <= end - y <= 111:
                continue
            label = self.line(im, (326, y + 5, 404, y + 31))
            if not re.fullmatch(
                r"控制中枢|会客室|办公室|(?:发电站|贸易站|制造站|宿舍)[1-9]", label
            ):
                continue
            require(label not in rows, "设施名称重复，停止识别。")
            product = (
                self.line(im, (326, y + 31, 422, y + 54))
                if label.startswith(("制造站", "贸易站"))
                else ""
            )
            rows[label] = (y, product)
        return rows

    def detail(self, im, label, roster):
        grey = self.np.asarray(im.convert("L"))
        lines = [
            (y, z)
            for y, z in self.bands((grey[:, 44:216] < 140).sum(1) >= 4)
            if 220 <= y < 502 and z - y >= 5
        ]
        require(
            lines
            and self.line(im, (19, 226, 164, 254))
            == ("宿舍" if label.startswith("宿舍") else label),
            f"未打开目标房间 {label}。",
        )
        header = next(
            (
                i
                for i, (y, z) in enumerate(lines)
                if self.line(im, (19, y - 4, 113, z + 4)) == "干员信息"
            ),
            None,
        )
        require(header is not None, f"{label} 未找到干员信息。")
        staff = []
        for y, z in lines[header + 1 :]:
            text = self.line(im, (19, y - 4, 179, z + 4), 0.89)
            m = re.fullmatch(r"(.+?)([0-9]{1,2})/24", text)
            if not m or m[1] not in roster or int(m[2]) > 24:
                # The game scrolls names in a five-character viewport. Keep only
                # unique long fragments when neither crop contains the whole name.
                alternatives = {
                    self.line(im, (x, y - 5, right, z + 5), 0.92)
                    for x, right in [(19, 121), (22, 106), (19, 94), (22, 94)]
                }
                names = {
                    n for n in roster if game_label(n) in {game_label(v) for v in alternatives}
                }
                if not names and "子" in alternatives and "孑" in roster and "子" not in roster:
                    # Distinguish 孑 from 子 by the upward slope of the cross stroke.
                    glyph = grey[y * 2 : z * 2, 44:75] < 130
                    left, right = self.np.where(glyph[:, 2:6])[0], self.np.where(glyph[:, 24:28])[0]

                    def middle(a, height):
                        return a[(a > height * 0.31) & (a < height * 0.75)]

                    lrows, rrows = middle(left, len(glyph)), middle(right, len(glyph))
                    if len(lrows) and len(rrows) and lrows.mean() - rrows.mean() > 3:
                        names.add("孑")
                if not names:
                    alternatives.update(
                        self.line(im, (19, y - 4, end, z + 4), 0.9) for end in (85, 89, 92)
                    )
                    fragments = {
                        v for v in alternatives if re.fullmatch(r"[\u4e00-\u9fff]{4,5}", v)
                    }
                    names = {n for n in roster if len(n) > 5 and any(v in n for v in fragments)}
                require(len(names) == 1, f"{label} 干员名称不唯一，请复查。")
                name = names.pop()
                value = self.line(im, (121, y - 5, 183, z + 5), 0.9)
                require(
                    name in roster and re.fullmatch(r"(?:[0-9]|1[0-9]|2[0-4])/24", value),
                    f"{label} 姓名或心情待核对。",
                )
                mood = int(value[:-3])
            else:
                name, mood = m[1], int(m[2])
            staff.append({"name": name, "mood": mood, "duty": ""})
        require(len({r["name"] for r in staff}) == len(staff), "同一房间内识别到重名。")
        top = self.cards(im)[label][0]
        badges = [
            (grey[2 * (top + 84) : 2 * (top + 95), 2 * x : 2 * (x + 15)] > 226).mean()
            for x in (473, 557, 641, 725, 809)
        ]
        require(
            all(p > 0.36 or p < 0.21 for p in badges)
            and sum(p > 0.36 for p in badges) == len(staff),
            f"{label} 头像数与在岗名单不一致。",
        )
        return staff

    def roster_card(self, im, x, y, roster):
        # Ignore the diagonal English watermark. A shorter substring of a longer
        # Chinese name is never sufficient to identify an operator.
        results = set()
        for left, right, pad in ((-48, 49, 12), (-47, 47, 11), (-44, 50, 10)):
            raw = self.line(im, (x + left, y - pad, x + right, y + pad), 0.83)
            raw = re.sub(r"^[ROHDEISLATN]+(?=[\u4e00-\u9fff]|12F$)", "", raw)
            if raw in roster:
                results.add(raw)
            elif raw == "子" and "孑" in roster and "子" not in roster:
                results.add("孑")
            elif raw == "GALLUS2" and "GALLUS²" in roster:
                results.add("GALLUS²")
            if results:
                break
        return next(iter(results), "")

    def room_picker(self, im, label, product, roster, capacity):
        require(self.line(im, (13, 67, 153, 99)) == label, f"选人页与 {label} 不符。")
        if product:
            require(self.line(im, (211, 67, 280, 99)) == product, f"{label} 选人页配方不符。")
        if capacity > 1:
            require(self.line(im, (331, 494, 432, 524)) == "清空选择", "未找到多选栏。")
        buttons = [
            x
            for x, rect in ((884, (852, 490, 925, 525)), (824, (787, 491, 863, 523)))
            if self.line(im, rect, 0.92) == "确认"
        ]
        require(len(buttons) == 1, "无法核对选人确认按钮。")
        active = set()
        cards = {}
        available = set()
        for y in (251, 461):
            for x in (361, 470, 579, 687, 795, 903):
                if x == 903 and buttons[0] == 824:
                    continue
                r, g, b = (
                    crop(im, (x - 28, y - 194, x + 28, y - 190)).resize((1, 1)).getpixel((0, 0))
                )
                selected = b > r + 125 and g > r + 85
                name = self.roster_card(im, x, y, roster)
                if selected:
                    require(name, f"{label} 未能识别已选干员。")
                    active.add(name)
                if name:
                    require(name not in cards, f"{label} 选人栏疑似重名。")
                    cards[name] = (x, y - 85)
                    badge = crop(im, (x - 44, y - 192, x + 10, y - 175)).convert("L")
                    if (self.np.asarray(badge) < 153).mean() < 0.39:
                        available.add(name)
        return buttons[0], cards, active, available

    def verify_choice(self, im, name):
        seen = self.line(im, (17, 113, 129, 145), 0.91)
        mood = self.line(im, (222, 113, 279, 145), 0.9)
        require(
            game_label(seen) == game_label(name)
            and re.fullmatch(r"(?:[0-9]|1[0-9]|2[0-4])/24", mood),
            "候选姓名或心情无法核对，停止提交。",
        )
        skill = self.line(im, (42, 164, 195, 192), 0.86)
        return {"name": name, "mood": int(mood[:-3]), "skill": skill}

    def efficiency(self, im, label):
        if not label.startswith(("控制中枢", "贸易站", "制造站", "发电站", "宿舍")):
            return None
        value = self.line(im, (218, 312, 269, 336), 0.90)
        if re.fullmatch(r"[+\-]?[0-9]+(?:\.[0-9]+)?%?", value):
            return value
        return None

    def picker(self, im):
        require(
            self.line(im, (13, 67, 153, 99)) == "控制中枢"
            and self.line(im, (331, 494, 432, 524)) == "清空选择",
            "请核对中枢选择页面。",
        )
        buttons = [
            x
            for x, rect in ((884, (852, 490, 925, 525)), (824, (787, 491, 863, 523)))
            if self.line(im, rect, 0.92) == "确认"
        ]
        require(len(buttons) == 1, "未识别到唯一确认按钮。")
        cards = {}
        active = set()
        for y in (251, 461):
            for x in (361, 470, 579, 687, 795, 903):
                if x == 903 and buttons[0] == 824:
                    continue
                name = self.line(im, (x - 47, y - 11, x + 47, y + 12), 0.90)
                # Diagonal RHODES ISLAND watermark behind a selected short name.
                if (
                    name.endswith("12F")
                    and self.line(im, (x + 8, y - 11, x + 47, y + 12), 0.92) == "12F"
                ):
                    name = "12F"
                r, g, b = (
                    crop(im, (x - 28, y - 194, x + 28, y - 190)).resize((1, 1)).getpixel((0, 0))
                )
                selected = b > r + 125 and g > r + 85
                if selected:
                    require(name, "无法核对已选中的干员。")
                    active.add(name)
                if name:
                    require(name not in cards, "存在同名候选。")
                    cards[name] = (x, y - 85)
        return buttons[0], cards, active

    def candidate(self, im, name):
        mood = self.line(im, (222, 113, 279, 145), 0.9)
        require(
            self.line(im, (17, 113, 117, 145), 0.92) == name
            and re.fullmatch(r"(?:[5-9]|1[0-9]|2[0-4])/24", mood),
            "待上岗人员姓名或剩余心情未通过核对。",
        )
        return int(mood[:-3])
