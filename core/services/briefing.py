"""Read-only account briefing. Never contact a device, a scheduler or a remote service."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.automation import depot, training_supply
from core.automation.daily_policy import allowed_items, title
from core.automation.ledger import REWARD_TARGETS, Ledger
from core.config import AccountConfig, AppConfig, EmulatorType, ServerRegion
from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services.accounts import read_account_snapshot, read_depot_file
from core.services.field_log import field_log
from core.services.game_progress import read_progress
from core.services.items import item_of
from core.services.overview import resolve_account_dir


def _history(folder: Path, snapshot: dict[str, Any], now: datetime) -> dict[str, Any]:
    days: dict[str, tuple[datetime, dict[str, int | float]]] = {}
    skipped = 0

    def record(at: str | None, counts: dict[str, int | float]) -> None:
        if not at or len(at) < 16 or not counts:
            raise ValueError("No observation")
        stamp = datetime.fromisoformat(at)
        if not stamp.tzinfo:
            stamp = stamp.replace(tzinfo=BEIJING_TZ)
        if stamp > now:
            raise ValueError("Future observation")
        day = game_date(stamp)
        if day not in days or stamp >= days[day][0]:
            days[day] = (stamp, counts)

    # Filename reflects import day. Compare only by the sync time inside each export.
    for path in sorted(folder.glob("????-??-??_DepotData.json"))[-30:]:
        try:
            counts, _, at = read_depot_file(path)
            record(at, counts)
        except (ValueError, TypeError, OverflowError, OSError):
            skipped += 1
    if snapshot["depot"]["present"]:
        try:
            record(snapshot["depot"]["synced_at"], snapshot["depot_counts"])
        except (ValueError, OverflowError):
            skipped += 1

    rows = [
        {"day": d, "at": days[d][0].isoformat(), "stock": days[d][1]} for d in sorted(days)[-30:]
    ]
    keys = set(snapshot["depot_counts"])
    for row in rows:
        keys.update(row["stock"])
    return {
        "rows": rows,
        "skipped": skipped,
        "current": snapshot["depot_counts"],
        "names": {key: item_of(key).name for key in sorted(keys)},
    }


def _access(account: AccountConfig, config: AppConfig, folder: Path, stopped: bool) -> dict:
    policy = account.autopilot
    safety = config.safety
    daily = policy.daily
    issues = []
    if stopped:
        issues.append("急停生效中，请先检查上一次操作。")
    try:
        pending = Ledger(folder).pending()
        if pending:
            own = sum(row["account_id"] == account.id for row in pending)
            issues.append(f"共 {len(pending)} 笔未决提交，本号 {own} 笔。请在全托管核对结果。")
    except (OSError, TypeError, ValueError, sqlite3.Error):
        issues.append("无法读取操作账本，提交状态待核实。")
    if policy.enabled:
        if (
            not policy.expected_uid
            or not account.emulator.adb_endpoint
            or account.emulator.type == EmulatorType.NONE
        ):
            issues.append("账号未完整绑定首页 UID 和独立设备。")
        if account.server not in (ServerRegion.OFFICIAL, ServerRegion.BILIBILI):
            issues.append("此区服仅支持本地规划。")
        if policy.allow_event_clear and (not policy.event_name or not policy.event_stages):
            issues.append("已勾选推图，尚未指定活动或关卡。")
        if policy.allow_activity_shop and (
            not policy.max_event_spend or not policy.activity_shop_items
        ):
            issues.append("已勾选活动商店，尚未指定商品或活动币额度。")
        if policy.allow_sss and not policy.sss_map:
            issues.append("已勾选保全，尚未指定地图。")
        if (
            policy.allow_cert_redeem
            and policy.yellow_cert_mode == "pulls_258"
            and safety.max_actions_per_run < 5
        ):
            issues.append("每批操作上限不足五次，无法兑换整套黄票。")
        if daily.credit_shop and (not daily.credit_limit or not allowed_items(daily)):
            issues.append("信用购买需设置每日额度和未排除的商品名称。")
        if daily.base_drone and not daily.drone_limit:
            issues.append("无人机加速已勾选，尚未设置使用额度。")
        if (daily.material_farm and not daily.by_demand() and not daily.material_stage) or (
            daily.sanity_clear and not daily.growth_sanity and not daily.sanity_stage
        ):
            issues.append("请为已勾选的刷材料和清理智分别指定关卡。")
        if daily.material_craft and (not daily.craft_lmd_limit and not daily.growth_workshop
                                     or not safety.allow_spend_currency):
            issues.append("自动合成需要龙门币额度和全局货币支出授权。")
        if (daily.module_training and {"unlock", "upgrade"}.intersection(daily.module_actions)
                and (not daily.module_lmd_limit or not safety.allow_spend_currency)):
            issues.append("模组解锁和升级需要模组龙门币额度和全局货币支出授权。")
        if (daily.operator_training and {"level", "elite"}.intersection(daily.training_actions)
                and (not daily.training_lmd_limit or not safety.allow_spend_currency)):
            issues.append("自动升级和精英化需要养成龙门币额度和全局货币支出授权。")
        if (daily.annihilation or daily.expiring_medicine or daily.material_farm or daily.sanity_clear or daily.depot_scan or daily.material_craft or daily.growth_special) and not account.maa_dir:
            issues.append("日常作战需要本号独立 MAA 目录中的识别模板。")
        if any((daily.base_collect, daily.base_shift, daily.base_drone, daily.base_clue)) and (
                tuple(account.emulator.expected_resolution) != (1920,1080) or not account.maa_dir):
            issues.append("日常基建需 1920×1080 分辨率和本号独立 MAA 目录。")
        if (
            policy.allow_activity_shop or policy.allow_cert_redeem or daily.credit_shop
            or daily.growth_red_items or daily.growth_event_items
        ) and not safety.allow_spend_currency:
            issues.append("本号勾选了兑换或购买，全局货币支出仍关闭。")
    names = (
        f"限定 {len(policy.activity_shop_names)} 个名称"
        if policy.activity_shop_names
        else "按品类勾选"
    )
    return {
        "issues": issues,
        "enabled": policy.enabled,
        "read_only": safety.read_only_mode,
        "spending": safety.allow_spend_currency,
        "limit": safety.max_actions_per_run,
        "rules": [
            *[
                {"name": title(daily, step), "selected": getattr(daily, step), "detail": detail}
                for step, detail in (
                    ("recruit", f"每日新开 ≤ {daily.recruit_limit} 个 · 保留 {daily.permit_reserve} 张许可"),
                    ("base_collect", "制造站收货和龙门商法交付（消耗赤金）" if daily.deliver_orders else "仅收取制造站产物"),
                    ("base_shift", ("培养排班与加工站" if daily.growth_staff else "仅加工站与宿舍")
                     if daily.growth_workshop else "全基建轮换" if daily.full_rotation else "低心情替换与补空位"),
                    ("base_drone", f"{daily.drone_product} · 每日 ≤ {daily.drone_limit} 架 · 保留 {daily.drone_reserve} 架"),
                    ("base_clue", "收取、集齐后放入并开启交流，不赠送"),
                    ("visit_friends", f"每日最多 {daily.visit_limit} 次"),
                    ("collect_credit", "每日一次 · 核对余额增量"),
                    ("credit_shop", f"清单 {len(allowed_items(daily))} 种 · 每日 ≤ {daily.credit_limit} · 保留 {daily.credit_reserve}"),
                    ("annihilation", f"每周 ≤ {daily.annihilation_limit} 张全权委托卡 · 保留 {daily.sanity_reserve} 理智"),
                    ("expiring_medicine", (
                        f"仅下一场培养作战理智不足时使用 · 临期 ≤ {daily.expiry_hours} 小时优先 · "
                        f"每日最多 {daily.growth_medicine_limit} 瓶 · "
                        + ("可用其他有期限的药" if daily.growth_medicine_fallback else "仅用临期药")
                    ) if daily.growth_sanity else f"有效期 ≤ {daily.expiry_hours} 小时 · 每日最多 1 瓶"),
                    ("depot_scan", "核对培养材料，不作战" if daily.uses_training() else f"核对 {len(daily.material_goals)} 种材料，不作战"),
                    ("material_farm", f"{'培养目标' if daily.uses_training() else '按需选关' if daily.by_demand() else daily.material_stage or '未选关'} · 每日 ≤ {daily.material_runs} 场 · 保留 {daily.sanity_reserve} 理智"),
                    ("material_craft", f"每日 ≤ {daily.craft_limit} 批 · 最多 {daily.craft_lmd_limit} 龙门币"),
                    ("growth_special", " · ".join(filter(None, [
                        f"制造站 {daily.growth_station} 每日 ≤ {daily.growth_factory_limit} 件" if daily.growth_factory else "",
                        f"每日 ≤ {daily.growth_red_limit} 采购凭证" if daily.growth_red_items else "",
                        f"红票不足时每日 ≤ {daily.growth_red_runs} 场" if daily.growth_red_runs else "",
                        f"{daily.growth_shop_name} 每日 ≤ {daily.growth_event_limit} 活动币" if daily.growth_event_items else "",
                        f"活动币不足时每日 ≤ {daily.growth_event_runs} 场" if daily.growth_event_runs else "",
                    ])) or "按实际缺口逐件制造、逐份兑换"),
                    ("operator_training", f"优先级至 P{daily.training_priority} · 每日 ≤ {daily.training_limit} 步 · 最多 {daily.training_lmd_limit} 龙门币"),
                    ("module_training", f"优先级至 P{daily.module_priority} · 模组最高 {daily.module_max_level} 级 · 每日 ≤ {daily.module_limit} 步"),
                    ("sanity_clear", f"{'仅按培养缺口' if daily.growth_sanity else daily.sanity_stage or '未选关'} · 每日 ≤ {daily.sanity_runs} 场 · 保留 {daily.sanity_reserve} 理智"),
                )
            ],
            *[
                {
                    "name": name,
                    "selected": step.removeprefix("claim_") in policy.reward_claims,
                    "detail": (
                        f"{policy.reward_event.name} · 至 {policy.reward_event.ends_at.replace('T', ' ')} 北京时间"
                        if step == "claim_event" and policy.reward_event.configured()
                        else "本游戏日最多提交一次，需本号 MAA 模板"
                    ),
                }
                for step, name in REWARD_TARGETS.items()
            ],
            {
                "name": "活动推图",
                "selected": policy.allow_event_clear and policy.event_clear_mode != "off",
                "detail": f"{len(policy.event_stages)} 个指定关卡 · "
                + (
                    "按整批额度"
                    if policy.event_clear_mode == "rush_all"
                    else f"每日最多 {policy.max_auto_stages_per_day} 关"
                ),
            },
            {
                "name": "活动商店",
                "selected": policy.allow_activity_shop and policy.activity_shop_mode != "off",
                "detail": f"活动币上限 {policy.max_event_spend} · {names} · 排除 {len(policy.activity_shop_excluded)} 个名称",
            },
            {
                "name": "绿票兑换",
                "selected": policy.allow_cert_redeem and policy.green_cert_mode != "off",
                "detail": f"绿票上限 {policy.max_green_spend} · 保留 {policy.green_cert_reserve}",
            },
            {
                "name": "黄票兑换",
                "selected": policy.allow_cert_redeem and policy.yellow_cert_mode == "pulls_258",
                "detail": f"整套 258 张 · 保留 {policy.yellow_cert_reserve}",
            },
            {
                "name": "保全派驻",
                "selected": policy.allow_sss,
                "detail": "一次委托 · 2 张常态事务代理卡",
            },
        ],
    }


def account_briefing(
    account: AccountConfig,
    data_dir: Path,
    *,
    now: datetime | None = None,
    config: AppConfig | None = None,
    stopped: bool = False,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    folder = resolve_account_dir(account, data_dir)
    snapshot, box = read_account_snapshot(account.id, folder)
    operators = [
        {
            "name": name,
            "rarity": op["rarity"],
            "elite": op["elite"],
            "level": op["level"],
            "potential": op["potential"],
            "skill": op["skill_level"] if type(op["skill_level"]) is int else None,
        }
        for name, op in box.items()
    ]
    policy = account.autopilot
    materials = None
    try:
        ledger = Ledger(data_dir)
        review = ledger.review(account)
        receipts = ledger.reward_receipts(account, game_date(now))
        usage = ledger.daily_usage(account, game_date(now), now) if policy.expected_uid else None
    except (OSError, TypeError, ValueError, sqlite3.Error):
        review = None
        receipts = None
        usage = None
    if policy.daily.material_goals or policy.daily.uses_training():
        try:
            if config and policy.daily.material_mode == "growth":
                from core.services.plan_data import ensure_unique_source

                ensure_unique_source(account, config.accounts, data_dir)
            materials = depot.view(account, ledger, now)
        except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
            materials = {"rows": [], "choice": None, "choices": [], "current_day": False, "at": None,
                         "source": "待核实", "reason": str(exc) if isinstance(exc, ValueError) else "材料数据读取失败。"}
            # A completed plan has no next stage, but its verified receipts remain useful.
            if policy.daily.growth_penguin and review is not None and isinstance(exc, training_supply.NoMaterials):
                try:
                    materials["feedback"] = ledger.growth_feedback(account, now)
                except (OSError, TypeError, ValueError, sqlite3.Error):
                    materials["reason"] += " 本号作战实收暂不可用。"
    workshop = {}
    if policy.daily.growth_workshop and policy.expected_uid:
        from core.automation import workshop_journal

        try:
            workshop["workshop"] = workshop_journal.snapshot(account, data_dir)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            pass
    try:
        observations = read_progress(account, data_dir, now)
    except ValueError:
        observations = None
    return {
        **workshop,
        "account_id": account.id,
        "generated_at": now.isoformat(),
        "operators": sorted(
            operators, key=lambda op: (-op["rarity"], -op["elite"], -op["level"], op["name"])
        ),
        "sources": {
            key: {
                field: snapshot[key][field]
                for field in ("source", "present", "updated_at", "synced_at")
            }
            for key in ("box", "depot")
        },
        "history": _history(folder, snapshot, now),
        "log": field_log(account.maa_dir, now),
        "review": review,
        "daily": {"day": game_date(now), "policy": policy.daily.model_dump(), "usage": usage,
                  "materials": materials},
        "rewards": {
            "event": policy.reward_event.model_dump() if "event" in policy.reward_claims else None,
            "day": game_date(now),
            "selected": policy.reward_claims,
            "receipts": receipts,
        },
        "observations": observations,
        "access": _access(account, config, data_dir, stopped) if config else None,
        "event": policy.event_name,
        "stages": list(dict.fromkeys(policy.event_stages)),
        "bound": bool(policy.expected_uid),
    }
