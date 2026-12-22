from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import httpx
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import (
    DailyInstitutional,
    DailyPrice,
    MarketOverview,
    Stock,
    StockNews,
    WeeklyTDCCChip,
)
from scrapers.twse_tpex_scraper import HTTP_HEADERS

logger = logging.getLogger(__name__)

FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
TAIPEI_TZ = timezone(timedelta(hours=8))

# 記錄每檔個股上次完成真實歷史回補的 timestamp（避免重複打外部 API）
_HISTORY_SYNCED_AT: dict[str, float] = {}
_HISTORY_COOLDOWN_SEC = 6 * 3600


def _finmind_query(dataset: str, stock_id: str, start_date: str) -> list[dict]:
    settings = get_settings()
    params = {"dataset": dataset, "data_id": stock_id, "start_date": start_date}
    if settings.finmind_token:
        params["token"] = settings.finmind_token
    try:
        with httpx.Client(timeout=12.0, headers=HTTP_HEADERS) as client:
            r = client.get(FINMIND_URL, params=params)
            if r.status_code == 200:
                body = r.json()
                if body.get("status") == 200:
                    return body.get("data") or []
    except Exception as exc:
        logger.debug("FinMind %s error for %s: %s", dataset, stock_id, exc)
    return []


def purge_demo_seed_data(db: Session, only_if_detected: bool = True) -> dict[str, int]:
    """
    偵測並清除早期開發種子（seed_data.py）遺留的模擬假歷史數據：
    特徵：2330 在 2026-12-18 收盤為模擬值 1085.0 且資料庫已混入真實大於 1500 元的資料（或強制清理）。
    """
    if only_if_detected:
        fake_2330 = (
            db.query(DailyPrice)
            .filter_by(stock_id="2330", trade_date=date(2026, 12, 18))
            .first()
        )
        fake_ov = db.query(MarketOverview).filter_by(trade_date=date(2026, 12, 18)).first()
        is_fake_price = fake_2330 is not None and abs(fake_2330.close - 1085.0) < 0.5
        is_fake_ov = fake_ov is not None and abs(fake_ov.taiex_close - 23482.65) < 0.5
        if not (is_fake_price or is_fake_ov):
            return {"purged": 0}

    cutoff = date(2026, 12, 18)
    dp_del = db.query(DailyPrice).filter(DailyPrice.trade_date <= cutoff).delete()
    di_del = db.query(DailyInstitutional).filter(DailyInstitutional.trade_date <= cutoff).delete()
    ov_del = db.query(MarketOverview).filter(MarketOverview.trade_date <= cutoff).delete()
    news_del = db.query(StockNews).filter(StockNews.url.like("%news.example.com%")).delete()

    # 若集保資料僅有模擬 20 檔的舊種子（<= 20 檔且在 2026-12-18 以前），一併清乾淨讓真實 TDCC 接手
    tdcc_stocks = db.query(WeeklyTDCCChip.stock_id).distinct().count()
    tdcc_del = 0
    if tdcc_stocks <= 25:
        tdcc_del = db.query(WeeklyTDCCChip).filter(WeeklyTDCCChip.data_date <= cutoff).delete()

    db.commit()
    _HISTORY_SYNCED_AT.clear()
    logger.info(
        "Purged demo seed rows: prices=%d, inst=%d, overview=%d, tdcc=%d, news=%d",
        dp_del, di_del, ov_del, tdcc_del, news_del,
    )
    return {
        "purged": 1,
        "prices_deleted": dp_del,
        "inst_deleted": di_del,
        "overview_deleted": ov_del,
        "tdcc_deleted": tdcc_del,
        "news_deleted": news_del,
    }


