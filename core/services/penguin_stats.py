"""CN yield estimates from Penguin Statistics (https://penguin-stats.io/), CC BY-NC 4.0.

Use only for ranking independently authorized normal drops. API interval semantics:
https://developer.penguin-stats.io/public-api/zh/api-v2-instruction/matrix-api
"""

import gzip
import json
import re
import time
import zlib
from collections import defaultdict
from datetime import datetime
from http.client import HTTPException
from io import BytesIO
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.automation.material_policy import RESOURCE_STAGES
from core.services.items import ITEMS

BASE = "https://penguin-stats.io/PenguinStats/api/v2/"
STAGES = BASE + "stages"
MATRIX = BASE + "result/matrix?server=CN"
MIN_SAMPLES = 100
MAX_BYTES = 4 * 1024 * 1024
MAX_GZIP = 1024 * 1024
_FIELDS = {"stage_id", "stage", "cost", "item_id", "name", "times", "quantity", "start", "end"}
_ACTIVITY = re.compile(r"(act[0-9]{1,5})side_([0-9]{2,3})(_rep)?")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url, deadline):
    if url not in (STAGES, MATRIX):
        raise ValueError("未知企鹅物流数据源")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    request = Request(url, headers={"User-Agent": "Arknights-Console/1.0", "Accept-Encoding": "gzip"})
    with build_opener(_NoRedirect()).open(request, timeout=min(8, remaining)) as response:
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        if response.status != 200 or response.geturl() != url or encoding not in ("identity", "gzip"):
            raise ValueError("企鹅物流响应异常")
        limit = MAX_GZIP if encoding == "gzip" else MAX_BYTES
        data = bytearray()
        while True:
            part = response.read1(min(65536, limit + 1 - len(data)))
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not part:
                break
            data.extend(part)
            if len(data) > limit:
                raise ValueError("企鹅物流响应过大")
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=BytesIO(data)) as source:
            data = source.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("企鹅物流解压后数据过大")
    return json.loads(data)


def _kind(sid, code):
    if not isinstance(sid, str) or not isinstance(code, str):
        return
    if code in RESOURCE_STAGES and RESOURCE_STAGES[code][0] == sid:
        return "DAILY"
    if (re.fullmatch(r"main_[0-9]{2}-[0-9]{2}", sid)
            and re.fullmatch(r"[0-9]{1,2}-[0-9]{1,3}", code)
            and int(sid[5:7]) == int(code.partition("-")[0])):
        return "MAIN"
    if (re.fullmatch(r"sub_[0-9]{2}-[0-9]{1,2}(?:-[0-9]{1,2})?", sid)
            and re.fullmatch(r"S[0-9]{1,2}-[0-9]{1,3}", code)
            and int(sid[4:6]) == int(code[1:].partition("-")[0])):
        return "SUB"
    activity = _ACTIVITY.fullmatch(sid)
    if (activity and re.fullmatch(r"[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,2}", code)
            and code.partition("-")[0] not in {"AP", "CE", "CA", "LS", "SK", "PR", "EX", "S", "TR", "ST"}
            and int(activity[2]) == int(code.partition("-")[2])):
        return "ACTIVITY"


def _item(code, item):
    if not isinstance(item, str) or item not in ITEMS:
        return
    name, group, _ = ITEMS[item]
    if code in RESOURCE_STAGES:
        return name if item in RESOURCE_STAGES[code][1] else None
    return name if group == "material" else None


def _stamp(value):
    # Unix milliseconds. Reject seconds and unbounded numeric fields in cached data.
    return type(value) is int and 1_546_300_800_000 <= value < 4_102_444_800_000


def _counts(times, quantity):
    # Sample counts for 1-7 already exceed the signed 32-bit range.
    return (type(times) is int and MIN_SAMPLES <= times <= 10**12
            and type(quantity) is int and 0 < quantity <= 10 * times)


def validate_rows(rows) -> list[dict]:
    """Validate the full cache before filtering expired rows at read time."""
    if not isinstance(rows, list) or len(rows) > 10_000:
        raise ValueError("企鹅物流统计表格式异常")
    identities, pairs = {}, set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != _FIELDS:
            raise ValueError("企鹅物流统计字段不完整")
        sid, code, cost = row["stage_id"], row["stage"], row["cost"]
        item, start, end = row["item_id"], row["start"], row["end"]
        kind = _kind(sid, code)
        if (not kind or type(cost) is not int or not 1 <= cost <= 99
                or not row["name"] or _item(code, item) != row["name"]
                or not _counts(row["times"], row["quantity"]) or not _stamp(start)
                or (end is None and kind == "ACTIVITY")
                or (end is not None and (not _stamp(end) or end <= start))):
            raise ValueError("企鹅物流关卡、物品、样本或时间范围无效")
        if (sid, item) in pairs or identities.setdefault(sid, (code, cost)) != (code, cost):
            raise ValueError("企鹅物流统计重复或关卡信息冲突")
        pairs.add((sid, item))
    return rows


