from __future__ import annotations

import json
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
from sqlalchemy.exc import IntegrityError
# pyrefly: ignore[missing-import]
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import DailyPrice, Fundamental, Stock, StockFundamentalHistory
from services.cache import cache_service
from services.realtime_and_news import HTTP_HEADERS, fetch_multi_interval_kline

logger = logging.getLogger(__name__)
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
CNYES_HISTORY_URL = "https://ws.api.cnyes.com/ws/api/v1/charting/history"
DJ_HOSTS = (
    "https://fubon-ebrokerdj.fbs.com.tw",
    "https://djinfo.cathaysec.com.tw",
)
YAHOO_TW_DIVIDENDS_URL = "https://tw.stock.yahoo.com/_td-stock/api/resource/StockServices.dividends;limit=200;symbol={symbol}"
TAIPEI_TZ = timezone(timedelta(hours=8))
HISTORY_FRESH_HOURS = 24


def _clean_finmind_token(raw_token: str | None) -> str:
    tok = (raw_token or "").strip().strip('"').strip("'")
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return tok


def _parse_num(raw: object) -> float | None:
    s = str(raw or "").strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "N/A", "null", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _finmind_get(dataset: str, stock_id: str, start_date: str) -> list[dict]:
    raw_cache_key = f"finmind:raw:{dataset}:{stock_id}:{start_date}"
    cached_rows = cache_service.get_json(raw_cache_key)
    if cached_rows is not None:
        return cached_rows

    # 若稍早剛遇到 FinMind 403 機房 IP 封鎖，5 分鐘內直接熔斷跳轉免 Token 備援（避免每次白等 500ms 且延長封鎖）
    if cache_service.get_json("finmind:ip_blocked"):
        return []

    settings = get_settings()
    token = _clean_finmind_token(settings.finmind_token)
    skip_token = bool(token and cache_service.get_json("finmind:bad_token"))
    base_params = {"dataset": dataset, "data_id": stock_id, "start_date": start_date}

    def _do_req(use_token: bool) -> tuple[int, dict]:
        req_headers = dict(HTTP_HEADERS)
        if use_token and token:
            req_headers["Authorization"] = f"Bearer {token}"
        with httpx.Client(timeout=10.0, headers=req_headers) as client:
            r = client.get(FINMIND_URL, params=base_params)
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text[:160]}
            return r.status_code, body

    rows: list[dict] = []
    try:
        use_tok = bool(token and not skip_token)
        status_code, body = _do_req(use_tok)
        cache_service.set_json(
            "finmind:last_status",
            {
                "dataset": dataset,
                "stock_id": stock_id,
                "used_token": use_tok,
                "http_status": status_code,
                "api_status": body.get("status"),
                "msg": str(body.get("msg") or body.get("raw") or "")[:160],
                "ts": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds"),
            },
            ttl_seconds=3600,
        )
        if status_code == 200 and body.get("status") == 200:
            rows = body.get("data") or []
        elif status_code == 403:
            # 403 多為 Render 新加坡共用機房 IP 遭 FinMind/Cloudflare 防護擋下，熔斷 5 分鐘並立即切備援
            logger.warning("FinMind %s returned 403 for %s (msg=%s)", dataset, stock_id, body.get("msg"))
            cache_service.set_json(
                "finmind:ip_blocked",
                {
                    "http_status": 403,
                    "msg": str(body.get("msg") or body.get("raw") or "HTTP 403")[:160],
                    "ts": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds"),
                },
                ttl_seconds=300,
            )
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
            elif status_code2 == 403:
                cache_service.set_json(
                    "finmind:ip_blocked",
                    {"http_status": 403, "msg": str(body2.get("msg") or "HTTP 403")[:160], "ts": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")},
                    ttl_seconds=300,
                )
    except Exception as exc:
        logger.debug("FinMind %s fetch failed for %s: %s", dataset, stock_id, exc)

    if rows:
        ttl = 7200 if dataset == "TaiwanStockPrice" else 43200
        cache_service.set_json(raw_cache_key, rows, ttl_seconds=ttl)
    return rows


# ==================== PostgreSQL 基本面歷史落地儲存 ====================


def _load_persisted_history(
    db: Session,
    stock_id: str,
    kind: str,
    max_age_hours: int | None = None,
) -> tuple[list[dict], str]:
    try:
        row = db.query(StockFundamentalHistory).filter_by(stock_id=stock_id, kind=kind).first()
        if not row or not row.payload_json:
            return [], ""
        if max_age_hours is not None and row.updated_at is not None:
            now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
            age_h = (now_naive - row.updated_at).total_seconds() / 3600.0
            if age_h > max_age_hours:
                return [], ""
        parsed = json.loads(row.payload_json)
        if isinstance(parsed, list) and parsed:
            return parsed, row.source or "database_history"
    except Exception as exc:
        logger.debug("Load persisted fundamental history failed (%s/%s): %s", stock_id, kind, exc)
    return [], ""


def _save_persisted_history(
    db: Session,
    stock_id: str,
    kind: str,
    source: str,
    rows: list[dict],
) -> None:
    if not rows:
        return
    try:
        raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        existing = db.query(StockFundamentalHistory).filter_by(stock_id=stock_id, kind=kind).first()
        if existing:
            existing.source = source
            existing.payload_json = raw
            existing.updated_at = now_naive
        else:
            db.add(
                StockFundamentalHistory(
                    stock_id=stock_id,
                    kind=kind,
                    source=source,
                    payload_json=raw,
                    updated_at=now_naive,
                )
            )
        db.commit()
    except IntegrityError:
        db.rollback()
        try:
            existing = db.query(StockFundamentalHistory).filter_by(stock_id=stock_id, kind=kind).first()
            if existing:
                existing.source = source
                existing.payload_json = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
                existing.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
                db.commit()
        except Exception:
            db.rollback()
    except Exception as exc:
        db.rollback()
        logger.debug("Save persisted fundamental history failed (%s/%s): %s", stock_id, kind, exc)


# ==================== 免 Token 真實備援解析器（富邦／國泰 DJ ＋ Yahoo 股市） ====================


def _fetch_dj_page(path: str) -> str:
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    with httpx.Client(timeout=10.0, headers=headers) as client:
        for host in DJ_HOSTS:
            try:
                r = client.get(f"{host}{path}")
                if r.status_code == 200 and len(r.content) > 600:
                    return r.content.decode("big5", "ignore")
            except Exception:
                continue
    return ""


def parse_dj_monthly_revenue_html(html: str) -> list[dict]:
    """解析富邦／國泰 DJ zch 月營收表（單位：仟元 -> 轉成元與 FinMind 同格式）"""
    if not html:
        return []
    out: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for tr in re.findall(r"<tr[^>]*>(?:(?!</?tr).)*?</tr>", html, re.S | re.I):
        tds = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip()
            for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)
        ]
        if len(tds) < 2:
            continue
        m_ym = re.match(r"^(\d{2,3})/(\d{1,2})$", tds[0])
        if not m_ym:
            continue
        y = int(m_ym.group(1)) + 1911
        m = int(m_ym.group(2))
        rev_k = _parse_num(tds[1])
        if not (2015 <= y <= 2100 and 1 <= m <= 12) or rev_k is None or rev_k < 0:
            continue
        if (y, m) in seen:
            continue
        seen.add((y, m))
        out.append({"revenue_year": y, "revenue_month": m, "revenue": round(rev_k * 1000.0, 2)})
    return out


