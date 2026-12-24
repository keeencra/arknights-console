"""Local task sandbox and owned Windows data-collection tasks."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from core.automation.safety import EmergencyStopSignal
from core.config import DEFAULT_PROTECTED_PREFIXES, AppConfig

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
MARKER = "Arknights Console - scheduled data collection v1"
COLLECTION_SKIPPED = 3

STATE_LABELS: dict[int, str] = {0: "未知", 1: "已禁用", 2: "排队中", 3: "就绪", 4: "运行中"}
RESULT_LABELS: dict[int, str] = {
    0: "成功",
    1: "脚本报错",
    2: "脚本报错",
    COLLECTION_SKIPPED: "当前配置不允许采集，已跳过",
    267008: "已就绪",
    267009: "正在运行",
    267010: "已禁用",
    267011: "尚未运行",
    267012: "没有更多运行",
    267014: "被手动终止",
    2147942402: "找不到脚本文件",
    2147750687: "上一次还在运行，本次跳过",
    3221225786: "中途被强制结束",
}


class ScheduleChanged(RuntimeError):
    """The preview no longer matches the requested operation or the stored tasks."""


class ScheduleUnavailable(RuntimeError):
    """The scheduler could not reliably inspect or verify the task list."""


def validate_managed_prefix(
    prefix: str,
    protected_prefixes: Sequence[str] | None = None,
) -> str:
    cleaned = prefix.strip()
    if not re.fullmatch(r"[\w .-]{4,128}", cleaned):
        raise ValueError("任务前缀需为 4 至 128 个文字、数字、空格、点、下划线或短横线。")
    for protected in (*DEFAULT_PROTECTED_PREFIXES, *(protected_prefixes or ())):
        reserved = protected.strip().casefold()
        name = cleaned.casefold()
        if reserved and (name.startswith(reserved) or reserved.startswith(name)):
            raise ValueError(f"定时任务前缀与受保护的生产日常任务前缀「{protected}」冲突。")
    return cleaned


def _normalize(prefix: str, times: list[dict[str, str]]) -> list[dict[str, str]]:
    if not times:
        raise ValueError("同步至少需要一个时间点。如需移除全部任务，请使用清除预览。")
    tasks = {}
    for row in times:
        clock = row.get("time", "").strip()
        if not TIME.fullmatch(clock):
            raise ValueError("定时采集时间必须为有效的 24 小时制 HH:mm。")
        name = prefix + "Shift-" + clock.replace(":", "")
        tasks.setdefault(
            name,
            {
                "name": name,
                "time": clock,
                "purpose": row.get("purpose") or "定时采集本地数据",
            },
        )
    return list(tasks.values())


def _load_sandbox_store(path: Path) -> list[dict[str, Any]]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise ScheduleUnavailable("沙盒任务文件损坏，已保留原文件。") from exc
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"] for row in rows
    ):
        raise ScheduleUnavailable("沙盒任务格式无效，已保留原文件。")
    if len({r["name"].casefold() for r in rows}) != len(rows):
        raise ScheduleUnavailable("沙盒存在重名任务，已保留原文件。")
    return rows


def _save_sandbox_store(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(rows, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


# Prefixes, paths and arguments are JSON data, never interpolated into PowerShell.
# Only root tasks with our exact marker AND action belong to this configuration.
_PS_LIST = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$p = $env:ARK_CONSOLE_TASKS | ConvertFrom-Json
$pattern = '^' + [regex]::Escape($p.prefix) + 'Shift-(?:[01][0-9]|2[0-3])[0-5][0-9]$'
$tasks = @(Get-ScheduledTask -TaskPath '\' | Where-Object { $_.TaskName -match $pattern })
function Test-Owned($task) {
    $a = @($task.Actions)
    return ($task.Description -ceq $p.marker -and $a.Count -eq 1 -and
        $a[0].Execute -eq $p.exe -and $a[0].Arguments -ceq $p.args -and
        $a[0].WorkingDirectory -eq $p.cwd)
}
"""

