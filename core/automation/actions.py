"""Real emulator probe & guarded Autopilot action primitives with screenshot evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.adapters.emulator import (
    EmulatorAdapter,
    EmulatorError,
    Resolution,
    create_emulator_adapter,
)
from core.automation.safety import EmergencyStopSignal, SafetyViolationError
from core.config import AccountConfig


def probe_account_emulator(
    account: AccountConfig,
    *,
    auto_launch: bool = False,
    wait_seconds: int = 30,
    stop_signal: EmergencyStopSignal | None = None,
) -> dict[str, Any]:
    """Probe an account's emulator connectivity, resolution, and 16:9 Autopilot readiness."""
    if stop_signal is not None:
        stop_signal.check()
    adapter = create_emulator_adapter(account.emulator)
    if adapter is None:
        return {
            "account_id": account.id,
            "configured": False,
            "connected": False,
            "resolution": None,
            "is_16_9": None,
            "ready_for_autopilot": False,
            "message": "未配置模拟器适配器",
        }

    adapter.stop_signal = stop_signal
    launch_note = ""
    if not adapter.is_connected():
        if auto_launch:
            ok, lmsg = adapter.ensure_connected(wait_seconds=wait_seconds)
            if not ok:
                return {
                    "account_id": account.id,
                    "configured": True,
                    "connected": False,
                    "resolution": None,
                    "is_16_9": None,
                    "ready_for_autopilot": False,
                    "message": lmsg,
                }
            launch_note = f"{lmsg} · "
        else:
            return {
                "account_id": account.id,
                "configured": True,
                "connected": False,
                "resolution": None,
                "is_16_9": None,
                "ready_for_autopilot": False,
                "message": f"模拟器当前未运行（{account.emulator.adb_endpoint or 'default'}）",
            }

    try:
        img = adapter.capture_screen()
        if stop_signal is not None:
            stop_signal.check()
        res = Resolution(width=img.width, height=img.height)
        is_16_9 = res.is_standard_16_9()
        return {
            "account_id": account.id,
            "configured": True,
            "connected": True,
            "resolution": [res.width, res.height],
            "is_16_9": is_16_9,
            "ready_for_autopilot": is_16_9,
            "message": (
                f"{launch_note}已连接 · 分辨率 {res.width}x{res.height}（符合 16:9 安全基准）"
                if is_16_9
                else f"{launch_note}已连接 · 分辨率 {res.width}x{res.height}（非 16:9，已阻止自动点击）"
            ),
        }
    except SafetyViolationError:
        raise
    except (EmulatorError, OSError) as exc:
        return {
            "account_id": account.id,
            "configured": True,
            "connected": False,
            "resolution": None,
            "is_16_9": None,
            "ready_for_autopilot": False,
            "message": f"截屏探测失败：{exc}",
        }


def capture_evidence_screenshot(
    adapter: EmulatorAdapter,
    data_dir: Path,
    account_id: str,
    step: str,
    *,
    enforce_16_9: bool = True,
) -> dict[str, Any]:
    """Capture a pre-action screenshot, validate 16:9 safety, and save PNG audit evidence."""
    img = adapter.capture_screen()
    res = Resolution(width=img.width, height=img.height)
    if enforce_16_9 and not res.is_standard_16_9():
        raise EmulatorError(
            f"[{account_id}] 分辨率 {res.width}x{res.height} 非 16:9，已安全中止 {step}"
        )

    shots_dir = data_dir / "logs" / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    shot_path = shots_dir / f"{account_id}_{step}_{stamp}.png"
    img.save(shot_path, format="PNG")
    return {
        "resolution": [res.width, res.height],
        "screenshot": str(shot_path),
    }
