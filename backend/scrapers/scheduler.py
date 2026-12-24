from __future__ import annotations

import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from database import SessionLocal
from scrapers.gov_major_scraper import sync_gov_bank_day
from scrapers.phase2_scraper import (
    sync_tpex_foreign_holdings,
    sync_tpex_sbl,
    sync_twse_day_trading,
    sync_twse_foreign_holdings,
    sync_twse_margin_trading,
    sync_twse_sbl,
    sync_warnings_and_dispositions,
)
from scrapers.route1_official_scraper import (
    sync_official_dividends,
    sync_official_fundamentals,
    sync_taifex_futures_chips,
    sync_tpex_emerging_prices,
)
from scrapers.tdcc_scraper import sync_tdcc_major_history_from_norway, sync_tdcc_weekly_data
from scrapers.twse_tpex_scraper import (
    sync_tpex_daily_prices,
    sync_tpex_institutional,
    sync_tpex_margin_trading,
    sync_twse_daily_prices,
    sync_twse_institutional,
)

logger = logging.getLogger(__name__)


def _job_daily_post_market() -> None:
    db = SessionLocal()
    try:
        sync_twse_daily_prices(db)
        sync_tpex_daily_prices(db)
        sync_tpex_emerging_prices(db)
        sync_twse_institutional(db)
        sync_tpex_institutional(db)
        sync_taifex_futures_chips(db)
        sync_twse_day_trading(db)
        sync_twse_foreign_holdings(db)
        sync_tpex_foreign_holdings(db)
        sync_warnings_and_dispositions(db)
    except Exception:
        logger.exception("Daily post-market ETL job failed")
    finally:
        db.close()


def _job_weekly_fundamentals() -> None:
    db = SessionLocal()
    try:
        sync_official_fundamentals(db)
    except Exception:
        logger.exception("Weekly official fundamentals ETL job failed")
    finally:
        db.close()


def _job_daily_official_dividends() -> None:
    db = SessionLocal()
    try:
        sync_official_dividends(db)
    except Exception:
        logger.exception("Daily official dividends ETL job failed")
    finally:
        db.close()


def _job_daily_margin() -> None:
    db = SessionLocal()
    try:
        sync_twse_margin_trading(db)
        sync_tpex_margin_trading(db)
        sync_twse_sbl(db)
        sync_tpex_sbl(db)
    except Exception:
        logger.exception("Daily margin ETL job failed")
    finally:
        db.close()


def _job_daily_gov_bank() -> None:
    db = SessionLocal()
    try:
        sync_gov_bank_day(db)
    except Exception:
        logger.exception("Daily gov-bank ETL job failed")
    finally:
        db.close()


def _job_weekly_tdcc() -> None:
    db = SessionLocal()
    try:
        sync_tdcc_weekly_data(db)
        sync_tdcc_major_history_from_norway(db, weeks=4)
    except Exception:
        logger.exception("Weekly TDCC ETL job failed")
    finally:
        db.close()


def create_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="Asia/Taipei")
    # 週一至週五 15:40 抓取上市櫃收盤行情、三大法人、當沖與外資持股
    scheduler.add_job(
        _job_daily_post_market,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=40),
        id="daily_post_market",
        replace_existing=True,
    )
    # 週一至週五 17:10 抓取八大公股行庫買賣超排行（盤後分點統整完畢）
    scheduler.add_job(
        _job_daily_gov_bank,
        CronTrigger(day_of_week="mon-fri", hour=17, minute=10),
        id="daily_gov_bank",
        replace_existing=True,
    )
    # 週一至週五 21:10 抓取上市櫃融資融券與借券餘額
    scheduler.add_job(
        _job_daily_margin,
        CronTrigger(day_of_week="mon-fri", hour=21, minute=10),
        id="daily_margin",
        replace_existing=True,
    )
    # 每週五 21:30 抓取 TDCC 集保戶股權分散表
    scheduler.add_job(
        _job_weekly_tdcc,
        CronTrigger(day_of_week="fri", hour=21, minute=30),
        id="weekly_tdcc",
        replace_existing=True,
    )
    # 每日 22:00 同步全市場月營收／董監持股／三率／本益比
    scheduler.add_job(
        _job_weekly_fundamentals,
        CronTrigger(day_of_week="mon-fri", hour=22, minute=0),
        id="daily_official_fundamentals",
        replace_existing=True,
    )
    # 每日 22:05 同步全市場官方除權息結果與預告表（TWSE TWT49U/TWT48U + TPEx exDailyQ/prepost）
    scheduler.add_job(
        _job_daily_official_dividends,
        CronTrigger(day_of_week="mon-fri", hour=22, minute=5),
        id="daily_official_dividends",
        replace_existing=True,
    )
    return scheduler
