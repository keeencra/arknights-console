"""Cross-check official CN SideStory notices against public game data."""

import gzip
import json
import re
import time
import unicodedata
import zlib
from collections import Counter
from datetime import datetime, timedelta
from http.client import HTTPException
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.planners.monthly_card import BEIJING_TZ
from core.services.items import MATERIAL_IDS

BASE = "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/"
_MIB = 1024 * 1024
LIMITS = {"activity": 30 * _MIB, "stage": 32 * _MIB, "zone": _MIB, "item": 4 * _MIB}
MAX_GZIP = 4 * _MIB
MATERIALS = {key: name for name, key in MATERIAL_IDS.items()}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(table, deadline):
    try:
        return _download(table, deadline)
    except HTTPError as exc:
        if exc.code not in (502, 503, 504):
            raise
        exc.close()
    except URLError as exc:
        if not isinstance(exc.reason, TimeoutError):
            raise
    except TimeoutError:
        if deadline <= time.monotonic():
            raise
    # One bounded retry for a transient gateway failure, on the same fixed
    # origin and within the original deadline for the entire set of tables.
    if deadline - time.monotonic() < 1:
        raise TimeoutError
    time.sleep(0.5)
    return _download(table, deadline, retry=True)


def _download(table, deadline, *, retry=False):
    if table not in LIMITS:
        raise ValueError("未知活动数据表")
    base = BASE.replace("/master/", "/refs/heads/master/") if retry else BASE
    url = base + table + "_table.json"
    request = Request(url, headers={"User-Agent": "Arknights-Console/1.0", "Accept-Encoding": "gzip"})
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    with build_opener(_NoRedirect()).open(request, timeout=min(8, remaining)) as response:
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        if response.status != 200 or response.geturl() != url or encoding not in ("identity", "gzip"):
            raise ValueError("活动数据源响应异常")
        limit = MAX_GZIP if encoding == "gzip" else LIMITS[table]
        data = bytearray()
        while True:
            part = response.read1(min(65536, limit + 1 - len(data)))
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not part:
                break
            data.extend(part)
            if len(data) > limit:
                raise ValueError("活动数据表过大")
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=BytesIO(data)) as source:
            data = source.read(LIMITS[table] + 1)
            if len(data) > LIMITS[table]:
                raise ValueError("活动数据表解压后过大")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise TypeError("活动数据表格式异常")
    return result


def _name(value):
    return unicodedata.normalize("NFKC", value).strip() if isinstance(value, str) else ""


def _match(notice, activities):
    rerun = notice.get("rerun")
    name = _name(notice.get("name"))
    if type(rerun) is not bool or not name:
        return
    try:
        start, end, shop = (datetime.fromisoformat(notice[k]) for k in ("start", "end", "shop_end"))
    except (KeyError, ValueError, TypeError):
        return
    if any(
        d.utcoffset() != timedelta(hours=8) or d.second or d.microsecond for d in (start, end, shop)
    ) or not start < end <= shop:
        return
    # Some update-day manifests begin at maintenance (07:00). Never open before
    # the announced release, even if all three tables show the earlier time.
    starts = {int(start.timestamp())}
    if start.hour in (12, 16) and start.minute == 0:
        starts.add(int(start.replace(hour=7).timestamp()))
    expected_name = name + ("·复刻" if rerun else "")
    matches = [
        aid for aid, row in activities.items()
        if re.fullmatch(r"act[0-9]+" + ("sre" if rerun else "side"), aid)
        and row.get("id") == aid and row.get("hasStage") is True
        and row.get("isReplicate") is rerun and _name(row.get("name")) == expected_name
        and type(row.get("startTime")) is int and row["startTime"] in starts
        and row.get("endTime") == end.timestamp() - 1
        and row.get("rewardEndTime") == shop.timestamp() - 1
    ]
    if len(matches) == 1:
        return matches[0], int(start.timestamp())


def _token(notice, aid, activity, items):
    row = activity["basicInfo"][aid]
    tokens = activity["activityItems"].get(aid)
    if (not _name(notice.get("shop")) or row.get("templateShopId") != "shop_" + aid
            or not isinstance(tokens, list) or len(tokens) != 1):
        return
    token = tokens[0]
    item = items.get(token, {})
    details = activity.get("activity", {}).get(row.get("type"), {}).get(aid, {})
    price = details.get("constData") or {}
    currency = _name(notice.get("currency"))
    if (currency and item.get("itemId") == token and item.get("itemType") == "ACTIVITY_ITEM"
            and _name(item.get("name")) == currency
            and details.get("tokenItemId", token) == token
            and price.get("priceItemId", token) == token):
        return token


