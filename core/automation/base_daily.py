"""One scoped RIIC pass under the active Autopilot lock, budget and claim journal."""

from __future__ import annotations

import hashlib
import json
import time
from importlib.util import find_spec
from pathlib import Path

from core.adapters.emulator import EmulatorError
from core.automation import base_policy
from core.automation.riic_day import DaySession
from core.automation.riic_screen import require
from core.automation.riic_watch import validate_ready
from core.automation.session import ActionBlocked, Frame, LiveSession
from core.automation.vision import run_windows_ocr
from core.planners.monthly_card import game_date
from core.planners.riic_review import skills
from core.services import riic_field, skland
from core.services.accounts import read_account_snapshot
from core.services.overview import resolve_account_dir


def local_roster(account, data):
    """Use only this character's saved layout and operator export. Never synchronize."""
    state = skland.Skland().status(account, data)
    if not state["linked"] or state["revision"] != skland.scope(account):
        raise ValueError("请先关联本号森空岛并读取基建布局。")
    meta, box = read_account_snapshot(account.id, resolve_account_dir(account, data))
    if meta["box"]["source"] != "maa_export":
        raise ValueError("需要本号已导入的干员明细。")
    return state["snapshot"], box


def inputs(account, data, step, *, linked=False):
    if tuple(account.emulator.expected_resolution) != (1920, 1080):
        raise ValueError("日常基建操作需 1920×1080 横屏。")
    if not account.maa_dir:
        raise ValueError("请为本号指定独立 MAA 目录。")
    if not all(find_spec(name) for name in ("numpy", "onnxruntime")):
        raise ValueError("缺少本地基建识别组件，请安装项目的 riic 依赖。")
    digest = hashlib.sha256()
    folder = Path(account.maa_dir) / "resource/PaddleOCR/rec"
    for name in ("inference.onnx", "keys.txt"):
        try:
            path = folder / name
            if not 0 < path.stat().st_size <= 128 * 1024 * 1024:
                raise ValueError
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
        except (OSError, ValueError) as exc:
            raise ValueError(f"本号 MAA 识别资源缺失或异常，请核对 {name}。") from exc
    p = account.autopilot.daily
    snapshot, box, roster, templates, total = None, {}, {}, {}, 0
    income = linked and step in ("base_collect", "base_drone") and p.growth_income
    if income or step == "base_shift" or (step == "base_collect" and p.deliver_orders):
        try:
            snapshot, box = local_roster(account, data)
            if linked and p.growth_multi:
                from core.services.base_income import current_layout

                snapshot = current_layout(account, data, snapshot)
            roster = skills(box)
            total = validate_ready(snapshot, roster)
            # Bind the reviewed roster and layout, never credentials or live requests.
            basis = snapshot
            if linked:
                # A linked shift changes occupants and morale. Bind the layout,
                # assigned recipes, roster and character, then rescan each room.
                basis = [
                    skland.scope(account), snapshot["chars"],
                    [[r["slot"], r["kind"], r["level"], "" if p.growth_multi else r.get("product", "")]
                     for r in snapshot["rooms"]],
                ]
            digest.update(json.dumps([basis, box], sort_keys=True, ensure_ascii=False).encode())
        except (KeyError, TypeError, OSError, skland.LinkError, ActionBlocked) as exc:
            raise ValueError("无法核实本号本地布局或干员明细，请先检查基建经营中心。") from exc
    if income:
        from core.automation.income_live import controls

        key, templates = controls(account.maa_dir, p)
        digest.update(key.encode())
    elif step in ("base_drone", "base_clue"):
        from core.automation.base_special import load_controls

        key, templates = load_controls(account.maa_dir, step, p.drone_product)
        digest.update(key.encode())
    return digest.hexdigest(), snapshot, box, roster, templates, total


