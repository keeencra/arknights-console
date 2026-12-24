"""Multi-account monthly card tracker with automatic MAA log & archive verification.

Supports any account with monthly_card.enabled=True (no hardcoded single-account assumptions).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.config import AccountConfig, MonthlyCardConfig

BEIJING_TZ = timezone(timedelta(hours=8))
TIME_PREFIX = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?\]")


def game_date(now: datetime | None = None, reset_hour_utc8: int = 4) -> str:
    """Return Arknights server game date (YYYY-MM-DD), resetting at Beijing 04:00."""
    current = (now or datetime.now(UTC)).astimezone(BEIJING_TZ)
    shifted = current - timedelta(hours=reset_hour_utc8)
    return shifted.strftime("%Y-%m-%d")


def _next_day_str(day_str: str) -> str:
    d = date.fromisoformat(day_str) + timedelta(days=1)
    return d.isoformat()


def _game_day_start_ts(day_str: str, reset_hour_utc8: int = 4) -> float:
    d = date.fromisoformat(day_str)
    dt = datetime(d.year, d.month, d.day, reset_hour_utc8, 0, 0, tzinfo=BEIJING_TZ)
    return dt.timestamp()


def _scan_log_in_window(
    file_path: Path,
    today: str,
    next_day: str,
    matcher: Callable[[str], bool],
) -> str | None:
    if not file_path.is_file():
        return None
    info = file_path.stat()
    if info.st_size == 0 or info.st_mtime < _game_day_start_ts(today):
        return None

    start_stamp = f"{today} 04:00:00"
    end_stamp = f"{next_day} 04:00:00"
    with file_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not matcher(line):
                continue
            m = TIME_PREFIX.match(line)
            if not m:
                continue
            stamp = m.group(1)
            if start_stamp <= stamp < end_stamp:
                return stamp
    return None


def auto_verify_today(
    account: AccountConfig,
    account_dir: Path,
    today: str,
) -> dict[str, Any] | None:
    """Verify today's monthly card login claim via 3-tier local evidence."""
    next_day = _next_day_str(today)
    if account.maa_dir:
        debug_dir = Path(account.maa_dir) / "debug"

        # 1. Direct evidence: MAA OCR detected/completed TodaysSupplies popup
        def _asst_match(line: str) -> bool:
            return (
                ("SubTaskCompleted" in line and '"task":"TodaysSupplies"' in line)
                or "OcrDetect StartUp@TodaysSupplies" in line
            )

        for name in ("asst.log", "asst.bak.log"):
            stamp = _scan_log_in_window(debug_dir / name, today, next_day, _asst_match)
            if stamp:
                return {
                    "source": "auto_todays_supplies",
                    "verified_at": stamp,
                    "evidence": f"MAA {stamp[11:16]} 领取时核实",
                }

        # 2. Fallback: MAA completed StartUp ("开始唤醒")
        stamp = _scan_log_in_window(
            debug_dir / "gui.log",
            today,
            next_day,
            lambda line: "完成任务: 开始唤醒" in line,
        )
        if stamp:
            return {
                "source": "auto_maa_wakeup",
                "verified_at": stamp,
                "evidence": f"MAA {stamp[11:16]} 登录时核实",
            }

    # 3. Fallback: today's archived depot or operator box exists
    for suffix in ("_DepotData.json", "_OperBoxData.json"):
        candidate = account_dir / f"{today}{suffix}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            mtime = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC).isoformat()
            return {
                "source": "auto_archive",
                "verified_at": mtime,
                "evidence": "依据今日数据归档核实",
            }

    return None