def _fetch_dj_monthly_revenue(stock_id: str) -> list[dict]:
    ck = f"dj:rev:{stock_id}"
    hit = cache_service.get_json(ck)
    if hit is not None:
        return hit
    rows = parse_dj_monthly_revenue_html(_fetch_dj_page(f"/z/zc/zch/zch_{stock_id}.djhtm"))
    if rows:
        cache_service.set_json(ck, rows, ttl_seconds=43200)
    return rows


def parse_dj_quarterly_earnings_html(html: str) -> list[dict]:
    """
    解析富邦／國泰 DJ zce 季損益表（單位：百萬元，含毛利率、營益率、稅後淨利、EPS）：
    ['115.3Q', '營收', '成本', '毛利', '毛利率%', '營業利益', '營益率%', '業外', '稅前', '稅後淨利', 'EPS(元)']
    """
    if not html:
        return []
    out: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for tr in re.findall(r"<tr[^>]*>(?:(?!</?tr).)*?</tr>", html, re.S | re.I):
        tds = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip()
            for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)
        ]
        if len(tds) < 11:
            continue
        m_q = re.match(r"^(\d{2,3})\.([1-4])Q$", tds[0])
        if not m_q:
            continue
        y = int(m_q.group(1)) + 1911
        q = int(m_q.group(2))
        if (y, q) in seen:
            continue
        rev = _parse_num(tds[1]) or 0.0
        gm = _parse_num(tds[4])
        om = _parse_num(tds[6])
        ni = _parse_num(tds[9]) or 0.0
        eps = _parse_num(tds[10])
        if eps is None:
            continue
        nm = round((ni / rev) * 100.0, 1) if rev > 0 else 0.0
        seen.add((y, q))
        out.append(
            {
                "year": y,
                "quarter": q,
                "eps": round(eps, 2),
                "gross_margin_pct": round(gm, 1) if gm is not None else 0.0,
                "operating_margin_pct": round(om, 1) if om is not None else 0.0,
                "net_margin_pct": nm,
            }
        )
    return out


