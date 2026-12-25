from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import httpx
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import (
    BrokerBranchTrade,
    DailyInstitutional,
    DailyPrice,
    MarketOverview,
    Stock,
    StockNews,
    WeeklyTDCCChip,
)
from scrapers.tdcc_scraper import sync_tdcc_stock_history_official
from scrapers.twse_tpex_scraper import (
    HTTP_HEADERS,
    _parse_tw_date,
    _to_float,
    _to_int,
    sync_tpex_institutional_by_date,
    sync_twse_institutional,
)

logger = logging.getLogger(__name__)

FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
TWSE_STOCK_DAY_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
CNYES_HISTORY_URL = "https://ws.api.cnyes.com/ws/api/v1/charting/history"
TAIPEI_TZ = timezone(timedelta(hours=8))

# 記錄每檔個股上次完成真實歷史回補的 timestamp（區分 scope；成功冷卻 6 小時，失敗 15 秒可重試）
_HISTORY_SYNCED_AT: dict[tuple[str, str], tuple[float, bool]] = {}
_HISTORY_COOLDOWN_OK_SEC = 6 * 3600
_HISTORY_COOLDOWN_FAIL_SEC = 15
_STOCK_LOCKS_GUARD = threading.Lock()
_STOCK_SYNC_LOCKS: dict[str, threading.Lock] = {}
_BG_SYNC_INFLIGHT: set[tuple[str, str]] = set()
_FINMIND_403_UNTIL: float = 0.0
_FINMIND_403_COOLDOWN_SEC = 600  # 偵測機房 IP 遭 FinMind 403 後，10 分鐘內 0ms 直接熔斷跳過


def _get_stock_sync_lock(stock_id: str, scope: str = "all") -> threading.Lock:
    key = f"{stock_id}:{scope}"
    with _STOCK_LOCKS_GUARD:
        lk = _STOCK_SYNC_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _STOCK_SYNC_LOCKS[key] = lk
        return lk


def fetch_cnyes_chart_bars(
    stock_id: str,
    resolution: str = "D",
    span_seconds: int = 86400 * 550,
    payload_override: dict | None = None,
) -> list[dict]:
    """
    鉅亨網免費公開 Charting API（上市／上櫃皆使用 TWS:{stock_id}:STOCK）：
    支援 resolution: '1' (1分鐘), '5' (5分鐘), 'D' (日線), 'W' (週線), 'M' (月線)。
    注意：鉅亨網 API 參數 from 為較新時間、to 為較舊時間，且回傳陣列為降冪，需反轉為由舊到新。
    """
    now_ts = int(time.time())
    if payload_override is not None:
        raw = payload_override
    else:
        raw = {}
        try:
            with httpx.Client(timeout=10.0, headers=HTTP_HEADERS) as client:
                r = client.get(
                    CNYES_HISTORY_URL,
                    params={
                        "symbol": f"TWS:{stock_id}:STOCK",
                        "resolution": resolution,
                        "from": now_ts,
                        "to": now_ts - span_seconds,
                    },
                )
                if r.status_code == 200:
                    raw = r.json()
        except Exception as exc:
            logger.debug("Cnyes %s fetch failed for %s: %s", resolution, stock_id, exc)

    data = raw.get("data") or {}
    if data.get("s") != "ok":
        return []

    ts_list = data.get("t") or []
    opens = data.get("o") or []
    highs = data.get("h") or []
    lows = data.get("l") or []
    closes = data.get("c") or []
    vols = data.get("v") or []

    is_intraday = resolution in ("1", "5")
    items: list[tuple[int, dict]] = []
    for i, ts in enumerate(ts_list):
        c = closes[i] if i < len(closes) else None
        if c is None or float(c) <= 0:
            continue
        o = float(opens[i]) if i < len(opens) and opens[i] is not None else float(c)
        h = float(highs[i]) if i < len(highs) and highs[i] is not None else max(o, float(c))
        l = float(lows[i]) if i < len(lows) and lows[i] is not None else min(o, float(c))
        v = int(round(float(vols[i]))) if i < len(vols) and vols[i] is not None else 0
        dt = datetime.fromtimestamp(int(ts), tz=TAIPEI_TZ)
        items.append(
            (
                int(ts),
                {
                    "ts": int(ts),
                    "date": dt.strftime("%Y-%m-%d"),
                    "time": dt.strftime("%H:%M") if resolution == "1" else (dt.strftime("%m/%d %H:%M") if is_intraday else dt.strftime("%Y-%m-%d")),
                    "open": round(o, 2),
                    "max": round(h, 2),
                    "high": round(h, 2),
                    "min": round(l, 2),
                    "low": round(l, 2),
                    "close": round(float(c), 2),
                    "volume": max(0, v),  # 鉅亨網台股成交量單位已為「張」
                    "Trading_Volume": max(0, v) * 1000,
                    "Trading_money": round(max(0, v) * 1000 * float(c), 2),
                },
            )
        )

    # 依時間戳記由舊到新排序並計算 spread
    items.sort(key=lambda x: x[0])
    out: list[dict] = []
    prev_c = 0.0
    for _ts, bar in items:
        bar["spread"] = round(bar["close"] - prev_c, 2) if prev_c > 0 else 0.0
        prev_c = bar["close"]
        out.append(bar)
    return out

