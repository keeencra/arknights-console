"""Local terminal workspaces, with explicit consent for network requests."""

import re
import time
from typing import Literal

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from core.automation.safety import SafetyViolationError
from core.planners.training import catalog
from core.services import skland
from core.services.materials import _timestamp


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "poll", "cancel", "refresh", "enable", "pause", "unlink"]
    revision: str
    ticket: str = Field("", max_length=96)
    second: str = ""
    second_revision: str = ""


def protect_request(request, response, *, write=False):
    response.headers["Cache-Control"] = "no-store"
    origin = request.headers.get("origin")
    if (
        request.url.hostname not in ("127.0.0.1", "localhost", "::1")
        or not request.client
        or request.client.host not in ("127.0.0.1", "::1", "testclient")
        or (origin and origin != f"{request.url.scheme}://{request.url.netloc}")
        or request.headers.get("sec-fetch-site") == "cross-site"
        or (write and request.headers.get("x-ark-local") != "skland")
    ):
        raise HTTPException(403, "请从本机客户端打开此功能。")


def demo_view():
    return {
        "account_id": "demo-doctor",
        "demo": True,
        "eligible": False,
        "uid_suffix": "",
        "available": False,
        "revision": "demo",
        "linked": False,
        "automatic": False,
        "fresh": False,
        "snapshot": {
            "ts": int(time.time()),
            "name": "演示博士",
            "ap": [86, 135],
            "weekly": [1200, 1800],
            "drones": [116, 200],
            "tired": ["示例干员甲"],
            "rooms": [
                {
                    "kind": "制造站",
                    "slot": "示例 A",
                    "level": 3,
                    "product": "赤金",
                    "stock": 16,
                    "limit": 54,
                    "staff": [{"name": "示例干员甲", "mood": 0, "duty": ""}],
                    "remaining": None,
                },
                {
                    "kind": "宿舍",
                    "slot": "示例 B",
                    "level": 4,
                    "product": "",
                    "stock": None,
                    "limit": None,
                    "staff": [{"name": "示例干员乙", "mood": 19, "duty": ""}],
                    "remaining": None,
                },
            ],
            "chars": [
                {
                    "name": "示例干员乙",
                    "elite": 2,
                    "level": 60,
                    "trust": 145,
                    "skill": 7,
                    "masteries": [2, 1, 0],
                    "modules": {"示例模组": 1},
                    "id": "demo",
                }
            ],
        },
    }


def roster(box, source):
    sample = source.get("source") == "demo"
    ts = _timestamp(source.get("synced_at"))
    if not sample and (
        source.get("source") != "maa_export"
        or not ts
        or not 0 <= time.time() - ts.timestamp() <= 86400
    ):
        raise HTTPException(409, "需要 24 小时内有同步时间的 MAA 干员明细，请先同步或导入。")
    db = catalog()["operators"]
    entries = []
    seen = set()
    for name, op in box.items():
        key = op.get("char_id")
        spec = db.get(key) if isinstance(key, str) else None
        if not spec or spec["name"] != name or key in seen:
            continue
        elite, level = op["elite"], op["level"]
        rarity = spec["rarity"] if sample else op["rarity"]
        potential = 1 if sample else op["potential"]
        if (
            rarity != spec["rarity"]
            or not 1 <= potential <= 6
            or not 0 <= elite < len(spec["caps"])
            or not 1 <= level <= spec["caps"][elite]
            or not re.fullmatch(r"char_\d+_[A-Za-z0-9_]+", key)
        ):
            continue
        seen.add(key)
        entries.append(
            {
                "id": key,
                "name": name,
                "own": True,
                "elite": elite,
                "rarity": rarity,
                "level": level,
                "potential": potential,
            }
        )
    if not entries:
        raise HTTPException(409, "没有可核实的干员，请使用含 ID、星级和潜能的完整 MAA 导出。")
    return {"source": source, "skipped": len(box) - len(entries), "entries": entries}


def mount_terminal(app, select, riic_box, service):
    @app.get("/api/riic/{account_id}/roster")
    def export_roster(account_id: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        _, box, source = riic_box(account_id)
        return roster(box, source)

    def link_call(account_id, payload=None):
        cfg = app.state.config
        if cfg.demo_mode or not cfg.active_accounts():
            if account_id != "demo-doctor":
                raise HTTPException(404, "没有此演示账号。")
            if payload:
                raise HTTPException(403, "演示模式不发起线上授权。")
            return demo_view()
        account = select(cfg, account_id)
        data = app.state.data_dir
        try:
            if payload is None:
                return service.status(account, data)
            accounts = [account]
            if payload.second:
                other = select(cfg, payload.second)
                if payload.action not in (
                    "start",
                    "poll",
                    "cancel",
                ) or payload.second_revision != skland.scope(other):
                    raise HTTPException(409, "请重新选择要一起绑定的账号。")
                accounts.append(other)
            return service.action(accounts, data, payload.action, payload.ticket, payload.revision)
        except skland.LinkError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (
            OSError,
            KeyError,
            TypeError,
            AttributeError,
            ValueError,
            SafetyViolationError,
        ) as exc:
            raise HTTPException(409, "无法核对本机授权或角色数据，请检查账号并稍后重试。") from exc

    @app.get("/api/accounts/{account_id}/skland")
    def status(account_id: str, request: Request, response: Response):
        protect_request(request, response)
        return link_call(account_id)

    @app.post("/api/accounts/{account_id}/skland")
    def link(account_id: str, payload: LinkRequest, request: Request, response: Response):
        protect_request(request, response, write=True)
        return link_call(account_id, payload)