def ensure_real_stock_history(
    db: Session,
    stock_id: str,
    min_days: int = 40,
    force: bool = False,
) -> dict[str, int]:
    """
    按需真實歷史回補（On-Demand Real History Sync）：
    當個股資料庫中的真實日 K 筆數不足 min_days（或尚未同步近一年歷史）時，
    透過不擋雲端 IP 的 FinMind 公開端點一次拉回：
    - 近 450 天真實日 K (TaiwanStockPrice)
    - 近 120 天真實三大法人 (TaiwanStockInstitutionalInvestorsBuySell)
    - 近 120 天真實融資融券 (TaiwanStockMarginPurchaseShortSale)
    並永久寫入 PostgreSQL，之後查詢直接走資料庫 < 20ms！
    """
    now = time.time()
    if not force and (now - _HISTORY_SYNCED_AT.get(stock_id, 0.0)) < _HISTORY_COOLDOWN_SEC:
        return {"skipped": 1, "prices": 0, "inst": 0}

    existing_count = db.query(DailyPrice).filter_by(stock_id=stock_id).count()
    if not force and existing_count >= min_days:
        _HISTORY_SYNCED_AT[stock_id] = now
        return {"skipped": 1, "prices": 0, "inst": 0}

    # 確保 Stock 主表存在
    if not db.query(Stock).filter_by(stock_id=stock_id).first():
        db.add(Stock(stock_id=stock_id, name=stock_id, market="TWSE", industry="待分類"))
        db.flush()

    today_tw = datetime.now(TAIPEI_TZ).date()
    price_start = (today_tw - timedelta(days=450)).isoformat()
    inst_start = (today_tw - timedelta(days=120)).isoformat()

    # 1. 真實歷史日 K
    price_rows = _finmind_query("TaiwanStockPrice", stock_id, price_start)
    existing_dates = {
        r[0] for r in db.query(DailyPrice.trade_date).filter_by(stock_id=stock_id).all()
    }
    added_prices = 0
    for row in price_rows:
        try:
            td = date.fromisoformat(str(row["date"])[:10])
        except Exception:
            continue
        if td in existing_dates:
            continue
        close_p = float(row.get("close") or 0.0)
        if close_p <= 0:
            continue
        open_p = float(row.get("open") or close_p)
        high_p = float(row.get("max") or close_p)
        low_p = float(row.get("min") or close_p)
        spread = float(row.get("spread") or 0.0)
        prev_c = close_p - spread
        chg_pct = round((spread / prev_c) * 100.0, 2) if prev_c > 0 else 0.0
        vol_lots = int(round(float(row.get("Trading_Volume") or 0) / 1000.0))
        turnover_10k = round(float(row.get("Trading_money") or 0) / 10000.0, 2)

        db.add(
            DailyPrice(
                stock_id=stock_id,
                trade_date=td,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                change=round(spread, 2),
                change_pct=chg_pct,
                volume=vol_lots,
                turnover=turnover_10k,
            )
        )
        existing_dates.add(td)
        added_prices += 1

    # 2. 真實歷史三大法人 + 融資融券
    inst_raw = _finmind_query("TaiwanStockInstitutionalInvestorsBuySell", stock_id, inst_start)
    margin_raw = _finmind_query("TaiwanStockMarginPurchaseShortSale", stock_id, inst_start)

    inst_by_date: dict[date, dict[str, int]] = defaultdict(lambda: {"f": 0, "t": 0, "d": 0})
    for row in inst_raw:
        try:
            td = date.fromisoformat(str(row["date"])[:10])
        except Exception:
            continue
        name = str(row.get("name") or "")
        net_lots = int(round((float(row.get("buy") or 0) - float(row.get("sell") or 0)) / 1000.0))
        if "Foreign" in name:
            inst_by_date[td]["f"] += net_lots
        elif "Investment_Trust" in name:
            inst_by_date[td]["t"] += net_lots
        elif "Dealer" in name:
            inst_by_date[td]["d"] += net_lots

    margin_by_date: dict[date, tuple[int, int, int, int]] = {}
    for row in margin_raw:
        try:
            td = date.fromisoformat(str(row["date"])[:10])
        except Exception:
            continue
        m_curr = int(row.get("MarginPurchaseTodayBalance") or 0)
        m_prev = int(row.get("MarginPurchaseYesterdayBalance") or m_curr)
        s_curr = int(row.get("ShortSaleTodayBalance") or 0)
        s_prev = int(row.get("ShortSaleYesterdayBalance") or s_curr)
        margin_by_date[td] = (m_curr, m_curr - m_prev, s_curr, s_curr - s_prev)

    all_chip_dates = sorted(set(inst_by_date.keys()) | set(margin_by_date.keys()))
    existing_inst_map = {
        r.trade_date: r
        for r in db.query(DailyInstitutional).filter_by(stock_id=stock_id).all()
    }
    added_inst = 0
    for td in all_chip_dates:
        iv = inst_by_date.get(td)
        mv = margin_by_date.get(td)
        rec = existing_inst_map.get(td)
        if rec:
            if iv:
                rec.foreign_net = iv["f"]
                rec.trust_net = iv["t"]
                rec.dealer_net = iv["d"]
                rec.total_inst_net = iv["f"] + iv["t"] + iv["d"]
            if mv:
                rec.margin_balance, rec.margin_change, rec.short_balance, rec.short_change = mv
        else:
            f_n = iv["f"] if iv else 0
            t_n = iv["t"] if iv else 0
            d_n = iv["d"] if iv else 0
            m_b, m_c, s_b, s_c = mv if mv else (0, 0, 0, 0)
            db.add(
                DailyInstitutional(
                    stock_id=stock_id,
                    trade_date=td,
                    foreign_net=f_n,
                    trust_net=t_n,
                    dealer_net=d_n,
                    total_inst_net=f_n + t_n + d_n,
                    margin_balance=m_b,
                    margin_change=m_c,
                    short_balance=s_b,
                    short_change=s_c,
                )
            )
            added_inst += 1

    if added_prices or added_inst or all_chip_dates:
        db.commit()

    _HISTORY_SYNCED_AT[stock_id] = now
    logger.info("Backfilled real FinMind history for %s: +%d prices, +%d inst", stock_id, added_prices, added_inst)
    return {"skipped": 0, "prices": added_prices, "inst": added_inst}
