from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from models.entities import DailyPrice, MarketOverview, Stock
from services.cache import cache_service
from services.chip_engine import (
    _batch_latest_prices,
    _build_sparklines_map,
    _is_individual_stock,
)
from services.realtime_and_news import fetch_batch_realtime_quotes, is_taiwan_market_open

TAIPEI_TZ = timezone(timedelta(hours=8))

# 產業名稱精簡對照（方便熱力圖與行動版大字表格呈現）
INDUSTRY_SHORT_MAP = {
    "半導體業": "半導體",
    "金融保險業": "金融",
    "金融業": "金融",
    "電子零組件業": "電子組件",
    "電腦及週邊設備業": "電腦週邊",
    "其他電子業": "其他電子",
    "通信網路業": "網通",
    "光電業": "光電",
    "航運業": "航運",
    "塑膠工業": "塑膠",
    "生技醫療業": "生技",
    "電機機械": "電機",
    "鋼鐵工業": "鋼鐵",
    "建材營造業": "營建",
    "建材營造": "營建",
    "紡織纖維": "紡織",
    "化學工業": "化學",
    "食品工業": "食品",
    "汽車工業": "汽車",
    "貿易百貨業": "貿易",
    "貿易百貨": "貿易",
    "水泥工業": "水泥",
    "觀光餐旅": "觀光",
    "觀光事業": "觀光",
    "資訊服務業": "資訊服務",
    "電子通路業": "電子通路",
    "數位雲端": "數位雲端",
    "文化創意業": "文創",
    "綠能環保": "綠能環保",
    "居家生活": "居家生活",
    "運動休閒": "運動休閒",
    "橡膠工業": "橡膠",
    "玻璃陶瓷": "玻璃",
    "造紙工業": "造紙",
    "電器電纜": "電器",
    "油電燃氣業": "油電",
    "其他業": "其他",
}


def _short_industry(name: str) -> str:
    raw = (name or "其他").strip()
    if raw in INDUSTRY_SHORT_MAP:
        return INDUSTRY_SHORT_MAP[raw]
    for suffix in ("工業", "事業", "業"):
        if len(raw) > 2 and raw.endswith(suffix):
            return raw[: -len(suffix)]
    return raw or "其他"


def _stock_lots(s: Stock) -> int:
    if s.issued_shares and s.issued_shares > 0:
        return int(s.issued_shares)
    if s.capital_billion and s.capital_billion > 0:
        return int(round(s.capital_billion * 10000))
    return 0


def _now_label(trade_date_str: str = "") -> str:
    if is_taiwan_market_open():
        return datetime.now(TAIPEI_TZ).strftime("%m/%d %H:%M:%S")
    if trade_date_str and len(trade_date_str) >= 10:
        return f"{trade_date_str[5:7]}/{trade_date_str[8:10]} 13:30:00"
    return datetime.now(TAIPEI_TZ).strftime("%m/%d 13:30:00")