# FinMind TaiwanStockHoldingSharesPer 級距文字 -> TDCC 1~15 級距對照
_FINMIND_TDCC_LEVEL_MAP: dict[str, int] = {
    "1-999": 1,
    "1,000-5,000": 2,
    "5,001-10,000": 3,
    "10,001-15,000": 4,
    "15,001-20,000": 5,
    "20,001-30,000": 6,
    "30,001-40,000": 7,
    "40,001-50,000": 8,
    "50,001-100,000": 9,
    "100,001-200,000": 10,
    "200,001-400,000": 11,
    "400,001-600,000": 12,
    "600,001-800,000": 13,
    "800,001-1,000,000": 14,
    "more than 1,000,001": 15,
}


def fetch_twse_stock_day_fallback(
    stock_id: str,
    months: int = 4,
    payloads_override: list[dict] | None = None,
) -> list[dict]:
    """
    證交所官方 STOCK_DAY 歷史月表備援（完全免費、免環境變數、免金鑰）：
    當 FinMind 暫時限流或無回應時，自動抓取近 months 個月真實日 K 線。
    """
    today_tw = datetime.now(TAIPEI_TZ).date()
    raw_payloads: list[dict] = []

    if payloads_override is not None:
        raw_payloads = payloads_override
    else:
        y, m = today_tw.year, today_tw.month
        month_dates: list[str] = []
        for _ in range(max(1, months)):
            month_dates.append(f"{y}{m:02d}01")
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        month_dates.reverse()

        try:
            with httpx.Client(timeout=10.0, headers=HTTP_HEADERS) as client:
                for d_str in month_dates:
                    r = client.get(
                        TWSE_STOCK_DAY_URL,
                        params={"response": "json", "date": d_str, "stockNo": stock_id},
                    )
                    if r.status_code == 200:
                        body = r.json()
                        if body.get("stat") == "OK":
                            raw_payloads.append(body)
        except Exception as exc:
            logger.debug("TWSE STOCK_DAY fallback error for %s: %s", stock_id, exc)

    bars: list[dict] = []
    for body in raw_payloads:
        for row in body.get("data") or []:
            if len(row) < 8:
                continue
            td = _parse_tw_date(row[0])
            close_p = _to_float(row[6])
            if close_p <= 0:
                continue
            open_p = _to_float(row[3], close_p)
            high_p = _to_float(row[4], close_p)
            low_p = _to_float(row[5], close_p)
            spread = _to_float(row[7], 0.0)
            vol_shares = _to_int(row[1])
            turnover_ntd = _to_float(row[2])
            bars.append(
                {
                    "date": td.isoformat(),
                    "open": open_p,
                    "max": high_p,
                    "min": low_p,
                    "close": close_p,
                    "spread": spread,
                    "Trading_Volume": vol_shares,
                    "Trading_money": turnover_ntd,
                }
            )
    return bars

# 暫存位置保留給向後相容參考（實際冷卻邏輯已移至上方 _HISTORY_SYNCED_AT）


