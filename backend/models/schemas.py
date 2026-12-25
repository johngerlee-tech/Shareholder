from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = "ok"
    app_name: str
    version: str
    pwa_version: str = ""
    latest_trade_date: date | None = None
    latest_tdcc_date: date | None = None
    stock_count: int = 0


class FundamentalDTO(BaseModel):
    period: str
    monthly_revenue_million: float
    revenue_yoy_pct: float
    gross_margin_pct: float
    operating_margin_pct: float
    net_margin_pct: float
    roe_pct: float
    roa_pct: float
    eps: float
    pe_ratio: float
    insider_holding_pct: float
    insider_change_pct: float


class ChipSummaryDTO(BaseModel):
    data_date: date
    major_threshold_lots: int
    minor_threshold_lots: int
    major_ratio_pct: float
    major_ratio_wow: float
    major_holders: int
    major_holders_wow: int
    minor_ratio_pct: float
    minor_ratio_wow: float
    minor_holders: int
    minor_holders_wow: int
    consecutive_major_up_weeks: int = 0
    consecutive_minor_down_weeks: int = 0


class TDCCLevelDTO(BaseModel):
    level: int
    label: str
    holders: int
    shares: int
    ratio_pct: float
    is_major: bool
    is_minor: bool


class StockSummaryDTO(BaseModel):
    stock_id: str
    name: str
    market: str
    industry: str
    capital_billion: float
    is_attention: bool
    is_disposition: bool
    price: float
    change: float
    change_pct: float
    volume: int
    sparkline: list[float] = Field(default_factory=list)
    chip_summary: ChipSummaryDTO | None = None
    fundamental: FundamentalDTO | None = None


class MarketOverviewDTO(BaseModel):
    trade_date: date
    tdcc_data_date: date | None = None
    taiex_close: float
    taiex_change: float
    taiex_change_pct: float
    taiex_volume_billion: float
    tpex_close: float
    tpex_change: float
    tpex_change_pct: float
    tpex_volume_billion: float
    advancing_count: int
    declining_count: int
    unchanged_count: int
    foreign_net_billion: float
    trust_net_billion: float
    dealer_net_billion: float
    margin_balance_billion: float
    margin_change_billion: float
    short_balance_lots: int
    short_change_lots: int
    tx_foreign_oi_net: int
    tx_foreign_oi_change: int
    mtx_retail_ratio_pct: float


class RankingItemDTO(BaseModel):
    rank: int
    stock_id: str
    name: str
    market: str
    price: float
    prev_close: float = 0.0
    change: float
    change_pct: float
    volume: int
    is_attention: bool
    is_disposition: bool
    primary_label: str
    primary_value: float
    primary_display: str
    secondary_label: str
    secondary_value: float
    secondary_display: str
    target_tab: Literal["chips", "technical", "fundamental"] = "chips"
    sparkline: list[float] = Field(default_factory=list)


class RankingResponseDTO(BaseModel):
    market: str
    dimension: str
    period_days: int
    data_date: date | None
    date_label: str
    total_count: int
    items: list[RankingItemDTO]


class AlignedChartPointDTO(BaseModel):
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    ma5: float | None = None
    ma20: float | None = None
    tdcc_date: date | None = None
    major_ratio_pct: float | None = None
    minor_ratio_pct: float | None = None
    foreign_net: int = 0
    trust_net: int = 0
    dealer_net: int = 0


class SupportResistanceDTO(BaseModel):
    support_price: float
    resistance_price: float
    pivot_price: float


class AlignedChartResponseDTO(BaseModel):
    stock_id: str
    major_threshold_lots: int
    minor_threshold_lots: int
    latest_trade_date: date | None
    latest_tdcc_date: date | None
    key_levels: SupportResistanceDTO | None
    points: list[AlignedChartPointDTO]


class WeeklyChipHistoryPointDTO(BaseModel):
    data_date: date
    major_ratio_pct: float
    major_holders: int
    minor_ratio_pct: float
    minor_holders: int
    total_holders: int


class StockChipDetailDTO(BaseModel):
    stock_id: str
    major_threshold_lots: int
    minor_threshold_lots: int
    summary: ChipSummaryDTO | None
    levels: list[TDCCLevelDTO]
    history: list[WeeklyChipHistoryPointDTO]


class DailyInstitutionalDTO(BaseModel):
    trade_date: date
    foreign_net: int
    trust_net: int
    dealer_net: int
    total_inst_net: int
    margin_balance: int
    margin_change: int
    short_balance: int
    short_change: int


class BrokerBranchDTO(BaseModel):
    broker_code: str
    broker_name: str
    buy_lots: int
    sell_lots: int
    net_lots: int
    avg_price: float
    is_tracked: bool = False


class StockNewsDTO(BaseModel):
    id: int
    title: str
    source: str
    published_at: datetime
    url: str
    sentiment: str
    summary: str


class StockDetailResponseDTO(BaseModel):
    stock: StockSummaryDTO
    key_levels: SupportResistanceDTO | None
    latest_institutional: DailyInstitutionalDTO | None
    top_buy_brokers: list[BrokerBranchDTO]
    top_sell_brokers: list[BrokerBranchDTO]
    news: list[StockNewsDTO]


class StrategyPresetDTO(BaseModel):
    id: str
    name: str
    subtitle: str
    description: str
    is_vip_only: bool
    tags: list[str]
    match_count: int = 0


class StrategyScreenRequest(BaseModel):
    preset_id: str | None = None
    market: str = "ALL"
    major_threshold_lots: int = 1000
    min_major_wow_pct: float = 0.0
    min_major_up_weeks: int = 0
    require_minor_down: bool = False
    require_insider_stable: bool = False
    min_insider_pct: float = 0.0
    min_inst_5d_net: int = 0
    min_foreign_trust_buy_days: int = 0
    require_margin_up: bool = False
    exclude_low_volume: bool = True
    min_volume_lots: int = 300


class StrategyMatchedStockDTO(BaseModel):
    stock_id: str
    name: str
    market: str
    industry: str
    price: float
    change_pct: float
    volume: int
    major_ratio_pct: float
    major_ratio_wow: float
    minor_ratio_wow: float
    inst_5d_net: int
    foreign_trust_buy_days: int
    insider_holding_pct: float
    matched_reasons: list[str]


class StrategyScreenResponseDTO(BaseModel):
    preset_id: str | None
    trade_date: date | None
    tdcc_date: date | None
    total_matched: int
    items: list[StrategyMatchedStockDTO]


class AlertRuleCreate(BaseModel):
    stock_id: str
    stock_name: str = ""
    alert_type: Literal["price_above", "price_below", "major_chip_jump"]
    threshold_value: float
    is_enabled: bool = True


class AlertRuleDTO(BaseModel):
    id: int
    stock_id: str
    stock_name: str
    alert_type: str
    threshold_value: float
    is_enabled: bool
    created_at: datetime


class APNsRegisterRequest(BaseModel):
    device_token: str
    platform: str = "ios"
    weekly_tdcc_push: bool = True
    daily_inst_push: bool = True
    price_alert_push: bool = True


class TrackedBrokerCreate(BaseModel):
    broker_code: str
    broker_name: str
    note: str = ""


class TrackedBrokerDTO(BaseModel):
    id: int
    broker_code: str
    broker_name: str
    note: str
    created_at: datetime