def calculate_monthly_card(
    card: MonthlyCardConfig,
    *,
    now: datetime | None = None,
    confirmed: bool = False,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not card.observed_on or card.remaining_days < 1:
        raise ValueError("请核对月卡记录日期和剩余天数")

    today = game_date(now)
    day_obj = date.fromisoformat(today)
    first_obj = date.fromisoformat(card.observed_on)
    if day_obj < first_obj:
        raise ValueError("请核对月卡记录日期和剩余天数")

    last_obj = first_obj + timedelta(days=card.remaining_days - 1)
    until = (last_obj - day_obj).days
    remaining = max(0, until + 1)
    future = max(0, until)

    if until < 0:
        status = "已过预计到期日，请确认是否已续费"
    elif until == 0:
        status = "今天是最后一天，记得续费"
    elif until in card.alert_days:
        status = f"还有 {until} 天到期，记得续费"
    else:
        status = None

    auto_verified = bool(meta and meta.get("auto_verified"))
    evidence = meta.get("evidence") if meta else None

    if until < 0:
        claim = None
    elif confirmed:
        claim = f"今日已领取（{evidence}）" if evidence else "今日已领取"
    else:
        claim = "今天还没登录，MAA 登录后会自动核实"

    forecast = f"之后还能领 {future * 200} 合成玉、{future} 瓶理智药" if future else ""
    text = " · ".join(p for p in (status, claim, f"到期日 {last_obj.isoformat()}", forecast) if p)

    return {
        "enabled": True,
        "today": today,
        "last_day": last_obj.isoformat(),
        "remaining_days": remaining,
        "future_orundum": future * 200,
        "future_potions": future,
        "future_sanity": future * 80,
        "confirmed_today": bool(confirmed and remaining > 0),
        "auto_verified": bool(confirmed and remaining > 0 and auto_verified),
        "source": (meta.get("source") if meta else None) or ("manual" if confirmed else None),
        "evidence": evidence,
        "alert": until < 0 or until in card.alert_days,
        "text": text,
    }


def _receipt_path(receipt_dir: Path, today: str) -> Path:
    return receipt_dir / f"{today}.json"


def _save_receipt(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def evaluate_account_monthly_card(
    account: AccountConfig,
    account_dir: Path,
    *,
    receipt_dir: Path | None = None,
    now: datetime | None = None,
    cache_receipt: bool = True,
) -> dict[str, Any] | None:
    """Evaluate monthly card status for one account, auto-verifying and caching receipt if needed."""
    if not account.monthly_card.enabled:
        return None

    current = now or datetime.now(UTC)
    today = game_date(current)
    rpath = _receipt_path(receipt_dir or (account_dir / "monthly_card"), today)

    confirmed = False
    meta: dict[str, Any] | None = None
    if rpath.is_file():
        try:
            receipt = json.loads(rpath.read_text(encoding="utf-8-sig"))
            if (
                receipt.get("account") == account.id
                and receipt.get("game_date") == today
                and receipt.get("confirmed") is True
            ):
                confirmed = True
                src = receipt.get("source") or "manual"
                meta = {
                    "auto_verified": bool(
                        receipt.get("auto_verified")
                        or (isinstance(src, str) and src.startswith("auto_"))
                    ),
                    "source": src,
                    "evidence": receipt.get("evidence"),
                }
        except (OSError, ValueError, TypeError):
            confirmed = False

    try:
        if not confirmed:
            base = calculate_monthly_card(account.monthly_card, now=current, confirmed=False)
            if base["remaining_days"] > 0:
                verified = auto_verify_today(account, account_dir, today)
                if verified:
                    confirmed = True
                    meta = {
                        "auto_verified": True,
                        "source": verified["source"],
                        "evidence": verified["evidence"],
                    }
                    if cache_receipt:
                        _save_receipt(
                            rpath,
                            {
                                "account": account.id,
                                "game_date": today,
                                "confirmed": True,
                                "auto_verified": True,
                                "source": verified["source"],
                                "evidence": verified["evidence"],
                                "verified_at": verified["verified_at"],
                                "recorded_at": current.isoformat(),
                            },
                        )
        return {
            "account": account.id,
            "name": account.name,
            **calculate_monthly_card(
                account.monthly_card,
                now=current,
                confirmed=confirmed,
                meta=meta,
            ),
        }
    except (OSError, ValueError, TypeError) as exc:
        return {
            "enabled": True,
            "account": account.id,
            "name": account.name,
            "alert": True,
            "text": f"月卡状态无法读取，请检查配置。{exc}",
        }


def confirm_monthly_card_today(
    account: AccountConfig,
    account_dir: Path,
    *,
    receipt_dir: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Manually record today's monthly card receipt for one account."""
    current = now or datetime.now(UTC)
    today = game_date(current)
    payload = {
        "account": account.id,
        "game_date": today,
        "confirmed": True,
        "auto_verified": False,
        "source": "manual",
        "evidence": "控制台手动确认",
        "recorded_at": current.isoformat(),
    }
    target_dir = receipt_dir or (account_dir / "monthly_card")
    _save_receipt(_receipt_path(target_dir, today), payload)
    return (
        evaluate_account_monthly_card(account, account_dir, receipt_dir=target_dir, now=current)
        or payload
    )
