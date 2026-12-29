"""Lossless MAA task runner for targeted StartUp + UserDataUpdate execution.

Temporarily patches MAA's active configuration in `config/gui.new.json` so MAA
runs ONLY `StartUp` (开始唤醒) and `UserDataUpdate` (更新数据: 干员识别 + 仓库识别)
with `RunDirectly=True` and `PostActions="ExitSelf, SkipOnError"` (keeping the
emulator & game open on the home screen), then byte-for-byte restores the
original `gui.new.json` in a `finally` block.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.automation.safety import EmergencyStopSignal, SafetyViolationError
from core.config import AccountConfig, AppConfig

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _is_lock_file_held(lock_path: Path) -> bool:
    """Return True if an external process currently holds an exclusive lock on `lock_path`."""
    if not lock_path.is_file():
        return False
    if sys.platform == "win32":
        import msvcrt

        fd: int | None = None
        try:
            fd = os.open(str(lock_path), os.O_RDWR)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            return False
        except OSError:
            return True
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    return False


def detect_active_external_lock(lock_paths: list[str]) -> str | None:
    """Return the first active external lock path, or None if no production lock is held."""
    for raw in lock_paths:
        text = str(raw or "").strip()
        if not text:
            continue
        p = Path(text).expanduser()
        if _is_lock_file_held(p):
            return str(p)
    return None


@dataclass(frozen=True)
class MaaRunResult:
    ok: bool
    message: str
    elapsed_seconds: float
    restored_config: bool
    detail: str = ""
    stopped: bool = False


def _process_image(pid: int) -> Path:
    """Read only the Windows image path, even when WMI omits ExecutablePath."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    image = kernel.QueryFullProcessImageNameW
    image.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    image.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not image(handle, 0, buffer, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return Path(buffer.value)
    finally:
        close(handle)


def _maa_is_running(exe: Path) -> bool:
    """Treat the same binary, an unknown process or an incomplete scan as busy."""
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "Get-CimInstance Win32_Process -Filter \"Name='MAA.exe'\" -Property ProcessId "
        "-ErrorAction Stop | ForEach-Object { $_.ProcessId }; 'DONE'"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        check=False,
        timeout=10,
        creationflags=NO_WINDOW,
    )
    rows = result.stdout.splitlines()
    if result.returncode or not rows or rows[-1] != b"DONE":
        raise OSError("无法确认 MAA 实例是否空闲，已取消本次调用")
    for item in rows[:-1]:
        if not item.isdigit() or len(item) > 10 or not 0 < int(item) <= 0xFFFFFFFF:
            return True
        try:
            path = _process_image(int(item))
            if not path.is_absolute() or path.name.casefold() != "maa.exe":
                return True
            if path == exe or path.samefile(exe):
                return True
        except (OSError, ValueError):
            return True
    return False


def _replace_bytes(path: Path, data: bytes) -> None:
    """Publish a complete file without truncating the original on a failed write."""
    fd, tmp_path = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(data)
        os.replace(tmp_path, path)
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def _restore_config(path: Path, original: bytes) -> None:
    """Allow transient Windows sharing violations while the child releases its files."""
    for attempt in range(3):
        try:
            _replace_bytes(path, original)
            break
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.1)
    if path.read_bytes() != original:
        raise OSError("MAA 配置恢复校验失败")