_PS_READ = (
    _PS_LIST
    + r"""
$rows = @(foreach ($t in $tasks) {
    if (-not (Test-Owned $t)) {
        [pscustomobject]@{name=$t.TaskName; owned=$false}
        continue
    }
    $info = Get-ScheduledTaskInfo -TaskName $t.TaskName -TaskPath '\'
    $g = @($t.Triggers)
    $clock = $null
    if ($g.Count -eq 1 -and $g[0].Enabled -and $g[0].DaysInterval -eq 1 -and
        $g[0].CimClass.CimClassName -eq 'MSFT_TaskDailyTrigger' -and
        -not $g[0].Repetition.Interval -and -not $g[0].EndBoundary -and $t.Settings.Enabled) {
        $clock = ([datetime]$g[0].StartBoundary).ToString('HH:mm')
    }
    [pscustomobject]@{
        name=$t.TaskName; owned=$true; schedule=$clock; state=[int]$t.State
        lastRun=$(if ($info.LastRunTime) { $info.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss') } else { $null })
        nextRun=$(if ($info.NextRunTime) { $info.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss') } else { $null })
        lastResult=[int64]$info.LastTaskResult
    }
})
ConvertTo-Json -InputObject $rows -Depth 3 -Compress
"""
)

_PS_WRITE = (
    _PS_LIST
    + r"""
$owned = @($tasks | Where-Object { Test-Owned $_ })
foreach ($name in $p.existing) {
    if ($name -notin $owned.TaskName) { throw 'Task ownership changed. Preview again.' }
}
if ($owned.Count -ne $p.existing.Count) { throw 'Task list changed. Preview again.' }
foreach ($item in $p.create) {
    if ($item.name -in $tasks.TaskName) { throw 'Task already exists. Preview again.' }
}
foreach ($item in $p.create) {
    $act = New-ScheduledTaskAction -Execute $p.exe -Argument $p.args -WorkingDirectory $p.cwd
    $at = [datetime]::ParseExact($item.time, 'HH:mm', [cultureinfo]::InvariantCulture)
    $trg = New-ScheduledTaskTrigger -Daily -At $at
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $item.name -TaskPath '\' -Action $act -Trigger $trg -Settings $set -Description $p.marker | Out-Null
}
foreach ($name in $p.remove) {
    $task = Get-ScheduledTask -TaskPath '\' -TaskName $name
    if (-not (Test-Owned $task) -or [int]$task.State -in @(2, 4)) { throw 'Task busy or ownership changed.' }
    Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false
}
"""
)


def _run_ps(script: str, payload: dict[str, Any]) -> str:
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "ARK_CONSOLE_TASKS": json.dumps(payload, ensure_ascii=True)},
        capture_output=True,
        timeout=20,
        check=False,
        creationflags=NO_WINDOW,
    )
    if proc.returncode:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ScheduleUnavailable(detail or f"Windows 任务计划程序返回 {proc.returncode}")
    return proc.stdout.decode("utf-8-sig")