def _finmind_query(dataset: str, stock_id: str, start_date: str) -> list[dict]:
    global _FINMIND_403_UNTIL
    if time.time() < _FINMIND_403_UNTIL:
        return []
    settings = get_settings()
    token = (settings.finmind_token or "").strip().strip('"').strip("'")
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    base_params = {"dataset": dataset, "data_id": stock_id, "start_date": start_date}
    try:
        req_headers = dict(HTTP_HEADERS)
        if token:
            req_headers["Authorization"] = f"Bearer {token}"
        with httpx.Client(timeout=8.0, headers=req_headers) as client:
            r = client.get(FINMIND_URL, params=base_params)
            if r.status_code == 403:
                _FINMIND_403_UNTIL = time.time() + _FINMIND_403_COOLDOWN_SEC
                logger.info("FinMind 403 circuit-breaker tripped for %ds", _FINMIND_403_COOLDOWN_SEC)
                return []
            if r.status_code == 200:
                body = r.json()
                if body.get("status") == 200:
                    return body.get("data") or []
            if token and r.status_code != 403:
                r2 = client.get(FINMIND_URL, params=base_params, headers=HTTP_HEADERS)
                if r2.status_code == 403:
                    _FINMIND_403_UNTIL = time.time() + _FINMIND_403_COOLDOWN_SEC
                    return []
                if r2.status_code == 200:
                    body2 = r2.json()
                    if body2.get("status") == 200:
                        return body2.get("data") or []
    except Exception as exc:
        logger.debug("FinMind %s error for %s: %s", dataset, stock_id, exc)
    return []


def purge_demo_seed_data(db: Session, only_if_detected: bool = True) -> dict[str, int]:
    """
    偵測並清除早期開發種子（seed_data.py）遺留的模擬假歷史數據：
    特徵：2330 在 2026-12-18 收盤為模擬值 1085.0 且資料庫已混入真實大於 1500 元的資料（或強制清理）；
    並額外檢查殘留的模擬券商分點種子（2330 avg_price 約 1076 元）。
    """
    cutoff = date(2026, 12, 18)
    # 永遠檢查並清除早期 seed_data.py 殘留在 broker_branch_trades 的假分點列
    fake_broker_2330 = (
        db.query(BrokerBranchTrade)
        .filter(
            BrokerBranchTrade.stock_id == "2330",
            BrokerBranchTrade.avg_price >= 1000.0,
            BrokerBranchTrade.avg_price <= 1150.0,
        )
        .first()
    )
    broker_del = 0
    if fake_broker_2330 is not None or not only_if_detected:
        broker_del = db.query(BrokerBranchTrade).filter(BrokerBranchTrade.trade_date <= cutoff).delete()
        if broker_del:
            db.commit()
            logger.info("Purged legacy demo BrokerBranchTrade rows: %d", broker_del)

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
            return {"purged": 0, "brokers_deleted": broker_del}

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
        "Purged demo seed rows: prices=%d, inst=%d, overview=%d, tdcc=%d, news=%d, brokers=%d",
        dp_del, di_del, ov_del, tdcc_del, news_del, broker_del,
    )
    return {
        "purged": 1,
        "prices_deleted": dp_del,
        "inst_deleted": di_del,
        "overview_deleted": ov_del,
        "tdcc_deleted": tdcc_del,
        "news_deleted": news_del,
        "brokers_deleted": broker_del,
    }


def trigger_background_stock_history(
    db: Session,
    stock_id: str,
    min_days: int = 245,
    chips_scope: str = "all",
) -> bool:
    """
    非同步背景回補冷門股歷史資料（0ms 不阻塞使用者看盤 HTTP 請求！）：
    - 若該股在資料庫已補齊或已在 6 小時冷卻期內，直接回傳 False
    - 若需補齊（例如 52 週官方 TDCC 或歷史日 K／法人），立即在背景執行緒開獨立 DB Session 回補，回傳 True 讓前端秒顯既有資料並在背景刷新
    """
    now = time.time()
    cache_key = (stock_id, chips_scope)
    prev_entry = _HISTORY_SYNCED_AT.get(cache_key)
    if prev_entry:
        prev_ts, prev_ok = prev_entry
        cd = _HISTORY_COOLDOWN_OK_SEC if prev_ok else _HISTORY_COOLDOWN_FAIL_SEC
        if (now - prev_ts) < cd:
            return False

    existing_prices = db.query(DailyPrice).filter_by(stock_id=stock_id).count()
    need_work = existing_prices < min_days
    if not need_work and chips_scope in ("all", "tdcc"):
        complete_weeks = (
            db.query(WeeklyTDCCChip.data_date)
            .filter_by(stock_id=stock_id)
            .group_by(WeeklyTDCCChip.data_date)
            .having(func.count(WeeklyTDCCChip.level) >= 10)
            .count()
        )
        if complete_weeks < 48:
            need_work = True
    if not need_work and chips_scope == "all" and time.time() >= _FINMIND_403_UNTIL:
        inst_cnt = (
            db.query(DailyInstitutional)
            .filter(
                DailyInstitutional.stock_id == stock_id,
                (DailyInstitutional.foreign_net != 0)
                | (DailyInstitutional.trust_net != 0)
                | (DailyInstitutional.dealer_net != 0),
            )
            .count()
        )
        if inst_cnt < 50:
            need_work = True

    if not need_work:
        _HISTORY_SYNCED_AT[cache_key] = (now, True)
        return False

    with _STOCK_LOCKS_GUARD:
        if cache_key in _BG_SYNC_INFLIGHT:
            return True
        _BG_SYNC_INFLIGHT.add(cache_key)

    def _worker() -> None:
        from database import SessionLocal
        from services.cache import cache_service

        bg_db = SessionLocal()
        try:
            ensure_real_stock_history(bg_db, stock_id, min_days=min_days, chips_scope=chips_scope)
            # 補完後清除該股 K 線快取讓下次讀取立刻拿到完整序列
            for interval in ("1d", "1wk", "1mo"):
                for adj in (0, 1):
                    for lim in (120, 180):
                        cache_service.delete(f"kline:{stock_id}:{interval}:{adj}:{lim}")
        except Exception as exc:
            logger.debug("Background stock history sync failed for %s (%s): %s", stock_id, chips_scope, exc)
        finally:
            bg_db.close()
            with _STOCK_LOCKS_GUARD:
                _BG_SYNC_INFLIGHT.discard(cache_key)

    threading.Thread(target=_worker, daemon=True).start()
    return True


