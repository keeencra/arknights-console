"""Emulator and ADB adapter abstraction for multi-emulator support.

Supports Generic ADB (default), MuMu 12, and LDPlayer with normalized 16:9
coordinate conversion and strict resolution safety validation.
"""

from __future__ import annotations

import io
import math
import re
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from core.automation.safety import EmergencyStopSignal
from core.config import EmulatorConfig, EmulatorType, ServerRegion

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ARKNIGHTS_PACKAGES: dict[ServerRegion, str] = {
    ServerRegion.OFFICIAL: "com.hypergryph.arknights",
    ServerRegion.BILIBILI: "com.hypergryph.arknights.bilibili",
    ServerRegion.YOSTAR_EN: "com.YoStarEN.Arknights",
    ServerRegion.YOSTAR_JP: "com.YoStarJP.Arknights",
    ServerRegion.YOSTAR_KR: "com.YoStarKR.Arknights",
    ServerRegion.TXWY_TW: "tw.txwy.and.arknights",
}


@dataclass(frozen=True)
class Resolution:
    width: int
    height: int

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height if self.height > 0 else 0.0

    def is_standard_16_9(self, tolerance: float = 0.02) -> bool:
        return math.isclose(self.aspect_ratio, 16 / 9, rel_tol=tolerance)


class EmulatorError(RuntimeError):
    """Raised when an emulator/ADB operation fails or violates safety checks."""