def _fetch_dj_quarterly_earnings(stock_id: str) -> list[dict]:
    ck = f"dj:earn:{stock_id}"
    hit = cache_service.get_json(ck)
    if hit is not None:
        return hit
    rows = parse_dj_quarterly_earnings_html(_fetch_dj_page(f"/z/zc/zce/zce_{stock_id}.djhtm"))
    if rows:
        cache_service.set_json(ck, rows, ttl_seconds=43200)
    return rows


def parse_yahoo_tw_dividends_payload(payload: dict) -> list[dict]:
    """解析 Yahoo 台灣股市 StockServices.dividends JSON（轉為與 FinMind 相容結構＋保留 ytmCashByExDate）"""
    divs = payload.get("dividends") if isinstance(payload, dict) else None
    if not isinstance(divs, list):
        return []
    out: list[dict] = []
    for x in divs:
        if not isinstance(x, dict):
            continue
        yr_str = str(x.get("year") or "").strip()
        if not yr_str.isdigit():
            continue
        y_num = int(yr_str)
        if y_num < 2014:
            continue
        period = str(x.get("period") or "FY").strip()
        exd = x.get("exDividend") or {}
        exr = x.get("exRight") or {}
        cash = _parse_num(exd.get("cash")) or 0.0
        stock_d = _parse_num(exr.get("stock"))
        if stock_d is None:
            stock_d = (_parse_num(exr.get("fromRetainedEarning")) or 0.0) + (_parse_num(exr.get("fromCapitalReserve")) or 0.0)
        if cash <= 0 and stock_d <= 0:
            continue
        ex_date = str(exd.get("date") or x.get("exDate") or "")[:10]
        pay_date = str(exd.get("cashPayDate") or "")[:10]
        ytm_val = _parse_num(x.get("ytmCashByExDate"))
        roc_y = y_num - 1911
        period_lbl = f"{roc_y}年" if period in ("", "FY") else f"{roc_y}年{period}"
        out.append(
            {
                "date": ex_date or f"{y_num + 1}-07-01",
                "year": period_lbl,
                "CashEarningsDistribution": round(cash, 6),
                "CashStatutorySurplus": 0.0,
                "StockEarningsDistribution": round(stock_d, 6),
                "StockStatutorySurplus": 0.0,
                "CashExDividendTradingDate": ex_date,
                "CashDividendPaymentDate": pay_date,
                "_yahoo_ytm_pct": round(ytm_val, 2) if ytm_val is not None else None,
            }
        )
    return out


