from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
# pyrefly: ignore[missing-import]
from sqlalchemy import func

from config import get_settings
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
from scrapers.tdcc_scraper import (
    sync_tdcc_major_history_from_bundle,
    sync_tdcc_major_history_from_norway,
    sync_tdcc_weekly_data,
)
from scrapers.twse_tpex_scraper import (
    sync_market_overview,
    sync_tpex_daily_prices,
    sync_tpex_institutional,
    sync_tpex_margin_trading,
    sync_twse_daily_prices,
    sync_twse_institutional,
)
from services.cache import cache_service
from services.chip_engine import compute_rankings, get_latest_dates, list_strategy_presets
from services.history_sync import backfill_institutional_20d, backfill_prev_week_tdcc_top_stocks
from services.market_board import (
    compute_hot_stocks,
    compute_sector_performance,
    compute_taiex_contributions,
)

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))

_CATCHUP_LOCK = threading.Lock()
_CATCHUP_RUNNING = False
_LAST_CATCHUP_ATTEMPT = 0.0
_CATCHUP_COOLDOWN_SEC = 600  # 10 分鐘內不重複自動補更


def refresh_health_meta_cache(db=None) -> dict:
    """刷新 /api/v1/health 快取（讓 Render 每 30 秒探活永遠 < 2ms 零 DB 阻塞）"""
    own_db = db is None
    sess = SessionLocal() if own_db else db
    try:
        settings = get_settings()
        latest_trade, latest_tdcc = get_latest_dates(sess)
        payload = {
            "status": "ok",
            "app_name": settings.app_name,
            "version": settings.app_version,
            "latest_trade_date": latest_trade.isoformat() if latest_trade else None,
            "latest_tdcc_date": latest_tdcc.isoformat() if latest_tdcc else None,
            "stock_count": sess.query(Stock).count(),
        }
        cache_service.set_json("system:health_meta", payload, ttl_seconds=300)
        return payload
    finally:
        if own_db:
            sess.close()


def warm_ranking_cache() -> int:
    """ETL 完成或系統啟動後背景預熱全部 16 項挖寶排行與策略快照（手機切換直接 < 50ms 秒開）"""
    db = SessionLocal()
    warmed = 0
    all_16_dims = (
        "tdcc_major",
        "foreign_net",
        "trust_net",
        "gov_bank_net",
        "major_broker_net",
        "foreign_ratio",
        "trust_ratio",
        "foreign_streak",
        "trust_streak",
        "foreign_holding",
        "margin_change",
        "short_change",
        "day_trade",
        "volume_surge",
        "disposition",
        "attention",
    )
    try:
        for dim in all_16_dims:
            periods = (1, 5) if dim in ("foreign_net", "trust_net", "gov_bank_net", "major_broker_net") else (5,)
            for p in periods:
                try:
                    compute_rankings(db, market="ALL", dimension=dim, period_days=p, limit=50)
                    warmed += 1
                except Exception:
                    logger.debug("Warm ranking skipped for %s/%s", dim, p)
                time.sleep(0.05)  # 禮讓 GIL / 事件迴圈，確保 Render 5 秒健康檢查零逾時
        list_strategy_presets(db)
        warmed += 1
        # 一併預熱獨立「行情」分頁四大端點（貢獻點數、上市/上櫃類股熱力圖、熱門股 5 大排行）
        for fn, args in (
            (compute_taiex_contributions, (db, 20)),
            (compute_sector_performance, (db, "TWSE")),
            (compute_sector_performance, (db, "TPEx")),
            (compute_hot_stocks, (db, "gain", "LISTED", 50)),
            (compute_hot_stocks, (db, "loss", "LISTED", 50)),
            (compute_hot_stocks, (db, "turnover", "LISTED", 50)),
            (compute_hot_stocks, (db, "volume", "LISTED", 50)),
            (compute_hot_stocks, (db, "turnover_rate", "LISTED", 50)),
        ):
            try:
                fn(*args)
                warmed += 1
            except Exception:
                logger.debug("Warm market board skipped: %s", fn.__name__)
            time.sleep(0.05)
        refresh_health_meta_cache(db)
        logger.info("Warmed %d ranking, strategy & market board cache snapshots", warmed)
    except Exception:
        logger.exception("Failed warming ranking cache")
    finally:
        db.close()
    return warmed


