"""In-process, explicitly armed daily timer. Never restores a grant from a file."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.automation import base_policy, rotation
from core.automation.ledger import Ledger
from core.config import AppConfig
from core.planners.monthly_card import game_date


@dataclass
class Grant:
    config: AppConfig
    plan: dict
    valid: Callable[[], bool]
    slots: list[str]
    stop: threading.Event = field(default_factory=threading.Event)


class RotationTimer:
    def __init__(self, state, device_lock):
        self.state = state
        self.device_lock = device_lock
        self.lock = threading.RLock()
        self.grant: Grant | None = None
        self.message = "尚未启用定时轮换。"
        self.last_slot = None

    def status(self):
        with self.lock:
            g = self.grant
            return {
                "armed": bool(g),
                "message": self.message,
                "last_slot": self.last_slot,
                "next_slot": g.slots[0] if g else None,
                "remaining": len(g.slots) if g else 0,
                "accounts": [a["id"] for a in g.plan["rotation"]["queue"]] if g else [],
            }

    def arm(self, config, plan, valid):
        with self.lock:
            if self.grant:
                raise RuntimeError("已有定时轮换授权，请先取消。")
            if self.state.release or self.state.probation or self.state.draining:
                raise RuntimeError("当前后台不能启动定时轮换。")
            guard = self.state.safety_guard
            guard.assert_can_apply()
            g = Grant(config, plan, valid, list(plan["rotation"]["slots"]))
            if not g.slots or datetime.fromisoformat(g.slots[0]) <= rotation.utc_now():
                raise RuntimeError("首个时点已过，请重新演练。")
            guard.record_audit(
                "rotation_timer",
                mode="apply",
                outcome="armed",
                detail={"slots": g.slots, "queue": [a["id"] for a in plan["rotation"]["queue"]]},
            )
            self.grant = g
            self.last_slot = None
            self.message = "已启用，等待下一时点。"
            try:
                self._start(g)
            except Exception:
                self.cancel("定时器未能启动。")
                raise

    def _start(self, g):
        threading.Thread(
            target=self._loop, args=(g,), name="ark-console-daily-clock", daemon=True
        ).start()

    def _loop(self, g):
        while not g.stop.wait(2):
            self.tick(g)

    def cancel(self, message="已取消后续轮换，当前执行不受影响。"):
        with self.lock:
            if self.grant:
                self.grant.stop.set()
                self.grant = None
                self.message = message

    def _finished(self, g, slot):
        try:
            with self.lock:
                if self.grant is not g:
                    return
                s = self.state
                status = s.autopilot_mgr.status(s.safety_guard, g.config, s.data_dir)
                if (
                    status["pending"]
                    or status["last_error"]
                    or status["state"] in ("stopped", "failed", "pending")
                ):
                    self.cancel("执行有异常或结果待核实，已取消后续轮换。")
                else:
                    self.message = f"{slot[:16]} 的轮换已结束。"
        finally:
            self.device_lock.release()

    def _alert(self, g, slot, state):
        s = self.state
        s.autopilot_mgr.monitor.timer_alert(s.data_dir, g.config, slot, state)

    def tick(self, g):
        with self.lock:
            if self.grant is not g or g.stop.is_set():
                return
            s = self.state
            guard = s.safety_guard
            transferred = False
            acquired = False
            try:
                guard.assert_can_apply()
                now = rotation.utc_now()
                if s.release or s.draining or s.probation or not g.valid():
                    self._alert(g, g.slots[0], "cancelled")
                    self.cancel("后台、配置或授权已变化，请重新演练。")
                    return
                slot = g.slots[0]
                due = datetime.fromisoformat(slot)
                if now < due:
                    return
                # Never carry a delayed slot across a quota reset.
                shift_changed = base_policy.period(now) != base_policy.period(due) and any(
                    a["step"] in ("base_collect", "base_shift") for a in g.plan["actions"]
                )
                if (
                    now >= due + timedelta(minutes=5)
                    or game_date(now) != game_date(due)
                    or shift_changed
                ):
                    g.slots.pop(0)
                    self.message = f"{slot[:16]} 已错过，不补跑。"
                    guard.record_audit(
                        "rotation_timer", mode="apply", outcome="missed", detail={"slot": slot}
                    )
                    self._alert(g, slot, "missed")
                    if not g.slots:
                        self.cancel(self.message)
                    return
                if not self.device_lock.acquire(blocking=False):
                    self.message = "设备操作占用中，到点后最多等待 5 分钟。"
                    return
                acquired = True
                if Ledger(s.data_dir).pending():
                    self._alert(g, slot, "cancelled")
                    self.cancel("有待核实提交，已取消后续轮换。")
                    return
                guard.record_audit(
                    "rotation_timer", mode="apply", outcome="due", detail={"slot": slot}
                )
                s.autopilot_mgr.start_due(
                    g.config,
                    s.data_dir,
                    guard,
                    g.plan,
                    slot,
                    lambda: self._finished(g, slot),
                    g.valid,
                )
                transferred = True
                self.last_slot = g.slots.pop(0)
                self.message = f"已派发 {slot[:16]} 的轮换。"
                if not g.slots:
                    self.cancel("最后一次轮换已派发，定时授权已结束。")
            except Exception:
                logging.getLogger(__name__).exception("Daily rotation cancelled before dispatch")
                if g.slots:
                    self._alert(g, g.slots[0], "cancelled")
                self.cancel("定时检查未通过，请核对配置、模板、设备或待核实记录后重新演练。")
            finally:
                if acquired and not transferred:
                    self.device_lock.release()