@dataclass(frozen=True)
class TaskTarget:
    prefix: str
    sandbox_file: Path | None
    exe: str = ""
    args: str = ""
    cwd: str = ""

    @property
    def sandbox(self) -> bool:
        return self.sandbox_file is not None

    def _payload(self) -> dict[str, str]:
        if not self.exe or not self.args or not self.cwd:
            raise ScheduleUnavailable("缺少任务归属信息，无法管理 Windows 任务。")
        return {
            "marker": MARKER,
            "prefix": self.prefix,
            "exe": self.exe,
            "args": self.args,
            "cwd": self.cwd,
        }

    def inspect(self) -> tuple[list[dict[str, Any]], set[str]]:
        """Return only our tasks and the names of possible collisions."""
        pattern = re.compile(
            re.escape(self.prefix.casefold()) + r"shift-(?:[01][0-9]|2[0-3])[0-5][0-9]"
        )
        if self.sandbox_file is not None:
            rows = _load_sandbox_store(self.sandbox_file)
            return [r for r in rows if pattern.fullmatch(r["name"].casefold())], set()

        if sys.platform != "win32":
            raise ScheduleUnavailable("当前系统不支持 Windows 定时任务。")
        try:
            rows = json.loads(_run_ps(_PS_READ, self._payload()))
        except ValueError as exc:
            raise ScheduleUnavailable("无法解析 Windows 任务列表。") from exc
        if not isinstance(rows, list):
            raise ScheduleUnavailable("Windows 任务列表格式异常。")
        foreign: set[str] = set()
        seen: set[str] = set()
        items = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("name"), str)
                or not isinstance(row.get("owned"), bool)
            ):
                raise ScheduleUnavailable("无法核实任务名称或归属。")
            key = row["name"].casefold()
            if not pattern.fullmatch(key) or key in seen:
                raise ScheduleUnavailable("系统返回的任务名称不匹配或重复。")
            seen.add(key)
            if not row["owned"]:
                foreign.add(key)
                continue
            state, result = row.get("state"), row.get("lastResult")
            items.append(
                {
                    "name": row["name"],
                    "schedule": row.get("schedule") or "-",
                    "state": STATE_LABELS.get(state, "未知"),
                    "last_run": row.get("lastRun"),
                    "next_run": row.get("nextRun"),
                    "last_result": RESULT_LABELS.get(
                        result, str(result) if result is not None else "-"
                    ),
                }
            )
        return items, foreign

    def read(self, *, enabled: bool) -> dict[str, Any]:
        result = {
            "sandbox": self.sandbox,
            "enabled": enabled,
            "prefix": self.prefix,
            "supported": self.sandbox or sys.platform == "win32",
            "items": [],
            "error": None,
            "ok": True,
        }
        if not self.sandbox and not enabled:
            return result
        try:
            result["items"], _ = self.inspect()
        except (ScheduleUnavailable, OSError, subprocess.SubprocessError) as exc:
            result.update(ok=False, error=str(exc))
        return result

    def plan(self, times: list[dict[str, str]] | None, *, demo: bool = False) -> dict[str, Any]:
        """None denotes explicit clear. An empty or malformed sync cannot be a clear."""
        tasks = _normalize(self.prefix, times) if times is not None else []
        items, foreign = ([], set()) if demo else self.inspect()
        current = {r["name"]: r.get("schedule") for r in items}
        desired = {row["name"]: row["time"] for row in tasks}
        if any(name.casefold() in foreign for name in desired):
            raise ScheduleUnavailable("存在不属于当前客户端配置的同名任务，已拒绝覆盖。")
        if not self.sandbox and any(
            name in current and current[name] != clock for name, clock in desired.items()
        ):
            raise ScheduleUnavailable("现有同名采集任务的触发时间或启用状态不符，请先核对。")
        removed = sorted(current.keys() - desired.keys())
        if any(
            r["name"] in removed and r["state"] in ("运行中", "排队中")
            for r in items
            if not self.sandbox
        ):
            raise ScheduleUnavailable("计划移除的任务仍在运行或排队，请稍后再试。")
        return {
            "ok": True,
            "mode": "sandbox-dry-run" if self.sandbox else "dry-run",
            "prefix": self.prefix,
            "sandbox": self.sandbox,
            "tasks": tasks,
            "removed": removed,
            "current": current,
        }

    def apply(
        self, plan: dict[str, Any], *, stop_signal: EmergencyStopSignal | None = None
    ) -> dict[str, Any]:
        """Recheck the preview before writing, then independently read back the result."""
        tasks = plan["tasks"]
        if self.plan(tasks or None) != plan:
            raise ScheduleChanged("任务已变化，请重新预览。")
        current, removed = plan["current"], plan["removed"]
        desired = {row["name"]: row["time"] for row in tasks}
        if self.sandbox_file is not None:
            rows = _load_sandbox_store(self.sandbox_file)
            kept = [row for row in rows if row["name"] not in current]
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for task in tasks:
                kept.append(
                    {
                        "name": task["name"],
                        "state": "模拟任务",
                        "schedule": task["time"],
                        "purpose": task["purpose"],
                        "last_run": None,
                        "last_result": "沙盒不自动执行",
                        "next_run": None,
                        "updated_at": stamp,
                    }
                )
            if stop_signal:
                stop_signal.check()
            _save_sandbox_store(self.sandbox_file, kept)
        else:
            create = [{"name": n, "time": t} for n, t in desired.items() if n not in current]
            if stop_signal:
                stop_signal.check()
            if create or removed:
                _run_ps(
                    _PS_WRITE,
                    {
                        **self._payload(),
                        "existing": list(current),
                        "create": create,
                        "remove": removed,
                    },
                )

        rows, foreign = self.inspect()
        actual = {row["name"]: row.get("schedule") for row in rows}
        if actual != desired or any(n.casefold() in foreign for n in removed):
            raise ScheduleUnavailable("回读结果与预览不一致，请核实任务列表后重新预览。")
        return {
            **plan,
            "mode": "sandbox" if self.sandbox else "apply",
            "verified": True,
            "applied_count": len(tasks),
            "removed_count": len(removed),
        }