def trigger_background_ranking_warm() -> None:
    """啟動後在背景執行緒預熱全部 16 項排行快取（不阻塞啟動與健康檢查）"""
    t = threading.Thread(target=warm_ranking_cache, daemon=True)
    t.start()


def _latest_complete_price_date(db, market: str, min_rows: int):
    """取得指定市場完整盤後收盤日（排除單股按需回補造成的日期毒化）"""
    row = (
        db.query(DailyPrice.trade_date)
        .join(Stock, DailyPrice.stock_id == Stock.stock_id)
        .filter(Stock.market == market)
        .group_by(DailyPrice.trade_date)
        .having(func.count(DailyPrice.stock_id) >= min_rows)
        .order_by(DailyPrice.trade_date.desc())
        .first()
    )
    return row[0] if row else None


def _safe_run(name: str, fn, *args, **kwargs):
    """安全執行單一爬蟲步驟：紀錄例外、回滾 session 並短暫禮讓 CPU（避免 0.1 CPU 獨佔）"""
    try:
        return fn(*args, **kwargs)
    except Exception:
        logger.exception("Auto-catchup step '%s' failed", name)
        if args and hasattr(args[0], "rollback"):
            try:
                args[0].rollback()
            except Exception:
                pass
        return None
    finally:
        time.sleep(0.05)


def _read_config_json(db, key: str) -> dict:
    row = db.query(SystemConfig).filter_by(key=key).first()
    if not row or not row.value_json:
        return {}
    try:
        parsed = json.loads(row.value_json)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def should_sync_official_fundamentals(last_synced_at: datetime | None, now_tw: datetime) -> bool:
    """
    官方全市場基本面（月營收／財報三率／董監持股）自動排程判斷：
    1. 尚未有同步紀錄 -> 立即同步
    2. 距離上次同步已滿 7 天 -> 每週自動更新 1 次
    3. 每月 11 日起（上月月營收 10 日截止公布後）且上次同步早於本月 11 日 -> 立即更新
    4. 每月 16 日起（上月董監持股 15 日截止申報後）且上次同步早於本月 16 日 -> 立即更新
    """
    if last_synced_at is None:
        return True
    if last_synced_at.tzinfo is None:
        last_synced_at = last_synced_at.replace(tzinfo=TAIPEI_TZ)
    else:
        last_synced_at = last_synced_at.astimezone(TAIPEI_TZ)
    if (now_tw - last_synced_at) >= timedelta(days=7):
        return True
    for milestone_day in (11, 16):
        if now_tw.day >= milestone_day:
            milestone_dt = datetime(now_tw.year, now_tw.month, milestone_day, 0, 0, tzinfo=TAIPEI_TZ)
            if last_synced_at < milestone_dt:
                return True
    return False


def should_sync_official_dividends(last_synced_date: date | None, now_tw: datetime) -> tuple[bool, bool]:
    """
    官方全市場除權息公告（TWSE TWT49U/TWT48U ＋ TPEx exDailyQ/prepost）每日自動同步判斷：
    回傳 (need_sync, need_initial_5y_backfill)
    - 尚未有同步紀錄 -> 立即執行首次近 5 年完整回補並落地寫入 PostgreSQL
    - 週一～五 15:35 後若上次同步日期早於今日 -> 每日自動同步當年度與預告表
    """
    if last_synced_date is None:
        return True, True
    if now_tw.weekday() < 5 and (now_tw.hour * 100 + now_tw.minute) >= 1535 and last_synced_date < now_tw.date():
        return True, False
    return False, False


