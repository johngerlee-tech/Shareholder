from __future__ import annotations

import logging
import re
import time
from bisect import bisect_left
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
# pyrefly: ignore[missing-import]
import httpx
# pyrefly: ignore[missing-import]
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import DailyPrice, Fundamental, Stock
from services.cache import cache_service
from services.realtime_and_news import HTTP_HEADERS, fetch_multi_interval_kline

logger = logging.getLogger(__name__)
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
CNYES_HISTORY_URL = "https://ws.api.cnyes.com/ws/api/v1/charting/history"
TAIPEI_TZ = timezone(timedelta(hours=8))


def _clean_finmind_token(raw_token: str | None) -> str:
    tok = (raw_token or "").strip().strip('"').strip("'")
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return tok


def _finmind_get(dataset: str, stock_id: str, start_date: str) -> list[dict]:
    raw_cache_key = f"finmind:raw:{dataset}:{stock_id}:{start_date}"
    cached_rows = cache_service.get_json(raw_cache_key)
    if cached_rows is not None:
        return cached_rows

    settings = get_settings()
    token = _clean_finmind_token(settings.finmind_token)
    skip_token = bool(token and cache_service.get_json("finmind:bad_token"))
    base_params = {"dataset": dataset, "data_id": stock_id, "start_date": start_date}

    def _do_req(use_token: bool) -> tuple[int, dict]:
        req_headers = dict(HTTP_HEADERS)
        if use_token and token:
            req_headers["Authorization"] = f"Bearer {token}"
        with httpx.Client(timeout=12.0, headers=req_headers) as client:
            r = client.get(FINMIND_URL, params=base_params)
            try:
                body = r.json()
            except Exception:
                body = {}
            return r.status_code, body

    rows: list[dict] = []
    try:
        use_tok = bool(token and not skip_token)
        status_code, body = _do_req(use_tok)
        if status_code == 200 and body.get("status") == 200:
            rows = body.get("data") or []
        elif status_code == 403:
            # 403 可能為 FinMind 暫時 IP 防護封鎖，避免重試延長封鎖時間
            logger.warning("FinMind %s returned 403 for %s (msg=%s)", dataset, stock_id, body.get("msg"))
        elif use_tok:
            logger.warning(
                "FinMind %s rejected token for %s (http=%s, status=%s, msg=%s); falling back to anonymous request",
                dataset, stock_id, status_code, body.get("status"), body.get("msg"),
            )
            if status_code in (400, 401, 402):
                cache_service.set_json("finmind:bad_token", True, ttl_seconds=600)
            status_code2, body2 = _do_req(False)
            if status_code2 == 200 and body2.get("status") == 200:
                rows = body2.get("data") or []
    except Exception as exc:
        logger.debug("FinMind %s fetch failed for %s: %s", dataset, stock_id, exc)

    if rows:
        ttl = 7200 if dataset == "TaiwanStockPrice" else 43200
        cache_service.set_json(raw_cache_key, rows, ttl_seconds=ttl)
    return rows


def _monthly_close_map(db: Session, stock_id: str) -> dict[str, float]:
    """回傳 YYYY-MM -> 該月收盤價對照表（用於基本面與股價雙軸對齊）"""
    kl = fetch_multi_interval_kline(db, stock_id, interval="1mo", adjusted=False, limit=120)
    out: dict[str, float] = {}
    for b in kl.get("bars") or []:
        ym = str(b["time"])[:7]
        out[ym] = float(b["close"])
    return out


def _year_close_map(month_map: dict[str, float], fallback_price: float) -> dict[int, float]:
    by_y: dict[int, float] = {}
    for ym in sorted(month_map.keys()):
        try:
            y = int(ym[:4])
            by_y[y] = month_map[ym]
        except ValueError:
            continue
    if fallback_price > 0 and date.today().year not in by_y:
        by_y[date.today().year] = fallback_price
    return by_y


def _latest_stock_price(db: Session, stock_id: str) -> float:
    p = db.query(DailyPrice).filter_by(stock_id=stock_id).order_by(DailyPrice.trade_date.desc()).first()
    return float(p.close) if p else 0.0


