"""Reuse one local OCR engine during a single battle. No shared service or capture cache."""

import json
import queue
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from core.automation.session import ActionBlocked
from core.automation.vision import NO_WINDOW, run_windows_ocr, windows_ocr_script


@contextmanager
def battle_reader():
    if sys.platform != "win32":
        yield run_windows_ocr
        return
    with tempfile.TemporaryDirectory(prefix="arkconsole-battle-") as folder:
        path = Path(folder) / "frame.png"
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            windows_ocr_script(path, repeat=True),
        ]
        replies = queue.SimpleQueue()
        process = None
        worker = None

        def listen(stream):
            try:
                for line in stream:
                    replies.put(line)
            finally:
                replies.put(None)

        def read(image):
            nonlocal process, worker
            try:
                if process is None:
                    process = subprocess.Popen(
                        cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        creationflags=NO_WINDOW,
                    )
                    worker = threading.Thread(target=listen, args=(process.stdout,), daemon=True)
                    worker.start()
                image.save(path, format="PNG", compress_level=1)
                process.stdin.write(b"frame\n")
                process.stdin.flush()
                line = replies.get(timeout=4)
                if line is None:
                    raise ActionBlocked("本场文字识别进程已退出。")
                rows = json.loads(line)
                if not isinstance(rows, list):
                    raise ActionBlocked("战斗画面识别结果格式无效。")
                return [r for r in rows if isinstance(r, dict) and r.get("text")]
            except (queue.Empty, OSError, ValueError) as exc:
                raise ActionBlocked("无法及时读取本场战斗画面。") from exc

        try:
            yield read
        finally:
            if process is not None:
                try:
                    process.stdin.close()
                    process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=3)
                worker.join(timeout=1)
                process.stdout.close()
