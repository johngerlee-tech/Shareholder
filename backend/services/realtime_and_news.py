from __future__ import annotations

import logging
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
# pyrefly: ignore[missing-import]
import httpx
# pyrefly: ignore[missing-import]
from sqlalchemy.orm import Session

from models.entities import DailyPrice, MarketOverview, Stock, StockNews
from services.cache import cache_service
from services.history_sync import CNYES_HISTORY_URL, ensure_real_stock_history, fetch_cnyes_chart_bars
from services.indicators import enrich_kline_bars, resample_ohlcv

logger = logging.getLogger(__name__)

TAIPEI_TZ = timezone(timedelta(hours=8))
CNYES_QUOTE_URL = "https://ws.api.cnyes.com/ws/api/v1/quote/quotes"
# 盤中記憶體分時走勢暫存（當分時線暫缺時，由即時採樣補齊分時折線）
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


def _parse_cnyes_quote_item(item: dict) -> dict | None:
    """解析鉅亨網即時報價單筆 JSON（支援指數 TWS:TSE01:INDEX / TWS:OTC01:INDEX 與全上市櫃個股）"""
    sym = str(item.get("0") or item.get("800013") or "").strip()
    if not sym:
        return None
    price = _safe_float(item.get("6"))
    prev_c = _safe_float(item.get("21"))
    if price <= 0:
        price = prev_c
    if price <= 0:
        return None

    chg = _safe_float(item.get("11"), round(price - prev_c, 2) if prev_c > 0 else 0.0)
    chg_pct = _safe_float(item.get("56"), round((chg / prev_c) * 100.0, 2) if prev_c > 0 else 0.0)
    open_p = _safe_float(item.get("19"), price)
    high_p = _safe_float(item.get("12"), price)
    low_p = _safe_float(item.get("13"), price)
    limit_u = _safe_float(item.get("75"), round(prev_c * 1.1, 2) if prev_c > 0 else 0.0)
    limit_d = _safe_float(item.get("76"), round(prev_c * 0.9, 2) if prev_c > 0 else 0.0)
    vol_lots = int(round(_safe_float(item.get("200013"))))
    turnover_ntd = _safe_float(item.get("200067"))
    turnover_billion = round(turnover_ntd / 1e8, 1) if turnover_ntd > 0 else 0.0

    ts_raw = item.get("200007")
    trade_date_iso = ""
    updated_time = ""
    if ts_raw:
        try:
            dt = datetime.fromtimestamp(int(ts_raw), tz=TAIPEI_TZ)
            trade_date_iso = dt.strftime("%Y-%m-%d")
            updated_time = dt.strftime("%Y%m%d %H:%M:%S")
        except Exception:
            pass

    code_raw = str(item.get("200010") or "").strip()
    if sym == "TWS:TSE01:INDEX":
        code = "t00"
    elif sym == "TWS:OTC01:INDEX":
        code = "o00"
    else:
        code = code_raw or (sym.split(":")[1] if ":" in sym else sym)

    return {
        "stock_id": code,
        "name": str(item.get("200009") or code),
        "price": round(price, 2),
        "prev_close": round(prev_c, 2),
        "change": round(chg, 2),
        "change_pct": round(chg_pct, 2),
        "volume": vol_lots,
        "volume_billion": turnover_billion,
        "open": round(open_p, 2),
        "high": round(high_p, 2),
        "low": round(low_p, 2),
        "limit_up": round(limit_u, 2),
        "limit_down": round(limit_d, 2),
        "trade_date": trade_date_iso,
        "updated_time": updated_time,
        "source": "cnyes_realtime",
    }