def fetch_revenue_series(db: Session, stock_id: str, mode: str = "month") -> dict:
    """
    月營收／年營收雙軸資料（對標 IMG_0174）：
    - 雙軸圖點位：期間、月營收（億元）、對應股價、月增(%)、年增(%)、累計年增(%)
    - 跨年度表格明細
    """
    cache_key = f"fund:rev:{stock_id}:{mode}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    rows = _finmind_get("TaiwanStockMonthRevenue", stock_id, start_date="2021-01-01")
    month_prices = _monthly_close_map(db, stock_id)
    fallback_p = _latest_stock_price(db, stock_id)

    # 整理成 (year, month) -> 億元
    ym_rev: dict[tuple[int, int], float] = {}
    for r in rows:
        y = int(r.get("revenue_year") or 0)
        m = int(r.get("revenue_month") or 0)
        rev_ntd = float(r.get("revenue") or 0.0)
        if y > 0 and 1 <= m <= 12 and rev_ntd >= 0:
            ym_rev[(y, m)] = round(rev_ntd / 1e8, 2)

    source = "finmind"
    if not ym_rev:
        # 零假數據原則：若外部資料源暫無月營收資料，誠實回傳空清單（絕不生成示範曲線）
        result = {
            "stock_id": stock_id,
            "mode": mode,
            "source": "unavailable",
            "note": "暫無公開月營收資料（可能為新掛牌或資料源同步中）",
            "latest_year": date.today().year,
            "years": [],
            "points": [],
            "table": [],
            "tables_by_year": {},
        }
        cache_service.set_json(cache_key, result, ttl_seconds=60)
        return result

    sorted_keys = sorted(ym_rev.keys())
    cum_by_y: dict[int, float] = defaultdict(float)
    cum_map: dict[tuple[int, int], float] = {}
    for y, m in sorted_keys:
        cum_by_y[y] += ym_rev[(y, m)]
        cum_map[(y, m)] = cum_by_y[y]

    monthly_points: list[dict] = []
    for y, m in sorted_keys:
        val = ym_rev[(y, m)]
        prev_m_key = (y - 1, 12) if m == 1 else (y, m - 1)
        prev_y_key = (y - 1, m)
        prev_m = ym_rev.get(prev_m_key)
        prev_y = ym_rev.get(prev_y_key)
        mom = round(((val - prev_m) / prev_m) * 100.0, 1) if prev_m and prev_m > 0 else None
        yoy = round(((val - prev_y) / prev_y) * 100.0, 1) if prev_y and prev_y > 0 else None
        prev_cum = cum_map.get(prev_y_key)
        cum_yoy = round(((cum_map[(y, m)] - prev_cum) / prev_cum) * 100.0, 1) if prev_cum and prev_cum > 0 else None
        ym_str = f"{y}-{m:02d}"
        price = month_prices.get(ym_str)
        monthly_points.append(
            {
                "label": f"{y}/{m:02d}",
                "year": y,
                "month": m,
                "revenue_billion": val,
                "mom_pct": mom,
                "yoy_pct": yoy,
                "cum_yoy_pct": cum_yoy,
                "price": round(price, 2) if price is not None else None,
            }
        )

    if mode == "year":
        by_y: dict[int, float] = defaultdict(float)
        months_by_y: dict[int, int] = defaultdict(int)
        for p in monthly_points:
            by_y[p["year"]] = round(by_y[p["year"]] + p["revenue_billion"], 2)
            months_by_y[p["year"]] += 1
        y_prices = _year_close_map(month_prices, fallback_p)
        years = sorted(by_y.keys())
        chart_points = []
        for idx, y in enumerate(years):
            prev = by_y.get(y - 1)
            yoy = round(((by_y[y] - prev) / prev) * 100.0, 1) if prev and prev > 0 else None
            m_cnt = months_by_y[y]
            yp = y_prices.get(y)
            chart_points.append(
                {
                    "label": f"{y}(至{m_cnt}月)" if m_cnt < 12 else str(y),
                    "year": y,
                    "months_count": m_cnt,
                    "is_partial_year": m_cnt < 12,
                    "revenue_billion": by_y[y],
                    "mom_pct": None,
                    "yoy_pct": yoy,
                    "cum_yoy_pct": yoy,
                    "price": round(yp, 2) if yp is not None else None,
                }
            )
    else:
        # 顯示近 36 個月（今年＋前兩年完整月營收雙軸走勢）
        chart_points = monthly_points[-36:]

    # 提供今年＋前兩年完整各年度月營收明細表（供前端年度切換檢視，消除前兩年缺漏）
    all_years = sorted({p["year"] for p in monthly_points}, reverse=True)
    latest_year = all_years[0] if all_years else date.today().year
    years_3 = all_years[:3]
    tables_by_year = {
        str(y): list(reversed([p for p in monthly_points if p["year"] == y]))
        for y in years_3
    }
    table_rows = tables_by_year.get(str(latest_year), [])

    result = {
        "stock_id": stock_id,
        "mode": mode,
        "source": source,
        "latest_year": latest_year,
        "years": years_3,
        "points": chart_points,
        "table": table_rows,
        "tables_by_year": tables_by_year,
    }
    cache_service.set_json(cache_key, result, ttl_seconds=1800 if source == "finmind" else 60)
    return result


