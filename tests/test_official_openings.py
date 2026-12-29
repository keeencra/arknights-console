"""Synthetic CN notices and fake HTTP streams only. Every test blocks network access."""

import json
from datetime import date, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.services import official_openings as news

NOW = datetime.fromisoformat("2026-09-29T16:00:00+00:00")  # Beijing Sep 30, 00:00
PUBLISHED = datetime.fromisoformat("2026-09-25T00:15:00+08:00")
TITLE = "[活动预告] 秋季演习"
DATES = "活动时间：09月29日 16:00 - 10月20日 03:59"
OPEN = f"""
    <h3>二、“资源收集”关卡限时全天开放</h3>
    <p>{DATES}<br>活动说明：活动期间内<b>资源收集</b>所有关卡将进行全天开放。</p>
"""
WINDOW = {"scope": "both", "start": "2026-09-29T16:00", "end": "2026-10-20T04:00"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(news, "build_opener", forbidden)


def article(body=OPEN, title=TITLE, stamp="2026 // 09 / 25"):
    return f"""<html><head><title>{title} - 明日方舟</title></head>
        <body><div>{stamp}</div><article>{body}</article></body></html>"""


def entry(cid="0042", published=PUBLISHED, **changes):
    return {
        "cid": cid, "displayTime": int(published.timestamp()), "tab": "1",
        "title": TITLE, "sticky": False,
    } | changes


def index(*entries, end=True, code=0):
    return json.dumps({"code": code, "data": {"list": entries, "end": end}})


def stub(monkeypatch, pages):
    calls = []

    def get(url, deadline):
        calls.append((url, deadline))
        assert url in pages, f"unexpected request to {url}"
        result = pages[url]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(news, "_get", get)
    return calls


def test_list_pagination_preserves_cid_and_ignores_untrusted_links(monkeypatch):
    old = PUBLISHED - timedelta(days=100)
    pages = {
        news.INDEX + "1": index(
            entry("3", old, sticky=True), entry("0042", url="https://example.invalid/notices/42"),
            end=False,
        ),
        news.INDEX + "2": index(
            entry("42", PUBLISHED - timedelta(days=1)), entry("1", old), end=False,
        ),
        news.ARTICLE + "0042": article(OPEN + '<a href="https://example.invalid/news/1">更多</a>'),
        news.ARTICLE + "42": article("<p>活动签到开放。</p>", stamp="2026//09/24"),
    }
    calls = stub(monkeypatch, pages)
    assert news.fetch(NOW) == [
        WINDOW | {"title": TITLE, "published": "2026-09-25", "url": news.ARTICLE + "0042"},
    ]
    assert [url for url, _ in calls] == list(pages)
    assert len({deadline for _, deadline in calls}) == 1


def test_newer_cancellation_supersedes_old_opening_even_if_pinned(monkeypatch):
    cancellation = "资源收集全开放活动提前结束"
    stub(monkeypatch, {
        news.INDEX + "1": index(entry("20", sticky=True), entry("21", NOW, title=cancellation)),
        news.ARTICLE + "21": article("<p>本次开放即刻结束。</p>", cancellation, "2026 // 09 / 30"),
        news.ARTICLE + "20": article(OPEN),
    })
    assert news.fetch(NOW) == []


def test_chips_only_cancellation_does_not_close_supplies(monkeypatch):
    cancellation = "芯片搜索全开活动取消"
    stub(monkeypatch, {
        news.INDEX + "1": index(entry("20"), entry("21", NOW, title=cancellation)),
        news.ARTICLE + "21": article("<p>原计划有变。</p>", cancellation, "2026 // 09 / 30"),
        news.ARTICLE + "20": article(OPEN),
    })
    assert [w["scope"] for w in news.fetch(NOW)] == ["supplies"]


def test_only_current_and_future_intervals_survive_and_duplicates_collapse(monkeypatch):
    intervals = """
        <p>一、物资筹备全关卡开放</p>
        <p>开放时间：10月21日 04:00 至 10月28日 04:00</p>
        <p>二、芯片搜索全关卡开放</p>
        <p>开放时间：09月26日 16:00 至 09月29日 23:59</p>
    """
    calls = stub(monkeypatch, {
        news.INDEX + "1": index(
            entry("20", NOW + timedelta(minutes=1)), entry("21"), entry("22"),
        ),
        news.ARTICLE + "21": article(intervals + OPEN),
        news.ARTICLE + "22": article(OPEN),
    })
    result = news.fetch(NOW)
    assert [(w["scope"], w["start"], w["end"]) for w in result] == [
        ("both", "2026-09-29T16:00", "2026-10-20T04:00"),
        ("supplies", "2026-10-21T04:00", "2026-10-28T04:00"),
    ]
    assert all(url != news.ARTICLE + "20" for url, _ in calls)


@pytest.mark.parametrize("html", [
    article(title="其他预告"), article(stamp="2026 // 09 / 24"),
    article(stamp=""), article(body=""), article(body="<script>空</script>"),
    article(body=OPEN + "<div>2026 // 09 / 24</div>"),
])
def test_article_needs_an_exact_title_single_publication_date_and_body(html):
    with pytest.raises(ValueError):
        news.article_windows(html, TITLE, PUBLISHED.date())


def test_article_uses_only_visible_paragraphs_and_normalizes_title():
    noise = "".join(
        f"<{tag}>{OPEN}</{tag}>" for tag in ("script", "style", "template", "noscript")
    )
    unrelated = f"""
        <img alt="资源收集所有关卡全天开放 {DATES}" src="https://example.invalid/ad.png">
        <div>一、资源收集所有关卡全天开放</div><div>{DATES}</div>
        <p>二、物资筹备部分关卡限时开放</p><p>{DATES}</p>
        <p>三、活动商店全部开放</p><p>{DATES}</p>
    """
    assert news.article_windows(article(noise + unrelated), TITLE, PUBLISHED.date()) == []
    clean = article(noise + OPEN, title="［活动预告］秋季 演习")
    assert news.article_windows(clean, TITLE, date(2026, 9, 25)) == [WINDOW]


@pytest.mark.parametrize("raw", [
    "{", index(entry(), code=True), index(entry(), code=500), index(entry(), end=1),
    index(), index(*([entry()] * 25)), index(entry(tab="2")), index(entry(displayTime=True)),
    index(entry(cid=42)), index(entry(cid="../42")), index(entry(cid="４２")),
    index(entry(cid="9" * 13)), index(entry(title="   ")), index(entry(title="x" * 181)),
    index(entry(), entry(title="同一编号下不同标题")),
])
def test_invalid_index_fails_before_article_requests(monkeypatch, raw):
    calls = stub(monkeypatch, {news.INDEX + "1": raw})
    with pytest.raises(ValueError):
        news.fetch(NOW)
    assert len(calls) == 1


def test_total_article_cap_is_checked_across_pages_before_download(monkeypatch):
    calls = stub(monkeypatch, {
        news.INDEX + "1": index(*(entry(str(i)) for i in range(1, 14)), end=False),
        news.INDEX + "2": index(*(entry(str(i)) for i in range(14, 26))),
    })
    with pytest.raises(ValueError):
        news.fetch(NOW)
    assert all(url.startswith(news.INDEX) for url, _ in calls)


def test_pagination_limit_does_not_silently_truncate_current_articles(monkeypatch):
    monkeypatch.setattr(news, "MAX_PAGES", 2)
    calls = stub(monkeypatch, {
        news.INDEX + "1": index(entry("101"), end=False),
        news.INDEX + "2": index(entry("102", PUBLISHED - timedelta(days=1)), end=False),
    })
    with pytest.raises(ValueError):
        news.fetch(NOW)
    assert len(calls) == news.MAX_PAGES


@pytest.mark.parametrize("second", [TimeoutError(), article(title="标题不符")])
def test_later_failure_does_not_return_a_partial_result(monkeypatch, second):
    stub(monkeypatch, {
        news.INDEX + "1": index(entry("41"), entry("42")),
        news.ARTICLE + "41": article(), news.ARTICLE + "42": second,
    })
    with pytest.raises((TimeoutError, ValueError)):
        news.fetch(NOW)


@pytest.mark.parametrize("url", [
    "https://example.invalid/news/42", "http://ak.hypergryph.com/news/42",
    news.ARTICLE + "42.html", news.ARTICLE + "42?target=1", news.ARTICLE + "../42",
    news.INDEX + "01", news.INDEX + str(news.MAX_PAGES + 1),
])
def test_unapproved_requests_never_reach_opener(url):
    with pytest.raises(ValueError):
        news._get(url, deadline=999)


def fake_http(monkeypatch, payload, *, status=200, final=news.ARTICLE + "42", ticks=None):
    stream = BytesIO(payload)
    stream.status = status
    stream.geturl = lambda: final
    opener = Mock()
    opener.open.return_value = stream
    factory = Mock(return_value=opener)
    monkeypatch.setattr(news, "build_opener", factory)
    clock = Mock(return_value=10, side_effect=ticks)
    monkeypatch.setattr(news, "time", SimpleNamespace(monotonic=clock))
    return factory, stream


def test_deadline_applies_to_connection_and_stream_and_redirects_are_disabled(monkeypatch):
    payload = "正文".encode("utf-8-sig")
    monkeypatch.setattr(news, "MAX_BYTES", len(payload))
    factory, stream = fake_http(monkeypatch, payload)
    assert news._get(news.ARTICLE + "42", deadline=12) == "正文"
    assert stream.closed
    handler, = factory.call_args.args
    assert handler.redirect_request(None, None, 302, "", {}, "https://example.invalid") is None
    request = factory.return_value.open.call_args
    assert request.kwargs["timeout"] == 2
    assert request.args[0].get_header("Accept-encoding") == "identity"


@pytest.mark.parametrize("status,final", [
    (200, "https://example.invalid/news/42"), (200, news.ARTICLE + "43"),
    (302, news.ARTICLE + "42"), (503, news.ARTICLE + "42"),
])
def test_reject_redirected_or_error_response(monkeypatch, status, final):
    _, stream = fake_http(monkeypatch, b"ok", status=status, final=final)
    with pytest.raises(ValueError):
        news._get(news.ARTICLE + "42", deadline=20)
    assert stream.closed


def test_deadline_before_connection_and_mid_stream(monkeypatch):
    factory, stream = fake_http(monkeypatch, b"partial", ticks=[10, 10, 10, 12])
    with pytest.raises(TimeoutError):
        news._get(news.ARTICLE + "42", deadline=10)
    factory.assert_not_called()
    with pytest.raises(TimeoutError):
        news._get(news.ARTICLE + "42", deadline=12)
    assert stream.closed


@pytest.mark.parametrize("payload", [b"12345", b"\xff"])
def test_reject_oversize_or_invalid_encoding_without_returning_partial_text(monkeypatch, payload):
    monkeypatch.setattr(news, "MAX_BYTES", 4)
    _, stream = fake_http(monkeypatch, payload)
    with pytest.raises(ValueError):
        news._get(news.ARTICLE + "42", deadline=20)
    assert stream.closed
