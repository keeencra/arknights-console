"""First-time onboarding: auto-discover MAA/emulators, orchestrated first sync, and sanitized diagnostics."""

from __future__ import annotations

import os
import platform
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import __version__
from core.adapters.emulator import EmulatorError, create_emulator_adapter
from core.adapters.maa_runner import detect_active_external_lock, run_maa_wakeup_and_update
from core.automation.actions import probe_account_emulator
from core.automation.navigator import prepare_maa_navigation, run_handsfree_game_collection
from core.automation.safety import EmergencyStopSignal, SafetyViolationError
from core.config import AppConfig
from core.services.accounts import save_lobby_balance
from core.services.collector import run_auto_collect
from core.services.doctor import run_doctor_check


def discover_local_environment() -> dict[str, Any]:
    """Safely scan common Windows locations for installed MAA and popular emulators."""
    maa_candidates: list[dict[str, str]] = []
    emulator_candidates: list[dict[str, Any]] = []
    seen_maa: set[str] = set()
    seen_emu: set[str] = set()

    home = Path.home()
    search_roots = [
        home / "Desktop",
        home / "Downloads",
        Path("C:/Games"),
        Path("D:/"),
        Path("E:/"),
        Path("F:/"),
    ]

    for root in search_roots:
        if not root.is_dir():
            continue
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            # Check depth 1 (e.g. Desktop/MAA)
            if (child / "MAA.exe").is_file() or (child / "config" / "gui.new.json").is_file():
                key = str(child.resolve())
                if key not in seen_maa:
                    seen_maa.add(key)
                    maa_candidates.append({"name": child.name, "dir": key})

            # Check emulators at depth 1 or depth 2 (e.g. E:/leidian/LDPlayer14)
            emu_dirs = [child]
            try:
                if child.name.lower() in ("leidian", "ldplayer", "program files", "netEase", "netease", "games"):
                    emu_dirs.extend(p for p in child.iterdir() if p.is_dir())
            except OSError:
                pass

            for ed in emu_dirs:
                if (ed / "ldconsole.exe").is_file() or (ed / "dnconsole.exe").is_file():
                    key = str(ed.resolve())
                    if key not in seen_emu:
                        seen_emu.add(key)
                        emulator_candidates.append(
                            {
                                "type": "ldplayer",
                                "name": f"雷电模拟器 ({ed.name})",
                                "install_dir": key,
                                "default_endpoint": "127.0.0.1:5555",
                            }
                        )
                elif (ed / "shell" / "MuMuManager.exe").is_file() or (ed / "MuMuPlayer.exe").is_file():
                    key = str(ed.resolve())
                    if key not in seen_emu:
                        seen_emu.add(key)
                        emulator_candidates.append(
                            {
                                "type": "mumu12",
                                "name": f"MuMu 模拟器 12 ({ed.name})",
                                "install_dir": key,
                                "default_endpoint": "127.0.0.1:16384",
                            }
                        )

    return {
        "maa": maa_candidates[:10],
        "emulators": emulator_candidates[:10],
    }


