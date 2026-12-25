from __future__ import annotations

from datetime import date, datetime, timezone


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base


class Stock(Base):
    """台股上市／上櫃／興櫃基本資料表"""

    __tablename__ = "stocks"

    stock_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    market: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # TWSE / TPEx / EMERGING
    industry: Mapped[str] = mapped_column(String(64), default="其他")
    issued_shares: Mapped[int] = mapped_column(BigInteger, default=0)  # 發行股數（千股＝張數）
    capital_billion: Mapped[float] = mapped_column(Float, default=0.0)  # 股本（億元）
    is_attention: Mapped[bool] = mapped_column(Boolean, default=False)  # 注意股
    is_disposition: Mapped[bool] = mapped_column(Boolean, default=False)  # 處置股
    disposition_period: Mapped[str] = mapped_column(String(64), default="")  # 處置期間
    foreign_holding_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 最新外資持股比 (%)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)

    tdcc_chips: Mapped[list[WeeklyTDCCChip]] = relationship(back_populates="stock", cascade="all, delete-orphan")
    daily_prices: Mapped[list[DailyPrice]] = relationship(back_populates="stock", cascade="all, delete-orphan")
    institutional: Mapped[list[DailyInstitutional]] = relationship(back_populates="stock", cascade="all, delete-orphan")
    fundamentals: Mapped[list[Fundamental]] = relationship(back_populates="stock", cascade="all, delete-orphan")
    broker_trades: Mapped[list[BrokerBranchTrade]] = relationship(back_populates="stock", cascade="all, delete-orphan")
    news: Mapped[list[StockNews]] = relationship(back_populates="stock", cascade="all, delete-orphan")


