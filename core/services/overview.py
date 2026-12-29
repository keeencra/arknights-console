"""Aggregate per-account box/depot, MAA config/logs, and monthly card status."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.adapters.maa import read_maa_config, read_maa_log
from core.adapters.maa_watcher import EXPORT_PATTERNS, archive_directory
from core.adapters.scheduler_win import collection_target
from core.config import AccountConfig, AppConfig
from core.planners.monthly_card import evaluate_account_monthly_card
from core.planners.pulls import estimate_pulls
from core.services.accounts import read_account_snapshot


def resolve_account_dir(account: AccountConfig, data_dir: Path) -> Path:
    archive = archive_directory(account, data_dir)
    if account.maa_export_dir:
        source = Path(account.maa_export_dir).expanduser().resolve()
        if any((source / name).is_file() for _, name in EXPORT_PATTERNS) or not archive.is_dir():
            return source
        if not any((archive / name).is_file() for _, name in EXPORT_PATTERNS):
            return source
    return archive


def scheduled_tasks_overview(
    config: AppConfig,
    data_dir: Path,
    config_path: Path | None,
    work_root: Path,
) -> dict[str, Any]:
    scheduler = config.scheduler
    summary = {
        "sandbox": scheduler.sandbox_mode,
        "enabled": scheduler.enabled,
        "prefix": scheduler.windows_task_prefix.strip(),
        "items": [],
        "ok": True,
        "supported": scheduler.sandbox_mode,
        "error": None,
    }
    if config.demo_mode or not config.active_accounts():
        return summary
    try:
        target = collection_target(config, data_dir, config_path, work_root)
        return target.read(enabled=scheduler.enabled)
    except ValueError as exc:
        return {**summary, "ok": False, "error": str(exc)}


def build_live_overview(
    config: AppConfig,
    data_dir: Path,
    *,
    emergency_stop: bool = False,
    now: datetime | None = None,
    config_path: Path | None = None,
    work_root: Path | None = None,
) -> dict[str, Any]:
    # The ledger imports resolve_account_dir while registering policies.
    # Only the dashboard needs Skland, whose write guard imports the ledger.
    from core.services import shift_brief

    current = now or datetime.now(UTC)
    accounts_payload: list[dict[str, Any]] = []

    for acc in config.active_accounts():
        acc_dir = resolve_account_dir(acc, data_dir)
        snapshot, _box_map = read_account_snapshot(acc.id, acc_dir)
        stock = {k: v for k, v in snapshot["depot_counts"].items() if type(v) is int}
        maa_cfg = read_maa_config(acc.maa_dir, preferred_profile=acc.maa_profile)
        maa_log = read_maa_log(acc.maa_dir)
        receipt_dir = data_dir / "state" / "monthly_card" / acc.id
        mcard = evaluate_account_monthly_card(
            acc, acc_dir, receipt_dir=receipt_dir, now=current, cache_receipt=False
        )

        # Do not attribute an unrelated profile's plans to this account.
        active_plans: list[dict[str, Any]] = []
        profiles = maa_cfg.get("profiles") or []
        profile = acc.maa_profile or maa_cfg.get("current")
        preferred = next((p for p in profiles if p["name"] == profile), None)
        if preferred:
            active_plans = preferred.get("plans") or []
        elif acc.maa_profile:
            snapshot["errors"].append("指定的 MAA 配置不存在，关卡与培养计划待核实。")

        accounts_payload.append(
            {
                "id": acc.id,
                "name": acc.name,
                "server": acc.server.value,
                "shift": shift_brief.summarize(acc, data_dir, current),
                "box": snapshot["box"],
                "depot": snapshot["depot"],
                "pulls": estimate_pulls(stock),
                "certs": {"green": stock.get("4005"), "yellow": stock.get("4004")},
                "summary": snapshot["summary"],
                "errors": snapshot["errors"],
                "monthly_card": mcard,
                "maa": {
                    "ok": maa_log["ok"],
                    "source": "maa_log"
                    if maa_log["ok"]
                    else (
                        "error"
                        if maa_log.get("path") and maa_log.get("error") != "日志文件不存在"
                        else "missing"
                    ),
                    "default_stage": maa_cfg.get("default_stage"),
                    "current_profile": maa_cfg.get("current"),
                    "updated_at": maa_log.get("updated_at"),
                    "result": maa_log.get("result"),
                    "summary": maa_log.get("summary"),
                    "tail": maa_log.get("tail"),
                    "error": maa_log.get("error"),
                },
                "plans": active_plans,
                "autopilot_enabled": acc.autopilot.enabled,
            }
        )

    tasks = scheduled_tasks_overview(config, data_dir, config_path, work_root or Path.cwd())

    return {
        "generated_at": current.isoformat(),
        "mode": "live",
        "accounts": accounts_payload,
        "tasks": tasks,
        "autopilot": {
            "enabled": any(acc.autopilot.enabled for acc in config.active_accounts()),
            "read_only_mode": config.safety.read_only_mode,
            "emergency_stop": emergency_stop,
        },
    }
