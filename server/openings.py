"""Independent public notice pollers. No account login, game or device access."""

import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPException as HTTPReadError

from fastapi import HTTPException

from core.automation import activity_cache, opening_cache, penguin_cache, rotation
from core.automation.ledger import Ledger
from core.services import limited_activities, official_openings, penguin_stats

log = logging.getLogger(__name__)
_INVALID = (ValueError, TypeError, LookupError, OverflowError, RecursionError)
_POLL_ERRORS = _INVALID + (OSError, RuntimeError, sqlite3.Error)
_FETCH_ERRORS = _INVALID + (OSError, HTTPReadError)


@dataclass(frozen=True)
class _Feed:
    name: str
    label: str
    setting: str
    key: str
    fallback: Callable
    fetch: Callable
    read: Callable
    save: Callable
    interval: timedelta = timedelta(hours=2)


_OPENINGS = _Feed(
    "openings", "官网公告", "growth_auto_open", "windows",
    fallback=lambda state, message: opening_cache.result(state) | {"message": message},
    fetch=lambda now: (official_openings.fetch(now), ""),
    read=lambda ledger, now: ledger.opening_notice(now),
    save=lambda ledger, now, rows, message: ledger.save_opening_notice(now, rows),
)
_ACTIVITIES = _Feed(
    "activities", "限时活动", "growth_activity", "events",
    fallback=activity_cache.result,
    fetch=lambda now: limited_activities.fetch(now),
    read=lambda ledger, now: ledger.activity_notice(now),
    save=lambda ledger, now, rows, message: ledger.save_activity_notice(now, rows, message),
)
_PENGUIN = _Feed(
    "penguin", "企鹅物流掉落统计", "growth_penguin", "stage_count",
    fallback=penguin_cache.result,
    fetch=lambda now: (penguin_stats.fetch(now), "已同步企鹅物流国服样本，仅用于选关估算。"),
    read=lambda ledger, now: ledger.penguin_notice(now),
    save=lambda ledger, now, rows, message: ledger.save_penguin_notice(now, rows, message),
    interval=timedelta(hours=6),
)


class NoticeSync:
    def __init__(self, state, *, activities=False, penguin=False):
        self.state = state
        self.feed = _PENGUIN if penguin else _ACTIVITIES if activities else _OPENINGS
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stopped = False
        self.enabled = False
        self.worker = None
        self.revision = 0

    def configure(self):
        config = self.state.config
        self.enabled = not config.demo_mode and any(
            getattr(a.autopilot.daily, self.feed.setting) for a in config.active_accounts()
        )
        if self.enabled and not self.stopped:
            self.wake.set()
            if not self.worker:
                name = f"ark-console-{self.feed.name}"
                self.worker = threading.Thread(target=self._run, name=name, daemon=True)
                self.worker.start()

    def stop(self):
        self.stopped = True
        self.wake.set()

    def _run(self):
        while not self.stopped:
            self.wake.wait(60)
            self.wake.clear()
            if self.enabled and not self.stopped:
                try:
                    self.refresh(manual=False)
                except _POLL_ERRORS:
                    log.warning("%s缓存更新失败", self.feed.label, exc_info=True)

    def view(self):
        if self.state.config.demo_mode:
            return self.feed.fallback("empty", f"演示模式不联网同步{self.feed.label}。")
        return self._read(Ledger(self.state.data_dir), rotation.utc_now())

    def _invalid(self):
        return self.feed.fallback("error", f"{self.feed.label}缓存无法核实，沿用常规关卡。")

    def _read(self, ledger, now):
        # Never expose a damaged cache as usable data or let it suppress a refresh.
        try:
            current = self.feed.read(ledger, now)
            if (not isinstance(current, dict) or not isinstance(current.get("message"), str)
                    or current.get("state") not in ("empty", "ready", "none", "error", "stale")):
                return self._invalid()
            value = current.get(self.feed.key)
            if self.feed is _PENGUIN:
                if type(value) is not int or value < 0 or "rows" in current:
                    return self._invalid()
            elif not isinstance(value, list):
                return self._invalid()
            for stamp in (current["checked_at"], current.get("attempted_at")):
                if stamp is not None and datetime.fromisoformat(stamp).utcoffset() is None:
                    return self._invalid()
            return current
        except _INVALID:
            return self._invalid()

    def _due(self, current, now, manual):
        attempted = current.get("attempted_at") or current["checked_at"]
        if not attempted:
            return True
        failed = current["state"] == "error" or attempted != current["checked_at"]
        interval = timedelta(minutes=15) if failed else self.feed.interval
        age = now - datetime.fromisoformat(attempted)
        return not timedelta(0) <= age < (timedelta(minutes=1) if manual else interval)

    def _save(self, ledger, checked, rows, message):
        try:
            return self.feed.save(ledger, checked, rows, message)
        except _INVALID:
            return self.feed.save(ledger, checked, None, f"{self.feed.label}数据校验失败。")

    def refresh(self, *, manual=True):
        if self.state.config.demo_mode or self.stopped:
            return self.view()
        # Keep the network entirely outside SQLite transactions, device and timer locks.
        with self.lock:
            if self.stopped or self.state.config.demo_mode or not (manual or self.enabled):
                return self.view()
            directory = self.state.data_dir
            ledger = Ledger(directory)
            now = rotation.utc_now()
            current = self._read(ledger, now)
            if not self._due(current, now, manual):
                return current
            try:
                rows, message = self.feed.fetch(now)
            except _FETCH_ERRORS:
                rows, message = None, f"本次未能核实{self.feed.label}。"
            if (self.stopped or self.state.config.demo_mode or directory != self.state.data_dir
                    or not (manual or self.enabled)):
                return self.view()
            checked = rotation.utc_now()
            try:
                result = self._save(ledger, checked, rows, message)
            except _INVALID:
                return self._invalid()
            self.revision += 1
            return result


def mount_notices(app):
    sync = NoticeSync(app.state)
    activities = NoticeSync(app.state, activities=True)
    penguin = NoticeSync(app.state, penguin=True)
    app.state.notices = sync
    app.state.activities = activities
    app.state.penguin = penguin

    @app.get("/api/growth/openings")
    def view():
        return sync.view()

    def manual(service):
        if app.state.draining or app.state.probation:
            raise HTTPException(409, "后台正在切换版本。")
        return service.refresh()

    @app.post("/api/growth/openings/refresh")
    def refresh():
        return manual(sync)

    @app.get("/api/growth/activities")
    def activity_view():
        return activities.view()

    @app.post("/api/growth/activities/refresh")
    def activity_refresh():
        return manual(activities)

    @app.get("/api/growth/penguin")
    def penguin_view():
        return penguin.view()

    @app.post("/api/growth/penguin/refresh")
    def penguin_refresh():
        return manual(penguin)

    return sync, activities, penguin
