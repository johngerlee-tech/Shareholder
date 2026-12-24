from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from models.entities import DailyGovBank, DailyPrice
from scrapers.twse_tpex_scraper import _to_float, _to_int

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}

HISTOCK_BROKER8_URL = "https://histock.tw/stock/broker8.aspx"
DJ_MIRROR_BASES = [
    "https://fubon-ebrokerdj.fbs.com.tw/z/zg",
    "https://djinfo.cathaysec.com.tw/z/zg",
]

# 精誠 JustData 排行代碼對照：(買超代碼, 賣超代碼)
DJ_RANK_CODES = {
    "major": ("F", "FA"),    # 主力買超 / 主力賣超（分點主力進出）
    "foreign": ("D", "DA"),  # 外資買超 / 外資賣超
    "trust": ("DD", "DE"),   # 投信買超 / 投信賣超
}
DJ_VALID_PERIODS = (1, 3, 5, 10, 20, 30)


def _normalize_dj_period(period_days: int) -> int:
    if period_days in DJ_VALID_PERIODS:
        return period_days
    return min(DJ_VALID_PERIODS, key=lambda x: abs(x - period_days))


def parse_histock_broker8_html(html: str) -> tuple[date | None, list[dict]]:
    """
    解析 HiStock 八大公股行庫買賣超排名 HTML（每日 Top 30 買超 ＋ Top 30 賣超）。
    每筆含精準日期、股票代號、股票名稱與八大行庫合計買賣超金額（單位：萬元）。
    """
    pattern = re.compile(
        r"""<li[^>]*onclick=['"]goUrl\(["'](\w+)["']\);?['"][^>]*title=["']([^"']+)["'][^>]*>(.*?)</li>""",
        re.S | re.I,
    )
    parsed_date: date | None = None
    items: list[dict] = []
    seen: set[str] = set()

    for m in pattern.finditer(html):
        stock_id = m.group(1).strip()
        title = m.group(2).strip()
        body = m.group(3)
        if not stock_id or stock_id in seen:
            continue

        # 從 title 擷取真實交易日期（例：2026-12-23 八大公股行庫合計買超 Top.1 : 台積電 (2330) 合計：598,904萬元）
        m_date = re.search(r"(\d{4}-\d{2}-\d{2})", title)
        if m_date:
            try:
                row_date = date.fromisoformat(m_date.group(1))
                if parsed_date is None:
                    parsed_date = row_date
            except ValueError:
                pass

        # 擷取合計金額（萬元）：優先取最後一個 span，其次從 title 備援
        spans = re.findall(r"<span[^>]*>(.*?)</span>", body, re.S | re.I)
        clean_spans = [re.sub(r"<[^>]+>|&nbsp;", "", s).strip() for s in spans]
        amt_10k = 0.0
        if clean_spans:
            amt_10k = _to_float(clean_spans[-1], 0.0)
        if amt_10k == 0.0:
            m_amt = re.search(r"合計[：:]\s*([+-]?[\d,]+(?:\.\d+)?)", title)
            if m_amt:
                amt_10k = _to_float(m_amt.group(1), 0.0)

        # 擷取名稱
        stock_name = ""
        m_name = re.search(r"Top\.\d+\s*:\s*([^\s(]+)", title)
        if m_name:
            stock_name = m_name.group(1).strip()
        elif len(clean_spans) >= 2:
            stock_name = clean_spans[1].strip()

        if amt_10k == 0.0:
            continue
        seen.add(stock_id)
        items.append(
            {
                "stock_id": stock_id,
                "stock_name": stock_name or stock_id,
                "net_amount_10k": round(amt_10k, 2),
            }
        )

    return parsed_date, items


