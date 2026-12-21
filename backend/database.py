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

    # PostgreSQL 升級既有資料表的大整數欄位（避免既有 INT4 無法容納大型股數）
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE stocks ALTER COLUMN issued_shares TYPE BIGINT"))
            conn.execute(text("ALTER TABLE weekly_tdcc_chips ALTER COLUMN shares TYPE BIGINT"))
            conn.execute(text("ALTER TABLE daily_prices ALTER COLUMN volume TYPE BIGINT"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