def ensure_real_stock_history(
    db: Session,
    stock_id: str,
    min_days: int = 40,
    force: bool = False,
    include_full_chips: bool = True,
    chips_scope: str | None = None,
) -> dict[str, int]:
    """
    全系列按需官方真實歷史回補引擎（On-Demand Full Official History Sync）：
    - chips_scope='prices': 只補近 550 天真實日 K
    - chips_scope='tdcc': 專為「大股東週報」極速設計！只併發補齊近 1 年真實日 K ＋ 官方 51 週全 1~15 級距集保（約 1.8 秒，不浪費時間等其他 4 支外部 API）
    - chips_scope='all': 併發補齊日 K、三大法人、資券、現股當沖、借券與 51 週官方集保
    全程加上個股併發鎖＋IntegrityError 容錯，徹底根絕 HTTP 500 唯一鍵衝突！
    """
    scope = chips_scope or ("all" if include_full_chips else "prices")
    with _get_stock_sync_lock(stock_id, scope):
        return _ensure_real_stock_history_locked(
            db=db,
            stock_id=stock_id,
            min_days=min_days,
            force=force,
            scope=scope,
        )


def _ensure_real_stock_history_locked(
    db: Session,
    stock_id: str,
    min_days: int = 40,
    force: bool = False,
    scope: str = "all",
) -> dict[str, int]:
    now = time.time()
    cache_key = (stock_id, scope)
    prev_entry = _HISTORY_SYNCED_AT.get(cache_key)
    if not force and prev_entry:
        prev_ts, prev_ok = prev_entry
        cd = _HISTORY_COOLDOWN_OK_SEC if prev_ok else _HISTORY_COOLDOWN_FAIL_SEC
        if (now - prev_ts) < cd:
            return {"skipped": 1, "prices": 0, "inst": 0, "day_trade": 0, "sbl": 0, "tdcc": 0}

    existing_count = db.query(DailyPrice).filter_by(stock_id=stock_id).count()
    need_prices = force or existing_count < min_days

    need_inst = False
    need_margin = False
    need_day_trade = False
    need_sbl = False
    need_tdcc = False

    if scope == "all":
        inst_cnt = (
            db.query(DailyInstitutional)
            .filter(
                DailyInstitutional.stock_id == stock_id,
                (DailyInstitutional.foreign_net != 0)
                | (DailyInstitutional.trust_net != 0)
                | (DailyInstitutional.dealer_net != 0),
            )
            .count()
        )
        margin_cnt = (
            db.query(DailyInstitutional)
            .filter(
                DailyInstitutional.stock_id == stock_id,
                (DailyInstitutional.margin_balance > 0) | (DailyInstitutional.short_balance > 0),
            )
            .count()
        )
        dt_cnt = (
            db.query(DailyPrice)
            .filter(DailyPrice.stock_id == stock_id, DailyPrice.day_trade_volume > 0)
            .count()
        )
        sbl_cnt = (
            db.query(DailyInstitutional)
            .filter(
                DailyInstitutional.stock_id == stock_id,
                (DailyInstitutional.sbl_balance > 0) | (DailyInstitutional.sbl_change != 0),
            )
            .count()
        )
        need_inst = force or inst_cnt < 50
        need_margin = force or margin_cnt < 40
        need_day_trade = force or dt_cnt < 40
        need_sbl = force or sbl_cnt < 40

    if scope in ("all", "tdcc"):
        # 檢查該股「完整 1~15 級距（>=10 級距）」的集保週數（至少需滿近 1 年 45 週，杜絕水平線與散戶 0%）
        complete_tdcc_weeks = (
            db.query(WeeklyTDCCChip.data_date)
            .filter_by(stock_id=stock_id)
            .group_by(WeeklyTDCCChip.data_date)
            .having(func.count(WeeklyTDCCChip.level) >= 10)
            .count()
        )
        is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
        need_tdcc = force or (is_pg and complete_tdcc_weeks < 48)

    if not (need_prices or need_inst or need_margin or need_day_trade or need_sbl or need_tdcc):
        _HISTORY_SYNCED_AT[cache_key] = (now, True)
        return {"skipped": 1, "prices": 0, "inst": 0, "day_trade": 0, "sbl": 0, "tdcc": 0}

    # 確保 Stock 主表存在
    if not db.query(Stock).filter_by(stock_id=stock_id).first():
        db.add(Stock(stock_id=stock_id, name=stock_id, market="TWSE", industry="待分類"))
        try:
            db.flush()
        except IntegrityError:
            db.rollback()

    today_tw = datetime.now(TAIPEI_TZ).date()
    price_start = (today_tw - timedelta(days=550)).isoformat()
    chip_start = (today_tw - timedelta(days=240)).isoformat()

    # 預先平行抓取所有需要的外部資料源（將原本串行 6~15 秒壓縮至 ~2 秒完成！）
    existing_price_map: dict[date, DailyPrice] = {
        r.trade_date: r for r in db.query(DailyPrice).filter_by(stock_id=stock_id).all()
    }
    complete_tdcc_dates = {
        r[0]
        for r in db.query(WeeklyTDCCChip.data_date)
        .filter_by(stock_id=stock_id)
        .group_by(WeeklyTDCCChip.data_date)
        .having(func.count(WeeklyTDCCChip.level) >= 10)
        .all()
    } if need_tdcc else set()

    def _fetch_prices() -> list[dict]:
        # 優先直連鉅亨網 Cnyes（單次 GET ~180ms 拿滿近 2 年上市櫃日 K，免 Token、雲端不 403！）
        rows = fetch_cnyes_chart_bars(stock_id, resolution="D", span_seconds=86400 * 600)
        if len(rows) < min_days:
            twse_rows = fetch_twse_stock_day_fallback(stock_id, months=9)
            if len(twse_rows) > len(rows):
                rows = twse_rows
        if len(rows) < min_days:
            fm_rows = _finmind_query("TaiwanStockPrice", stock_id, price_start)
            if len(fm_rows) > len(rows):
                rows = fm_rows
        return rows

    from scrapers.tdcc_scraper import fetch_tdcc_stock_history_official

    fetched_prices: list[dict] = []
    inst_raw: list[dict] = []
    margin_raw: list[dict] = []
    sbl_raw: list[dict] = []
    dt_raw: list[dict] = []
    tdcc_official_rows: list[dict] = []

    tasks: dict[str, object] = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        if need_prices:
            tasks["prices"] = ex.submit(_fetch_prices)
        if need_inst:
            tasks["inst"] = ex.submit(_finmind_query, "TaiwanStockInstitutionalInvestorsBuySell", stock_id, chip_start)
        if need_margin:
            tasks["margin"] = ex.submit(_finmind_query, "TaiwanStockMarginPurchaseShortSale", stock_id, chip_start)
        if need_sbl:
            tasks["sbl"] = ex.submit(_finmind_query, "TaiwanDailyShortSaleBalances", stock_id, chip_start)
        if need_day_trade:
            tasks["dt"] = ex.submit(_finmind_query, "TaiwanStockDayTrading", stock_id, chip_start)
        if need_tdcc:
            tasks["tdcc"] = ex.submit(fetch_tdcc_stock_history_official, stock_id, 52, complete_tdcc_dates, 4)

        for k, fut in tasks.items():
            try:
                val = fut.result()
                if k == "prices":
                    fetched_prices = val
                elif k == "inst":
                    inst_raw = val
                elif k == "margin":
                    margin_raw = val
                elif k == "sbl":
                    sbl_raw = val
                elif k == "dt":
                    dt_raw = val
                elif k == "tdcc":
                    tdcc_official_rows = val
            except Exception as exc:
                logger.debug("Parallel history task %s failed for %s: %s", k, stock_id, exc)

    # 1. 寫入真實歷史日 K
    added_prices = 0
    for row in fetched_prices:
        try:
            td = date.fromisoformat(str(row["date"])[:10])
        except Exception:
            continue
        if td in existing_price_map:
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

        p_obj = DailyPrice(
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
        db.add(p_obj)
        existing_price_map[td] = p_obj
        added_prices += 1

    # 2. 寫入三大法人 + 資券 + 借券
    inst_by_date: dict[date, dict[str, int]] = defaultdict(lambda: {"f": 0, "t": 0, "d": 0})
    margin_by_date: dict[date, tuple[int, int, int, int]] = {}
    sbl_by_date: dict[date, tuple[int, int]] = {}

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

    updated_sbl = 0
    for row in sbl_raw:
        try:
            td = date.fromisoformat(str(row["date"])[:10])
        except Exception:
            continue
        curr_shares = float(row.get("SBLShortSalesCurrentDayBalance") or 0)
        prev_shares = float(row.get("SBLShortSalesPreviousDayBalance") or curr_shares)
        curr_lots = int(round(curr_shares / 1000.0))
        prev_lots = int(round(prev_shares / 1000.0))
        sbl_by_date[td] = (curr_lots, curr_lots - prev_lots)

    all_chip_dates = sorted(set(inst_by_date.keys()) | set(margin_by_date.keys()) | set(sbl_by_date.keys()))
    added_inst = 0
    if all_chip_dates:
        existing_inst_map = {
            r.trade_date: r
            for r in db.query(DailyInstitutional).filter_by(stock_id=stock_id).all()
        }
        for td in all_chip_dates:
            iv = inst_by_date.get(td)
            mv = margin_by_date.get(td)
            sv = sbl_by_date.get(td)
            rec = existing_inst_map.get(td)
            if rec:
                if iv:
                    rec.foreign_net = iv["f"]
                    rec.trust_net = iv["t"]
                    rec.dealer_net = iv["d"]
                    rec.total_inst_net = iv["f"] + iv["t"] + iv["d"]
                if mv:
                    rec.margin_balance, rec.margin_change, rec.short_balance, rec.short_change = mv
                if sv:
                    rec.sbl_balance, rec.sbl_change = sv
                    updated_sbl += 1
            else:
                f_n = iv["f"] if iv else 0
                t_n = iv["t"] if iv else 0
                d_n = iv["d"] if iv else 0
                m_b, m_c, s_b, s_c = mv if mv else (0, 0, 0, 0)
                sbl_b, sbl_c = sv if sv else (0, 0)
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
                        sbl_balance=sbl_b,
                        sbl_change=sbl_c,
                    )
                )
                added_inst += 1
                if sv:
                    updated_sbl += 1

    # 3. 寫入現股當沖
    updated_dt = 0
    if dt_raw and existing_price_map:
        for row in dt_raw:
            try:
                td = date.fromisoformat(str(row["date"])[:10])
            except Exception:
                continue
            p = existing_price_map.get(td)
            if not p:
                continue
            dt_lots = int(round(float(row.get("Volume") or 0) / 1000.0))
            buy_amt = float(row.get("BuyAmount") or 0.0)
            sell_amt = float(row.get("SellAmount") or 0.0)
            pnl_10k = round((sell_amt - buy_amt) / 10000.0, 2)
            ratio = round(min(100.0, (dt_lots / max(1, p.volume)) * 100.0), 1) if p.volume > 0 else 0.0
            if dt_lots > 0 or p.day_trade_volume == 0:
                p.day_trade_volume = dt_lots
                p.day_trade_ratio = ratio
                p.day_trade_pnl_10k = pnl_10k
                updated_dt += 1

    # 先安全提交價格與法人（避免與 TDCC 交叉回滾，並完全捕獲併發唯一鍵衝突杜絕 HTTP 500！）
    if added_prices or added_inst or all_chip_dates or updated_dt:
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            logger.info("Concurrent commit resolved safely for %s prices/inst", stock_id)

    # 4. 寫入近 1 年（全部 51 週）官方 TDCC 1~15 級距完整集保歷史
    added_tdcc = 0
    if need_tdcc and tdcc_official_rows:
        added_tdcc = sync_tdcc_stock_history_official(db, stock_id, rows_override=tdcc_official_rows)

    final_count = db.query(DailyPrice).filter_by(stock_id=stock_id).count()
    tdcc_ok = True
    if need_tdcc:
        tdcc_ok = added_tdcc > 0 or (
            db.query(WeeklyTDCCChip.data_date)
            .filter_by(stock_id=stock_id)
            .group_by(WeeklyTDCCChip.data_date)
            .having(func.count(WeeklyTDCCChip.level) >= 10)
            .count()
            >= 46
        )
    succeeded = (
        final_count >= min_days
        and (not need_inst or bool(inst_by_date))
        and tdcc_ok
    )
    _HISTORY_SYNCED_AT[cache_key] = (now, succeeded)
    logger.info(
        "Backfilled real history for %s (scope=%s, ok=%s, prices=%d): +%d prices, +%d inst, +%d dt, +%d sbl, +%d tdcc",
        stock_id, scope, succeeded, final_count, added_prices, added_inst, updated_dt, updated_sbl, added_tdcc,
    )
    return {
        "skipped": 0,
        "prices": added_prices,
        "inst": added_inst,
        "day_trade": updated_dt,
        "sbl": updated_sbl,
        "tdcc": added_tdcc,
    }


