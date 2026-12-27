"""Server-side daily rotation scope. The calendar never grants permission to run."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from core.automation import cert_policy, event_rotation, reward_policy
from core.automation.daily_policy import DAILY
from core.automation.ledger import REWARD_TARGETS
from core.config import AccountConfig, AppConfig, EmulatorType, RotationConfig
from core.planners.monthly_card import BEIJING_TZ

Mode = Literal["now", "timed", "resume"]


def slots(settings: RotationConfig, now: datetime) -> list[str]:
    start = now.astimezone(BEIJING_TZ)
    end = start + timedelta(days=settings.days)
    times = []
    for offset in range(settings.days + 1):
        for label in settings.times:
            hour, minute = map(int, label.split(":"))
            candidate = (start + timedelta(days=offset)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            if start < candidate <= end:
                times.append(candidate.isoformat())
    return times


def members(config: AppConfig) -> list[AccountConfig]:
    return sorted(
        (
            a
            for a in config.active_accounts()
            if a.autopilot.enabled
            and a.autopilot.rotate
            and (a.autopilot.reward_claims or event_rotation.selected(a.autopilot) or cert_policy.selected(a.autopilot)
                 or any(getattr(a.autopilot.daily, k) for k in DAILY))
        ),
        key=lambda a: a.autopilot.rotation_order,
    )


def validate_binding(a: AccountConfig, config: AppConfig) -> None:
    p, e = a.autopilot, a.emulator
    if not p.launch_instance:
        return
    if not p.auto_login or e.type not in (EmulatorType.MUMU12, EmulatorType.LDPLAYER):
        raise ValueError("启动模拟器需开启自动登录并选择 MuMu 12 或雷电。")
    if not e.install_dir or not Path(e.install_dir).is_absolute() or e.instance_index is None:
        raise ValueError("请填写模拟器安装目录的绝对路径和明确的实例编号。")
    if not re.fullmatch(r"(?:127\.0\.0\.1:|emulator-)[1-9][0-9]{0,4}", e.adb_endpoint or ""):
        raise ValueError("启动模拟器时请绑定本机回环端口或明确的 emulator 序列号。")
    for other in config.active_accounts():
        b = other.emulator
        if (
            other.id != a.id
            and b.type == e.type
            and b.install_dir
            and Path(b.install_dir).resolve() == Path(e.install_dir).resolve()
            and b.instance_index == e.instance_index
        ):
            raise ValueError("多个账号共用同一模拟器实例，禁止自动拉起。")


def describe(config: AppConfig, mode: Mode, now: datetime) -> dict:
    return {
        **config.rotation.model_dump(),
        "mode": mode,
        "slots": slots(config.rotation, now) if mode == "timed" else [],
        "queue": [
            {
                "id": a.id,
                "name": a.name,
                "order": a.autopilot.rotation_order,
                "auto_login": a.autopilot.auto_login,
                "launch_instance": a.autopilot.launch_instance,
                "instance": a.emulator.instance_index,
                "emulator": a.emulator.type,
                "server": a.server,
                "endpoint": a.emulator.adb_endpoint,
                "uid": a.autopilot.expected_uid,
            }
            for a in members(config)
        ],
    }


def check_due(approved: dict, current: dict, slot: str) -> None:
    """Quotas can shrink at runtime. An unreviewed action, device or template cannot be added."""
    if (
        slot not in approved["rotation"]["slots"]
        or approved["rotation"]["queue"] != current["rotation"]["queue"]
    ):
        raise RuntimeError("轮换时段或设备与授权不符。")
    then = {(a["account_id"], a["step"]): a for a in approved["actions"]}
    now = {(a["account_id"], a["step"]): a for a in current["actions"]}
    if then.keys() != now.keys():
        raise RuntimeError("日常任务范围已变化。")
    for key, row in now.items():
        if row.get("blocked_code") == "already_claimed":
            continue
        previous = then[key]
        if (
            (row["step"] not in DAILY and row["step"] not in REWARD_TARGETS
             and row["step"] not in event_rotation.STEPS and row["step"] != cert_policy.STEP)
            or (row["step"] == cert_policy.STEP and not cert_policy.matches_slot(previous, row, slot))
            or not event_rotation.matches(previous, row, slot)
            or not reward_policy.matches(previous, row, slot)
            or row.get("blocked_reason")
            or previous.get("blocked_reason")
            or any(
                row.get(k) != previous.get(k)
                for k in (
                    "expected_uid",
                    "endpoint",
                    "daily_digest",
                    "reward_digest",
                    "spends_currency",
                    "uses_resources",
                )
            )
        ):
            raise RuntimeError("任务、识别资源或设备检查不通过，已撤销定时授权。")


def utc_now():
    return datetime.now(UTC)
