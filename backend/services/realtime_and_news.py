from __future__ import annotations

import logging
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import httpx
from sqlalchemy.orm import Session

from models.entities import DailyPrice, Stock, StockNews
from services.cache import cache_service
from services.history_sync import ensure_real_stock_history, fetch_cnyes_chart_bars
from services.indicators import enrich_kline_bars, resample_ohlcv

logger = logging.getLogger(__name__)

TAIPEI_TZ = timezone(timedelta(hours=8))
# 盤中記憶體分時走勢暫存（當 Yahoo 在雲端受限時，由 TWSE MIS 即時採樣補齊分時折線）
_LIVE_INTRADAY_TICKS: dict[str, tuple[str, list[dict]]] = {}


def is_taiwan_market_open(now: datetime | None = None) -> bool:
    dt = now or datetime.now(TAIPEI_TZ)
    if dt.weekday() >= 5:
        return False
    hm = dt.hour * 100 + dt.minute
    return 900 <= hm <= 1335


def _record_live_tick(stock_id: str, trade_date_str: str, time_str: str, price: float, volume: int) -> None:
    if price <= 0 or not time_str:
        return
    hm = time_str[:5]
    prev_day, pts = _LIVE_INTRADAY_TICKS.get(stock_id, ("", []))
    if prev_day != trade_date_str:
        pts = []
    if pts and pts[-1]["time"] == hm:
        pts[-1]["price"] = round(price, 2)
        pts[-1]["volume"] = max(pts[-1]["volume"], volume)
    else:
        prev_v = pts[-1]["cum_vol"] if pts else 0
        delta_v = max(0, volume - prev_v) if prev_v > 0 else 0
        cum_p = sum(p["price"] for p in pts) + price
        avg_p = round(cum_p / (len(pts) + 1), 2)
        pts.append({"time": hm, "price": round(price, 2), "avg_price": avg_p, "volume": delta_v, "cum_vol": volume})
        if len(pts) > 280:
            pts = pts[-280:]
    _LIVE_INTRADAY_TICKS[stock_id] = (trade_date_str, pts)


def _parse_mis_date_iso(d_str: str | None) -> str:
    s = str(d_str or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_batch_realtime_quotes(db: Session, stock_ids: list[str]) -> dict:
    """
    透過官方 TWSE MIS 單次批次抓取大盤（加權 t00、櫃買 o00）＋ 最多 50 檔個股即時報價！
    附 4 秒快取避免高頻重複打交易所，供前端盤中每 5 秒動態跳動與後端即時覆寫使用。
    """
    clean_ids = list(dict.fromkeys(s.strip() for s in stock_ids if s.strip()))[:50]
    cache_key = f"mis:batch:{','.join(sorted(clean_ids))}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    stock_markets = {
        s.stock_id: s.market
        for s in db.query(Stock).filter(Stock.stock_id.in_(clean_ids)).all()
    } if clean_ids else {}

    channels = ["tse_t00.tw", "otc_o00.tw"]
    for sid in clean_ids:
        prefix = "otc" if stock_markets.get(sid) == "TPEx" else "tse"
        channels.append(f"{prefix}_{sid}.tw")

    now_tw = datetime.now(TAIPEI_TZ)
    result: dict = {
        "is_market_open": is_taiwan_market_open(now_tw),
        "server_time": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        "taiex": None,
        "tpex": None,
        "quotes": {},
    }

    try:
        # 每次請求最多送 30 檔避免 URL 過長或 MIS 忽略後段
        idx_channels = ["tse_t00.tw", "otc_o00.tw"]
        stock_channels = channels[2:]
        batches: list[list[str]] = [idx_channels + stock_channels[:28]]
        if len(stock_channels) > 28:
            batches.append(stock_channels[28:50])

        with httpx.Client(timeout=6.0, headers=HTTP_HEADERS) as client:
            for ch_group in batches:
                if not ch_group:
                    continue
                url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={'|'.join(ch_group)}&json=1&delay=0"
                r = client.get(url)
                if r.status_code != 200:
                    continue
                for m in r.json().get("msgArray") or []:
                    code = str(m.get("c") or "").strip()
                    prev_c = _safe_float(m.get("y"))
                    last_p = _safe_float(m.get("z"))
                    if last_p <= 0:
                        bids = _split_mis_levels(m.get("b"), m.get("g"))
                        asks = _split_mis_levels(m.get("a"), m.get("f"))
                        last_p = bids[0]["price"] if bids else (asks[0]["price"] if asks else prev_c)
                    if last_p <= 0:
                        continue
                    chg = round(last_p - prev_c, 2) if prev_c > 0 else 0.0
                    chg_pct = round((chg / prev_c) * 100.0, 2) if prev_c > 0 else 0.0
                    vol_lots = int(round(_safe_float(m.get("v"))))
                    d_str = str(m.get("d") or "")
                    t_str = str(m.get("t") or "")
                    entry = {
                        "stock_id": code,
                        "name": str(m.get("n") or code),
                        "price": round(last_p, 2),
                        "prev_close": round(prev_c, 2),
                        "change": chg,
                        "change_pct": chg_pct,
                        "volume": vol_lots,
                        "open": round(_safe_float(m.get("o"), last_p), 2),
                        "high": round(_safe_float(m.get("h"), last_p), 2),
                        "low": round(_safe_float(m.get("l"), last_p), 2),
                        "trade_date": _parse_mis_date_iso(d_str),
                        "updated_time": f"{d_str} {t_str}".strip(),
                    }
                    if code == "t00":
                        result["taiex"] = entry
                    elif code == "o00":
                        result["tpex"] = entry
                    else:
                        result["quotes"][code] = entry
                        _record_live_tick(code, d_str, t_str, last_p, vol_lots)
    except Exception as exc:
        logger.debug("TWSE MIS batch fetch failed: %s", exc)

    cache_service.set_json(cache_key, result, ttl_seconds=4)
    return result