def fetch_earnings_series(db: Session, stock_id: str, mode: str = "quarter") -> dict:
    """
    獲利能力雙軸資料（對標 IMG_0175）：
    - 季／年 EPS、毛利率、營益率、淨利率、對應股價
    - 跨年度 Q1～Q4 EPS 比較表（最新 3 年度對照）
    """
    cache_key = f"fund:earn:{stock_id}:{mode}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    rows = _finmind_get("TaiwanStockFinancialStatements", stock_id, start_date="2015-01-01")
    month_prices = _monthly_close_map(db, stock_id)
    fallback_p = _latest_stock_price(db, stock_id)

    by_q: dict[str, dict[str, float]] = defaultdict(dict)
    for r in rows:
        d_str = str(r.get("date") or "")
        t = str(r.get("type") or "")
        val = float(r.get("value") or 0.0)
        if len(d_str) < 7:
            continue
        y = int(d_str[:4])
        if y < 2021:
            continue
        m = int(d_str[5:7])
        q = (m - 1) // 3 + 1
        q_key = f"{y}Q{q}"
        by_q[q_key][t] = val

    source = "finmind"
    quarterly: list[dict] = []
    for q_key in sorted(by_q.keys()):
        d = by_q[q_key]
        y = int(q_key[:4])
        q = int(q_key[-1])
        rev = d.get("Revenue", 0.0)
        gp = d.get("GrossProfit", 0.0)
        op = d.get("OperatingIncome", 0.0)
        ni = d.get("IncomeAfterTaxes", d.get("PreTaxIncome", 0.0))
        eps = round(d.get("EPS", 0.0), 2)
        gm = round((gp / rev) * 100.0, 1) if rev > 0 else 0.0
        om = round((op / rev) * 100.0, 1) if rev > 0 else 0.0
        nm = round((ni / rev) * 100.0, 1) if rev > 0 else 0.0
        end_m = q * 3
        price = month_prices.get(f"{y}-{end_m:02d}")
        quarterly.append(
            {
                "label": q_key,
                "year": y,
                "quarter": q,
                "eps": eps,
                "gross_margin_pct": gm,
                "operating_margin_pct": om,
                "net_margin_pct": nm,
                "price": round(price, 2) if price is not None else None,
            }
        )

    if not quarterly:
        # 零假數據原則：查無公開季報時誠實回傳空清單（絕不合成假 EPS／三率）
        result = {
            "stock_id": stock_id,
            "mode": mode,
            "source": "unavailable",
            "note": "暫無公開季報獲利資料（可能為新掛牌或資料源同步中）",
            "years": [],
            "points": [],
            "cross_year_table": [],
            "quarterly_table": [],
        }
        cache_service.set_json(cache_key, result, ttl_seconds=60)
        return result

    # 跨年度 Q1~Q4 比較表（最新 3 年度）
    years_all = sorted({x["year"] for x in quarterly})
    top3_years = years_all[-3:][::-1]  # e.g. [2026, 2025, 2024]
    lookup = {(x["year"], x["quarter"]): x["eps"] for x in quarterly}
    cross_year_table = []
    for q in (1, 2, 3, 4):
        vals = {str(y): lookup.get((y, q)) for y in top3_years}
        y0 = vals.get(str(top3_years[0])) if len(top3_years) >= 1 else None
        y1 = vals.get(str(top3_years[1])) if len(top3_years) >= 2 else None
        yoy_text = "-"
        if y0 is not None and y1 is not None:
            if y0 > 0 and y1 <= 0:
                yoy_text = "虧轉盈"
            elif y0 < 0 and y1 < 0:
                yoy_text = "持續虧損"
            elif y1 != 0:
                yoy_text = f"{((y0 - y1) / abs(y1)) * 100.0:+.1f}%"
        cross_year_table.append({"quarter": f"Q{q}", "values": vals, "yoy_text": yoy_text})

    if mode == "year":
        y_prices = _year_close_map(month_prices, fallback_p)
        by_y_eps: dict[int, list[dict]] = defaultdict(list)
        for qrow in quarterly:
            by_y_eps[qrow["year"]].append(qrow)
        points = []
        for y in sorted(by_y_eps.keys()):
            grp = by_y_eps[y]
            yp = y_prices.get(y)
            points.append(
                {
                    "label": f"{y}(Q1~Q{len(grp)})" if len(grp) < 4 else str(y),
                    "year": y,
                    "quarters_count": len(grp),
                    "is_partial_year": len(grp) < 4,
                    "eps": round(sum(x["eps"] for x in grp), 2),
                    "gross_margin_pct": round(sum(x["gross_margin_pct"] for x in grp) / len(grp), 1),
                    "operating_margin_pct": round(sum(x["operating_margin_pct"] for x in grp) / len(grp), 1),
                    "net_margin_pct": round(sum(x["net_margin_pct"] for x in grp) / len(grp), 1),
                    "price": round(yp, 2) if yp is not None else None,
                }
            )
    else:
        points = quarterly[-16:]

    result = {
        "stock_id": stock_id,
        "mode": mode,
        "source": source,
        "years": top3_years,
        "points": points,
        "cross_year_table": cross_year_table,
        "quarterly_table": list(reversed(quarterly[-12:])),
    }
    cache_service.set_json(cache_key, result, ttl_seconds=1800 if source == "finmind" else 60)
    return result


