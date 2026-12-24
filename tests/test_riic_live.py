"""Synthetic guard, receipt, and changeover tests. No emulator or model required."""

import time
from types import SimpleNamespace

import pytest

from core.automation.riic_live import BaseSession
from core.automation.session import ActionBlocked
from core.services import skland


@pytest.mark.parametrize("elapsed,expected", [(1199, [False, True]), (1200, [True])])
def test_refresh_recovers_once(monkeypatch, elapsed, expected):
    calls = []

    def request(q):
        calls.append(q["renew"])
        if not q["renew"]:
            raise skland.AuthorizationExpired("expired")
        return "ok"

    monkeypatch.setattr(skland, "bridge", request)
    assert skland.refresh_role({"refreshed": 0}, [], elapsed) == "ok"
    assert calls == expected


@pytest.mark.parametrize("failure", [skland.AuthorizationExpired, skland.LinkError])
def test_no_unbounded_renewal(monkeypatch, failure):
    calls = []

    def request(q):
        calls.append(q["renew"])
        raise failure("stop")

    monkeypatch.setattr(skland, "bridge", request)
    with pytest.raises(failure):
        skland.refresh_role({"refreshed": 0}, [], 10)
    assert calls == ([False, True] if failure == skland.AuthorizationExpired else [False])


@pytest.mark.parametrize(
    "kind,amount,text,ok",
    [
        ("orders", 100, "龙门币已收款", False),
        ("orders", 200, "", False),
        ("orders", 200, "龙门币已收款", True),
        ("harvest", 100, "", False),
        ("harvest", 100, "赤金完成制造", True),
    ],
)
def test_require_positive_receipt(kind, amount, text, ok):
    session = BaseSession.__new__(BaseSession)
    session.token = "pending"
    session.menu = lambda _: True
    session.entry = lambda *_: None
    session.money = lambda _: amount
    session.reader = SimpleNamespace(line=lambda *_: text)
    verified = []
    session.verified = lambda k, e: verified.append(k)
    try:
        session.verify_collection("screen", kind, {"money": 100})
    except ActionBlocked:
        assert not ok and not verified
    else:
        assert ok and verified == [kind]


def fake_session():
    s = BaseSession.__new__(BaseSession)
    s.token = None
    s.events = []
    s.field_at = int(time.time())
    s.field = {"控制中枢": ["甲"], "贸易站1": ["丙"]}
    s.reader = SimpleNamespace(line=lambda *_: "")
    s.overview = s.back = lambda im: im
    s.capture = lambda tag: tag
    s.wait = lambda seconds: s.events.append(seconds)
    s.claim = lambda *args: setattr(s, "token", "pending")

    def verify(k, d):
        s.events.append(d["after"])
        s.token = None

    s.verified = verify
    s.touch = lambda *args, **kwargs: kwargs["tag"]
    s.choose = lambda im, old, crew: (im, 884)
    return s


def test_next_shift_requires_readback():
    s = fake_session()
    s.control = lambda im, roster: (im, ["甲"])
    with pytest.raises(ActionBlocked, match="未验证换班结果"):
        s.rotate("base", [["乙"], ["甲"]], 15, dict.fromkeys("甲乙"))
    assert s.token and not s.events


def test_two_shifts_confirm_and_restore():
    s = fake_session()
    observations = iter(["甲", "乙", "乙", "甲"])
    s.control = lambda im, roster: (im, [next(observations)])
    s.rotate("base", [["乙"], ["甲"]], 15, dict.fromkeys("甲乙"))
    assert s.events == [["乙"], 15, ["甲"]] and not s.token


def test_other_room_not_drawn():
    s = fake_session()
    with pytest.raises(ActionBlocked, match="不抽调"):
        s.rotate("base", [["乙"], ["丙"]], 15, dict.fromkeys("甲乙丙"))
    assert not s.events and not s.token