def backfill_prev_week_tdcc_top_stocks(db: Session, limit: int = 160) -> int:
    """
    當資料庫初次同步僅有 1 週 TDCC（尚無法計算週增減 %）且已設定 CHIP_FINMIND_TOKEN 時，
    背景併發向 FinMind 回補近 2 週（14 天）成交最熱絡前 limit 檔非 ETF 個股之集保級距，
    讓「千張大股東增加(%) 前 50 名排行」立即呈現真實週增減百分比！
    """
    if not get_settings().finmind_token:
        return 0
    distinct_dates = (
        db.query(WeeklyTDCCChip.data_date)
        .distinct()
        .order_by(WeeklyTDCCChip.data_date.desc())
        .all()
    )
    if len(distinct_dates) >= 2:
        # 檢查前一個集保日期是否已有 >= 80 檔
        prev_d = distinct_dates[1][0]
        prev_cnt = db.query(WeeklyTDCCChip.stock_id).filter_by(data_date=prev_d).distinct().count()
        if prev_cnt >= 80:
            return 0

    latest_p_date = db.query(DailyPrice.trade_date).order_by(DailyPrice.trade_date.desc()).first()
    if not latest_p_date:
        return 0
    top_rows = (
        db.query(DailyPrice.stock_id)
        .filter(DailyPrice.trade_date == latest_p_date[0], DailyPrice.volume >= 300)
        .order_by(DailyPrice.turnover.desc())
        .limit(limit + 40)
        .all()
    )
    target_sids = [r[0] for r in top_rows if not str(r[0]).startswith("00")][:limit]
    if not target_sids:
        return 0

    today_tw = datetime.now(TAIPEI_TZ).date()
    start_d = (today_tw - timedelta(days=21)).isoformat()

    from concurrent.futures import ThreadPoolExecutor

    def _pull(sid: str) -> tuple[str, list[dict]]:
        return sid, _finmind_query("TaiwanStockHoldingSharesPer", sid, start_d)

    existing_keys = {
        (r[0], r[1], r[2])
        for r in db.query(WeeklyTDCCChip.stock_id, WeeklyTDCCChip.data_date, WeeklyTDCCChip.level)
        .filter(WeeklyTDCCChip.stock_id.in_(target_sids))
        .all()
    }
    to_insert: list[WeeklyTDCCChip] = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for sid, rows in ex.map(_pull, target_sids):
            for row in rows:
                lvl = _FINMIND_TDCC_LEVEL_MAP.get(str(row.get("HoldingSharesLevel") or "").strip())
                if not lvl:
                    continue
                try:
                    dd = date.fromisoformat(str(row["date"])[:10])
                except Exception:
                    continue
                key = (sid, dd, lvl)
                if key in existing_keys:
                    continue
                to_insert.append(
                    WeeklyTDCCChip(
                        stock_id=sid,
                        data_date=dd,
                        level=lvl,
                        holders=int(row.get("people") or 0),
                        shares=int(row.get("unit") or 0),
                        ratio_pct=round(float(row.get("percent") or 0.0), 2),
                    )
                )
                existing_keys.add(key)

    if to_insert:
        for i in range(0, len(to_insert), 2000):
            db.bulk_save_objects(to_insert[i : i + 2000])
        db.commit()
    logger.info("Backfilled previous-week TDCC for %d top stocks (+%d rows)", len(target_sids), len(to_insert))
    return len(to_insert)


