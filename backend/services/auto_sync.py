from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
# pyrefly: ignore[missing-import]
from sqlalchemy import func

from database import SessionLocal
from models.entities import (
    DailyGovBank,
    DailyInstitutional,
    DailyPrice,
    Fundamental,
    MarketOverview,
    Stock,
    SystemConfig,
    WeeklyTDCCChip,
)
from scrapers.gov_major_scraper import backfill_gov_bank_20d, sync_gov_bank_day
from scrapers.phase2_scraper import (
    sync_twse_day_trading,
    sync_twse_foreign_holdings,
    sync_twse_margin_trading,
    sync_twse_sbl,
    sync_warnings_and_dispositions,
)
from scrapers.route1_official_scraper import (
    sync_official_fundamentals,
    sync_taifex_futures_chips,
    sync_tpex_emerging_prices,
)
from scrapers.tdcc_scraper import (
    sync_tdcc_major_history_from_bundle,
    sync_tdcc_major_history_from_norway,
    sync_tdcc_weekly_data,
)
from scrapers.twse_tpex_scraper import (
    sync_tpex_daily_prices,
    sync_tpex_institutional,
    sync_tpex_margin_trading,
    sync_twse_daily_prices,
    sync_twse_institutional,
)
from services.cache import cache_service
from services.chip_engine import compute_rankings
from services.history_sync import backfill_institutional_20d, backfill_prev_week_tdcc_top_stocks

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
        for dim in ("tdcc_major", "foreign_net", "trust_net", "gov_bank_net", "major_broker_net", "day_trade", "volume_surge", "margin_change"):
            periods = (1, 5, 20) if dim in ("foreign_net", "trust_net", "gov_bank_net") else (5,)
            for p in periods:
                compute_rankings(db, market="ALL", dimension=dim, period_days=p, limit=50)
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
    sync_inst_20d: bool = False,
    sync_gov_bank: bool = False,
    sync_margin: bool = True,
    include_tdcc: bool = False,
    sync_emerging: bool = False,
    sync_taifex: bool = False,
    sync_fundamentals: bool = False,
) -> None:
    global _CATCHUP_RUNNING
    try:
        db = SessionLocal()
        try:
            logger.info(
                "Auto-catchup ETL started (prices=%s, inst=%s, inst20d=%s, gov=%s, margin=%s, tdcc=%s, emg=%s, taifex=%s, fund=%s)",
                sync_prices, sync_inst, sync_inst_20d, sync_gov_bank, sync_margin, include_tdcc, sync_emerging, sync_taifex, sync_fundamentals,
            )
            if sync_prices:
                _safe_run("twse_prices", sync_twse_daily_prices, db)
                _safe_run("tpex_prices", sync_tpex_daily_prices, db)
            if sync_prices or sync_emerging:
                _safe_run("tpex_emerging", sync_tpex_emerging_prices, db)
            if sync_inst:
                _safe_run("twse_inst", sync_twse_institutional, db)
                _safe_run("tpex_inst", sync_tpex_institutional, db)
                _safe_run("day_trade", sync_twse_day_trading, db)
                _safe_run("qfiis", sync_twse_foreign_holdings, db)
                _safe_run("warnings", sync_warnings_and_dispositions, db)
            if sync_inst_20d:
                _safe_run("inst_20d_backfill", backfill_institutional_20d, db, 20)
            if sync_inst or sync_gov_bank:
                _safe_run("gov_bank_20d", backfill_gov_bank_20d, db, 20)
            if sync_inst or sync_taifex:
                _safe_run("taifex_futures", sync_taifex_futures_chips, db)
            if sync_margin:
                _safe_run("twse_margin", sync_twse_margin_trading, db)
                _safe_run("tpex_margin", sync_tpex_margin_trading, db)
                _safe_run("sbl", sync_twse_sbl, db)
            if include_tdcc:
                _safe_run("tdcc", sync_tdcc_weekly_data, db)
                _safe_run("tdcc_bundle_1000", sync_tdcc_major_history_from_bundle, db, 6)
                _safe_run("tdcc_norway_1000", sync_tdcc_major_history_from_norway, db, 4)
                _safe_run("tdcc_prev_week", backfill_prev_week_tdcc_top_stocks, db, 160)
            if sync_fundamentals:
                _safe_run("official_fundamentals", sync_official_fundamentals, db)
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
    針對交易所不同資料公布時段獨立檢查完整性：
    1) 收盤行情（MI_INDEX + TPEx + 興櫃）：週一～五 14:35 後若落後今日即補抓；若資料庫尚無興櫃股則隨時補抓
    2) 三大法人＋當沖＋外資持股＋注意處置＋期交所期貨籌碼：週一～五 15:35 後若缺資料即補抓
    3) 融資融券＋借券：週一～五 21:00 後若最新交易日融資筆數 < 200 即補抓
    4) TDCC 週集保：無資料或距上次 >= 7 天即補抓
    5) 全市場官方基本面（月營收／三率／ROE／EPS／PE／董監持股）：若不足 500 檔立即補抓！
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
        need_inst_20d = force
        need_gov_bank = force
        need_margin = force
        need_tdcc = include_tdcc or force
        need_emerging = force
        need_taifex = force
        need_fundamentals = force

        if not force:
            db = SessionLocal()
            try:
                latest_price_d = db.query(func.max(DailyPrice.trade_date)).scalar()
                latest_tdcc_d = db.query(func.max(WeeklyTDCCChip.data_date)).scalar()
                emg_cnt = db.query(Stock).filter(Stock.market == "EMERGING").count()
                fund_cnt = db.query(Fundamental).count()
                latest_ov = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()

                if latest_price_d is None:
                    need_prices = True
                    need_inst = True
                    need_inst_20d = True
                    need_gov_bank = True
                    need_margin = True
                    need_emerging = True
                    need_taifex = True
                    need_fundamentals = True
                else:
                    if now_tw.weekday() < 5 and hm >= 1435 and latest_price_d < now_tw.date():
                        need_prices = True
                    if emg_cnt < 50:
                        need_emerging = True

                    is_today_price = latest_price_d == now_tw.date()
                    inst_cnt = (
                        db.query(DailyInstitutional)
                        .filter(DailyInstitutional.trade_date == latest_price_d)
                        .count()
                    )
                    # 檢查是否已具備近 20 個完整全市場法人交易日（單日 >= 700 檔，涵蓋上市+上櫃）
                    complete_inst_days = (
                        db.query(DailyInstitutional.trade_date)
                        .group_by(DailyInstitutional.trade_date)
                        .having(func.count(DailyInstitutional.stock_id) >= 700)
                        .count()
                    )
                    if complete_inst_days < 20:
                        need_inst_20d = True

                    # 檢查八大官股是否已具備近 20 個完整交易日且涵蓋最新交易日
                    gov_complete_days = (
                        db.query(DailyGovBank.trade_date)
                        .group_by(DailyGovBank.trade_date)
                        .having(func.count(DailyGovBank.stock_id) >= 30)
                        .count()
                    )
                    latest_gov_d = db.query(func.max(DailyGovBank.trade_date)).scalar()
                    if gov_complete_days < 20 or (
                        latest_gov_d is None
                        or ((not is_today_price or hm >= 1615) and latest_gov_d < latest_price_d)
                    ):
                        need_gov_bank = True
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

                    if (not is_today_price or hm >= 1535) and (inst_cnt < 200 or dt_cnt < 50):
                        need_inst = True
                    if (not is_today_price or hm >= 2100) and margin_cnt < 200:
                        need_margin = True
                    # 若大盤仍為早期種子期貨數值 (-31420 / -8.45) 或為 0，立即向期交所同步真實值！
                    if latest_ov and (
                        latest_ov.tx_foreign_oi_net in (0, -31420)
                        or abs(latest_ov.mtx_retail_ratio_pct - (-8.45)) < 0.01
                    ):
                        need_taifex = True

                if latest_tdcc_d is None or (now_tw.date() - latest_tdcc_d).days >= 7:
                    need_tdcc = True
                else:
                    # 檢查最近兩週集保是否皆具備全市場 >= 800 檔千張大戶資料（杜絕千張增減排行出現 +0.00%）
                    tdcc_dates = [
                        r[0]
                        for r in db.query(WeeklyTDCCChip.data_date)
                        .distinct()
                        .order_by(WeeklyTDCCChip.data_date.desc())
                        .limit(2)
                        .all()
                    ]
                    if len(tdcc_dates) < 2:
                        need_tdcc = True
                    else:
                        prev_week_cnt = (
                            db.query(WeeklyTDCCChip.stock_id)
                            .filter(WeeklyTDCCChip.data_date == tdcc_dates[1], WeeklyTDCCChip.level == 15)
                            .distinct()
                            .count()
                        )
                        if prev_week_cnt < 800:
                            need_tdcc = True
                if fund_cnt < 500:
                    need_fundamentals = True
                elif db.query(SystemConfig).filter_by(key="insider_dedup_v2").first() is None:
                    # 一次性自動重算：將舊版未去重法人多席董事的董監持股修正為官方正確口徑
                    need_fundamentals = True
            finally:
                db.close()

        if not (need_prices or need_inst or need_inst_20d or need_gov_bank or need_margin or need_tdcc or need_emerging or need_taifex or need_fundamentals):
            return False

        _CATCHUP_RUNNING = True
        _LAST_CATCHUP_ATTEMPT = now_ts

    t = threading.Thread(
        target=_run_catchup_worker,
        kwargs={
            "sync_prices": need_prices,
            "sync_inst": need_inst,
            "sync_inst_20d": need_inst_20d,
            "sync_gov_bank": need_gov_bank,
            "sync_margin": need_margin,
            "include_tdcc": need_tdcc,
            "sync_emerging": need_emerging,
            "sync_taifex": need_taifex,
            "sync_fundamentals": need_fundamentals,
        },
        daemon=True,
    )
    t.start()
    return True