class DailyBase(DaySession):
    """Reuse the verified room picker. All writes go through LiveSession.begin."""

    linked = False

    def __init__(self, live: LiveSession):
        self.live = live
        self.policy = live.account.autopilot.daily
        self.day = game_date()
        self.period = live.base_period
        data = live.ledger.data_dir
        key, self.snapshot, self.box, self.roster, self.templates, _ = inputs(
            live.account, data, live.step, linked=self.linked
        )
        require(key == live.daily_digest, "基建模型、模板、布局或干员档案已变化，请重新演练。")
        self.usage = live.ledger.daily_usage(live.account, self.day)["base"]
        super().__init__(live.account, data, live.guard, self.check_plan, adapter=live.adapter)
        self.ledger = live.ledger

    def check_plan(self):
        self.live.authorize()
        if self.live.recovery:
            self.live.check()
        require(
            game_date() == self.day
            and (
                self.live.step not in ("base_shift", "base_collect")
                or base_policy.period() == self.period
            ),
            "已跨基建班次或游戏日，请重新演练。",
        )

    def capture(self, tag="screen"):
        recovery = self.live.recovery
        if not recovery:
            return super().capture(tag)
        while True:
            try:
                image = super().capture(tag)
            except EmulatorError as exc:
                self.live.read_error(exc)
            lines = run_windows_ocr(image) if recovery.settings.reconnect else []
            if not recovery.observe(self.live, Frame(image, lines)):
                return image
            self.live.wait(2)

    def claim(self, kind, target, facts):
        self.check()
        require(self.identified and not self.token, "未核实基建身份或有待核实动作。")
        step = self.live.step
        if kind == "riic_shift":
            require(step == "base_shift", "未授权换班。")
            kind = "shift"
            facts = {**facts, "full": self.full}
        elif kind in base_policy.SUPPLY:
            require(step == "base_collect", "未授权收取。")
            if kind == "orders":
                facts = {**facts, "trade_checked": self.trade_ready >= facts["count"]}
        self.live.begin(
            target,
            {
                **facts,
                "kind": kind,
                "period": self.period,
                "game_day": self.day,
                "templates": self.live.daily_digest,
            },
        )
        self.token = self.live.pending_id
        # Re-read the exact action on BaseSession's final fresh capture.
        # The surrounding facility/background can stay unchanged while a
        # selection, notification count or balance changes.
        if kind in base_policy.SUPPLY:

            def check_collect(now, x, y):
                require(
                    y == 521
                    and self.entry(now, kind) == (x, facts["count"])
                    and self.money(now) == facts["money"],
                    "收取前待办或余额变化，请核对。",
                )

            self.validate_commit = check_collect
        if step == "base_shift":

            def check_shift(now, x, y):
                product, limit = self.selection
                button, _, active, _ = self.reader.room_picker(
                    now, target, product, self.roster, limit
                )
                require(
                    (x, y) == (button, 508) and active == set(facts["plan"]),
                    "确认前房间或已选名单变化，请核对。",
                )

            self.validate_commit = check_shift
            riic_field.store(
                self.data,
                self.account,
                skland.scope(self.account),
                {"changed_at": int(time.time())},
            )

    def verified(self, kind, facts):
        self.check()
        self.live.verified({**facts, "kind": "shift" if kind == "riic_shift" else kind})
        self.token = None
        self.usage = self.ledger.daily_usage(self.account, self.day)["base"]

    def staff_room(self, im, label, row, staff, roster):
        if not self.live.remaining or (
            label in self.usage["rooms"] and not getattr(self, "restoring", lambda _: False)(label)
        ):
            return im, staff
        self.selection = (self.reader.cards(im)[label][1], row["limit"])
        return super().staff_room(im, label, row, staff, roster)

    def rotation(self, im):
        im, baseline = self.scan(im, self.snapshot, self.roster)
        self.prepare(self.snapshot, baseline, self.box, self.policy.full_rotation)
        im, duty = self.run_round(im, self.snapshot, self.roster)
        im, final = self.scan(im, self.snapshot, self.roster)

        def teams(observation):
            return {r["slot"]: {op["name"] for op in r["staff"]} for r in observation["rooms"]}

        require(teams(duty) == teams(final), "换班后全站复扫与逐间回读不一致，请核对在岗名单。")
        self.leave(im)
        merged = riic_field.merge(self.snapshot, final, int(time.time()), skland.FRESH)
        require(merged.get("field_at") == final["at"], "复扫名单无法匹配本号布局，未更新在岗资料。")
        riic_field.store(self.data, self.account, skland.scope(self.account), final)
        skipped = sum("skip" in change for change in self.changes)
        note = "提交额度已用完，部分房间可能未调整。" if not self.live.remaining else ""
        return f"已复扫 {len(final['rooms'])} 间，核实换班 {self.live.verified_count} 间，缺合适候选跳过 {skipped} 间。{note}"

    def production(self, im):
        actions = []
        if self.policy.deliver_orders and "orders" not in self.usage["supply"]:
            im, _ = self.scan(im, self.snapshot, self.roster)
        for kind in ("harvest", "orders"):
            if not self.live.remaining or (kind == "orders" and not self.policy.deliver_orders):
                break
            if kind in self.usage["supply"]:
                continue
            self.reader.base(im)
            try:
                self.bell(im, False)
            except ActionBlocked:
                break
            im = self.notices(im)
            if self.entry(im, kind):
                im = self.collect(im, kind)
                actions.append("制造站收货" if kind == "harvest" else "龙门商法交付")
            else:
                im = self.close_notices(im)
        self.leave(im)
        return (
            "已核实" + "、".join(actions) + "。"
            if actions
            else "未发现可核实的已授权待办，未提交。"
        )


def execute_base(live: LiveSession) -> str:
    from core.automation.base_special import clues, drone

    try:
        base = DailyBase(live)
        live.home()
        im = base.enter()
        if live.step == "base_shift":
            return base.rotation(im)
        if live.step == "base_collect":
            return base.production(im)
        return (drone if live.step == "base_drone" else clues)(base)
    except (OSError, ValueError) as exc:
        raise ActionBlocked(str(exc)) from exc
