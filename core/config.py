"""Unified, strongly-typed configuration management for Arknights Console.

Replaces legacy hardcoded dual-account (main/b) and personal-path assumptions
with an extensible N-account, multi-emulator configuration schema.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ACCOUNT_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_PROTECTED_PREFIXES: tuple[str, ...] = ("明日方舟-", "MaaWakeup_", "DSH-", "每日定时关机")


class ServerRegion(StrEnum):
    OFFICIAL = "official"
    BILIBILI = "bilibili"
    YOSTAR_EN = "yostar_en"
    YOSTAR_JP = "yostar_jp"
    YOSTAR_KR = "yostar_kr"
    TXWY_TW = "txwy_tw"


class EmulatorType(StrEnum):
    GENERIC_ADB = "generic_adb"
    MUMU12 = "mumu12"
    LDPLAYER = "ldplayer"
    NONE = "none"


class MonthlyCardConfig(BaseModel):
    enabled: bool = False
    observed_on: str | None = Field(
        default=None,
        description="Date when remaining_days was observed (YYYY-MM-DD, server game-day).",
    )
    remaining_days: int = Field(default=0, ge=0, le=365)
    # Pydantic copies list defaults per instance and publishes them in JSON Schema.
    alert_days: list[int] = Field(default=[7, 3, 1, 0])

    @field_validator("observed_on")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not DATE_PATTERN.match(value):
            raise ValueError("observed_on must be in YYYY-MM-DD format")
        datetime.strptime(value, "%Y-%m-%d")
        return value

    @model_validator(mode="after")
    def validate_enabled_fields(self) -> MonthlyCardConfig:
        if self.enabled and (not self.observed_on or self.remaining_days < 1):
            raise ValueError(
                "monthly_card.observed_on and remaining_days >= 1 are required when enabled"
            )
        return self


class EmulatorConfig(BaseModel):
    type: EmulatorType = EmulatorType.GENERIC_ADB
    adb_path: str = Field(default="adb", description="Path to adb executable or 'adb' in PATH.")
    adb_endpoint: str | None = Field(
        default=None,
        description="ADB serial or host:port, e.g. '127.0.0.1:16384' or '127.0.0.1:5555'.",
    )
    install_dir: str | None = Field(
        default=None,
        description="Optional emulator installation directory (for launching instances).",
    )
    instance_index: int | None = Field(default=None, ge=0)
    expected_resolution: tuple[int, int] = Field(
        default=(1280, 720),
        description="Expected game resolution (width, height). Live sync checks the screen ratio.",
    )


class MaterialGoal(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=32)
    target: int = Field(ge=1, le=9999)

    @field_validator("name")
    @classmethod
    def known_material(cls, name: str) -> str:
        from core.services.items import MATERIAL_IDS

        if name not in MATERIAL_IDS:
            raise ValueError("请从养成材料目录中选择完整名称。")
        return name


class GrowthEventStage(BaseModel):
    """One explicitly authorized normal stage in the named event."""

    model_config = ConfigDict(strict=True, extra="forbid")
    stage: str = Field(pattern=r"^[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,2}$")
    cost: int = Field(ge=1, le=99)
    gain: int = Field(ge=1, le=9999, description="Estimated event currency per run for ranking only.")

    @field_validator("stage")
    @classmethod
    def normal_only(cls, stage):
        if stage.partition("-")[0] in {"AP", "CE", "CA", "LS", "SK", "PR", "EX", "S"}:
            raise ValueError("仅可选择指定活动的普通关卡。")
        return stage


class ModuleRoute(BaseModel):
    """One mission and map. Only replace authorizes overwriting a game recording."""

    model_config = ConfigDict(strict=True, extra="forbid")
    module: str = Field(pattern=r"^uniequip_[0-9]{3}_[a-zA-Z0-9_]{1,80}$")
    mission: int = Field(ge=1, le=2)
    stage: str = Field(pattern=r"^(?:AUTO|(?:S?[0-9]{1,2}|R8|[A-Z]{2}(?:-EX|-HX)?)-[0-9]{1,3})$")
    mode: Literal["proxy", "prts", "replace"] = "proxy"
    skill: int = Field(default=0, ge=0, le=3)
    job_id: int = Field(default=0, ge=0, le=2147483647)

    @model_validator(mode="after")
    def job_options(self):
        if self.stage != "AUTO" and not re.fullmatch(r"S?[0-9]{1,2}-[0-9]{1,3}", self.stage):
            from core.services.module_conditions import condition

            rule = condition(self)
            if not rule.get("navigation") or rule.get("stage") != self.stage:
                raise ValueError("扩展关卡只能用于明确要求该关的模组任务。")
        if self.mode == "proxy" and self.stage == "AUTO":
            raise ValueError("智能选关需选择 PRTS 作战。")
        if self.mode == "proxy" and (self.skill or self.job_id):
            raise ValueError("仅用已有代理时不能指定作业或技能。")
        return self


class ModuleSubstitution(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: str = Field(min_length=1, max_length=40)
    replacement: str = Field(min_length=1, max_length=40)


class DailyPolicy(BaseModel):
    """Per-character limits, reset at 04:00 Beijing time. No implicit grants."""

    model_config = ConfigDict(strict=True, extra="forbid")
    recruit: bool = False
    recruit_limit: int = Field(default=3, ge=1, le=4)
    permit_reserve: int = Field(default=0, ge=0, le=9999)
    base_collect: bool = False
    deliver_orders: bool = False
    base_shift: bool = False
    full_rotation: bool = False
    base_drone: bool = False
    drone_product: Literal["赤金", "作战记录", "龙门商法"] = "赤金"
    drone_limit: int = Field(default=0, ge=0, le=200)
    drone_reserve: int = Field(default=0, ge=0, le=200)
    base_clue: bool = False
    visit_friends: bool = False
    visit_limit: int = Field(default=10, ge=1, le=10)
    collect_credit: bool = False
    credit_shop: bool = False
    credit_items: list[str] = Field(default=[], max_length=40)
    credit_excluded: list[str] = Field(default=[], max_length=40)
    credit_limit: int = Field(default=0, ge=0, le=9999)
    credit_reserve: int = Field(default=0, ge=0, le=9999)
    max_price: int = Field(default=300, ge=1, le=9999)
    min_discount: int = Field(default=1, ge=0, le=99)
    annihilation: bool = False
    annihilation_limit: int = Field(default=5, ge=1, le=10)
    expiring_medicine: bool = False
    expiry_hours: int = Field(default=48, ge=1, le=48)
    material_farm: bool = False
    depot_scan: bool = False
    material_mode: Literal["fixed", "demand", "training", "modules", "growth"] = "fixed"
    growth_priority: int = Field(default=4, ge=1, le=4, strict=True)
    growth_first: Literal["training", "modules"] = "training"
    growth_expand: bool = Field(default=False, strict=True)
    growth_resources: bool = Field(default=False, strict=True)
    growth_auto_open: bool = Field(default=False, strict=True)
    growth_activity: bool = Field(default=False, strict=True)
    growth_penguin: bool = Field(default=False, strict=True)
    growth_open_from: str = Field(default="", strict=True)
    growth_open_until: str = Field(default="", strict=True)
    growth_special: bool = False
    growth_factory: bool = False
    growth_station: int = Field(default=1, ge=1, le=9)
    growth_factory_limit: int = Field(default=1, ge=1, le=50)
    growth_red_items: list[Literal["芯片助剂", "模组数据块"]] = Field(default=[], max_length=2)
    growth_red_limit: int = Field(default=0, ge=0, le=10000)
    growth_red_reserve: int = Field(default=0, ge=0, le=9999999)
    growth_red_stages: list[Literal["AP-1", "AP-2", "AP-3", "AP-4", "AP-5"]] = Field(
        default=[], max_length=5,
    )
    growth_red_runs: int = Field(default=0, ge=0, le=50, strict=True)
    growth_event_items: list[Literal["芯片助剂", "模组数据块", "数据增补条", "数据增补仪"]] = Field(
        default=[], max_length=4,
    )
    growth_event_name: str = Field(default="", max_length=40)
    growth_shop_name: str = Field(default="", max_length=40)
    growth_event_limit: int = Field(default=0, ge=0, le=999999)
    growth_event_reserve: int = Field(default=0, ge=0, le=9999999)
    growth_event_price: int = Field(default=0, ge=0, le=50000)
    growth_event_stages: list[GrowthEventStage] = Field(default=[], max_length=12)
    growth_event_runs: int = Field(default=0, ge=0, le=50, strict=True)
    growth_auto_train: bool = Field(default=False, strict=True)
    growth_staff: bool = Field(default=False, strict=True)
    growth_workshop: bool = Field(default=False, strict=True)
    growth_chip_convert: bool = Field(default=False, strict=True)
    growth_book_craft: bool = Field(default=False, strict=True)
    growth_karma: bool = Field(default=False, strict=True)
    growth_karma_shifts: bool = Field(default=False, strict=True)
    growth_dorms: bool = Field(default=False, strict=True)
    growth_karma_pad: bool = Field(default=False, strict=True)
    karma_pad_limit: int = Field(default=0, ge=0, le=50, strict=True)
    karma_pad_reserves: dict[
        Literal["碳", "碳素", "碳素组", "基础加固建材", "进阶加固建材", "高级加固建材",
                "源岩", "代糖", "酯原料", "异铁碎片", "双酮", "破损装置",
                "固源岩", "糖", "聚酸酯", "异铁", "酮凝集", "装置"],
        Annotated[int, Field(ge=0, le=999999, strict=True)],
    ] = Field(default_factory=dict)
    growth_income: bool = Field(default=False, strict=True)
    growth_multi: bool = Field(default=False, strict=True)
    growth_factories: list[Annotated[int, Field(strict=True, ge=1, le=9)]] = Field(default_factory=list, max_length=9)
    growth_trades: list[Annotated[int, Field(strict=True, ge=1, le=9)]] = Field(default_factory=list, max_length=9)
    growth_products: list[Literal["赤金", "基础作战记录", "初级作战记录", "中级作战记录"]] = Field(
        default_factory=list, max_length=4,
    )
    growth_production_limit: int = Field(default=0, ge=0, le=99, strict=True)
    growth_gold_reserve: int = Field(default=0, ge=0, le=999999, strict=True)
    material_craft: bool = False
    craft_limit: int = Field(default=1, ge=1, le=50)
    craft_lmd_limit: int = Field(default=0, ge=0, le=20000)
    operator_training: bool = False
    training_actions: list[Literal["level", "elite", "skill", "mastery"]] = Field(default=[], max_length=4)
    training_limit: int = Field(default=1, ge=1, le=20)
    training_priority: int = Field(default=4, ge=1, le=4)
    training_lmd_limit: int = Field(default=0, ge=0, le=10000000)
    module_training: bool = False
    module_actions: list[Literal["mission", "unlock", "upgrade"]] = Field(default=[], max_length=3)
    module_priority: int = Field(default=4, ge=1, le=4)
    module_max_level: int = Field(default=3, ge=1, le=3)
    module_limit: int = Field(default=1, ge=1, le=20)
    module_lmd_limit: int = Field(default=0, ge=0, le=10000000)
    module_block_reserve: int = Field(default=0, ge=0, le=9999)
    module_mission_runs: int = Field(default=1, ge=1, le=50)
    module_prts_runs: int = Field(default=1, ge=1, le=50)
    module_prts_pages: int = Field(default=2, ge=1, le=4)
    module_prts_verified: bool = True
    module_prts_team: int = Field(default=12, ge=1, le=12)
    module_prts_slot: int = Field(default=4, ge=1, le=4)
    module_low_cost: bool = False
    module_low_rarity: int = Field(default=4, ge=3, le=6)
    module_substitute: Literal["off", "manual", "similar"] = "off"
    module_substitutions: list[ModuleSubstitution] = Field(default=[], max_length=24)
    module_substitute_limit: int = Field(default=2, ge=1, le=6)
    module_support: bool = False
    module_support_names: list[str] = Field(default=[], max_length=24)
    module_support_limit: int = Field(default=1, ge=1, le=20)
    module_generate: bool = False
    module_generate_team: int = Field(default=6, ge=1, le=12)
    module_generate_limit: int = Field(default=1, ge=1, le=20)
    module_wave_analysis: bool = False
    module_complex: bool = False
    module_special: bool = False
    module_lane_limit: int = Field(default=4, ge=1, le=8)
    module_wave_limit: int = Field(default=8, ge=1, le=20)
    module_allow_air: bool = False
    module_deploy: Literal["balanced", "defense", "rush"] = "balanced"
    module_skill_timing: Literal["auto", "burst", "off"] = "auto"
    module_skill_lead: int = Field(default=2, ge=0, le=10)
    module_optimize: bool = False
    module_optimize_limit: int = Field(default=1, ge=1, le=3)
    module_live: bool = False
    module_live_deploy: bool = False
    module_live_skill: bool = False
    module_live_rescue: bool = False
    module_live_interval: int = Field(default=1000, ge=500, le=3000)
    module_live_stall: int = Field(default=15, ge=5, le=60)
    module_live_limit: int = Field(default=4, ge=1, le=12)
    module_rescue_limit: int = Field(default=1, ge=1, le=3)
    module_tracking: bool = False
    module_track_frames: int = Field(default=3, ge=2, le=5)
    module_reposition: bool = False
    module_shift_radius: int = Field(default=2, ge=1, le=3)
    module_intercept: bool = False
    module_intercept_distance: int = Field(default=3, ge=1, le=5)
    module_intercept_limit: int = Field(default=2, ge=1, le=6)
    module_barless: bool = False
    module_motion_threshold: int = Field(default=32, ge=16, le=64)
    module_motion_actions: bool = False
    module_moving_camera: bool = False
    module_camera_calibration: bool = False
    module_camera_frames: int = Field(default=3, ge=2, le=5)
    module_camera_fractional: bool = False
    module_camera_vertical: bool = False
    module_camera_zoom: bool = False
    module_camera_height: bool = False
    module_camera_max_y: int = Field(default=2, ge=1, le=4)
    module_camera_zoom_pct: int = Field(default=15, ge=5, le=30)
    module_pan_deploy: bool = False
    module_pan_skill: bool = False
    module_pan_device: bool = False
    module_mechanism: bool = False
    module_device_card: bool = False
    module_roadblock: bool = False
    module_field_terrain: bool = False
    module_field_supply: bool = False
    module_field_ids: list[str] = Field(default=[], max_length=64)
    module_field_limit: int = Field(default=3, ge=1, le=12)
    module_field_reserve: int = Field(default=10, ge=0, le=50)
    module_field_stages: list[str] = Field(default=[], max_length=32)
    module_stage_pool: list[str] = Field(default=["1-7"], max_length=8)
    module_stage_order: Literal["cost", "listed"] = "cost"
    module_stage_kinds: list[Literal["intermezzi", "side", "special"]] = Field(
        default=[], max_length=3
    )
    module_allow_ex: bool = False
    module_allow_zero_cost: bool = False
    module_fill_role: bool = False
    module_unlock_kinds: list[Literal["intermezzi", "side"]] = Field(default=[], max_length=2)
    module_chapter_limit: int = Field(default=1, ge=1, le=10)
    module_crystal_reserve: int = Field(default=0, ge=0, le=99)
    module_push: bool = False
    module_push_limit: int = Field(default=3, ge=1, le=20)
    module_push_story: bool = False
    module_tutorial: bool = False
    module_tutorial_steps: int = Field(default=30, ge=1, le=100)
    module_fixed: bool = False
    module_cross_chapter: bool = False
    module_cross_limit: int = Field(default=1, ge=1, le=10)
    module_unlock_roles: list[Literal["WARRIOR", "MEDIC"]] = Field(default=[], max_length=2)
    module_switch_form: bool = False
    module_restore_form: bool = True
    module_nav_swipes: int = Field(default=12, ge=1, le=16)
    module_nav_recent: bool = False
    module_check_conditions: bool = False
    module_switch_failure: bool = False
    module_switch_stalled: bool = False
    module_switch_limit: int = Field(default=1, ge=1, le=3)
    module_routes: list[ModuleRoute] = Field(default=[], max_length=240)
    module_expand: bool = True
    material_goals: list[MaterialGoal] = Field(default=[], max_length=12)
    material_stages: list[str] = Field(default=[], max_length=40)
    material_stage: str = ""
    material_runs: int = Field(default=1, ge=1, le=50)
    sanity_clear: bool = False
    growth_sanity: bool = Field(default=False, strict=True)
    growth_medicine_limit: int = Field(default=1, ge=1, le=10, strict=True)
    growth_medicine_fallback: bool = Field(default=False, strict=True)
    growth_days: int = Field(default=2, ge=1, le=7, strict=True)
    sanity_stage: str = ""
    sanity_runs: int = Field(default=10, ge=1, le=50)
    sanity_reserve: int = Field(default=0, ge=0, le=999)
    sanity_cost_limit: int = Field(default=36, ge=1, le=99)

    @field_validator("material_stages")
    @classmethod
    def candidates(cls, stages: list[str]) -> list[str]:
        pattern = r"(?:S?[0-9]{1,2}-[0-9]{1,3}|(?:CE|LS)-[1-6]|CA-[1-5]|PR-[A-D]-[12])"
        if any(not re.fullmatch(pattern, s, re.ASCII | re.IGNORECASE) for s in stages):
            raise ValueError("候选清单只接受完整普通主题曲关卡或 CE、LS、CA、PR 资源关编号。")
        return list(dict.fromkeys(s.upper() for s in stages))

    def by_demand(self) -> bool:
        return self.material_farm and (self.material_mode == "demand" or self.uses_training())

    def uses_training(self) -> bool:
        return self.material_mode in ("training", "modules", "growth") and (
            self.material_farm or self.material_craft or self.depot_scan or self.growth_special or self.growth_auto_train
        )

    @model_validator(mode="after")
    def validate_special_supply(self):
        from core.planners.currency import AP

        if self.growth_activity:
            if not (self.growth_sanity and self.growth_special and self.material_farm):
                raise ValueError("跟随限时活动需启用培养理智联动、按需刷材料及专项补缺。")
            if self.growth_event_items or self.growth_event_name or self.growth_shop_name or self.growth_event_stages:
                raise ValueError("自动活动和手填活动兑换、刷币不能同时开启。")
            if bool(self.growth_event_limit) != bool(self.growth_event_price) or (
                self.growth_event_runs and not self.growth_event_limit
            ):
                raise ValueError("自动活动兑换和补币需同时设置每日支出及单份价格上限。")
        for names, runs, goods in (
            (self.growth_red_stages, self.growth_red_runs, self.growth_red_items),
            ([r.stage for r in self.growth_event_stages], 0 if self.growth_activity else self.growth_event_runs,
             self.growth_event_items),
        ):
            if bool(names) != bool(runs) or (names and not goods):
                raise ValueError("刷币需要同时指定对应的兑换商品、候选关卡和每日场次。")
            if len(names) != len(set(names)):
                raise ValueError("同一刷币关卡只能授权一次。")
        if any(AP[stage][0] > self.sanity_cost_limit for stage in self.growth_red_stages) or any(
            row.cost > self.sanity_cost_limit for row in self.growth_event_stages
        ):
            raise ValueError("刷币关卡费用超过单场理智上限。")
        selected = self.growth_red_items + self.growth_event_items
        if not self.growth_special:
            if self.growth_factory or selected:
                raise ValueError("请先开启专项补缺，再授权制造或兑换。")
            return self
        if not self.growth_resources or self.material_mode != "growth":
            raise ValueError("专项补缺仅用于开启资源补缺的培养总预算。")
        if not self.growth_factory and not selected and not self.growth_activity:
            raise ValueError("专项补缺需勾选制造双芯片或选择要兑换的商品。")
        if len(selected) != len(set(selected)):
            raise ValueError("同一商品只能选择一种兑换来源，不能重复授权。")
        if self.growth_red_items and not self.growth_red_limit:
            raise ValueError("请设置每日采购凭证支出上限。")
        if self.growth_event_items:
            if not self.growth_event_limit or not self.growth_event_price:
                raise ValueError("请设置每日活动币支出上限和单份价格上限。")
            for name in (self.growth_event_name, self.growth_shop_name):
                if not name.strip() or not name.isprintable():
                    raise ValueError("请填写用于专项兑换的完整活动名和商店名。")
        return self

    @model_validator(mode="after")
    def validate_goals(self):
        if self.growth_penguin and not (
            self.material_mode == "growth" and self.growth_resources and self.material_farm and self.growth_sanity
        ):
            raise ValueError("企鹅物流选关需开启培养总预算、资源补缺、刷材料和按总预算分配理智。")
        if self.growth_auto_open and (not self.growth_resources or self.material_mode != "growth"):
            raise ValueError("官网全开放公告仅适用于培养总预算的资源补缺")
        if self.growth_open_from or self.growth_open_until:
            if not self.growth_resources or self.material_mode != "growth":
                raise ValueError("全开放时段仅适用于培养总预算的资源补缺")
            for stamp in (self.growth_open_from, self.growth_open_until):
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", stamp):
                    raise ValueError("全开放时段请同时填写北京时间起止年月日和时分")
                datetime.strptime(stamp, "%Y-%m-%dT%H:%M")
            if self.growth_open_from >= self.growth_open_until:
                raise ValueError("全开放截止时间必须晚于开始时间")
        if self.growth_medicine_fallback and not (self.growth_sanity and self.expiring_medicine):
            raise ValueError("使用其他有效期理智药需先开启培养理智联动和按需用药。")
        if self.growth_workshop and not (self.base_shift and self.growth_sanity and self.growth_auto_train
                                         and self.growth_expand and self.material_craft):
            raise ValueError("加工站联动需开启基建换班、培养理智联动、自动培养、展开配方和自动合成。")
        if (self.growth_chip_convert or self.growth_book_craft or self.growth_karma) and not self.growth_workshop:
            raise ValueError("芯片转换、技巧概要合成与九色鹿计数须先开启加工站联动。")
        if self.growth_karma_shifts and not self.growth_karma:
            raise ValueError("九色鹿双保底与跨班加工须先开启九色鹿因果与业报。")
        if self.growth_dorms and not self.growth_karma_shifts:
            raise ValueError("多宿舍协同恢复须先开启九色鹿双保底与跨班加工。")
        if self.growth_karma_pad and not (self.growth_karma and self.karma_pad_limit and self.karma_pad_reserves):
            raise ValueError("自动垫刀须开启九色鹿计数，设置每日垫刀上限并明确允许消耗的余料和保留量。")
        if self.growth_staff and not (self.base_shift and self.growth_sanity and self.growth_auto_train):
            raise ValueError("按培养计划排班需开启基建换班、培养理智联动和按总预算培养。")
        if any(len(set(items)) != len(items) for items in (
            self.growth_factories, self.growth_trades, self.growth_products,
        )):
            raise ValueError("培养排产站号和配方各自不得重复。")
        if self.growth_multi:
            if not self.growth_income or not self.growth_factories:
                raise ValueError("多站协同需先开启基建产出联动并明确选择制造站。")
            if self.deliver_orders and not self.growth_trades:
                raise ValueError("多站交付需明确选择贸易站。")
            if self.growth_factory and self.growth_station not in self.growth_factories:
                raise ValueError("双芯片指定站必须在多站制造授权范围内。")
        if self.growth_income:
            if not (self.base_collect and self.growth_sanity and self.growth_resources):
                raise ValueError("按培养缺口安排基建产出需开启基建收菜、资源补缺和培养理智联动。")
            if self.base_drone and not self.drone_limit:
                raise ValueError("按培养缺口加速需明确设置无人机上限。")
        if self.growth_sanity:
            if not (self.sanity_clear and self.material_mode == "growth" and self.growth_resources):
                raise ValueError("按总预算分配理智需开启资源补缺和自动清理智。")
            if self.sanity_stage:
                raise ValueError("按总预算分配理智不能同时指定清理智固定关。")
            if not (self.material_farm or self.growth_red_runs or self.growth_event_runs):
                raise ValueError("请至少授权刷材料、刷红票或刷活动币中的一项。")
        if self.growth_resources and self.material_mode != "growth":
            raise ValueError("资源补缺只适用于培养总预算。")
        if not self.growth_resources and any(
            s.startswith(("CE-", "LS-", "CA-", "PR-")) for s in self.material_stages
        ):
            raise ValueError("资源关需先选择培养总预算并开启资源补缺。")
        if self.growth_auto_train and (
            not self.growth_resources or not (self.operator_training or self.module_training)
        ):
            raise ValueError("按总预算培养需开启资源补缺，并明确授权干员或模组培养。")
        if self.operator_training and not self.training_actions:
            raise ValueError("请明确选择要执行的干员养成项目。")
        if len(set(self.training_actions)) != len(self.training_actions):
            raise ValueError("干员养成项目不能重复。")
        if self.module_training and not self.module_actions:
            raise ValueError("请明确选择模组养成操作。")
        if len(set(self.module_actions)) != len(self.module_actions):
            raise ValueError("模组养成操作不能重复。")
        if len(set(self.module_stage_kinds)) != len(self.module_stage_kinds):
            raise ValueError("模组任务关卡类别不能重复。")
        if len(set(self.module_unlock_kinds)) != len(self.module_unlock_kinds):
            raise ValueError("自动解锁的章节类别不能重复。")
        if not set(self.module_unlock_kinds).issubset(self.module_stage_kinds):
            raise ValueError("自动解锁章节前须先允许导航至相应类别。")
        if not self.module_push and (
            self.module_tutorial or self.module_fixed or self.module_cross_chapter or self.module_unlock_roles
        ):
            raise ValueError("请先允许推进模组前置关卡。")
        if self.module_unlock_roles and (
            not self.module_switch_form or len(set(self.module_unlock_roles)) != len(self.module_unlock_roles)
        ):
            raise ValueError("自动解锁职业需授权切换职业，且职业不可重复。")
        if "MEDIC" in self.module_unlock_roles and not self.module_fixed:
            raise ValueError("解锁医疗阿米娅需允许固定编队作战。")
        if len(set(self.module_stage_pool)) != len(self.module_stage_pool) or any(
            not re.fullmatch(r"S?[0-9]{1,2}-[0-9]{1,3}", s) for s in self.module_stage_pool
        ):
            raise ValueError("模组候选关卡须是互不重复的普通主题曲关卡。")
        if len({(r.module, r.mission) for r in self.module_routes}) != len(self.module_routes):
            raise ValueError("同一模组的同一任务只可指定一个代理关卡。")
        if self.module_substitute == "manual" and not self.module_substitutions:
            raise ValueError("仅手动替换时请至少填写一条替换规则。")
        if self.module_complex and not (self.module_generate and self.module_wave_analysis):
            raise ValueError("复杂关卡作业需要启用本地生成和敌人路线与波次分析。")
        if (self.module_allow_air or self.module_optimize) and not self.module_complex:
            raise ValueError("对空规划和战败优化需先启用复杂关卡作业。")
        if self.module_live and not self.module_complex:
            raise ValueError("实战识别需要启用复杂关卡作业。")
        if self.module_special and not self.module_complex:
            raise ValueError("特殊关卡作业需要启用复杂关卡作业。")
        if self.module_tracking and not self.module_live:
            raise ValueError("敌人实时追踪需要启用实战识别。")
        if (self.module_barless or self.module_moving_camera) and not self.module_tracking:
            raise ValueError("无血条识别和移动镜头追踪需要启用敌人实时追踪。")
        if self.module_camera_calibration and not (self.module_moving_camera and self.module_special):
            raise ValueError("坐标校准需要启用特殊关卡作业和移动镜头追踪。")
        if any((self.module_camera_fractional, self.module_camera_vertical,
                self.module_camera_zoom, self.module_camera_height)) and not self.module_camera_calibration:
            raise ValueError("非整格位移、纵向移动、缩放和格高校正需要先启用移动镜头坐标自动校准。")
        if self.module_pan_deploy and not (self.module_camera_calibration and self.module_live_deploy):
            raise ValueError("镜头移动后部署需要开启坐标校准和动态部署。")
        if self.module_pan_skill and not (self.module_camera_calibration and self.module_live_skill):
            raise ValueError("镜头移动后释放技能需要开启坐标校准和动态技能。")
        if self.module_pan_device and not (self.module_camera_calibration and self.module_mechanism):
            raise ValueError("镜头移动后操作机关需要开启坐标校准和场地机关。")
        if self.module_motion_actions and not (
            self.module_barless and (self.module_reposition or self.module_intercept)
        ):
            raise ValueError("使用无血条轨迹下令需允许识别，并开启动态选位或提前拦截。")
        if (self.module_mechanism or self.module_device_card or self.module_roadblock) and not (
            self.module_special and self.module_live
        ):
            raise ValueError("场地操作需要开启特殊关卡作业和实战画面识别。")
        if self.module_field_terrain and not (self.module_mechanism or self.module_device_card):
            raise ValueError("改变地形或路线需要开启场地机关或装置卡。")
        if self.module_field_supply and not self.module_device_card:
            raise ValueError("使用战中取得的装置卡需要允许装置卡自动部署。")
        if self.module_field_ids:
            from core.automation.module_field_plan import catalog

            allowed = {row["id"] for row in catalog()}
            if len(set(self.module_field_ids)) != len(self.module_field_ids) or not set(self.module_field_ids) <= allowed:
                raise ValueError("指定场地类型必须来自内置操作目录且不能重复。")
        if self.module_field_stages:
            from core.services.combat_stats import levels

            if len(set(self.module_field_stages)) != len(self.module_field_stages) or any(
                code not in levels() for code in self.module_field_stages
            ):
                raise ValueError("场地操作范围请填写不重复的内置关卡编号。")
        if self.module_reposition and not (self.module_tracking and self.module_live_deploy):
            raise ValueError("动态选位需要开启敌人实时追踪和动态部署。")
        if self.module_intercept and not (
            self.module_tracking and (self.module_live_deploy or self.module_live_skill)
        ):
            raise ValueError("漏怪提前拦截需要实时追踪，并允许动态部署或技能调整。")
        if (self.module_live_deploy or self.module_live_skill) and not self.module_live:
            raise ValueError("动态部署和技能调整需要启用实战识别。")
        if self.module_live_skill and self.module_skill_timing == "off":
            raise ValueError("动态技能需要允许主动释放。")
        if self.module_live_rescue and not (self.module_live_deploy or self.module_live_skill):
            raise ValueError("漏怪补救需要允许动态部署或技能调整。")
        if self.module_substitutions or self.module_support_names:
            from core.planners.training import catalog

            rules = [(r.source, r.replacement) for r in self.module_substitutions]
            names = self.module_support_names
            known = {o["name"] for o in catalog()["operators"].values()}
            if len(set(rules)) != len(rules) or any(a == b or a not in known or b not in known for a, b in rules):
                raise ValueError("替换规则需使用图鉴中的不同干员，且组合不可重复。")
            if len(set(names)) != len(names) or any(n not in known or len(n) > 40 for n in names):
                raise ValueError("助战名单需填写图鉴中的完整干员名，且不可重复。")
        if self.module_training and "mission" in self.module_actions and not self.module_routes:
            raise ValueError("请为模组任务指定关卡。")
        if self.material_craft and (
            not self.uses_training()
            or self.material_mode == "modules" and not self.module_expand
            or self.material_mode == "growth" and not self.growth_expand
        ):
            raise ValueError("自动合成需要选择本号培养计划并展开配方。")
        if (self.depot_scan or self.by_demand()) and not self.uses_training() and not self.material_goals:
            raise ValueError("请至少设置一种材料的目标库存。")
        if len({g.name for g in self.material_goals}) != len(self.material_goals):
            raise ValueError("请为每种材料只填写一个目标库存。")
        return self

    @field_validator("material_stage", "sanity_stage")
    @classmethod
    def exact_stage(cls, stage: str) -> str:
        if not re.fullmatch(
            r"(?:[A-Z0-9]{1,8}-[0-9]{1,3}|PR-[A-D]-[12])?", stage, re.IGNORECASE | re.ASCII
        ):
            raise ValueError("请填写单个普通关卡编号，例如 1-7、CE-6 或 PR-A-1。")
        return stage.upper()

    @field_validator("credit_items", "credit_excluded")
    @classmethod
    def exact_names(cls, names: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9·-]{1,24}", name) for name in names):
            raise ValueError("信用商品请逐个填写完整名称，不支持通配符或空白。")
        return list(dict.fromkeys(name.upper() for name in names))


class EventRotationPolicy(BaseModel):
    """Explicit Beijing wall times. A missing calendar never extends spending authority."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    starts_at: str = ""
    stages_end: str = ""
    shop_end: str = ""
    farm_stage: str = Field(default="", max_length=12)
    farm_runs: int = Field(default=0, ge=0, le=50)

    @field_validator("starts_at", "stages_end", "shop_end")
    @classmethod
    def minute(cls, value: str) -> str:
        if value:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
                raise ValueError("请按北京时间填写日期和时分。")
            datetime.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def check_window(self):
        if self.enabled and not (self.starts_at and self.starts_at < self.stages_end <= self.shop_end):
            raise ValueError("活动开始须早于关卡关闭，商店关闭不得早于关卡关闭。")
        if self.enabled and self.farm_runs and not re.fullmatch(r"[A-Z][A-Z0-9]{0,7}-[0-9]{1,3}", self.farm_stage):
            raise ValueError("活动刷材料须指定一个普通区关卡。")
        return self