def sync_gov_bank_day(
    db: Session,
    trade_date: date | None = None,
    html_override: str | None = None,
) -> tuple[date | None, int]:
    """
    抓取指定日期（或最新一個交易日）的八大官股買賣超排行，並存入 `daily_gov_bank`。
    若該日為休市日或回傳日期與請求日期不符則跳過，避免重複寫入錯誤日期。
    """
    if html_override is not None:
        html = html_override
    else:
        url = HISTOCK_BROKER8_URL if trade_date is None else f"{HISTOCK_BROKER8_URL}?d={trade_date.isoformat()}"
        with httpx.Client(timeout=20.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
            r = client.get(url)
            r.raise_for_status()
            html = r.text

    parsed_date, items = parse_histock_broker8_html(html)
    if not parsed_date or not items:
        return None, 0
    if trade_date is not None and parsed_date != trade_date:
        return None, 0

    sids = [x["stock_id"] for x in items]
    # 查詢當日或最近收盤價以估算買賣超張數（金額萬元 * 10 / 股價 = 張數）
    price_map: dict[str, float] = {
        r.stock_id: float(r.close)
        for r in db.query(DailyPrice)
        .filter(DailyPrice.stock_id.in_(sids), DailyPrice.trade_date == parsed_date)
        .all()
        if r.close > 0
    }
    missing_sids = [sid for sid in sids if sid not in price_map]
    if missing_sids:
        sub = (
            db.query(DailyPrice.stock_id.label("sid"), func.max(DailyPrice.trade_date).label("md"))
            .filter(DailyPrice.stock_id.in_(missing_sids))
            .group_by(DailyPrice.stock_id)
            .subquery()
        )
        for r in (
            db.query(DailyPrice)
            .join(sub, (DailyPrice.stock_id == sub.c.sid) & (DailyPrice.trade_date == sub.c.md))
            .all()
        ):
            if r.close > 0:
                price_map[r.stock_id] = float(r.close)

    existing = {
        r.stock_id: r
        for r in db.query(DailyGovBank).filter(DailyGovBank.trade_date == parsed_date).all()
    }
    updated = 0
    for row in items:
        sid = row["stock_id"]
        amt_10k = float(row["net_amount_10k"])
        close_p = price_map.get(sid, 0.0)
        # 1 張 = 1,000 股；金額(萬元) = 金額(元) / 10,000 -> 張數 = 金額(萬元) * 10 / 股價
        est_lots = int(round((amt_10k * 10.0) / close_p)) if close_p > 0 else 0

        rec = existing.get(sid)
        if rec:
            rec.stock_name = row["stock_name"]
            rec.net_amount_10k = amt_10k
            rec.net_lots = est_lots
        else:
            db.add(
                DailyGovBank(
                    stock_id=sid,
                    stock_name=row["stock_name"],
                    trade_date=parsed_date,
                    net_amount_10k=amt_10k,
                    net_lots=est_lots,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d gov-bank rows for %s", updated, parsed_date)
    return parsed_date, updated


def backfill_gov_bank_20d(db: Session, target_days: int = 20) -> dict[str, int]:
    """
    補齊近 target_days（預設 20）個完整交易日的八大官股買賣超資料，
    讓 1日／3日／5日／10日／20日 官股買賣超排行皆為 100% 真實多日累計數據。
    """
    # 先同步最新一個交易日，取得實際基準日期
    latest_d, latest_cnt = sync_gov_bank_day(db)

    existing_dates = {
        r[0]
        for r in db.query(DailyGovBank.trade_date, func.count(DailyGovBank.stock_id))
        .group_by(DailyGovBank.trade_date)
        .having(func.count(DailyGovBank.stock_id) >= 30)
        .all()
    }
    if len(existing_dates) >= target_days:
        return {"days_synced": 1 if latest_cnt else 0, "total_complete_days": len(existing_dates), "rows": latest_cnt}

    anchor = latest_d or datetime.now(TAIPEI_TZ).date()
    candidate_dates: list[date] = []
    cur = anchor
    for _ in range(42):
        cur = cur - timedelta(days=1)
        if cur.weekday() < 5 and cur not in existing_dates:
            candidate_dates.append(cur)

    # 先併發抓 HTML，再由主執行緒寫入資料庫（避免 SQLAlchemy Session 跨執行緒衝突）
    needed = max(0, target_days - len(existing_dates))
    batch_dates = candidate_dates[: needed + 8]

    def _fetch_html(d: date) -> tuple[date, str]:
        try:
            with httpx.Client(timeout=15.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                r = client.get(f"{HISTOCK_BROKER8_URL}?d={d.isoformat()}")
                if r.status_code == 200:
                    return d, r.text
        except Exception as exc:
            logger.debug("HiStock fetch %s failed: %s", d, exc)
        return d, ""

    fetched: list[tuple[date, str]] = []
    if batch_dates:
        with ThreadPoolExecutor(max_workers=4) as ex:
            fetched = list(ex.map(_fetch_html, batch_dates))

    days_synced = 1 if latest_cnt else 0
    total_rows = latest_cnt
    complete_days = set(existing_dates)
    for d, html in fetched:
        if len(complete_days) >= target_days:
            break
        if not html:
            continue
        pd_date, cnt = sync_gov_bank_day(db, trade_date=d, html_override=html)
        if pd_date and cnt >= 30:
            complete_days.add(pd_date)
            days_synced += 1
            total_rows += cnt

    logger.info("Backfilled gov-bank 20d: +%d days (+%d rows), total=%d complete days", days_synced, total_rows, len(complete_days))
    return {"days_synced": days_synced, "total_complete_days": len(complete_days), "rows": total_rows}


def parse_dj_ranking_html(html: str, default_year: int | None = None) -> tuple[date | None, list[dict]]:
    """
    解析精誠 JustData（富邦 eBrokerDJ／國泰 DJ）排行 HTML 表格：
    欄位：名次 | 股票名稱 | 收盤價 | 漲跌 | 漲跌幅 | [買進張數 | 賣出張數] | 買賣超張數
    """
    today_tw = datetime.now(TAIPEI_TZ).date()
    year = default_year or today_tw.year
    parsed_date: date | None = None
    m_dt = re.search(r"日期[：:]\s*(\d{1,2})/(\d{1,2})", html)
    if m_dt:
        mm, dd = int(m_dt.group(1)), int(m_dt.group(2))
        try:
            cand = date(year, mm, dd)
            # 若跨年（例：1 月初看到 12/31）自動往前推一年
            if cand > today_tw + timedelta(days=7):
                cand = date(year - 1, mm, dd)
            parsed_date = cand
        except ValueError:
            pass

    items: list[dict] = []
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I)
    for row in rows:
        m_stk = re.search(r"Link2Stk\('(\w+)'\)[^>]*>([^<]+)</a>", row, re.I)
        if not m_stk:
            continue
        stock_id = m_stk.group(1).strip()
        raw_name = m_stk.group(2).strip()
        # 移除前方重複代號（例："5388  中磊" -> "中磊"）
        name = re.sub(rf"^{re.escape(stock_id)}\s*", "", raw_name).strip() or stock_id

        tds = [
            re.sub(r"<[^>]+>|&nbsp;", "", td).replace("\r", "").replace("\n", "").strip()
            for td in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)
        ]
        if len(tds) < 6:
            continue

        rank = _to_int(tds[0], len(items) + 1)
        price = _to_float(tds[2], 0.0)
        change = _to_float(tds[3].replace(" ", ""), 0.0)
        change_pct = _to_float(tds[4].replace("%", "").replace(" ", ""), 0.0)

        if len(tds) >= 8:
            buy_lots = _to_int(tds[5], 0)
            sell_lots = _to_int(tds[6], 0)
            net_lots = _to_int(tds[7], 0)
        else:
            buy_lots = 0
            sell_lots = 0
            net_lots = _to_int(tds[-1], 0)

        items.append(
            {
                "rank": rank,
                "stock_id": stock_id,
                "name": name,
                "price": price,
                "change": change,
                "change_pct": change_pct,
                "buy_lots": buy_lots,
                "sell_lots": sell_lots,
                "net_lots": net_lots,
            }
        )
    return parsed_date, items


def _fetch_single_dj_market(code: str, mkt_flag: str, days: int) -> tuple[date | None, list[dict]]:
    """依序嘗試富邦／國泰 JustData 鏡像抓取單一市場（0=上市, 1=上櫃）排行"""
    for base in DJ_MIRROR_BASES:
        url = f"{base}/zg_{code}_{mkt_flag}_{days}.djhtm"
        try:
            with httpx.Client(timeout=12.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                r = client.get(url)
                if r.status_code != 200:
                    continue
                html = r.content.decode("big5", errors="ignore")
                dt, rows = parse_dj_ranking_html(html)
                if rows:
                    mkt_name = "TWSE" if mkt_flag == "0" else "TPEx"
                    for row in rows:
                        row["market"] = mkt_name
                    return dt, rows
        except Exception as exc:
            logger.debug("DJ fetch failed (%s): %s", url, exc)
    return None, []


def fetch_dj_ranking(
    kind: str = "major",
    market: str = "ALL",
    period_days: int = 1,
    sort_order: str = "desc",
) -> tuple[date | None, list[dict]]:
    """
    即時抓取真實市場排行（精誠 JustData 券商報表引擎，支援 1/3/5/10/20 日）：
    - kind='major'：主力買賣超（分點前 15 大主力券商進出差額）
    - kind='foreign'：外資買賣超（冷啟動備援／驗證基準）
    - kind='trust'：投信買賣超（冷啟動備援／驗證基準）
    """
    if kind not in DJ_RANK_CODES or market == "EMERGING":
        return None, []

    days = _normalize_dj_period(period_days)
    want_buy = sort_order.lower() != "asc"
    code = DJ_RANK_CODES[kind][0] if want_buy else DJ_RANK_CODES[kind][1]

    from services.cache import cache_service

    cache_key = f"dj_rank:{kind}:{market}:{days}:{sort_order.lower()}"
    cached = cache_service.get_json(cache_key)
    if cached:
        dt = date.fromisoformat(cached["date"]) if cached.get("date") else None
        return dt, cached.get("items") or []

    mkt_flags = ["0", "1"] if market == "ALL" else (["0"] if market == "TWSE" else ["1"])
    all_rows: list[dict] = []
    ref_date: date | None = None

    if len(mkt_flags) == 2:
        with ThreadPoolExecutor(max_workers=2) as ex:
            results = list(ex.map(lambda mf: _fetch_single_dj_market(code, mf, days), mkt_flags))
        for dt, rows in results:
            if dt and (ref_date is None or dt > ref_date):
                ref_date = dt
            all_rows.extend(rows)
    else:
        ref_date, all_rows = _fetch_single_dj_market(code, mkt_flags[0], days)

    # 合併上市＋上櫃後依買賣超張數排序（買超降冪、賣超升冪），去重保留前 50 筆
    dedup: dict[str, dict] = {}
    for row in all_rows:
        dedup.setdefault(row["stock_id"], row)
    merged = list(dedup.values())
    merged.sort(key=lambda x: x["net_lots"], reverse=want_buy)

    if merged:
        cache_service.set_json(
            cache_key,
            {"date": ref_date.isoformat() if ref_date else None, "items": merged},
            ttl_seconds=600,
        )
    return ref_date, merged


# 精誠 JustData 個股「主力進出（分點日報）」固定天期代碼：
# 1=近1日, 2=近5日, 3=近10日, 4=近20日, 5=近40日, 6=近60日, 7=近120日, 8=近240日
DJ_STOCK_BROKER_BASE_MIRRORS = [
    "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zco",
    "https://djinfo.cathaysec.com.tw/z/zc/zco",
]
DJ_STOCK_BROKER_PERIOD_CODE: dict[int, str] = {
    1: "1",
    5: "2",
    10: "3",
    20: "4",
    40: "5",
    60: "6",
    120: "7",
    240: "8",
}


def _decode_dj_broker_code(raw_code: str) -> str:
    """精誠 JustData 分點代碼解碼（例：'0039004100300030' -> '9A00'）"""
    s = str(raw_code or "").strip()
    if len(s) >= 8 and len(s) % 4 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", s):
        try:
            decoded = bytes.fromhex(s).decode("utf-16-be").strip()
            if decoded and re.fullmatch(r"[0-9A-Za-z\-]+", decoded):
                return decoded
        except Exception:
            pass
    return s


def parse_dj_stock_broker_html(html: str) -> tuple[date | None, list[dict], list[dict]]:
    """
    解析精誠 JustData 個股「主力進出／分點買賣超」HTML 表格（富邦 eBrokerDJ / 國泰 DJ）：
    每列 10 欄：買超券商 | 買進 | 賣出 | 買超 | 佔成交比重 | 賣超券商 | 買進 | 賣出 | 賣超 | 佔成交比重
    """
    parsed_date: date | None = None
    # 優先擷取資料期間結束日期（例：2026/12/24）
    dts = re.findall(r"(20\d{2})/(\d{1,2})/(\d{1,2})", html)
    if dts:
        valid_dts: list[date] = []
        for y_s, m_s, d_s in dts[:6]:
            try:
                valid_dts.append(date(int(y_s), int(m_s), int(d_s)))
            except ValueError:
                continue
        if valid_dts:
            parsed_date = max(valid_dts)

    buys: list[dict] = []
    sells: list[dict] = []

    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
        if "zco0.djhtm" not in row or "總表" in row:
            continue
        tds = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>|&nbsp;", "", td)).strip()
            for td in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S | re.I)
        ]
        if len(tds) < 10:
            continue
        codes = re.findall(r"zco0\.djhtm\?a=\w+&b=([^'\"&]+)", row, re.I)
        b_code = _decode_dj_broker_code(codes[0]) if len(codes) >= 1 else ""
        s_code = _decode_dj_broker_code(codes[1]) if len(codes) >= 2 else ""

        b_name = tds[0].strip()
        b_buy = _to_int(tds[1], 0)
        b_sell = _to_int(tds[2], 0)
        b_net = abs(_to_int(tds[3], 0))
        if b_name and b_net > 0:
            buys.append(
                {
                    "broker_code": b_code or b_name,
                    "broker_name": b_name,
                    "buy_lots": b_buy,
                    "sell_lots": b_sell,
                    "net_lots": b_net,
                }
            )

        s_name = tds[5].strip()
        s_buy = _to_int(tds[6], 0)
        s_sell = _to_int(tds[7], 0)
        s_net = abs(_to_int(tds[8], 0))
        if s_name and s_net > 0:
            sells.append(
                {
                    "broker_code": s_code or s_name,
                    "broker_name": s_name,
                    "buy_lots": s_buy,
                    "sell_lots": s_sell,
                    "net_lots": s_net,
                }
            )

    buys.sort(key=lambda x: x["net_lots"], reverse=True)
    sells.sort(key=lambda x: x["net_lots"], reverse=True)
    return parsed_date, buys[:10], sells[:10]


def fetch_dj_stock_broker_report(
    stock_id: str,
    days: int = 1,
    ref_end_date: date | None = None,
    html_override: str | None = None,
) -> tuple[date | None, list[dict], list[dict]]:
    """
    透過富邦／國泰 JustData 抓取 100% 真實免費個股分點買賣超 Top10（上市＋上櫃皆適用）：
    - 支援 1 / 5 / 10 / 20 / 40 / 60 / 120 / 240 日原生區間，及 3 日等自訂日期區間。
    - 結果快取 10 分鐘。
    """
    if html_override is not None:
        return parse_dj_stock_broker_html(html_override)

    from services.cache import cache_service

    cache_key = f"dj_stk_broker:{stock_id}:{days}"
    cached = cache_service.get_json(cache_key)
    if cached:
        dt = date.fromisoformat(cached["date"]) if cached.get("date") else None
        return dt, cached.get("buys") or [], cached.get("sells") or []

    period_code = DJ_STOCK_BROKER_PERIOD_CODE.get(days)
    end_d = ref_end_date or datetime.now(TAIPEI_TZ).date()
    # 估算對應交易日數的日曆起日（例：3 交易日往前推 4~5 個日曆日，跳過週末）
    start_d = end_d
    if period_code is None:
        rem = max(1, days - 1)
        while rem > 0:
            start_d -= timedelta(days=1)
            if start_d.weekday() < 5:
                rem -= 1

    for base in DJ_STOCK_BROKER_BASE_MIRRORS:
        if period_code is not None:
            url = f"{base}/zco_{stock_id}_{period_code}.djhtm"
        else:
            url = f"{base}/zco.djhtm?a={stock_id}&e={start_d.isoformat()}&f={end_d.isoformat()}"
        try:
            with httpx.Client(timeout=12.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                r = client.get(url)
                if r.status_code != 200:
                    continue
                html = r.content.decode("big5", errors="ignore")
                dt, buys, sells = parse_dj_stock_broker_html(html)
                if buys or sells:
                    cache_service.set_json(
                        cache_key,
                        {
                            "date": dt.isoformat() if dt else None,
                            "buys": buys,
                            "sells": sells,
                        },
                        ttl_seconds=600,
                    )
                    return dt, buys, sells
        except Exception as exc:
            logger.debug("DJ stock broker fetch failed (%s): %s", url, exc)

    return None, [], []
