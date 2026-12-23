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
        col_types = {(r[0], r[1]): str(r[2]).lower() for r in rows}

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
    elif engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            for tbl, col, col_def in new_columns:
                existing_cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({tbl})")).fetchall()}
                if col not in existing_cols:
                    sqlite_def = col_def.replace("DOUBLE PRECISION", "REAL")
                    conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN {col} {sqlite_def}"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
