"""Bounded full-base run. No system tasks, implicit restart, or missed-tick replay."""

from __future__ import annotations

import json
import time
from contextlib import nullcontext
from pathlib import Path
from threading import Event, Lock

from pydantic import RootModel

from core.automation.ledger import Ledger, exclusive_run
from core.automation.riic_day import DaySession, linkage
from core.automation.riic_screen import require
from core.automation.safety import SafetyViolationError
from core.planners.riic_adjust import _layout
from core.planners.riic_review import skills
from core.services import riic_field, skland
from core.services.local_files import checked_path, save_model

DAY = 86400
_report_lock = Lock()
OFFSETS = (*range(0, DAY, 7200), DAY - 1200)


def report_path(data, acc):
    return checked_path(data, f"private/riic-day-{skland.scope(acc)}.json")


def read_report(data, acc):
    with _report_lock:
        path = report_path(data, acc)
        if path.is_file() and path.stat().st_size < 2097152:
            return json.loads(path.read_bytes())
    return None


def needs_relief(observed):
    return any(
        op["mood"] < 5
        for room in observed["rooms"]
        if not room["label"].startswith("宿舍")
        for op in room["staff"]
    )


def validate_ready(snap, roster):
    require(snap and roster, "需关联森空岛并导入干员明细。")
    layout, _, _ = _layout(snap)
    require(layout.get("dormitory"), "未识别到可用宿舍。")
    return sum(len(rooms) for rooms in layout.values())


def once(account, data, box, sky, guard, authorize, full, record, observer=None):
    revision = skland.scope(account)
    authorize()
    require(not Ledger(data).pending(), "有操作未核实，不能继续。")
    state = sky.status(account, data)
    require(state["linked"] and state["revision"] == revision, "森空岛绑定已变化。")
    try:
        sky.action([account], data, "refresh", revision=revision)
    except skland.LinkError:
        record["cloud_warning"] = "云端未能刷新，按本号已知布局逐间实机复核。"
    state = sky.status(account, data)
    snapshot = state["snapshot"]
    roster = skills(box)
    validate_ready(snapshot, roster)
    record["production_at"] = snapshot.get("riic_ts")

    def invalidate():
        riic_field.store(data, account, revision, {"changed_at": int(time.time())})

    client = DaySession(account, data, guard, authorize, observer, invalidate)
    record["events"] = client.events
    im = client.enter()
    record["before"] = client.drones
    im, before = client.scan(im, snapshot, roster)
    client.prepare(snapshot, before, box, full)
    record["supply_checks"] = client.supplies
    record["initial"] = linkage(before, roster, client.counts)
    im = client.supply(im)
    if (
        full
        or needs_relief(before)
        or any(
            v < 5
            for n, v in client.cloud_moods.items()
            if any(
                n in team for label, team in client.field.items() if not label.startswith("宿舍")
            )
        )
    ):
        record["changes"] = client.changes
        record["trading_before"] = client.trading_before
        im, duty = client.run_round(im, snapshot, roster)
        im, observed = client.scan(im, snapshot, roster)

        def teams(obs):
            return {r["slot"]: {p["name"] for p in r["staff"]} for r in obs["rooms"]}

        require(teams(duty) == teams(observed), "换班后复扫不一致，后续轮次暂停。")
    else:
        observed = before
    record["after"] = client.leave(im)
    record["observed"] = observed
    record["linkage"] = linkage(observed, roster, client.counts)
    merged = riic_field.merge(snapshot, observed, int(time.time()), skland.FRESH)
    require(merged.get("field_at") == observed["at"], "扫描未能匹配本号快照。")
    riic_field.store(data, account, revision, observed)


class DayRun:
    def __init__(
        self,
        account,
        data,
        box,
        sky,
        guard,
        authorize,
        *,
        observer=None,
        check_cycle=None,
        access=nullcontext,
    ):
        self.account = account
        self.data = Path(data)
        self.box = box
        self.sky = sky
        self.guard = guard
        self.authorize = authorize
        self.access = access
        self.ready = Event()
        self.observer = observer
        self.check_cycle = check_cycle
        self.stop = Event()
        self.path = report_path(self.data, account)
        self.report = {
            "account_id": account.id,
            "revision": skland.scope(account),
            "state": "starting",
            "drones": False,
            "cycles": [],
        }

    def save(self, **extra):
        self.report.update(**extra, updated_at=int(time.time()))
        # A concurrent Windows reader may briefly block atomic replacement.
        # Only retry saving the report, never the game interaction.
        with _report_lock:
            for attempt in range(4):
                try:
                    save_model(self.path, RootModel[dict](self.report))
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05 * (attempt + 1))

    def check(self):
        if self.stop.is_set():
            raise SafetyViolationError("本次测试已停止。")
        self.guard.assert_can_apply()
        self.authorize()

    def authorize_input(self):
        self.check()
        require(time.time() < self.end and time.monotonic() < self.limit, "已到本次授权截止时间。")

    def wait_until(self, stamp):
        while True:
            self.check()
            delay = min(stamp - time.time(), self.limit - time.monotonic())
            if delay <= 0:
                return
            self.stop.wait(min(delay, 5))

    def run(self, *, first=None):
        # A supervised opening pass may hand over a verified first cycle, never
        # a partially applied one. This is not exposed by the HTTP interface.
        now = int(time.time())
        started = now if first is None else first["at"]
        if first is not None:
            require(
                first["index"] == 1
                and first["full"]
                and started <= first["verified_at"] <= now
                and first["revision"] == skland.scope(self.account)
                and 0 <= now - started < 3600
                and first["before"][0] <= first["after"][0]
                and first["observed"]["rooms"],
                "首轮实测记录不完整或角色不符。",
            )
            self.report["cycles"].append(first)
        self.end = started + DAY
        self.limit = time.monotonic() + self.end - now
        with exclusive_run([self.account], self.data):
            self.check()
            require(not Ledger(self.data).pending(), "当前有结果待核实，无法启动。")
            self.save(state="running", started=started, ends=self.end)
            try:
                for i, offset in enumerate(OFFSETS):
                    if first is not None and i == 0:
                        continue
                    target = started + offset
                    self.save(state="waiting", next_at=target)
                    self.wait_until(target)
                    self.authorize_input()
                    require(time.time() - target < 600, "已错过巡检窗口，停止补跑。")
                    if self.check_cycle:
                        self.check_cycle()
                    record = {
                        "index": i + 1,
                        "scheduled": target,
                        "at": int(time.time()),
                        "full": offset % 28800 == 0,
                    }
                    self.report["cycles"].append(record)
                    self.save(state="running", next_at=None)
                    if i == 0 and self.access != nullcontext:
                        require(self.ready.wait(15), "未确认客户端启动响应，已取消。")
                    with self.access():
                        once(
                            self.account,
                            self.data,
                            self.box,
                            self.sky,
                            self.guard,
                            self.authorize_input,
                            record["full"],
                            record,
                            self.observer,
                        )
                    record["verified_at"] = int(time.time())
                    self.save()
                self.save(state="waiting", next_at=self.end)
                self.wait_until(self.end)
                self.save(state="completed", next_at=None)
            except Exception as exc:
                reason = (
                    str(exc)
                    if isinstance(
                        exc, (ValueError, RuntimeError, SafetyViolationError, skland.LinkError)
                    )
                    else "请核对本机运行状态。"
                )
                self.save(
                    state="stopped" if self.stop.is_set() else "blocked",
                    next_at=None,
                    reason=reason[:180],
                )
                raise