def collection_target(
    cfg: AppConfig,
    data_dir: Path,
    config_path: Path | None,
    work_root: Path,
    *,
    prefix: str | None = None,
) -> TaskTarget:
    scheduler = cfg.scheduler
    name = validate_managed_prefix(
        scheduler.windows_task_prefix if prefix is None else prefix, scheduler.protected_prefixes
    )
    # Demo previews may try another safe prefix. They never inspect or mutate the store.
    demo_preview = scheduler.sandbox_mode and (cfg.demo_mode or not cfg.active_accounts())
    if not demo_preview and name != scheduler.windows_task_prefix.strip():
        raise ValueError("只能管理当前配置中指定的任务前缀。")
    if scheduler.sandbox_mode:
        return TaskTarget(name, data_dir / "sandbox_windows_tasks.json")
    if not config_path:
        return TaskTarget(name, None)
    args = [] if getattr(sys, "frozen", False) else ["-m", "server.cli"]
    args += [
        "--collect",
        "--silent",
        "--config",
        str(config_path.resolve()),
        f"--scheduled-prefix={name}",
    ]
    return TaskTarget(name, None, sys.executable, subprocess.list2cmdline(args), str(work_root))


def read_scheduled_tasks(
    prefix: str = "ArknightsConsole-",
    *,
    enabled: bool = True,
    sandbox_file: Path | None = None,
) -> dict[str, Any]:
    return TaskTarget(validate_managed_prefix(prefix), sandbox_file).read(enabled=enabled)


def sync_windows_tasks(
    prefix: str,
    times: list[dict[str, str]],
    *,
    action_exe: str,
    action_args: str = "",
    working_dir: str | Path | None = None,
    dry_run: bool = True,
    sandbox_file: Path | None = None,
    protected_prefixes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compatibility entry point. Live writes require the confirmed API plan."""
    target = TaskTarget(
        validate_managed_prefix(prefix, protected_prefixes),
        sandbox_file,
        action_exe,
        action_args,
        str(working_dir or Path.cwd()),
    )
    if not target.sandbox and not dry_run:
        raise ScheduleChanged("请通过控制台预览并确认系统任务。")
    plan = target.plan(times)
    return plan if dry_run else target.apply(plan)


def delete_managed_windows_tasks(
    prefix: str,
    *,
    dry_run: bool = True,
    sandbox_file: Path | None = None,
    protected_prefixes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """A prefix alone never establishes ownership of a real Windows task."""
    target = TaskTarget(validate_managed_prefix(prefix, protected_prefixes), sandbox_file)
    if not target.sandbox and not dry_run:
        raise ScheduleChanged("请通过控制台预览并确认系统任务。")
    plan = target.plan(None)
    return plan if dry_run else target.apply(plan)