def _run_catchup_worker(
    sync_prices: bool = True,
    sync_market_ov: bool = False,
    sync_inst: bool = True,
    sync_inst_20d: bool = False,
    sync_gov_bank: bool = False,
    sync_margin: bool = True,
    include_tdcc: bool = False,
    sync_emerging: bool = False,
    sync_taifex: bool = False,
    sync_fundamentals: bool = False,
    sync_dividends: bool = False,
    sync_dividends_5y: bool = False,
) -> None:
    global _CATCHUP_RUNNING
    try:
        db = SessionLocal()
        try:
            logger.info(
                "Auto-catchup ETL started (prices=%s, mkt_ov=%s, inst=%s, inst20d=%s, gov=%s, margin=%s, tdcc=%s, emg=%s, taifex=%s, fund=%s, div=%s, div5y=%s)",
                sync_prices, sync_market_ov, sync_inst, sync_inst_20d, sync_gov_bank, sync_margin, include_tdcc, sync_emerging, sync_taifex, sync_fundamentals, sync_dividends, sync_dividends_5y,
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
                _safe_run("twse_qfiis", sync_twse_foreign_holdings, db)
                _safe_run("tpex_qfiis", sync_tpex_foreign_holdings, db)
                _safe_run("warnings", sync_warnings_and_dispositions, db)
            if sync_market_ov or sync_inst:
                # 15:35 三大法人 BFI82U 公布後務必重抓一次大盤總覽，確保漲跌家數與三大法人金額(億)同步最新
                _safe_run("market_overview", sync_market_overview, db)
            if sync_inst_20d:
                _safe_run("inst_20d_backfill", backfill_institutional_20d, db, 20)
            if sync_inst or sync_gov_bank:
                _safe_run("gov_bank_20d", backfill_gov_bank_20d, db, 20)
            if sync_inst or sync_taifex:
                _safe_run("taifex_futures", sync_taifex_futures_chips, db)
            if sync_margin:
                _safe_run("twse_margin", sync_twse_margin_trading, db)
                _safe_run("tpex_margin", sync_tpex_margin_trading, db)
                _safe_run("twse_sbl", sync_twse_sbl, db)
                _safe_run("tpex_sbl", sync_tpex_sbl, db)
            if include_tdcc:
                _safe_run("tdcc", sync_tdcc_weekly_data, db)
                _safe_run("tdcc_bundle_1000", sync_tdcc_major_history_from_bundle, db, 6)
                _safe_run("tdcc_norway_1000", sync_tdcc_major_history_from_norway, db, 4)
                _safe_run("tdcc_prev_week", backfill_prev_week_tdcc_top_stocks, db, 160)
            if sync_fundamentals:
                _safe_run("official_fundamentals", sync_official_fundamentals, db)
            if sync_dividends:
                cur_y = datetime.now(TAIPEI_TZ).year
                div_years = list(range(cur_y - 4, cur_y + 1)) if sync_dividends_5y else [cur_y]
                _safe_run("official_dividends", sync_official_dividends, db, div_years)
            cache_service.clear()
            refresh_health_meta_cache(db)
        finally:
            db.close()
        warm_ranking_cache()
        logger.info("Auto-catchup ETL finished")
    except Exception:
        logger.exception("Auto-catchup ETL worker failed")
    finally:
        with _CATCHUP_LOCK:
            _CATCHUP_RUNNING = False


def _inspect_and_run_catchup(include_tdcc: bool = False, force: bool = False) -> None:
    """
    在背景執行緒執行所有 13 筆 DB 完整性檢查與補更作業，
    確保 /api/v1/health 主路徑 0ms 零資料庫查詢阻塞、徹底杜絕 Render 5 秒逾時！
    """
    global _CATCHUP_RUNNING
    now_tw = datetime.now(TAIPEI_TZ)
    hm = now_tw.hour * 100 + now_tw.minute

    need_prices = force
    need_market_ov = force
    need_inst = force
    need_inst_20d = force
    need_gov_bank = force
    need_margin = force
    need_tdcc = include_tdcc or force
    need_emerging = force
    need_taifex = force
    need_fundamentals = force
    need_dividends = force
    need_dividends_5y = False

    try:
        if not force:
            db = SessionLocal()
            try:
                twse_price_d = _latest_complete_price_date(db, "TWSE", 700)
                tpex_price_d = _latest_complete_price_date(db, "TPEx", 500)
                emg_price_d = _latest_complete_price_date(db, "EMERGING", 150)
                latest_tdcc_d = db.query(func.max(WeeklyTDCCChip.data_date)).scalar()
                emg_cnt = db.query(Stock).filter(Stock.market == "EMERGING").count()
                fund_cnt = db.query(Fundamental).count()
                latest_ov = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()

                if twse_price_d is None:
                    need_prices = True
                    need_market_ov = True
                    need_inst = True
                    need_inst_20d = True
                    need_gov_bank = True
                    need_margin = True
                    need_emerging = True
                    need_taifex = True
                    need_fundamentals = True
                else:
                    if now_tw.weekday() < 5 and hm >= 1435:
                        if twse_price_d < now_tw.date() or (tpex_price_d is None or tpex_price_d < now_tw.date()):
                            need_prices = True
                            if hm >= 1535:
                                need_market_ov = True
                                need_inst = True
                            if hm >= 2100:
                                need_margin = True
                        if emg_price_d is None or emg_price_d < now_tw.date():
                            need_emerging = True
                    if emg_cnt < 50:
                        need_emerging = True

                    ref_d = twse_price_d
                    is_today_price = ref_d == now_tw.date()

                    if latest_ov is None or latest_ov.trade_date < ref_d:
                        need_market_ov = True
                    elif (not is_today_price or hm >= 1535) and (
                        latest_ov.advancing_count == 0
                        or (latest_ov.foreign_net_billion == 0.0 and latest_ov.trust_net_billion == 0.0)
                    ):
                        need_market_ov = True

                    inst_cnt = (
                        db.query(DailyInstitutional)
                        .filter(DailyInstitutional.trade_date == ref_d)
                        .count()
                    )
                    complete_inst_days = (
                        db.query(DailyInstitutional.trade_date)
                        .group_by(DailyInstitutional.trade_date)
                        .having(func.count(DailyInstitutional.stock_id) >= 700)
                        .count()
                    )
                    if complete_inst_days < 20:
                        need_inst_20d = True

                    gov_complete_days = (
                        db.query(DailyGovBank.trade_date)
                        .group_by(DailyGovBank.trade_date)
                        .having(func.count(DailyGovBank.stock_id) >= 30)
                        .count()
                    )
                    latest_gov_d = db.query(func.max(DailyGovBank.trade_date)).scalar()
                    if gov_complete_days < 20 or (
                        latest_gov_d is None
                        or ((not is_today_price or hm >= 1615) and latest_gov_d < ref_d)
                    ):
                        need_gov_bank = True

                    dt_cnt = (
                        db.query(DailyPrice)
                        .filter(DailyPrice.trade_date == ref_d, DailyPrice.day_trade_ratio > 0)
                        .count()
                    )
                    tpex_qfii_cnt = (
                        db.query(Stock)
                        .filter(Stock.market == "TPEx", Stock.foreign_holding_pct > 0)
                        .count()
                    )
                    twse_margin_cnt = (
                        db.query(DailyInstitutional)
                        .join(Stock, DailyInstitutional.stock_id == Stock.stock_id)
                        .filter(
                            Stock.market == "TWSE",
                            DailyInstitutional.trade_date == ref_d,
                            DailyInstitutional.margin_balance > 0,
                        )
                        .count()
                    )
                    tpex_margin_cnt = (
                        db.query(DailyInstitutional)
                        .join(Stock, DailyInstitutional.stock_id == Stock.stock_id)
                        .filter(
                            Stock.market == "TPEx",
                            DailyInstitutional.trade_date == ref_d,
                            DailyInstitutional.margin_balance > 0,
                        )
                        .count()
                    )

                    if (not is_today_price or hm >= 1535) and (inst_cnt < 700 or dt_cnt < 200 or tpex_qfii_cnt < 300):
                        need_inst = True
                    if (not is_today_price or hm >= 2100) and (twse_margin_cnt < 500 or tpex_margin_cnt < 300):
                        need_margin = True
                    if latest_ov and (
                        latest_ov.tx_foreign_oi_net in (0, -31420)
                        or abs(latest_ov.mtx_retail_ratio_pct - (-8.45)) < 0.01
                    ):
                        need_taifex = True

                if latest_tdcc_d is None or (now_tw.date() - latest_tdcc_d).days >= 7:
                    need_tdcc = True
                else:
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
                    need_fundamentals = True
                else:
                    fund_meta = _read_config_json(db, "official_fundamentals_last_sync")
                    last_fund_dt = None
                    if fund_meta.get("synced_at"):
                        try:
                            last_fund_dt = datetime.fromisoformat(str(fund_meta["synced_at"]))
                        except ValueError:
                            last_fund_dt = None
                    if should_sync_official_fundamentals(last_fund_dt, now_tw):
                        need_fundamentals = True

                div_meta = _read_config_json(db, "official_dividends_last_sync")
                last_div_d = None
                if div_meta.get("synced_date"):
                    try:
                        last_div_d = date.fromisoformat(str(div_meta["synced_date"]))
                    except ValueError:
                        last_div_d = None
                need_dividends, need_dividends_5y = should_sync_official_dividends(last_div_d, now_tw)
                refresh_health_meta_cache(db)
            finally:
                db.close()

        if not (need_prices or need_market_ov or need_inst or need_inst_20d or need_gov_bank or need_margin or need_tdcc or need_emerging or need_taifex or need_fundamentals or need_dividends):
            with _CATCHUP_LOCK:
                _CATCHUP_RUNNING = False
            return

        _run_catchup_worker(
            sync_prices=need_prices,
            sync_market_ov=need_market_ov,
            sync_inst=need_inst,
            sync_inst_20d=need_inst_20d,
            sync_gov_bank=need_gov_bank,
            sync_margin=need_margin,
            include_tdcc=need_tdcc,
            sync_emerging=need_emerging,
            sync_taifex=need_taifex,
            sync_fundamentals=need_fundamentals,
            sync_dividends=need_dividends,
            sync_dividends_5y=need_dividends_5y,
        )
    except Exception:
        logger.exception("Auto-catchup inspection worker failed")
        with _CATCHUP_LOCK:
            _CATCHUP_RUNNING = False


def maybe_trigger_daily_catchup(include_tdcc: bool = False, force: bool = False) -> bool:
    """
    非阻塞智慧補更觸發器（< 0.1ms 立即返回）：
    所有資料庫完整性檢查與補更動作皆完全於背景 daemon thread 執行，絕不阻塞 /api/v1/health。
    """
    global _CATCHUP_RUNNING, _LAST_CATCHUP_ATTEMPT
    now_ts = time.time()
    if not force and (_CATCHUP_RUNNING or (now_ts - _LAST_CATCHUP_ATTEMPT) < _CATCHUP_COOLDOWN_SEC):
        return False

    with _CATCHUP_LOCK:
        if _CATCHUP_RUNNING:
            return False
        if not force and (now_ts - _LAST_CATCHUP_ATTEMPT) < _CATCHUP_COOLDOWN_SEC:
            return False
        _CATCHUP_RUNNING = True
        _LAST_CATCHUP_ATTEMPT = now_ts

    t = threading.Thread(
        target=_inspect_and_run_catchup,
        kwargs={"include_tdcc": include_tdcc, "force": force},
        daemon=True,
    )
    t.start()
    return True
