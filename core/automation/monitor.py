"""Passive observers only. No device, scheduler, action retries or audit writes."""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.automation.run_reports import Archive, Incident, Run, Task
from core.config import AppConfig
from core.planners.monthly_card import game_date

_TOAST = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]
$xml = [Windows.Data.Xml.Dom.XmlDocument]::new()
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/></binding></visual></toast>')
$nodes = $xml.GetElementsByTagName('text')
$nodes.Item(0).InnerText = $env:ARK_CONSOLE_TITLE
$nodes.Item(1).InnerText = $env:ARK_CONSOLE_BODY
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Arknights Console').Show($toast)
"""


def _toast(title: str, body: str):
    # No profile registration, network channels, interpolation or execution-policy changes.
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", _TOAST],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={**os.environ, "ARK_CONSOLE_TITLE": title, "ARK_CONSOLE_BODY": body},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )


class Monitor:
    def __init__(self):
        self.lock = threading.RLock()
        self.run: Run | None = None
        self.archive: Archive | None = None
        self.step_since = None
        self.retry_at = None
        self.archive_error = False
        self.desktop_error = False
        self.fallback: dict | None = None

    @contextmanager
    def _observe(self):
        with self.lock:
            try:
                yield
            except Exception:
                self.archive_error = True
                logging.getLogger(__name__).warning("Autopilot report unavailable", exc_info=True)

    @property
    def active_id(self) -> str | None:
        with self.lock:
            return self.run.id if self.run and not self.run.finished_at else None

    def start(self, data_dir: Path, plan: dict, started_at: str):
        with self._observe():
            self.run = self.step_since = self.retry_at = None
            self.archive = Archive(data_dir)
            self.run = Run.start(plan, started_at)
            self.archive.save(self.run)

    def step(self):
        with self.lock:
            self.step_since = datetime.now(UTC)
            self.retry_at = None

    def retry(self, account_id: str, delay: int):
        with self._observe():
            if self.run:
                self.retry_at = datetime.now(UTC) + timedelta(seconds=delay)
                self.run.retries[account_id] = self.run.retries.get(account_id, 0) + 1
                self.archive.save(self.run)

    def record(self, result: dict, issue: str | None):
        with self._observe():
            self.step_since = self.retry_at = None
            if self.run:
                # Allow-list only. No exceptions, OCR, names, game UIDs, paths or plan tokens.
                self.run.tasks.append(
                    Task(
                        issue=issue,
                        **{
                            k: result[k]
                            for k in (
                                "account_id",
                                "step",
                                "outcome",
                                "round",
                                "verified_count",
                                "pending_id",
                            )
                            if k in result
                        },
                    )
                )
                self.archive.save(self.run)

    def incident(self, account_id: str, step: str, kind: str):
        with self._observe():
            if self.run:
                self.run.incidents.append(Incident(account_id=account_id, step=step, kind=kind))
                if kind == "restored":
                    self.retry_at = None
                self.archive.save(self.run)

    def _deliver(self, config: AppConfig, run: Run):
        if config.demo_mode or config.safety.read_only_mode or os.name != "nt":
            return
        settings = config.notifications
        if run.state == "completed":
            if not settings.desktop_completed:
                return
            title = "明日方舟 · 托管完成"
            body = f"处理 {len(run.tasks)} 项，核验 {sum(t.verified_count for t in run.tasks)} 次。请查看运行日报。"
        else:
            if not settings.desktop_alerts:
                return
            title = "明日方舟 · 托管提醒"
            body = {
                "missed": "已错过定时轮换，不补跑。",
                "cancelled": "定时检查未通过，后续轮换已取消。",
                "pending": "有提交结果待核实，请先确认游戏内结果，勿重复操作。",
                "stopped": "托管已停止，请核对已提交操作。",
                "partial": "托管仅部分完成，请查看运行日报。",
            }.get(run.state, "本轮未正常完成，请查看运行日报。")

        def send():
            try:
                _toast(title, body)
            except (OSError, KeyError, subprocess.SubprocessError, RuntimeError):
                with self.lock:
                    self.desktop_error = True

        try:
            threading.Thread(target=send, name="ark-console-notification", daemon=True).start()
        except RuntimeError:
            self.desktop_error = True

    def _close(self, archive: Archive, config: AppConfig, run: Run):
        try:
            archive.save(run)
        except Exception:
            self.fallback = run.summary(None)
            raise
        finally:
            # Called only once at the terminal transition. GETs and restarts never resend.
            self._deliver(config, run)

    def finish(self, config: AppConfig, state: str):
        with self._observe():
            if self.run and not self.run.finished_at:
                self.run.state = state
                self.run.finished_at = datetime.now(UTC)
                self._close(self.archive, config, self.run)

    def timer_alert(self, data_dir: Path, config: AppConfig, slot: str, state: str):
        with self._observe():
            now = datetime.now(UTC)
            self._close(
                Archive(data_dir),
                config,
                Run(mode="timer", state=state, slot=slot, started_at=now, finished_at=now),
            )

    def status(self, data_dir: Path, step_verified: int = 0, checking: bool = False) -> dict:
        with self.lock:
            now = datetime.now(UTC)
            progress = None
            if self.active_id:
                run = self.run
                progress = {
                    **run.summary(self.active_id),
                    "step_verified": step_verified,
                    "checking": checking,
                    "step_since": self.step_since,
                    "retry_at": self.retry_at if self.retry_at and self.retry_at > now else None,
                    "accounts": [
                        {
                            "account_id": k,
                            "total": None if run.mode == "batch" else n,
                            "processed": sum(t.account_id == k for t in run.tasks),
                            "retries": run.retries.get(k, 0),
                        }
                        for k, n in run.planned.items()
                    ],
                }
            notices, warnings = [], []
            try:
                notices, damaged = Archive(data_dir).notices(self.active_id)
                if damaged:
                    warnings.append("部分通知记录损坏，请核对操作台账。")
            except (OSError, sqlite3.Error, ValueError):
                warnings.append("无法读取本地运行报告，请核对操作台账。")
            if self.archive_error:
                warnings.append("运行报告写入异常，记录可能不全，请以操作台账为准。")
            if self.desktop_error:
                warnings.append("桌面通知未能发出，可在客户端查看结果。")
            if self.fallback:
                notices = [self.fallback] + [n for n in notices if n["id"] != self.fallback["id"]]
                notices.sort(key=lambda n: n["finished_at"] or n["started_at"], reverse=True)
            return {
                "day": game_date(now),
                "as_of": now,
                "progress": progress,
                "notices": notices[:8],
                "warnings": warnings,
            }
