"""Read-only account briefing. Never contact a device, a scheduler or a remote service."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.automation.ledger import Ledger
from core.config import AccountConfig, AppConfig, EmulatorType, ServerRegion
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services.accounts import read_account_snapshot, read_depot_file
from core.services.field_log import field_log
from core.services.game_progress import read_progress
from core.services.items import item_of
from core.services.overview import resolve_account_dir


def _history(folder: Path, snapshot: dict[str, Any], now: datetime) -> dict[str, Any]:
    days: dict[str, tuple[datetime, dict[str, int | float]]] = {}
    skipped = 0

    def record(at: str | None, counts: dict[str, int | float]) -> None:
        if not at or len(at) < 16 or not counts:
            raise ValueError("No observation")
        stamp = datetime.fromisoformat(at)
        if not stamp.tzinfo:
            stamp = stamp.replace(tzinfo=BEIJING_TZ)
        if stamp > now:
            raise ValueError("Future observation")
        day = game_date(stamp)
        if day not in days or stamp >= days[day][0]:
            days[day] = (stamp, counts)

    # Filename reflects import day. Compare only by the sync time inside each export.
    for path in sorted(folder.glob("????-??-??_DepotData.json"))[-30:]:
        try:
            counts, _, at = read_depot_file(path)
            record(at, counts)
        except (ValueError, TypeError, OverflowError, OSError):
            skipped += 1
    if snapshot["depot"]["present"]:
        try:
            record(snapshot["depot"]["synced_at"], snapshot["depot_counts"])
        except (ValueError, OverflowError):
            skipped += 1

    rows = [
        {"day": d, "at": days[d][0].isoformat(), "stock": days[d][1]} for d in sorted(days)[-30:]
    ]
    keys = set(snapshot["depot_counts"])
    for row in rows:
        keys.update(row["stock"])
    return {
        "rows": rows,
        "skipped": skipped,
        "current": snapshot["depot_counts"],
        "names": {key: item_of(key).name for key in sorted(keys)},
    }


def _access(account: AccountConfig, config: AppConfig, folder: Path, stopped: bool) -> dict:
    policy = account.autopilot
    safety = config.safety
    issues = []
    if stopped:
        issues.append("急停生效中，请先检查上一次操作。")
    try:
        pending = Ledger(folder).pending()
        if pending:
            own = sum(row["account_id"] == account.id for row in pending)
            issues.append(f"共 {len(pending)} 笔未决提交，本号 {own} 笔。请在全托管核对结果。")
    except (OSError, TypeError, ValueError, sqlite3.Error):
        issues.append("无法读取操作账本，提交状态待核实。")
    if policy.enabled:
        if (
            not policy.expected_uid
            or not account.emulator.adb_endpoint
            or account.emulator.type == EmulatorType.NONE
        ):
            issues.append("账号未完整绑定首页 UID 和独立设备。")
        if account.server not in (ServerRegion.OFFICIAL, ServerRegion.BILIBILI):
            issues.append("此区服仅支持本地规划。")
        if policy.allow_event_clear and (not policy.event_name or not policy.event_stages):
            issues.append("已勾选推图，尚未指定活动或关卡。")
        if policy.allow_activity_shop and (
            not policy.max_event_spend or not policy.activity_shop_items
        ):
            issues.append("已勾选活动商店，尚未指定商品或活动币额度。")
        if policy.allow_sss and not policy.sss_map:
            issues.append("已勾选保全，尚未指定地图。")
        if (
            policy.allow_cert_redeem
            and policy.yellow_cert_mode == "pulls_258"
            and safety.max_actions_per_run < 5
        ):
            issues.append("每批操作上限不足五次，无法兑换整套黄票。")
        if (
            policy.allow_activity_shop or policy.allow_cert_redeem
        ) and not safety.allow_spend_currency:
            issues.append("本号勾选了兑换，全局货币支出仍关闭。")
    names = (
        f"限定 {len(policy.activity_shop_names)} 个名称"
        if policy.activity_shop_names
        else "按品类勾选"
    )
    return {
        "issues": issues,
        "enabled": policy.enabled,
        "read_only": safety.read_only_mode,
        "spending": safety.allow_spend_currency,
        "limit": safety.max_actions_per_run,
        "rules": [
            {
                "name": "活动推图",
                "selected": policy.allow_event_clear and policy.event_clear_mode != "off",
                "detail": f"{len(policy.event_stages)} 个指定关卡 · "
                + (
                    "按整批额度"
                    if policy.event_clear_mode == "rush_all"
                    else f"每日最多 {policy.max_auto_stages_per_day} 关"
                ),
            },
            {
                "name": "活动商店",
                "selected": policy.allow_activity_shop and policy.activity_shop_mode != "off",
                "detail": f"活动币上限 {policy.max_event_spend} · {names} · 排除 {len(policy.activity_shop_excluded)} 个名称",
            },
            {
                "name": "绿票兑换",
                "selected": policy.allow_cert_redeem and policy.green_cert_mode != "off",
                "detail": f"绿票上限 {policy.max_green_spend} · 保留 {policy.green_cert_reserve}",
            },
            {
                "name": "黄票兑换",
                "selected": policy.allow_cert_redeem and policy.yellow_cert_mode == "pulls_258",
                "detail": f"整套 258 张 · 保留 {policy.yellow_cert_reserve}",
            },
            {
                "name": "保全派驻",
                "selected": policy.allow_sss,
                "detail": "一次委托 · 2 张常态事务代理卡",
            },
        ],
    }


def account_briefing(
    account: AccountConfig,
    data_dir: Path,
    *,
    now: datetime | None = None,
    config: AppConfig | None = None,
    stopped: bool = False,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    folder = resolve_account_dir(account, data_dir)
    snapshot, box = read_account_snapshot(account.id, folder)
    operators = [
        {
            "name": name,
            "rarity": op["rarity"],
            "elite": op["elite"],
            "level": op["level"],
            "potential": op["potential"],
            "skill": op["skill_level"] if type(op["skill_level"]) is int else None,
        }
        for name, op in box.items()
    ]
    policy = account.autopilot
    try:
        review = Ledger(data_dir).review(account)
    except (OSError, TypeError, ValueError, sqlite3.Error):
        review = None
    try:
        observations = read_progress(account, data_dir, now)
    except ValueError:
        observations = None
    return {
        "account_id": account.id,
        "generated_at": now.isoformat(),
        "operators": sorted(
            operators, key=lambda op: (-op["rarity"], -op["elite"], -op["level"], op["name"])
        ),
        "sources": {
            key: {
                field: snapshot[key][field]
                for field in ("source", "present", "updated_at", "synced_at")
            }
            for key in ("box", "depot")
        },
        "history": _history(folder, snapshot, now),
        "log": field_log(account.maa_dir, now),
        "review": review,
        "observations": observations,
        "access": _access(account, config, data_dir, stopped) if config else None,
        "event": policy.event_name,
        "stages": list(dict.fromkeys(policy.event_stages)),
        "bound": bool(policy.expected_uid),
    }
