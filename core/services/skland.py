"""Opt-in Skland read-only projection. Nothing in here dispatches a game action."""

import base64
import ctypes as ct
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from pydantic import BaseModel

from core.automation.ledger import exclusive_run
from core.automation.safety import SafetyViolationError
from core.services import riic_field
from core.services.items import ITEMS
from core.services.local_files import checked_path, save_model

FRESH = 900
INTERVAL = 600
ROOMS = {
    "control": "控制中枢",
    "tradings": "贸易站",
    "manufactures": "制造站",
    "powers": "发电站",
    "dormitories": "宿舍",
    "meeting": "会客室",
    "hire": "办公室",
    "training": "训练室",
}
PRODUCTS = {
    "3003": "赤金",
    "3141": "源石碎片",
    "2001": "基础作战记录",
    "2002": "初级作战记录",
    "2003": "中级作战记录",
    "2004": "高级作战记录",
    **{
        k: name
        for k, (name, group, _) in ITEMS.items()
        if group == "chip" and name.endswith("双芯片")
    },
}


class LinkError(Exception):
    pass


class AuthorizationExpired(LinkError):
    pass


class Envelope(BaseModel):
    protected: str


class Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]


def protect(raw: bytes, *, decrypt=False) -> bytes:
    if sys.platform != "win32":
        raise LinkError("森空岛授权需要 Windows 当前用户的数据保护功能。")
    buf = ct.create_string_buffer(raw)
    src = Blob(len(raw), ct.cast(buf, ct.c_void_p))
    dest = Blob()
    api = ct.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ct.byref(src), None, None, None, None, 1, ct.byref(dest)):
        raise LinkError("此 Windows 用户无法读写本机关联，已保留原记录。")
    try:
        return ct.string_at(dest.data, dest.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(dest.data))


def vault(data: Path) -> Path:
    return checked_path(data, "private/skland.win.json")


def read(data: Path) -> dict:
    path = vault(data)
    if not path.exists():
        return {"links": {}, "sessions": {}}
    blob = Envelope.model_validate_json(path.read_bytes()).protected
    return json.loads(protect(base64.b64decode(blob, validate=True), decrypt=True))


def write(data, db):
    refs = {v["session"] for v in db["links"].values()}
    db["sessions"] = {k: v for k, v in db["sessions"].items() if k in refs}
    raw = protect(json.dumps(db, ensure_ascii=False).encode())
    save_model(vault(data), Envelope(protected=base64.b64encode(raw).decode()))


def scope(a):
    return hashlib.sha256(
        json.dumps([a.id, a.server.value, a.autopilot.expected_uid]).encode()
    ).hexdigest()


def eligible(a):
    return a.server.value in ("official", "bilibili") and bool(a.autopilot.expected_uid)


def rows(values):
    return [r for r in values if isinstance(r, dict)] if isinstance(values, list) else []


def num(x):
    return x if type(x) is int and 0 <= x <= 10**12 else None


def label(s):
    return s.strip()[:80] if isinstance(s, str) else ""


