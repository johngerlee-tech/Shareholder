from __future__ import annotations

import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from database import SessionLocal
from scrapers.tdcc_scraper import sync_tdcc_weekly_data
from scrapers.twse_tpex_scraper import (
    sync_tpex_daily_prices,
    sync_twse_daily_prices,
    sync_twse_institutional,
)

logger = logging.getLogger(__name__)


def _job_daily_post_market() -> None:
    db = SessionLocal()
    try:
        sync_twse_daily_prices(db)
        sync_tpex_daily_prices(db)
        sync_twse_institutional(db)
    except Exception:
        logger.exception("Daily post-market ETL job failed")
    finally:
        db.close()


def _job_weekly_tdcc() -> None:
    db = SessionLocal()
    try:
        sync_tdcc_weekly_data(db)
    except Exception:
        logger.exception("Weekly TDCC ETL job failed")
    finally:
        db.close()


def create_scheduler() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="Asia/Taipei")
    # 週一至週五 15:30 抓取上市櫃收盤行情與三大法人
    scheduler.add_job(
        _job_daily_post_market,
        CronTrigger(day_of_week="mon-fri", hour=15, minute=30),
        id="daily_post_market",
        replace_existing=True,
    )
    # 每週五 21:30 抓取 TDCC 集保戶股權分散表
    scheduler.add_job(
        _job_weekly_tdcc,
        CronTrigger(day_of_week="fri", hour=21, minute=30),
        id="weekly_tdcc",
        replace_existing=True,
    )
    return scheduler