def compute_taiex_contributions(db: Session, limit: int = 20) -> dict:
    """
    計算真實「加權指數貢獻點數」Top20（上漲貢獻 / 下跌貢獻）：
    依台股官方發行量加權公式：
      單股貢獻點數 = 昨收加權指數 × (單股發行張數 × 當日漲跌元) ÷ 上市全市場昨日總市值
    """
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    is_open = is_pg and is_taiwan_market_open()
    cache_key = f"market:contrib:{limit}:{'live' if is_open else 'eod'}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    ov = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()
    taiex_close = ov.taiex_close if ov else 23000.0
    taiex_change = ov.taiex_change if ov else 0.0
    taiex_change_pct = ov.taiex_change_pct if ov else 0.0
    taiex_vol = ov.taiex_volume_billion if ov else 0.0
    trade_date_str = ov.trade_date.isoformat() if ov else ""

    twse_stocks = [
        s for s in db.query(Stock).filter(Stock.market == "TWSE").all()
        if _is_individual_stock(s.stock_id, s.name)
    ]
    sids = [s.stock_id for s in twse_stocks]
    latest_prices = _batch_latest_prices(db, sids)

    # 盤中以即時報價覆蓋前 50 大市值權值股與大盤指數，確保盤中點數貢獻同步跳動
    live_qmap: dict[str, dict] = {}
    if is_open and twse_stocks:
        ranked_by_cap = sorted(
            twse_stocks,
            key=lambda s: _stock_lots(s) * (latest_prices[s.stock_id].close if s.stock_id in latest_prices else 0.0),
            reverse=True,
        )
        top_cap_ids = [s.stock_id for s in ranked_by_cap[:50]]
        try:
            batch = fetch_batch_realtime_quotes(db, top_cap_ids)
            live_qmap = batch.get("quotes") or {}
            tx = batch.get("taiex")
            if tx and tx.get("price", 0) > 0:
                taiex_close = tx["price"]
                taiex_change = tx["change"]
                taiex_change_pct = tx["change_pct"]
                if tx.get("volume_billion", 0) > 0:
                    taiex_vol = tx["volume_billion"]
        except Exception:
            pass

    taiex_prev = max(1000.0, taiex_close - taiex_change)

    rows_calc: list[dict] = []
    total_prev_mcap = 0.0
    for s in twse_stocks:
        p = latest_prices.get(s.stock_id)
        if not p or p.close <= 0:
            continue
        lots = _stock_lots(s)
        if lots <= 0:
            continue
        lq = live_qmap.get(s.stock_id)
        price = float(lq["price"]) if (lq and lq.get("price", 0) > 0) else float(p.close)
        chg = float(lq["change"]) if (lq and lq.get("price", 0) > 0) else float(p.change)
        chg_pct = float(lq["change_pct"]) if (lq and lq.get("price", 0) > 0) else float(p.change_pct)
        prev_close = float(lq["prev_close"]) if (lq and lq.get("prev_close", 0) > 0) else max(0.01, price - chg)
        prev_mcap = lots * prev_close
        total_prev_mcap += prev_mcap
        rows_calc.append(
            {
                "stock": s,
                "price": price,
                "change": chg,
                "change_pct": chg_pct,
                "prev_close": prev_close,
                "delta_mcap": lots * chg,
                "trade_date": p.trade_date.isoformat(),
            }
        )

    if total_prev_mcap <= 0:
        return {
            "trade_date": trade_date_str,
            "updated_at": _now_label(trade_date_str),
            "taiex_close": taiex_close,
            "taiex_change": taiex_change,
            "taiex_change_pct": taiex_change_pct,
            "taiex_volume_billion": taiex_vol,
            "top_up": [],
            "top_down": [],
        }

    for item in rows_calc:
        item["points"] = round(taiex_prev * (item["delta_mcap"] / total_prev_mcap), 2)

    pos_sorted = sorted([r for r in rows_calc if r["points"] > 0], key=lambda x: x["points"], reverse=True)[:limit]
    neg_sorted = sorted([r for r in rows_calc if r["points"] < 0], key=lambda x: x["points"])[:limit]

    picked_ids = list({r["stock"].stock_id for r in pos_sorted + neg_sorted})
    spark_map = _build_sparklines_map(db, picked_ids)

    def _serialize(arr: list[dict]) -> list[dict]:
        out = []
        for idx, r in enumerate(arr, start=1):
            s = r["stock"]
            out.append(
                {
                    "rank": idx,
                    "stock_id": s.stock_id,
                    "name": s.name,
                    "market": s.market,
                    "points": r["points"],
                    "price": round(r["price"], 2),
                    "change": round(r["change"], 2),
                    "change_pct": round(r["change_pct"], 2),
                    "prev_close": round(r["prev_close"], 2),
                    "is_attention": bool(s.is_attention),
                    "is_disposition": bool(s.is_disposition),
                    "sparkline": spark_map.get(s.stock_id, []),
                }
            )
        return out

    if not trade_date_str and rows_calc:
        trade_date_str = max(r["trade_date"] for r in rows_calc)

    result = {
        "trade_date": trade_date_str,
        "updated_at": _now_label(trade_date_str),
        "taiex_close": round(taiex_close, 2),
        "taiex_change": round(taiex_change, 2),
        "taiex_change_pct": round(taiex_change_pct, 2),
        "taiex_volume_billion": round(taiex_vol, 1),
        "top_up": _serialize(pos_sorted),
        "top_down": _serialize(neg_sorted),
    }
    cache_service.set_json(cache_key, result, ttl_seconds=25 if is_open else 1800)
    return result