def _parse_earnings_year(raw_year: object, ex_date: str, d_str: str) -> int:
    """
    將 FinMind / MOPS 的「所屬盈餘年度」轉為西元年度：
    - '114年' / '114年第1季' / '114年上半年' -> 114 + 1911 = 2025
    - '2025' -> 2025
    - 若無 year 欄位，退回以除息年份 - 1（台股多數為次年發放前一年度盈餘）
    """
    m = re.search(r"(\d{2,4})", str(raw_year or "").strip())
    if m:
        num = int(m.group(1))
        if 50 <= num < 1900:
            return num + 1911
        if 1900 <= num <= 2100:
            return num
    ref = ex_date if len(ex_date) >= 4 else d_str
    if len(ref) >= 4 and ref[:4].isdigit():
        return int(ref[:4]) - 1
    return date.today().year - 1


def _daily_close_map(db: Session, stock_id: str, start_date: str = "2015-01-01") -> dict[str, float]:
    """
    取得個股歷史每日收盤價（YYYY-MM-DD -> close），專供計算「除息前一日收盤價」：
    1. 主來源：FinMind TaiwanStockPrice（涵蓋 2015 迄今 10+ 年完整未還原日收盤價）
    2. 補強來源：鉅亨網 Cnyes 5 年日線 + 本地 DailyPrice 表
    """
    cache_key = f"fund:daily_close:{stock_id}:{start_date}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    out: dict[str, float] = {}
    # 1. 本地 DailyPrice
    for d_row in (
        db.query(DailyPrice.trade_date, DailyPrice.close)
        .filter(DailyPrice.stock_id == stock_id)
        .all()
    ):
        if d_row[1] and float(d_row[1]) > 0:
            out[d_row[0].isoformat()] = float(d_row[1])

    # 2. FinMind 10+ 年歷史日收盤
    fm_rows = _finmind_get("TaiwanStockPrice", stock_id, start_date=start_date)
    for r in fm_rows:
        d_s = str(r.get("date") or "")[:10]
        cl = r.get("close")
        if len(d_s) == 10 and cl is not None and float(cl) > 0:
            out[d_s] = float(cl)

    # 3. 若 FinMind 未回傳足夠資料，以鉅亨網 Cnyes 5 年日線補齊
    if len(fm_rows) < 200:
        try:
            now_ts = int(time.time())
            from_ts = int(datetime(2015, 1, 1, tzinfo=TAIPEI_TZ).timestamp())
            with httpx.Client(timeout=10.0, headers=HTTP_HEADERS) as client:
                resp = client.get(
                    CNYES_HISTORY_URL,
                    params={
                        "symbol": f"TWS:{stock_id}:STOCK",
                        "resolution": "D",
                        "from": str(now_ts),
                        "to": str(from_ts),
                    },
                )
                if resp.status_code == 200:
                    data = (resp.json() or {}).get("data") or {}
                    for ts_val, cl_val in zip(data.get("t") or [], data.get("c") or []):
                        if cl_val and float(cl_val) > 0:
                            d_s = datetime.fromtimestamp(int(ts_val), tz=TAIPEI_TZ).strftime("%Y-%m-%d")
                            out.setdefault(d_s, float(cl_val))
        except Exception as exc:
            logger.debug("Cnyes daily close fallback failed for %s: %s", stock_id, exc)

    if out:
        cache_service.set_json(cache_key, out, ttl_seconds=3600)
    return out