def fetch_batch_intraday_sparklines(db: Session, stock_ids: list[str]) -> dict:
    """
    批次併發抓取最多 50 檔股票之「當日 5 分鐘即時分時走勢縮圖點位」（鉅亨網 Cnyes res=5，60 秒快取）：
    供排行清單在股價右側呈現即時走勢圖縮圖（含昨收參考價）。
    """
    from concurrent.futures import ThreadPoolExecutor

    clean_ids = list(dict.fromkeys(s.strip() for s in stock_ids if s.strip()))[:50]
    if not clean_ids:
        return {"sparklines": {}}

    cache_key = f"sparklines:5m:{','.join(sorted(clean_ids))}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    def _fetch_one(sid: str) -> tuple[str, list[float]]:
        try:
            bars = fetch_cnyes_chart_bars(sid, resolution="5", span_seconds=86400 * 5)
            if not bars:
                return sid, []
            latest_day = bars[-1]["date"]
            day_closes = [round(float(b["close"]), 2) for b in bars if b["date"] == latest_day]
            # 若最新交易日點位過少，改取最後 24 根 5 分 K
            if len(day_closes) < 4:
                day_closes = [round(float(b["close"]), 2) for b in bars[-24:]]
            return sid, day_closes
        except Exception:
            return sid, []

    spark_map: dict[str, list[float]] = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for sid, pts in ex.map(_fetch_one, clean_ids):
            if pts:
                spark_map[sid] = pts

    result = {"sparklines": spark_map}
    cache_service.set_json(cache_key, result, ttl_seconds=60)
    return result
HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
}

INTERVAL_TO_YAHOO: dict[str, tuple[str, str, int]] = {
    # interval: (yahoo_interval, yahoo_range, cache_ttl_sec)
    "1d": ("1d", "2y", 600),
    "1wk": ("1wk", "5y", 900),
    "1mo": ("1mo", "10y", 1800),
    "60m": ("60m", "60d", 120),
    "30m": ("30m", "60d", 120),
    "15m": ("15m", "30d", 90),
    "5m": ("5m", "10d", 60),
    "1m": ("1m", "5d", 30),
}