class WeeklyTDCCChip(Base):
    """週頻率 TDCC 集保戶股權分散表（1～15 級距）"""

    __tablename__ = "weekly_tdcc_chips"
    __table_args__ = (
        UniqueConstraint("stock_id", "data_date", "level", name="uq_tdcc_stock_date_level"),
        Index("ix_tdcc_stock_date", "stock_id", "data_date"),
        Index("ix_tdcc_level_date_stock", "level", "data_date", "stock_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(ForeignKey("stocks.stock_id"), nullable=False)
    data_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    level: Mapped[int] = mapped_column(Integer, nullable=False)  # 1 ~ 15
    holders: Mapped[int] = mapped_column(Integer, default=0)  # 人數
    shares: Mapped[int] = mapped_column(BigInteger, default=0)  # 股數（以「股」為單位，需 BIGINT 容納大型權值股）
    ratio_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 佔集保庫存比例 (%)

    stock: Mapped[Stock] = relationship(back_populates="tdcc_chips")


class DailyPrice(Base):
    """日頻率股價 OHLCV、成交額、當沖比例與均線"""

    __tablename__ = "daily_prices"
    __table_args__ = (
        UniqueConstraint("stock_id", "trade_date", name="uq_price_stock_date"),
        Index("ix_price_stock_date", "stock_id", "trade_date"),
        Index("ix_price_date_stock", "trade_date", "stock_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(ForeignKey("stocks.stock_id"), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    change: Mapped[float] = mapped_column(Float, default=0.0)
    change_pct: Mapped[float] = mapped_column(Float, default=0.0)
    volume: Mapped[int] = mapped_column(BigInteger, default=0)  # 張數（千股）
    turnover: Mapped[float] = mapped_column(Float, default=0.0)  # 成交金額（萬元）
    day_trade_ratio: Mapped[float] = mapped_column(Float, default=0.0)  # 當沖比率 (%)
    day_trade_volume: Mapped[int] = mapped_column(Integer, default=0)  # 現股當沖張數
    day_trade_pnl_10k: Mapped[float] = mapped_column(Float, default=0.0)  # 當沖損益（萬元）

    stock: Mapped[Stock] = relationship(back_populates="daily_prices")


class DailyInstitutional(Base):
    """日頻率三大法人買賣超與融資融券（單位：張）"""

    __tablename__ = "daily_institutional"
    __table_args__ = (
        UniqueConstraint("stock_id", "trade_date", name="uq_inst_stock_date"),
        Index("ix_inst_stock_date", "stock_id", "trade_date"),
        Index("ix_inst_date_stock", "trade_date", "stock_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(ForeignKey("stocks.stock_id"), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    foreign_net: Mapped[int] = mapped_column(Integer, default=0)  # 外資買賣超（張）
    trust_net: Mapped[int] = mapped_column(Integer, default=0)  # 投信買賣超（張）
    dealer_net: Mapped[int] = mapped_column(Integer, default=0)  # 自營商買賣超（張）
    total_inst_net: Mapped[int] = mapped_column(Integer, default=0)  # 三大法人合計（張）
    margin_balance: Mapped[int] = mapped_column(Integer, default=0)  # 融資餘額（張）
    margin_change: Mapped[int] = mapped_column(Integer, default=0)  # 融資增減（張）
    short_balance: Mapped[int] = mapped_column(Integer, default=0)  # 融券餘額（張）
    short_change: Mapped[int] = mapped_column(Integer, default=0)  # 融券增減（張）
    sbl_balance: Mapped[int] = mapped_column(Integer, default=0)  # 借券賣出餘額（張）
    sbl_change: Mapped[int] = mapped_column(Integer, default=0)  # 借券賣出變動（張）
    foreign_holding_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 外資持股比例 (%)

    stock: Mapped[Stock] = relationship(back_populates="institutional")


class MarketOverview(Base):
    """每日大盤資訊總覽（加權／櫃買、漲跌家數、三大法人億元、融資融券、台指期、小台散戶多空比）"""

    __tablename__ = "market_overview"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    taiex_close: Mapped[float] = mapped_column(Float, nullable=False)
    taiex_change: Mapped[float] = mapped_column(Float, default=0.0)
    taiex_change_pct: Mapped[float] = mapped_column(Float, default=0.0)
    taiex_volume_billion: Mapped[float] = mapped_column(Float, default=0.0)

    tpex_close: Mapped[float] = mapped_column(Float, nullable=False)
    tpex_change: Mapped[float] = mapped_column(Float, default=0.0)
    tpex_change_pct: Mapped[float] = mapped_column(Float, default=0.0)
    tpex_volume_billion: Mapped[float] = mapped_column(Float, default=0.0)

    advancing_count: Mapped[int] = mapped_column(Integer, default=0)
    declining_count: Mapped[int] = mapped_column(Integer, default=0)
    unchanged_count: Mapped[int] = mapped_column(Integer, default=0)

    foreign_net_billion: Mapped[float] = mapped_column(Float, default=0.0)
    trust_net_billion: Mapped[float] = mapped_column(Float, default=0.0)
    dealer_net_billion: Mapped[float] = mapped_column(Float, default=0.0)

    margin_balance_billion: Mapped[float] = mapped_column(Float, default=0.0)
    margin_change_billion: Mapped[float] = mapped_column(Float, default=0.0)
    short_balance_lots: Mapped[int] = mapped_column(Integer, default=0)
    short_change_lots: Mapped[int] = mapped_column(Integer, default=0)

    tx_foreign_oi_net: Mapped[int] = mapped_column(Integer, default=0)  # 台指期外資未平倉淨口數
    tx_foreign_oi_change: Mapped[int] = mapped_column(Integer, default=0)
    mtx_retail_ratio_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 散戶小台多空比 (%)


class Fundamental(Base):
    """季／月基本面與董監持股指標"""

    __tablename__ = "fundamentals"
    __table_args__ = (
        UniqueConstraint("stock_id", "period", name="uq_fund_stock_period"),
        Index("ix_fund_stock_period", "stock_id", "period"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(ForeignKey("stocks.stock_id"), nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(16), nullable=False)  # 例：2026Q3
    monthly_revenue_million: Mapped[float] = mapped_column(Float, default=0.0)  # 單月營收（百萬元）
    revenue_yoy_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 營收年增率 (%)
    gross_margin_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 毛利率 (%)
    operating_margin_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 營益率 (%)
    net_margin_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 淨利率 (%)
    roe_pct: Mapped[float] = mapped_column(Float, default=0.0)  # ROE (%)
    roa_pct: Mapped[float] = mapped_column(Float, default=0.0)  # ROA (%)
    eps: Mapped[float] = mapped_column(Float, default=0.0)
    pe_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    insider_holding_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 董監持股比例 (%)
    insider_change_pct: Mapped[float] = mapped_column(Float, default=0.0)  # 董監月變動 (%)

    stock: Mapped[Stock] = relationship(back_populates="fundamentals")


class BrokerBranchTrade(Base):
    """券商分點進出日報"""

    __tablename__ = "broker_branch_trades"
    __table_args__ = (Index("ix_broker_stock_date", "stock_id", "trade_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(ForeignKey("stocks.stock_id"), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    broker_code: Mapped[str] = mapped_column(String(16), nullable=False)
    broker_name: Mapped[str] = mapped_column(String(64), nullable=False)
    buy_lots: Mapped[int] = mapped_column(Integer, default=0)
    sell_lots: Mapped[int] = mapped_column(Integer, default=0)
    net_lots: Mapped[int] = mapped_column(Integer, default=0)
    avg_price: Mapped[float] = mapped_column(Float, default=0.0)

    stock: Mapped[Stock] = relationship(back_populates="broker_trades")


class StockNews(Base):
    """個股相關財經新聞"""

    __tablename__ = "stock_news"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(ForeignKey("stocks.stock_id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="財經快訊")
    published_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    url: Mapped[str] = mapped_column(String(512), default="")
    sentiment: Mapped[str] = mapped_column(String(16), default="neutral")  # bullish / neutral / bearish
    summary: Mapped[str] = mapped_column(Text, default="")

    stock: Mapped[Stock] = relationship(back_populates="news")


class AlertRule(Base):
    """到價通知與籌碼異動推播規則（依會員 user_id 帳號隔離）"""

    __tablename__ = "alert_rules"
    __table_args__ = (Index("ix_alert_user_id", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    stock_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    stock_name: Mapped[str] = mapped_column(String(64), default="")
    alert_type: Mapped[str] = mapped_column(String(32), nullable=False)  # price_above / price_below / major_chip_jump
    threshold_value: Mapped[float] = mapped_column(Float, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class DeviceToken(Base):
    """iOS APNs 推播裝置 Token 與通知開關"""

    __tablename__ = "device_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_token: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    platform: Mapped[str] = mapped_column(String(16), default="ios")
    weekly_tdcc_push: Mapped[bool] = mapped_column(Boolean, default=True)
    daily_inst_push: Mapped[bool] = mapped_column(Boolean, default=True)
    price_alert_push: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class TrackedBroker(Base):
    """使用者自訂追蹤的券商分點（依會員 user_id 帳號隔離）"""

    __tablename__ = "tracked_brokers"
    __table_args__ = (
        UniqueConstraint("user_id", "broker_code", name="uq_tracked_broker_user_code"),
        Index("ix_tracked_broker_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    broker_code: Mapped[str] = mapped_column(String(16), nullable=False)
    broker_name: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class User(Base):
    """會員帳號表（支援 Email 註冊登入與 Google OAuth，新註冊一律預設 free 免費版）"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(256), nullable=True)
    auth_provider: Mapped[str] = mapped_column(String(32), default="local")  # local / google
    google_sub: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True, index=True)
    avatar_url: Mapped[str] = mapped_column(String(512), default="")
    plan: Mapped[str] = mapped_column(String(16), default="free")  # free（預設）/ vip（總管審批或商用上架核發）
    approval_status: Mapped[str] = mapped_column(String(24), default="pending")  # pending / approved / rejected
    vip_source: Mapped[str] = mapped_column(String(32), default="")  # "" / admin_approved / paid
    vip_approved_by: Mapped[str] = mapped_column(String(255), default="")
    vip_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    admin_note: Mapped[str] = mapped_column(String(255), default="")
    watchlist_json: Mapped[str] = mapped_column(Text, default="")
    preferences_json: Mapped[str] = mapped_column(Text, default="")
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    email_verify_code_hash: Mapped[str] = mapped_column(String(128), default="")
    email_verify_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_verify_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_verify_attempts: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    last_login_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class SystemConfig(Base):
    """全站可調系統設定（例如超級總管後台配置的免費會員開放權限）"""

    __tablename__ = "system_configs"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_by: Mapped[str] = mapped_column(String(255), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class DailyGovBank(Base):
    """八大公股行庫（官股）每日個股買賣超金額（單位：萬元）與估算張數"""

    __tablename__ = "daily_gov_bank"
    __table_args__ = (
        UniqueConstraint("stock_id", "trade_date", name="uq_gov_bank_stock_date"),
        Index("ix_gov_bank_date", "trade_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    stock_name: Mapped[str] = mapped_column(String(64), default="")
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    net_amount_10k: Mapped[float] = mapped_column(Float, default=0.0)  # 八大行庫合計買賣超金額（萬元）
    net_lots: Mapped[int] = mapped_column(Integer, default=0)  # 依當日收盤價換算之買賣超張數


class StockFundamentalHistory(Base):
    """個股真實基本面歷史落地表（月營收／季獲利／歷年股利，供跨重啟保存與外部 403 備援）"""

    __tablename__ = "stock_fundamental_history"
    __table_args__ = (
        UniqueConstraint("stock_id", "kind", name="uq_fund_hist_stock_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stock_id: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # revenue / earnings / dividends
    source: Mapped[str] = mapped_column(String(32), default="finmind")
    payload_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)
