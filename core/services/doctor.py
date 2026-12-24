"""Environment diagnostics ('Doctor Check') for zero-friction troubleshooting."""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from core.adapters.emulator import create_emulator_adapter
from core.config import AppConfig
from core.planners.prts import PRTS_API
from core.services.overview import resolve_account_dir


def _check_prts_network(timeout: float = 12.0) -> dict[str, Any]:
    url = f"{PRTS_API}/copilot/query?page=1&limit=1"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"Accept": "application/json", "User-Agent": "arknights-console/0.1"},
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            ok = resp.status < 400
            return {
                "name": "PRTS 作业站网络",
                "status": "ok" if ok else "warn",
                "detail": f"HTTP {resp.status} · {elapsed_ms} ms ({PRTS_API})",
            }
    except (OSError, urllib.error.URLError) as exc:
        return {
            "name": "PRTS 作业站网络",
            "status": "warn",
            "detail": f"无法连接 {PRTS_API}：{exc}",
        }


def run_doctor_check(
    config: AppConfig,
    data_dir: Path,
    *,
    check_network: bool = True,
    check_device: bool = False,
) -> dict[str, Any]:
    """Run non-destructive environment checks for all configured accounts."""
    checks: list[dict[str, Any]] = []

    if check_network:
        checks.append(_check_prts_network())

    active = config.active_accounts()
    if not active:
        checks.append(
            {
                "name": "账号配置",
                "status": "warn",
                "detail": "尚未配置任何启用账号（当前处于 Demo 演示模式）",
            }
        )

    for acc in active:
        prefix = f"[{acc.name}] "
        if not acc.maa_dir:
            checks.append({"name": f"{prefix}MAA 目录", "status": "warn", "detail": "未配置 MAA 路径"})
        else:
            maa_root = Path(acc.maa_dir)
            cfg_ok = (maa_root / "config" / "gui.new.json").is_file()
            log_ok = (maa_root / "debug" / "gui.log").is_file()
            if cfg_ok and log_ok:
                checks.append(
                    {"name": f"{prefix}MAA 目录", "status": "ok", "detail": f"已就绪（{maa_root}）"}
                )
            elif maa_root.is_dir():
                missing = [
                    p
                    for p, ok in (("config/gui.new.json", cfg_ok), ("debug/gui.log", log_ok))
                    if not ok
                ]
                checks.append(
                    {
                        "name": f"{prefix}MAA 目录",
                        "status": "warn",
                        "detail": f"目录存在但缺少：{', '.join(missing)}",
                    }
                )
            else:
                checks.append(
                    {"name": f"{prefix}MAA 目录", "status": "error", "detail": f"目录不存在：{maa_root}"}
                )

        acc_dir = resolve_account_dir(acc, data_dir)
        has_box = (acc_dir / "latest_OperBoxData.json").is_file()
        has_depot = (acc_dir / "latest_DepotData.json").is_file()
        checks.append(
            {
                "name": f"{prefix}账号导出数据",
                "status": "ok" if (has_box and has_depot) else "warn",
                "detail": (
                    f"Box={'有' if has_box else '缺'}，仓库={'有' if has_depot else '缺'}（{acc_dir}）"
                ),
            }
        )

        if not check_device:
            continue
        adapter = create_emulator_adapter(acc.emulator)
        if adapter is None:
            checks.append(
                {"name": f"{prefix}模拟器 / ADB", "status": "ok", "detail": "未启用模拟器连接"}
            )
        else:
            connected = adapter.is_connected()
            checks.append(
                {
                    "name": f"{prefix}模拟器 / ADB",
                    "status": "ok" if connected else "warn",
                    "detail": (
                        f"ADB 已连接（{acc.emulator.adb_endpoint or 'default'}）"
                        if connected
                        else f"模拟器当前未运行（{acc.emulator.adb_endpoint or 'default'}），需画面识别或全托管时再启动即可"
                    ),
                }
            )

    summary = {
        "ok": sum(1 for c in checks if c["status"] == "ok"),
        "warn": sum(1 for c in checks if c["status"] == "warn"),
        "error": sum(1 for c in checks if c["status"] == "error"),
    }
    return {"summary": summary, "checks": checks}
