"""Local, confirmed runs. No background schedule, no game action on status reads."""

import secrets
import threading
import time
from typing import Literal

from fastapi import BackgroundTasks, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from core.automation.ledger import Ledger, exclusive_run
from core.automation.riic_live import BaseSession
from core.automation.riic_watch import DayRun, read_report, validate_ready
from core.automation.safety import SafetyViolationError
from core.config import load_config
from core.planners.riic_review import skills
from core.services import riic_field, skland
from server.terminal import protect_request


class BaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["scan", "harvest", "orders", "rotate", "day"]
    revision: str
    crews: list[list[str]] = Field(default_factory=list, max_length=4)
    interval: int = Field(default=30, ge=15, le=300, strict=True)
    dry_run: bool = True
    token: str = ""
    confirm: bool = False


def describe(req, roster):
    if req.action == "rotate":
        if not 2 <= len(req.crews) <= 4:
            raise ValueError("请选择 2 至 4 组中枢名单。")
        for i, crew in enumerate(req.crews):
            if (
                not 1 <= len(crew) <= 5
                or len(set(crew)) != len(crew)
                or not set(crew) <= roster.keys()
                or (i and set(crew) == set(req.crews[i - 1]))
            ):
                raise ValueError("名单须来自本号，不能重复或与上一班相同。")
        return f"连续测试中枢 {len(req.crews)} 班，间隔 {req.interval} 秒。限本次，不更改定时任务。"
    if req.crews:
        raise ValueError("仅换班可提交名单。")
    return {
        "day": "连续运行 24 小时，每 2 小时检查，首轮及第 8、16 小时全基建换班。其余轮次安排低心情换岗。自动收货，交付龙门商法订单会消耗赤金。结束时保留在岗名单。",
        "scan": "进入基建，逐间读取在岗和心情，不换班或收取。",
        "harvest": "仅收取制造站产物，不交付订单。",
        "orders": "仅交付龙门商法订单，会消耗赤金换取龙门币。",
    }[req.action]