def compute_sector_performance(db: Session, market: str = "TWSE") -> dict:
    """
    計算「類股表現」真實市值熱力圖與產業漲跌排行（上市 TWSE / 上櫃 TPEx）：
    依各產業成分股真實發行張數 × 股價計算市值權重（決定 Treemap 面積）與市值加權漲跌幅（決定紅綠深淺）。
    """
    mkt = "TPEx" if market.upper() in ("TPEX", "OTC") else "TWSE"
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    is_open = is_pg and is_taiwan_market_open()
    cache_key = f"market:sectors:{mkt}:{'live' if is_open else 'eod'}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    stocks = [
        s for s in db.query(Stock).filter(Stock.market == mkt).all()
        if _is_individual_stock(s.stock_id, s.name)
    ]
    sids = [s.stock_id for s in stocks]
    latest_prices = _batch_latest_prices(db, sids)

    # 盤中即時覆蓋該市場前 45 大市值權值股，讓半導體／金融／電子組件熱力圖即時跳動
    live_qmap: dict[str, dict] = {}
    if is_open and stocks:
        ranked = sorted(
            stocks,
            key=lambda s: _stock_lots(s) * (latest_prices[s.stock_id].close if s.stock_id in latest_prices else 0.0),
            reverse=True,
        )
        try:
            live_qmap = (fetch_batch_realtime_quotes(db, [s.stock_id for s in ranked[:45]]) or {}).get("quotes") or {}
        except Exception:
            pass

    buckets: dict[str, dict] = {}
    latest_date_str = ""
    for s in stocks:
        p = latest_prices.get(s.stock_id)
        if not p or p.close <= 0:
            continue
        if p.trade_date.isoformat() > latest_date_str:
            latest_date_str = p.trade_date.isoformat()
        lq = live_qmap.get(s.stock_id)
        price = float(lq["price"]) if (lq and lq.get("price", 0) > 0) else float(p.close)
        chg = float(lq["change"]) if (lq and lq.get("price", 0) > 0) else float(p.change)
        chg_pct = float(lq["change_pct"]) if (lq and lq.get("price", 0) > 0) else float(p.change_pct)
        prev_close = max(0.01, price - chg)
        lots = _stock_lots(s)
        # 若少數個股缺股本，以成交額估算權重避免被忽略
        mcap_yi = (lots * price) / 1e5 if lots > 0 else max(1.0, (price * max(1, p.volume)) / 1e4)
        prev_mcap_yi = (lots * prev_close) / 1e5 if lots > 0 else max(1.0, mcap_yi / max(0.5, 1.0 + chg_pct / 100.0))
        delta_mcap_yi = mcap_yi - prev_mcap_yi

        sec_name = _short_industry(s.industry)
        b = buckets.setdefault(
            sec_name,
            {
                "name": sec_name,
                "mcap_yi": 0.0,
                "prev_mcap_yi": 0.0,
                "delta_mcap_yi": 0.0,
                "price_w_sum": 0.0,
                "up_count": 0,
                "down_count": 0,
                "flat_count": 0,
                "stocks": [],
            },
        )
        b["mcap_yi"] += mcap_yi
        b["prev_mcap_yi"] += prev_mcap_yi
        b["delta_mcap_yi"] += delta_mcap_yi
        b["price_w_sum"] += price * mcap_yi
        if chg > 0.0001:
            b["up_count"] += 1
        elif chg < -0.0001:
            b["down_count"] += 1
        else:
            b["flat_count"] += 1
        b["stocks"].append((mcap_yi, s.stock_id, s.name, round(price, 2), round(chg_pct, 2)))

    # 計算每個類股代表股（最大市值龍頭）的 10 日走勢縮圖作為類股趨勢預覽
    leader_ids = []
    for b in buckets.values():
        b["stocks"].sort(key=lambda x: x[0], reverse=True)
        if b["stocks"]:
            leader_ids.append(b["stocks"][0][1])
    spark_map = _build_sparklines_map(db, leader_ids)

    sectors: list[dict] = []
    for b in buckets.values():
        if b["mcap_yi"] <= 0:
            continue
        chg_pct = (b["delta_mcap_yi"] / max(0.01, b["prev_mcap_yi"])) * 100.0
        weighted_price = b["price_w_sum"] / b["mcap_yi"]
        prev_wp = weighted_price / max(0.1, 1.0 + chg_pct / 100.0)
        wp_chg = weighted_price - prev_wp
        leader_sid = b["stocks"][0][1] if b["stocks"] else ""
        sectors.append(
            {
                "name": b["name"],
                "market": mkt,
                "market_cap_yi": round(b["mcap_yi"], 1),
                "index_price": round(weighted_price, 2),
                "change": round(wp_chg, 2),
                "change_pct": round(chg_pct, 2),
                "stock_count": len(b["stocks"]),
                "up_count": b["up_count"],
                "down_count": b["down_count"],
                "leader_stock_id": leader_sid,
                "sparkline": spark_map.get(leader_sid, []),
                "top_stocks": [
                    {"stock_id": sid, "name": nm, "price": pr, "change_pct": cp}
                    for _, sid, nm, pr, cp in b["stocks"][:8]
                ],
            }
        )

    sectors.sort(key=lambda x: x["market_cap_yi"], reverse=True)
    result = {
        "market": mkt,
        "trade_date": latest_date_str,
        "updated_at": _now_label(latest_date_str),
        "total_sectors": len(sectors),
        "sectors": sectors,
    }
    cache_service.set_json(cache_key, result, ttl_seconds=30 if is_open else 1800)
    return result


