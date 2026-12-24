"""Unit & integration tests for migrated core business modules (accounts, MAA, monthly card)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from core.adapters.maa import read_maa_config, read_maa_log
from core.config import AccountConfig, AppConfig, MonthlyCardConfig, save_config
from core.planners.monthly_card import (
    confirm_monthly_card_today,
    evaluate_account_monthly_card,
    game_date,
)
from core.services.accounts import read_account_snapshot
from server.app import create_app

BEIJING = timezone(timedelta(hours=8))


def test_account_snapshot_box_and_depot(tmp_path: Path) -> None:
    acc_dir = tmp_path / "doc1"
    acc_dir.mkdir()
    (acc_dir / "latest_OperBoxData.json").write_text(
        json.dumps(
            {
                "syncTime": "2026-12-16 08:00:00",
                "own_opers": [
                    {"name": "维什戴尔", "rarity": 6, "elite": 2, "level": 90, "potential": 2},
                    {"name": "阿米娅", "rarity": 5, "elite": 2, "level": 50, "potential": 6},
                    {"name": "未拥有干员", "rarity": 6, "own": False},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (acc_dir / "latest_DepotData.json").write_text(
        json.dumps(
            {
                "syncTime": "2026-12-16 08:00:00",
                "data": {"4001": 500000, "4003": 12000, "30135": 8, "unknown_999": 3},
            }
        ),
        encoding="utf-8",
    )

    view, box_map = read_account_snapshot("doc1", acc_dir)
    assert view["box"]["present"] is True
    assert view["box"]["total"] == 2
    assert len(view["box"]["six_stars"]) == 1
    assert view["box"]["six_stars"][0]["name"] == "维什戴尔"
    assert "维什戴尔" in box_map
    assert "未拥有干员" not in box_map
    assert view["depot"]["present"] is True
    assert view["depot"]["currency"][0]["name"] == "合成玉"
    assert view["depot"]["materials"][0]["name"] == "D32钢"


def test_account_snapshot_summary_fallback(tmp_path: Path) -> None:
    acc_dir = tmp_path / "doc_summary"
    acc_dir.mkdir()
    (acc_dir / "summary.md").write_text(
        "同步时间：2026-12-16 07:30\n干员数：120（6星：20、5星：50）\n六星：玛恩纳(E2L90)、伊内丝(E2L60)\n",
        encoding="utf-8",
    )
    view, _ = read_account_snapshot("doc_summary", acc_dir)
    assert view["box"]["present"] is True
    assert view["box"]["from_summary"] is True
    assert view["box"]["total"] == 120
    assert view["box"]["six_stars"][0]["name"] == "玛恩纳"


def test_maa_config_and_log_parsing(tmp_path: Path) -> None:
    maa_dir = tmp_path / "MAA"
    (maa_dir / "config").mkdir(parents=True)
    (maa_dir / "debug").mkdir(parents=True)

    (maa_dir / "config" / "gui.new.json").write_text(
        json.dumps(
            {
                "Current": "Default",
                "Configurations": {
                    "Default": {
                        "TaskQueue": [
                            {"TaskType": "Fight", "IsEnable": True, "StagePlan": ["Annihilation", "1-7"]},
                            {
                                "TaskType": "OperProgress",
                                "IsEnable": True,
                                "Plans": [
                                    {
                                        "Name": "逻各斯",
                                        "Role": "术师",
                                        "Elite": 2,
                                        "SkillLevel": 7,
                                        "SkillMastery": [3, 0, 3],
                                    }
                                ],
                            },
                        ]
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    (maa_dir / "debug" / "gui.log").write_text(
        "[2026-12-16 08:00:01] 开始任务: 开始唤醒\n"
        "[2026-12-16 08:01:05] 完成任务: 开始唤醒\n"
        "[2026-12-16 08:01:06] 开始任务: 基建换班\n"
        "[2026-12-16 08:03:00] 完成任务: 基建换班\n"
        "[2026-12-16 08:05:10] 任务已全部完成\n"
        "[2026-12-16 08:05:10] (用时 0h 5m 9s)\n",
        encoding="utf-8",
    )

    cfg_view = read_maa_config(maa_dir)
    assert cfg_view["present"] is True
    assert cfg_view["default_stage"] == "1-7"
    assert cfg_view["profiles"][0]["plans"][0]["name"] == "逻各斯"

    log_view = read_maa_log(maa_dir)
    assert log_view["ok"] is True
    assert log_view["result"]["kind"] == "success"
    assert log_view["result"]["duration"] == "5 分钟"
    assert any("✔ 登录游戏" in item["text"] for item in log_view["summary"]["items"])


def test_monthly_card_auto_verify_and_manual_confirm(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 10, 0, 0, tzinfo=BEIJING)
    assert game_date(now) == "2026-12-16"
    assert game_date(datetime(2026, 12, 16, 3, 59, 0, tzinfo=BEIJING)) == "2026-12-15"

    maa_dir = tmp_path / "MAA"
    (maa_dir / "debug").mkdir(parents=True)
    asst_log = maa_dir / "debug" / "asst.log"
    asst_log.write_text(
        '[2026-12-16 08:06:12.123] SubTaskCompleted {"task":"TodaysSupplies"}\n',
        encoding="utf-8",
    )
    ts = now.timestamp()
    os.utime(asst_log, (ts, ts))

    acc = AccountConfig(
        id="acc-a",
        name="账号A",
        maa_dir=str(maa_dir),
        monthly_card=MonthlyCardConfig(enabled=True, observed_on="2026-12-10", remaining_days=30),
    )
    acc_dir = tmp_path / "data" / "accounts" / "acc-a"
    acc_dir.mkdir(parents=True)

    status = evaluate_account_monthly_card(acc, acc_dir, now=now)
    assert status is not None
    assert status["confirmed_today"] is True
    assert status["auto_verified"] is True
    assert status["remaining_days"] == 24
    assert "08:06" in (status["evidence"] or "")

    # Second account without logs -> manual confirm
    acc_b = AccountConfig(
        id="acc-b",
        name="账号B",
        monthly_card=MonthlyCardConfig(enabled=True, observed_on="2026-12-16", remaining_days=5),
    )
    acc_b_dir = tmp_path / "data" / "accounts" / "acc-b"
    acc_b_dir.mkdir(parents=True)
    before = evaluate_account_monthly_card(acc_b, acc_b_dir, now=now)
    assert before is not None and before["confirmed_today"] is False

    after = confirm_monthly_card_today(acc_b, acc_b_dir, now=now)
    assert after["confirmed_today"] is True
    assert after["auto_verified"] is False


def test_live_overview_api_integration(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    acc_dir = data_dir / "accounts" / "main-1"
    acc_dir.mkdir(parents=True)
    (acc_dir / "latest_OperBoxData.json").write_text(
        json.dumps({"own_opers": [{"name": "银灰", "rarity": 6, "elite": 2, "level": 90}]}),
        encoding="utf-8",
    )

    cfg = AppConfig(
        data_dir=str(data_dir),
        demo_mode=False,
        accounts=[
            AccountConfig(
                id="main-1",
                name="测试官服",
                monthly_card=MonthlyCardConfig(enabled=True, observed_on="2026-12-15", remaining_days=20),
            )
        ],
    )
    cfg_path = save_config(cfg, tmp_path / "config.json")
    app = create_app(config_path=cfg_path)
    client = TestClient(app)

    res = client.get("/api/overview")
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "live"
    assert len(body["accounts"]) == 1
    assert body["accounts"][0]["box"]["total"] == 1
    assert body["accounts"][0]["monthly_card"]["confirmed_today"] is False

    confirm_res = client.post("/api/accounts/main-1/monthly-card/confirm")
    assert confirm_res.status_code == 200
    assert confirm_res.json()["monthly_card"]["confirmed_today"] is True
