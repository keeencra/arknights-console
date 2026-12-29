"""Join public SideStory dates, normal stages and finite shop offers by article ID."""

import os
import ssl
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote

from core.services import activity_shop_data, activity_stages, official_openings

_SOURCE_ERRORS = (OSError, HTTPException, ValueError, LookupError, TypeError, OverflowError, RecursionError)


def _windows_shop(url, deadline):
    """Use the Windows trust store (Schannel), with normal certificate and hostname checks."""
    remaining = min(8, int(deadline - time.monotonic()))
    if remaining < 1:
        raise TimeoutError
    binary = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    if not binary.is_absolute():
        raise ValueError("无法确定系统 HTTPS 客户端")
    # No curlrc, redirects, credentials or shell. Reject even a successful
    # transfer if the origin didn't return 200 or the body exceeds our bound.
    try:
        response = subprocess.run([
            str(binary), "--disable", "--proto", "=https", "--silent", "--fail",
            "--max-time", str(remaining), "--max-filesize", str(official_openings.MAX_BYTES),
            "--user-agent", "Arknights-Console/1.0", "--header", "Accept-Encoding: identity",
            "--write-out", "%{http_code}", "--url", url,
        ], capture_output=True, check=True, timeout=remaining + 1,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.SubprocessError as exc:
        raise OSError("Windows 无法核对商店资料") from exc
    body, code = response.stdout[:-3], response.stdout[-3:]
    if code != b"200" or len(body) > official_openings.MAX_BYTES:
        raise ValueError("商店返回异常")
    return body.decode("utf-8-sig")


def _offers(notice, deadline):
    # Use only the slug derived from verified title and edition. Never follow
    # outbound links in the official article or wiki markup.
    slug = quote(notice["wiki"], safe="")
    url = f"https://prts.wiki/index.php?title={slug}&action=raw"
    try:
        raw = official_openings._read_text(url, deadline)
    except URLError as exc:
        if os.name != "nt" or not isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise
        raw = _windows_shop(url, deadline)
    return activity_shop_data.parse_shop(raw, notice)


def fetch(now) -> tuple[list[dict], str]:
    """An empty schedule and a failed refresh have different cache semantics."""
    deadline = time.monotonic() + 25
    entries = official_openings._entries(now, deadline, days=50)
    notices = []
    incomplete = False
    for cid, (title, published) in entries.items():
        if "SideStory" not in title or "[活动预告]" not in title:
            continue
        url = official_openings.ARTICLE + cid
        try:
            body = official_openings._article_body(official_openings._get(url, deadline), title, published.date())
            notice = activity_shop_data.parse_notice(body, title, published.date(), cid)
        except _SOURCE_ERRORS:
            notice = None
        if not notice:
            incomplete = True
        elif now < datetime.fromisoformat(notice["shop_end"]):
            notices.append({**notice, "url": url})

    if not notices:
        if incomplete:
            raise ValueError("未能核实近期限时活动公告")
        return [], "近期官网公告中未发现仍可兑换或即将开放的支线活动。"

    # Stage data can be temporarily unavailable even when a shop is accepting
    # existing balances, and a missing wiki table does not invalidate drops.
    playable = [n for n in notices if now < datetime.fromisoformat(n["end"])]
    offers = {}
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(activity_stages.fetch, playable) if playable else None
        for notice in notices:
            try:
                offers[notice["id"]] = _offers(notice, deadline)
            except _SOURCE_ERRORS:
                incomplete = True
        try:
            stages = task.result() if task else {}
        except _SOURCE_ERRORS:
            stages = {}

    events = []
    for notice in notices:
        cid = notice["id"]
        items = offers.get(cid, [])
        routes = stages.get(cid, []) if notice in playable else []
        if not items or (notice in playable and not routes):
            incomplete = True
        if items or routes:
            events.append({**notice, "stages": routes, "offers": items})
    if not events:
        raise ValueError("活动关卡和商店均未核实")
    events.sort(key=lambda event: (event["start"], event["id"]))
    if incomplete:
        return events, "部分活动、关卡或商店尚未核实，仅使用已确认的数据。"
    if not playable:
        return events, "活动关卡已结束，仅保留仍在兑换期的商店。库存和价格以游戏内复核为准。"
    return events, "已核对官网公告、活动关卡和 PRTS 商店。实际库存和价格以游戏内复核为准。"
