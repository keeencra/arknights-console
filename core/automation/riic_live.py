"""Bound, opt-in RIIC operations. No device discovery, startup, auto-fill or drone input."""

from __future__ import annotations

import re
import time
from pathlib import Path

from PIL import ImageChops, ImageStat

from core.adapters.emulator import ARKNIGHTS_PACKAGES, create_emulator_adapter
from core.adapters.maa_runner import _maa_is_running, detect_active_external_lock
from core.automation.ledger import Ledger
from core.automation.riic_screen import BaseReader, crop, require
from core.automation.session import ActionBlocked
from core.planners.riic_adjust import _layout
from core.planners.riic_review import ROOMS


class BaseSession:
    """Caller holds exclusive_run for the complete sequence, including the return home."""

    def __init__(
        self, account, data, guard, authorize, observer=None, invalidate=None, *, adapter=None
    ):
        self.account, self.guard = account, guard
        self.authorize, self.observer = authorize, observer
        self.invalidate = invalidate
        self.serial = account.emulator.adb_endpoint
        self.uid = account.autopilot.expected_uid
        self.ledger = Ledger(data)
        self.data = data
        self.token = None
        self.validate_commit = None
        self.events = []
        self.identified = False
        self.inputs = 0
        self.next_check = 0
        guard.assert_can_apply()
        require(
            account.enabled
            and self.uid
            and self.serial
            and account.maa_dir
            and account.server in ARKNIGHTS_PACKAGES
            and tuple(account.emulator.expected_resolution) == (1920, 1080),
            "请核对已绑定的单个设备、UID、MAA 和 1920×1080 分辨率。",
        )
        require(not self.ledger.pending(), "上次操作待核实，禁止重放。")
        self.reader = BaseReader(account.maa_dir)
        self.device = adapter if adapter is not None else create_emulator_adapter(account.emulator)
        require(self.device, "没有可用设备。")
        self.device.stop_signal = guard.emergency_stop
        self.check()

    def check(self):
        self.guard.assert_can_apply()
        self.authorize()
        require(
            not detect_active_external_lock(self.guard.safety.external_lock_paths),
            "检测到外部任务锁。",
        )
        if time.monotonic() >= self.next_check:
            require(
                not _maa_is_running(Path(self.account.maa_dir).resolve() / "MAA.exe"),
                "本号 MAA 正在运行，请勿同时操作。",
            )
            self.next_check = time.monotonic() + 10
        require(
            self.device.bound_serial() == self.serial
            and self.device.foreground_package() == ARKNIGHTS_PACKAGES[self.account.server],
            "设备或游戏前台发生变化。",
        )
        self.guard.emergency_stop.check()

    def wait(self, delay):
        if self.guard.emergency_stop.wait(delay):
            self.guard.emergency_stop.check()

    def capture(self, tag="screen"):
        self.check()
        im = self.device.capture_screen().convert("RGB")
        require(im.size == (1920, 1080), "屏幕尺寸发生变化。")
        if self.observer:
            self.observer(tag, im)
        return im

    def touch(self, im, x, y, delay=0.58, *, swipe=None, tag="screen"):
        require(
            self.identified and self.inputs < 150 and 0 < x < 960 and 0 < y < 540,
            "未确认身份或本轮操作次数已达上限。",
        )
        now = self.capture(None)
        if self.validate_commit:
            self.validate_commit(now, x, y)
            self.validate_commit = None
        whole = ImageChops.difference(im.resize((120, 68)), now.resize((120, 68)))
        rect = (x - 16, y - 9, x + 16, y + 9)
        local = ImageChops.difference(crop(im, rect), crop(now, rect))
        require(
            max(ImageStat.Stat(whole).mean) < 13 and max(ImageStat.Stat(local).mean) < 39,
            "点击前画面或目标已变化，已停止。",
        )
        self.check()
        self.inputs += 1
        if swipe:
            x2, y2, duration = swipe
            self.device.swipe_px(x * 2, y * 2, x2 * 2, y2 * 2, duration)
        else:
            self.device.tap_px(x * 2, y * 2)
        self.wait(delay)
        return self.capture(tag)

    def enter(self):
        for _ in range(2):
            im = self.capture("home")
            require(self.reader.home(im, self.uid), "须停在本号游戏首页，并能读取完整 UID。")
        self.identified = True
        im = self.touch(im, 737, 450, 3.6, tag="base")
        self.drones = self.reader.base(im)
        return im

    def leave(self, im):
        after = self.reader.base(im)
        require(after[1] == self.drones[1] and after[0] >= self.drones[0], "无人机余量异常。")
        im = self.touch(im, 36, 29, 0.65)
        if self.reader.line(im, (354, 207, 600, 240)).startswith("是否确认离开罗德岛基建"):
            im = self.touch(im, 635, 370, 2.6, tag="returned")
        for _ in range(5):
            if self.reader.home(im, self.uid):
                break
            self.wait(1.5)
            im = self.capture("returned")
        require(self.reader.home(im, self.uid), "请核实已回到本号首页。")
        self.identified = False
        return after

    def claim(self, kind, target, facts):
        self.check()
        require(self.identified and not self.token, "有操作待核实。")
        if self.invalidate:
            self.invalidate()
        self.token = self.ledger.claim(self.account, kind, target, facts)
        self.guard.record_audit(kind, mode="live", outcome="pending", detail={"id": self.token})

    def verified(self, kind, facts):
        self.check()
        self.ledger.close(self.token, "verified", facts)
        self.events.append({"action": kind, **facts})
        self.guard.record_audit(kind, mode="live", outcome="verified", detail={"id": self.token})
        self.token = None

    def overview(self, im):
        self.reader.base(im)
        im = self.touch(im, 86, 90, 0.85, tag="overview")
        require("控制中枢" in self.reader.cards(im), "请从进驻总览顶部开始。")
        return im

    def back(self, im):
        self.reader.cards(im)
        im = self.touch(im, 36, 29, 0.95, tag="base")
        self.reader.base(im)
        return im

    def notices(self, im):
        self.reader.base(im)
        return self.touch(im, 903, self.bell(im, False), 0.9, tag="notices")

    def bell(self, im, opened):
        found = []
        for y in (70, 106):
            rect = (897, y - 5, 905, y + 5) if opened else (912, y + 11, 951, y + 15)
            r, g, b = crop(im, rect).resize((1, 1)).getpixel((0, 0))
            if (
                b > r + 60
                and g > r + 50
                and b > 160
                and re.fullmatch(r"[0-9]{1,3}", self.reader.line(im, (921, y - 14, 957, y + 14)))
            ):
                found.append(y)
        require(len(found) == 1, "未看到唯一的蓝色基建通知。")
        return found[0]

    def scan(self, base, snapshot, roster, *, visit=None):
        layout, _, _ = _layout(snapshot)
        expected = {}
        for kind, group in layout.items():
            for j, row in enumerate(group, 1):
                label = ROOMS[kind][0] + (
                    str(j) if kind in ("dormitory", "manufacture", "trading", "power") else ""
                )
                expected[label] = row
        started = int(time.time())
        im = self.overview(base)
        seen = {}
        for dorm in (False, True):
            if dorm:
                require(self.reader.line(im, (831, 14, 910, 49)) == "非工作区", "未找到宿舍页签。")
                im = self.touch(im, 855, 29, 0.85)
            wanted = {k for k in expected if k.startswith("宿舍") == dorm}
            count = self.reader.line(im, (38, 120, 259, 169))
            require(re.fullmatch(r"[0-9]{1,3}/[0-9]{1,3}", count), "未能识别进驻总人数。")
            for page in range(9):
                cards = self.reader.cards(im)
                require(
                    not (cards.keys() - expected.keys()), "游戏设施与森空岛布局不同，暂停调整。"
                )
                for label, (y, product) in cards.items():
                    if label in seen or label not in wanted:
                        continue
                    row = expected[label]
                    if row["product"]:
                        labels = {
                            "Pure Gold": {"贵金属"},
                            "Battle Record": {"作战记录"},
                            "LMD": {"龙门商法"},
                        }
                        if row["product"] == "F_ASC":
                            labels["F_ASC"] = {
                                "芯片",
                                "双芯片",
                                "芯片类",
                                snapshot["_chip_slots"][row["slot"]],
                            }
                        require(
                            product in labels[row["product"]],
                            f"{label} 产物与布局不一致，请核对。",
                        )
                    im = self.touch(im, 367, y + 29, 0.55, tag=label)
                    new_y, confirmed = self.reader.cards(im).get(label, (-999, None))
                    require(abs(new_y - y) <= 3 and confirmed == product, "房间位置发生变化。")
                    try:
                        staff = self.reader.detail(im, label, roster)
                    except ActionBlocked:
                        self.wait(0.62)
                        im = self.capture(label)
                        require(label in self.reader.cards(im), "进驻页面已变化。")
                        staff = self.reader.detail(im, label, roster)
                    require(len(staff) <= row["limit"], f"{label} 超过已知工位。")
                    if visit:
                        im, staff = visit(im, label, row, staff, roster)
                        require(len(staff) <= row["limit"], f"{label} 换班后超过工位。")
                    seen[label] = {
                        "label": label,
                        "efficiency": self.reader.efficiency(im, label),
                        "slot": row["slot"],
                        "staff": staff,
                        "level": row["level"],
                        "product": row["product"],
                    }
                if wanted <= seen.keys():
                    break
                require(page < 8, "部分房间未识别，不能使用不完整名单。")
                im = self.touch(im, 798, 395, 1.7, swipe=(797, 238, 610))
            require(wanted <= seen.keys(), "房间未完整识别。")
            # The work total includes non-scheduled rooms such as the workshop.
            # Each scheduled room is checked against its individual portrait badges.
            actual = sum(len(seen[k]["staff"]) for k in wanted)
            reported = int(count.split("/")[0])
            require(
                (
                    actual <= int(count.split("/")[1])
                    if visit
                    else actual == reported
                    if dorm
                    else actual <= reported
                ),
                "名单与进驻总人数不一致，暂停使用本次结果。",
            )
        names = [p["name"] for r in seen.values() for p in r["staff"]]
        require(
            len(set(names)) == len(names) and names and len(seen) == len(expected),
            "名单不完整或有重复。",
        )
        observation = {
            "at": started,
            "rooms": list(seen.values()),
            "drones": self.reader.base(base),
        }
        self.set_field(observation)
        self.trade_ready = len(layout["trading"])
        return self.back(im), observation

    def set_field(self, observation):
        self.field = {r["label"]: [p["name"] for p in r["staff"]] for r in observation["rooms"]}
        self.field_at = observation["at"]

    def money(self, im):
        text = self.reader.line(im, (864, 16, 955, 39), 0.93)
        require(re.fullmatch(r"[0-9]{1,9}", text), "未识别到龙门币余额。")
        return int(text)

    def menu(self, im):
        return self.reader.line(im, (36, 509, 110, 533)) == "待办事项"

    def entry(self, im, kind):
        require(self.menu(im) and kind in ("harvest", "orders"), "请核对基建待办事项。")
        title, verb = {"harvest": ("可收获", "收获"), "orders": ("订单交付", "交付")}[kind]
        for x in (190, 310):
            if self.reader.line(im, (x - 38, 509, x + 38, 536), 0.91) == title:
                count = self.reader.line(im, (x - 45, 488, x + 42, 509), 0.9)
                match = re.fullmatch(r"([1-9])点击全部" + verb, count)
                require(match, "待办数量或操作名称无法确认。")
                return x, int(match[1])
        return None

    def close_notices(self, im):
        if self.menu(im):
            im = self.touch(im, 903, self.bell(im, True), 1.25, tag="base")
        self.reader.base(im)
        return im

    def collect(self, im, kind):
        require(not self.token, "有收取动作待核实。")
        entry = self.entry(im, kind)
        require(entry, "未看到对应的收取入口，未提交。")
        x, count = entry
        if kind == "orders":
            require(
                getattr(self, "trade_ready", 0) >= count
                and 0 <= time.time() - self.field_at <= 900,
                "本轮尚未逐站核对龙门商法，禁止批量交付。",
            )
        before = {"count": count, "money": self.money(im)}
        self.claim(kind, "制造站" if kind == "harvest" else "龙门商法", before)
        im = self.touch(im, x, 521, 2.3, tag=kind)
        self.verify_collection(im, kind, before)
        # Receipt overlays cover the bell until the toast finishes animating.
        self.wait(2)
        im = self.capture("receipt-cleared")
        return self.close_notices(im)

    def verify_collection(self, im, kind, before):
        require(
            self.token and self.menu(im) and not self.entry(im, kind), "收取结果待核实，请勿重放。"
        )
        money = self.money(im)
        require(
            money > before["money"] if kind == "orders" else money == before["money"],
            "余额变化不符，勿重复交付。",
        )
        facts = {**before, "after": money}
        if kind == "orders":
            require(
                self.reader.line(im, (776, 69, 889, 98)) == "龙门币已收款",
                "未看到收款回执，请核对后再继续。",
            )
            facts["income"] = money - before["money"]
        if kind == "harvest":
            notices = [self.reader.line(im, (776, y - 13, 956, y + 14)) for y in (84, 176, 268)]
            require(
                any(
                    re.match(r"^(?:赤金|(?:基础|初级|中级|高级)作战记录)完成制造", row)
                    or row == "制造站已自动补货"
                    for row in notices
                ),
                "游戏未显示制造收货回执，待核实。",
            )
            facts["notices"] = notices
        self.verified(kind, facts)

    def control(self, im, roster):
        y, _ = self.reader.cards(im).get("控制中枢", (-999, ""))
        require(85 <= y <= 100, "未定位到中枢。")
        im = self.touch(im, 367, y + 29, 0.65, tag="control")
        staff = self.reader.detail(im, "控制中枢", roster)
        require(staff and min(op["mood"] for op in staff) >= 5, "中枢在岗心情低，请先调整排班。")
        return im, [op["name"] for op in staff]

    def choose(self, im, old, crew):
        button, cards, active = self.reader.picker(im)
        require(
            active == set(old) and set(crew) <= cards.keys(), "中枢在岗或候选未全部显示，未提交。"
        )
        for name in [n for n in old if n not in crew] + [n for n in crew if n not in old]:
            require(name in cards, "候选已变化。")
            im = self.touch(im, *cards[name], 0.55, tag="select")
            if name in crew:
                self.reader.candidate(im, name)
            desired = active ^ {name}
            button, cards, active = self.reader.picker(im)
            require(active == desired, "选中状态变化异常，未提交。")
        require(active == set(crew), "确认前名单不符。")
        return im, button

    def rotate(self, im, crews, interval, roster):
        require(2 <= len(crews) <= 4 and 15 <= interval <= 300, "连续测试参数无效。")
        require(
            0 <= time.time() - self.field_at <= 900 and not self.token, "请先重新核对在岗人员。"
        )
        old = self.field["控制中枢"]
        reserved = {n for k, names in self.field.items() if k != "控制中枢" for n in names}
        previous = old
        for crew in crews:
            require(
                0 < len(crew) == len(set(crew)) == len(old)
                and set(crew) != set(previous)
                and not reserved.intersection(crew)
                and set(crew) <= roster.keys(),
                "每班须保留中枢人数、换人且不抽调其他房间。",
            )
            previous = crew
        im = self.overview(im)
        for i, crew in enumerate(crews):
            if i:
                self.wait(interval)
                im = self.capture("interval")
            im, actual = self.control(im, roster)
            require(set(actual) == set(old), "中枢名单已变化，停止后续班次。")
            im = self.touch(im, 506, 140, 0.85, tag="picker")
            im, button = self.choose(im, old, crew)
            self.claim("rotate", "控制中枢", {"before": old, "plan": crew, "number": i + 1})
            im = self.touch(im, button, 508, 1.55, tag="submit")
            im, actual = self.control(im, roster)
            require(set(actual) == set(crew), "未验证换班结果，禁止继续。")
            self.verified("rotate", {"before": old, "after": actual, "number": i + 1})
            old = actual
            self.field["控制中枢"] = actual
        return self.back(im)