def backfill_institutional_20d(db: Session, target_days: int = 20, force_resync_recent: bool = False) -> dict[str, int]:
    """
    補齊近 target_days（預設 20）個「完整官方全市場交易日」的三大法人買賣超：
    - 上市：證交所官方 RWD T86（date=YYYYMMDD，含外資自營商與四捨五入精度校正）
    - 上櫃：櫃買中心官方 dailyTrade JSON（date=YYYY/MM/DD，24 欄完整外資/投信/自營商）
    徹底解決 1日／3日／5日／10日／20日 外資與投信排行因資料庫天數不足導致數值相同或失真的問題！
    """
    from sqlalchemy import func

    # 統計每個日期已有的 TWSE 與 TPEx 法人筆數
    twse_counts = dict(
        db.query(DailyInstitutional.trade_date, func.count(DailyInstitutional.stock_id))
        .join(Stock, DailyInstitutional.stock_id == Stock.stock_id)
        .filter(Stock.market == "TWSE")
        .group_by(DailyInstitutional.trade_date)
        .all()
    )
    tpex_counts = dict(
        db.query(DailyInstitutional.trade_date, func.count(DailyInstitutional.stock_id))
        .join(Stock, DailyInstitutional.stock_id == Stock.stock_id)
        .filter(Stock.market == "TPEx")
        .group_by(DailyInstitutional.trade_date)
        .all()
    )
    complete_dates = {
        d for d, cnt in twse_counts.items() if cnt >= 500 and tpex_counts.get(d, 0) >= 200
    }
    if not force_resync_recent and len(complete_dates) >= target_days:
        return {"skipped": 1, "days_synced": 0, "total_complete_days": len(complete_dates)}

    latest_p = db.query(func.max(DailyPrice.trade_date)).scalar()
    anchor = latest_p or datetime.now(TAIPEI_TZ).date()
    # 往前掃描最多 42 個日曆日的工作日，湊足 target_days 個完整官方交易日
    checked_trading_days = 0
    days_synced = 0
    twse_rows_total = 0
    tpex_rows_total = 0

    for offset in range(0, 42):
        if checked_trading_days >= target_days:
            break
        d = anchor - timedelta(days=offset)
        if d.weekday() >= 5:
            continue

        has_twse = (not force_resync_recent) and twse_counts.get(d, 0) >= 500
        has_tpex = (not force_resync_recent) and tpex_counts.get(d, 0) >= 200
        if has_twse and has_tpex:
            checked_trading_days += 1
            continue

        day_twse = twse_counts.get(d, 0)
        day_tpex = tpex_counts.get(d, 0)
        synced_any = False

        if not has_twse:
            try:
                cnt = sync_twse_institutional(db, trade_date=d)
                if cnt > 0:
                    day_twse = cnt
                    twse_rows_total += cnt
                    synced_any = True
            except Exception as exc:
                logger.debug("TWSE T86 backfill %s failed: %s", d, exc)

        # 若該日 TWSE 有開盤（>= 200 筆），才去抓同日 TPEx（避免休市日多打一次）
        if not has_tpex and day_twse >= 200:
            try:
                cnt = sync_tpex_institutional_by_date(db, trade_date=d)
                if cnt > 0:
                    day_tpex = cnt
                    tpex_rows_total += cnt
                    synced_any = True
            except Exception as exc:
                logger.debug("TPEx inst backfill %s failed: %s", d, exc)

        if day_twse >= 500 and day_tpex >= 200:
            complete_dates.add(d)
            checked_trading_days += 1
        if synced_any:
            days_synced += 1
            time.sleep(0.18)

    logger.info(
        "Backfilled 20d official institutional data: +%d days (TWSE +%d, TPEx +%d), total=%d complete days",
        days_synced, twse_rows_total, tpex_rows_total, len(complete_dates),
    )
    return {
        "skipped": 0,
        "days_synced": days_synced,
        "twse_rows": twse_rows_total,
        "tpex_rows": tpex_rows_total,
        "total_complete_days": len(complete_dates),
    }
