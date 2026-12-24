"""Safety guardrails for Autopilot execution (read-only lock, dry-run, emergency stop, audit log)."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import SafetyConfig


class SafetyViolationError(PermissionError):
    """Raised when an action violates the user's configured safety guardrails."""


class EmergencyStopSignal:
    """Thread-safe emergency stop flag shared by the API and Autopilot runner."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def trigger(self) -> None:
        self._event.set()

    def reset(self) -> None:
        self._event.clear()

    def wait(self, timeout: float) -> bool:
        """Wait up to timeout seconds, returning immediately when stop is requested."""
        return self._event.wait(timeout)

    @property
    def is_triggered(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise SafetyViolationError("已急停，请先解除急停锁定。")


class AutopilotSafetyGuard:
    """Centralized safety enforcement and append-only audit logger."""

    def __init__(self, safety: SafetyConfig, audit_log_path: Path) -> None:
        self.safety = safety
        self.audit_log_path = audit_log_path
        self.emergency_stop = EmergencyStopSignal()

    def assert_can_apply(self, *, spends_currency: bool = False) -> None:
        self.emergency_stop.check()
        if self.safety.read_only_mode:
            raise SafetyViolationError(
                "只读模式下禁止启动外部程序或操作游戏，可使用本地数据导入和演练。"
            )
        if spends_currency and not self.safety.allow_spend_currency:
            raise SafetyViolationError(
                "Automated currency spending is disabled (safety.allow_spend_currency=false)."
            )

    def record_audit(self, action: str, *, mode: str, outcome: str, detail: dict[str, Any] | None = None) -> None:
        self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "action": action,
            "mode": mode,
            "outcome": outcome,
            "detail": detail or {},
        }
        with self.audit_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
