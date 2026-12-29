"""Only synthetic process IDs and private temporary files, no MAA is launched."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.adapters import maa_runner as runner


def process_list(monkeypatch, output, returncode=0):
    run = Mock(return_value=SimpleNamespace(stdout=output, returncode=returncode))
    monkeypatch.setattr(runner.subprocess, "run", run)
    return run


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process handle")
def test_image_query_only_reads_own_executable():
    image = runner._process_image(os.getpid())
    # On Windows a virtual environment may start a launcher and a separate base interpreter.
    assert any(image.samefile(p) for p in {sys.executable, getattr(sys, "_base_executable", sys.executable)})


@pytest.mark.parametrize("data,code", [(b"", 0), (b"10\n", 0), (b"DONE\n", 1)])
def test_partial_query_fails_closed(monkeypatch, data, code):
    process_list(monkeypatch, data, code)
    with pytest.raises(OSError, match="无法确认"):
        runner._maa_is_running(Path("MAA.exe"))


@pytest.mark.parametrize("row", [b"0", b"-1", b"4294967296", b"3.1", b"", b"???"])
def test_malformed_or_missing_pid_is_busy(monkeypatch, row):
    process_list(monkeypatch, row + b"\nDONE\n")
    read = Mock(side_effect=AssertionError("bad pid"))
    monkeypatch.setattr(runner, "_process_image", read)
    assert runner._maa_is_running(Path("MAA.exe"))
    read.assert_not_called()


def test_no_instances_is_idle(monkeypatch, tmp_path):
    run = process_list(monkeypatch, b"DONE\r\n")
    assert not runner._maa_is_running(tmp_path / "MAA.exe")
    command = run.call_args.args[0][-1]
    assert "Name='MAA.exe'" in command and "-Property ProcessId" in command
    assert "CommandLine" not in command and "ExecutablePath" not in command


def test_independent_instances_and_same_file_alias(monkeypatch, tmp_path):
    target = tmp_path / "MAA.exe"
    target.write_bytes(b"")
    folder = tmp_path / "同名的独立副本"
    folder.mkdir()
    other = folder / "MAA.exe"
    other.write_bytes(b"")
    process_list(monkeypatch, b"123\r\n456\r\nDONE\r\n")
    read = Mock(side_effect=[other, other, other, target])
    monkeypatch.setattr(runner, "_process_image", read)
    assert not runner._maa_is_running(target)
    assert runner._maa_is_running(target)
    assert [call.args[0] for call in read.call_args_list] == [123, 456, 123, 456]
    other.unlink()
    other.hardlink_to(target)
    monkeypatch.setattr(runner, "_process_image", lambda pid: other)
    assert runner._maa_is_running(target)


@pytest.mark.parametrize("reason", ["unavailable", "reused", "exited", "relative"])
def test_uncertain_origin_stays_busy(monkeypatch, tmp_path, reason):
    target = tmp_path / "MAA.exe"
    target.write_bytes(b"test")
    process_list(monkeypatch, b"123\r\nDONE\r\n")
    reused = tmp_path / "other.exe"
    reused.write_bytes(b"test")
    read = Mock(side_effect=PermissionError()) if reason == "unavailable" else Mock(
        return_value={
            "reused": reused,
            "exited": tmp_path / "missing" / "MAA.exe",
            "relative": Path("MAA.exe"),
        }[reason]
    )
    monkeypatch.setattr(runner, "_process_image", read)
    assert runner._maa_is_running(target)