def run_first_sync(
    config: AppConfig,
    data_dir: Path,
    *,
    launch_maa: bool = False,
    launch_emulator: bool = False,
    wait_seconds: int = 25,
    stop_signal: EmergencyStopSignal | None = None,
) -> dict[str, Any]:
    """Import existing files by default. The caller must select exactly one account."""
    signal = stop_signal or EmergencyStopSignal()
    signal.check()
    live = launch_maa or launch_emulator
    if live and config.safety.read_only_mode:
        raise SafetyViolationError("只读模式仅允许导入本地数据。")
    active = config.active_accounts()
    if config.demo_mode or not active:
        return {"ok": False, "message": "请先配置并启用账号。", "steps": []}

    if len(active) != 1:
        return {"ok": False, "message": "每次同步只允许选择一个账号。", "steps": []}
    acc = active[0]
    if live and (not acc.autopilot.expected_uid or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,126}", acc.emulator.adb_endpoint or ""
    )):
        raise SafetyViolationError("实机同步需要绑定游戏首页 UID 和独立的 ADB 设备地址。")
    # Keep the MAA backup, navigation results and collector in the same directory
    # even if --config points outside the server's working directory.
    config = config.model_copy(update={"data_dir": str(data_dir.resolve())})
    steps: list[dict[str, str]] = []
    override_shop = None
    prepared = None
    started = datetime.now(UTC)

    def add_step(name: str, ok: bool, detail: str) -> None:
        steps.append({"step": name, "status": "ok" if ok else "warn", "detail": detail})

    def failed(message: str, *, stopped: bool = False) -> dict[str, Any]:
        return {
            "ok": False, "stopped": stopped, "message": message,
            "account_id": acc.id, "steps": steps,
        }

    try:
        if live and detect_active_external_lock(config.safety.external_lock_paths):
            return failed("检测到其他任务正在运行，本次同步未启动。")

        if launch_maa:
            if sys.platform != "win32":
                return failed("当前系统不支持启动 MAA，请使用本地数据导入。")
            signal.check()
            if launch_emulator and acc.maa_dir:
                prepared = prepare_maa_navigation(acc, config, signal)
                if prepared:
                    add_step("verify_home", True, "本号首页 UID 和前台游戏已核对")
            signal.check()
            maa = run_maa_wakeup_and_update(acc, config, stop_signal=signal, timeout_seconds=300)
            add_step("maa_wakeup_update", maa.ok, maa.message)
            if maa.stopped or signal.is_triggered:
                return failed(maa.message if maa.stopped else "首次同步已急停。", stopped=True)
            if not maa.ok or not maa.restored_config:
                return failed(maa.message)

        if launch_emulator:
            signal.check()
            adapter = create_emulator_adapter(acc.emulator)
            if adapter is None:
                return failed("未配置模拟器，请使用本地数据导入。")
            adapter.stop_signal = signal
            ready, message = adapter.ensure_connected(wait_seconds=wait_seconds)
            signal.check()
            add_step("launch_emulator", ready, message)
            if not ready:
                return failed(message)
            if not launch_maa:
                signal.check()
                launched, message = adapter.launch_arknights(acc.server)
                signal.check()
                add_step("launch_game", launched, message)
                if not launched:
                    return failed(message)

            signal.check()
            probe = probe_account_emulator(acc, stop_signal=signal)
            signal.check()
            ready = bool(probe.get("ready_for_autopilot"))
            add_step("probe_emulator", ready, probe.get("message", ""))
            if not ready:
                return failed(probe.get("message") or "模拟器未通过分辨率检查。")

            navigation = {"prepared": prepared} if prepared else {}
            nav = run_handsfree_game_collection(acc, config, stop_signal=signal, **navigation)
            steps.extend(nav.steps)
            if nav.stopped or signal.is_triggered:
                return failed("首次同步已急停。", stopped=True)
            if not nav.ok:
                return failed(nav.message)
            if nav.activity_shop.get("ok"):
                override_shop = {acc.id: nav.activity_shop}

        # Navigation is finished. Only read local files during the import.
        signal.check()
        collected = run_auto_collect(
            config, data_dir, trigger="onboarding_first_sync",
            override_activity_shop=override_shop, use_device=False, stop_signal=signal,
        )
        signal.check()
    except SafetyViolationError:
        return failed("首次同步已急停。", stopped=True)
    except (EmulatorError, OSError) as exc:
        return failed(f"首次同步未完成，{exc}")

    snapshot = collected.get("accounts", {}).get(acc.id)
    if not collected.get("ok") or not snapshot:
        return failed("未生成当前账号的采集结果。")
    if prepared:
        exact = not acc.maa_export_dir and save_lobby_balance(
            data_dir / "accounts" / acc.id, acc.id, nav.lmd, started
        )
        add_step("lobby_lmd", exact, f"首页龙门币已核对，{nav.lmd:,}" if exact else
                 "未能将首页龙门币与本次仓库导出对应，保留 MAA 数值，可能有取整。")
    updates = snapshot.get("exports_updated")
    detail = "已归档 " + "、".join(updates) if updates else "未发现新的本地导出文件"
    add_step("auto_collect", bool(updates), detail)
    message = "首次同步已结束。" if live else "本地数据导入已结束，未连接模拟器或启动 MAA。"
    if any(s["status"] == "warn" for s in steps):
        message += "部分数据未更新或未识别，请核对每项结果和来源时间。"
    return {
        "ok": True,
        "account_id": acc.id,
        "message": message,
        "steps": steps,
        "auto_collect": collected,
    }


def _sanitize_text(text: str) -> str:
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    cleaned = text
    if user:
        cleaned = re.sub(re.escape(user), "<USER>", cleaned, flags=re.IGNORECASE)
    return cleaned


def build_sanitized_diagnostic(config: AppConfig, data_dir: Path) -> str:
    """Build a copy-pasteable, privacy-sanitized diagnostic summary for GitHub Issues."""
    doc = run_doctor_check(config, data_dir, check_network=False)
    lines = [
        f"Arknights Console Version: v{__version__}",
        f"OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"Python: {platform.python_version()}",
        f"Demo Mode: {config.demo_mode}",
        f"Read-Only Mode: {config.safety.read_only_mode}",
        f"Active Accounts: {len(config.active_accounts())}",
        "--- Doctor Summary ---",
        f"OK={doc['summary']['ok']} WARN={doc['summary']['warn']} ERROR={doc['summary']['error']}",
    ]
    # Detailed names and messages contain account identifiers and filesystem paths.
    for index, acc in enumerate(config.active_accounts(), 1):
        lines.append(
            f"- Account {index}: MAA configured={bool(acc.maa_dir)}, "
            f"custom exports={bool(acc.maa_export_dir)}, emulator={acc.emulator.type.value}"
        )
    return _sanitize_text("\n".join(lines))