def _bounds(stage):
    by_item = defaultdict(dict)
    for drop in stage.get("dropInfos") or ():
        item = drop.get("itemId")
        if not _item(stage["code"], item):
            continue
        kind = drop.get("dropType")
        bounds = drop.get("bounds") or {}
        low, high = bounds.get("lower", 0), bounds.get("upper", 10)
        if (kind in by_item[item] or type(low) is not int or type(high) is not int
                or not 0 <= low <= high <= 10):
            by_item[item]["invalid"] = None
        else:
            by_item[item][kind] = low, high
    # The matrix aggregates all copies of an item. An extra copy of a normal
    # drop counts towards yield, but an extra-only item cannot authorize a route.
    return {
        item: (drops["NORMAL_DROP"][0], sum(high for _, high in drops.values()))
        for item, drops in by_item.items()
        if "NORMAL_DROP" in drops and drops.keys() <= {"NORMAL_DROP", "EXTRA_DROP"}
    }


def _stages(rows, now):
    stages = {}
    for row in rows:
        sid, code, cost = row.get("stageId"), row.get("code"), row.get("apCost")
        kind = _kind(sid, code)
        cn = row.get("existence", {}).get("CN", {})
        first, last = cn.get("openTime"), cn.get("closeTime")
        if (not kind or cn.get("exist") is not True or type(cost) is not int or not 1 <= cost <= 99
                or row.get("stageType") not in (("SUB", "MAIN") if kind == "SUB" else (kind,))
                or row.get("difficulty") not in (None, "NORMAL")
                or (first is not None and (not _stamp(first) or first > now))
                or (last is not None and (not _stamp(last) or now >= last))):
            continue
        if kind == "ACTIVITY":
            match = _ACTIVITY.fullmatch(sid)
            prefix = match[1] + ("sre" if match[3] else "side")
            if (first is None or last is None
                    or not re.fullmatch(prefix + r"_zone[1-9][0-9]*", row.get("zoneId", ""))):
                continue
        if sid in stages:
            raise ValueError("企鹅物流关卡编号重复")
        stages[sid] = code, cost, first, last, _bounds(row)
    return stages


def _parse(stages, matrix, now):
    if (not isinstance(stages, list) or not isinstance(matrix, dict)
            or not isinstance(matrix.get("matrix"), list) or not stages or not matrix["matrix"]):
        raise ValueError("企鹅物流缺少关卡或掉落统计")
    allowed = _stages(stages, now)
    rows = []
    for row in matrix["matrix"]:
        sid, item = row.get("stageId"), row.get("itemId")
        if sid not in allowed:
            continue
        code, cost, first, last, drops = allowed[sid]
        start, end = row.get("start"), row.get("end")
        times, quantity = row.get("times"), row.get("quantity")
        if (item not in drops or not _counts(times, quantity) or not _stamp(start) or start > now
                or "end" not in row or (end is not None and (not _stamp(end) or now >= end))
                or (first is not None and start < first)
                or (last is not None and (end is None or end > last))):
            continue
        low, high = drops[item]
        if low * times <= quantity <= high * times:
            rows.append({
                "stage_id": sid, "stage": code, "cost": cost, "item_id": item,
                "name": _item(code, item), "times": times, "quantity": quantity,
                "start": start, "end": end,
            })
    return validate_rows(rows)


def fetch(now: datetime) -> list[dict]:
    """Fetch the public CN matrix and stage metadata without sending player data."""
    if now.utcoffset() is None:
        raise ValueError("企鹅物流查询需要明确时区")
    deadline = time.monotonic() + 18
    try:
        stages = _get(STAGES, deadline)
        matrix = _get(MATRIX, deadline)
        return _parse(stages, matrix, int(now.timestamp() * 1000))
    except (AttributeError, KeyError, TypeError, EOFError, zlib.error, HTTPException, RecursionError) as exc:
        raise ValueError("企鹅物流统计字段或传输异常") from exc
