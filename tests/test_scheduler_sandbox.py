"""Tests for scheduler sandbox isolation, protected task prefixes, and external MAA lock checks."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from core.adapters.maa_runner import detect_active_external_lock
from core.adapters.scheduler_win import (
    delete_managed_windows_tasks,
    read_scheduled_tasks,
    sync_windows_tasks,
)


def test_sandbox_sync_read_and_clear_stay_local(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_windows_tasks.json"
    times = [
        {"time": "08:30", "purpose": "早班测试"},
        {"time": "20:00", "purpose": "晚班测试"},
    ]

    preview = sync_windows_tasks(
        "ArkConsoleDev-",
        times,
        action_exe="python.exe",
        dry_run=True,
        sandbox_file=sandbox,
    )
    assert preview["ok"] is True
    assert preview["mode"] == "sandbox-dry-run"
    assert not sandbox.exists()

    applied = sync_windows_tasks(
        "ArkConsoleDev-",
        times,
        action_exe="python.exe",
        dry_run=False,
        sandbox_file=sandbox,
    )
    assert applied["ok"] is True
    assert applied["mode"] == "sandbox"
    assert applied["applied_count"] == 2
    assert sandbox.is_file()

    listed = read_scheduled_tasks("ArkConsoleDev-", enabled=True, sandbox_file=sandbox)
    assert listed["ok"] is True
    assert listed["sandbox"] is True
    assert [row["name"] for row in listed["items"]] == [
        "ArkConsoleDev-Shift-0830",
        "ArkConsoleDev-Shift-2000",
    ]

    cleared = delete_managed_windows_tasks("ArkConsoleDev-", dry_run=False, sandbox_file=sandbox)
    assert cleared["ok"] is True
    assert cleared["mode"] == "sandbox"
    assert cleared["removed_count"] == 2

    listed_after = read_scheduled_tasks("ArkConsoleDev-", enabled=True, sandbox_file=sandbox)
    assert listed_after["items"] == []


@pytest.mark.parametrize(
    "bad_prefix",
    ["明日方舟-", "明日方舟", "MaaWakeup_", "DSH-", "每日定时关机"],
)
def test_protected_production_prefixes_are_blocked(tmp_path: Path, bad_prefix: str) -> None:
    sandbox = tmp_path / "sandbox_windows_tasks.json"
    with pytest.raises(ValueError, match="受保护的生产日常任务前缀"):
        sync_windows_tasks(
            bad_prefix,
            [{"time": "09:00", "purpose": "误操作测试"}],
            action_exe="python.exe",
            dry_run=False,
            sandbox_file=sandbox,
        )
    with pytest.raises(ValueError, match="受保护的生产日常任务前缀"):
        delete_managed_windows_tasks(bad_prefix, dry_run=False, sandbox_file=sandbox)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exclusive lock semantics")
def test_external_lock_detection_blocks_when_held(tmp_path: Path) -> None:
    import msvcrt

    lock_file = tmp_path / ".maa.lock"
    lock_file.write_bytes(b"")

    assert detect_active_external_lock([str(lock_file)]) is None

    fd = os.open(str(lock_file), os.O_RDWR)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        assert detect_active_external_lock([str(lock_file)]) == str(lock_file)
    finally:
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        os.close(fd)

    assert detect_active_external_lock([str(lock_file)]) is None
