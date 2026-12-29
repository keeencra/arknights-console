"""In-process, explicitly armed daily timer. Never restores a grant from a file."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.automation import base_policy, rotation, stage_calendar
from core.automation.ledger import Ledger
from core.config import AppConfig
from core.planners.monthly_card import BEIJING_TZ, game_date


@dataclass
class Grant:
    config: AppConfig
    plan: dict
    valid: Callable[[], bool]
    slots: list[str]
    stop: threading.Event = field(default_factory=threading.Event)
    growth_until: datetime | None = None
    checked_at: datetime | None = None
    watch: dict | None = None
    notice_revision: int = -1
    notice_check: datetime | None = None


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
            growth = g.plan.get("growth") if g else None
            return {
                "armed": bool(g),
                "growth": bool(growth),
                "until": growth["until"] if growth else None,
                "message": self.message,
                "last_slot": self.last_slot,
                "next_slot": g.slots[0] if g and g.slots and not (
                    g.watch and datetime.fromisoformat(g.slots[0]) >= g.growth_until
                ) else None,
                "remaining": len(g.slots) if g else 0,
                "accounts": [growth["account_id"]] if growth else (
                    [a["id"] for a in g.plan["rotation"]["queue"]] if g else []
                ),
            }

    def _growth_grant(self, config, plan, valid):
        scope = plan["growth"]
        now = rotation.utc_now()
        try:
            until = datetime.fromisoformat(scope["until"])
            days = scope["days"]
            (row,) = plan["actions"]
            accepted = (
                not plan.get("rotation") and not plan.get("batch")
                and row["step"] == "growth_sanity" and row["account_id"] == scope["account_id"]
                and bool(scope["account_id"]) and not row.get("blocked_reason")
                and type(days) is int and 1 <= days <= 7
                and now < until <= now + timedelta(days=days)
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError("跨天培养授权范围或时间无效。") from exc
        if not accepted or not valid():
            raise RuntimeError("跨天培养授权已过期或配置已变化，请重新演练。")
        self.state.safety_guard.assert_can_apply(spends_currency=row.get("spends_currency", False))
        return Grant(config, plan, valid, [now.isoformat()], growth_until=until, checked_at=now)

    def arm(self, config, plan, valid):
        with self.lock:
            if self.grant:
                raise RuntimeError("已有定时轮换或跨天培养授权，请先取消。")
            if self.state.release or self.state.probation or self.state.draining:
                raise RuntimeError("当前后台不能启动定时轮换。")
            guard = self.state.safety_guard
            guard.assert_can_apply()
            if plan.get("growth") is not None:
                g = self._growth_grant(config, plan, valid)
                detail = {"growth": plan["growth"], "slots": g.slots.copy()}
            else:
                g = Grant(config, plan, valid, list(plan["rotation"]["slots"]))
                if not g.slots or datetime.fromisoformat(g.slots[0]) <= rotation.utc_now():
                    raise RuntimeError("首个时点已过，请重新演练。")
                detail = {"slots": g.slots.copy(), "queue": [a["id"] for a in plan["rotation"]["queue"]]}
            guard.record_audit(
                "rotation_timer",
                mode="apply",
                outcome="armed",
                detail=detail,
            )
            self.grant = g
            self.last_slot = None
            self.message = "已启用本号跨天培养，准备核对缺口。" if g.growth_until else "已启用，等待下一时点。"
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

    def cancel(self, message=None):
        with self.lock:
            if self.grant:
                g = self.grant
                if message is None:
                    message = ("已取消跨天培养，不再继续提交。" if g.growth_until
                               else "已取消后续轮换，当前执行不受影响。")
                g.stop.set()
                self.grant = None
                self.message = message
                if g.growth_until:
                    try:
                        self.state.safety_guard.record_audit(
                            "rotation_timer", mode="apply", outcome="closed",
                            detail={"account_id": g.plan["growth"]["account_id"], "reason": message},
                        )
                    except OSError:
                        logging.getLogger(__name__).exception("Could not record growth timer closure")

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

    def _growth_valid(self, g):
        # Also called from the worker. Do not acquire the timer lock here.
        s = self.state
        return (
            g.valid() and not g.stop.is_set() and not s.release and not s.draining and not s.probation
            and g.checked_at <= rotation.utc_now() < g.growth_until
        )

    def _growth_finished(self, g):
        s = self.state
        guard = s.safety_guard
        guard.assert_can_apply()
        status = s.autopilot_mgr.status(guard, g.config, s.data_dir)
        if (status["pending"] or status["last_error"]
                or status["state"] not in ("completed", "partial") or not self._growth_valid(g)):
            self.cancel("执行异常、授权失效或结果待核实，已停止跨天培养。")
            return
        wait = status.get("growth_wait")
        if wait is None:
            self.cancel("本号培养结束，没有下一次等待。")
            return
        now = rotation.utc_now()
        due = datetime.fromisoformat(wait["next_at"])
        reason = wait["reason"]
        # The announced window can start while navigating back from a stage
        # or checking for medicine. A new tick must rebuild the live plan.
        if wait.get("opening") is True and due <= now:
            due = now + timedelta(seconds=1)
        g.watch = wait.get("watch")
        g.notice_revision = -1
        if g.watch and due >= g.growth_until:
            # The expiry is a sentinel. _growth_valid rejects it before device acquisition.
            due = g.growth_until
            reason = "当前授权内没有可用的开放时间，等待官网公告调整。"
        if not isinstance(reason, str) or not reason.strip() or not now < due or (
            due >= g.growth_until and not g.watch
        ):
            self.cancel("下次培养时间无效或超出本次授权，已停止等待。")
            return
        guard.record_audit("rotation_timer", mode="apply", outcome="waiting", detail={
            "account_id": g.plan["growth"]["account_id"], "next_at": due.isoformat(), "reason": reason,
        })
        g.checked_at = now
        g.slots.append(due.isoformat())
        self.message = reason

    def _notice_slot(self, g, now):
        """Re-evaluate a sleeping grant from the local cache without taking the device."""
        revision = self.state.notices.revision
        if g.notice_revision == revision and g.notice_check and now < g.notice_check:
            return
        g.notice_revision = revision
        g.notice_check = now + timedelta(minutes=1)
        account = next(a for a in g.config.active_accounts() if a.id == g.plan["growth"]["account_id"])
        ledger = Ledger(self.state.data_dir)
        closed = ledger.closed_resources(account, game_date(now))
        windows = ledger.opening_notice(now)["windows"]
        rows = stage_calendar.summary(account.autopilot.daily, g.watch["stages"], now, closed, windows)
        times = [now if row["open"] else datetime.fromisoformat(row["next_at"]) for row in rows]
        if g.watch["other"]:
            times.append(datetime.fromisoformat(g.watch["other"]))
        due = min(g.growth_until, *times)
        if due != datetime.fromisoformat(g.slots[0]):
            g.slots[0] = due.isoformat()
            self.message = ("当前授权内没有可用的开放时间，等待官网公告调整。" if due >= g.growth_until else
                            f"已按官网公告与周表调整，等北京时间 {due.astimezone(BEIJING_TZ):%m-%d %H:%M} 复核缺口。")

    def _tick_growth(self, g):
        """One wake-up at a time. A delayed wake always rebuilds today's plan."""
        s = self.state
        guard = s.safety_guard
        slot = g.slots[0] if g.slots else None
        try:
            guard.assert_can_apply(spends_currency=g.plan["actions"][0].get("spends_currency", False))
            now = rotation.utc_now()
            if not self._growth_valid(g):
                self.cancel("跨天培养授权到期、时间回拨或配置已变化，请重新演练。")
                return
            g.checked_at = now
            if slot and g.watch and now < datetime.fromisoformat(slot):
                self._notice_slot(g, now)
                slot = g.slots[0]
            if not slot or now < datetime.fromisoformat(slot):
                return
            if not self.device_lock.acquire(blocking=False):
                self.message = "设备操作占用中，空闲后重新核对本号培养缺口。"
                return

            # The worker owns the lock until it finishes, even after cancellation.
            # Empty slots mean an in-flight run, including during the very first tick.
            released = transferred = False

            def finish():
                nonlocal released
                with self.lock:
                    if released:
                        return
                    released = True
                    try:
                        if self.grant is g:
                            self._growth_finished(g)
                    except Exception:
                        logging.getLogger(__name__).exception("Growth wait could not be verified")
                        self.cancel("未能核实本轮结果或等待时间，已停止跨天培养。")
                    finally:
                        self.device_lock.release()

            try:
                if Ledger(s.data_dir).pending():
                    self.cancel("有待核实提交，已停止跨天培养。")
                    return
                guard.record_audit("rotation_timer", mode="apply", outcome="due", detail={
                    "slot": slot, "account_id": g.plan["growth"]["account_id"],
                })
                self.last_slot = g.slots.pop()
                g.watch = None
                self.message = "正在重新核对本号培养缺口。"
                s.autopilot_mgr.start_growth_due(
                    g.config, s.data_dir, guard, g.plan, finish, lambda: self._growth_valid(g)
                )
                transferred = True
            finally:
                if not transferred and not released:
                    released = True
                    self.device_lock.release()
        except Exception:
            logging.getLogger(__name__).exception("Growth timer cancelled before dispatch")
            self.cancel("跨天培养检查未通过，请核对配置、模板、设备或待核实记录。")

    def tick(self, g):
        with self.lock:
            if self.grant is not g or g.stop.is_set():
                return
            if g.growth_until:
                self._tick_growth(g)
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
