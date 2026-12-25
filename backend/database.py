from __future__ import annotations

import logging
from collections.abc import Generator
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _build_engine():
    settings = get_settings()
    db_url = settings.resolved_database_url
    connect_args = {}
    if db_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    return create_engine(
        db_url,
        connect_args=connect_args,
        pool_pre_ping=True,
    )


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, class_=Session)


def init_db() -> None:
    # 確保所有 ORM 模型皆已註冊至 Base.metadata
    from models import entities  # noqa: F401

    Base.metadata.create_all(bind=engine)

    # PostgreSQL / SQLite 平滑升級既有資料表欄位（僅在欄位型別／存在性確實不同時才執行 ALTER，避免滾動部署死鎖！）
    bigint_targets = [
        ("stocks", "issued_shares"),
        ("weekly_tdcc_chips", "shares"),
        ("daily_prices", "volume"),
    ]
    new_columns = [
        ("stocks", "disposition_period", "VARCHAR(64) DEFAULT ''"),
        ("stocks", "foreign_holding_pct", "DOUBLE PRECISION DEFAULT 0"),
        ("daily_prices", "day_trade_volume", "INTEGER DEFAULT 0"),
        ("daily_prices", "day_trade_pnl_10k", "DOUBLE PRECISION DEFAULT 0"),
        ("daily_institutional", "sbl_balance", "INTEGER DEFAULT 0"),
        ("daily_institutional", "sbl_change", "INTEGER DEFAULT 0"),
        ("daily_institutional", "foreign_holding_pct", "DOUBLE PRECISION DEFAULT 0"),
        ("users", "approval_status", "VARCHAR(24) DEFAULT 'pending'"),
        ("users", "vip_source", "VARCHAR(32) DEFAULT ''"),
        ("users", "vip_approved_by", "VARCHAR(255) DEFAULT ''"),
        ("users", "vip_approved_at", "TIMESTAMP"),
        ("users", "admin_note", "VARCHAR(255) DEFAULT ''"),
        ("users", "preferences_json", "TEXT DEFAULT ''"),
        ("users", "email_verified", "BOOLEAN DEFAULT TRUE"),
        ("users", "email_verify_code_hash", "VARCHAR(128) DEFAULT ''"),
        ("users", "email_verify_expires_at", "TIMESTAMP"),
        ("users", "email_verify_sent_at", "TIMESTAMP"),
        ("users", "email_verify_attempts", "INTEGER DEFAULT 0"),
        ("alert_rules", "user_id", "INTEGER"),
        ("tracked_brokers", "user_id", "INTEGER"),
    ]
    composite_indexes = [
        ("ix_tdcc_level_date_stock", "weekly_tdcc_chips", "level, data_date, stock_id"),
        ("ix_price_date_stock", "daily_prices", "trade_date, stock_id"),
        ("ix_inst_date_stock", "daily_institutional", "trade_date, stock_id"),
        ("ix_fund_stock_period", "fundamentals", "stock_id, period"),
        ("ix_alert_user_id", "alert_rules", "user_id"),
        ("ix_tracked_broker_user_id", "tracked_brokers", "user_id"),
    ]
    if engine.dialect.name == "postgresql":
        # 先以唯讀查詢 information_schema 檢查目前結構（不取得任何表級排他鎖）
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT table_name, column_name, data_type "
                    "FROM information_schema.columns "
                    "WHERE table_schema = 'public'"
                )
            ).fetchall()
            idx_rows = conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            ).fetchall()
            con_rows = conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'tracked_brokers'::regclass"
                )
            ).fetchall()
        col_types = {(r[0], r[1]): str(r[2]).lower() for r in rows}
        existing_indexes = {str(r[0]) for r in idx_rows}
        tb_constraints = {str(r[0]) for r in con_rows}

        # 每條真正需要的 DDL 獨立短交易＋lock_timeout，徹底杜絕零停機滾動部署 AccessExclusiveLock Deadlock
        for tbl, col in bigint_targets:
            cur_type = col_types.get((tbl, col))
            if cur_type and cur_type != "bigint":
                try:
                    with engine.begin() as conn:
                        conn.execute(text("SET LOCAL lock_timeout = '4s'"))
                        conn.execute(text(f"ALTER TABLE {tbl} ALTER COLUMN {col} TYPE BIGINT"))
                except Exception as exc:
                    logger.warning("Skipped non-fatal BIGINT alter on %s.%s: %s", tbl, col, exc)

        for tbl, col, col_def in new_columns:
            if (tbl, col) not in col_types:
                try:
                    with engine.begin() as conn:
                        conn.execute(text("SET LOCAL lock_timeout = '4s'"))
                        conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col} {col_def}"))
                except Exception as exc:
                    logger.warning("Skipped non-fatal ADD COLUMN %s.%s: %s", tbl, col, exc)

        # 解除舊版 tracked_brokers.broker_code 全域唯一鍵，改為 (user_id, broker_code) 複合唯一鍵
        if "tracked_brokers_broker_code_key" in tb_constraints:
            try:
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL lock_timeout = '4s'"))
                    conn.execute(text("ALTER TABLE tracked_brokers DROP CONSTRAINT IF EXISTS tracked_brokers_broker_code_key"))
            except Exception as exc:
                logger.warning("Skipped dropping old tracked_brokers unique constraint: %s", exc)
        if "uq_tracked_broker_user_code" not in existing_indexes:
            try:
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL lock_timeout = '4s'"))
                    conn.execute(
                        text(
                            "CREATE UNIQUE INDEX IF NOT EXISTS uq_tracked_broker_user_code "
                            "ON tracked_brokers (user_id, broker_code)"
                        )
                    )
            except Exception as exc:
                logger.warning("Skipped creating uq_tracked_broker_user_code: %s", exc)

        # 補建複合查詢索引（排行／策略／最新價格查詢毫秒級加速）
        for idx_name, tbl, cols in composite_indexes:
            if idx_name not in existing_indexes:
                try:
                    with engine.begin() as conn:
                        conn.execute(text("SET LOCAL lock_timeout = '4s'"))
                        conn.execute(text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl} ({cols})"))
                except Exception as exc:
                    logger.warning("Skipped non-fatal CREATE INDEX %s: %s", idx_name, exc)
    elif engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            for tbl, col, col_def in new_columns:
                existing_cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({tbl})")).fetchall()}
                if col not in existing_cols:
                    sqlite_def = col_def.replace("DOUBLE PRECISION", "REAL")
                    conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN {col} {sqlite_def}"))
            for idx_name, tbl, cols in composite_indexes:
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl} ({cols})"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
