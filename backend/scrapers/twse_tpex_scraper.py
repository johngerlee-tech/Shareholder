from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
import httpx
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import DailyInstitutional, DailyPrice, MarketOverview, Stock

logger = logging.getLogger(__name__)

TAIPEI_TZ = timezone(timedelta(hours=8))
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999"
TWSE_BFI82U_URL = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"
TPEX_INDEX_URL = "https://www.tpex.org.tw/openapi/v1/tpex_index"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ChipShareholderApp/1.0)"}


def _taipei_today() -> date:
    return datetime.now(TAIPEI_TZ).date()


def _to_float(val: str | float | int | None, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = str(val).replace(",", "").replace("+", "").replace("X", "").strip()
    if not cleaned or cleaned in ("--", "---", "N/A"):
        return default
    try:
        return float(cleaned)
    except ValueError:
        return default


def _to_int(val: str | float | int | None, default: int = 0) -> int:
    return int(round(_to_float(val, float(default))))


def _shares_to_lots(shares: int | float) -> int:
    """將股數精準四捨五入換算為張數（修正 Python 負數 // 1000 無條件捨去偏差）"""
    return int(round(float(shares) / 1000.0))


def _parse_tw_date(raw: str | None, fallback: date | None = None) -> date:
    """解析民國日期（如 1151221）或西元日期（如 20261221 / 2026-12-21）"""
    if raw:
        digits = re.sub(r"\D", "", str(raw))
        if len(digits) == 8:
            try:
                return datetime.strptime(digits, "%Y%m%d").date()
            except ValueError:
                pass
        elif len(digits) == 7:
            try:
                y = int(digits[:3]) + 1911
                m = int(digits[3:5])
                d = int(digits[5:7])
                return date(y, m, d)
            except ValueError:
                pass
    return fallback or _taipei_today()


def _parse_sign(sign_html: str | None) -> float:
    s = str(sign_html or "")
    if "-" in s:
        return -1.0
    return 1.0


def _extract_leading_int(text_val: str | None) -> int:
    """從 '868(28)' 或 '1,234' 擷取前方整數"""
    m = re.match(r"\s*([\d,]+)", str(text_val or ""))
    return int(m.group(1).replace(",", "")) if m else 0


def sync_market_overview(
    db: Session,
    mi_index_payload: dict | None = None,
    bfi82u_payload: dict | None = None,
    tpex_index_payload: list[dict] | None = None,
) -> dict:
    """
    抓取並更新當日真實大盤總覽：
    - TWSE RWD MI_INDEX（加權指數、漲跌、總成交額億元、股票漲跌持平家數）
    - TWSE BFI82U（外資／投信／自營商買賣超金額億元）
    - TPEx OpenAPI tpex_index（櫃買指數收盤與漲跌）
    """
    with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
        if mi_index_payload is None:
            r = client.get(TWSE_MI_INDEX_URL)
            r.raise_for_status()
            mi_index_payload = r.json()
        if bfi82u_payload is None:
            try:
                r = client.get(TWSE_BFI82U_URL)
                r.raise_for_status()
                bfi82u_payload = r.json()
            except Exception:
                bfi82u_payload = {}
        if tpex_index_payload is None:
            try:
                r = client.get(TPEX_INDEX_URL)
                r.raise_for_status()
                tpex_index_payload = r.json()
            except Exception:
                tpex_index_payload = []

    trade_date = _parse_tw_date(mi_index_payload.get("date"))
    tables = mi_index_payload.get("tables") or []

    taiex_close = 0.0
    taiex_change = 0.0
    taiex_change_pct = 0.0
    taiex_volume_billion = 0.0
    advancing = 0
    declining = 0
    unchanged = 0

    for tbl in tables:
        rows = tbl.get("data") or []
        title = str(tbl.get("title") or "")
        for row in rows:
            if not row:
                continue
            first = str(row[0]).strip()
            if first == "發行量加權股價指數" and len(row) >= 5:
                taiex_close = _to_float(row[1])
                sign = _parse_sign(row[2])
                taiex_change = round(sign * abs(_to_float(row[3])), 2)
                taiex_change_pct = round(sign * abs(_to_float(row[4])), 2)
            elif "大盤統計資訊" in title and ("總計" in first or "合計" in first or "一般股票" in first) and len(row) >= 2:
                val_b = round(_to_float(row[1]) / 1e8, 1)
                if "總計" in first or "合計" in first or taiex_volume_billion == 0:
                    taiex_volume_billion = val_b
            elif "漲跌證券數合計" in title and len(row) >= 3:
                if "上漲" in first:
                    advancing = _extract_leading_int(row[2])
                elif "下跌" in first:
                    declining = _extract_leading_int(row[2])
                elif "持平" in first:
                    unchanged = _extract_leading_int(row[2])

    # 若大盤統計沒有總計列，累加成交金額
    if taiex_volume_billion == 0.0:
        for tbl in tables:
            if "大盤統計資訊" in str(tbl.get("title") or ""):
                total_ntd = sum(_to_float(r[1]) for r in (tbl.get("data") or []) if len(r) >= 2 and not str(r[0]).startswith("總"))
                taiex_volume_billion = round(total_ntd / 1e8, 1)

    # 三大法人買賣超金額（元 -> 億元）
    foreign_b = 0.0
    trust_b = 0.0
    dealer_b = 0.0
    for row in (bfi82u_payload or {}).get("data") or []:
        if len(row) < 4:
            continue
        label = str(row[0])
        net_b = round(_to_float(row[3]) / 1e8, 2)
        if "外資" in label:
            foreign_b = round(foreign_b + net_b, 2)
        elif "投信" in label:
            trust_b = round(trust_b + net_b, 2)
        elif "自營商" in label:
            dealer_b = round(dealer_b + net_b, 2)

    # 櫃買指數（取最新一筆）
    tpex_close = 0.0
    tpex_change = 0.0
    tpex_change_pct = 0.0
    if isinstance(tpex_index_payload, list) and tpex_index_payload:
        latest_tpex = tpex_index_payload[-1]
        tpex_close = _to_float(latest_tpex.get("Close"))
        tpex_change = _to_float(latest_tpex.get("Change"))
        prev_tpex = tpex_close - tpex_change
        tpex_change_pct = round((tpex_change / prev_tpex) * 100, 2) if prev_tpex > 0 else 0.0

    # 繼承前一日的融資／期貨欄位（若當日尚未單獨抓取期交所）
    prev_ov = (
        db.query(MarketOverview)
        .filter(MarketOverview.trade_date < trade_date)
        .order_by(MarketOverview.trade_date.desc())
        .first()
    )

    existing = db.query(MarketOverview).filter_by(trade_date=trade_date).first()
    if taiex_close <= 0:
        return {"trade_date": str(trade_date), "updated": 0}

    target = existing or MarketOverview(trade_date=trade_date)
    target.taiex_close = taiex_close
    target.taiex_change = taiex_change
    target.taiex_change_pct = taiex_change_pct
    target.taiex_volume_billion = taiex_volume_billion
    target.tpex_close = tpex_close or (prev_ov.tpex_close if prev_ov else 0.0)
    target.tpex_change = tpex_change
    target.tpex_change_pct = tpex_change_pct
    target.tpex_volume_billion = prev_ov.tpex_volume_billion if prev_ov else 0.0
    target.advancing_count = advancing
    target.declining_count = declining
    target.unchanged_count = unchanged
    target.foreign_net_billion = foreign_b
    target.trust_net_billion = trust_b
    target.dealer_net_billion = dealer_b
    if not existing:
        target.margin_balance_billion = prev_ov.margin_balance_billion if prev_ov else 0.0
        target.margin_change_billion = prev_ov.margin_change_billion if prev_ov else 0.0
        target.short_balance_lots = prev_ov.short_balance_lots if prev_ov else 0
        target.short_change_lots = prev_ov.short_change_lots if prev_ov else 0
        target.tx_foreign_oi_net = prev_ov.tx_foreign_oi_net if prev_ov else 0
        target.tx_foreign_oi_change = prev_ov.tx_foreign_oi_change if prev_ov else 0
        target.mtx_retail_ratio_pct = prev_ov.mtx_retail_ratio_pct if prev_ov else 0.0
        db.add(target)

    db.commit()
    logger.info("Synced MarketOverview for %s (TAIEX=%.2f, TPEx=%.2f)", trade_date, taiex_close, target.tpex_close)
    return {"trade_date": str(trade_date), "taiex_close": taiex_close, "tpex_close": target.tpex_close, "updated": 1}


def sync_twse_daily_prices(
    db: Session,
    trade_date: date | None = None,
    payload_override: list[dict] | None = None,
    mi_index_override: dict | None = None,
) -> int:
    """
    優先抓取證交所官網即時盤後端點 `MI_INDEX`（當日收盤即刻更新，並同步寫入大盤總覽），
    若傳入舊格式 `payload_override` 則相容 `STOCK_DAY_ALL` 結構。
    """
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    updated = 0

    if payload_override is not None:
        # 相容舊格式 list[dict]
        target_date = trade_date or _parse_tw_date(payload_override[0].get("Date") if payload_override else None)
        for row in payload_override:
            stock_id = str(row.get("Code") or "").strip()
            name = str(row.get("Name") or stock_id).strip()
            if not stock_id or len(stock_id) > 6:
                continue
            close_p = _to_float(row.get("ClosingPrice"))
            if close_p <= 0:
                continue
            open_p = _to_float(row.get("OpeningPrice"), close_p)
            high_p = _to_float(row.get("HighestPrice"), close_p)
            low_p = _to_float(row.get("LowestPrice"), close_p)
            change = _to_float(row.get("Change"), 0.0)
            prev_close = close_p - change
            change_pct = round((change / prev_close) * 100, 2) if prev_close > 0 else 0.0
            volume_lots = _to_int(row.get("TradeVolume")) // 1000
            turnover_10k = round(_to_float(row.get("TradeValue")) / 10000.0, 2)
            updated += _upsert_daily_price(
                db, existing_stocks, stock_id, name, "TWSE", "上市",
                target_date, open_p, high_p, low_p, close_p, change, change_pct, volume_lots, turnover_10k,
            )
        db.commit()
        return updated

    # 正式路徑：使用 TWSE RWD MI_INDEX（當日 14:30 後即提供今日最新數據）
    if mi_index_override is not None:
        mi_data = mi_index_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            resp = client.get(TWSE_MI_INDEX_URL)
            resp.raise_for_status()
            mi_data = resp.json()

    if mi_data.get("stat") != "OK":
        logger.warning("TWSE MI_INDEX stat=%s", mi_data.get("stat"))
        return 0

    target_date = trade_date or _parse_tw_date(mi_data.get("date"))
    # 順便用同一份 payload 更新今日真實大盤總覽
    try:
        sync_market_overview(db, mi_index_payload=mi_data)
    except Exception:
        logger.exception("Failed to sync market overview during TWSE sync")

    # 找出「每日收盤行情」表格（欄位含「證券代號」「收盤價」）
    quote_rows = []
    for tbl in mi_data.get("tables") or []:
        fields = tbl.get("fields") or []
        if "證券代號" in fields and "收盤價" in fields:
            quote_rows = tbl.get("data") or []
            break

    # 批次讀取當日既有 DailyPrice，避免逐檔 SELECT
    existing_prices = {
        p.stock_id: p
        for p in db.query(DailyPrice).filter(DailyPrice.trade_date == target_date).all()
    }

    for row in quote_rows:
        if len(row) < 11:
            continue
        stock_id = str(row[0]).strip()
        name = str(row[1]).strip()
        if not stock_id or len(stock_id) > 6:
            continue

        close_p = _to_float(row[8])
        if close_p <= 0:
            continue

        open_p = _to_float(row[5], close_p)
        high_p = _to_float(row[6], close_p)
        low_p = _to_float(row[7], close_p)
        sign = _parse_sign(row[9])
        change = round(sign * abs(_to_float(row[10])), 2)
        prev_close = close_p - change
        change_pct = round((change / prev_close) * 100, 2) if prev_close > 0 else 0.0
        volume_lots = _to_int(row[2]) // 1000
        turnover_10k = round(_to_float(row[4]) / 10000.0, 2)

        if stock_id not in existing_stocks:
            db.add(Stock(stock_id=stock_id, name=name, market="TWSE", industry="上市"))
            db.flush()
            existing_stocks.add(stock_id)

        ep = existing_prices.get(stock_id)
        if ep:
            ep.open = open_p
            ep.high = high_p
            ep.low = low_p
            ep.close = close_p
            ep.change = change
            ep.change_pct = change_pct
            ep.volume = volume_lots
            ep.turnover = turnover_10k
        else:
            db.add(
                DailyPrice(
                    stock_id=stock_id,
                    trade_date=target_date,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=close_p,
                    change=change,
                    change_pct=change_pct,
                    volume=volume_lots,
                    turnover=turnover_10k,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE daily prices (RWD MI_INDEX) for %s", updated, target_date)
    return updated


def _upsert_daily_price(
    db: Session,
    existing_stocks: set[str],
    stock_id: str,
    name: str,
    market: str,
    industry: str,
    target_date: date,
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    change: float,
    change_pct: float,
    volume_lots: int,
    turnover_10k: float,
) -> int:
    if stock_id not in existing_stocks:
        db.add(Stock(stock_id=stock_id, name=name, market=market, industry=industry))
        db.flush()
        existing_stocks.add(stock_id)

    existing_price = (
        db.query(DailyPrice).filter_by(stock_id=stock_id, trade_date=target_date).first()
    )
    if existing_price:
        existing_price.open = open_p
        existing_price.high = high_p
        existing_price.low = low_p
        existing_price.close = close_p
        existing_price.change = change
        existing_price.change_pct = change_pct
        existing_price.volume = volume_lots
        existing_price.turnover = turnover_10k
    else:
        db.add(
            DailyPrice(
                stock_id=stock_id,
                trade_date=target_date,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                change=change,
                change_pct=change_pct,
                volume=volume_lots,
                turnover=turnover_10k,
            )
        )
    return 1


def sync_twse_institutional(db: Session, trade_date: date | None = None, payload_override: dict | None = None) -> int:
    """抓取證交所三大法人買賣超 T86（使用台北日期與交易所真實回傳日期）"""
    settings = get_settings()

    if payload_override is not None:
        data = payload_override
        target_date = trade_date or _parse_tw_date(data.get("date"))
    else:
        # 不帶 date 參數時 TWSE RWD 會自動回傳最新一個已結算交易日；若指定 trade_date 則帶入
        url = settings.twse_t86_url
        if trade_date is not None:
            url = f"{url}&date={trade_date.strftime('%Y%m%d')}"
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            resp = client.get(url)
            resp.raise_for_status()
            data = resp.json()
        target_date = trade_date or _parse_tw_date(data.get("date"))

    rows = data.get("data") or []
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }
    updated = 0

    for row in rows:
        if len(row) < 19:
            continue
        stock_id = str(row[0]).strip()
        if stock_id not in existing_stocks:
            continue

        foreign_net = _shares_to_lots(_to_int(row[4]) + _to_int(row[7]))
        trust_net = _shares_to_lots(_to_int(row[10]))
        dealer_net = _shares_to_lots(_to_int(row[11]))
        total_net = _shares_to_lots(_to_int(row[18]))

        existing = existing_inst.get(stock_id)
        if existing:
            existing.foreign_net = foreign_net
            existing.trust_net = trust_net
            existing.dealer_net = dealer_net
            existing.total_inst_net = total_net
        else:
            db.add(
                DailyInstitutional(
                    stock_id=stock_id,
                    trade_date=target_date,
                    foreign_net=foreign_net,
                    trust_net=trust_net,
                    dealer_net=dealer_net,
                    total_inst_net=total_net,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE institutional rows for %s", updated, target_date)
    return updated


def sync_tpex_daily_prices(db: Session, trade_date: date | None = None, payload_override: list[dict] | None = None) -> int:
    """抓取櫃買中心 OpenAPI 每日上櫃收盤行情（自動解析真實民國交易日）"""
    settings = get_settings()

    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            resp = client.get(settings.tpex_daily_quotes_url)
            resp.raise_for_status()
            records = resp.json()

    if not records:
        return 0

    target_date = trade_date or _parse_tw_date(records[0].get("Date"))
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_prices = {
        p.stock_id: p
        for p in db.query(DailyPrice).filter(DailyPrice.trade_date == target_date).all()
    }
    updated = 0

    for row in records:
        stock_id = str(row.get("SecuritiesCompanyCode") or "").strip()
        name = str(row.get("CompanyName") or stock_id).strip()
        if not stock_id or len(stock_id) > 6:
            continue

        close_p = _to_float(row.get("Close"))
        if close_p <= 0:
            continue

        open_p = _to_float(row.get("Open"), close_p)
        high_p = _to_float(row.get("High"), close_p)
        low_p = _to_float(row.get("Low"), close_p)
        change = _to_float(row.get("Change"), 0.0)
        prev_close = close_p - change
        change_pct = round((change / prev_close) * 100, 2) if prev_close > 0 else 0.0
        volume_lots = _to_int(row.get("TradingShares")) // 1000
        turnover_10k = round(_to_float(row.get("TransactionAmount")) / 10000.0, 2)

        if stock_id not in existing_stocks:
            db.add(Stock(stock_id=stock_id, name=name, market="TPEx", industry="上櫃"))
            db.flush()
            existing_stocks.add(stock_id)

        ep = existing_prices.get(stock_id)
        if ep:
            ep.open = open_p
            ep.high = high_p
            ep.low = low_p
            ep.close = close_p
            ep.change = change
            ep.change_pct = change_pct
            ep.volume = volume_lots
            ep.turnover = turnover_10k
        else:
            db.add(
                DailyPrice(
                    stock_id=stock_id,
                    trade_date=target_date,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=close_p,
                    change=change,
                    change_pct=change_pct,
                    volume=volume_lots,
                    turnover=turnover_10k,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TPEx daily prices for %s", updated, target_date)
    return updated


TPEX_3INSTI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"
TPEX_3INSTI_HIST_URL = "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
TPEX_MARGIN_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance"


def sync_tpex_institutional_by_date(
    db: Session,
    trade_date: date,
    payload_override: dict | None = None,
) -> int:
    """
    抓取櫃買中心指定歷史交易日的上櫃三大法人買賣超明細（官方 JSON API）。
    用於補齊近 20 個交易日的完整全市場上櫃法人資料，確保 1/3/5/10/20 日排行 100% 真實。
    """
    if payload_override is not None:
        data = payload_override
    else:
        date_str = trade_date.strftime("%Y/%m/%d")
        with httpx.Client(timeout=25.0, headers=HTTP_HEADERS) as client:
            resp = client.get(
                TPEX_3INSTI_HIST_URL,
                params={"type": "Daily", "sect": "EW", "date": date_str, "response": "json"},
            )
            resp.raise_for_status()
            data = resp.json()

    tables = data.get("tables") or []
    if not tables:
        return 0
    tbl = tables[0]
    rows = tbl.get("data") or []
    if not rows:
        return 0

    parsed_date = _parse_tw_date(tbl.get("date"), fallback=trade_date)
    if parsed_date != trade_date:
        return 0

    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == parsed_date).all()
    }
    updated = 0

    for row in rows:
        if len(row) < 24:
            continue
        stock_id = str(row[0]).strip()
        if not stock_id or stock_id not in existing_stocks:
            continue

        # 櫃買中心 24 欄官方定義：[10]=外資及陸資合計買賣超股數, [13]=投信買賣超股數, [22]=自營商合計, [23]=三大法人合計
        foreign_net = _shares_to_lots(_to_int(row[10]))
        trust_net = _shares_to_lots(_to_int(row[13]))
        dealer_net = _shares_to_lots(_to_int(row[22]))
        total_net = _shares_to_lots(_to_int(row[23]))

        rec = existing_inst.get(stock_id)
        if rec:
            rec.foreign_net = foreign_net
            rec.trust_net = trust_net
            rec.dealer_net = dealer_net
            rec.total_inst_net = total_net
        else:
            db.add(
                DailyInstitutional(
                    stock_id=stock_id,
                    trade_date=parsed_date,
                    foreign_net=foreign_net,
                    trust_net=trust_net,
                    dealer_net=dealer_net,
                    total_inst_net=total_net,
                )
            )
        updated += 1

    if updated:
        db.commit()
    logger.info("Synced %d TPEx historical institutional rows for %s", updated, parsed_date)
    return updated


def sync_tpex_institutional(db: Session, payload_override: list[dict] | None = None) -> int:
    """抓取櫃買中心 OpenAPI 每日上櫃三大法人買賣超（讓上櫃股也能完整呈現於法人排行）"""
    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            resp = client.get(TPEX_3INSTI_URL)
            resp.raise_for_status()
            records = resp.json()

    if not records:
        return 0

    target_date = _parse_tw_date(records[0].get("Date"))
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }
    updated = 0

    for row in records:
        stock_id = str(row.get("SecuritiesCompanyCode") or "").strip()
        if not stock_id or stock_id not in existing_stocks:
            continue

        # 欄位鍵名可能含空白，統一模糊擷取外資／投信／自營商／合計差額（單位：股 -> 張）
        f_val = (
            row.get("ForeignInvestorsIncludeMainlandAreaInvestors-Difference")
            or row.get("ForeignInvestorsInclude MainlandAreaInvestors-Difference")
            or row.get("Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference")
            or 0
        )
        t_val = row.get("SecuritiesInvestmentTrustCompanies-Difference") or 0
        d_val = row.get("Dealers-Difference") or 0
        tot_val = row.get("TotalDifference")

        foreign_net = _shares_to_lots(_to_int(f_val))
        trust_net = _shares_to_lots(_to_int(t_val))
        dealer_net = _shares_to_lots(_to_int(d_val))
        total_net = _shares_to_lots(_to_int(tot_val)) if tot_val is not None else (foreign_net + trust_net + dealer_net)

        rec = existing_inst.get(stock_id)
        if rec:
            rec.foreign_net = foreign_net
            rec.trust_net = trust_net
            rec.dealer_net = dealer_net
            rec.total_inst_net = total_net
        else:
            db.add(
                DailyInstitutional(
                    stock_id=stock_id,
                    trade_date=target_date,
                    foreign_net=foreign_net,
                    trust_net=trust_net,
                    dealer_net=dealer_net,
                    total_inst_net=total_net,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TPEx institutional rows for %s", updated, target_date)
    return updated


def sync_tpex_margin_trading(db: Session, payload_override: list[dict] | None = None) -> int:
    """抓取櫃買中心 OpenAPI 每日上櫃融資融券餘額與增減（單位已為張）"""
    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            resp = client.get(TPEX_MARGIN_URL)
            resp.raise_for_status()
            records = resp.json()

    if not records:
        return 0

    target_date = _parse_tw_date(records[0].get("Date"))
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }
    updated = 0

    for row in records:
        stock_id = str(row.get("SecuritiesCompanyCode") or "").strip()
        if not stock_id or stock_id not in existing_stocks:
            continue

        m_prev = _to_int(row.get("MarginPurchaseBalancePreviousDay"))
        m_curr = _to_int(row.get("MarginPurchaseBalance"))
        s_prev = _to_int(row.get("ShortSaleBalancePreviousDay"))
        s_curr = _to_int(row.get("ShortSaleBalance"))

        rec = existing_inst.get(stock_id)
        if rec:
            rec.margin_balance = m_curr
            rec.margin_change = m_curr - m_prev
            rec.short_balance = s_curr
            rec.short_change = s_curr - s_prev
        else:
            db.add(
                DailyInstitutional(
                    stock_id=stock_id,
                    trade_date=target_date,
                    margin_balance=m_curr,
                    margin_change=m_curr - m_prev,
                    short_balance=s_curr,
                    short_change=s_curr - s_prev,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TPEx margin trading rows for %s", updated, target_date)
    return updated