def _safe_float(val: str | float | int | None, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").strip()
    if not s or s in ("-", "--", "---"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _split_mis_levels(prices_raw: str | None, vols_raw: str | None) -> list[dict]:
    p_list = [x for x in str(prices_raw or "").split("_") if x.strip() and x.strip() != "-"]
    v_list = [x for x in str(vols_raw or "").split("_") if x.strip() and x.strip() != "-"]
    out: list[dict] = []
    for p_s, v_s in zip(p_list[:5], v_list[:5]):
        p = _safe_float(p_s)
        v = int(round(_safe_float(v_s)))
        if p > 0:
            out.append({"price": round(p, 2), "volume": v})
    return out


def _yahoo_symbol(stock_id: str, market: str) -> str:
    return f"{stock_id}.TWO" if market == "TPEx" else f"{stock_id}.TW"


def fetch_intraday_data(db: Session, stock_id: str) -> dict:
    """
    即時分時走勢與五檔委買賣報價：
    1) TWSE MIS（官方即時價量、開高低、漲停／跌停／昨收、五檔委買委賣）
    2) Yahoo Finance 1m（當日 09:00–13:30 逐分鐘走勢、分時量柱與即時均價線 VWAP）
    """
    cache_key = f"intraday:{stock_id}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    stock = db.query(Stock).filter_by(stock_id=stock_id).first()
    market = stock.market if stock else "TWSE"
    name = stock.name if stock else stock_id

    latest_db = (
        db.query(DailyPrice)
        .filter_by(stock_id=stock_id)
        .order_by(DailyPrice.trade_date.desc())
        .first()
    )

    quote_info = {
        "stock_id": stock_id,
        "name": name,
        "market": market,
        "price": latest_db.close if latest_db else 0.0,
        "prev_close": round((latest_db.close - latest_db.change), 2) if latest_db else 0.0,
        "open": latest_db.open if latest_db else 0.0,
        "high": latest_db.high if latest_db else 0.0,
        "low": latest_db.low if latest_db else 0.0,
        "limit_up": round((latest_db.close - latest_db.change) * 1.1, 2) if latest_db else 0.0,
        "limit_down": round((latest_db.close - latest_db.change) * 0.9, 2) if latest_db else 0.0,
        "volume": latest_db.volume if latest_db else 0,
        "change": latest_db.change if latest_db else 0.0,
        "change_pct": latest_db.change_pct if latest_db else 0.0,
        "amplitude_pct": 0.0,
        "updated_time": str(latest_db.trade_date) if latest_db else "",
        "bids": [],
        "asks": [],
        "inner_ratio_pct": 48.0,
        "outer_ratio_pct": 52.0,
        "source": "db_fallback",
    }

    # 1. TWSE MIS 即時五檔與最新價量
    prefix = "otc" if market == "TPEx" else "tse"
    alt_prefix = "tse" if prefix == "otc" else "otc"
    try:
        with httpx.Client(timeout=8.0, headers=HTTP_HEADERS) as client:
            mis_url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={prefix}_{stock_id}.tw|{alt_prefix}_{stock_id}.tw&json=1&delay=0"
            r = client.get(mis_url)
            if r.status_code == 200:
                arr = r.json().get("msgArray") or []
                m = next((x for x in arr if x.get("c") == stock_id and (_safe_float(x.get("y")) > 0 or _safe_float(x.get("z")) > 0)), None)
                if m:
                    prev_c = _safe_float(m.get("y"), quote_info["prev_close"])
                    bids = _split_mis_levels(m.get("b"), m.get("g"))
                    asks = _split_mis_levels(m.get("a"), m.get("f"))
                    last_p = _safe_float(m.get("z"))
                    if last_p <= 0:
                        last_p = bids[0]["price"] if bids else prev_c
                    open_p = _safe_float(m.get("o"), last_p)
                    high_p = _safe_float(m.get("h"), last_p)
                    low_p = _safe_float(m.get("l"), last_p)
                    limit_u = _safe_float(m.get("u"), round(prev_c * 1.1, 2))
                    limit_d = _safe_float(m.get("w"), round(prev_c * 0.9, 2))
                    vol_lots = int(round(_safe_float(m.get("v"), quote_info["volume"])))
                    chg = round(last_p - prev_c, 2) if prev_c > 0 else 0.0
                    chg_pct = round((chg / prev_c) * 100.0, 2) if prev_c > 0 else 0.0
                    amp_pct = round(((high_p - low_p) / prev_c) * 100.0, 2) if prev_c > 0 else 0.0

                    tot_bid = sum(x["volume"] for x in bids)
                    tot_ask = sum(x["volume"] for x in asks)
                    tot_ob = tot_bid + tot_ask
                    outer_pct = round((tot_bid / tot_ob) * 100.0, 1) if tot_ob > 0 else 50.0

                    quote_info.update(
                        {
                            "name": m.get("n") or name,
                            "price": round(last_p, 2),
                            "prev_close": round(prev_c, 2),
                            "open": round(open_p, 2),
                            "high": round(high_p, 2),
                            "low": round(low_p, 2),
                            "limit_up": round(limit_u, 2),
                            "limit_down": round(limit_d, 2),
                            "volume": vol_lots,
                            "change": chg,
                            "change_pct": chg_pct,
                            "amplitude_pct": amp_pct,
                            "updated_time": f"{m.get('d', '')} {m.get('t', '')}".strip(),
                            "bids": bids,
                            "asks": asks,
                            "outer_ratio_pct": outer_pct,
                            "inner_ratio_pct": round(100.0 - outer_pct, 1),
                            "source": "twse_mis",
                        }
                    )
                    _record_live_tick(stock_id, str(m.get("d") or ""), str(m.get("t") or ""), last_p, vol_lots)
    except Exception as exc:
        logger.debug("TWSE MIS fetch failed for %s: %s", stock_id, exc)

    # 2. 分時走勢點（09:00–13:30 每分鐘完整點位）：優先鉅亨網 Cnyes resolution=1（不擋雲端 IP、上市櫃通吃 266 點！）
    points: list[dict] = []
    intraday_source = quote_info["source"]
    try:
        cnyes_1m = fetch_cnyes_chart_bars(stock_id, resolution="1", span_seconds=86400 * 5)
        if cnyes_1m:
            latest_day = cnyes_1m[-1]["date"]
            day_bars = [b for b in cnyes_1m if b["date"] == latest_day]
            cum_pv = 0.0
            cum_v = 0.0
            for b in day_bars:
                price = float(b["close"])
                vol_lots = max(0, int(b["volume"]))
                w = max(1, vol_lots)
                cum_pv += price * w
                cum_v += w
                points.append(
                    {
                        "time": b["time"],
                        "price": round(price, 2),
                        "avg_price": round(cum_pv / cum_v, 2),
                        "volume": vol_lots,
                    }
                )
            intraday_source = "twse_mis_cnyes_1m" if quote_info["source"] == "twse_mis" else "cnyes_1m"
            # 若 DB/MIS 缺少開高低收，順手補上 Cnyes 當日真實價位
            if quote_info["price"] <= 0 and day_bars:
                quote_info["price"] = day_bars[-1]["close"]
                quote_info["open"] = day_bars[0]["open"]
                quote_info["high"] = max(x["high"] for x in day_bars)
                quote_info["low"] = min(x["low"] for x in day_bars)
    except Exception as exc:
        logger.debug("Cnyes 1m intraday fetch failed for %s: %s", stock_id, exc)

    # 備援：即時 MIS 採樣點，或由開高低收組成簡化走勢
    if not points:
        _, live_pts = _LIVE_INTRADAY_TICKS.get(stock_id, ("", []))
        if len(live_pts) >= 2:
            points = [{"time": x["time"], "price": x["price"], "avg_price": x["avg_price"], "volume": x["volume"]} for x in live_pts]
        elif quote_info["open"] > 0 and quote_info["price"] > 0:
            o_p, h_p, l_p, c_p = quote_info["open"], quote_info["high"], quote_info["low"], quote_info["price"]
            avg_p = round((o_p + h_p + l_p + c_p) / 4.0, 2)
            v_part = max(1, quote_info["volume"] // 4)
            points = [
                {"time": "09:00", "price": o_p, "avg_price": o_p, "volume": v_part},
                {"time": "10:30", "price": h_p if c_p >= o_p else l_p, "avg_price": round((o_p + h_p) / 2, 2), "volume": v_part},
                {"time": "12:00", "price": l_p if c_p >= o_p else h_p, "avg_price": avg_p, "volume": v_part},
                {"time": "13:30", "price": c_p, "avg_price": avg_p, "volume": v_part},
            ]

    quote_info["source"] = intraday_source
    if quote_info["amplitude_pct"] == 0.0 and quote_info["prev_close"] > 0 and quote_info["high"] > 0:
        quote_info["amplitude_pct"] = round(((quote_info["high"] - quote_info["low"]) / quote_info["prev_close"]) * 100.0, 2)

    result = {"quote": quote_info, "points": points, "is_market_open": is_taiwan_market_open()}
    cache_service.set_json(cache_key, result, ttl_seconds=6)
    return result


def _resample_intraday_minutes(bars_5m: list[dict], target_minutes: int) -> list[dict]:
    """將 5 分鐘 K 線精準聚合為 15分／30分／60分 K 線"""
    if target_minutes <= 5 or not bars_5m:
        return bars_5m
    buckets: dict[int, list[dict]] = {}
    bucket_sec = target_minutes * 60
    for b in bars_5m:
        ts = int(b.get("ts") or 0)
        key = (ts // bucket_sec) * bucket_sec
        buckets.setdefault(key, []).append(b)
    out: list[dict] = []
    for k in sorted(buckets.keys()):
        grp = buckets[k]
        dt = datetime.fromtimestamp(k, tz=TAIPEI_TZ)
        out.append(
            {
                "time": dt.strftime("%m/%d %H:%M"),
                "open": grp[0]["open"],
                "high": max(x["high"] for x in grp),
                "low": min(x["low"] for x in grp),
                "close": grp[-1]["close"],
                "volume": sum(int(x.get("volume", 0)) for x in grp),
            }
        )
    return out


def fetch_multi_interval_kline(
    db: Session,
    stock_id: str,
    interval: str = "1d",
    adjusted: bool = False,
    limit: int = 120,
) -> dict:
    """
    極速真實多週期 K 線服務（支援 1d / 1wk / 1mo / 60m / 30m / 15m / 5m / 1m）：
    - 1d：FinMind + 鉅亨網 Cnyes + TWSE STOCK_DAY 三重備援拉足 360+ 交易日存入 PostgreSQL，確保 60MA 全圖連續！
    - 1wk / 1mo：優先鉅亨網 5年週K (258週) / 10年月K (121月)，確保週月線皆具備完整 60MA！
    - 1m / 5m / 15m / 30m / 60m：由鉅亨網 1m / 5m 實時聚合，完全不依賴會封鎖雲端 IP 的 Yahoo！
    """
    if interval not in INTERVAL_TO_YAHOO:
        interval = "1d"

    cache_key = f"kline:{stock_id}:{interval}:{int(adjusted)}:{limit}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    _y_int, _y_range, ttl = INTERVAL_TO_YAHOO[interval]
    raw_bars: list[dict] = []
    source = "finmind_db"
    note = ""

    if interval == "1d":
        # 要求至少 160 根日 K，讓顯示近 100 根時從最左側第 1 根就有完整的 60MA！
        ensure_real_stock_history(db, stock_id, min_days=160, include_full_chips=False)
        db_rows = (
            db.query(DailyPrice)
            .filter_by(stock_id=stock_id)
            .order_by(DailyPrice.trade_date.asc())
            .all()
        )
        raw_bars = [
            {"time": r.trade_date.isoformat(), "open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume}
            for r in db_rows
        ]
    elif interval in ("1wk", "1mo"):
        c_res = "W" if interval == "1wk" else "M"
        span = 86400 * 2200 if interval == "1wk" else 86400 * 4500
        c_bars = fetch_cnyes_chart_bars(stock_id, resolution=c_res, span_seconds=span)
        if c_bars:
            source = "cnyes_multi"
            raw_bars = [
                {"time": b["time"], "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": b["volume"]}
                for b in c_bars
            ]
        else:
            ensure_real_stock_history(db, stock_id, min_days=160)
            db_rows = db.query(DailyPrice).filter_by(stock_id=stock_id).order_by(DailyPrice.trade_date.asc()).all()
            daily_bars = [
                {"time": r.trade_date.isoformat(), "open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume}
                for r in db_rows
            ]
            raw_bars = resample_ohlcv(daily_bars, interval)
    else:
        # 分鐘線（1m / 5m / 15m / 30m / 60m）：由鉅亨網 1m / 5m 直接提供與聚合
        mins = int(interval.replace("m", ""))
        if mins == 1:
            c_bars = fetch_cnyes_chart_bars(stock_id, resolution="1", span_seconds=86400 * 5)
            source = "cnyes_1m"
            raw_bars = [
                {"time": f"{b['date'][5:]} {b['time']}", "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": b["volume"]}
                for b in c_bars
            ]
        else:
            c_bars = fetch_cnyes_chart_bars(stock_id, resolution="5", span_seconds=86400 * 25)
            source = f"cnyes_{mins}m"
            raw_bars = _resample_intraday_minutes(c_bars, mins) if mins > 5 else [
                {"time": b["time"], "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": b["volume"]}
                for b in c_bars
            ]

        if not raw_bars:
            source = "database_fallback"
            note = "暫無分鐘線資料，自動顯示真實日線"
            ensure_real_stock_history(db, stock_id, min_days=160)
            db_rows = db.query(DailyPrice).filter_by(stock_id=stock_id).order_by(DailyPrice.trade_date.asc()).all()
            raw_bars = [
                {"time": r.trade_date.isoformat(), "open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume}
                for r in db_rows
            ]

    enriched = enrich_kline_bars(raw_bars)
    sliced = enriched[-limit:] if len(enriched) > limit else enriched

    result = {
        "stock_id": stock_id,
        "interval": interval,
        "adjusted": adjusted,
        "source": source,
        "note": note,
        "count": len(sliced),
        "bars": sliced,
    }
    # 避免快取資料筆數過少的異常結果
    cache_service.set_json(cache_key, result, ttl_seconds=ttl if len(sliced) >= 10 else 5)
    return result


def parse_google_news_rss(xml_bytes: bytes, limit: int = 15) -> list[dict]:
    """解析 Google News 台灣財經 RSS，抽取標題、媒體名稱、發佈時間與原報導網址"""
    root = ET.fromstring(xml_bytes)
    items: list[dict] = []
    for idx, node in enumerate(root.findall(".//item")[:limit]):
        raw_title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        source_el = node.find("source")
        source = (source_el.text.strip() if source_el is not None and source_el.text else "財經媒體")
        # 移除標題尾端重複的 " - 媒體名稱"
        clean_title = raw_title
        if f" - {source}" in clean_title:
            clean_title = clean_title.rsplit(f" - {source}", 1)[0].strip()

        pub_raw = node.findtext("pubDate") or ""
        pub_display = pub_raw
        try:
            dt = parsedate_to_datetime(pub_raw).astimezone(TAIPEI_TZ)
            pub_display = dt.strftime("%Y/%m/%d %H:%M")
        except Exception:
            pass

        category = "重訊" if any(k in clean_title for k in ("重訊", "公告", "董事會", "股東會", "除權", "除息")) else (
            "營收" if any(k in clean_title for k in ("營收", "EPS", "獲利", "財報", "毛利")) else "財經"
        )
        sentiment = "bullish" if any(k in clean_title for k in ("大漲", "漲停", "創高", "看旺", "買超", "年增", "利多")) else (
            "bearish" if any(k in clean_title for k in ("大跌", "跌停", "重挫", "賣超", "年減", "虧損", "利空")) else "neutral"
        )

        items.append(
            {
                "id": f"rss-{idx}",
                "title": clean_title,
                "source": source,
                "published_at": pub_display,
                "url": link,
                "category": category,
                "sentiment": sentiment,
                "summary": "",
            }
        )
    return items


def fetch_media_news(db: Session, stock_id: str, limit: int = 15) -> dict:
    """整合台灣各大電子財經媒體（鉅亨網、經濟日報、工商時報、Yahoo 股市、MoneyDJ 等）最新相關報導"""
    cache_key = f"news:{stock_id}:{limit}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    stock = db.query(Stock).filter_by(stock_id=stock_id).first()
    name = stock.name if stock else stock_id

    articles: list[dict] = []
    source_tag = "google_news_tw"
    try:
        query_str = f"{stock_id} {name} (鉅亨 OR 經濟日報 OR 工商時報 OR MoneyDJ OR Yahoo股市 OR 營收 OR 股價 OR 公告)"
        encoded_q = urllib.parse.quote(query_str)
        url = f"https://news.google.com/rss/search?q={encoded_q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        with httpx.Client(timeout=10.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code == 200:
                articles = parse_google_news_rss(r.content, limit=limit)
    except Exception as exc:
        logger.debug("Google News RSS fetch failed for %s: %s", stock_id, exc)

    if not articles:
        source_tag = "database"
        db_news = (
            db.query(StockNews)
            .filter_by(stock_id=stock_id)
            .order_by(StockNews.published_at.desc())
            .limit(limit)
            .all()
        )
        articles = [
            {
                "id": f"db-{n.id}",
                "title": n.title,
                "source": n.source,
                "published_at": n.published_at.strftime("%Y/%m/%d %H:%M"),
                "url": n.url,
                "category": "財經",
                "sentiment": n.sentiment,
                "summary": n.summary,
            }
            for n in db_news
        ]

    result = {
        "stock_id": stock_id,
        "stock_name": name,
        "source": source_tag,
        "items": articles,
    }
    cache_service.set_json(cache_key, result, ttl_seconds=900)
    return result
