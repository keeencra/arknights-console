"""Local inventory and account binding shared by the cultivation planners."""

import hashlib
import json
from pathlib import Path

from core.adapters.maa_watcher import archive_directory, export_directories
from core.config import AccountConfig
from core.planners.modules import PlanError
from core.services.accounts import read_account_snapshot
from core.services.overview import resolve_account_dir
from core.services.skland import attach


def plan_file(account: AccountConfig, *, training: bool = False) -> str:
    # Rebinding a slot to another role or archive must not inherit its training goals.
    scope = [
        account.server.value, account.id, account.autopilot.expected_uid,
        account.maa_export_dir or "", account.maa_dir or "", account.maa_profile or "",
    ]
    key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    return f"state/{'training' if training else 'modules'}-{key}.json"


def ensure_unique_source(account: AccountConfig, accounts: list[AccountConfig], data: Path) -> None:
    """Check both possible live and fallback paths before opening any account exports."""
    def directories(role: AccountConfig) -> set[str]:
        paths = [archive_directory(role, data), *export_directories(role)]
        return {str(path.resolve()).casefold() for path in paths}

    own = directories(account)
    for other in accounts:
        if account.id != other.id and own.intersection(directories(other)):
            raise PlanError("多个账号共用导出或档案目录，请先为每个账号配置独立目录。")


def snapshot(account: AccountConfig, data: Path) -> tuple[dict, dict, dict, dict | None]:
    snap, roster = read_account_snapshot(account.id, resolve_account_dir(account, data))
    if snap["box"]["source"] != "maa_export":
        roster = {}
    stock = {k: v for k, v in snap["depot_counts"].items() if type(v) is int}
    sources = {
        key: {k: snap[key][k] for k in ("source", "present", "synced_at", "updated_at")}
        for key in ("box", "depot")
    }
    if verified := snap["depot"].get("lmd_verified_at"):
        sources["depot"]["lmd_verified_at"] = verified
    cloud = attach(account, data, roster) if roster else None
    return roster, stock, sources, cloud