def compute_hot_stocks(
    db: Session,
    kind: str = "gain",
    scope: str = "LISTED",
    limit: int = 50,
) -> dict:
    """
    計算「熱門股」五大即時排行（全為真實台股個股，排除 ETF／債券）：
    - kind: gain(漲幅%) | loss(跌幅%) | turnover(成交值 億) | volume(成交量 張) | turnover_rate(週轉率 %)
    - scope: LISTED(上市櫃 TWSE+TPEx) | EMERGING(興櫃 EMERGING)
    """
    norm_kind = kind if kind in ("gain", "loss", "turnover", "volume", "turnover_rate") else "gain"
    norm_scope = "EMERGING" if scope.upper() == "EMERGING" else "LISTED"
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    is_open = is_pg and is_taiwan_market_open()
    cache_key = f"market:hot:{norm_kind}:{norm_scope}:{limit}:{'live' if is_open else 'eod'}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    q = db.query(Stock)
    if norm_scope == "EMERGING":
        q = q.filter(Stock.market == "EMERGING")
    else:
        q = q.filter(Stock.market.in_(["TWSE", "TPEx"]))
    stocks = [s for s in q.all() if _is_individual_stock(s.stock_id, s.name)]
    sids = [s.stock_id for s in stocks]
    latest_prices = _batch_latest_prices(db, sids)

    min_vol = 10 if norm_scope == "EMERGING" else 100
    latest_date_str = ""
    candidates: list[dict] = []

    for s in stocks:
        p = latest_prices.get(s.stock_id)
        if not p or p.close <= 0 or p.volume <= 0:
            continue
        if p.trade_date.isoformat() > latest_date_str:
            latest_date_str = p.trade_date.isoformat()

        turnover_yi = (p.turnover / 10000.0) if p.turnover and p.turnover > 0 else ((p.close * p.volume) / 1e5)
        lots = _stock_lots(s)
        turnover_rate = (p.volume / lots) * 100.0 if lots > 0 else 0.0

        if norm_kind in ("gain", "loss") and p.volume < min_vol and turnover_yi < 0.05:
            continue
        if norm_kind == "turnover_rate" and (lots <= 0 or turnover_rate <= 0 or turnover_rate > 250):
            continue

        if norm_kind == "gain":
            m_val = float(p.change_pct)
            m_disp = f"{m_val:+.2f}%"
        elif norm_kind == "loss":
            m_val = float(p.change_pct)
            m_disp = f"{m_val:+.2f}%"
        elif norm_kind == "turnover":
            m_val = round(turnover_yi, 1)
            m_disp = f"{m_val:.1f}"
        elif norm_kind == "volume":
            m_val = float(p.volume)
            m_disp = f"{int(p.volume):,}"
        else:
            m_val = round(turnover_rate, 2)
            m_disp = f"{m_val:.2f}%"

        candidates.append(
            {
                "stock": s,
                "price": round(float(p.close), 2),
                "change": round(float(p.change), 2),
                "change_pct": round(float(p.change_pct), 2),
                "prev_close": round(max(0.01, float(p.close) - float(p.change)), 2),
                "volume": int(p.volume),
                "metric_value": m_val,
                "metric_display": m_disp,
            }
        )

    reverse_sort = norm_kind != "loss"
    candidates.sort(key=lambda x: (x["metric_value"], x["volume"] if reverse_sort else -x["volume"]), reverse=reverse_sort)
    top_rows = candidates[:limit]

    # 盤中即時覆蓋前 50 名現價與漲跌幅
    if is_open and top_rows:
        try:
            qmap = (fetch_batch_realtime_quotes(db, [r["stock"].stock_id for r in top_rows[:50]]) or {}).get("quotes") or {}
            for r in top_rows:
                lq = qmap.get(r["stock"].stock_id)
                if lq and lq.get("price", 0) > 0:
                    r["price"] = round(float(lq["price"]), 2)
                    r["change"] = round(float(lq["change"]), 2)
                    r["change_pct"] = round(float(lq["change_pct"]), 2)
                    if lq.get("prev_close", 0) > 0:
                        r["prev_close"] = round(float(lq["prev_close"]), 2)
                    if lq.get("volume", 0) > 0:
                        r["volume"] = int(lq["volume"])
                    if norm_kind in ("gain", "loss"):
                        r["metric_value"] = r["change_pct"]
                        r["metric_display"] = f"{r['change_pct']:+.2f}%"
                    elif norm_kind == "volume":
                        r["metric_value"] = float(r["volume"])
                        r["metric_display"] = f"{r['volume']:,}"
        except Exception:
            pass

    spark_map = _build_sparklines_map(db, [r["stock"].stock_id for r in top_rows])
    metric_headers = {
        "gain": "漲幅 (%)",
        "loss": "跌幅 (%)",
        "turnover": "成交值 (億)",
        "volume": "成交量 (張)",
        "turnover_rate": "週轉率 (%)",
    }

    items = []
    for idx, r in enumerate(top_rows, start=1):
        s = r["stock"]
        items.append(
            {
                "rank": idx,
                "stock_id": s.stock_id,
                "name": s.name,
                "market": s.market,
                "price": r["price"],
                "change": r["change"],
                "change_pct": r["change_pct"],
                "prev_close": r["prev_close"],
                "volume": r["volume"],
                "metric_value": r["metric_value"],
                "metric_display": r["metric_display"],
                "is_attention": bool(s.is_attention),
                "is_disposition": bool(s.is_disposition),
                "sparkline": spark_map.get(s.stock_id, []),
            }
        )

    result = {
        "kind": norm_kind,
        "scope": norm_scope,
        "metric_label": metric_headers[norm_kind],
        "trade_date": latest_date_str,
        "updated_at": _now_label(latest_date_str),
        "total_count": len(items),
        "items": items,
    }
    cache_service.set_json(cache_key, result, ttl_seconds=25 if is_open else 1800)
    return result
