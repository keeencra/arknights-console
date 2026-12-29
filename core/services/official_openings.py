"""Read the public CN activity list and its server-rendered articles only."""

import json
import re
import time
import unicodedata
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.automation.opening_notice import parse_windows
from core.planners.monthly_card import BEIJING_TZ

BASE = "https://ak.hypergryph.com"
INDEX = BASE + "/api/news?category=ACTIVITY&page="
ARTICLE = BASE + "/news/"
CID = re.compile(r"[0-9]{1,12}")
MAX_PAGES = 4
MAX_BYTES = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url, deadline):
    # Never follow a link taken from article markup, a redirect or a user's configuration.
    if not (url in {INDEX + str(i) for i in range(1, MAX_PAGES + 1)}
            or url.startswith(ARTICLE) and CID.fullmatch(url[len(ARTICLE):])):
        raise ValueError("公告来源无效")
    return _read_text(url, deadline)


def _read_text(url, deadline):
    """Bounded UTF-8 text. Callers construct each URL from a fixed public origin."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    request = Request(url, headers={"User-Agent": "Arknights-Console/1.0", "Accept-Encoding": "identity"})
    with build_opener(_NoRedirect()).open(request, timeout=min(5, remaining)) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("官网请求异常")
        buf = bytearray()
        while len(buf) <= MAX_BYTES:
            if time.monotonic() >= deadline:
                raise TimeoutError
            chunk = response.read1(65536)
            if not chunk:
                return buf.decode("utf-8-sig")
            buf.extend(chunk)
    raise ValueError("公告内容过大")


def _normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


class _Article(HTMLParser):
    """Ignore repeated hydration data, image attributes and navigation outside the body."""

    def __init__(self):
        super().__init__()
        self.title = ""
        self.dates = set()
        self.body = []
        self.hidden = 0
        self.in_title = False
        self.in_paragraph = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden += 1
        elif not self.hidden:
            if tag == "title":
                self.in_title = True
            if tag in ("p", "h1", "h2", "h3", "h4"):
                self.in_paragraph = True
                self.body.append("\n")
            if tag == "br":
                self.body.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden:
            if tag == "title":
                self.in_title = False
            if tag in ("p", "h1", "h2", "h3", "h4"):
                self.in_paragraph = False

    def handle_data(self, data):
        if self.hidden:
            return
        if self.in_title:
            self.title += data
        elif self.in_paragraph:
            self.body.append(data)
        elif re.fullmatch(r"\d{4}\s*//\s*\d{2}\s*/\s*\d{2}", data.strip()):
            self.dates.add(re.sub(r"\D", "", data))


def _article_body(html, title, published):
    article = _Article()
    article.feed(html)
    article.close()
    text = "".join(article.body).strip()
    if (not text or article.dates != {published.strftime("%Y%m%d")}
            or _normalize(article.title) != _normalize(title + " - 明日方舟")):
        raise ValueError("官网正文、标题或日期未核实")
    return text


def article_windows(html, title, published):
    return parse_windows(_article_body(html, title, published), published)


def _revised(title, text):
    # A later retraction or reschedule must not be unioned with an older
    # announcement that remains in the list. Confine the signal to one line.
    scopes = set()
    for line in (title, *text.splitlines()):
        if (re.search("全天开放|全开放|全开|所有关卡", line)
                and re.search("取消|暂停|延期|提前结束|时间调整|调整时间|时间变更|更正", line)):
            if "资源收集" in line or "芯片搜索" in line:
                scopes.add("chips")
            if "资源收集" in line or "物资筹备" in line:
                scopes.add("supplies")
    return scopes


def _entries(now, deadline, *, days):
    """Read the recent CN activity index, preserving leading zeroes in article IDs."""
    local = now.astimezone(BEIJING_TZ)
    oldest = local.date() - timedelta(days=days)
    entries = {}
    for page in range(1, MAX_PAGES + 1):
        response = json.loads(_get(INDEX + str(page), deadline))
        data = response["data"]
        rows = data["list"]
        if (type(response["code"]) is not int or response["code"] != 0 or type(data["end"]) is not bool
                or not isinstance(rows, list) or not 1 <= len(rows) <= 24):
            raise ValueError("官网活动列表异常")
        last = None
        for row in rows:
            cid, stamp, title = row["cid"], row["displayTime"], row["title"]
            if (row["tab"] != "1" or not isinstance(cid, str) or not CID.fullmatch(cid)
                    or type(stamp) is not int or not isinstance(title, str) or not 0 < len(title.strip()) <= 180):
                raise ValueError("官网活动条目异常")
            published = datetime.fromtimestamp(stamp, BEIJING_TZ)
            if not row.get("sticky"):
                last = published.date()
            if published > local or published.date() < oldest:
                continue
            entry = (title, published)
            if cid in entries and entries[cid] != entry:
                raise ValueError("官网活动编号冲突")
            entries[cid] = entry
        if data["end"] or last is not None and last < oldest:
            break
    else:
        raise ValueError("未能核实完整的近期活动列表")
    if len(entries) > 24:
        raise ValueError("官网活动条目过多")
    return entries


def fetch(now):
    """A failed/partial fetch never contributes a window to the running plan."""
    deadline = time.monotonic() + 25
    local = now.astimezone(BEIJING_TZ)
    # The parser permits a start up to 62 days after publication and at
    # most 31 days of activity. An earlier post cannot still apply.
    entries = _entries(now, deadline, days=93)

    found = {}
    superseded = set()
    for cid, (title, stamp) in sorted(entries.items(), key=lambda item: item[1][1], reverse=True):
        published = stamp.date()
        url = ARTICLE + cid
        text = _article_body(_get(url, deadline), title, published)
        changes = _revised(title, text)
        if changes and "调整后" not in text:
            superseded.update(changes)
        for window in parse_windows(text, published):
            if datetime.fromisoformat(window["end"]).replace(tzinfo=BEIJING_TZ) <= local:
                continue
            if window["scope"] in superseded or len(superseded) == 2:
                continue
            if window["scope"] == "both" and superseded:
                window["scope"] = "chips" if "supplies" in superseded else "supplies"
            key = window["start"], window["end"], window["scope"]
            found.setdefault(key, dict(window, title=title, published=published.isoformat(), url=url))
        superseded.update(changes)
        if len(superseded) == 2:
            break
    return [found[key] for key in sorted(found)]