class EmulatorAdapter(ABC):
    def __init__(self, config: EmulatorConfig) -> None:
        self.config = config
        self.stop_signal: EmergencyStopSignal | None = None

    def _check_stop(self) -> None:
        if self.stop_signal is not None:
            self.stop_signal.check()

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if the target ADB endpoint responds."""

    @abstractmethod
    def capture_screen(self) -> Image.Image:
        """Capture current emulator frame as a PIL Image."""

    @abstractmethod
    def tap_px(self, x: int, y: int) -> None:
        """Tap an absolute pixel coordinate."""

    def swipe_px(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 450
    ) -> None:
        """Swipe between absolute pixel coordinates."""
        raise EmulatorError("当前模拟器适配器不支持滑动操作")

    def swipe_normalized(
        self,
        nx1: float,
        ny1: float,
        nx2: float,
        ny2: float,
        duration_ms: int = 450,
        enforce_16_9: bool = True,
    ) -> None:
        """Swipe using normalized [0.0, 1.0] coordinates with 16:9 safety verification."""
        img = self.capture_screen()
        res = Resolution(width=img.width, height=img.height)
        x1, y1 = self.norm_to_px(nx1, ny1, res, enforce_16_9=enforce_16_9)
        x2, y2 = self.norm_to_px(nx2, ny2, res, enforce_16_9=enforce_16_9)
        self._check_stop()
        self.swipe_px(x1, y1, x2, y2, duration_ms=duration_ms)

    def launch_instance(self) -> tuple[bool, str]:
        """Launch the configured emulator instance if supported by this adapter."""
        return False, "当前模拟器适配器不支持自动拉起，请手动启动模拟器"

    def launch_arknights(self, server: ServerRegion) -> tuple[bool, str]:
        return False, "当前模拟器适配器不支持启动游戏"

    def ensure_connected(self, wait_seconds: int = 30) -> tuple[bool, str]:
        """Return (True, msg) if already connected, or launch emulator and wait for ADB."""
        self._check_stop()
        if self.is_connected():
            return True, "模拟器已在线"
        self._check_stop()
        launched, msg = self.launch_instance()
        if not launched:
            return False, msg
        deadline = time.monotonic() + max(5, min(wait_seconds, 60))
        while time.monotonic() < deadline:
            if self.stop_signal is None:
                time.sleep(2)
            elif self.stop_signal.wait(2):
                self.stop_signal.check()
            if self.is_connected():
                return True, f"{msg} · ADB 已就绪"
        return False, f"{msg} · 等待 ADB 超时（模拟器可能仍在启动中）"

    def norm_to_px(
        self,
        nx: float,
        ny: float,
        resolution: Resolution,
        enforce_16_9: bool = True,
    ) -> tuple[int, int]:
        """Convert normalized [0.0, 1.0] coordinates to pixel coordinates safely."""
        if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
            raise EmulatorError(f"Normalized coordinates out of bounds: ({nx}, {ny})")
        if enforce_16_9 and not resolution.is_standard_16_9():
            raise EmulatorError(
                f"Unsafe resolution {resolution.width}x{resolution.height}: "
                f"Autopilot requires 16:9 (recommended 1280x720)."
            )
        return round(nx * resolution.width), round(ny * resolution.height)

    def tap_normalized(self, nx: float, ny: float, enforce_16_9: bool = True) -> tuple[int, int]:
        """Capture resolution, verify 16:9 safety if enabled, and tap normalized coordinate."""
        img = self.capture_screen()
        res = Resolution(width=img.width, height=img.height)
        px, py = self.norm_to_px(nx, ny, res, enforce_16_9=enforce_16_9)
        self._check_stop()
        self.tap_px(px, py)
        return px, py


class GenericAdbAdapter(EmulatorAdapter):
    """Works with any emulator or device exposing a standard ADB endpoint."""

    def _resolved_adb_path(self) -> str:
        return self.config.adb_path

    @property
    def adb_path(self) -> str:
        return self._resolved_adb_path()

    def bound_serial(self) -> str:
        """Query only the configured transport. Do not connect or try alternate devices."""
        if not self.config.adb_endpoint:
            raise EmulatorError("缺少指定的 ADB 设备。")
        return self._run("get-serialno", timeout=5).decode(errors="replace").strip()

    def connect_bound(self) -> bool:
        """Do not use emulator-specific serial discovery for an unattended login."""
        return GenericAdbAdapter.is_connected(self)

    def on_launcher(self, foreground: str) -> bool:
        if not foreground:
            return False
        resolved = self._run(
            "shell", "cmd", "package", "resolve-activity", "--brief",
            "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME", timeout=6
        ).decode(errors="replace").splitlines()
        return bool(resolved and resolved[-1].strip().startswith(foreground + "/"))

    def launch_bound_game(self, server: ServerRegion) -> None:
        # One explicit package on this transport. No monkey or LDPlayer index fallback.
        out = self._run(
            "shell", "am", "start", "-a", "android.intent.action.MAIN",
            "-c", "android.intent.category.LAUNCHER", "-p", ARKNIGHTS_PACKAGES[server], timeout=10
        )
        if b"Error:" in out or b"Exception" in out:
            raise EmulatorError("无法从绑定设备桌面启动指定区服。")

    def game_absent(self, server: ServerRegion) -> bool:
        """Only a clean 'no process' from this device is evidence of an exit."""
        self._check_stop()
        try:
            proc = subprocess.run(
                self._adb_cmd("shell", "pidof", ARKNIGHTS_PACKAGES[server]),
                capture_output=True, timeout=5, creationflags=NO_WINDOW, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 1 and not proc.stdout.strip() and not proc.stderr.strip()

    def foreground_package(self) -> str:
        dump = self._run("shell", "dumpsys", "window", "windows", timeout=6)
        text = dump.decode(errors="replace")
        match = re.search(r"mCurrentFocus=Window\{[^}\n]*?\s([\w.]+)/", text)
        if match:
            return match.group(1)
        if "mCurrentFocus=" in text:
            return ""
        dump = self._run("shell", "dumpsys", "window", timeout=6)
        match = re.search(r"mCurrentFocus=Window\{[^}\n]*?\s([\w.]+)/", dump.decode(errors="replace"))
        return match.group(1) if match else ""

    def _adb_cmd(self, *args: str) -> list[str]:
        cmd = [self._resolved_adb_path()]
        if self.config.adb_endpoint:
            cmd.extend(["-s", self.config.adb_endpoint])
        cmd.extend(args)
        return cmd

    def _run(self, *args: str, timeout: float = 15.0) -> bytes:
        self._check_stop()
        try:
            proc = subprocess.run(
                self._adb_cmd(*args),
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise EmulatorError(f"Failed to execute adb ({self.config.adb_path}): {exc}") from exc
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise EmulatorError(f"ADB command failed ({args}): {err}")
        return proc.stdout

    def is_connected(self) -> bool:
        try:
            out = self._run("get-state", timeout=5.0).decode("utf-8", errors="replace").strip()
            if out == "device":
                return True
        except EmulatorError:
            pass
        # If endpoint is host:port (e.g. 127.0.0.1:5557), try `adb connect` once automatically
        if self.config.adb_endpoint and ":" in self.config.adb_endpoint:
            self._check_stop()
            try:
                subprocess.run(
                    [self._resolved_adb_path(), "connect", self.config.adb_endpoint],
                    capture_output=True,
                    timeout=5.0,
                    check=False,
                    creationflags=NO_WINDOW,
                )
            except (OSError, subprocess.SubprocessError):
                return False
            try:
                out = self._run("get-state", timeout=5.0).decode("utf-8", errors="replace").strip()
                return out == "device"
            except EmulatorError:
                return False
        return False

    def capture_screen(self) -> Image.Image:
        raw = self._run("exec-out", "screencap", "-p", timeout=15.0)
        if not raw:
            raise EmulatorError("ADB screencap returned empty output")
        # Decode here so truncated ADB frames fail as a read, before any input is chosen.
        try:
            image = Image.open(io.BytesIO(raw), formats=["PNG"])
            image.load()
            return image
        except (OSError, ValueError, SyntaxError) as exc:
            raise EmulatorError("设备截图不完整或无法解码。") from exc

    def tap_px(self, x: int, y: int) -> None:
        self._run("shell", "input", "tap", str(x), str(y), timeout=10.0)

    def swipe_px(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 450
    ) -> None:
        self._run(
            "shell",
            "input",
            "swipe",
            str(x1),
            str(y1),
            str(x2),
            str(y2),
            str(max(100, min(duration_ms, 2000))),
            timeout=10.0,
        )

    def launch_arknights(self, server: ServerRegion) -> tuple[bool, str]:
        pkg = ARKNIGHTS_PACKAGES.get(server, "com.hypergryph.arknights")
        # 1. Resolve exact launcher activity via `cmd package resolve-activity`
        component = ""
        try:
            out = self._run(
                "shell",
                "cmd",
                "package",
                "resolve-activity",
                "--brief",
                pkg,
                timeout=8.0,
            ).decode("utf-8", errors="replace")
            for line in reversed([ln.strip() for ln in out.splitlines() if ln.strip()]):
                if "/" in line and not line.startswith("No activity"):
                    component = line
                    break
        except EmulatorError:
            pass

        # 2. Try `am start -n <component>` (works on all Android/emulators even without `monkey`)
        candidates: list[list[str]] = []
        if component:
            candidates.append(["shell", "am", "start", "-n", component])
        candidates.append(["shell", "am", "start", "-n", f"{pkg}/com.u8.sdk.U8UnityContext"])
        candidates.append(
            [
                "shell",
                "monkey",
                "-p",
                pkg,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ]
        )

        last_err = ""
        for cmd in candidates:
            try:
                out = self._run(*cmd, timeout=10.0).decode("utf-8", errors="replace")
                if "Error:" in out or "Exception" in out:
                    last_err = out.strip()
                    continue
                target = component or pkg
                return True, f"已通过 ADB 拉起游戏（{target}）"
            except EmulatorError as exc:
                last_err = str(exc)
        return False, f"拉起游戏失败（{pkg}）：{last_err}"


class MuMu12Adapter(GenericAdbAdapter):
    """MuMu Player 12 adapter with automatic bundled adb.exe & MuMuManager launch."""

    def _resolved_adb_path(self) -> str:
        if self.config.adb_path == "adb" and self.config.install_dir:
            candidate = Path(self.config.install_dir) / "shell" / "adb.exe"
            if candidate.is_file():
                return str(candidate)
        return self.config.adb_path

    def launch_instance(self) -> tuple[bool, str]:
        if not self.config.install_dir:
            return False, "未配置 MuMu 12 安装目录，无法自动拉起"
        exe = Path(self.config.install_dir) / "shell" / "MuMuManager.exe"
        if not exe.is_file():
            return False, f"未找到 MuMuManager.exe（{exe}）"
        idx = str(self.config.instance_index if self.config.instance_index is not None else 0)
        self._check_stop()
        subprocess.Popen(
            [str(exe), "api", "-v", idx, "launch_player"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        )
        return True, f"已自动调用 MuMuManager 拉起实例 {idx}"


class LDPlayerAdapter(GenericAdbAdapter):
    """LDPlayer adapter with automatic bundled adb.exe, ldconsole launch & emulator-555x fallback."""

    def __init__(self, config: EmulatorConfig) -> None:
        super().__init__(config)
        self._active_serial: str | None = config.adb_endpoint

    def _resolved_adb_path(self) -> str:
        if self.config.adb_path == "adb" and self.config.install_dir:
            candidate = Path(self.config.install_dir) / "adb.exe"
            if candidate.is_file():
                return str(candidate)
        return self.config.adb_path

    def launch_instance(self) -> tuple[bool, str]:
        if not self.config.install_dir:
            return False, "未配置雷电模拟器安装目录，无法自动拉起"
        exe = Path(self.config.install_dir) / "ldconsole.exe"
        if not exe.is_file():
            exe = Path(self.config.install_dir) / "dnconsole.exe"
        if not exe.is_file():
            return False, f"未找到 ldconsole.exe（{self.config.install_dir}）"
        idx = str(self.config.instance_index if self.config.instance_index is not None else 0)
        self._check_stop()
        subprocess.Popen(
            [str(exe), "launch", "--index", idx],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        )
        return True, f"已自动调用 ldconsole 拉起实例 {idx}"

    def launch_arknights(self, server: ServerRegion) -> tuple[bool, str]:
        ok, msg = super().launch_arknights(server)
        if ok:
            return ok, msg
        if self.config.install_dir:
            exe = Path(self.config.install_dir) / "ldconsole.exe"
            if not exe.is_file():
                exe = Path(self.config.install_dir) / "dnconsole.exe"
            if exe.is_file():
                pkg = ARKNIGHTS_PACKAGES.get(server, "com.hypergryph.arknights")
                idx = str(self.config.instance_index if self.config.instance_index is not None else 0)
                self._check_stop()
                try:
                    subprocess.run(
                        [str(exe), "runapp", "--index", idx, "--packagename", pkg],
                        capture_output=True,
                        timeout=10.0,
                        check=False,
                        creationflags=NO_WINDOW,
                    )
                    return True, f"已通过 ldconsole 拉起游戏（{pkg}）"
                except (OSError, subprocess.SubprocessError):
                    pass
        return ok, msg

    def _adb_cmd(self, *args: str) -> list[str]:
        cmd = [self._resolved_adb_path()]
        serial = self._active_serial or self.config.adb_endpoint
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)
        return cmd

    def is_connected(self) -> bool:
        if super().is_connected():
            return True
        # LDPlayer often exposes emulator-(port-1) (e.g. 127.0.0.1:5557 -> emulator-5556)
        ep = self.config.adb_endpoint or ""
        if ":" in ep:
            port_str = ep.rsplit(":", 1)[-1]
            if port_str.isdigit():
                alt = f"emulator-{int(port_str) - 1}"
                self._active_serial = alt
                try:
                    out = self._run("get-state", timeout=5.0).decode("utf-8", errors="replace").strip()
                    if out == "device":
                        return True
                except EmulatorError:
                    pass
                self._active_serial = self.config.adb_endpoint
        return False


def create_emulator_adapter(config: EmulatorConfig) -> EmulatorAdapter | None:
    if config.type == EmulatorType.NONE:
        return None
    if config.type == EmulatorType.MUMU12:
        return MuMu12Adapter(config)
    if config.type == EmulatorType.LDPLAYER:
        return LDPlayerAdapter(config)
    return GenericAdbAdapter(config)
