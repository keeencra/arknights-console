"""FastAPI backend for Arknights Console (local-only, single Python runtime)."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool

from core import __version__
from core.adapters.emulator import EmulatorError, create_emulator_adapter
from core.adapters.maa_watcher import sync_all_exports
from core.adapters.scheduler_win import (
    ScheduleChanged,
    ScheduleUnavailable,
    collection_target,
    validate_managed_prefix,
)
from core.automation.actions import probe_account_emulator
from core.automation.autopilot import AutopilotManager
from core.automation.continuity import BatchOptions, simulate_strategy
from core.automation.ledger import Ledger, exclusive_run
from core.automation.rotation import Mode as RotationMode
from core.automation.routine_screen import read_routine
from core.automation.run_reports import Archive
from core.automation.safety import AutopilotSafetyGuard, SafetyViolationError
from core.automation.vision import (
    detect_riic_layout,
    scan_activity_shop,
)
from core.config import (
    AccountConfig,
    AppConfig,
    AutopilotAccountPolicy,
    load_config,
    resolve_config_path,
    save_config,
)
from core.planners.monthly_card import confirm_monthly_card_today, game_date
from core.planners.operations import (
    AccountOperationsState,
    demo_operations_overview,
    get_operations_overview,
    save_account_operations,
)
from core.planners.prts import demo_recommend_jobs
from core.planners.riic import generate_riic_schedule, parse_external_riic_json
from core.planners.riic_adjust import adjust_riic
from core.planners.training import catalog as training_catalog
from core.services import (
    catalog_ocr,
    collection,
    growth_budget,
    modules,
    plan_data,
    prts_match,
    skland,
    snapshots,
    training,
)
from core.services.accounts import read_account_snapshot
from core.services.briefing import account_briefing
from core.services.collector import (
    BackgroundCollector,
    load_collect_snapshot,
    run_auto_collect,
    save_activity_shop_scan,
)
from core.services.doctor import run_doctor_check
from core.services.onboarding import (
    build_sanitized_diagnostic,
    discover_local_environment,
    run_first_sync,
)
from core.services.overview import (
    build_live_overview,
    resolve_account_dir,
    scheduled_tasks_overview,
)
from core.services.updates import check_updates
from server.openings import mount_notices
from server.riic import mount_base
from server.rotation import RotationTimer
from server.terminal import mount_terminal, protect_request

SCHEDULER_PREVIEW_TTL = 300


class SnapshotConfirmation(BaseModel):
    confirm: StrictBool


class FirstSyncRequest(BaseModel):
    account_id: str | None = Field(default=None, min_length=1, max_length=48)
    launch_maa: bool = False
    launch_emulator: bool = False
    wait_seconds: int = 20


class SchedulerClearRequest(BaseModel):
    prefix: str | None = None
    dry_run: bool = True
    preview_id: str | None = None


class SchedulerSyncRequest(SchedulerClearRequest):
    times: list[dict[str, str]]


class AutopilotRunRequest(BaseModel):
    plan_id: str = Field(default="", max_length=128)
    confirm: StrictBool = False
    confirm_spend: StrictBool = False
    confirm_batch: StrictBool = False
    confirm_rotation: StrictBool = False
    confirm_growth: StrictBool = False


class ResolveRequest(BaseModel):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    applied: StrictBool
    confirm: StrictBool


def _bundle_root() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


BUNDLE_ROOT = _bundle_root()
WORK_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BUNDLE_ROOT
DEMO_OVERVIEW_PATH = BUNDLE_ROOT / "demo-data" / "overview.demo.json"
STATIC_DIR = BUNDLE_ROOT / "server" / "static"


def create_app(
    *,
    config_path: str | Path | None = None,
    force_demo: bool = False,
    start_background_collector: bool = False,
    release: bool = False,
) -> FastAPI:
    release = release or bool(getattr(sys, "frozen", False))
    # A forced demo has no relationship to the default or explicitly supplied profile.
    # A normal launch without a config can still complete first-run setup.
    if force_demo:
        cfg, resolved_path = AppConfig(demo_mode=True), None
    else:
        cfg, resolved_path = load_config(config_path)
    if release:
        # Old profiles must not reactivate Windows tasks or spending. Never
        # modify their files on launch. A new save requires the safe settings.
        cfg.scheduler.enabled = False
        cfg.scheduler.sandbox_mode = True
        cfg.safety.allow_spend_currency = False
    demo_storage = tempfile.TemporaryDirectory(prefix="arkconsole-demo-") if cfg.demo_mode else None
    data_dir = (
        Path(demo_storage.name) if demo_storage
        else cfg.resolved_data_dir(resolved_path.parent if resolved_path else WORK_ROOT)
    )
    collector = BackgroundCollector(interval_sec=3600)
    sky = skland.Skland()

    def activate():
        if start_background_collector and not app.state.config.demo_mode:
            for sync in notice_services:
                sync.configure()
            sky.start(lambda: (app.state.config, app.state.data_dir))
            if app.state.config.active_accounts():
                collector.start_loop(lambda: (app.state.config, app.state.data_dir))
        if app.state.updater:
            app.state.updater.start(
                lambda: None if app.state.config.demo_mode else app.state.data_dir
            )
        app.state.probation = False

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            if not app.state.probation:
                activate()
            yield
        finally:
            for sync in notice_services:
                sync.stop()
            if app.state.updater:
                app.state.updater.stop()
            sky.stop.set()
            if app.state.base_day:
                app.state.base_day.stop.set()
            timer.cancel("后台已关闭。")
            autopilot_mgr.shutdown(guard)
            collector.stop()
            if demo_storage:
                demo_storage.cleanup()

    async def check_preview_target(request: Request, response: Response) -> None:
        if release:
            protect_request(request, response)
        # A development proxy expecting the demo must not operate a normal instance.
        if not force_demo and request.headers.get("X-Ark-Console-Demo-Only") == "1":
            raise HTTPException(409, "当前端口是正式实例，请检查演示后台的实际端口。")

    app = FastAPI(
        dependencies=[Depends(check_preview_target)],
        lifespan=lifespan,
        title="Arknights Console API",
        docs_url=None if release else "/docs",
        redoc_url=None if release else "/redoc",
        openapi_url=None if release else "/openapi.json",
        version=__version__,
        description="Local operations dashboard and Autopilot API for Arknights + MAA.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["*"],
    )

    guard = AutopilotSafetyGuard(cfg.safety, data_dir / "logs" / "audit.jsonl")
    autopilot_mgr = AutopilotManager()

    app.state.config = cfg
    app.state.release = release
    app.state.config_path = resolved_path
    app.state.data_dir = data_dir
    app.state.safety_guard = guard
    app.state.autopilot_mgr = autopilot_mgr
    app.state.collector = collector
    app.state.scheduler_preview = None
    app.state.updater = None
    app.state.probation = False
    app.state.draining = False
    app.state.activate = activate
    app.state.inflight = 0

    @app.middleware("http")
    async def update_barrier(request: Request, call_next):
        if app.state.draining or (
            app.state.probation
            and (request.method != "GET" or request.url.path not in {"/api/health", "/"})
        ):
            return Response(status_code=503, headers={"Retry-After": "2"})
        app.state.inflight += 1
        try:
            return await call_next(request)
        finally:
            app.state.inflight -= 1

    # Do not allow a second request to take over a device, change the target
    # or clear the stop signal before the current request has restored MAA.
    device_lock = threading.Lock()
    timer = RotationTimer(app.state, device_lock)
    app.state.rotation_timer = timer
    notice_services = mount_notices(app)

    @contextmanager
    def exclusive_device_access() -> Iterator[None]:
        if not device_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="同步、调度、托管或设备操作尚未结束，请稍后再试。")
        try:
            yield
        finally:
            device_lock.release()

    def require_resolved_actions() -> None:
        try:
            if not app.state.config.demo_mode and Ledger(app.state.data_dir).pending():
                raise HTTPException(409, "请先核实上次托管的游戏结果，再操作设备。")
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise HTTPException(409, "无法读取托管记录，请先检查数据目录。") from exc

    def check_device_access(launch: bool) -> None:
        require_resolved_actions()
        if launch:
            guard.assert_can_apply()
            if app.state.config.demo_mode:
                raise SafetyViolationError("演示模式禁止启动外部程序。")
        else:
            guard.emergency_stop.check()

    def require_normal_launch() -> None:
        if force_demo:
            raise HTTPException(403, "演示实例仅供预览，请使用正式启动入口进行配置和同步。")

    def require_account_mode() -> None:
        if app.state.config.demo_mode:
            raise HTTPException(403, "演示模式不访问真实账号或设备。")

    def selected_account(current: AppConfig, account_id: str | None) -> AccountConfig:
        active = current.active_accounts()
        if account_id is None:
            if len(active) == 1:
                return active[0]
            raise HTTPException(400, "请明确选择一个已启用的账号。")
        account = next((a for a in active if a.id == account_id), None)
        if account is None:
            raise HTTPException(404, "账号不存在或已停用，请刷新后重新选择。")
        return account

    def collection_access() -> Iterator[None]:
        with exclusive_device_access():
            if guard.emergency_stop.is_triggered:
                raise HTTPException(403, "已急停，禁止采集或识别。")
            if not app.state.config.safety.read_only_mode:
                require_resolved_actions()
            yield

    def require_idle() -> Iterator[None]:
        with exclusive_device_access():
            yield

    def quiesce():
        # Invoked on the event loop between requests. Keep the device lock until exit.
        if (app.state.inflight or app.state.draining or app.state.probation
                or guard.emergency_stop.is_triggered or not device_lock.acquire(False)):
            return False
        try:
            if not sky.lock.acquire(False):
                return False
            try:
                if any(s["expires"] > time.time() for s in sky.scans.values()):
                    return False
                require_resolved_actions()
                if not collector.pause_if_idle():
                    return False
                sky.stop.set()
                app.state.draining = True
                return True
            finally:
                sky.lock.release()
        except HTTPException:
            return False
        finally:
            if not app.state.draining:
                device_lock.release()

    app.state.quiesce = quiesce

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        current: AppConfig = app.state.config
        return {
            "status": "ok",
            "version": __version__.split("-")[0] + "-local" if release else __version__,
            "edition": "local" if release else "development",
            "demo_mode": current.demo_mode,
            "forced_demo": force_demo,
            "read_only_mode": current.safety.read_only_mode,
            "account_count": len(current.active_accounts()),
            "emergency_stop": app.state.safety_guard.emergency_stop.is_triggered,
        }

    @app.post("/api/updates", dependencies=[Depends(require_account_mode)])
    def client_updates(
        request: Request,
        action: Literal["status", "manual", "auto", "enable", "disable",
                        "automatic", "confirm", "check", "install"] = "status",
        version: str | None = None,
    ):
        if action in {"install", "automatic", "confirm", "check"} and (
            request.headers.get("X-Ark-Update") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            raise HTTPException(403, "请从本机客户端确认更新设置。")
        try:
            if app.state.updater:
                return app.state.updater.handle(app.state.data_dir, action, version)
            if action == "install":
                raise HTTPException(409, "仅便携版支持安装。")
            return {**check_updates(app.state.data_dir, action), "supported": False, "phase": "idle"}
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "无法读写本机更新设置，请检查数据目录。") from exc

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        from core.services.items import MATERIAL_IDS

        current: AppConfig = app.state.config
        return {
            "material_names": list(MATERIAL_IDS),
            "config_path": str(app.state.config_path) if app.state.config_path else None,
            "config": current.model_dump(mode="json"),
        }

    @app.put("/api/config", dependencies=[Depends(require_normal_launch)])
    def update_config(payload: AppConfig) -> dict[str, Any]:
        if release and (
            payload.scheduler.enabled or not payload.scheduler.sandbox_mode
            or payload.safety.allow_spend_currency
            or payload.server.host.lower() not in ("127.0.0.1", "localhost", "::1")
        ):
            raise HTTPException(403, "本地版仅允许回环地址和调度沙盒，不开放资源消费。")
        with exclusive_device_access(), sky.lock:
            current = app.state.config
            schedule_only = current.model_copy(update={"scheduler": payload.scheduler}) == payload
            if current.accounts != payload.accounts:
                sources: dict[str, str] = {}
                for account in payload.active_accounts():
                    for path in (account.maa_dir, account.maa_export_dir):
                        if not path:
                            continue
                        key = str(Path(path).expanduser().resolve()).casefold()
                        owner = sources.setdefault(key, account.id)
                        if owner != account.id:
                            raise HTTPException(409, f"{owner} 和 {account.id} 共用数据源，请分别配置独立的 MAA 和导出目录。")
            if current.scheduler != payload.scheduler:
                try:
                    payload.scheduler.windows_task_prefix = validate_managed_prefix(
                        payload.scheduler.windows_task_prefix, payload.scheduler.protected_prefixes
                    )
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
            target = app.state.config_path
            if target is None:
                target = (
                    resolve_config_path(config_path)
                    if config_path is not None or os.environ.get("ARK_CONSOLE_CONFIG")
                    else WORK_ROOT / "config.json"
                )
            if payload.demo_mode or payload.resolved_data_dir(target.parent) != app.state.data_dir:
                require_resolved_actions()
            saved = save_config(payload, target)
            if current != payload:
                autopilot_mgr.expire_preview()
                timer.cancel("配置已变更，请重新演练轮换。")
            app.state.scheduler_preview = None
            app.state.config = payload
            app.state.config_path = saved
            app.state.data_dir = payload.resolved_data_dir(saved.parent)
            if start_background_collector:
                for sync in notice_services:
                    sync.configure()
            guard.safety = payload.safety
            guard.audit_log_path = app.state.data_dir / "logs" / "audit.jsonl"
            if schedule_only:
                collect_res = load_collect_snapshot(app.state.data_dir, payload)
            else:
                collect_res = run_auto_collect(
                    payload, app.state.data_dir, trigger="config_saved",
                    use_device=False,
                )
        return {
            "ok": True,
            "config_path": str(saved),
            "config": payload.model_dump(mode="json"),
            "auto_collect": collect_res,
        }

    @app.get("/api/overview")
    def get_overview() -> dict[str, Any]:
        current: AppConfig = app.state.config
        if current.demo_mode or not current.active_accounts():
            try:
                demo = json.loads(DEMO_OVERVIEW_PATH.read_text(encoding="utf-8"))
                if not isinstance(demo, dict) or demo.get("mode") != "demo":
                    raise ValueError("Invalid demo data")
            except (OSError, ValueError) as exc:
                raise HTTPException(503, "演示数据缺失或损坏，请检查安装包。") from exc
            demo["tasks"] = scheduled_tasks_overview(
                current, app.state.data_dir, app.state.config_path, WORK_ROOT,
            )
            return demo
        return build_live_overview(
            current,
            app.state.data_dir,
            emergency_stop=app.state.safety_guard.emergency_stop.is_triggered,
            config_path=app.state.config_path,
            work_root=WORK_ROOT,
        )

    @app.get("/api/accounts/{account_id}/briefing")
    def briefing(account_id: str) -> dict[str, Any]:
        current = app.state.config
        if current.demo_mode or not current.active_accounts():
            if account_id != "demo-doctor":
                raise HTTPException(404, "演示账号不存在。")
            try:
                return json.loads(DEMO_OVERVIEW_PATH.with_name("briefing.demo.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise HTTPException(503, "演示档案缺失或损坏。") from exc
        return account_briefing(
            selected_account(current, account_id), app.state.data_dir,
            config=current, stopped=guard.emergency_stop.is_triggered,
        )

    def plan_response(account_id: str, report, edit=None, *, save: bool = False, **options):
        current = app.state.config
        if current.demo_mode or not current.active_accounts():
            if save:
                raise HTTPException(403, "演示计划仅供试算。")
            if account_id != "demo-doctor":
                raise HTTPException(404, "演示账号不存在。")
            account = None
        else:
            account = selected_account(current, account_id)
        try:
            if account is not None:
                plan_data.ensure_unique_source(account, current.accounts, app.state.data_dir)
            if edit is None and not save:
                return report(account, app.state.data_dir, **options)
            return report(account, app.state.data_dir, edit, save=save)
        except (modules.PlanError, SafetyViolationError) as exc:
            raise HTTPException(409, str(exc)) from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "无法核对本号培养计划、目录或导出，请检查文件。") from exc

    @app.get("/api/accounts/{account_id}/growth-budget")
    def get_growth_budget(
        account_id: str, priority: int = Query(4, ge=1, le=4),
        first: growth_budget.Kind = "training", craft: bool = False,
    ) -> dict:
        return plan_response(
            account_id, growth_budget.report, priority=priority, first=first, craft=craft,
            accounts=tuple(app.state.config.accounts),
        )

    @app.get("/api/accounts/{account_id}/training")
    def get_training(account_id: str) -> dict:
        return plan_response(account_id, training.report)

    @app.post("/api/accounts/{account_id}/training/preview")
    def preview_training(account_id: str, edit: training.Edit) -> dict:
        return plan_response(account_id, training.report, edit)

    @app.put(
        "/api/accounts/{account_id}/training",
        dependencies=[Depends(require_idle), Depends(require_account_mode)],
    )
    def save_training(account_id: str, edit: training.Edit) -> dict:
        return plan_response(account_id, training.report, edit, save=True)

    @app.get("/api/module-field-options")
    def module_field_options() -> dict:
        from core.automation.module_field_plan import catalog

        return {"options": catalog()}

    @app.get("/api/module-stages")
    def module_stages() -> dict:
        from core.services.combat_stats import forecasts

        return {"stages": sorted(forecasts())}

    @app.get("/api/module-stages/{code}")
    def module_stage(code: str) -> dict:
        from core.services.combat_stats import forecasts
        from core.services.stage_view import describe

        record = forecasts().get(code.upper())
        if not record:
            raise HTTPException(404, "内置资料中没有此关卡。")
        return describe(record["analysis"])

    @app.get("/api/accounts/{account_id}/modules")
    def get_modules(account_id: str) -> dict:
        return plan_response(account_id, modules.module_report)

    @app.post("/api/accounts/{account_id}/modules/preview")
    def preview_modules(account_id: str, edit: modules.Edit) -> dict:
        return plan_response(account_id, modules.module_report, edit)

    @app.put(
        "/api/accounts/{account_id}/modules",
        dependencies=[Depends(require_idle), Depends(require_account_mode)],
    )
    def save_modules(account_id: str, edit: modules.Edit) -> dict:
        return plan_response(account_id, modules.module_report, edit, save=True)

    @app.get("/api/accounts/{account_id}/collection")
    def catalog(account_id: str) -> dict[str, Any]:
        current = app.state.config
        if current.demo_mode or not current.active_accounts():
            if account_id != "demo-doctor":
                raise HTTPException(404, "演示账号不存在。")
            try:
                return json.loads(DEMO_OVERVIEW_PATH.with_name("collection.demo.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise HTTPException(503, "演示目录缺失或损坏。") from exc
        try:
            return collection.collection(selected_account(current, account_id), app.state.data_dir)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "目录或登记文件异常，已保留原文件。") from exc

    @app.put("/api/accounts/{account_id}/collection", dependencies=[Depends(require_idle), Depends(require_account_mode)])
    def mark_catalog(account_id: str, change: collection.Change) -> dict[str, Any]:
        account = selected_account(app.state.config, account_id)
        try:
            return collection.collection(account, app.state.data_dir, change)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "请检查重复项目或文件异常，刷新目录后重试。") from exc

    async def image_payload(request: Request) -> bytes:
        if request.headers.get("content-type") not in ("image/png", "image/jpeg"):
            raise HTTPException(415, "仅接受 PNG 或 JPEG 图片。")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > catalog_ocr.MAX_BYTES:
                raise HTTPException(413, "图片超过 8 MiB。")
            raw.extend(chunk)
        return bytes(raw)

    @app.post("/api/accounts/{account_id}/progress/inspect", dependencies=[Depends(require_account_mode)])
    async def inspect_progress(account_id: str, request: Request) -> dict:
        selected_account(app.state.config, account_id)
        raw = await image_payload(request)
        try:
            result = await run_in_threadpool(catalog_ocr.inspect_image, [], raw, progress=True)
        except ValueError as exc:
            raise HTTPException(400, "无法读取进度，请核对图片尺寸和本机中文 OCR。") from exc
        return {"account_id": account_id, "observations": result, "source": "image", "verified": False}

    @app.post("/api/accounts/{account_id}/collection/inspect", dependencies=[Depends(require_account_mode)])
    async def inspect_catalog(account_id: str, request: Request) -> dict:
        raw = await image_payload(request)
        view = await run_in_threadpool(catalog, account_id)
        try:
            return await run_in_threadpool(catalog_ocr.inspect_image, view["items"], bytes(raw))
        except ValueError as exc:
            raise HTTPException(400, "请检查图片和本机 Windows 中文 OCR，或稍后重试。") from exc

    @app.get("/api/snapshots", dependencies=[Depends(require_account_mode)])
    def list_archives() -> list[dict]:
        try:
            return snapshots.list_snapshots(app.state.data_dir)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "无法打开本地快照目录。") from exc

    @app.get("/api/snapshots/{key}", dependencies=[Depends(require_account_mode)])
    def inspect_archive(key: str) -> list[dict]:
        try:
            return snapshots.compare_snapshot(app.state.config, app.state.data_dir, key)
        except (OSError, ValueError, RecursionError) as exc:
            raise HTTPException(409, "快照完整性或文件路径检查失败，无法比对。") from exc

    @app.post("/api/snapshots", dependencies=[Depends(require_idle), Depends(require_account_mode)])
    def save_archive(body: SnapshotConfirmation) -> dict[str, str]:
        if not body.confirm:
            raise HTTPException(400, "请确认创建本地快照。")
        try:
            return {"id": snapshots.create_snapshot(app.state.config, app.state.data_dir)}
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "请确认有可备份文件、总量不超过 32 MiB，且目录可写且不含链接。") from exc

    @app.post("/api/snapshots/{key}/extract", dependencies=[Depends(require_idle), Depends(require_account_mode)])
    def extract_archive(key: str, body: SnapshotConfirmation) -> dict[str, str]:
        if not body.confirm:
            raise HTTPException(400, "请确认解包到独立目录。")
        try:
            return {"destination": snapshots.extract_snapshot(app.state.data_dir, key)}
        except (OSError, ValueError, RecursionError) as exc:
            raise HTTPException(409, "快照校验或解包失败，未替换现有数据。") from exc

    @app.get("/api/prts/recommend")
    def prts_recommend(
        stage: str = Query(default="", max_length=64),
        account_id: str = Query(default="", max_length=64),
    ) -> dict[str, Any]:
        current: AppConfig = app.state.config
        if current.demo_mode or not current.active_accounts():
            return demo_recommend_jobs(stage, account_id or "demo-doctor")

        target = selected_account(current, account_id or None)
        result = prts_match.recommend(target, app.state.data_dir, stage)
        if current is not app.state.config:
            raise HTTPException(409, "账号设置已变化，请刷新并重新匹配。")
        return result

    @app.post("/api/accounts/{account_id}/prts/export", dependencies=[Depends(require_account_mode)])
    def export_prts(account_id: str, payload: prts_match.ExportRequest) -> dict[str, Any]:
        current = app.state.config
        target = selected_account(current, account_id)
        try:
            job = prts_match.export(target, app.state.data_dir, payload)
        except prts_match.Unavailable as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if current is not app.state.config:
            raise HTTPException(409, "账号设置已变化，请重新匹配。")
        return {"account_id": target.id, "stage": payload.stage, "job_id": payload.job_id, "job": job}

    @app.post("/api/accounts/{account_id}/monthly-card/confirm", dependencies=[Depends(require_account_mode)])
    def confirm_monthly_card(account_id: str) -> dict[str, Any]:
        current: AppConfig = app.state.config
        acc = next((a for a in current.active_accounts() if a.id == account_id), None)
        if acc is None:
            raise HTTPException(status_code=404, detail=f"Account not found: {account_id}")
        acc_dir = resolve_account_dir(acc, app.state.data_dir)
        receipt_dir = app.state.data_dir / "state" / "monthly_card" / acc.id
        result = confirm_monthly_card_today(acc, acc_dir, receipt_dir=receipt_dir)
        return {"ok": True, "monthly_card": result}

    @app.get("/api/doctor", dependencies=[Depends(require_idle)])
    def doctor_check(
        check_network: bool = Query(default=False),
        check_device: bool = Query(default=False),
    ) -> dict[str, Any]:
        if app.state.config.demo_mode:
            return run_doctor_check(AppConfig(demo_mode=True), app.state.data_dir, check_network=False)
        if check_device:
            require_resolved_actions()
            if guard.emergency_stop.is_triggered:
                raise HTTPException(403, "已急停，禁止访问设备。")
        return run_doctor_check(
            app.state.config,
            app.state.data_dir,
            check_network=check_network,
            check_device=check_device,
        )

    @app.post("/api/accounts/sync-exports", dependencies=[Depends(require_account_mode)])
    def sync_exports() -> dict[str, Any]:
        results = sync_all_exports(app.state.config, app.state.data_dir)
        return {"ok": True, "results": results}

    @app.get("/api/operations")
    def operations_overview() -> dict[str, Any]:
        current: AppConfig = app.state.config
        if current.demo_mode or not current.active_accounts():
            return demo_operations_overview()
        res = get_operations_overview(current, app.state.data_dir)
        res["auto_collect"] = load_collect_snapshot(app.state.data_dir, current)
        return res

    @app.post("/api/collect/run", dependencies=[Depends(require_account_mode), Depends(collection_access)])
    def trigger_auto_collect() -> dict[str, Any]:
        try:
            return run_auto_collect(
                app.state.config, app.state.data_dir, trigger="manual",
                stop_signal=guard.emergency_stop,
            )
        except SafetyViolationError as exc:
            raise HTTPException(403, str(exc)) from exc

    @app.post("/api/onboarding/discover", dependencies=[Depends(require_normal_launch)])
    def onboarding_discover() -> dict[str, Any]:
        return discover_local_environment()

    @app.post("/api/onboarding/first-sync", dependencies=[Depends(require_account_mode)])
    def onboarding_first_sync(req: FirstSyncRequest) -> dict[str, Any]:
        with exclusive_device_access():
            current = app.state.config
            acc = selected_account(current, req.account_id)
            detail = {"account_id": acc.id, "launch_maa": req.launch_maa, "launch_emulator": req.launch_emulator}
            outcome = "failed"
            try:
                live = req.launch_maa or req.launch_emulator
                if live and any(
                    other.id != acc.id and (
                        (acc.emulator.adb_endpoint and acc.emulator.adb_endpoint.casefold()
                         == (other.emulator.adb_endpoint or "").casefold())
                        or (acc.autopilot.expected_uid and acc.server == other.server
                            and acc.autopilot.expected_uid == other.autopilot.expected_uid)
                    ) for other in current.active_accounts()
                ):
                    raise SafetyViolationError("多个已启用账号共用设备或 UID，请先核对绑定。")
                with exclusive_run([acc], app.state.data_dir) if live else nullcontext():
                    check_device_access(live)
                    res = run_first_sync(
                        current.model_copy(update={"accounts": [acc]}),
                        app.state.data_dir,
                        launch_maa=req.launch_maa,
                        launch_emulator=req.launch_emulator,
                        wait_seconds=req.wait_seconds,
                        stop_signal=guard.emergency_stop,
                    )
                if res.get("stopped"):
                    outcome = "stopped"
                elif res.get("ok"):
                    outcome = "ok"
                return res
            except SafetyViolationError as exc:
                outcome = "blocked"
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            finally:
                guard.record_audit(
                    "onboarding_first_sync", mode="onboarding", outcome=outcome, detail=detail
                )

    @app.get("/api/onboarding/diagnostic", dependencies=[Depends(require_idle)])
    def onboarding_diagnostic() -> dict[str, str]:
        current = app.state.config
        safe_config = AppConfig(demo_mode=True) if current.demo_mode else current
        return {"text": build_sanitized_diagnostic(safe_config, app.state.data_dir)}

    @app.put("/api/operations/{account_id}", dependencies=[Depends(require_account_mode)])
    def update_operations(account_id: str, payload: AccountOperationsState) -> dict[str, Any]:
        current: AppConfig = app.state.config
        acc = next((a for a in current.active_accounts() if a.id == account_id), None)
        if acc is None:
            raise HTTPException(status_code=404, detail=f"Account not found: {account_id}")
        try:
            saved = save_account_operations(account_id, payload, app.state.data_dir, manual=acc)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "account_id": account_id, "state": saved}

    @app.post("/api/emulator/{account_id}/probe", dependencies=[Depends(require_account_mode)])
    def emulator_probe(
        account_id: str,
        auto_launch: bool = Query(default=False),
        wait_seconds: int = Query(default=30, ge=5, le=60),
    ) -> dict[str, Any]:
        with exclusive_device_access():
            current: AppConfig = app.state.config
            acc = next((a for a in current.active_accounts() if a.id == account_id), None)
            if acc is None:
                raise HTTPException(status_code=404, detail=f"Account not found: {account_id}")
            try:
                check_device_access(auto_launch)
                return probe_account_emulator(
                    acc, auto_launch=auto_launch, wait_seconds=wait_seconds,
                    stop_signal=guard.emergency_stop,
                )
            except SafetyViolationError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.put("/api/accounts/{account_id}/autopilot-policy", dependencies=[Depends(require_idle), Depends(require_account_mode)])
    def update_account_autopilot_policy(
        account_id: str,
        policy: AutopilotAccountPolicy,
    ) -> dict[str, Any]:
        current: AppConfig = app.state.config.model_copy(deep=True)
        target_acc = selected_account(current, account_id)
        target_acc.autopilot = policy
        target = app.state.config_path or (WORK_ROOT / "config.json")
        save_config(current, target)
        app.state.config = current
        autopilot_mgr.invalidate()
        timer.cancel("账号策略已变更，请重新演练轮换。")
        app.state.config_path = target
        return {"ok": True, "account_id": account_id, "autopilot": policy.model_dump(mode="json")}

    def riic_box(account_id: str):
        current = app.state.config
        if current.demo_mode or not current.active_accounts():
            if account_id != "demo-doctor":
                raise HTTPException(404, "未找到演示账号。")
            sample = {
                spec["name"]: {"char_id": cid, "elite": len(spec["caps"]) - 1,
                               "level": spec["caps"][-1]}
                for cid, spec in list(training_catalog()["operators"].items())[:120]
            }
            return None, sample, {"source": "demo", "present": True}
        acc = selected_account(current, account_id)
        snap, box = read_account_snapshot(acc.id, resolve_account_dir(acc, app.state.data_dir))
        info = snap["box"]
        source = {k: info[k] for k in ("source", "present", "updated_at", "synced_at")}
        return acc, box if info["source"] == "maa_export" else {}, source

    mount_terminal(app, selected_account, riic_box, sky)
    mount_base(app, exclusive_device_access, riic_box, sky)

    @app.post("/api/riic/{account_id}/generate")
    def riic_generate(
        account_id: str,
        layout: Literal["243", "252", "153", "132"] = "243",
        shift_mode: Literal["2shift", "3shift"] = "2shift",
        first_shift_hour: int = Query(default=8, ge=0, le=23),
        first_shift_minute: int = Query(default=10, ge=0, le=59),
        first_shift_time: str | None = Query(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$"),
        preview_only: bool = False,
    ) -> dict[str, Any]:
        hh, mm = first_shift_hour, first_shift_minute
        if first_shift_time:
            hh, mm = map(int, first_shift_time.split(":"))
        acc, box, source = riic_box(account_id)
        try:
            result = generate_riic_schedule(
                account_id, acc.name if acc else "Doctor_Demo", box,
                layout=layout, shift_mode=shift_mode, first_shift_hour=hh, first_shift_minute=mm,
                save_dir=app.state.data_dir / "riic" if acc and not preview_only else None,
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(409, "无法生成排班，请检查干员导出及排班目录。") from exc
        return {**result, "source": source}


    @app.post("/api/vision/{account_id}/sync-routine", dependencies=[Depends(collection_access)])
    def vision_sync_routine(account_id: str) -> dict[str, Any]:
        current: AppConfig = app.state.config
        if current.demo_mode or not current.active_accounts():
            return {"ok": True, "source": "demo", "updated_fields": [], "message": "Demo 模式无需真机识别"}

        acc = next((a for a in current.active_accounts() if a.id == account_id), None)
        if acc is None:
            raise HTTPException(status_code=404, detail=f"Account not found: {account_id}")

        overview = get_operations_overview(current, app.state.data_dir)
        entry = next((e for e in overview["accounts"] if e["account_id"] == account_id), None)
        state = AccountOperationsState.model_validate(entry["state"]) if entry else AccountOperationsState()

        updated: list[str] = []
        if state.weekly.annihilation_source in ("gui.log", "asst.log"):
            updated.append("本周剿灭合成玉（MAA）")

        # 2. From live game screen OCR if emulator is connected
        ocr_used = False
        adapter = None if current.safety.read_only_mode else create_emulator_adapter(acc.emulator)
        if adapter is not None and adapter.is_connected():
            try:
                captured_at = datetime.now(UTC)
                img = adapter.capture_screen()
                ocr_hits = read_routine(img, acc.maa_dir)
                ocr_used = True
                if "green_certs" in ocr_hits:
                    state.certs.observe("green_certs", ocr_hits["green_certs"])
                    updated.append("绿票(OCR)")
                if "yellow_certs" in ocr_hits:
                    state.certs.observe("yellow_certs", ocr_hits["yellow_certs"])
                    updated.append("黄票(OCR)")
                if "red_certs" in ocr_hits:
                    state.certs.observe("red_certs", ocr_hits["red_certs"])
                    updated.append("红票(OCR)")
                if "annihilation_orundum" in ocr_hits:
                    state.weekly.observe(ocr_hits["annihilation_orundum"], captured_at, "OCR", ocr_hits.get("annihilation_limit", 1800))
                    updated.append("剿灭合成玉(OCR)")
            except (EmulatorError, OSError):
                pass

        if guard.emergency_stop.is_triggered:
            raise HTTPException(403, "已急停，识别结果未写入。")
        if updated:
            saved = save_account_operations(account_id, state, app.state.data_dir)
            msg = f"已填入 {', '.join(updated)}"
        elif ocr_used:
            saved = state.model_dump(mode="json")
            msg = "已截取游戏画面但未匹配到绿/黄票或剿灭数字（请停留在采购中心凭证交易所或剿灭界面后重试）"
        else:
            saved = state.model_dump(mode="json")
            msg = "未取得新的识别结果，已保留原有记录。"
            if current.safety.read_only_mode:
                msg += "只读模式下仅核对本地数据。"
        return {"ok": bool(updated), "updated_fields": updated, "state": saved, "message": msg}

    @app.post("/api/vision/{account_id}/detect-riic-layout", dependencies=[Depends(collection_access)])
    def vision_detect_riic_layout(account_id: str) -> dict[str, Any]:
        current: AppConfig = app.state.config
        if current.demo_mode or not current.active_accounts():
            return {"ok": True, "layout": "243", "source": "demo", "message": "Demo 模式默认 243 布局"}
        acc = next((a for a in current.active_accounts() if a.id == account_id), None)
        if acc is None:
            raise HTTPException(status_code=404, detail=f"Account not found: {account_id}")
        return detect_riic_layout(acc, use_device=not current.safety.read_only_mode)

    @app.post("/api/vision/{account_id}/scan-activity-shop", dependencies=[Depends(collection_access)])
    def vision_scan_activity_shop(account_id: str) -> dict[str, Any]:
        current: AppConfig = app.state.config
        if current.demo_mode or not current.active_accounts():
            dummy = AccountConfig(id="demo-doctor", name="Demo")
            return scan_activity_shop(
                dummy, app.state.data_dir / "accounts" / "demo-doctor",
                demo_mode=True, use_device=False,
            )
        acc = next((a for a in current.active_accounts() if a.id == account_id), None)
        if acc is None:
            raise HTTPException(status_code=404, detail=f"Account not found: {account_id}")
        acc_dir = resolve_account_dir(acc, app.state.data_dir)
        result = scan_activity_shop(acc, acc_dir, use_device=not current.safety.read_only_mode)
        if guard.emergency_stop.is_triggered:
            raise HTTPException(403, "已急停，识别结果未写入。")
        if result.get("ok") and result.get("source") in ("game_ocr", "game_ocr_nav"):
            save_activity_shop_scan(acc.id, result, app.state.data_dir)
        return result

    @app.get("/api/autopilot/status")
    def autopilot_status() -> dict[str, Any]:
        return {**autopilot_mgr.status(guard, app.state.config, app.state.data_dir),
                "rotation_timer": timer.status()}

    @app.get("/api/autopilot/report")
    def autopilot_report(day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")) -> dict:
        if day:
            try:
                date.fromisoformat(day)
            except ValueError as exc:
                raise HTTPException(422, "请选择有效的游戏日。") from exc
        try:
            monitor = autopilot_mgr.monitor
            return Archive(app.state.data_dir).report(day or game_date(), monitor.active_id)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise HTTPException(503, "无法读取本地运行报告，请核对操作台账。") from exc

    @app.post("/api/autopilot/rotation/cancel")
    def cancel_rotation() -> dict[str, Any]:
        timer.cancel()
        autopilot_mgr.invalidate()
        guard.record_audit("rotation_timer", mode="manual", outcome="cancelled")
        return {"ok": True, "timer": timer.status()}

    @app.post("/api/autopilot/simulate")
    def preview_strategy(batch: BatchOptions) -> dict:
        return simulate_strategy(batch)

    @app.post("/api/autopilot/dry-run", dependencies=[Depends(require_idle)])
    def autopilot_dry_run(
        batch: BatchOptions | None = None, reward_account_id: str | None = None,
        daily_account_id: str | None = None,
        rotation: RotationMode | None = None,
        growth_account_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            plan = autopilot_mgr.dry_run(
                app.state.config, app.state.data_dir, guard, batch, reward_account_id, daily_account_id, rotation,
                growth_account_id,
            )
        except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
            if rotation == "resume":
                raise HTTPException(409, "断点不可用。请核对上次提交、配置、日常资源和当日额度。") from exc
            raise HTTPException(409, "无法核对托管记录或生成演练，请检查数据目录。") from exc
        return {"ok": True, "plan": plan}

    @app.post("/api/autopilot/run", status_code=202)
    def autopilot_run(payload: AutopilotRunRequest | None = None) -> dict[str, Any]:
        req = payload or AutopilotRunRequest()
        if not device_lock.acquire(blocking=False):
            raise HTTPException(409, "另一个操作正在使用设备，不能重复执行。")
        transferred = False
        try:
            guard.assert_can_apply()
            if app.state.config_path and load_config(app.state.config_path)[0] != app.state.config:
                autopilot_mgr.invalidate()
                raise HTTPException(409, "磁盘配置已变化，请重新加载配置并演练。")
            frozen = app.state.config.model_copy(deep=True)
            path = app.state.config_path

            def valid() -> bool:
                return bool(path and path.is_file() and app.state.config == frozen and load_config(path)[0] == frozen)

            state = autopilot_mgr.start_apply(
                app.state.config, app.state.data_dir, guard, plan_id=req.plan_id,
                confirm=req.confirm, confirm_spend=req.confirm_spend, confirm_batch=req.confirm_batch,
                confirm_rotation=req.confirm_rotation, confirm_growth=req.confirm_growth, arm=timer.arm,
                release=device_lock.release, valid=valid,
            )
            transferred = True
            return {"ok": True, "state": state, "message": "已启用本号跨天培养。" if state == "armed" and timer.status().get("growth")
                    else "已启用定时轮换。" if state == "armed"
                    else "已接收本轮执行请求，请查看核验结果。"}
        except SafetyViolationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise HTTPException(409, "无法核对配置或托管记录，未启动执行。") from exc
        finally:
            if not transferred:
                device_lock.release()

    @app.post("/api/autopilot/resolve", dependencies=[Depends(require_idle), Depends(require_account_mode)])
    def resolve_autopilot(req: ResolveRequest) -> dict[str, Any]:
        if not req.confirm:
            raise HTTPException(403, "仅在核实游戏结果后才可记录人工结论。")
        try:
            autopilot_mgr.resolve(app.state.config, app.state.data_dir, guard, req.id, req.applied)
        except (SafetyViolationError, RuntimeError, OSError, sqlite3.Error) as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/autopilot/finish")
    def finish_autopilot_batch() -> dict:
        try:
            autopilot_mgr.finish_batch()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/autopilot/stop")
    def emergency_stop() -> dict[str, Any]:
        if app.state.base_day:
            app.state.base_day.stop.set()
        app.state.safety_guard.emergency_stop.trigger()
        timer.cancel("已急停，解除急停不会恢复定时授权。")
        autopilot_mgr.invalidate()
        app.state.scheduler_preview = None
        app.state.safety_guard.record_audit(
            "emergency_stop",
            mode="system",
            outcome="triggered",
        )
        return {"ok": True, "emergency_stop": True}

    @app.post("/api/autopilot/reset-stop")
    def reset_emergency_stop() -> dict[str, Any]:
        with exclusive_device_access():
            guard.emergency_stop.reset()
        return {"ok": True, "emergency_stop": False}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @app.post("/api/riic/{account_id}/import")
    def riic_import(
        account_id: str,
        payload: dict[str, Any],
        first_shift_time: str = Query(default="08:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$"),
    ) -> dict[str, Any]:
        try:
            _, box, source = riic_box(account_id)
            result = parse_external_riic_json(
                payload, box=box, account_id=account_id, first_shift_time=first_shift_time
            )
            return {**result, "source": source}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/riic/{account_id}/adjust")
    def riic_adjust(
        account_id: str, payload: dict[str, Any], request: Request, response: Response,
        revision: str,
        first_shift_time: str = Query(default="08:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$"),
    ) -> dict[str, Any]:
        protect_request(request, response, write=True)
        acc, box, source = riic_box(account_id)
        if not acc or not skland.eligible(acc) or revision != skland.scope(acc):
            raise HTTPException(409, "请重新核对本号的区服及森空岛绑定。")
        try:
            state = sky.status(acc, app.state.data_dir)
            if (not state["linked"] or (not state["snapshot"].get("field_at")
                    and (not state["fresh"] or state["error"]))
                    or state["revision"] != revision or state["account_id"] != account_id):
                raise HTTPException(409, "请先刷新本号森空岛数据，需在 15 分钟内。")
            if not state.get("riic_fresh"):
                raise HTTPException(409, "基建更新时间缺失或已超过 15 分钟。请等森空岛同步后刷新，不要重复换班。")
            original = parse_external_riic_json(
                payload, box=box, account_id=account_id, first_shift_time=first_shift_time
            )
            now = datetime.now()
            result = adjust_riic(original, box, state["snapshot"], now.hour * 60 + now.minute)
            return {**result, "source": source}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (OSError, skland.LinkError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, "无法确认本号基建与心情数据，请重新刷新。") from exc

    def change_schedule(req: SchedulerClearRequest) -> dict[str, Any]:
        current: AppConfig = app.state.config
        scheduler = current.scheduler
        demo = current.demo_mode or not current.active_accounts()
        times = req.times if isinstance(req, SchedulerSyncRequest) else None
        operation = "clear" if times is None else "sync"
        sandbox = scheduler.sandbox_mode
        mode = ("sandbox-dry-run" if sandbox else "dry-run") if req.dry_run else (
            "sandbox" if sandbox else "apply"
        )
        detail: dict[str, Any] = {
            "prefix": req.prefix if req.prefix is not None else scheduler.windows_task_prefix,
            "sandbox": sandbox,
        }
        outcome = "blocked"
        try:
            if not sandbox and (not scheduler.enabled or demo):
                raise HTTPException(403, "当前未启用 Windows 任务管理，或正在演示模式下运行。")
            if not req.dry_run:
                if demo:
                    raise HTTPException(403, "演示模式或无启用账号时仅可预览。")
                if guard.emergency_stop.is_triggered:
                    raise HTTPException(403, "已急停，禁止变更定时任务。")
                if not sandbox and current.safety.read_only_mode:
                    raise HTTPException(403, "只读模式禁止变更 Windows 任务。")

            target = collection_target(
                current, app.state.data_dir, app.state.config_path, WORK_ROOT, prefix=req.prefix,
            )
            if not sandbox and sys.platform != "win32":
                mode = "unsupported"
                return {
                    "ok": False, "mode": mode, "sandbox": False, "verified": False,
                    "prefix": target.prefix, "error": "当前系统不支持 Windows 定时任务。",
                }
            if req.dry_run:
                app.state.scheduler_preview = None
                plan = target.plan(times, demo=demo)
                preview_id = secrets.token_urlsafe(18)
                app.state.scheduler_preview = (
                    preview_id, time.monotonic() + SCHEDULER_PREVIEW_TTL, target, times, plan,
                )
                outcome = "preview"
                detail.update(count=len(plan["tasks"]), removed=plan["removed"])
                return {**plan, "preview_id": preview_id, "verified": False}

            pending = app.state.scheduler_preview
            if not pending or pending[0] != req.preview_id:
                raise ScheduleChanged("未找到有效预览，请先预览本次变更。")
            # Consume even if applying fails. Never replay an uncertain Windows write.
            app.state.scheduler_preview = None
            _, expires, previous_target, previous_times, plan = pending
            if time.monotonic() >= expires or previous_target != target or previous_times != times:
                raise ScheduleChanged("预览已过期或任务配置已变更，请重新预览。")
            outcome = "unverified"
            result = target.apply(plan, stop_signal=guard.emergency_stop)
            outcome = "verified"
            detail.update(count=result["applied_count"], removed=result["removed"])
            return result
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except ScheduleChanged as exc:
            outcome = "stale"
            raise HTTPException(409, str(exc)) from exc
        except SafetyViolationError as exc:
            outcome = "blocked"
            raise HTTPException(403, str(exc)) from exc
        except (ScheduleUnavailable, OSError, subprocess.SubprocessError) as exc:
            if req.dry_run:
                outcome = "failed"
            return {
                "ok": False, "mode": mode, "sandbox": sandbox, "verified": False,
                "prefix": detail["prefix"], "error": str(exc),
            }
        finally:
            guard.record_audit(f"scheduler_{operation}", mode=mode, outcome=outcome, detail=detail)

    @app.post("/api/scheduler/sync")
    def scheduler_sync(req: SchedulerSyncRequest) -> dict[str, Any]:
        with exclusive_device_access():
            return change_schedule(req)

    @app.post("/api/scheduler/clear")
    def scheduler_clear(req: SchedulerClearRequest) -> dict[str, Any]:
        with exclusive_device_access():
            return change_schedule(req)


    @app.post("/api/server/shutdown")
    def shutdown_server() -> dict[str, Any]:
        # Keep the lock up to process exit so MAA cannot start during the delay.
        if not device_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="请等待当前操作结束并恢复配置后再退出。")

        def _stop() -> None:
            time.sleep(0.25)
            if demo_storage:
                demo_storage.cleanup()
            os._exit(0)

        threading.Thread(target=_stop, daemon=True).start()
        return {"ok": True, "message": "后台服务正在安全退出"}

    if release:
        # Never expose the experimental runners, including to older browser tabs.
        excluded = {"/api/autopilot/run", "/api/riic/{account_id}/day", "/api/riic/{account_id}/day/stop"}
        app.router.routes[:] = [route for route in app.router.routes if route.path not in excluded]

    if STATIC_DIR.exists() and (STATIC_DIR / "index.html").exists():

        @app.get("/terminal", include_in_schema=False)
        @app.get("/details", include_in_schema=False)
        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(
                STATIC_DIR / "index.html",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )

        app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

    return app