def _workshop(building, name, ts):
    """Optional one-seat room. It is not part of the ordinary rotation's full scan."""
    room = building.get("workshop")
    if not isinstance(room, dict):
        return {}
    at, level, slot = num(room.get("lastUpdateTime")), num(room.get("level")), label(room.get("slotId"))
    crew = room.get("chars")
    if (not at or at > ts or not slot or level not in (1, 2, 3)
            or not isinstance(crew, list) or len(crew) > 1):
        return {}
    staff = []
    for actor in crew:
        if not isinstance(actor, dict) or not label(actor.get("charId")) or not name(actor):
            return {}
        ap = num(actor.get("ap"))
        if ap is None or ap > 24 * 360000:
            return {}
        # Only whole points can pay the next recipe, never round up.
        staff.append({"name": name(actor), "mood": ap // 360000})
    return {"workshop": {"at": at, "slot": slot, "level": level, "staff": staff}}


def _orders(stock):
    """An order's displayed payment is authoritative, including any bonuses."""
    if not isinstance(stock, list):
        return []
    orders = []
    seen = set()
    for order in stock:
        if not isinstance(order, dict) or order.get("type") != "O_GOLD":
            return []
        if "instId" in order:
            ident = order["instId"]
            if type(ident) is not int or ident in seen:
                return []
            seen.add(ident)
        goods, gain = order.get("delivery"), order.get("gain")
        if not (
            isinstance(goods, list)
            and len(goods) == 1
            and isinstance(goods[0], dict)
            and isinstance(gain, dict)
        ):
            return []
        cost = goods[0]
        gold, lmd = num(cost.get("count")), num(gain.get("count"))
        if not (
            cost.get("type") == "MATERIAL"
            and cost.get("id") == "3003"
            and gain.get("type") == "GOLD"
            and gain.get("id") == "4001"
            and gold is not None
            and lmd
        ):
            return []
        orders.append({"gold": gold, "lmd": lmd})
    return orders


def _production(room, item):
    """Persist only the numeric production observations. Never store a raw order."""
    result = {"at": num(room.get("lastUpdateTime")), "end": num(room.get("completeWorkTime"))}
    if item is None:
        result["orders"] = _orders(room.get("stock")) if room.get("strategy") == "O_GOLD" else []
    else:
        speed = room.get("speed")
        result.update(
            ready=num(room.get("complete")),
            queued=num(room.get("remain")),
            speed=speed if type(speed) in (int, float) and 0.0001 <= speed <= 10.99 else None,
            base_seconds=num(item.get("costPoint")),
            unit_weight=num(item.get("weight")),
        )
    return result


def main_stage_hint(stage_id):
    """Keep a known chapter node only. This is not a first-clear receipt."""
    if not isinstance(stage_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,48}", stage_id):
        return None
    from core.services.module_conditions import index

    try:
        known = index()["prerequisite_stages"]
        matches = [key for key, node in known.items()
                   if node["kind"] == "main" and node["id"] == stage_id]
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        return None
    return matches[0] if len(matches) == 1 else None


def project(a, records, previous, now):
    official = a.server.value == "official"
    channel = r"官方服?|官服|鹰角网络|鹰角" if official else r"(b|bilibili|哔哩哔哩)(服|服务器)?"
    uid = a.autopilot.expected_uid
    matches = [
        r
        for r in rows(records)
        if r.get("uid") == uid
        and r.get("official") is official
        and re.fullmatch(channel, label(r.get("channel")), re.IGNORECASE)
    ]
    if not eligible(a) or len(matches) != 1:
        raise LinkError("未唯一匹配本号区服和 UID。请检查森空岛角色绑定及设置向导。")
    role = matches[0]
    info = role["info"]
    status = info["status"]
    nickname = label(status.get("name"))
    if (
        str(status.get("uid")) != uid
        or not nickname
        or re.sub(r"#\d{4,6}$", "", nickname) != re.sub(r"#\d{4,6}$", "", label(role.get("name")))
    ):
        raise LinkError("角色详情和绑定身份不同，已保留旧快照。")
    ts = num(info.get("currentTs"))
    if not ts or ts > now + 120 or ts < previous:
        raise LinkError("服务时间异常或快照倒退，已保留旧快照。")
    building = info.get("building") or {}

    def name(actor):
        key = label(actor.get("charId"))
        return label((info.get("charInfoMap") or {}).get(key, {}).get("name")) or key

    rooms = []
    production_updates = []
    for key, title in ROOMS.items():
        value = building.get(key)
        for room in rows([value] if isinstance(value, dict) else value):
            if key in ("tradings", "manufactures"):
                production_updates.append(num(room.get("lastUpdateTime")))
            staff = room.get("chars")
            product = ""
            item = None
            stock = limit = None
            if key == "training":
                staff = [room.get("trainee"), room.get("trainer")]
            if key == "tradings":
                product = {"O_GOLD": "龙门币", "O_DIAMOND": "合成玉"}.get(room.get("strategy"), "")
                stock = len(room["stock"]) if isinstance(room.get("stock"), list) else None
                limit = num(room.get("stockLimit"))
            if key == "manufactures":
                formulas = info.get("manufactureFormulaInfoMap") or {}
                key_id = room.get("formulaId")
                item = formulas.get(str(key_id), {}) if type(key_id) in (str, int) else {}
                if not isinstance(item, dict) or str(item.get("id", key_id)) != str(key_id):
                    item = {}
                product = PRODUCTS.get(item.get("itemId"), "")
                stock, limit = num(room.get("weight")), num(room.get("capacity"))
            people = []
            for c in rows(staff):
                ap = num(c.get("ap"))
                mood = min(24, round(ap / 360000, 1)) if ap is not None else None
                if key == "dormitories":
                    # A displayed 23.99 must not qualify for a 24-point recall.
                    mood = ap // 36000 / 10 if ap is not None and ap <= 8640000 else None
                people.append(
                    {
                        "name": name(c),
                        "mood": mood,
                        "duty": ("受训" if c is room.get("trainee") else "协助")
                        if key == "training"
                        else "",
                    }
                )
            rooms.append(
                {
                    "kind": title,
                    "slot": label(room.get("slotId")),
                    "level": num(room.get("level")),
                    "product": product,
                    "stock": stock,
                    "limit": limit,
                    "staff": people if isinstance(staff, list) else None,
                    "remaining": num(room.get("remainSecs")),
                }
            )
            if key in ("tradings", "manufactures"):
                rooms[-1]["production"] = _production(room, item)
            if key == "dormitories":
                comfort, level = num(room.get("comfort")), rooms[-1]["level"]
                if comfort is not None and comfort <= 5000 and level in (1, 2, 3, 4, 5):
                    rooms[-1]["comfort"] = min(comfort, level * 1000)
    chars = []
    for c in rows(info.get("chars")):
        chars.append(
            {
                "id": label(c.get("charId")),
                "name": name(c),
                "elite": num(c.get("evolvePhase")),
                "level": num(c.get("level")),
                "skill": num(c.get("mainSkillLvl")),
                "trust": num(c.get("favorPercent")),
                "masteries": [num(s.get("specializeLevel")) for s in rows(c.get("skills"))],
                "modules": {
                    label(e.get("id")): num(e.get("level"))
                    for e in rows(c.get("equip"))
                    if e.get("locked") is False
                    and label(e.get("id")).startswith("uniequip_")
                    and not label(e.get("id")).startswith("uniequip_001_")
                },
            }
        )

    def pair(obj, first, second):
        return [num((obj or {}).get(first)), num((obj or {}).get(second))]

    labor = building.get("labor") or {}
    return {
        "ts": ts,
        # currentTs timestamps the response, even when the building data is cached.
        "riic_ts": min(production_updates)
        if production_updates and all(t and t <= ts for t in production_updates)
        else None,
        "name": nickname,
        "rooms": rooms,
        **_workshop(building, name, ts),
        "chars": chars,
        "ap": pair(status.get("ap"), "current", "max"),
        "main_stage": main_stage_hint(status.get("mainStageProgress")),
        "weekly": pair((info.get("campaign") or {}).get("reward"), "current", "total"),
        "drones": pair(building.get("labor"), "value", "maxValue"),
        "labor": {
            "at": num(labor.get("lastUpdateTime")),
            "remaining": num(labor.get("remainSecs")),
        },
        "tired": [name(x) for x in rows(building.get("tiredChars"))]
        if isinstance(building.get("tiredChars"), list)
        else None,
    }


def attach(a, data: Path, box: dict, *, confirmed: set[str] | None = None):
    """Supplement unique matches in memory. Never overwrite MAA observations."""
    if not eligible(a):
        return None
    try:
        snap = read(data)["links"].get(scope(a), {}).get("snapshot")
        if not isinstance(snap, dict) or num(snap.get("ts")) is None or not 0 <= time.time() - snap["ts"] <= FRESH:
            return None
        chars = rows(snap.get("chars"))
        names = Counter(label(c.get("name")) for c in chars)
        ids = Counter(label(c.get("id")) for c in chars)
        matched = 0
        for c in chars:
            name, cid = label(c.get("name")), label(c.get("id"))
            if not name or not cid or names[name] != 1 or ids[cid] != 1:
                continue
            op = box.get(name)
            if not isinstance(op, dict) or not all(
                type(c.get(k)) is int and type(op.get(k)) is int and op[k] == c[k]
                for k in ("elite", "level")
            ) or op.get("char_id") != cid:
                continue
            rank = num(c.get("skill"))
            skills = c.get("masteries")
            valid = isinstance(skills, list) and len(skills) <= 3 and all(num(s) in range(4) for s in skills)
            if op.get("skill_level") is None and rank in range(1, 8):
                op["skill_level"] = rank
            if not op.get("skills") and valid:
                op["skills"] = list(skills)
            modules = c.get("modules")
            if not op.get("modules") and not op.get("module") and isinstance(modules, dict):
                op["modules"] = {
                    k: v for k, v in modules.items()
                    if isinstance(k, str) and k.startswith("uniequip_") and num(v) in range(1, 4)
                }
            op["skland_trust"] = num(c.get("trust"))
            if (confirmed is not None and valid and rank in range(1, 8)
                    and op.get("skills") == skills and op.get("skill_level") == rank):
                confirmed.add(name)
            matched += 1
        return {"at": snap["ts"], "count": matched} if matched else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, LinkError):
        return None


def runtime():
    if getattr(sys, "frozen", False):
        folder = Path(sys._MEIPASS) / "bridge"
    else:
        folder = Path(__file__).resolve().parents[2] / "server/bridge"
    node = folder / "node.exe"
    if not node.is_file():
        node = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs/node.exe"
    return node, folder / "skland.mjs"


def bridge(payload):
    node, worker = runtime()
    if not node.is_file() or not worker.is_file():
        raise LinkError("未安装扫码组件，请检查便携包或构建服务端组件。")
    env = {
        k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    }
    try:
        proc = subprocess.run(
            [str(node), str(worker)],
            check=False,
            input=json.dumps(payload).encode(),
            cwd=worker.parent,
            env=env,
            timeout=50,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = json.loads(proc.stdout)
        if proc.returncode or not isinstance(result, dict):
            raise ValueError
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise LinkError("森空岛组件未能完成请求，请稍后重试。") from exc
    if result.get("error"):
        if result["error"] == "auth":
            raise AuthorizationExpired("授权已失效，请重新扫码。")
        raise LinkError(
            {"rate": "请求过于频繁，请稍后再试。"}.get(
                result["error"], "无法读取森空岛，请检查网络或稍后重试。"
            )
        )
    return result


def refresh_role(session, targets, now):
    # The token can expire before the 30-minute boundary. Only repeat a read,
    # and only once, using the official renewal endpoint on an auth error.
    renew = now - session["refreshed"] >= 1200
    request = {"action": "read", "session": session, "targets": targets, "renew": renew}
    try:
        return bridge(request)
    except AuthorizationExpired:
        if renew:
            raise
        return bridge({**request, "renew": True})


class Skland:
    def __init__(self):
        self.scans = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.get_state = None

    def status(self, a, data):
        link = read(data)["links"].get(scope(a))
        now = int(time.time())
        snapshot = (
            riic_field.overlay(data, a, scope(a), link["snapshot"], now, FRESH) if link else None
        )
        stamp = (snapshot.get("field_at") or snapshot.get("riic_ts")) if snapshot else None
        return {
            "account_id": a.id,
            "eligible": eligible(a),
            "uid_suffix": a.autopilot.expected_uid[-4:],
            "available": sys.platform == "win32" and all(f.is_file() for f in runtime()),
            "revision": scope(a),
            "linked": bool(link),
            "automatic": bool(link and link["automatic"]),
            "snapshot": snapshot,
            "fresh": bool(link and 0 <= now - link["snapshot"]["ts"] <= FRESH),
            "riic_fresh": bool(
                stamp and 0 <= now - stamp <= FRESH and not snapshot.get("field_invalid")
            ),
            "checked": link.get("checked") if link else None,
            "renewed": link.get("renewed") if link else None,
            "error": link.get("error") if link else None,
        }

    def action(self, accounts, data, action, ticket="", revision=""):
        if not accounts or not all(eligible(a) for a in accounts):
            raise LinkError("请先填写国服账号的完整 UID。")
        a = accounts[0]
        if revision != scope(a):
            raise LinkError("绑定已变化，请重新读取。")
        ids = [scope(x) for x in accounts]
        targets = [{"server": x.server.value, "uid": x.autopilot.expected_uid} for x in accounts]
        if len({(x["uid"], x["server"]) for x in targets}) != len(targets):
            raise LinkError("有重复的区服与 UID，请先核对设置。")
        with self.lock, exclusive_run([], data / "private"):
            if action == "timer" and self.stop.is_set():
                return {"state": "stopped"}
            if self.get_state:
                current, folder = self.get_state()
                active = {scope(row) for row in current.active_accounts()}
                if current.demo_mode or folder != data or not set(ids).issubset(active):
                    raise LinkError("账号或目录已变更，请重新选择。")
            now = int(time.time())
            db = read(data)
            links = db["links"]
            self.scans = {k: s for k, s in self.scans.items() if s["expires"] > now}
            if action == "start":
                if sys.platform != "win32":
                    raise LinkError("授权需要 Windows 数据保护功能。")
                scan = bridge({"action": "start"})
                if (
                    not scan.get("scanId")
                    or not isinstance(scan.get("scanUrl"), str)
                    or not 0 < len(scan["scanUrl"]) <= 1800
                ):
                    raise LinkError("未取得有效二维码。")
                self.scans = {
                    k: s for k, s in self.scans.items() if not set(s["ids"]).intersection(ids)
                }
                key = secrets.token_urlsafe(24)
                self.scans[key] = {
                    "ids": ids,
                    "root": str(data),
                    "scan": scan,
                    "expires": now + 150,
                    "last": 0,
                }
                return {"ticket": key, "url": scan["scanUrl"], "expires": now + 150}
            if action in ("poll", "cancel"):
                scan = self.scans.get(ticket)
                if not scan or scan["ids"] != ids or scan["root"] != str(data):
                    return {"state": "expired"}
                if action == "cancel":
                    del self.scans[ticket]
                    return {"state": "cancelled"}
                if now - scan["last"] < 2:
                    return {"state": "waiting"}
                scan["last"] = now
                record = bridge(
                    {
                        "action": "poll",
                        "scanId": scan["scan"]["scanId"],
                        "session": {"did": scan["scan"].get("did")},
                        "targets": targets,
                    }
                )
                state = record.get("state")
                if state in ("scanned", "waiting"):
                    return {"state": state}
                del self.scans[ticket]
                if state != "ready" or time.time() >= scan["expires"]:
                    return {"state": "expired"}
                group = secrets.token_hex(16)
            else:
                if len(ids) != 1 or ids[0] not in links:
                    raise LinkError("当前账号尚未关联。")
                link = links[ids[0]]
                group = link["session"]
                if action in ("pause", "enable", "unlink"):
                    if action == "unlink":
                        del links[ids[0]]
                        self.scans = {k: s for k, s in self.scans.items() if ids[0] not in s["ids"]}
                    else:
                        link["automatic"] = action == "enable"
                    write(data, db)
                    return {"state": "updated"}
                if action not in ("refresh", "timer"):
                    raise LinkError("未知请求。")
                if action == "timer" and (
                    not link["automatic"] or now - link["checked"] < INTERVAL
                ):
                    return {"state": "paused"}
                session = db["sessions"][group]
                try:
                    record = refresh_role(session, targets, now)
                except LinkError as exc:
                    link.update(checked=now, error=str(exc))
                    write(data, db)
                    raise
            try:
                raw = record["session"]
                session = {key: raw[key] for key in ("token", "cred", "userId", "did", "refreshed")}
                if not all(
                    isinstance(session[k], str) and session[k]
                    for k in ("token", "cred", "userId", "did")
                ) or not num(session["refreshed"]):
                    raise LinkError("授权结果不完整，请重新扫码。")
                snapshots = [
                    project(
                        x,
                        record["records"],
                        links.get(k, {}).get("snapshot", {}).get("ts", 0),
                        int(time.time()),
                    )
                    for k, x in zip(ids, accounts, strict=True)
                ]
            except (LinkError, ValueError, KeyError, TypeError, AttributeError) as exc:
                message = (
                    str(exc) if isinstance(exc, LinkError) else "角色数据不完整，请核对后重试。"
                )
                if action in ("refresh", "timer"):
                    links[ids[0]].update(checked=now, error=message)
                    write(data, db)
                raise LinkError(message) from exc
            db["sessions"][group] = session
            for k, snapshot in zip(ids, snapshots, strict=True):
                links[k] = {
                    "session": group,
                    "automatic": links.get(k, {}).get("automatic", False),
                    "snapshot": snapshot,
                    "checked": now,
                    "renewed": session["refreshed"],
                }
            write(data, db)
            return {"state": "ready", "count": len(ids)}

    def start(self, get_state):
        self.get_state = get_state

        def loop():
            while not self.stop.wait(60):
                try:
                    config, data = get_state()
                    if config.demo_mode or not vault(data).exists():
                        continue
                    links = read(data)["links"]
                    for acc in config.active_accounts():
                        entry = links.get(scope(acc))
                        if (
                            entry
                            and entry["automatic"]
                            and time.time() - entry["checked"] >= INTERVAL
                        ):
                            if self.stop.is_set() or get_state() != (config, data):
                                break
                            try:
                                self.action([acc], data, "timer", revision=scope(acc))
                            except (
                                LinkError,
                                ValueError,
                                TypeError,
                                OSError,
                                KeyError,
                                AttributeError,
                                SafetyViolationError,
                            ):
                                continue
                except (LinkError, ValueError, TypeError, OSError, KeyError, SafetyViolationError):
                    continue

        threading.Thread(target=loop, name="skland-read-only", daemon=True).start()
