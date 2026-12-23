from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from sqlalchemy import func

from database import SessionLocal
from models.entities import DailyInstitutional, DailyPrice, WeeklyTDCCChip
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
    sync_tpex_institutional,
    sync_tpex_margin_trading,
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
_CATCHUP_COOLDOWN_SEC = 600  # 10 分鐘內不重複自動補更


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


def _safe_run(label: str, fn, *args, **kwargs) -> None:
    try:
        res = fn(*args, **kwargs)
        logger.info("Auto-catchup [%s] -> %s", label, res)
    except Exception:
        logger.exception("Auto-catchup [%s] failed", label)


def _run_catchup_worker(
    sync_prices: bool = True,
    sync_inst: bool = True,
    sync_margin: bool = True,
    include_tdcc: bool = False,
) -> None:
    global _CATCHUP_RUNNING
    try:
        db = SessionLocal()
        try:
            logger.info(
                "Auto-catchup ETL started (prices=%s, inst=%s, margin=%s, tdcc=%s)",
                sync_prices, sync_inst, sync_margin, include_tdcc,
            )
            if sync_prices:
                _safe_run("twse_prices", sync_twse_daily_prices, db)
                _safe_run("tpex_prices", sync_tpex_daily_prices, db)
            if sync_inst:
                _safe_run("twse_inst", sync_twse_institutional, db)
                _safe_run("tpex_inst", sync_tpex_institutional, db)
                _safe_run("day_trade", sync_twse_day_trading, db)
                _safe_run("qfiis", sync_twse_foreign_holdings, db)
                _safe_run("warnings", sync_warnings_and_dispositions, db)
            if sync_margin:
                _safe_run("twse_margin", sync_twse_margin_trading, db)
                _safe_run("tpex_margin", sync_tpex_margin_trading, db)
                _safe_run("sbl", sync_twse_sbl, db)
            if include_tdcc:
                _safe_run("tdcc", sync_tdcc_weekly_data, db)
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
    分階段智慧過期自動補更（Auto-Catchup）：
    針對交易所不同資料公布時段獨立檢查完整性，杜絕「14:45 抓完收盤價後就不再抓三大法人／當沖／融資融券／集保」的問題：
    1) 收盤行情（MI_INDEX + TPEx）：週一～五 14:35 後若落後今日（或資料庫空）即補抓
    2) 三大法人＋當沖＋外資持股＋注意處置：週一～五 15:35 後若最新交易日法人筆數 < 200 或當沖筆數 < 50 即補抓
    3) 融資融券＋借券：週一～五 21:00 後若最新交易日融資筆數 < 200 即補抓
    4) TDCC 週集保：只要資料庫無集保資料，或距離上次集保日期 >= 7 天（含週末），立即補抓！
    """
    global _CATCHUP_RUNNING, _LAST_CATCHUP_ATTEMPT
    now_ts = time.time()
    now_tw = datetime.now(TAIPEI_TZ)
    hm = now_tw.hour * 100 + now_tw.minute

    with _CATCHUP_LOCK:
        if _CATCHUP_RUNNING:
            return False
        if not force and (now_ts - _LAST_CATCHUP_ATTEMPT) < _CATCHUP_COOLDOWN_SEC:
            return False

        need_prices = force
        need_inst = force
        need_margin = force
        need_tdcc = include_tdcc or force

        if not force:
            db = SessionLocal()
            try:
                latest_price_d = db.query(func.max(DailyPrice.trade_date)).scalar()
                latest_tdcc_d = db.query(func.max(WeeklyTDCCChip.data_date)).scalar()

                if latest_price_d is None:
                    need_prices = True
                    need_inst = True
                    need_margin = True
                else:
                    if now_tw.weekday() < 5 and hm >= 1435 and latest_price_d < now_tw.date():
                        need_prices = True

                    # 檢查最新收盤日是否已完整同步三大法人／當沖／融資融券
                    is_today_price = latest_price_d == now_tw.date()
                    inst_cnt = (
                        db.query(DailyInstitutional)
                        .filter(DailyInstitutional.trade_date == latest_price_d)
                        .count()
                    )
                    dt_cnt = (
                        db.query(DailyPrice)
                        .filter(DailyPrice.trade_date == latest_price_d, DailyPrice.day_trade_ratio > 0)
                        .count()
                    )
                    margin_cnt = (
                        db.query(DailyInstitutional)
                        .filter(
                            DailyInstitutional.trade_date == latest_price_d,
                            DailyInstitutional.margin_balance > 0,
                        )
                        .count()
                    )

                    # 若為今天行情，需待 15:35 後才要求三大法人／當沖、21:00 後才要求融資；
                    # 若是過去交易日仍缺資料，隨時直接補齊！
                    if (not is_today_price or hm >= 1535) and (inst_cnt < 200 or dt_cnt < 50):
                        need_inst = True
                    if (not is_today_price or hm >= 2100) and margin_cnt < 200:
                        need_margin = True

                # TDCC 集保表若全空或超過 7 天沒更新，隨時背景補齊
                if latest_tdcc_d is None or (now_tw.date() - latest_tdcc_d).days >= 7:
                    need_tdcc = True
            finally:
                db.close()

        if not (need_prices or need_inst or need_margin or need_tdcc):
            return False

        _CATCHUP_RUNNING = True
        _LAST_CATCHUP_ATTEMPT = now_ts

    t = threading.Thread(
        target=_run_catchup_worker,
        kwargs={
            "sync_prices": need_prices,
            "sync_inst": need_inst,
            "sync_margin": need_margin,
            "include_tdcc": need_tdcc,
        },
        daemon=True,
    )
    t.start()
    return True
