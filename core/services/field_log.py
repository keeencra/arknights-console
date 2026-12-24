"""Bounded, read-only observations from the account's MAA GUI log."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.adapters.maa import TIME_PREFIX, _read_tail
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services.periods import callback, log_header

CLUES = {
    "InfrastClueQuickInsert": "快速放入",
    "InfrastClueQuickSendDuplicates": "传递重复线索",
    "GetSelfClue": "收取自产线索",
    "GetClue": "收取线索",
    "UnlockClues": "开启交流",
    "EndOfClueExchange": "结束交流",
}
ROOMS = {
    "Control": "控制中枢",
    "Mfg": "制造站",
    "Trade": "贸易站",
    "Power": "发电站",
    "Office": "办公室",
    "Reception": "会客室",
    "Dorm": "宿舍",
    "Training": "训练室",
}


GOODS = re.compile(
    r"Proceed \[\{ text: ([\w·-]{2,20}), rect: \[ (\d{1,4}), (\d{1,4}), \d+, \d+ \], score: (0\.\d+|1(?:\.0+)?) \}"
)
DISCOUNT = re.compile(r"text: -(\d{1,2})%, rect: [^]]+\], score: (0\.\d+|1(?:\.0+)?)\b")


def _core_today(maa_dir: str, now: datetime) -> dict[str, Any] | None:
    try:
        tail = _read_tail(Path(maa_dir) / "debug" / "asst.log")
    except OSError:
        return None
    today = game_date(now)
    result: dict[str, Any] = {
        "at": None,
        "visits": 0,
        "limit": False,
        "vacancies": {},
        "clues": {},
        "balance": None,
        "purchases": [],
        "rooms": [],
    }
    rooms = {}
    shopping = False
    shelf = {}
    selected = confirmed = None
    modal = False
    previous = pending = last_clue = None
    for line in tail.splitlines():
        if len(line) > 8192:
            continue
        at, msg = log_header(line)
        if not at or at > now or game_date(at) != today:
            continue
        if match := re.fullmatch(r"(has|no) InfrastClueVacancy (?:No)?([1-7])", msg):
            if match[2] == "1" or not last_clue or at - last_clue > timedelta(seconds=15):
                result["vacancies"] = {}
            result["vacancies"][match[2]] = match[1] == "has"
            last_clue = at
        elif msg.startswith("CreditShopping:"):
            shopping = True
            modal = False
            shelf.clear()
            selected = confirmed = None
            previous = pending = result["balance"] = None
        elif shopping and (match := re.fullmatch(r"credit: (\d{1,5})", msg)):
            balance = int(match[1])
            if pending is not None and previous is not None and previous > balance:
                pending["cost"] = previous - balance
            result["balance"] = previous = balance
            pending = None
        elif shopping and not modal and (match := GOODS.search(msg)):
            x, y = int(match[2]), int(match[3])
            if x >= 1280 or not (135 <= y <= 171 or 388 <= y <= 425) or float(match[4]) < 0.85:
                continue
            slot = x // 256 + (5 if y > 200 else 0)
            discount = DISCOUNT.search(msg)
            cut = int(discount[1]) if discount and float(discount[2]) >= 0.80 else None
            if slot in shelf and shelf[slot] != (match[1], cut):
                shelf[slot] = None
            else:
                shelf[slot] = (match[1], cut)
            continue
        elif (
            shopping
            and not modal
            and (match := re.search(r"Click with scaled coordinates \((\d{1,4}), (\d{1,4})\)", msg))
        ):
            x, y = int(match[1]), int(match[2])
            if (
                x < 1280
                and (137 <= y <= 380 or 395 <= y < 640)
                and not (820 <= x <= 900 and 545 <= y <= 625)
            ):
                slot = x // 256 + (5 if y > 390 else 0)
                selected = (slot, at) if selected is None and shelf.get(slot) else None
                confirmed = None
            continue
        elif shopping and (event := callback(msg, "SubTaskStart")):
            if (
                event.get("taskchain") == "Mall"
                and event["details"].get("task") == "CreditShop-BuyIt"
            ):
                modal = True
            continue
        elif "TaskChainCompleted " in msg or "TaskChainError " in msg:
            shopping = False
            pending = previous = None
            continue
        elif event := callback(msg, "SubTaskCompleted"):
            task = event["details"].get("task")
            if not isinstance(task, str):
                continue
            if event.get("taskchain") == "Infrast" and task in CLUES:
                clues = result["clues"]
                clues[CLUES[task]] = clues.get(CLUES[task], 0) + 1
            elif event.get("taskchain") == "Mall" and task == "VisitNext":
                result["visits"] += 1
            elif event.get("taskchain") == "Mall" and task == "VisitLimited":
                result["limit"] = True
            elif shopping and event.get("taskchain") == "Mall" and task == "CreditShop-BuyIt":
                confirmed = at
            elif shopping and event.get("taskchain") == "Mall" and task == "CreditShop-Bought":
                if pending:
                    previous = None
                pending = {"at": at.isoformat(), "cost": None}
                if (
                    selected
                    and confirmed
                    and selected[1] <= confirmed <= at <= selected[1] + timedelta(seconds=15)
                    and (good := shelf.pop(selected[0], None))
                ):
                    pending["name"], pending["discount"] = good
                selected = confirmed = None
                modal = False
                result["purchases"].append(pending)
                result["balance"] = None
            else:
                continue
        elif event := callback(msg, "SubTaskExtraInfo"):
            if event.get("taskchain") != "Infrast" or event.get("what") not in (
                "ProductOfFacility",
                "CustomInfrastRoomOperators",
            ):
                continue
            info = event["details"]
            facility, index = info.get("facility"), info.get("index")
            if not isinstance(facility, str) or facility not in ROOMS or type(index) is not int:
                continue
            key = f"{ROOMS[facility]} {index}"
            room = rooms.setdefault(key, {"name": key, "operators": [], "product": ""})
            if isinstance(info.get("names"), list):
                room["operators"] = [n[:24] for n in info["names"][:5] if isinstance(n, str)]
            if isinstance(info.get("product"), str):
                room["product"] = info["product"][:24]
        else:
            continue
        result["at"] = at.isoformat()
    result["rooms"] = list(rooms.values())
    return result if result["at"] else None


DAILY = {
    "领取邮件": "邮件",
    "邮件": "邮件",
    "自动公招": "公开招募",
    "访问好友": "好友访问",
    "信用收支": "信用商店",
    "基建换班": "基建换班",
    "领取奖励": "日常奖励",
    "自动肉鸽": "集成战略",
    "生息演算": "生息演算",
    "保全派驻": "保全派驻",
    "剿灭": "剿灭",
}
STATES = {"开始任务": "已开始", "完成任务": "已完成", "任务出错": "出错", "停止任务": "已停止"}
START = re.compile(r"开始行动\s+(\d{1,4})(?:~(\d{1,4}))?\s*次[,，]\s*-(\d{1,3})理智")
DROP = re.compile(r"([^:：]{1,40})\s*[:：]\s*\d+\s*\(\+(\d{1,6})\)")


def _blocks(text: str, now: datetime):
    """Do not pair a partial or out-of-window block with a later settlement."""
    start = datetime.fromisoformat(game_date(now)).replace(hour=4, tzinfo=BEIJING_TZ) - timedelta(
        days=6
    )
    for part in re.split(r"(?m)^(?=\[)", text):
        header, _, rest = part.partition("\n")
        stamp = TIME_PREFIX.match(header)
        if not stamp:
            continue
        try:
            # MAA records local wall-clock time.
            at = datetime.fromisoformat(stamp[1]).astimezone()
        except (ValueError, OSError, OverflowError):
            continue
        if start <= at <= now:
            msg = header[stamp.end() :].rsplit("> ", 1)[-1].strip()
            yield at, msg, [line.strip() for line in rest.splitlines()[:64] if line.strip()]


def _drops(lines: list[str], runs: int) -> dict[str, int] | None:
    quantities: dict[str, int] = {}
    count = None
    for line in lines:
        if line.startswith("当前次数"):
            observed = re.fullmatch(r"当前次数\s*[:：]\s*(\d{1,3})", line)
            if not observed or count is not None:
                return None
            count = int(observed[1])
        elif "(+" in line:
            match = DROP.fullmatch(line)
            if not match or match[1].strip() in quantities:
                return None
            quantities[match[1].strip()] = int(match[2])
    return quantities if (count if count is not None else 1) == runs else None


def field_log(maa_dir: str | None, now: datetime) -> dict[str, Any]:
    result: dict[str, Any] = {
        "daily": [],
        "battles": [],
        "unmatched": 0,
        "updated_at": None,
        "recruit": [],
    }
    if not maa_dir:
        return result
    result["core"] = _core_today(maa_dir, now)
    path = Path(maa_dir) / "debug" / "gui.log"
    try:
        result["updated_at"] = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
        text = _read_tail(path)
    except OSError:
        return result
    pending = None
    daily = {}
    for at, msg, lines in _blocks(text, now):
        if pending and msg.startswith(
            ("开始任务", "完成任务", "任务出错", "停止任务", "开始行动", "任务已")
        ):
            result["unmatched"] += 1
            pending = None
        task = re.search(r"(开始任务|完成任务|任务出错|停止任务)[:：]\s*([^\s#(（]+)", msg)
        if task and task[2] in DAILY:
            label = DAILY[task[2]]
            daily[label] = {
                "name": label,
                "status": STATES[task[1]],
                "at": at.isoformat(),
                "today": game_date(at) == game_date(now),
            }
        if msg.startswith("公招识别结果"):
            tags = [s for s in lines if re.fullmatch(r"[\u4e00-\u9fff]{2,10}", s)]
            if 1 <= len(tags) <= 5:
                result["recruit"].append({"at": at.isoformat(), "tags": tags})
        if match := START.fullmatch(msg):
            runs = int(match[2] or match[1]) - int(match[1]) + 1
            cost = int(match[3])
            if 1 <= runs <= 99 and cost > 0:
                pending = (at, runs, cost)
            else:
                result["unmatched"] += 1
        if stage := re.fullmatch(r"(\S{1,40})\s+掉落统计\s*[:：]", msg):
            batch, pending = pending, None
            if not batch or not timedelta() <= at - batch[0] <= timedelta(minutes=30):
                result["unmatched"] += 1
                continue
            items = _drops(lines, batch[1])
            if not items:
                result["unmatched"] += 1
                continue
            result["battles"].append(
                {
                    "at": at.isoformat(),
                    "stage": stage[1],
                    "runs": batch[1],
                    "sanity": batch[2],
                    "drops": items,
                }
            )
    result["unmatched"] += int(pending is not None)
    result["daily"] = list(daily.values())
    result["recruit"] = result["recruit"][-8:][::-1]
    result["battles"].reverse()
    return result