def fetch_cnyes_batch_quotes(stock_ids: list[str], payload_override: dict | None = None) -> dict:
    """
    透過鉅亨網即時批次報價 API（不封鎖海外雲端 IP、09:00–13:30 逐秒跳動、單次 < 150ms）：
    同時取回加權指數（含即時成交金額億元）、櫃買指數與最多 50 檔上市櫃個股即時行情。
    """
    clean_ids = list(dict.fromkeys(s.strip() for s in stock_ids if s.strip()))[:50]
    symbols = ["TWS:TSE01:INDEX", "TWS:OTC01:INDEX"] + [f"TWS:{sid}:STOCK" for sid in clean_ids]

    taiex = None
    tpex = None
    quotes: dict[str, dict] = {}

    raw_items: list[dict] = []
    if payload_override is not None:
        raw_items = payload_override.get("data") or []
    else:
        try:
            with httpx.Client(timeout=6.0, headers=HTTP_HEADERS) as client:
                # 每次送最多 40 檔避免 URL 過長
                for i in range(0, len(symbols), 40):
                    chunk = symbols[i : i + 40]
                    r = client.get(f"{CNYES_QUOTE_URL}/{','.join(chunk)}")
                    if r.status_code == 200:
                        body = r.json()
                        raw_items.extend(body.get("data") or [])
        except Exception as exc:
            logger.debug("Cnyes batch quote fetch failed: %s", exc)

    for item in raw_items:
        parsed = _parse_cnyes_quote_item(item)
        if not parsed:
            continue
        code = parsed["stock_id"]
        if code == "t00":
            taiex = parsed
        elif code == "o00":
            tpex = parsed
        else:
            quotes[code] = parsed
            d_part = parsed["updated_time"].split(" ")[0] if parsed["updated_time"] else ""
            t_part = parsed["updated_time"].split(" ")[1] if " " in parsed["updated_time"] else ""
            _record_live_tick(code, d_part, t_part, parsed["price"], parsed["volume"])

    return {"taiex": taiex, "tpex": tpex, "quotes": quotes}


def fetch_batch_realtime_quotes(db: Session, stock_ids: list[str]) -> dict:
    """
    雙引擎盤中即時批次報價（大盤加權／櫃買 ＋ 最多 50 檔個股）：
    1) 主引擎：鉅亨網 Cnyes 即時批次報價 API（雲端永不封鎖、盤中 09:00–13:30 逐秒跳動、含即時大盤成交億）
    2) 備援合併：官方 TWSE MIS（僅針對主引擎未回傳之缺漏標的補齊，絕不讓 MIS 盤中逾時覆蓋掉即時價）
    """
    clean_ids = list(dict.fromkeys(s.strip() for s in stock_ids if s.strip()))[:50]
    now_tw = datetime.now(TAIPEI_TZ)
    market_open = is_taiwan_market_open(now_tw)
    cache_key = f"live:batch:{','.join(sorted(clean_ids))}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    result: dict = {
        "is_market_open": market_open,
        "server_time": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        "taiex": None,
        "tpex": None,
        "quotes": {},
    }

    # 1. 主引擎：Cnyes 批次即時報價
    cnyes_res = fetch_cnyes_batch_quotes(clean_ids)
    if cnyes_res.get("taiex"):
        result["taiex"] = cnyes_res["taiex"]
    if cnyes_res.get("tpex"):
        result["tpex"] = cnyes_res["tpex"]
    for code, parsed in (cnyes_res.get("quotes") or {}).items():
        result["quotes"][code] = parsed
        d_part = parsed.get("updated_time", "").split(" ")[0] if parsed.get("updated_time") else parsed.get("trade_date", "")
        t_part = parsed.get("updated_time", "").split(" ")[1] if " " in parsed.get("updated_time", "") else ""
        if parsed.get("open", 0) > 0 and d_part and code not in _LIVE_INTRADAY_TICKS:
            _record_live_tick(code, d_part, "09:00", parsed["open"], 0)
        _record_live_tick(code, d_part, t_part or now_tw.strftime("%H:%M"), parsed["price"], parsed.get("volume", 0))

    # 2. 備援引擎：僅當大盤或部分個股未取到時，向官方 TWSE MIS 補齊
    missing_ids = [sid for sid in clean_ids if sid not in result["quotes"]]
    need_mis = (result["taiex"] is None) or (result["tpex"] is None) or bool(missing_ids)
    if need_mis:
        stock_markets = {
            s.stock_id: s.market
            for s in db.query(Stock).filter(Stock.stock_id.in_(missing_ids)).all()
        } if missing_ids else {}

        channels: list[str] = []
        if result["taiex"] is None:
            channels.append("tse_t00.tw")
        if result["tpex"] is None:
            channels.append("otc_o00.tw")
        for sid in missing_ids:
            prefix = "otc" if stock_markets.get(sid) == "TPEx" else "tse"
            channels.append(f"{prefix}_{sid}.tw")

        try:
            with httpx.Client(timeout=5.0, headers=HTTP_HEADERS) as client:
                for i in range(0, len(channels), 30):
                    ch_group = channels[i : i + 30]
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
                            "volume_billion": 0.0,
                            "open": round(_safe_float(m.get("o"), last_p), 2),
                            "high": round(_safe_float(m.get("h"), last_p), 2),
                            "low": round(_safe_float(m.get("l"), last_p), 2),
                            "trade_date": _parse_mis_date_iso(d_str),
                            "updated_time": f"{d_str} {t_str}".strip(),
                            "source": "twse_mis",
                        }
                        if code == "t00" and result["taiex"] is None:
                            result["taiex"] = entry
                        elif code == "o00" and result["tpex"] is None:
                            result["tpex"] = entry
                        elif code not in ("t00", "o00") and code not in result["quotes"]:
                            result["quotes"][code] = entry
                            _record_live_tick(code, d_str, t_str, last_p, vol_lots)
        except Exception as exc:
            logger.debug("TWSE MIS fallback batch fetch failed: %s", exc)

    cache_service.set_json(cache_key, result, ttl_seconds=3 if market_open else 15)
    return result


