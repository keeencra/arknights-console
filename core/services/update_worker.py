"""Portable edition update controller. Network work never runs on the server loop."""

import threading
import time
from pathlib import Path

from pydantic import BaseModel

from core.services.local_files import checked_path, save_model
from core.services.update_package import prepare, storage
from core.services.updates import check_updates


class Result(BaseModel):
    version: str
    succeeded: bool


def record(root, version, succeeded):
    save_model(checked_path(root, "result.json"), Result(version=version, succeeded=succeeded))


def last_result(root):
    path = checked_path(root, "result.json")
    if path.exists():
        return Result.model_validate_json(path.read_bytes(), strict=True)
    return None


class UpdateWorker:
    def __init__(self, config: Path):
        self.config = config
        self.root = storage(config)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.wake = threading.Event()
        self.generation = 0
        self.target = None
        self.phase = "idle"
        self.ready_at = 0
        self.thread = None
        self.data = None
        self.retry = False

    def start(self, get_data):
        self.get_data = get_data
        self.thread = threading.Thread(target=self._loop, name="release-check", daemon=True)
        self.thread.start()

    def stop(self):
        self.closed.set()
        self.wake.set()

    def _reset(self):
        self.generation += 1
        self.target = None
        self.ready_at = 0
        self.phase = "idle"

    def handle(self, data, action, version=None):
        state = check_updates(data, action)
        with self.lock:
            if self.phase == "installing":
                return self._view(state)
            if self.data != data or action in (
                "check",
                "confirm",
                "automatic",
                "disable",
                "enable",
            ):
                self._reset()
                self.data = data
            if self.target and (
                state["latest"] != self.target or not state["signed"] or state["failed"]
            ):
                self._reset()
            if action == "install":
                if (
                    state["mode"] != "confirm"
                    or self.phase != "ready"
                    or self.target != version
                    or not state["automatic"]
                    or not state["available"]
                ):
                    raise ValueError("请重新确认待安装版本")
                self.phase = "waiting"
                self.ready_at = time.monotonic()
            if action == "manual":
                self.retry = not state["failed"] and state["available"]
                if self.phase in ("failed", "rollback"):
                    self._reset()
            if action not in ("status", "install"):
                self.wake.set()
            return self._view(state)

    def _view(self, state):
        result = last_result(self.root)
        return {
            **state,
            "supported": True,
            "phase": self.phase,
            "target": self.target,
            "last_result": result.model_dump() if result else None,
        }

    def _loop(self):
        deadline = time.monotonic() + 15
        while not self.closed.is_set():
            self.wake.wait(max(0, deadline - time.monotonic()))
            self.wake.clear()
            if self.closed.is_set():
                break
            try:
                data = self.get_data()
                due = time.monotonic() >= deadline
                if due:
                    deadline = time.monotonic() + 900
                if data is not None:
                    self.prepare_once(data, "auto" if due else "status")
            except (ValueError, OSError, RuntimeError):
                # Unusable preferences or paths must never disable the rest of the app.
                with self.lock:
                    if self.phase != "installing":
                        self._reset()
                        self.phase = "failed"

    def prepare_once(self, data, action):
        observed = self.generation
        state = check_updates(data, action)
        with self.lock:
            if observed != self.generation:
                self.wake.set()
                return
            if self.closed.is_set() or self.phase == "installing":
                return
            if self.data != data or (self.target and self.target != state["latest"]):
                self._reset()
                self.data = data
            if not (
                state["automatic"]
                and state["available"]
                and state["signed"]
                and state["download"]
                and state["mode"] != "check"
                and not state["failed"]
            ):
                if self.phase != "idle":
                    self._reset()
                return
            if self.phase in ("ready", "waiting", "downloading"):
                return
            target = state["latest"]
            previous = last_result(self.root)
            if (
                previous
                and not previous.succeeded
                and previous.version == target
                and not self.retry
            ):
                self.phase = "rollback"
                return
            if self.phase == "failed" and action != "auto" and not self.retry:
                return
            self.retry = False
            self.phase = "downloading"
            self.target = target
            seq = self.generation

        def cancel():
            return self.closed.is_set() or self.generation != seq

        try:
            prepare(self.root, target, cancel)
            latest = check_updates(data, "status")
            with self.lock:
                if cancel():
                    return
                if state != latest:
                    self._reset()
                    self.wake.set()
                    return
                self.phase = "waiting" if state["mode"] == "automatic" else "ready"
                self.ready_at = time.monotonic() + 12
        except Exception:  # noqa: BLE001 - a broken download must never stop the service
            with self.lock:
                if not cancel():
                    self.phase = "failed"

    def take(self, data, quiesce):
        # Called on the server event loop. Do not block it on a network request.
        if not self.lock.acquire(blocking=False):
            return None
        try:
            if self.phase != "waiting" or time.monotonic() < self.ready_at or self.closed.is_set():
                return None
            if self.data != data:
                self._reset()
                return None
            if not quiesce():
                return None
            self.phase = "installing"
            self.stop()
            return self.target
        finally:
            self.lock.release()
