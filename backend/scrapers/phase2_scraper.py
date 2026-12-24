from __future__ import annotations

import logging
import re
from datetime import date
import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from models.entities import DailyInstitutional, DailyPrice, MarketOverview, Stock
from scrapers.twse_tpex_scraper import HTTP_HEADERS, _parse_tw_date, _shares_to_lots, _to_float, _to_int

logger = logging.getLogger(__name__)

TWSE_MI_MARGN_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&selectType=ALL"
TWSE_TWTB4U_URL = "https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?response=json"
TWSE_TWT93U_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?response=json"
TWSE_MI_QFIIS_URL = "https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS?response=json&selectType=ALLBUT0999"
TPEX_QFII_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_qfii"
TPEX_SBL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_margin_sbl"
TWSE_NOTICE_URL = "https://openapi.twse.com.tw/v1/announcement/notice"
TWSE_PUNISH_URL = "https://openapi.twse.com.tw/v1/announcement/punish"
TPEX_WARNING_URL = "https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_information"
TPEX_DISPOSAL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information"


def _normalize_disposition_period(raw: str | None) -> str:
    """統一處置期間格式（例：'1151221~1151228' -> '115/12/21～115/12/28'）"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{3})(\d{2})(\d{2})\s*[~～\-]\s*(\d{3})(\d{2})(\d{2})$", s)
    if m:
        return f"{m.group(1)}/{m.group(2)}/{m.group(3)}～{m.group(4)}/{m.group(5)}/{m.group(6)}"
    return s.replace("~", "～")


def sync_twse_margin_trading(db: Session, payload_override: dict | None = None) -> int:
    """抓取證交所 MI_MARGN（個股融資融券餘額與增減 ＋ 更新大盤融資金額億元與融券張數）"""
    if payload_override is not None:
        data = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            r = client.get(TWSE_MI_MARGN_URL)
            r.raise_for_status()
            data = r.json()

    if data.get("stat") != "OK":
        return 0

    target_date = _parse_tw_date(data.get("date"))
    tables = data.get("tables") or []

    # 1. 更新大盤信用交易統計（tables[0]）
    if tables:
        ov = db.query(MarketOverview).filter_by(trade_date=target_date).first()
        if ov:
            for row in tables[0].get("data") or []:
                if len(row) < 6:
                    continue
                label = str(row[0])
                if "融資金額" in label:
                    prev_b = round(_to_float(row[4]) / 1e5, 2)  # 仟元 -> 億元
                    curr_b = round(_to_float(row[5]) / 1e5, 2)
                    ov.margin_balance_billion = curr_b
                    ov.margin_change_billion = round(curr_b - prev_b, 2)
                elif "融券" in label:
                    prev_l = _to_int(row[4])
                    curr_l = _to_int(row[5])
                    ov.short_balance_lots = curr_l
                    ov.short_change_lots = curr_l - prev_l

    # 2. 更新個股融資融券（tables[1]）
    stock_rows = tables[1].get("data") or [] if len(tables) >= 2 else []
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }

    updated = 0
    for row in stock_rows:
        if len(row) < 13:
            continue
        sid = str(row[0]).strip()
        if sid not in existing_stocks:
            continue
        m_prev = _to_int(row[5])
        m_curr = _to_int(row[6])
        s_prev = _to_int(row[11])
        s_curr = _to_int(row[12])

        rec = existing_inst.get(sid)
        if rec:
            rec.margin_balance = m_curr
            rec.margin_change = m_curr - m_prev
            rec.short_balance = s_curr
            rec.short_change = s_curr - s_prev
        else:
            db.add(
                DailyInstitutional(
                    stock_id=sid,
                    trade_date=target_date,
                    margin_balance=m_curr,
                    margin_change=m_curr - m_prev,
                    short_balance=s_curr,
                    short_change=s_curr - s_prev,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE margin trading rows for %s", updated, target_date)
    return updated


def sync_twse_day_trading(db: Session, trade_date: date | None = None, payload_override: dict | None = None) -> int:
    """抓取證交所 TWTB4U 現股當沖張數、當沖比率與當沖損益（萬元）"""
    target_date = trade_date or db.query(func.max(DailyPrice.trade_date)).scalar()
    if payload_override is not None:
        data = payload_override
        target_date = _parse_tw_date(data.get("date"), fallback=target_date)
    else:
        url = TWSE_TWTB4U_URL
        if target_date:
            url = f"{url}&date={target_date.strftime('%Y%m%d')}"
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            r = client.get(url)
            r.raise_for_status()
            data = r.json()
        target_date = _parse_tw_date(data.get("date"), fallback=target_date)

    if data.get("stat") != "OK" or not target_date:
        return 0

    tables = data.get("tables") or []
    quote_rows = tables[1].get("data") or [] if len(tables) >= 2 else []
    price_map = {
        p.stock_id: p
        for p in db.query(DailyPrice).filter(DailyPrice.trade_date == target_date).all()
    }

    updated = 0
    for row in quote_rows:
        if len(row) < 6:
            continue
        sid = str(row[0]).strip()
        p = price_map.get(sid)
        if not p:
            continue
        dt_lots = _to_int(row[3]) // 1000
        buy_amt = _to_float(row[4])
        sell_amt = _to_float(row[5])
        pnl_10k = round((sell_amt - buy_amt) / 10000.0, 2)
        ratio = round((dt_lots / max(1, p.volume)) * 100.0, 1) if p.volume > 0 else 0.0

        p.day_trade_volume = dt_lots
        p.day_trade_ratio = min(100.0, ratio)
        p.day_trade_pnl_10k = pnl_10k
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE day-trading rows for %s", updated, target_date)
    return updated


def sync_twse_sbl(db: Session, payload_override: dict | None = None) -> int:
    """抓取證交所 TWT93U 借券賣出餘額與當日變動（單位換算：股 -> 張）"""
    if payload_override is not None:
        data = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            r = client.get(TWSE_TWT93U_URL)
            r.raise_for_status()
            data = r.json()

    if data.get("stat") != "OK":
        return 0

    target_date = _parse_tw_date(data.get("date"))
    rows = data.get("data") or []
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }

    updated = 0
    for row in rows:
        if len(row) < 13:
            continue
        sid = str(row[0]).strip()
        if sid not in existing_stocks:
            continue
        prev_sbl = _to_int(row[8]) // 1000
        curr_sbl = _to_int(row[12]) // 1000
        chg_sbl = curr_sbl - prev_sbl

        rec = existing_inst.get(sid)
        if rec:
            rec.sbl_balance = curr_sbl
            rec.sbl_change = chg_sbl
        else:
            db.add(
                DailyInstitutional(
                    stock_id=sid,
                    trade_date=target_date,
                    sbl_balance=curr_sbl,
                    sbl_change=chg_sbl,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE SBL rows for %s", updated, target_date)
    return updated


def sync_twse_foreign_holdings(db: Session, payload_override: dict | None = None) -> int:
    """抓取證交所 MI_QFIIS 外資持股比率與發行股本（供外資持股比、外本比、投本比精準計算）"""
    if payload_override is not None:
        data = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            r = client.get(TWSE_MI_QFIIS_URL)
            r.raise_for_status()
            data = r.json()

    if data.get("stat") != "OK":
        return 0

    target_date = _parse_tw_date(data.get("date"))
    rows = data.get("data") or []
    stock_map = {s.stock_id: s for s in db.query(Stock).all()}
    inst_map = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }

    updated = 0
    for row in rows:
        if len(row) < 8:
            continue
        sid = str(row[0]).strip()
        s = stock_map.get(sid)
        if not s:
            continue
        issued_shares_raw = _to_int(row[3])  # 單位：股
        foreign_pct = round(_to_float(row[7]), 2)
        if issued_shares_raw > 0:
            s.issued_shares = issued_shares_raw // 1000  # 轉成張數
            s.capital_billion = round((issued_shares_raw * 10.0) / 1e8, 2)  # 面額10元換算股本(億)
        s.foreign_holding_pct = foreign_pct

        rec = inst_map.get(sid)
        if rec:
            rec.foreign_holding_pct = foreign_pct
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE QFIIS foreign holding rows for %s", updated, target_date)
    return updated


def sync_tpex_foreign_holdings(db: Session, payload_override: list[dict] | None = None) -> int:
    """抓取櫃買中心 OpenAPI `tpex_3insti_qfii` 上櫃外資持股比率與發行股本（修正上櫃籌碼分布外資 0% 缺口）"""
    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            r = client.get(TPEX_QFII_URL)
            r.raise_for_status()
            records = r.json()

    if not isinstance(records, list) or not records:
        return 0

    target_date = _parse_tw_date(records[0].get("Date"))
    stock_map = {s.stock_id: s for s in db.query(Stock).all()}
    inst_map = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }

    updated = 0
    for row in records:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        s = stock_map.get(sid)
        if not s:
            continue
        issued_raw = _to_int(row.get("NumberOfSharesIssued"))
        pct_raw = str(row.get("PercentageOfSharesOC/FMIHeld") or row.get("PercentageOfSharesOC/FIHeld") or "0").replace("%", "")
        foreign_pct = round(_to_float(pct_raw), 2)
        if issued_raw > 0:
            s.issued_shares = issued_raw // 1000
            s.capital_billion = round((issued_raw * 10.0) / 1e8, 2)
        s.foreign_holding_pct = foreign_pct

        rec = inst_map.get(sid)
        if rec:
            rec.foreign_holding_pct = foreign_pct
        updated += 1

    db.commit()
    logger.info("Synced %d TPEx QFII foreign holding rows for %s", updated, target_date)
    return updated


def sync_tpex_sbl(db: Session, payload_override: list[dict] | None = None) -> int:
    """抓取櫃買中心 OpenAPI `tpex_margin_sbl` 上櫃借券賣出餘額與日變動（股 -> 張）"""
    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            r = client.get(TPEX_SBL_URL)
            r.raise_for_status()
            records = r.json()

    if not isinstance(records, list) or not records:
        return 0

    target_date = _parse_tw_date(records[0].get("Date"))
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_inst = {
        r.stock_id: r
        for r in db.query(DailyInstitutional).filter(DailyInstitutional.trade_date == target_date).all()
    }

    updated = 0
    for row in records:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        if sid not in existing_stocks:
            continue
        prev_sbl = _shares_to_lots(_to_int(row.get("SecuritiesBorrowingBalancePreviousDay")))
        curr_sbl = _shares_to_lots(_to_int(row.get("SecuritiesBorrowingBalanceOfTheMarketDay")))
        chg_sbl = curr_sbl - prev_sbl

        rec = existing_inst.get(sid)
        if rec:
            rec.sbl_balance = curr_sbl
            rec.sbl_change = chg_sbl
        else:
            db.add(
                DailyInstitutional(
                    stock_id=sid,
                    trade_date=target_date,
                    sbl_balance=curr_sbl,
                    sbl_change=chg_sbl,
                )
            )
        updated += 1

    db.commit()
    logger.info("Synced %d TPEx SBL rows for %s", updated, target_date)
    return updated


def sync_warnings_and_dispositions(
    db: Session,
    twse_notice_override: list[dict] | None = None,
    twse_punish_override: list[dict] | None = None,
    tpex_warning_override: list[dict] | None = None,
    tpex_disposal_override: list[dict] | None = None,
) -> dict[str, int]:
    """同步上市與上櫃最新「注意股」與「處置股（含處置期間）」"""
    with httpx.Client(timeout=20.0, headers=HTTP_HEADERS) as client:
        def _fetch(url: str, override):
            if override is not None:
                return override
            try:
                r = client.get(url)
                return r.json() if r.status_code == 200 else []
            except Exception:
                return []

        twse_notice = _fetch(TWSE_NOTICE_URL, twse_notice_override)
        twse_punish = _fetch(TWSE_PUNISH_URL, twse_punish_override)
        tpex_warn = _fetch(TPEX_WARNING_URL, tpex_warning_override)
        tpex_disp = _fetch(TPEX_DISPOSAL_URL, tpex_disposal_override)

    attention_ids: set[str] = set()
    disposition_map: dict[str, str] = {}

    for row in twse_notice or []:
        sid = str(row.get("Code") or "").strip()
        if sid:
            attention_ids.add(sid)
    for row in tpex_warn or []:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        if sid:
            attention_ids.add(sid)
    for row in twse_punish or []:
        sid = str(row.get("Code") or "").strip()
        if sid:
            disposition_map[sid] = _normalize_disposition_period(row.get("DispositionPeriod"))
    for row in tpex_disp or []:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        if sid:
            disposition_map[sid] = _normalize_disposition_period(row.get("DispositionPeriod"))

    # 若抓到任何最新公告才重置標記，避免網路失敗清空既有狀態
    if attention_ids or disposition_map:
        for s in db.query(Stock).all():
            s.is_attention = s.stock_id in attention_ids
            s.is_disposition = s.stock_id in disposition_map
            s.disposition_period = disposition_map.get(s.stock_id, "")
        db.commit()

    return {"attention_count": len(attention_ids), "disposition_count": len(disposition_map)}