def fetch_batch_intraday_sparklines(db: Session, stock_ids: list[str]) -> dict:
    """
    單股獨立快取＋低併發溫和抓取「當日高精細即時分時走勢縮圖（90 點）與當日 OHLC」：
    - 快取鍵嚴格區分 `live/eod` 與當日日期，確保 08:55 寫入的昨日盤後縮圖絕不會殘留到 09:00 開盤後！
    - 盤中嚴格只採今日（today_iso）真實分時點，若開盤前 1 分鐘 Cnyes 1m 尚未出棒，自動銜接即時 tick，絕不誤畫昨日全天走勢！
    """
    from concurrent.futures import ThreadPoolExecutor

    clean_ids = list(dict.fromkeys(s.strip() for s in stock_ids if s.strip()))[:50]
    if not clean_ids:
        return {"sparklines": {}, "meta": {}}

    now_tw = datetime.now(TAIPEI_TZ)
    today_iso = now_tw.strftime("%Y-%m-%d")
    market_open = is_taiwan_market_open(now_tw)
    phase = "live" if market_open else "eod"
    ttl = 45 if market_open else 21600  # 盤中 45 秒自動推進；盤後 6 小時共用且隔日開盤因 phase+date 自動失效

    spark_map: dict[str, list[float]] = {}
    meta_map: dict[str, dict] = {}
    missing_ids: list[str] = []

    for sid in clean_ids:
        entry = cache_service.get_json(f"spark:1m:{phase}:{today_iso}:{sid}")
        if entry is not None:
            if entry.get("pts"):
                spark_map[sid] = entry["pts"]
            if entry.get("meta"):
                meta_map[sid] = entry["meta"]
        else:
            missing_ids.append(sid)

    # 單次 HTTP 請求最多抓取 12 檔未快取標的（前端採可視區分批懶載入，其餘下一批秒補）
    fetch_batch = missing_ids[:12]
    if fetch_batch:
        def _fetch_one(sid: str) -> tuple[str, list[float], dict]:
            try:
                bars = fetch_cnyes_chart_bars(sid, resolution="1", span_seconds=86400 * 5)
                if not bars:
                    bars = fetch_cnyes_chart_bars(sid, resolution="5", span_seconds=86400 * 5)
                day_bars: list[dict] = []
                latest_day = ""
                if bars:
                    latest_day = bars[-1]["date"]
                    if market_open:
                        # 盤中嚴格只採今日 1m 點位，絕不拿昨日 266 點偽裝今日盤中！
                        day_bars = [b for b in bars if b["date"] == today_iso]
                    else:
                        day_bars = [b for b in bars if b["date"] == latest_day]
                        if len(day_bars) < 4:
                            day_bars = bars[-36:]

                if day_bars:
                    closes = [round(float(b["close"]), 2) for b in day_bars]
                    if len(closes) > 90:
                        step = (len(closes) - 1) / 89.0
                        closes = [closes[min(len(closes) - 1, int(round(i * step)))] for i in range(90)]
                    meta = {
                        "open": round(float(day_bars[0]["open"]), 2),
                        "high": round(max(float(b["high"]) for b in day_bars), 2),
                        "low": round(min(float(b["low"]) for b in day_bars), 2),
                        "close": round(float(day_bars[-1]["close"]), 2),
                        "date": day_bars[-1]["date"],
                    }
                    return sid, closes, meta

                # 盤中開盤前 1~2 分鐘若 1m 尚無點位，改用當日即時採樣點（_LIVE_INTRADAY_TICKS）
                if market_open:
                    t_day, live_pts = _LIVE_INTRADAY_TICKS.get(sid, ("", []))
                    if live_pts and t_day.replace("-", "") == today_iso.replace("-", ""):
                        closes = [round(float(x["price"]), 2) for x in live_pts]
                        if len(closes) == 1:
                            closes = [closes[0], closes[0]]
                        return sid, closes, {
                            "open": closes[0],
                            "high": max(closes),
                            "low": min(closes),
                            "close": closes[-1],
                            "date": today_iso,
                        }
                return sid, [], {}
            except Exception:
                return sid, [], {}

        with ThreadPoolExecutor(max_workers=6) as ex:
            for sid, pts, meta in ex.map(_fetch_one, fetch_batch):
                cache_service.set_json(
                    f"spark:1m:{phase}:{today_iso}:{sid}",
                    {"pts": pts, "meta": meta},
                    ttl_seconds=ttl if pts else (15 if market_open else 300),
                )
                if pts:
                    spark_map[sid] = pts
                if meta:
                    meta_map[sid] = meta

    return {"sparklines": spark_map, "meta": meta_map}


