"""Automated zero-touch data collector (runs on first config save, periodic background loop,
and Windows Task Scheduler `--collect` runs).

Eliminates manual data entry by automatically:
1. Archiving newest MAA OperBox/Depot exports.
2. Refreshing monthly card auto-verification receipts.
3. Updating weekly annihilation/SSS & depot cert/pull snapshots into operations.json.
4. Detecting RIIC layout (game OCR or MAA infrast JSON).
5. Refreshing the activity shop × depot comparison snapshot.
6. If the emulator is currently running & connected, opportunistically OCR-reading certs/weekly.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.adapters.emulator import EmulatorError, create_emulator_adapter
from core.adapters.maa_watcher import sync_account_exports
from core.automation.routine_screen import read_routine
from core.automation.safety import EmergencyStopSignal
from core.automation.vision import (
    detect_riic_layout,
    refresh_shop_inventory,
    scan_activity_shop,
)
from core.config import AccountConfig, AppConfig
from core.planners.monthly_card import evaluate_account_monthly_card
from core.planners.operations import (
    AccountOperationsState,
    get_operations_overview,
    save_account_operations,
)
from core.services.overview import resolve_account_dir

_snapshot_write_lock = threading.Lock()


def _collect_state_path(data_dir: Path) -> Path:
    return data_dir / "state" / "auto_collect.json"


def load_collect_snapshot(data_dir: Path, config: AppConfig | None = None) -> dict[str, Any]:
    """Optionally reconcile displayed inventory without sampling a device or writing files."""
    empty = {"last_collected_at": None, "accounts": {}}
    if config is not None and (config.demo_mode or not config.active_accounts()):
        return empty
    path = _collect_state_path(data_dir)
    if not path.is_file():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
        return empty
    accounts = {k: v for k, v in data["accounts"].items() if isinstance(v, dict)}
    if config is not None:
        active = {acc.id: acc for acc in config.active_accounts()}
        accounts = {k: v for k, v in accounts.items() if k in active}
        for account_id, entry in accounts.items():
            _reconcile_shop(entry, active[account_id], data_dir)
    return {**data, "accounts": accounts}


def _save_collect_snapshot(data_dir: Path, payload: dict[str, Any]) -> None:
    path = _collect_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _is_shop_scan(result: Any) -> bool:
    return (
        isinstance(result, dict)
        and result.get("ok") is True
        and result.get("source") in ("game_ocr", "game_ocr_nav")
        and isinstance(result.get("items"), list)
        and bool(result["items"])
        and all(isinstance(item, dict) for item in result["items"])
    )


def _reconcile_shop(entry: dict[str, Any], account: AccountConfig, data_dir: Path) -> None:
    shop = entry.get("activity_shop")
    if not isinstance(shop, dict):
        return
    account_dir = resolve_account_dir(account, data_dir)
    if _is_shop_scan(shop):
        entry["activity_shop"] = refresh_shop_inventory(shop, account.id, account_dir)
        entry["activity_shop_cached"] = True
        entry.setdefault("activity_shop_scanned_at", shop.get("scanned_at"))
    elif shop.get("source") in ("depot_preview", "demo"):
        # Legacy previews mixed invented stock limits with old inventory.
        entry["activity_shop"] = scan_activity_shop(account, account_dir, use_device=False)
        entry["activity_shop_scanned_at"] = None
        entry["activity_shop_cached"] = False


def _shop_fields(previous: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """A new collection is not necessarily a new observation of the shop."""
    old = previous.get("activity_shop")
    error = result.get("message") if not result.get("ok") else None
    cached = False
    scanned_at = None
    if _is_shop_scan(result):
        # Onboarding can supply a fresh navigation result without an explicit timestamp.
        scanned_at = result.get("scanned_at") or datetime.now(UTC).isoformat()
    elif _is_shop_scan(old):
        result = old
        cached = True
        # Older caches don't have an observation time. Leave it unknown.
        scanned_at = previous.get("activity_shop_scanned_at") or old.get("scanned_at")
    return {
        "activity_shop": result,
        "activity_shop_scanned_at": scanned_at,
        "activity_shop_cached": cached,
        "activity_shop_error": error,
    }


def save_activity_shop_scan(account_id: str, result: dict[str, Any], data_dir: Path) -> bool:
    """Persist a successful manual scan without refreshing other data or its timestamps."""
    if not _is_shop_scan(result):
        return False
    with _snapshot_write_lock:
        snapshot = load_collect_snapshot(data_dir)
        account = snapshot["accounts"].setdefault(account_id, {})
        account.update(_shop_fields(account, result))
        _save_collect_snapshot(data_dir, snapshot)
    return True


def run_auto_collect(
    config: AppConfig,
    data_dir: Path,
    *,
    trigger: str = "manual",
    override_activity_shop: dict[str, dict[str, Any]] | None = None,
    use_device: bool = True,
    stop_signal: EmergencyStopSignal | None = None,
) -> dict[str, Any]:
    """Run one complete non-destructive auto-collection pass across all active accounts."""
    now = datetime.now(UTC)
    if config.demo_mode or not config.active_accounts():
        return {
            "ok": True,
            "trigger": trigger,
            "last_collected_at": now.isoformat(),
            "accounts": {},
        }

    use_device = use_device and not config.safety.read_only_mode
    accounts_out: dict[str, Any] = {}
    # Compute operations from this pass's archives, not the previous export.
    for acc in config.active_accounts():
        if stop_signal is not None:
            stop_signal.check()
        export_res = sync_account_exports(acc, data_dir, now=now)
        accounts_out[acc.id] = {"exports_updated": export_res.get("updated", [])}
    ops_overview = get_operations_overview(config, data_dir)
    ops_by_id = {e["account_id"]: e["state"] for e in ops_overview["accounts"]}

    for acc in config.active_accounts():
        if stop_signal is not None:
            stop_signal.check()
        acc_dir = resolve_account_dir(acc, data_dir)

        # 2. Auto-verify monthly card receipt
        mcard = evaluate_account_monthly_card(
            acc,
            acc_dir,
            receipt_dir=data_dir / "state" / "monthly_card" / acc.id,
            now=now,
        )

        # 3. Merge MAA log weekly status + opportunistic live screen OCR into operations.json
        state = AccountOperationsState.model_validate(ops_by_id.get(acc.id) or {})
        ocr_fields: list[str] = []
        adapter = create_emulator_adapter(acc.emulator) if use_device else None
        if adapter is not None and adapter.is_connected():
            try:
                captured_at = datetime.now(UTC)
                img = adapter.capture_screen()
                hits = read_routine(img, acc.maa_dir)
                if "green_certs" in hits:
                    state.certs.observe("green_certs", hits["green_certs"])
                    ocr_fields.append("green_certs")
                if "yellow_certs" in hits:
                    state.certs.observe("yellow_certs", hits["yellow_certs"])
                    ocr_fields.append("yellow_certs")
                if "red_certs" in hits:
                    state.certs.observe("red_certs", hits["red_certs"])
                    ocr_fields.append("red_certs")
                if "annihilation_orundum" in hits:
                    state.weekly.observe(hits["annihilation_orundum"], captured_at, "OCR", hits.get("annihilation_limit", 1800))
                    ocr_fields.append("annihilation_orundum")
            except (EmulatorError, OSError):
                pass

        if stop_signal is not None:
            stop_signal.check()
        save_account_operations(acc.id, state, data_dir)

        # 4. Auto-detect RIIC layout
        riic_det = detect_riic_layout(acc, use_device=use_device)

        # 5. Refresh activity shop × depot inventory comparison snapshot
        override = (override_activity_shop or {}).get(acc.id)
        accounts_out[acc.id] = {
            **accounts_out[acc.id],
            "collected_at": now.isoformat(),
            "monthly_card_confirmed": bool(mcard and mcard.get("confirmed_today")),
            "ocr_fields": ocr_fields,
            "riic_layout": riic_det.get("layout"),
            "riic_source": riic_det.get("source"),
            "activity_shop": (
                override
                if _is_shop_scan(override)
                else scan_activity_shop(acc, acc_dir, use_device=use_device)
            ),
        }

    snapshot = {
        "ok": True,
        "trigger": trigger,
        "last_collected_at": now.isoformat(),
        "accounts": accounts_out,
    }
    with _snapshot_write_lock:
        if stop_signal is not None:
            stop_signal.check()
        # A manual scan may have finished while we were reading exports.
        previous = load_collect_snapshot(data_dir)["accounts"]
        for acc in config.active_accounts():
            entry = accounts_out[acc.id]
            entry.update(_shop_fields(previous.get(acc.id, {}), entry["activity_shop"]))
            if entry["activity_shop_cached"]:
                _reconcile_shop(entry, acc, data_dir)
        _save_collect_snapshot(data_dir, {**snapshot, "accounts": {**previous, **accounts_out}})
    return snapshot


class BackgroundCollector:
    """Runs initial bootstrap collection and periodic hourly background collection."""

    def __init__(self, interval_sec: int = 3600) -> None:
        self._interval_sec = interval_sec
        self._lock = threading.Lock()
        self._running = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def trigger_async(self, get_state: Any, *, trigger: str = "bootstrap") -> None:
        def _job() -> None:
            with self._lock:
                if self._running or self._stop.is_set():
                    return
                self._running = True
            try:
                cfg, data_dir = get_state()
                run_auto_collect(cfg, data_dir, trigger=trigger, use_device=False)
            finally:
                with self._lock:
                    self._running = False

        threading.Thread(target=_job, daemon=True).start()

    def start_loop(self, get_state: Any) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def _loop() -> None:
            # Initial bootstrap pass shortly after server startup
            self.trigger_async(get_state, trigger="startup")
            while not self._stop.wait(self._interval_sec):
                self.trigger_async(get_state, trigger="periodic")

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def pause_if_idle(self) -> bool:
        with self._lock:
            if self._running:
                return False
            self._stop.set()
            return True

    def stop(self) -> None:
        self._stop.set()
