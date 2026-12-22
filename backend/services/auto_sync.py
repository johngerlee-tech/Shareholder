from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from sqlalchemy import func

from database import SessionLocal
from models.entities import DailyPrice
from scrapers.phase2_scraper import (
    sync_twse_day_trading,
    sync_twse_foreign_holdings,
    sync_twse_margin_trading,
    sync_twse_sbl,
    sync_warnings_and_dispositions,
)
from scrapers.tdcc_scraper import sync_tdcc_weekly_data
from scrapers.twse_tpex_scraper import (
    sync_tpex_daily_prices,
    sync_twse_daily_prices,
    sync_twse_institutional,
)
from services.cache import cache_service
from services.chip_engine import compute_rankings

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))

_CATCHUP_LOCK = threading.Lock()
_CATCHUP_RUNNING = False
_LAST_CATCHUP_ATTEMPT = 0.0
_CATCHUP_COOLDOWN_SEC = 900  # 15 分鐘內不重複自動補更


def warm_ranking_cache() -> int:
    """ETL 完成後預先計算並快取常用排行快照（手機查詢直接 < 30ms 秒開）"""
    db = SessionLocal()
    warmed = 0
    try:
        for dim in ("tdcc_major", "foreign_net", "trust_net", "institutional", "day_trade", "volume_surge", "margin_change"):
            compute_rankings(db, market="ALL", dimension=dim, period_days=5, limit=50)
            warmed += 1
        logger.info("Warmed %d ranking cache snapshots", warmed)
    except Exception:
        logger.exception("Failed warming ranking cache")
    finally:
        db.close()
    return warmed


def _run_catchup_worker(include_tdcc: bool = False) -> None:
    global _CATCHUP_RUNNING
    try:
        db = SessionLocal()
        try:
            logger.info("Auto-catchup ETL started (include_tdcc=%s)", include_tdcc)
            sync_twse_daily_prices(db)
            sync_tpex_daily_prices(db)
            sync_twse_institutional(db)
            sync_twse_margin_trading(db)
            sync_twse_day_trading(db)
            sync_twse_sbl(db)
            sync_twse_foreign_holdings(db)
            sync_warnings_and_dispositions(db)
            if include_tdcc:
                sync_tdcc_weekly_data(db)
            cache_service.clear()
        finally:
            db.close()
        warm_ranking_cache()
        logger.info("Auto-catchup ETL finished")
    except Exception:
        logger.exception("Auto-catchup ETL worker failed")
    finally:
        with _CATCHUP_LOCK:
            _CATCHUP_RUNNING = False


def maybe_trigger_daily_catchup(include_tdcc: bool = False, force: bool = False) -> bool:
    """
    盤後智慧過期自動補更（Auto-Catchup）：
    若已過台北時間週一～五 14:45，且資料庫 latest_trade_date 仍落後今日（或資料庫全空），
    自動於背景非同步執行一次當日盤後全量同步，避免因排程未跑而停留在昨天！
    """
    global _CATCHUP_RUNNING, _LAST_CATCHUP_ATTEMPT
    now_ts = time.time()
    now_tw = datetime.now(TAIPEI_TZ)

    with _CATCHUP_LOCK:
        if _CATCHUP_RUNNING:
            return False
        if not force and (now_ts - _LAST_CATCHUP_ATTEMPT) < _CATCHUP_COOLDOWN_SEC:
            return False

        # 檢查是否需要補更
        need_sync = force
        if not need_sync:
            db = SessionLocal()
            try:
                latest_d = db.query(func.max(DailyPrice.trade_date)).scalar()
            finally:
                db.close()

            if latest_d is None:
                need_sync = True
            elif now_tw.weekday() < 5:
                after_close = (now_tw.hour > 14) or (now_tw.hour == 14 and now_tw.minute >= 45)
                if after_close and latest_d < now_tw.date():
                    need_sync = True

        if not need_sync:
            return False

        _CATCHUP_RUNNING = True
        _LAST_CATCHUP_ATTEMPT = now_ts

    t = threading.Thread(target=_run_catchup_worker, kwargs={"include_tdcc": include_tdcc}, daemon=True)
    t.start()
    return True
