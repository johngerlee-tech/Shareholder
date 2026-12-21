from __future__ import annotations

from collections.abc import Generator
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from config import get_settings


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

    # PostgreSQL / SQLite 平滑升級既有資料表欄位（不影響既有資料）
    new_columns = [
        ("stocks", "disposition_period", "VARCHAR(64) DEFAULT ''"),
        ("stocks", "foreign_holding_pct", "DOUBLE PRECISION DEFAULT 0"),
        ("daily_prices", "day_trade_volume", "INTEGER DEFAULT 0"),
        ("daily_prices", "day_trade_pnl_10k", "DOUBLE PRECISION DEFAULT 0"),
        ("daily_institutional", "sbl_balance", "INTEGER DEFAULT 0"),
        ("daily_institutional", "sbl_change", "INTEGER DEFAULT 0"),
        ("daily_institutional", "foreign_holding_pct", "DOUBLE PRECISION DEFAULT 0"),
    ]
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE stocks ALTER COLUMN issued_shares TYPE BIGINT"))
            conn.execute(text("ALTER TABLE weekly_tdcc_chips ALTER COLUMN shares TYPE BIGINT"))
            conn.execute(text("ALTER TABLE daily_prices ALTER COLUMN volume TYPE BIGINT"))
            for tbl, col, col_def in new_columns:
                conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col} {col_def}"))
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