def _window(info, outer):
    """Table end timestamps include the last second, unlike the planner."""
    if not isinstance(info, dict) or not outer:
        return
    start, end = info.get("startTs"), info.get("endTs")
    if type(start) is int and type(end) is int and outer[0] <= start < end + 1 <= outer[1]:
        return start, end + 1


def _stage(row, token, window, start):
    code, cost = row.get("code"), row.get("apCost")
    if (not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,2}", code)
            or code.partition("-")[0] in {"AP", "CE", "CA", "LS", "SK", "PR", "EX", "S", "TR", "ST"}
            or type(cost) is not int or not 1 <= cost <= 99
            or row.get("stageType") != "ACTIVITY" or row.get("difficulty") != "NORMAL"
            or row.get("performanceStageFlag") != "NORMAL_STAGE" or row.get("diffGroup") != "NONE"
            or row.get("isStoryOnly") is not False or row.get("canBattleReplay") is not True
            or row.get("isPredefined") is not False or row.get("isHardPredefined") is not False
            or row.get("etItemId") is not None or not window or window[1] <= start):
        return
    drops = []
    gain = 0
    for reward in (row.get("stageDropInfo") or {}).get("displayDetailRewards") or ():
        if reward.get("dropType") != "NORMAL":
            continue
        item = reward.get("id")
        if reward.get("type") == "MATERIAL" and item in MATERIALS:
            drops.append(MATERIALS[item])
        if (token and reward.get("type") == "ACTIVITY_ITEM" and item == token
                and reward.get("occPercent") == "ALWAYS"):
            # This table has no quantities. Estimate for ranking only.
            gain = cost
    if drops or gain:
        return {
            "stage": code, "cost": cost, "gain": gain, "drops": list(dict.fromkeys(drops)),
            "start": datetime.fromtimestamp(max(start, window[0]), BEIJING_TZ).isoformat(),
            "end": datetime.fromtimestamp(window[1], BEIJING_TZ).isoformat(),
        }


def fetch(notices: list[dict]) -> dict[str, list[dict]]:
    """Read each table at most once, without passing announcement content into URLs."""
    if not notices:
        return {}
    try:
        return _collect(notices, time.monotonic() + 30)
    except (AttributeError, KeyError, TypeError, EOFError, zlib.error, HTTPException, RecursionError) as exc:
        raise ValueError("活动数据表字段或传输异常") from exc


def _collect(notices, deadline):
    activity = _get("activity", deadline)
    ids = Counter(row.get("id") for row in notices)
    matches = {}
    for row in notices:
        cid = row.get("id")
        if (isinstance(cid, str) and re.fullmatch(r"[0-9]{1,12}", cid) and ids[cid] == 1
                and (match := _match(row, activity["basicInfo"]))):
            matches[cid] = (row, *match)
    if not matches:
        return {}
    if len({aid for _, aid, _ in matches.values()}) != len(matches):
        raise ValueError("同一活动匹配到多篇公告，无法核实关卡归属")
    zones = _get("zone", deadline)
    try:
        items = _get("item", deadline)["items"]
    except (OSError, HTTPException, ValueError, LookupError):
        # Material IDs are local. A failed currency lookup disables only
        # coin farming, never infers a token from its position in the table.
        items = {}
    selected = {}
    for cid, (row, aid, start) in matches.items():
        token = _token(row, aid, activity, items)
        event = activity["basicInfo"][aid]
        outer = event["startTime"], event["endTime"] + 1
        for zid, owner in activity["zoneToActivity"].items():
            if owner != aid or not re.fullmatch(aid + r"_zone[1-9][0-9]*", zid):
                continue
            zone = zones["zones"].get(zid, {})
            window = _window(zones["zoneValidInfo"].get(zid), outer)
            if window and zone.get("zoneID") == zid and zone.get("type") == "ACTIVITY":
                label = zone.get("zoneNameSecond") or ""
                if not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9·“”、，！？_\-]{0,48}", label):
                    continue
                selected[zid] = cid, aid.replace("sre", "side"), token, window, start, label
    del activity, items, zones
    if not selected:
        return {}
    stages = _get("stage", deadline)
    result = {}
    for sid, row in stages["stages"].items():
        parent = selected.get(row.get("zoneId"))
        if not parent:
            continue
        cid, base, token, zone, start, label = parent
        if sid != row.get("stageId") or not re.fullmatch(base + r"_[0-9]{2,3}", sid):
            continue
        window = _window(stages["stageValidInfo"].get(sid), zone)
        if stage := _stage(row, token, window, start):
            stage["zone"] = label
            stage["stage_id"] = sid + ("_rep" if "sre_" in row["zoneId"] else "")
            result.setdefault(cid, []).append(stage)
    for rows in result.values():
        if len({row["stage"] for row in rows}) != len(rows):
            raise ValueError("活动关卡编号冲突")
    return result