def _fetch_yahoo_tw_dividends(db: Session, stock_id: str) -> list[dict]:
    ck = f"yahoo:div:{stock_id}"
    hit = cache_service.get_json(ck)
    if hit is not None:
        return hit
    st = db.query(Stock).filter_by(stock_id=stock_id).first()
    suffixes = ("TWO", "TW") if (st and st.market in ("TPEx", "EMERGING")) else ("TW", "TWO")
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    rows: list[dict] = []
    with httpx.Client(timeout=10.0, headers=headers) as client:
        for sfx in suffixes:
            try:
                r = client.get(YAHOO_TW_DIVIDENDS_URL.format(symbol=f"{stock_id}.{sfx}"))
                if r.status_code == 200:
                    parsed = parse_yahoo_tw_dividends_payload(r.json())
                    if parsed:
                        rows = parsed
                        break
            except Exception:
                continue
    if rows:
        cache_service.set_json(ck, rows, ttl_seconds=43200)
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
    - Tier 1: PostgreSQL 24h 落地歷史 -> Tier 2: FinMind -> Tier 3: 富邦／國泰 DJ zch 免費備援 -> Tier 4: PostgreSQL 歷史保底
    """
    cache_key = f"fund:rev:{stock_id}:{mode}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    rows, source = _load_persisted_history(db, stock_id, "revenue", max_age_hours=HISTORY_FRESH_HOURS)
    if not rows:
        fm_rows = _finmind_get("TaiwanStockMonthRevenue", stock_id, start_date="2021-01-01")
        if fm_rows:
            rows = [
                {
                    "revenue_year": int(r.get("revenue_year") or 0),
                    "revenue_month": int(r.get("revenue_month") or 0),
                    "revenue": float(r.get("revenue") or 0.0),
                }
                for r in fm_rows
                if int(r.get("revenue_year") or 0) > 0 and 1 <= int(r.get("revenue_month") or 0) <= 12
            ]
            source = "finmind"
        else:
            dj_rows = _fetch_dj_monthly_revenue(stock_id)
            if dj_rows:
                rows = dj_rows
                source = "fubon_dj"
        if rows:
            _save_persisted_history(db, stock_id, "revenue", source, rows)
        else:
            rows, source = _load_persisted_history(db, stock_id, "revenue", max_age_hours=None)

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

    if not ym_rev:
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
        for y in years:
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
        chart_points = monthly_points[-36:]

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
        "source": source or "finmind",
        "latest_year": latest_year,
        "years": years_3,
        "points": chart_points,
        "table": table_rows,
        "tables_by_year": tables_by_year,
    }
    cache_service.set_json(cache_key, result, ttl_seconds=1800)
    return result


def _normalize_finmind_quarterly_earnings(rows: list[dict]) -> list[dict]:
    by_q: dict[tuple[int, int], dict[str, float]] = defaultdict(dict)
    for r in rows:
        d_str = str(r.get("date") or "")
        t = str(r.get("type") or "")
        val = float(r.get("value") or 0.0)
        if len(d_str) < 7:
            continue
        y = int(d_str[:4])
        m = int(d_str[5:7])
        q = (m - 1) // 3 + 1
        by_q[(y, q)][t] = val

    out: list[dict] = []
    for y, q in sorted(by_q.keys()):
        d = by_q[(y, q)]
        rev = d.get("Revenue", 0.0)
        gp = d.get("GrossProfit", 0.0)
        op = d.get("OperatingIncome", 0.0)
        ni = d.get("IncomeAfterTaxes", d.get("PreTaxIncome", 0.0))
        eps = round(d.get("EPS", 0.0), 2)
        gm = round((gp / rev) * 100.0, 1) if rev > 0 else 0.0
        om = round((op / rev) * 100.0, 1) if rev > 0 else 0.0
        nm = round((ni / rev) * 100.0, 1) if rev > 0 else 0.0
        out.append(
            {
                "year": y,
                "quarter": q,
                "eps": eps,
                "gross_margin_pct": gm,
                "operating_margin_pct": om,
                "net_margin_pct": nm,
            }
        )
    return out


def _get_normalized_quarterly_earnings(db: Session, stock_id: str) -> tuple[list[dict], str]:
    rows, source = _load_persisted_history(db, stock_id, "earnings", max_age_hours=HISTORY_FRESH_HOURS)
    if rows:
        return rows, source
    fm_rows = _finmind_get("TaiwanStockFinancialStatements", stock_id, start_date="2015-01-01")
    if fm_rows:
        norm = _normalize_finmind_quarterly_earnings(fm_rows)
        if norm:
            _save_persisted_history(db, stock_id, "earnings", "finmind", norm)
            return norm, "finmind"
    dj_rows = _fetch_dj_quarterly_earnings(stock_id)
    if dj_rows:
        _save_persisted_history(db, stock_id, "earnings", "fubon_dj", dj_rows)
        return dj_rows, "fubon_dj"
    return _load_persisted_history(db, stock_id, "earnings", max_age_hours=None)


def fetch_earnings_series(db: Session, stock_id: str, mode: str = "quarter") -> dict:
    """
    獲利能力雙軸資料（對標 IMG_0175）：
    - Tier 1: PostgreSQL 24h 落地歷史 -> Tier 2: FinMind -> Tier 3: 富邦／國泰 DJ zce 季損益（50+季完整三率與EPS）
    """
    cache_key = f"fund:earn:{stock_id}:{mode}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    norm_rows, source = _get_normalized_quarterly_earnings(db, stock_id)
    month_prices = _monthly_close_map(db, stock_id)
    fallback_p = _latest_stock_price(db, stock_id)

    quarterly: list[dict] = []
    for item in sorted(norm_rows, key=lambda x: (int(x["year"]), int(x["quarter"]))):
        y = int(item["year"])
        q = int(item["quarter"])
        if y < 2021:
            continue
        end_m = q * 3
        price = month_prices.get(f"{y}-{end_m:02d}")
        quarterly.append(
            {
                "label": f"{y}Q{q}",
                "year": y,
                "quarter": q,
                "eps": round(float(item["eps"]), 2),
                "gross_margin_pct": round(float(item.get("gross_margin_pct", 0.0)), 1),
                "operating_margin_pct": round(float(item.get("operating_margin_pct", 0.0)), 1),
                "net_margin_pct": round(float(item.get("net_margin_pct", 0.0)), 1),
                "price": round(price, 2) if price is not None else None,
            }
        )

    if not quarterly:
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

    years_all = sorted({x["year"] for x in quarterly})
    top3_years = years_all[-3:][::-1]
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
        "source": source or "finmind",
        "years": top3_years,
        "points": points,
        "cross_year_table": cross_year_table,
        "quarterly_table": list(reversed(quarterly[-12:])),
    }
    cache_service.set_json(cache_key, result, ttl_seconds=1800)
    return result


def _parse_earnings_year(raw_year: object, ex_date: str, d_str: str) -> int:
    """
    將 FinMind / Yahoo / MOPS 的「所屬盈餘年度」轉為西元年度：
    - '114年' / '114年第1季' / '114年上半年' -> 114 + 1911 = 2025
    - '2025' -> 2025
    - 若無 year 欄位，退回以除息年份 - 1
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
    1. 本地 DailyPrice 表
    2. FinMind TaiwanStockPrice（若未遇 403）
    3. 鉅亨網 Cnyes 5 年日線（免 Token 穩定補齊）
    """
    cache_key = f"fund:daily_close:{stock_id}:{start_date}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return cached

    out: dict[str, float] = {}
    for d_row in (
        db.query(DailyPrice.trade_date, DailyPrice.close)
        .filter(DailyPrice.stock_id == stock_id)
        .all()
    ):
        if d_row[1] and float(d_row[1]) > 0:
            out[d_row[0].isoformat()] = float(d_row[1])

    fm_rows = _finmind_get("TaiwanStockPrice", stock_id, start_date=start_date)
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
    """回傳 {西元年度: 該年度累計每股盈餘 EPS}（支援 FinMind ＋ 富邦 DJ 季損益備援 ＋ DB 落地）。"""
    cache_key = f"fund:annual_eps:{stock_id}:{start_date}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return {int(k): float(v) for k, v in cached.items()}

    norm_rows, _src = _get_normalized_quarterly_earnings(db, stock_id)
    by_y: dict[int, float] = defaultdict(float)
    for item in norm_rows:
        y = int(item["year"])
        by_y[y] = round(by_y[y] + float(item.get("eps") or 0.0), 2)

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
    - Tier 1: PostgreSQL 24h 落地歷史 -> Tier 2: FinMind -> Tier 3: Yahoo 台灣股市股利 JSON ＋ 富邦 DJ 季損益 EPS ＋ Cnyes 日收盤
    - 年度依「所屬盈餘年度」（例如 114年 -> 2025、113年 -> 2024）對齊，同步顯示當年度每股盈餘 EPS
    - 現金殖利率 ＝ Σ(單次現金股利 ÷ 該次除息前一日收盤價 × 100%)
    """
    use_cache = (
        dividend_rows_override is None
        and daily_closes_override is None
        and annual_eps_override is None
    )
    cache_key = f"fund:div:v3:{stock_id}"
    if use_cache:
        cached = cache_service.get_json(cache_key)
        if cached:
            return cached

    local_daily: dict[str, float] = {}
    if daily_closes_override is None:
        for d_row in (
            db.query(DailyPrice.trade_date, DailyPrice.close)
            .filter(DailyPrice.stock_id == stock_id)
            .all()
        ):
            if d_row[1] and float(d_row[1]) > 0:
                local_daily[d_row[0].isoformat()] = float(d_row[1])

    persisted_divs: list[dict] = []
    persisted_div_src = ""
    if dividend_rows_override is None:
        persisted_divs, persisted_div_src = _load_persisted_history(
            db, stock_id, "dividends", max_age_hours=HISTORY_FRESH_HOURS
        )

    persisted_earn: list[dict] = []
    if annual_eps_override is None:
        persisted_earn, _ = _load_persisted_history(
            db, stock_id, "earnings", max_age_hours=HISTORY_FRESH_HOURS
        )

    st_row = db.query(Stock).filter_by(stock_id=stock_id).first()
    yahoo_suffixes = ("TWO", "TW") if (st_row and st_row.market in ("TPEx", "EMERGING")) else ("TW", "TWO")

    def _fetch_dividends_parallel() -> tuple[list[dict], str]:
        if persisted_divs:
            return persisted_divs, persisted_div_src
        fm_rows = _finmind_get("TaiwanStockDividend", stock_id, start_date="2015-01-01")
        if fm_rows:
            return fm_rows, "finmind"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        with httpx.Client(timeout=10.0, headers=headers) as client:
            for sfx in yahoo_suffixes:
                try:
                    r = client.get(YAHOO_TW_DIVIDENDS_URL.format(symbol=f"{stock_id}.{sfx}"))
                    if r.status_code == 200:
                        parsed = parse_yahoo_tw_dividends_payload(r.json())
                        if parsed:
                            return parsed, "yahoo_tw"
                except Exception:
                    continue
        return [], ""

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

    def _fetch_annual_eps_parallel() -> tuple[dict[int, float], list[dict], str]:
        if persisted_earn:
            by_y_p: dict[int, float] = defaultdict(float)
            for item in persisted_earn:
                by_y_p[int(item["year"])] = round(by_y_p[int(item["year"])] + float(item.get("eps") or 0.0), 2)
            return dict(by_y_p), [], ""
        ck = f"fund:annual_eps:{stock_id}:2015-01-01"
        c_hit = cache_service.get_json(ck)
        if c_hit:
            return {int(k): float(v) for k, v in c_hit.items()}, [], ""
        fm_rows = _finmind_get("TaiwanStockFinancialStatements", stock_id, start_date="2015-01-01")
        norm_rows: list[dict] = []
        src = ""
        if fm_rows:
            norm_rows = _normalize_finmind_quarterly_earnings(fm_rows)
            src = "finmind"
        else:
            norm_rows = _fetch_dj_quarterly_earnings(stock_id)
            if norm_rows:
                src = "fubon_dj"
        by_y_eps: dict[int, float] = defaultdict(float)
        for item in norm_rows:
            by_y_eps[int(item["year"])] = round(by_y_eps[int(item["year"])] + float(item.get("eps") or 0.0), 2)
        if by_y_eps:
            cache_service.set_json(ck, {str(k): v for k, v in by_y_eps.items()}, ttl_seconds=3600)
        return dict(by_y_eps), norm_rows, src

    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_div = ex.submit(_fetch_dividends_parallel) if dividend_rows_override is None else None
        fut_cls = ex.submit(_fetch_closes_parallel) if daily_closes_override is None else None
        fut_eps = ex.submit(_fetch_annual_eps_parallel) if annual_eps_override is None else None

        if dividend_rows_override is not None:
            rows, source = dividend_rows_override, "finmind"
        else:
            rows, source = fut_div.result()
        daily_closes = daily_closes_override if daily_closes_override is not None else fut_cls.result()
        if annual_eps_override is not None:
            annual_eps, new_earn_rows, new_earn_src = annual_eps_override, [], ""
        else:
            annual_eps, new_earn_rows, new_earn_src = fut_eps.result()

    # 落地儲存至 PostgreSQL（僅於主線程操作 db Session，安全無併發問題）
    if dividend_rows_override is None:
        if rows and not persisted_divs:
            _save_persisted_history(db, stock_id, "dividends", source or "yahoo_tw", rows)
        elif not rows:
            rows, source = _load_persisted_history(db, stock_id, "dividends", max_age_hours=None)
    if new_earn_rows and new_earn_src:
        _save_persisted_history(db, stock_id, "earnings", new_earn_src, new_earn_rows)
    elif annual_eps_override is None and not annual_eps:
        stale_earn, _ = _load_persisted_history(db, stock_id, "earnings", max_age_hours=None)
        if stale_earn:
            tmp_eps: dict[int, float] = defaultdict(float)
            for item in stale_earn:
                tmp_eps[int(item["year"])] = round(tmp_eps[int(item["year"])] + float(item.get("eps") or 0.0), 2)
            annual_eps = dict(tmp_eps)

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

        # 優先採用 TWSE TWT49U／TPEx 官方「除權息前收盤價」，其次以歷史日線計算；若早於 5 年日線範圍且具備 Yahoo 除息殖利率則採用之
        official_pre = _parse_num(r.get("_official_pre_ex_close"))
        pre_ex_exact = (
            official_pre
            if (official_pre is not None and official_pre > 0)
            else (
                _pre_ex_close_price(sorted_dates, daily_closes, ex_date, 0.0)
                if (ex_date and sorted_dates and ex_date[:10] > sorted_dates[0])
                else 0.0
            )
        )
        yahoo_ytm = r.get("_yahoo_ytm_pct")
        if cash > 0:
            if pre_ex_exact > 0:
                entry["yield_sum"] += (cash / pre_ex_exact) * 100.0
                ref_p = pre_ex_exact
            elif yahoo_ytm is not None and float(yahoo_ytm) > 0:
                entry["yield_sum"] += float(yahoo_ytm)
                ref_p = round(cash / (float(yahoo_ytm) / 100.0), 2)
            else:
                ref_p = y_prices.get(y, fallback_p)
                if ref_p > 0:
                    entry["yield_sum"] += (cash / ref_p) * 100.0
        else:
            ref_p = pre_ex_exact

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

    if not by_year:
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
        "source": source or "finmind",
        "yield_formula": "依所屬盈餘年度對齊，現金殖利率＝現金股利 ÷ 除息前一日收盤價",
        "points": points[-12:],
        "table": list(reversed(points[-12:])),
        "schedule": list(reversed(schedule[-16:])),
    }
    if use_cache:
        cache_service.set_json(cache_key, result, ttl_seconds=3600)
    return result