def mount_base(app, access, account_box, sky):
    previews = {}
    app.state.base_day = None
    app.state.base_thread = None

    def active():
        return app.state.base_thread is not None and app.state.base_thread.is_alive()

    @app.get("/api/riic/{account_id}/day")
    def status(account_id: str, revision: str, request: Request, response: Response):
        protect_request(request, response)
        acc, _, _ = account_box(account_id)
        if not acc or skland.scope(acc) != revision:
            raise HTTPException(409, "绑定已变化。")
        job = app.state.base_day
        own = bool(job and job.account == acc and job.data == app.state.data_dir)
        report = read_report(app.state.data_dir, acc)
        return {
            "active": own and active(),
            "report": report,
            "error": getattr(job, "error", None) if own else None,
        }

    @app.post("/api/riic/{account_id}/day/stop")
    def stop(account_id: str, revision: str, request: Request, response: Response):
        protect_request(request, response, write=True)
        job = app.state.base_day
        if not job or job.account.id != account_id or skland.scope(job.account) != revision:
            raise HTTPException(409, "本进程未启动该角色的测试。")
        job.stop.set()
        return {"stopping": True}

    @app.post("/api/riic/{account_id}/device")
    def device(
        account_id: str,
        req: BaseRequest,
        request: Request,
        response: Response,
        background: BackgroundTasks,
    ):
        protect_request(request, response, write=True)
        if app.state.release and req.action != "scan":
            raise HTTPException(403, "本地版仅开放基建识别和排班预览。")
        with access():
            config = app.state.config
            data = app.state.data_dir
            acc, box, _ = account_box(account_id)
            guard = app.state.safety_guard
            if not acc or not skland.eligible(acc) or skland.scope(acc) != req.revision:
                raise HTTPException(409, "账号或 UID 已变化，请重新选择。")
            client = None
            try:
                if active():
                    raise SafetyViolationError("本客户端全天测试运行中，请先停止并核实结果。")
                roster = skills(box)
                note = describe(req, roster)
                if req.action == "day":
                    state = sky.status(acc, data)
                    total = validate_ready(state["snapshot"], roster)
                    note = f"本号 {total} 间排班房间。" + note
                key = (
                    req.action,
                    req.revision,
                    req.crews,
                    req.interval,
                    config.model_dump_json(),
                    roster,
                )
                now = time.monotonic()
                for token in list(previews):
                    if previews[token][0] < now:
                        del previews[token]
                if req.dry_run:
                    token = secrets.token_urlsafe(24)
                    previews.clear()
                    previews[token] = (now + 120, key)
                    return {
                        "account_id": account_id,
                        "dry_run": True,
                        "token": token,
                        "message": note + " 无人机加速关闭。",
                        "drones": False,
                    }
                if not req.confirm or previews.pop(req.token, (0, None))[1] != key:
                    raise SafetyViolationError("缺少匹配的本轮演练或已使用，请重新预览。")
                guard.assert_can_apply()
                path = app.state.config_path

                def authorize():
                    if not path or not path.is_file() or load_config(path)[0] != config:
                        raise SafetyViolationError("配置已变化，已停止。")

                authorize()
                if req.action == "day":
                    if Ledger(data).pending():
                        raise SafetyViolationError("上次提交待核实。")
                    job = DayRun(acc, data, box, sky, guard, authorize, access=access)

                    def worker():
                        try:
                            job.run()
                        except SafetyViolationError:
                            if not job.stop.is_set():
                                job.error = "本轮未获设备授权或设备被占用。"
                        except Exception:  # noqa: BLE001 - keep device and credential details local
                            job.error = "测试已停止，请查看最近记录和游戏画面。"

                    app.state.base_day = job
                    app.state.base_thread = threading.Thread(
                        target=worker, daemon=True, name="riic-day"
                    )
                    app.state.base_thread.start()
                    background.add_task(job.ready.set)
                    return {
                        "account_id": account_id,
                        "dry_run": False,
                        "started": True,
                        "drones": False,
                    }
                with exclusive_run([acc], data):
                    if Ledger(data).pending():
                        raise SafetyViolationError("上次提交待核实。")
                    state = sky.status(acc, data)
                    snap = state["snapshot"]
                    if not snap or not roster:
                        raise ValueError("请先关联本号森空岛并导入干员明细。")

                    def invalidate():
                        riic_field.store(data, acc, req.revision, {"changed_at": int(time.time())})

                    client = BaseSession(acc, data, guard, authorize, invalidate=invalidate)
                    im = client.enter()
                    before = client.drones
                    if req.action in ("orders", "rotate"):
                        im, _ = client.scan(im, snap, roster)
                    if req.action in ("harvest", "orders"):
                        im = client.collect(client.notices(im), req.action)
                    if req.action == "rotate":
                        im = client.rotate(im, req.crews, req.interval, roster)
                    im, observed = client.scan(im, snap, roster)
                    after = client.leave(im)
                    merged = riic_field.merge(snap, observed, int(time.time()), skland.FRESH)
                    if merged.get("field_at") != observed["at"]:
                        raise ValueError("本轮识别未能匹配本号房间和干员，结果需核实。")
                    riic_field.store(data, acc, req.revision, observed)
                    return {
                        "account_id": account_id,
                        "dry_run": False,
                        "events": client.events,
                        "before": before,
                        "after": after,
                        "rooms": len(observed["rooms"]),
                    }
            except SafetyViolationError as exc:
                raise HTTPException(403, str(exc)) from exc
            except (ValueError, RuntimeError, skland.LinkError) as exc:
                count = len(client.events) if client else 0
                prefix = f"本次已有 {count} 项操作核实完成，勿重放。" if count else ""
                raise HTTPException(409, prefix + str(exc)) from exc
            except (OSError, KeyError, TypeError) as exc:
                raise HTTPException(409, "实机读取异常，请核对页面及待核实记录。") from exc
