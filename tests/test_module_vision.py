"""Synthetic 16:9 HUDs. No adapter, installed MAA resources or real game frames."""

import pytest
import test_battles as battle
from PIL import Image, ImageDraw

from core.automation.module_vision import Hud, end, read


def screen(kills=0, total=7, dp=20, life=3, *, stage=None, size=(1280, 720)):
    frame = battle.frame(
        (f"{kills}/{total}", 547, 27),
        (str(life), 723, 27),
        (str(dp), 1238, 516),
        ("14", 1150, 600),  # cost printed on an operator card
    )
    if stage:
        frame.lines.extend(battle.frame((stage, 189, 76)).lines)
    draw = ImageDraw.Draw(frame.image)
    for x in (1190, 1211):
        draw.polygon([(x + 10, 38), (x + 15, 38), (x + 6, 65), (x, 65)], fill="white")
    if size != frame.image.size:
        frame.image = frame.image.resize(size, Image.Resampling.LANCZOS)
        for row in frame.lines:
            for k in ("x", "w"):
                row[k] = round(row[k] * size[0] / 1280)
            for k in ("y", "h"):
                row[k] = round(row[k] * size[1] / 720)
    return frame


@pytest.mark.parametrize("size", [(960, 540), (1280, 720), (1600, 900), (1920, 1080)])
def test_running_battle_only(size):
    frame = screen(0, 41, 0, 1, size=size)
    assert read(frame, "1-7", 41) == Hud(0, 0, 1)
    assert not end(frame, "1-7")
    last = screen(41, 41, 99, 3, stage="1-7", size=size)
    assert read(last, "1-7", 41) == Hud(41, 99, 3)
    assert not end(last, "1-7")


@pytest.mark.parametrize("bad", ["dark", "play", "bright", "one", "off", "ratio"])
def test_pause_and_hidden_hud_never_authorize(bad):
    frame = screen()
    draw = ImageDraw.Draw(frame.image)
    if bad == "ratio":
        frame.image = frame.image.resize((1280, 760))
    else:
        draw.rectangle((1165, 20, 1240, 85), fill="white" if bad == "bright" else "black")
        if bad == "play":
            draw.polygon([(1196, 36), (1196, 68), (1222, 52)], fill="white")
        if bad == "one":
            draw.rectangle((1190, 35, 1198, 65), fill="white")
        if bad == "off":
            draw.rectangle((1100, 35, 1108, 65), fill="white")
            draw.rectangle((1120, 35, 1128, 65), fill="white")
    assert read(frame, "1-7", 7) is None


@pytest.mark.parametrize(
    "extra",
    [
        ("3/7", 548, 24),
        ("0/8", 530, 30),
        ("2", 700, 30),
        ("8", 1238, 535),
        ("4-7", 851, 261),
        "作战暂停",
        "确认退出",
        "购买",
        "行动结束",
        "是否重新连接",
        "已暂停",
        "代理指挥",
        "作战失败",
    ],
)
def test_conflicting_or_unsafe_frame_rejected(extra):
    frame = screen()
    frame.lines.extend(battle.frame(extra).lines)
    assert read(frame, "1-7", 7) is None


def test_split_and_full_width_ocr():
    frame = screen(12, 52, 17, 2)
    frame.lines = battle.frame(
        ("１２", 495, 25),
        ("／", 537, 25),
        ("５２", 580, 27),
        ("生命值：２", 731, 25),
        ("费用１７", 1234, 510),
    ).lines
    assert read(frame, "1-7", 52) == Hud(12, 17, 2)
    frame.lines[0]["x"] -= 110
    assert read(frame, "1-7", 52) is None


def test_wrong_stage_total_or_impossible_numbers():
    assert read(screen(stage="DM-EX-1"), "DM-EX-2", 7) is None
    assert read(screen(), "1-7", 10) is None
    assert read(screen(kills=8), "1-7", 7) is None
    assert read(screen(life=0), "1-7", 7) is None
    assert read(screen(life=-1), "1-7", 7) is None
    assert read(screen(dp=100), "1-7", 7) is None
    assert read(screen(dp="O"), "1-7", 7) is None
    assert read(screen(total=0), "1-7", 0) is None


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_no_guessing_missing_counts(missing):
    frame = screen()
    frame.lines.pop(missing)
    assert read(frame, "1-7", 7) is None


def test_single_frame_magnification_does_not_mix_conflicts():
    frame = screen()
    frame.lines = []

    def ocr(patch):
        assert isinstance(patch, Image.Image)
        assert patch.size == (1820, 320)
        return battle.frame(("2/7", 800, 50), ("3", 1150, 50), ("COST 11 END", 305, 245)).lines

    assert read(frame, "1-7", 7, ocr=ocr) == Hud(2, 11, 3)
    frame.lines = battle.frame(("4/7", 547, 26)).lines
    assert read(frame, "1-7", 7, ocr=ocr) is None
    frame.lines = battle.frame(("22", 1238, 515)).lines
    assert read(frame, "1-7", 7, ocr=ocr) is None


@pytest.mark.parametrize("label", ["COST END", "COST O END", "22", "COST 2? END", "COST 200 END"])
def test_isolated_digit_needs_matching_anchors(label):
    frame = screen()
    frame.lines.pop(2)
    assert read(frame, "1-7", 7, ocr=lambda _: battle.frame((label, 305, 245)).lines) is None


def test_end_requires_unambiguous_result_page_and_stage():
    assert end(battle.settled("1-7"), "1-7")
    assert not end(battle.settled("1-7"), "1-8")
    defeat = battle.frame(("1-7", 190, 75), "作战失败", ("返回关卡", 800, 551))
    assert end(defeat, "1-7")
    assert not read(defeat, "1-7", 7)
    assert not end(battle.frame("1-7", "作战失败"), "1-7")
    assert not end(battle.frame("行动结束"), "1-7")
    assert not end(battle.frame("1-7", "行动结束", "1-8"), "1-7")
    assert not end(battle.frame("1-7", "行动结束", "是否退出"), "1-7")
    assert not end(battle.frame("1-7", "行动结束", "作战失败", ("返回关卡", 900, 550)), "1-7")
