"""Only the last complete, recent public notice check can affect a claim."""

import json
import re
from datetime import date, datetime, timedelta

from core.planners.monthly_card import BEIJING_TZ

MAX_AGE = timedelta(hours=6)
MESSAGES = {
    "empty": "尚未同步官网活动公告，按常规周表判断。",
    "error": "本次未能核实官网公告，暂按常规周表判断。",
    "stale": "官网公告缓存已过期或时间异常，暂按常规周表判断。",
    "none": "近期官网公告中未识别到有效或即将生效的全开放时段，按常规周表判断。",
    "ready": "已核对官网活动公告，按北京时间判断开放范围和时段。",
}


def result(state, checked_at=None, windows=None):
    return {"state": state, "message": MESSAGES[state], "checked_at": checked_at, "windows": windows or []}


def _active_or_future(rows, local):
    if not isinstance(rows, list) or len(rows) > 48:
        raise ValueError
    valid = []
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != {"start", "end", "scope", "title", "published", "url"}
                or not all(isinstance(v, str) for v in row.values())
                or not re.fullmatch(r"https://ak\.hypergryph\.com/news/[0-9]{1,12}", row["url"])
                or not 0 < len(row["title"].strip()) <= 180
                or row["scope"] not in ("supplies", "chips", "both")):
            raise ValueError
        published = date.fromisoformat(row["published"])
        start, end = (datetime.strptime(row[key], "%Y-%m-%dT%H:%M") for key in ("start", "end"))
        if (start.isoformat(timespec="minutes") != row["start"] or end.isoformat(timespec="minutes") != row["end"]
                or published > local.date() or not -31 <= (start.date() - published).days <= 62
                or not timedelta(0) < end - start <= timedelta(days=31)):
            raise ValueError
        if local < end.replace(tzinfo=BEIJING_TZ):
            valid.append(row)
    return valid


def save(db, now, windows):
    if windows is not None:
        windows = _active_or_future(windows, now.astimezone(BEIJING_TZ))
    db.execute("""CREATE TABLE IF NOT EXISTS official_openings(
        id INTEGER PRIMARY KEY CHECK(id=1), checked_at TEXT NOT NULL, windows TEXT)""")
    db.execute("INSERT OR REPLACE INTO official_openings VALUES(1,?,?)",
               (now.isoformat(), json.dumps(windows) if windows is not None else None))


def read(db, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_openings'").fetchone():
        return result("empty")
    row = db.execute("SELECT checked_at, windows FROM official_openings WHERE id=1").fetchone()
    if not row:
        return result("empty")
    stamp, data = row
    try:
        if not timedelta(0) <= now - datetime.fromisoformat(stamp) < MAX_AGE:
            return result("stale", stamp)
        if data is None:
            return result("error", stamp)
        if len(data) > 128 * 1024:
            raise ValueError
        windows = _active_or_future(json.loads(data), now.astimezone(BEIJING_TZ))
    except (TypeError, ValueError, OverflowError, RecursionError):
        return result("error")
    return result("ready" if windows else "none", stamp, windows)
