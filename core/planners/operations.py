"""Per-account operations planner: event lifecycle, certs, sanity/pulls, and weekly modes.

Automatically enriches missing values from each account's exported DepotData
(green/yellow/red certs, orundum, originite prime, tickets) and local MAA
StageActivityV2.json so the UI has real data out of the box.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from core.automation.ledger import Ledger, identity
from core.config import AccountConfig, AppConfig
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.planners.pulls import estimate_pulls
from core.services.accounts import read_account_snapshot
from core.services.materials import active_presets, material_plan
from core.services.overview import resolve_account_dir
from core.services.periods import detect_weekly_from_maa_logs, windows

_store_lock = threading.Lock()


class EventTrackerState(BaseModel):
    material_target: int = Field(default=0, ge=0, le=999999)
    active_event: str = ""
    end_date: str = ""
    shop_cleared: bool = False
    currency_balance: int = Field(default=0, ge=0)
    currency_target: int = Field(default=0, ge=0)
    notes: str = ""


class CertsTrackerState(BaseModel):
    green_certs: int = Field(default=0, ge=0)
    yellow_certs: int = Field(default=0, ge=0)
    red_certs: int = Field(default=0, ge=0)
    observed_zero: list[str] = Field(default_factory=list)
    green_tier1_done: bool = False
    green_tier2_done: bool = False
    yellow_258_ready: bool = False
    period: str = ""

    def observe(self, key: str, amount: int) -> None:
        setattr(self, key, amount)
        if amount == 0 and key not in self.observed_zero:
            self.observed_zero.append(key)
        if amount and key in self.observed_zero:
            self.observed_zero.remove(key)

    def current_month(self, now: datetime) -> None:
        current = game_date(now)[:7]
        if self.period != current:
            self.green_tier1_done = self.green_tier2_done = self.yellow_258_ready = False
            self.period = current


class WeeklyTrackerState(BaseModel):
    annihilation_limit: int = Field(default=1800, ge=1200, le=1800)
    annihilation_orundum: int = Field(default=0, ge=0, le=1800)
    sss_completed: bool = False
    rogue_note: str = ""
    annihilation_at: datetime | None = None
    annihilation_source: str = ""
    annihilation_note: int | None = Field(default=None, ge=0, le=1800)
    annihilation_note_at: datetime | None = None
    sss_at: datetime | None = None
    week_until: datetime | None = None
    sss_until: datetime | None = None

    def observe(self, amount: int, at: datetime, source: str, limit: int = 1800) -> None:
        if limit not in range(1200, 1801, 50) or not 0 <= amount <= limit:
            return
        if self.annihilation_at and self.annihilation_at.tzinfo and self.annihilation_at >= at:
            return
        self.annihilation_limit = limit
        self.annihilation_orundum = amount
        self.annihilation_at = at
        self.annihilation_source = source

    def current_period(self, now: datetime, maa_dir: str | None) -> None:
        spans = windows(now)
        week, self.week_until = spans["annihilation"]
        month, self.sss_until = spans["sss"]
        at = self.annihilation_at
        if not at or not at.tzinfo or not week <= at <= now:
            self.annihilation_limit = 1800
            self.annihilation_orundum, self.annihilation_source, self.annihilation_at = 0, "", None
        note_at = self.annihilation_note_at
        if not note_at or not note_at.tzinfo or not week <= note_at <= now:
            self.annihilation_note, self.annihilation_note_at = None, None
        if not self.sss_at or not self.sss_at.tzinfo or not month <= self.sss_at <= now:
            self.sss_completed, self.sss_at = False, None
        if hit := detect_weekly_from_maa_logs(maa_dir, now):
            self.observe(hit["annihilation_orundum"], hit["observed_at"], hit["source"], hit.get("annihilation_limit", 1800))


class SanityPullPlanState(BaseModel):
    target_banner: str = ""
    sanity_potions: int = Field(default=0, ge=0)
    extra_tickets: int = Field(default=0, ge=0)


class AccountOperationsState(BaseModel):
    event: EventTrackerState = Field(default_factory=EventTrackerState)
    certs: CertsTrackerState = Field(default_factory=CertsTrackerState)
    weekly: WeeklyTrackerState = Field(default_factory=WeeklyTrackerState)
    plan: SanityPullPlanState = Field(default_factory=SanityPullPlanState)


def _state_file(data_dir: Path) -> Path:
    return data_dir / "state" / "operations.json"


def _load_raw_store(data_dir: Path, *, for_write: bool = False) -> dict[str, Any]:
    path = _state_file(data_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise TypeError("无效运营记录")
        return data
    except (OSError, ValueError, TypeError) as exc:
        if for_write:
            raise ValueError("运营记录不可读，已禁止覆盖。") from exc
        return {}


def _save_raw_store(data_dir: Path, store: dict[str, Any]) -> None:
    path = _state_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _detect_active_event_from_maa(
    account: AccountConfig, now: datetime | None = None
) -> dict[str, str] | None:
    """Detect currently active Arknights event from local MAA StageActivityV2.json."""
    if not account.maa_dir:
        return None
    maa_root = Path(account.maa_dir)
    candidates = [
        maa_root / "resource" / "StageActivityV2.json",
        maa_root / "resource" / "global" / "StageActivityV2.json",
    ]
    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        return None

    try:
        doc = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None

    entries = doc if isinstance(doc, list) else (doc.values() if isinstance(doc, dict) else [])
    now_ts = (now or datetime.now(UTC)).timestamp()
    active_hits: list[tuple[float, str, str]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        name = item.get("ActivityName") or item.get("name") or item.get("ZoneName")
        start_raw = item.get("StartTime") or item.get("startTime")
        end_raw = item.get("EndTime") or item.get("endTime")
        if not isinstance(name, str) or not end_raw:
            continue
        try:
            end_dt = (
                datetime.fromtimestamp(float(end_raw), tz=UTC)
                if isinstance(end_raw, (int, float))
                else datetime.fromisoformat(str(end_raw))
            )
            start_dt = (
                datetime.fromtimestamp(float(start_raw), tz=UTC)
                if isinstance(start_raw, (int, float))
                else (
                    datetime.fromisoformat(str(start_raw))
                    if start_raw
                    else datetime.fromtimestamp(0, tz=UTC)
                )
            )
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=UTC)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=UTC)
        except (ValueError, OverflowError, OSError):
            continue

        if start_dt.timestamp() <= now_ts < end_dt.timestamp():
            active_hits.append((end_dt.timestamp(), name.strip(), end_dt.astimezone(BEIJING_TZ).date().isoformat()))

    if not active_hits:
        return None
    active_hits.sort(key=lambda x: x[0])
    _, ev_name, end_str = active_hits[0]
    return {"active_event": ev_name, "end_date": end_str}


def _days_left(end_date_str: str) -> int | None:
    if not end_date_str:
        return None
    try:
        target = date.fromisoformat(end_date_str.strip())
        return (target - datetime.now(BEIJING_TZ).date()).days
    except ValueError:
        return None


def _cert_progress(acc: AccountConfig, data_dir: Path, period: str) -> dict:
    if not acc.autopilot.expected_uid:
        return {"issue": "未绑定首页 UID，无法按角色核对兑换记录。"}
    try:
        ledger = Ledger(data_dir)
        return {
            **ledger.cert_usage(acc, period),
            "pending": any(r["owner"] == identity(acc) and r["step"] == "cert_redeem" for r in ledger.pending()),
        }
    except (ValueError, TypeError, OSError, sqlite3.Error):
        return {"issue": "无法核实本月凭证台账，请检查兑换回执。"}


def get_operations_overview(config: AppConfig, data_dir: Path) -> dict[str, Any]:
    """Return per-account operations planning state auto-enriched with depot & MAA event data."""
    store = _load_raw_store(data_dir)
    items: list[dict[str, Any]] = []

    for acc in config.active_accounts():
        raw = store.get(acc.id)
        has_saved = isinstance(raw, dict)
        state = (
            AccountOperationsState.model_validate(raw) if has_saved else AccountOperationsState()
        )
        now = datetime.now(UTC)
        state.weekly.current_period(now, acc.maa_dir)
        state.certs.current_month(now)

        acc_dir = resolve_account_dir(acc, data_dir)
        snapshot, _ = read_account_snapshot(acc.id, acc_dir)
        # The dashboard lists only the most important items. Compute from the full export.
        lookup = {k: v for k, v in snapshot["depot_counts"].items() if type(v) is int}
        pulls = estimate_pulls(lookup, state.plan.extra_tickets)

        # Auto-fill certs from depot if not yet saved or currently 0
        if "yellow_certs" not in state.certs.observed_zero and state.certs.yellow_certs == 0 and lookup.get("4004", 0) > 0:
            state.certs.yellow_certs = lookup["4004"]
        if "green_certs" not in state.certs.observed_zero and state.certs.green_certs == 0 and lookup.get("4005", 0) > 0:
            state.certs.green_certs = lookup["4005"]
        if "red_certs" not in state.certs.observed_zero and state.certs.red_certs == 0 and lookup.get("4006", 0) > 0:
            state.certs.red_certs = lookup["4006"]

        # Auto-detect active event from local MAA resource if empty
        active = active_presets(acc, now)
        detected_event = (
            {
                "active_event": active[0]["name"],
                "end_date": active[0]["end"].astimezone(BEIJING_TZ).date().isoformat(),
            }
            if len(active) == 1
            else (_detect_active_event_from_maa(acc) if not active else None)
        )
        if detected_event and not state.event.active_event:
            state.event.active_event = detected_event["active_event"]
            state.event.end_date = detected_event["end_date"]

        materials = material_plan(acc, active, state.event.active_event, snapshot, now)
        if materials.get("end") and state.event.end_date:
            end = datetime.fromisoformat(materials["end"]).astimezone(BEIJING_TZ)
            if end.date().isoformat() != state.event.end_date:
                materials["issue"] = "规划的活动结束日期与本地预设不符，请核对期次。"
        items.append(
            {
                "account_id": acc.id,
                "account_name": acc.name,
                "server": acc.server.value,
                "state": state.model_dump(mode="json"),
                "computed": {
                    "event_days_left": _days_left(state.event.end_date),
                    "depot": {
                        key: snapshot["depot"][key]
                        for key in ("present", "source", "updated_at", "synced_at")
                    },
                    "pulls": pulls,
                    "detected_event": detected_event,
                    "materials": materials,
                    "cert_progress": _cert_progress(acc, data_dir, state.certs.period),
                    "sss_rewards": Ledger(data_dir).sss_rewards(acc, windows(now)["sss"][0], now),
                    "depot_certs": {
                        "yellow": lookup.get("4004"),
                        "green": lookup.get("4005"),
                        "red": lookup.get("4006"),
                    },
                },
            }
        )
    return {"mode": "live", "accounts": items}


def save_account_operations(
    account_id: str,
    payload: AccountOperationsState,
    data_dir: Path,
    *,
    manual: AccountConfig | None = None,
) -> dict[str, Any]:
    with _store_lock:
        store = _load_raw_store(data_dir, for_write=True)
        if manual is not None:
            now = datetime.now(UTC)
            if payload.certs.period and payload.certs.period != game_date(now)[:7]:
                raise ValueError("凭证商店月份已更新，请刷新后重新核对。")
            payload.certs.period = game_date(now)[:7]
            prior = AccountOperationsState.model_validate(store.get(account_id) or {}).weekly
            prior.current_period(now, manual.maa_dir)
            requested = payload.weekly
            if (requested.week_until and requested.week_until != prior.week_until) or (
                requested.sss_until and requested.sss_until != prior.sss_until
            ):
                raise ValueError("周期已重置，请刷新后重新核对。")
            for field in ("annihilation_at", "annihilation_note_at", "sss_at"):
                if field in requested.model_fields_set and getattr(requested, field) != getattr(
                    prior, field
                ):
                    raise ValueError("进度已更新，请刷新后重新核对。")
            note = requested.annihilation_note
            if ("annihilation_orundum" in requested.model_fields_set
                    and requested.annihilation_orundum != prior.annihilation_orundum):
                # Legacy forms sent only the counter. Treat edits as notes, never as OCR.
                note = requested.annihilation_orundum
            if note != prior.annihilation_note:
                prior.annihilation_note, prior.annihilation_note_at = note, now
            if requested.sss_completed != prior.sss_completed:
                prior.sss_completed, prior.sss_at = requested.sss_completed, now
            prior.rogue_note = requested.rogue_note
            payload.weekly = prior
        store[account_id] = payload.model_dump(mode="json")
        _save_raw_store(data_dir, store)
        return store[account_id]


def demo_operations_overview() -> dict[str, Any]:
    return {
        "mode": "demo",
        "accounts": [
            {
                "account_id": "demo-doctor",
                "account_name": "Doctor_Demo（示例官服）",
                "server": "official",
                "state": {
                    "event": {
                        "active_event": "示例 SideStory 活动",
                        "material_target": 80,
                        "end_date": "2026-12-30",
                        "shop_cleared": False,
                        "currency_balance": 1850,
                        "currency_target": 4200,
                        "notes": "优先搬空高阶材料与寻访凭证",
                    },
                    "certs": {
                        "green_certs": 2400,
                        "yellow_certs": 215,
                        "red_certs": 680,
                        "green_tier1_done": True,
                        "green_tier2_done": False,
                        "yellow_258_ready": False,
                    },
                    "weekly": {
                        "annihilation_orundum": 1800,
                        "sss_completed": True,
                        "rogue_note": "集成战略月度小队已完成",
                    },
                    "plan": {
                        "target_banner": "限定池（目标 300 井）",
                        "sanity_potions": 6,
                        "extra_tickets": 10,
                    },
                },
                "computed": {
                    "event_days_left": 14,
                    "depot": {
                        "present": True,
                        "source": "demo",
                        "updated_at": None,
                        "synced_at": None,
                    },
                    "pulls": {
                        **estimate_pulls({"4003": 42800, "4002": 68}, 10),
                    },
                    "detected_event": None,
                    "materials": {
                        "name": "示例 SideStory 活动",
                        "end": "2026-12-30T04:00:00+08:00",
                        "synced_at": "2026-12-16T09:10:00+08:00",
                        "issue": "",
                        "rows": [
                            {
                                "stage": "AB-6",
                                "id": "30013",
                                "name": "固源岩组",
                                "stock": 104,
                                "cost": 21,
                            },
                            {
                                "stage": "AB-7",
                                "id": "30043",
                                "name": "异铁组",
                                "stock": 32,
                                "cost": 21,
                            },
                            {
                                "stage": "AB-8",
                                "id": "30053",
                                "name": "酮凝集组",
                                "stock": 59,
                                "cost": 21,
                            },
                        ],
                    },
                    "depot_certs": {"yellow": 215, "green": 2400, "red": 680},
                },
            }
        ],
    }