def _pre_ex_close_price(
    sorted_dates: list[str],
    close_map: dict[str, float],
    ex_date: str,
    fallback_price: float,
) -> float:
    """回傳嚴格早於除息交易日 (ex_date) 的最後一個交易日收盤價（除息前一日收盤價）。"""
    if not ex_date or len(ex_date) < 10 or not sorted_dates:
        return fallback_price
    idx = bisect_left(sorted_dates, ex_date[:10]) - 1
    if idx >= 0:
        return close_map[sorted_dates[idx]]
    return fallback_price


def _annual_eps_map(db: Session, stock_id: str, start_date: str = "2015-01-01") -> dict[int, float]:
    """回傳 {西元年度: 該年度累計每股盈餘 EPS}（彙總 FinMind 財報各季 EPS）。"""
    cache_key = f"fund:annual_eps:{stock_id}:{start_date}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return {int(k): float(v) for k, v in cached.items()}

    rows = _finmind_get("TaiwanStockFinancialStatements", stock_id, start_date=start_date)
    by_q: dict[tuple[int, int], float] = {}
    for r in rows:
        if str(r.get("type") or "") != "EPS":
            continue
        d_s = str(r.get("date") or "")
        if len(d_s) < 7:
            continue
        y = int(d_s[:4])
        m = int(d_s[5:7])
        q = (m - 1) // 3 + 1
        by_q[(y, q)] = float(r.get("value") or 0.0)

    by_y: dict[int, float] = defaultdict(float)
    for (y, _q), val in by_q.items():
        by_y[y] = round(by_y[y] + val, 2)

    if by_y:
        cache_service.set_json(cache_key, {str(k): v for k, v in by_y.items()}, ttl_seconds=3600)
    return dict(by_y)


