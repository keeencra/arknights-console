"""A short-lived public schedule, separate from account-specific authorizations."""

import json
import re
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from core.automation import cert_policy
from core.config import GrowthEventStage
from core.planners.monthly_card import BEIJING_TZ

GOODS = (cert_policy.MATERIALS.keys() | cert_policy.RECORDS | cert_policy.BOOKS
         | {"龙门币", "芯片助剂", "模组数据块", "数据增补条", "数据增补仪"})
MAX_AGE = timedelta(hours=6)


class _Row(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _Offer(_Row):
    name: str = Field(min_length=1, max_length=40)
    price: int = Field(gt=0, le=50000)
    pack: int = Field(gt=0, lt=10000)
    stock: int = Field(gt=0, lt=10000)


class _Stage(GrowthEventStage):
    stage_id: str = Field(default="", pattern=r"^(?:act[0-9]+side_[0-9]{2,3}(?:_rep)?)?$")
    gain: int = Field(ge=0, le=9999)
    zone: str = Field(default="", max_length=60)
    start: str
    end: str
    drops: list[str] = Field(max_length=100)


class _Event(_Row):
    id: str = Field(pattern=r"^[0-9]{1,12}$")
    name: str
    rerun: bool
    start: str
    end: str
    shop_end: str
    shop: str
    currency: str
    wiki: str
    url: str
    stages: list[_Stage] = Field(max_length=50)
    offers: list[_Offer] = Field(max_length=200)


_EVENTS = TypeAdapter(list[_Event])


def _stamp(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() != timedelta(hours=8):
        raise ValueError("活动时间缺少北京时间偏移")
    return instant


def _validate(rows):
    events = _EVENTS.validate_python(rows, strict=True)
    if len(events) > 12 or len({e.id for e in events}) != len(events):
        raise ValueError("活动编号重复或过多")
    for e in events:
        start, end, stop = map(_stamp, (e.start, e.end, e.shop_end))
        if (not start < end <= stop <= start + timedelta(days=45)
                or e.url != f"https://ak.hypergryph.com/news/{e.id}"
                or any(not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9·“”、，！？_\-]{1,48}", field)
                       for field in (e.name, e.shop, e.currency, e.wiki))
                or len({s.stage for s in e.stages}) != len(e.stages)
                or len({r.name for r in e.offers}) != len(e.offers)
                or any(not start <= _stamp(s.start) < _stamp(s.end) <= end for s in e.stages)):
            raise ValueError("活动来源、商品或分区时段不可核对")
        e.offers = [r for r in e.offers if r.name in GOODS]
    return [e.model_dump() for e in events]


def save(db, now, events, message):
    stamp = now.astimezone(BEIJING_TZ).isoformat()
    db.execute("""CREATE TABLE IF NOT EXISTS growth_activities(
        id INTEGER PRIMARY KEY, checked TEXT, attempted TEXT, payload TEXT, message TEXT)""")
    # A failed attempt throttles retries without extending a successful check.
    payload = json.dumps(_validate(events), ensure_ascii=False) if events is not None else None
    db.execute("""INSERT INTO growth_activities VALUES(1,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET attempted=excluded.attempted, message=excluded.message,
        checked=COALESCE(excluded.checked,checked), payload=COALESCE(excluded.payload,payload)""",
               (stamp if payload else None, stamp, payload, message[:400]))


def result(state="empty", message="尚未获取限时活动，沿用常规关卡。", events=None, checked=None, attempted=None):
    return {"state": state, "message": message, "events": events or [],
            "checked_at": checked, "attempted_at": attempted}


def read(db, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_activities'").fetchone():
        return result()
    row = db.execute("SELECT checked, attempted, payload, message FROM growth_activities WHERE id=1").fetchone()
    if not row:
        return result()
    stamp, attempted, raw, message = row
    if not stamp:
        return result("error", message, attempted=attempted)
    try:
        if not timedelta() <= now - _stamp(stamp) < MAX_AGE:
            return result("stale", "活动数据过期或时间异常，已回到常规关卡。", checked=stamp, attempted=attempted)
        events = []
        for event in _validate(json.loads(raw)):
            start, end, stop = map(_stamp, (event["start"], event["end"], event["shop_end"]))
            if now < stop:
                events.append(dict(event, battle_open=start <= now < end, shop_open=start <= now < stop))
        events.sort(key=lambda e: (e["shop_end"], e["id"]))
        return result("ready" if events else "none", message, events, stamp, attempted)
    except (ValueError, TypeError, OverflowError):
        return result("error", "活动数据无法核验，已回到常规关卡。", attempted=attempted)
