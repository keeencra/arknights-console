"""One public CN drop matrix per client, with no account or device information."""

import json
from datetime import datetime, timedelta
from functools import lru_cache

from core.planners.monthly_card import BEIJING_TZ
from core.services import penguin_stats

SOURCE = "https://penguin-stats.io/"
MAX_AGE = timedelta(hours=24)
_MAX_SIZE = 8 * 1024 * 1024


def result(state="empty", message="尚未同步企鹅物流掉落统计。", *, checked_at=None,
           attempted_at=None, stage_count=0, detail=False, rows=()):
    status = {
        "state": state, "checked_at": checked_at, "attempted_at": attempted_at,
        "message": message, "stage_count": stage_count, "source": SOURCE,
    }
    if detail:
        # The validated matrix is shared between reads. Its fields are all scalars.
        status["rows"] = [r.copy() for r in rows]
    return status


def save(db, now, rows, message):
    """A failed attempt updates the retry clock without renewing the last good data."""
    stamp = now.astimezone(BEIJING_TZ).isoformat()
    payload = None
    if rows is not None:
        payload = json.dumps(penguin_stats.validate_rows(rows), ensure_ascii=False, separators=(",", ":"))
        if len(payload) > _MAX_SIZE:
            raise ValueError("企鹅物流统计表过大")
    db.execute("""CREATE TABLE IF NOT EXISTS growth_penguin(
        id INTEGER PRIMARY KEY CHECK(id=1), checked TEXT, attempted TEXT NOT NULL,
        payload TEXT, message TEXT NOT NULL)""")
    db.execute("""INSERT INTO growth_penguin VALUES(1,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET attempted=excluded.attempted, message=excluded.message,
        checked=COALESCE(excluded.checked,checked), payload=COALESCE(excluded.payload,payload)""",
               (stamp if payload is not None else None, stamp, payload, message[:400]))


@lru_cache(maxsize=1)
def _decode(payload):
    # Key by the actual data, not the timestamp. Reads after a database change
    # must revalidate even when the two checks happened in the same second.
    return penguin_stats.validate_rows(json.loads(payload))


def _instant(text):
    instant = datetime.fromisoformat(text)
    if instant.utcoffset() != timedelta(hours=8):
        raise ValueError("企鹅物流缓存时间无效")
    return instant


def read(db, now, *, detail=False):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_penguin'").fetchone():
        return result(detail=detail)
    row = db.execute("SELECT checked,attempted,payload,message FROM growth_penguin WHERE id=1").fetchone()
    if not row:
        return result(detail=detail)
    checked, attempted, payload, message = row
    try:
        last_attempt = _instant(attempted)
        if not isinstance(message, str):
            raise TypeError
        if len(message) > 400:
            raise ValueError
        if checked is None:
            return result("error", message, attempted_at=attempted, detail=detail)
        last_good = _instant(checked)
        if not last_good <= last_attempt <= now < last_good + MAX_AGE:
            return result("stale", "企鹅物流统计已过期或时间异常，暂不参与选关。",
                          checked_at=checked, attempted_at=attempted, detail=detail)
        if not isinstance(payload, str):
            raise TypeError
        if len(payload) > _MAX_SIZE:
            raise ValueError
        stamp = int(now.timestamp() * 1000)
        live = [r for r in _decode(payload)
                if r["start"] <= stamp and (r["end"] is None or stamp < r["end"])]
        count = len({r["stage_id"] for r in live})
        if not count:
            message = "暂无当前时段有效的企鹅物流掉落统计。"
        elif last_attempt != last_good:
            message = "本次同步失败，仍使用有效期内的上次企鹅物流统计。"
        return result("ready" if count else "none", message, checked_at=checked, attempted_at=attempted,
                      stage_count=count, detail=detail, rows=live)
    except (ValueError, TypeError, LookupError, OverflowError, RecursionError):
        return result("error", "企鹅物流缓存无法核实，暂不参与选关。", detail=detail)