def fetch_dividend_series(
    db: Session,
    stock_id: str,
    dividend_rows_override: list[dict] | None = None,
    daily_closes_override: dict[str, float] | None = None,
    annual_eps_override: dict[int, float] | None = None,
) -> dict:
    """
    歷年股利、每股盈餘 (EPS) 與現金殖利率雙軸資料（對標 Yahoo 股市／籌碼大股東口徑）：
    - 年度依「所屬盈餘年度」（例如 114年 -> 2025、113年 -> 2024）對齊，同步顯示當年度每股盈餘 EPS
    - 現金殖利率 ＝ Σ(單次現金股利 ÷ 該次除息前一日收盤價 × 100%)
    """
    use_cache = (
        dividend_rows_override is None
        and daily_closes_override is None
        and annual_eps_override is None
    )
    cache_key = f"fund:div:v2:{stock_id}"
    if use_cache:
        cached = cache_service.get_json(cache_key)
        if cached:
            return cached

    # 併發拉取股利、10年日收盤、10年年度 EPS（冷快取耗時由 ~1.5s 壓降至 ~0.45s）
    local_daily: dict[str, float] = {}
    if daily_closes_override is None:
        for d_row in (
            db.query(DailyPrice.trade_date, DailyPrice.close)
            .filter(DailyPrice.stock_id == stock_id)
            .all()
        ):
            if d_row[1] and float(d_row[1]) > 0:
                local_daily[d_row[0].isoformat()] = float(d_row[1])

    def _fetch_closes_parallel() -> dict[str, float]:
        ck = f"fund:daily_close:{stock_id}:2015-01-01"
        c_hit = cache_service.get_json(ck)
        if c_hit:
            return c_hit
        out = dict(local_daily)
        fm_rows = _finmind_get("TaiwanStockPrice", stock_id, start_date="2015-01-01")
        for r in fm_rows:
            d_s = str(r.get("date") or "")[:10]
            cl = r.get("close")
            if len(d_s) == 10 and cl is not None and float(cl) > 0:
                out[d_s] = float(cl)
        if len(fm_rows) < 200:
            try:
                now_ts = int(time.time())
                from_ts = int(datetime(2015, 1, 1, tzinfo=TAIPEI_TZ).timestamp())
                with httpx.Client(timeout=10.0, headers=HTTP_HEADERS) as client:
                    resp = client.get(
                        CNYES_HISTORY_URL,
                        params={
                            "symbol": f"TWS:{stock_id}:STOCK",
                            "resolution": "D",
                            "from": str(now_ts),
                            "to": str(from_ts),
                        },
                    )
                    if resp.status_code == 200:
                        data = (resp.json() or {}).get("data") or {}
                        for ts_val, cl_val in zip(data.get("t") or [], data.get("c") or []):
                            if cl_val and float(cl_val) > 0:
                                d_s = datetime.fromtimestamp(int(ts_val), tz=TAIPEI_TZ).strftime("%Y-%m-%d")
                                out.setdefault(d_s, float(cl_val))
            except Exception as exc:
                logger.debug("Cnyes daily close fallback failed for %s: %s", stock_id, exc)
        if out:
            cache_service.set_json(ck, out, ttl_seconds=3600)
        return out

    def _fetch_annual_eps_parallel() -> dict[int, float]:
        ck = f"fund:annual_eps:{stock_id}:2015-01-01"
        c_hit = cache_service.get_json(ck)
        if c_hit:
            return {int(k): float(v) for k, v in c_hit.items()}
        f_rows = _finmind_get("TaiwanStockFinancialStatements", stock_id, start_date="2015-01-01")
        by_q: dict[tuple[int, int], float] = {}
        for r in f_rows:
            if str(r.get("type") or "") != "EPS":
                continue
            d_s = str(r.get("date") or "")
            if len(d_s) < 7:
                continue
            y_i = int(d_s[:4])
            m_i = int(d_s[5:7])
            q_i = (m_i - 1) // 3 + 1
            by_q[(y_i, q_i)] = float(r.get("value") or 0.0)
        by_y_eps: dict[int, float] = defaultdict(float)
        for (y_i, _q_i), val in by_q.items():
            by_y_eps[y_i] = round(by_y_eps[y_i] + val, 2)
        if by_y_eps:
            cache_service.set_json(ck, {str(k): v for k, v in by_y_eps.items()}, ttl_seconds=3600)
        return dict(by_y_eps)

    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_div = (
            ex.submit(_finmind_get, "TaiwanStockDividend", stock_id, "2015-01-01")
            if dividend_rows_override is None
            else None
        )
        fut_cls = ex.submit(_fetch_closes_parallel) if daily_closes_override is None else None
        fut_eps = ex.submit(_fetch_annual_eps_parallel) if annual_eps_override is None else None

        rows = dividend_rows_override if dividend_rows_override is not None else fut_div.result()
        daily_closes = daily_closes_override if daily_closes_override is not None else fut_cls.result()
        annual_eps = annual_eps_override if annual_eps_override is not None else fut_eps.result()
    sorted_dates = sorted(daily_closes.keys())
    fallback_p = _latest_stock_price(db, stock_id)
    if fallback_p <= 0 and sorted_dates:
        fallback_p = daily_closes[sorted_dates[-1]]
    month_prices = _monthly_close_map(db, stock_id) if not daily_closes else {}
    y_prices = _year_close_map(month_prices, fallback_p) if month_prices else {}

    by_year: dict[int, dict] = {}
    schedule: list[dict] = []

    for r in rows:
        d_str = str(r.get("date") or "")
        ex_date = str(r.get("CashExDividendTradingDate") or "")
        pay_date = str(r.get("CashDividendPaymentDate") or "")
        cash = float(r.get("CashEarningsDistribution") or 0.0) + float(r.get("CashStatutorySurplus") or 0.0)
        stock_div = float(r.get("StockEarningsDistribution") or 0.0) + float(r.get("StockStatutorySurplus") or 0.0)
        if len(d_str) < 4 and not ex_date:
            continue
        # 依「所屬盈餘年度」歸戶（例：114年 -> 2025、113年 -> 2024、114年第1~4季 -> 2025）
        y = _parse_earnings_year(r.get("year"), ex_date, d_str)
        entry = by_year.setdefault(
            y,
            {
                "year": y,
                "cash_dividend": 0.0,
                "stock_dividend": 0.0,
                "yield_sum": 0.0,
                "ex_date": "",
                "ex_ref_price": None,
            },
        )
        entry["cash_dividend"] = round(entry["cash_dividend"] + cash, 2)
        entry["stock_dividend"] = round(entry["stock_dividend"] + stock_div, 2)

        # 以該次「除息前一日收盤價」計算單次現金殖利率，再按盈餘年度彙總
        ref_p = _pre_ex_close_price(
            sorted_dates,
            daily_closes,
            ex_date,
            y_prices.get(y, fallback_p),
        )
        if cash > 0 and ref_p > 0:
            entry["yield_sum"] += (cash / ref_p) * 100.0
        if ex_date and ex_date >= entry["ex_date"]:
            entry["ex_date"] = ex_date
            if ref_p > 0:
                entry["ex_ref_price"] = round(ref_p, 2)

        if cash > 0 or stock_div > 0:
            schedule.append(
                {
                    "period": str(r.get("year") or y),
                    "earnings_year": y,
                    "cash_dividend": round(cash, 2),
                    "stock_dividend": round(stock_div, 2),
                    "ex_date": ex_date or "-",
                    "pay_date": pay_date or "-",
                    "ex_ref_price": round(ref_p, 2) if ref_p > 0 else None,
                }
            )

    source = "finmind"
    if not by_year:
        # 零假數據原則：無歷年股利紀錄時誠實回傳空清單（絕不偽造 2020–2025 假股利）
        result = {
            "stock_id": stock_id,
            "source": "unavailable",
            "note": "暫無歷年配息紀錄（可能為尚未配息、新掛牌或資料源同步中）",
            "yield_formula": "依所屬盈餘年度對齊，現金殖利率＝現金股利 ÷ 除息前一日收盤價",
            "points": [],
            "table": [],
            "schedule": [],
        }
        if use_cache:
            cache_service.set_json(cache_key, result, ttl_seconds=60)
        return result

    cur_year = date.today().year
    points = []
    for y in sorted(by_year.keys()):
        e = by_year[y]
        yld = round(e["yield_sum"], 2)
        if yld == 0.0 and e["cash_dividend"] > 0 and fallback_p > 0:
            yld = round((e["cash_dividend"] / fallback_p) * 100.0, 2)
        eps_val = annual_eps.get(y)
        total_div = round(e["cash_dividend"] + e["stock_dividend"], 2)
        payout = round((total_div / eps_val) * 100.0, 1) if (eps_val is not None and eps_val > 0) else None
        is_partial = y >= cur_year
        points.append(
            {
                "label": f"{y}(累計)" if is_partial else str(y),
                "year": y,
                "is_partial_year": is_partial,
                "eps": eps_val,
                "cash_dividend": e["cash_dividend"],
                "stock_dividend": e["stock_dividend"],
                "total_dividend": total_div,
                "cash_yield_pct": yld,
                "payout_ratio_pct": payout,
                "ex_ref_price": e["ex_ref_price"],
                "ex_date": e["ex_date"] or "-",
            }
        )

    result = {
        "stock_id": stock_id,
        "source": source,
        "yield_formula": "依所屬盈餘年度對齊，現金殖利率＝現金股利 ÷ 除息前一日收盤價",
        "points": points[-12:],
        "table": list(reversed(points[-12:])),
        "schedule": list(reversed(schedule[-16:])),
    }
    if use_cache:
        cache_service.set_json(cache_key, result, ttl_seconds=3600 if source == "finmind" else 60)
    return result