# ==================== 超級總管專屬 FinMind 與備援連線診斷 ====================


def diagnose_finmind_and_backups(db: Session, stock_id: str = "2330") -> dict:
    """
    超級總管專用即時診斷：
    - 遮罩顯示 CHIP_FINMIND_TOKEN 是否設定與尾碼（絕不回傳明文 Token）
    - 同時實測「帶 Token」與「匿名（不帶 Token）」打 FinMind v4，一眼區分「Token 被拒」vs「Render 機房 IP 403 封鎖」
    - 同步檢測富邦 DJ 備援、Yahoo 股利備援、與 PostgreSQL 歷史落地筆數
    """
    settings = get_settings()
    token = _clean_finmind_token(settings.finmind_token)
    token_tail = f"...{token[-4:]}" if len(token) >= 4 else ("***" if token else "")
    probe_start = (date.today() - timedelta(days=120)).isoformat()
    base_params = {"dataset": "TaiwanStockMonthRevenue", "data_id": stock_id, "start_date": probe_start}

    def _probe_finmind(use_token: bool) -> dict:
        t0 = time.perf_counter()
        hdrs = dict(HTTP_HEADERS)
        if use_token and token:
            hdrs["Authorization"] = f"Bearer {token}"
        try:
            with httpx.Client(timeout=8.0, headers=hdrs) as client:
                r = client.get(FINMIND_URL, params=base_params)
            ms = round((time.perf_counter() - t0) * 1000)
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text[:160]}
            data = body.get("data") if isinstance(body, dict) else None
            return {
                "ok": r.status_code == 200 and isinstance(body, dict) and body.get("status") == 200 and bool(data),
                "http_status": r.status_code,
                "api_status": body.get("status") if isinstance(body, dict) else None,
                "msg": str((body.get("msg") if isinstance(body, dict) else "") or body.get("raw", ""))[:160],
                "rows": len(data) if isinstance(data, list) else 0,
                "elapsed_ms": ms,
            }
        except Exception as exc:
            return {
                "ok": False,
                "http_status": 0,
                "api_status": None,
                "msg": str(exc)[:160],
                "rows": 0,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000),
            }

    def _probe_dj() -> dict:
        t0 = time.perf_counter()
        try:
            rev = parse_dj_monthly_revenue_html(_fetch_dj_page(f"/z/zc/zch/zch_{stock_id}.djhtm"))
            earn = parse_dj_quarterly_earnings_html(_fetch_dj_page(f"/z/zc/zce/zce_{stock_id}.djhtm"))
            return {
                "ok": bool(rev) and bool(earn),
                "revenue_months": len(rev),
                "earnings_quarters": len(earn),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:120], "elapsed_ms": round((time.perf_counter() - t0) * 1000)}

    def _probe_yahoo() -> dict:
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=8.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
                r = client.get(YAHOO_TW_DIVIDENDS_URL.format(symbol=f"{stock_id}.TW"))
                rows = parse_yahoo_tw_dividends_payload(r.json()) if r.status_code == 200 else []
            return {
                "ok": bool(rows),
                "http_status": r.status_code,
                "dividend_rows": len(rows),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:120], "elapsed_ms": round((time.perf_counter() - t0) * 1000)}

    with ThreadPoolExecutor(max_workers=4) as ex:
        fut_tok = ex.submit(_probe_finmind, True) if token else None
        fut_anon = ex.submit(_probe_finmind, False)
        fut_dj = ex.submit(_probe_dj)
        fut_yh = ex.submit(_probe_yahoo)

        with_tok_res = fut_tok.result() if fut_tok else None
        anon_res = fut_anon.result()
        dj_res = fut_dj.result()
        yh_res = fut_yh.result()

    # 若實測 FinMind 已恢復正常，自動解除本地熔斷旗標
    if (with_tok_res and with_tok_res["ok"]) or anon_res["ok"]:
        cache_service.delete("finmind:ip_blocked")
        if with_tok_res and with_tok_res["ok"]:
            cache_service.delete("finmind:bad_token")

    if with_tok_res and with_tok_res["ok"]:
        verdict = "✅ FinMind Token 連線正常，可直接使用主資料源。"
    elif (with_tok_res and with_tok_res["http_status"] == 403) or anon_res["http_status"] == 403:
        verdict = "🚫 伺服器出口 IP（如 Render 新加坡共用機房）遭 FinMind 回傳 HTTP 403 封鎖，與 Token 無關；已自動啟用富邦 DJ／Yahoo 股市免 Token 備援並落地保存至資料庫。"
    elif with_tok_res and with_tok_res["http_status"] in (400, 401, 402) and anon_res["ok"]:
        verdict = f"⚠️ FinMind Token 被拒（HTTP {with_tok_res['http_status']}：{with_tok_res['msg']}），但匿名通道正常；請核對 Render 環境變數 CHIP_FINMIND_TOKEN。"
    elif anon_res["ok"]:
        verdict = "⚠️ 尚未設定 CHIP_FINMIND_TOKEN，目前以匿名通道搭配備援運作。"
    else:
        verdict = f"⚠️ FinMind 暫時無法連線（HTTP {anon_res['http_status']}），系統已自動切換至免 Token 備援與資料庫落地歷史。"

    persisted_total = db.query(StockFundamentalHistory).count()
    return {
        "checked_at": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds"),
        "sample_stock_id": stock_id,
        "token_configured": bool(token),
        "token_length": len(token),
        "token_tail": token_tail,
        "verdict": verdict,
        "finmind_with_token": with_tok_res,
        "finmind_anonymous": anon_res,
        "cache_flags": {
            "ip_blocked": cache_service.get_json("finmind:ip_blocked"),
            "bad_token": bool(cache_service.get_json("finmind:bad_token")),
            "last_status": cache_service.get_json("finmind:last_status"),
        },
        "backup_sources": {
            "fubon_dj": dj_res,
            "yahoo_tw_dividends": yh_res,
        },
        "persisted_history_rows": persisted_total,
    }