class RewardEventPolicy(BaseModel):
    """Free mission rewards have a separate deadline and confer no battle or shop rights."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(default="", max_length=64)
    starts_at: str = ""
    ends_at: str = ""

    @field_validator("starts_at", "ends_at")
    @classmethod
    def minute(cls, value: str) -> str:
        return EventRotationPolicy.minute(value)

    def configured(self) -> bool:
        return bool(self.name.strip() and self.starts_at and self.starts_at < self.ends_at)


class AutopilotAccountPolicy(BaseModel):
    enabled: bool = False
    rotate: bool = Field(default=False, strict=True)
    rotation_order: int = Field(default=1, ge=1, le=999, strict=True)
    auto_login: bool = Field(default=False, strict=True)
    launch_instance: bool = Field(default=False, strict=True)
    daily: DailyPolicy = DailyPolicy()
    event_rotation: EventRotationPolicy = EventRotationPolicy()
    reward_event: RewardEventPolicy = RewardEventPolicy()
    reward_claims: list[Literal["signin", "mail", "daily", "weekly", "event"]] = Field(
        default=[], max_length=5,
        description="Opt-in reward pages. Each may be claimed once per game day per server and UID.",
    )
    expected_uid: str = Field(default="", pattern=r"^(?:[0-9]{6,16})?$", description="UID displayed on the game home screen. Required for live actions.")
    event_name: str = Field(default="", max_length=64)
    event_sections: dict[Literal["normal", "ex", "s"], str] = Field(
        default={}, description="Optional exact labels of the activity's stage selection tabs."
    )
    event_stages: list[str] = Field(default=[], max_length=80, description="Ordered allowlist of exact event stage codes, normal difficulty only.")
    copilot_dir: str = Field(default="", description="Local directory of stage-code.json MAA jobs. Empty selects unlocked in-game auto-deploy only.")
    activity_shop_name: str = Field(default="", max_length=64, description="Exact event shop title. Defaults to event_name.")
    max_event_spend: int = Field(default=0, ge=0, le=1000000, description="Maximum event tokens per run. Zero disables spending.")
    max_green_spend: int = Field(default=0, ge=0, le=50000, description="Green certificate cap per game month when cert_rotation is enabled, otherwise per run. Zero disables spending.")
    sss_map: str = Field(default="", max_length=64, description="Exact SSS map for one delegation with two proxy cards.")
    allow_activity_shop: bool = False
    allow_cert_redeem: bool = False
    cert_rotation: bool = Field(
        default=False, strict=True,
        description="Include authorized certificate purchases in daily rotations and enforce per-game-month receipts.",
    )
    allow_sss: bool = False
    allow_event_clear: bool = False
    max_auto_stages_per_day: int = Field(default=2, ge=0, le=20)
    event_clear_mode: Literal["off", "daily_cap", "rush_all"] = "daily_cap"
    event_clear_tiers: list[Literal["normal", "ex", "s"]] = Field(
        default=["normal", "ex"]
    )
    green_cert_mode: Literal["off", "tier1", "tier1_tier2", "all", "custom"] = "tier1_tier2"
    green_cert_reserve: int = Field(default=0, ge=0, le=50000)
    green_cert_max_tier: int = Field(default=3, ge=1, le=3, strict=True)
    green_cert_quantity: Literal["stock", "single"] = "stock"
    green_cert_count_limit: int = Field(default=0, ge=0, le=100, strict=True)
    green_cert_items: list[str] = Field(
        default=[
            "tier1_headhunt",
            "tier1_orundum",
            "tier1_recruit",
            "tier2_headhunt",
            "tier2_orundum",
            "tier2_t3_materials",
        ]
    )
    yellow_cert_mode: Literal["off", "pulls_258"] = "off"
    yellow_cert_reserve: int = Field(default=180, ge=0, le=2000)
    activity_shop_mode: Literal["off", "priority_only", "clear_all", "custom"] = "priority_only"
    activity_shop_items: list[str] = Field(
        default=[
            "headhunt",
            "operator_tokens",
            "module_blocks",
            "t5_materials",
            "t4_materials",
            "t3_materials",
            "lmd_exp_books",
        ]
    )
    activity_shop_t4t5_whitelist: list[str] = Field(
        default=[],
        description="An empty list adds no material-name filter to the T4/T5 redemption preview.",
    )
    activity_shop_names: list[str] = Field(
        default=[], max_length=100, description="Optional exact item names within allowed categories."
    )
    activity_shop_excluded: list[str] = Field(
        default=[], max_length=100, description="Excluded exact item names take precedence over every allowlist."
    )
    post_shop_clear_action: Literal["restore_normal", "keep_farming_event"] = "restore_normal"

    def check_growth_shop(self):
        if not (self.daily.growth_event_items or self.daily.growth_activity and self.daily.growth_event_limit):
            return
        if self.allow_activity_shop and self.activity_shop_mode != "off":
            raise ValueError("专项活动兑换与独立活动商店兑换不能同时开启。")
        excluded = {"".join(unicodedata.normalize("NFKC", name).split()) for name in self.activity_shop_excluded}
        if excluded.intersection(self.daily.growth_event_items):
            raise ValueError("专项兑换商品在活动商店排除名单中，请核对授权。")

    @model_validator(mode="after")
    def check_rewards(self):
        self.check_growth_shop()
        if "event" in self.reward_claims and not self.reward_event.configured():
            raise ValueError("活动领奖须指定活动全名，开始时间须早于领奖截止时间。")
        return self


class AccountConfig(BaseModel):
    id: str = Field(description="Unique slug identifier for this account (ASCII letters/digits/-/_).")
    name: str = Field(min_length=1, max_length=64, description="Display name shown in the UI.")
    server: ServerRegion = ServerRegion.OFFICIAL
    enabled: bool = True
    archived: bool = False
    maa_dir: str | None = Field(
        default=None,
        description="Path to this account's MAA installation directory (containing config/gui.new.json).",
    )
    maa_profile: str | None = Field(
        default=None,
        description="Optional MAA configuration profile name. Defaults to MAA's active profile.",
    )
    maa_export_dir: str | None = Field(
        default=None,
        description="Optional directory watched for MAA exported OperBox/Depot JSON files.",
    )
    emulator: EmulatorConfig = Field(default_factory=EmulatorConfig)
    monthly_card: MonthlyCardConfig = Field(default_factory=MonthlyCardConfig)
    autopilot: AutopilotAccountPolicy = Field(default_factory=AutopilotAccountPolicy)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not ACCOUNT_ID_PATTERN.match(value):
            raise ValueError(
                "account.id must start with an ASCII letter/digit and contain only [a-zA-Z0-9_-]"
            )
        return value


class SafetyConfig(BaseModel):
    read_only_mode: bool = Field(
        default=True,
        description=(
            "Block live first sync, emulator launch, game actions and Windows task changes. "
            "Local imports, settings, audit logs and sandbox tasks remain available."
        ),
    )
    require_dry_run_before_apply: bool = Field(
        default=True, description="Legacy preference. Live game actions always require a fresh confirmed preview."
    )
    allow_spend_currency: bool = Field(
        default=False,
        description="Permit explicitly confirmed event token and certificate exchanges within configured limits.",
    )
    enforce_resolution_check: bool = Field(
        default=True,
        description="Resolution safety setting. Live first sync always requires a 16:9 screen.",
    )
    max_actions_per_run: int = Field(default=20, ge=1, le=200)
    external_lock_paths: list[str] = Field(
        default=[],
        description="Optional lock files checked before live first sync and during Autopilot execution.",
    )


class SchedulerConfig(BaseModel):
    enabled: bool = Field(
        default=False,
        description="Enable Windows Task Scheduler integration. Local sandbox tasks work independently.",
    )
    sandbox_mode: bool = Field(
        default=True,
        description=(
            "Read and write simulated tasks under data_dir without contacting Windows Task "
            "Scheduler. Sandbox tasks never run automatically."
        ),
    )
    windows_task_prefix: str = Field(
        default="ArknightsConsole-",
        description="Task name prefix for this console's scheduled data collection.",
    )
    protected_prefixes: list[str] = Field(
        default=list(DEFAULT_PROTECTED_PREFIXES),
        description="Additional task name prefixes to protect. Built-in protections always apply.",
    )


class RotationConfig(BaseModel):
    """Preferences only. A live grant is transient and never loaded from disk."""

    model_config = ConfigDict(strict=True, extra="forbid")
    times: list[str] = Field(default=[], max_length=6)
    days: int = Field(default=1, ge=1, le=7)
    retry_limit: int = Field(default=1, ge=0, le=3)
    retry_delay_seconds: int = Field(default=15, ge=5, le=120)
    reconnect: bool = False
    restart_crashed: bool = False
    stall_seconds: int = Field(default=60, ge=20, le=300)
    resume_tasks: bool = False

    @field_validator("times")
    @classmethod
    def valid_times(cls, times: list[str]) -> list[str]:
        if len(set(times)) != len(times) or any(
            not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in times
        ):
            raise ValueError("请使用不重复的北京时间，格式为 HH:MM。")
        return sorted(times)


class NotificationConfig(BaseModel):
    """Local desktop delivery only. In-app reporting is always available."""

    model_config = ConfigDict(strict=True, extra="forbid")
    desktop_alerts: bool = False
    desktop_completed: bool = False


class ServerConfig(BaseModel):
    host: str = Field(default="127.0.0.1", description="Bind address. Keep 127.0.0.1 for local-only security.")
    port: int = Field(default=8765, ge=1024, le=65535)
    open_browser: bool = True


class AppConfig(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    data_dir: str = Field(
        default="./data",
        description="Root directory for local account archives, state, logs, and backups.",
    )
    retention_days: int = Field(default=30, ge=1, le=3650)
    demo_mode: bool = False
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    rotation: RotationConfig = Field(default_factory=RotationConfig)
    notifications: NotificationConfig = Field(default_factory=NotificationConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    accounts: list[AccountConfig] = Field(default=[])

    @model_validator(mode="after")
    def validate_unique_account_ids(self) -> AppConfig:
        seen: set[str] = set()
        for acc in self.accounts:
            # Windows account directories are case insensitive.
            if acc.id.casefold() in seen:
                raise ValueError(f"Duplicate account id: {acc.id}")
            seen.add(acc.id.casefold())
        return self

    def resolved_data_dir(self, base_dir: Path | None = None) -> Path:
        raw = Path(self.data_dir)
        if raw.is_absolute():
            return raw
        anchor = base_dir or Path.cwd()
        return (anchor / raw).resolve()

    def active_accounts(self) -> list[AccountConfig]:
        return [a for a in self.accounts if a.enabled and not a.archived]


def resolve_config_path(explicit_path: str | Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser().resolve()
    env_path = os.environ.get("ARK_CONSOLE_CONFIG")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return (Path.cwd() / "config.json").resolve()


def load_config(explicit_path: str | Path | None = None) -> tuple[AppConfig, Path | None]:
    """Load AppConfig from disk, falling back to default demo-ready config if absent."""
    cfg_path = resolve_config_path(explicit_path)
    if not cfg_path.exists():
        return AppConfig(demo_mode=True), None
    raw_text = cfg_path.read_text(encoding="utf-8-sig")
    data = json.loads(raw_text)
    return AppConfig.model_validate(data), cfg_path


def save_config(config: AppConfig, target_path: str | Path | None = None) -> Path:
    """Atomically write config.json and back up the previous version if present."""
    cfg_path = resolve_config_path(target_path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    if cfg_path.exists():
        backup_dir = config.resolved_data_dir(cfg_path.parent) / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(cfg_path, backup_dir / f"config.{stamp}.json")

    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(config.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, cfg_path)
    return cfg_path


def export_json_schema() -> dict:
    """Generate the JSON Schema dictionary for AppConfig."""
    schema = AppConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "Arknights Console Configuration"
    return schema


def _export_config_files() -> None:
    """Generate the public files from model defaults without reading the user's configuration."""
    target = Path(__file__).resolve().parents[1] / "config"
    account = AccountConfig(
        id="main-official", name="示例官服账号", emulator=EmulatorConfig(type=EmulatorType.NONE)
    )
    example = AppConfig(accounts=[account]).model_dump(mode="json")
    files = {
        "config.schema.json": export_json_schema(),
        "config.example.json": {"$schema": "./config.schema.json", **example},
    }
    target.mkdir(exist_ok=True)
    for name, payload in files.items():
        (target / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate public Arknights Console config files.")
    parser.add_argument("--export", action="store_true", help="Refresh the schema and example.")
    if parser.parse_args().export:
        _export_config_files()
    else:
        parser.print_help()