def _run_child(exe: Path, stop: EmergencyStopSignal, timeout_seconds: int) -> None:
    """Wait interruptibly and clean up only the process launched by this call."""
    stop.check()
    proc = subprocess.Popen(
        [str(exe)],
        cwd=str(exe.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + max(60, min(timeout_seconds, 600))
        while True:
            stop.check()
            code = proc.poll()
            if code is not None:
                if code:
                    raise OSError(f"MAA 进程异常退出（退出码 {code}）")
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 MAA 执行超时")
            if stop.wait(min(remaining, 1.0)):
                raise SafetyViolationError("MAA 执行已急停")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def _build_wakeup_and_sync_config(raw_data: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied gui.new.json dict patched for StartUp + UserDataUpdate only."""
    patched = copy.deepcopy(raw_data)
    configs = patched.get("Configurations")
    if not isinstance(configs, dict) or not configs:
        raise ValueError("gui.new.json 缺少 Configurations 字段")

    current_name = str(patched.get("Current") or "Default")
    if current_name not in configs:
        current_name = next(iter(configs.keys()))
    cfg = configs[current_name]
    if not isinstance(cfg, dict):
        raise TypeError(f"当前配置 {current_name} 格式无效")

    gui = cfg.setdefault("Gui", {})
    startup = gui.setdefault("StartUpSettings", {})
    startup["RunDirectly"] = True
    startup["SkipStartupAutoRunAfterUpdate"] = False
    # Exit MAA after finishing so caller knows it's done, while keeping Emulator + Game open!
    gui["PostActions"] = "ExitSelf, SkipOnError"

    queue = cfg.get("TaskQueue")
    if not isinstance(queue, list):
        queue = []
        cfg["TaskQueue"] = queue

    has_startup = False
    has_update = False
    for task in queue:
        if not isinstance(task, dict):
            continue
        ttype = str(task.get("TaskType") or "")
        if ttype == "StartUp":
            task["IsEnable"] = True
            task["AccountSwitchEnabled"] = False
            task["AccountName"] = ""
            has_startup = True
        elif ttype == "UserDataUpdate":
            task["IsEnable"] = True
            task["UpdateOperBox"] = True
            task["UpdateDepot"] = True
            task["TriggerInterval"] = "EveryTime"
            has_update = True
        else:
            task["IsEnable"] = False

    if not has_startup:
        queue.insert(
            0,
            {
                "$type": "StartUpTask",
                "AccountName": "",
                "AccountSwitchEnabled": False,
                "Name": "开始唤醒",
                "IsEnable": True,
                "TaskType": "StartUp",
            },
        )
    if not has_update:
        queue.append(
            {
                "$type": "UserDataUpdateTask",
                "UpdateOperBox": True,
                "UpdateDepot": True,
                "TriggerInterval": "EveryTime",
                "IsTriggered": True,
                "Name": "",
                "IsEnable": True,
                "TaskType": "UserDataUpdate",
            }
        )

    return patched


def run_maa_wakeup_and_update(
    account: AccountConfig,
    app_cfg: AppConfig,
    stop_signal: EmergencyStopSignal | None = None,
    timeout_seconds: int = 300,
) -> MaaRunResult:
    """Run MAA StartUp + UserDataUpdate hands-free, keeping emulator open, and restore config."""
    started = time.monotonic()
    stop = stop_signal or EmergencyStopSignal()
    restored = True
    backup_file = Path(app_cfg.data_dir) / "backups" / f"maa_gui_{account.id}.bak.json"

    def result(ok: bool, message: str, *, stopped: bool = False) -> MaaRunResult:
        if not restored:
            message += f"。原配置未恢复，请检查备份 {backup_file}"
        return MaaRunResult(
            ok=ok and restored,
            message=message,
            elapsed_seconds=round(time.monotonic() - started, 1),
            restored_config=restored,
            stopped=stopped,
        )

    if stop.is_triggered:
        return result(False, "已急停，未调用 MAA", stopped=True)
    if app_cfg.safety.read_only_mode or app_cfg.demo_mode:
        return result(False, "只读或演示模式下禁止启动 MAA 或改写其配置")
    if not account.maa_dir:
        return result(False, "未配置 MAA 目录")

    maa_dir = Path(account.maa_dir).resolve()
    maa_exe = maa_dir / "MAA.exe"
    gui_json = maa_dir / "config" / "gui.new.json"
    if not maa_exe.is_file():
        return result(False, f"未找到 MAA.exe（{maa_exe}）")
    if not gui_json.is_file():
        return result(False, f"未找到 MAA 配置文件（{gui_json}）")

    try:
        stop.check()
        if detect_active_external_lock(app_cfg.safety.external_lock_paths):
            return result(False, "外部任务正在运行，已取消本次 MAA 调用")
        stop.check()
        if _maa_is_running(maa_exe):
            return result(False, "MAA 已在运行或无法确认空闲，请使用独立的空闲实例")

        stop.check()
        original = gui_json.read_bytes()
        raw_data = json.loads(original.decode("utf-8-sig"))
        if account.maa_profile:
            if account.maa_profile not in raw_data.get("Configurations", {}):
                return result(False, "找不到指定的 MAA 配置，已取消同步")
            raw_data["Current"] = account.maa_profile
        profile = raw_data.get("Configurations", {}).get(raw_data.get("Current") or "Default", {})
        if account.emulator.type != "none":
            gui = profile.get("Gui", {})
            connection = gui.get("ConnectSettings", {})
            if (not account.emulator.adb_endpoint
                    or connection.get("Address") != account.emulator.adb_endpoint
                    or connection.get("AutoDetect") or connection.get("AlwaysAutoDetect")):
                return result(False, "MAA 地址与本号不一致或仍开启自动探测，请先核对独立设备。")
            client = gui.get("RuntimeSettings", {}).get("ClientType")
            expected = {"official": "Official", "bilibili": "Bilibili"}.get(account.server)
            if expected and client != expected:
                return result(False, "MAA 客户端区服与绑定账号不一致，已停止。")
        patched = _build_wakeup_and_sync_config(raw_data)
        payload = json.dumps(patched, ensure_ascii=False, indent=2).encode("utf-8")
        stop.check()
        backup_file.parent.mkdir(parents=True, exist_ok=True)
        _replace_bytes(backup_file, original)

        stop.check()
        _replace_bytes(gui_json, payload)
        restored = False
        try:
            _run_child(maa_exe, stop, timeout_seconds)
        finally:
            # Cleanup must run even after a stop. Never report success before restoration.
            _restore_config(gui_json, original)
            restored = True
        stop.check()
    except SafetyViolationError:
        return result(False, "已急停，中止 MAA 唤醒与数据更新", stopped=True)
    except (ValueError, TypeError, AttributeError) as exc:
        return result(False, f"解析 MAA 配置失败：{exc}")
    except (OSError, subprocess.SubprocessError) as exc:
        return result(False, f"调用 MAA 失败：{exc}", stopped=stop.is_triggered)

    return result(True, "MAA 进程已正常退出，原配置已恢复")