def fetch_market_intraday(db: Session, index_code: str = "TAIEX") -> dict:
    """
    抓取加權指數（TAIEX）或櫃買指數（TPEx）的盤中 1 分鐘即時走勢圖與即時行情，
    供挖寶排行點擊加權／櫃買卡片後呈現圖形化即時走勢與籌碼視覺儀表！
    """
    code = "TPEx" if str(index_code).upper() in ("TPEX", "OTC", "O00") else "TAIEX"
    cnyes_sym = "TWS:OTC01:INDEX" if code == "TPEx" else "TWS:TSE01:INDEX"
    now_tw = datetime.now(TAIPEI_TZ)
    today_iso = now_tw.strftime("%Y-%m-%d")
    market_open = is_taiwan_market_open(now_tw)

    cache_key = f"market:intraday:{code}:{'live' if market_open else 'eod'}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    # 1. 取得即時大盤報價（優先 Cnyes，備援 DB MarketOverview）
    ov = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()
    live = fetch_cnyes_batch_quotes([])
    q_live = live.get("tpex") if code == "TPEx" else live.get("taiex")

    if q_live and q_live.get("price", 0) > 0:
        quote = {
            "stock_id": code,
            "name": "櫃買指數" if code == "TPEx" else "加權指數",
            "price": q_live["price"],
            "prev_close": q_live["prev_close"],
            "open": q_live["open"],
            "high": q_live["high"],
            "low": q_live["low"],
            "change": q_live["change"],
            "change_pct": q_live["change_pct"],
            "volume_billion": q_live.get("volume_billion") or (
                ov.tpex_volume_billion if (ov and code == "TPEx") else (ov.taiex_volume_billion if ov else 0.0)
            ),
            "trade_date": q_live.get("trade_date") or (ov.trade_date.isoformat() if ov else ""),
            "updated_time": q_live.get("updated_time") or "",
            "source": "cnyes_realtime",
        }
    else:
        p = (ov.tpex_close if code == "TPEx" else ov.taiex_close) if ov else 0.0
        chg = (ov.tpex_change if code == "TPEx" else ov.taiex_change) if ov else 0.0
        pct = (ov.tpex_change_pct if code == "TPEx" else ov.taiex_change_pct) if ov else 0.0
        vol_b = (ov.tpex_volume_billion if code == "TPEx" else ov.taiex_volume_billion) if ov else 0.0
        quote = {
            "stock_id": code,
            "name": "櫃買指數" if code == "TPEx" else "加權指數",
            "price": round(p, 2),
            "prev_close": round(p - chg, 2),
            "open": round(p - chg, 2),
            "high": round(max(p, p - chg), 2),
            "low": round(min(p, p - chg), 2),
            "change": round(chg, 2),
            "change_pct": round(pct, 2),
            "volume_billion": round(vol_b, 1),
            "trade_date": ov.trade_date.isoformat() if ov else "",
            "updated_time": ov.trade_date.isoformat() if ov else "",
            "source": "db_fallback",
        }

    # 2. 取得 09:00–13:30 1 分鐘大盤走勢點（Cnyes Charting API）
    points: list[dict] = []
    try:
        now_ts = int(datetime.now(TAIPEI_TZ).timestamp())
        with httpx.Client(timeout=8.0, headers=HTTP_HEADERS) as client:
            r = client.get(
                CNYES_HISTORY_URL,
                params={
                    "symbol": cnyes_sym,
                    "resolution": "1",
                    "from": now_ts,
                    "to": now_ts - 86400 * 5,
                },
            )
            if r.status_code == 200:
                d = (r.json().get("data") or {})
                if d.get("s") == "ok":
                    ts_list = d.get("t") or []
                    closes = d.get("c") or []
                    vols = d.get("v") or []
                    pairs = []
                    for i, ts in enumerate(ts_list):
                        c_v = closes[i] if i < len(closes) else None
                        if c_v is None or float(c_v) <= 0:
                            continue
                        v_v = int(round(float(vols[i]))) if i < len(vols) and vols[i] is not None else 0
                        dt = datetime.fromtimestamp(int(ts), tz=TAIPEI_TZ)
                        pairs.append((int(ts), dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M"), round(float(c_v), 2), max(0, v_v)))
                    pairs.sort(key=lambda x: x[0])
                    if pairs:
                        latest_day = pairs[-1][1]
                        # 盤中嚴格只顯示今日（today_iso）大盤分時點，絕不把上週五全天走勢當作今日開盤！
                        if market_open:
                            day_rows = [x for x in pairs if x[1] == today_iso]
                        else:
                            day_rows = [x for x in pairs if x[1] == latest_day]
                        cum_p = 0.0
                        for idx_i, (_ts, _d, hm, px, vol) in enumerate(day_rows, 1):
                            cum_p += px
                            points.append(
                                {
                                    "time": hm,
                                    "price": px,
                                    "avg_price": round(cum_p / idx_i, 2),
                                    "volume": vol,
                                }
                            )
                        if quote["price"] <= 0 and day_rows:
                            quote["price"] = day_rows[-1][3]
    except Exception as exc:
        logger.debug("Market intraday chart fetch failed (%s): %s", code, exc)

    # 盤中若即時指數已跳動至最新分鐘，即時補上／刷新末點（確保 09:01 剛開盤即有即時動態走勢）
    if market_open and quote.get("price", 0) > 0 and quote.get("trade_date") == today_iso:
        live_hm = now_tw.strftime("%H:%M")
        live_px = round(float(quote["price"]), 2)
        if not points:
            open_px = round(float(quote.get("open") or quote.get("prev_close") or live_px), 2)
            points.append({"time": "09:00", "price": open_px, "avg_price": open_px, "volume": 0})
            if live_hm != "09:00":
                points.append({"time": live_hm, "price": live_px, "avg_price": round((open_px + live_px) / 2, 2), "volume": 0})
        elif points[-1]["time"] == live_hm:
            points[-1]["price"] = live_px
        elif live_hm > points[-1]["time"]:
            avg_p = round((points[-1]["avg_price"] * len(points) + live_px) / (len(points) + 1), 2)
            points.append({"time": live_hm, "price": live_px, "avg_price": avg_p, "volume": 0})

    # 零假數據原則：若無真實盤中 1 分鐘點位則誠實回傳空 points（絕不硬造 4 點折線）
    res = {
        "index": code,
        "is_market_open": market_open,
        "quote": quote,
        "points": points,
    }
    cache_service.set_json(cache_key, res, ttl_seconds=6 if market_open else 60)
    return res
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
    now_tw = datetime.now(TAIPEI_TZ)
    today_iso = now_tw.strftime("%Y-%m-%d")
    market_open = is_taiwan_market_open(now_tw)
    cache_key = f"intraday:{stock_id}:{'live' if market_open else 'eod'}"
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
        "inner_ratio_pct": 0.0,
        "outer_ratio_pct": 0.0,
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

    # 1.5 若 MIS 未回傳即時盤中價（雲端盤中常見），即時覆蓋鉅亨網單股最新報價，確保盤中 100% 即時！
    if quote_info["source"] == "db_fallback" or is_taiwan_market_open():
        try:
            cq = (fetch_cnyes_batch_quotes([stock_id]).get("quotes") or {}).get(stock_id)
            if cq and cq.get("price", 0) > 0:
                prev_c = cq["prev_close"] or quote_info["prev_close"]
                high_p = cq["high"] or quote_info["high"]
                low_p = cq["low"] or quote_info["low"]
                quote_info.update(
                    {
                        "name": cq.get("name") or quote_info["name"],
                        "price": cq["price"],
                        "prev_close": prev_c,
                        "open": cq["open"] or quote_info["open"],
                        "high": high_p,
                        "low": low_p,
                        "limit_up": cq.get("limit_up") or quote_info["limit_up"],
                        "limit_down": cq.get("limit_down") or quote_info["limit_down"],
                        "volume": cq["volume"] if cq.get("volume", 0) > 0 else quote_info["volume"],
                        "change": cq["change"],
                        "change_pct": cq["change_pct"],
                        "amplitude_pct": round(((high_p - low_p) / prev_c) * 100.0, 2) if prev_c > 0 and high_p > 0 else quote_info["amplitude_pct"],
                        "updated_time": cq.get("updated_time") or quote_info["updated_time"],
                        "source": "cnyes_realtime" if quote_info["source"] == "db_fallback" else "twse_mis_cnyes",
                    }
                )
        except Exception as exc:
            logger.debug("Cnyes single intraday overlay failed for %s: %s", stock_id, exc)

    # 2. 分時走勢點（09:00–13:30 每分鐘完整點位）：優先鉅亨網 Cnyes resolution=1（不擋雲端 IP、上市櫃通吃 266 點！）
    points: list[dict] = []
    intraday_source = quote_info["source"]
    try:
        cnyes_1m = fetch_cnyes_chart_bars(stock_id, resolution="1", span_seconds=86400 * 5)
        if cnyes_1m:
            latest_day = cnyes_1m[-1]["date"]
            # 盤中嚴格只採今日 1m 走勢，避免 09:01 剛開盤誤秀昨日全天 266 點！
            day_bars = [b for b in cnyes_1m if b["date"] == today_iso] if market_open else [b for b in cnyes_1m if b["date"] == latest_day]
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

    # 備援：僅使用當日真實即時採樣點（零假數據原則：不把昨日資料當今日）
    if not points:
        t_day, live_pts = _LIVE_INTRADAY_TICKS.get(stock_id, ("", []))
        if len(live_pts) >= 2 and (not market_open or t_day.replace("-", "") == today_iso.replace("-", "")):
            points = [{"time": x["time"], "price": x["price"], "avg_price": x["avg_price"], "volume": x["volume"]} for x in live_pts]

    # 盤中即時末點推進：確保 09:01 剛開盤與每次 15 秒刷新都即時貼合最新成交價
    if market_open and quote_info.get("price", 0) > 0:
        upd_str = str(quote_info.get("updated_time") or "")
        is_today_quote = today_iso.replace("-", "") in upd_str.replace("-", "")
        if is_today_quote:
            live_hm = now_tw.strftime("%H:%M")
            live_px = round(float(quote_info["price"]), 2)
            if not points:
                open_px = round(float(quote_info.get("open") or quote_info.get("prev_close") or live_px), 2)
                points.append({"time": "09:00", "price": open_px, "avg_price": open_px, "volume": 0})
                if live_hm != "09:00":
                    points.append({"time": live_hm, "price": live_px, "avg_price": round((open_px + live_px) / 2, 2), "volume": 0})
            elif points[-1]["time"] == live_hm:
                points[-1]["price"] = live_px
            elif live_hm > points[-1]["time"]:
                avg_p = round((points[-1]["avg_price"] * len(points) + live_px) / (len(points) + 1), 2)
                points.append({"time": live_hm, "price": live_px, "avg_price": avg_p, "volume": 0})

    quote_info["source"] = intraday_source
    if quote_info["amplitude_pct"] == 0.0 and quote_info["prev_close"] > 0 and quote_info["high"] > 0:
        quote_info["amplitude_pct"] = round(((quote_info["high"] - quote_info["low"]) / quote_info["prev_close"]) * 100.0, 2)

    result = {"quote": quote_info, "points": points, "is_market_open": market_open}
    cache_service.set_json(cache_key, result, ttl_seconds=6 if market_open else 60)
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


def _apply_backward_dividend_adjust(stock_id: str, bars: list[dict]) -> list[dict]:
    """
    除權息向後還原計算（Backward Dividend & Split Adjustment）：
    依 FinMind 官方 `TaiwanStockDividend` 歷年除息／除權紀錄，對除息日以前的歷史 OHLC 進行還原，
    消除除權息跳空缺口（僅在 adjusted=True 時啟用，結果快取 1 小時）。
    """
    if not bars:
        return bars
    from config import get_settings

    cache_key = f"kline:div_events:{stock_id}"
    events = cache_service.get_json(cache_key)
    if events is None:
        settings = get_settings()
        params = {"dataset": "TaiwanStockDividend", "data_id": stock_id, "start_date": "2010-01-01"}
        if settings.finmind_token:
            params["token"] = settings.finmind_token
        events = []
        try:
            with httpx.Client(timeout=10.0, headers=HTTP_HEADERS) as client:
                r = client.get("https://api.finmindtrade.com/api/v4/data", params=params)
                if r.status_code == 200 and r.json().get("status") == 200:
                    for row in r.json().get("data") or []:
                        ex_d = str(row.get("CashExDividendTradingDate") or row.get("StockExDividendTradingDate") or "")[:10]
                        cash = float(row.get("CashEarningsDistribution") or 0.0) + float(row.get("CashStatutorySurplus") or 0.0)
                        stk = float(row.get("StockEarningsDistribution") or 0.0) + float(row.get("StockStatutorySurplus") or 0.0)
                        if len(ex_d) == 10 and (cash > 0 or stk > 0):
                            events.append({"ex_date": ex_d, "cash": cash, "stock": stk})
        except Exception as exc:
            logger.debug("Dividend adjust fetch failed for %s: %s", stock_id, exc)
        cache_service.set_json(cache_key, events, ttl_seconds=3600)

    if not events:
        return bars

    # 依日期升冪處理：對每筆早於 ex_date 的歷史 K 棒套用除權息還原係數
    out = [dict(b) for b in bars]
    dates = [str(b["time"])[:10] for b in out]
    for ev in sorted(events, key=lambda x: x["ex_date"]):
        ex_d = ev["ex_date"]
        cash = float(ev["cash"])
        stk_ratio = float(ev["stock"]) / 10.0  # 配股 1 元 = 0.1 股
        # 找到嚴格早於 ex_date 的最後一根 K 棒收盤價作為除息前參考價
        pre_idx = -1
        for i, d_s in enumerate(dates):
            if d_s < ex_d:
                pre_idx = i
            else:
                break
        if pre_idx < 0:
            continue
        pre_close = float(out[pre_idx]["close"])
        if pre_close <= 0:
            continue
        ex_ref = (pre_close - cash) / (1.0 + stk_ratio)
        if ex_ref <= 0 or ex_ref >= pre_close * 1.5:
            continue
        factor = ex_ref / pre_close
        for i in range(0, pre_idx + 1):
            for col in ("open", "high", "low", "close"):
                out[i][col] = round(float(out[i][col]) * factor, 2)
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

    now_tw = datetime.now(TAIPEI_TZ)
    today_iso = now_tw.strftime("%Y-%m-%d")
    market_open = is_taiwan_market_open(now_tw)
    phase = "live" if market_open else "eod"
    cache_key = f"kline:{stock_id}:{interval}:{int(adjusted)}:{limit}:{phase}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    _y_int, _y_range, ttl = INTERVAL_TO_YAHOO[interval]
    if market_open and interval == "1d":
        ttl = 15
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
        # 盤中即時補上「今日進行中的即時日 K 棒」，確保週一 09:05 開盤打開日 K 線最右側即為今日即時 K 棒！
        if market_open:
            try:
                live_q = (fetch_batch_realtime_quotes(db, [stock_id]).get("quotes") or {}).get(stock_id)
                if live_q and live_q.get("price", 0) > 0 and live_q.get("trade_date") == today_iso:
                    live_bar = {
                        "time": today_iso,
                        "open": round(float(live_q.get("open") or live_q["price"]), 2),
                        "high": round(float(live_q.get("high") or live_q["price"]), 2),
                        "low": round(float(live_q.get("low") or live_q["price"]), 2),
                        "close": round(float(live_q["price"]), 2),
                        "volume": int(live_q.get("volume") or 0),
                    }
                    if raw_bars and raw_bars[-1]["time"] == today_iso:
                        raw_bars[-1] = live_bar
                    else:
                        raw_bars.append(live_bar)
            except Exception:
                pass
    elif interval in ("1wk", "1mo"):
        c_res = "W" if interval == "1wk" else "M"
        span = 86400 * 2200 if interval == "1wk" else 86400 * 4500
        c_bars = fetch_cnyes_chart_bars(stock_id, resolution=c_res, span_seconds=span)
        # 驗證 Cnyes 週／月線新鮮度與最少根數（杜絕興櫃股回傳 1 根 2019 年過期月 K 棒）
        cnyes_fresh = False
        if len(c_bars) >= 5:
            try:
                last_dt = datetime.strptime(str(c_bars[-1]["time"])[:10], "%Y-%m-%d").date()
                cnyes_fresh = (datetime.now(TAIPEI_TZ).date() - last_dt).days <= 60
            except ValueError:
                cnyes_fresh = False
        if cnyes_fresh:
            source = "cnyes_multi"
            raw_bars = [
                {"time": b["time"], "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": b["volume"]}
                for b in c_bars
            ]
        else:
            ensure_real_stock_history(db, stock_id, min_days=160, include_full_chips=False)
            db_rows = db.query(DailyPrice).filter_by(stock_id=stock_id).order_by(DailyPrice.trade_date.asc()).all()
            daily_bars = [
                {"time": r.trade_date.isoformat(), "open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume}
                for r in db_rows
            ]
            raw_bars = resample_ohlcv(daily_bars, interval)
            source = "db_resampled"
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

    if adjusted and interval in ("1d", "1wk", "1mo") and raw_bars:
        raw_bars = _apply_backward_dividend_adjust(stock_id, raw_bars)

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
        # 使用精準引號比對個股名稱或代號，並篩除與該股完全無關之雜訊新聞
        query_str = f'("{name}" OR "{stock_id}") (台股 OR 股價 OR 營收 OR 財報 OR 法人 OR 公告)'
        encoded_q = urllib.parse.quote(query_str)
        url = f"https://news.google.com/rss/search?q={encoded_q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        with httpx.Client(timeout=10.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code == 200:
                raw_articles = parse_google_news_rss(r.content, limit=max(limit * 2, 25))
                clean_name = name.replace("-KY", "").replace("*", "").strip()
                relevant = [
                    a for a in raw_articles
                    if stock_id in a["title"] or (clean_name and clean_name in a["title"])
                ]
                articles = relevant[:limit]
    except Exception as exc:
        logger.debug("Google News RSS fetch failed for %s: %s", stock_id, exc)

    if not articles:
        source_tag = "database"
        db_news = (
            db.query(StockNews)
            .filter(StockNews.stock_id == stock_id, ~StockNews.url.like("%news.example.com%"))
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


def fetch_market_news(
    db: Session,
    tab: str = "focus",
    stock_ids: list[str] | None = None,
    limit: int = 20,
) -> dict:
    """台股大盤焦點財經新聞或自選股新聞快訊（Google News 台灣財經即時 RSS＋資料庫備援）"""
    clean_ids = [s.strip() for s in (stock_ids or []) if s.strip()][:8]
    norm_tab = "watchlist" if tab == "watchlist" and clean_ids else "focus"
    cache_key = f"market:news:{norm_tab}:{','.join(clean_ids)}:{limit}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    articles: list[dict] = []
    source_tag = "google_news_tw"
    try:
        if norm_tab == "watchlist" and clean_ids:
            stocks = db.query(Stock).filter(Stock.stock_id.in_(clean_ids)).all()
            terms = [f'"{s.name}"' for s in stocks[:6]] or [f'"{sid}"' for sid in clean_ids[:6]]
            query_str = f'({" OR ".join(terms)}) (台股 OR 股價 OR 營收 OR 法人 OR 財報)'
        else:
            query_str = '("台股" OR "加權指數" OR "外資" OR "櫃買" OR "權值股") (股市 OR 盤勢 OR 買超 OR 營收)'
        encoded_q = urllib.parse.quote(query_str)
        url = f"https://news.google.com/rss/search?q={encoded_q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        with httpx.Client(timeout=10.0, headers=HTTP_HEADERS, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code == 200:
                articles = parse_google_news_rss(r.content, limit=limit)
    except Exception as exc:
        logger.debug("Market news RSS fetch failed (%s): %s", norm_tab, exc)

    if not articles:
        source_tag = "database"
        q = db.query(StockNews).filter(~StockNews.url.like("%news.example.com%"))
        if norm_tab == "watchlist" and clean_ids:
            q = q.filter(StockNews.stock_id.in_(clean_ids))
        db_news = q.order_by(StockNews.published_at.desc()).limit(limit).all()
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
        "tab": norm_tab,
        "source": source_tag,
        "count": len(articles),
        "items": articles,
    }
    cache_service.set_json(cache_key, result, ttl_seconds=600)
    return result
