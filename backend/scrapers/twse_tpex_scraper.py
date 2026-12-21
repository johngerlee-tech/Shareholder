from __future__ import annotations

import logging
from datetime import date, datetime
import httpx
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import DailyInstitutional, DailyPrice, Stock

logger = logging.getLogger(__name__)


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


def sync_twse_daily_prices(db: Session, trade_date: date | None = None, payload_override: list[dict] | None = None) -> int:
    """
    抓取證交所 OpenAPI `STOCK_DAY_ALL` 每日收盤行情並標準化寫入 `daily_prices`。
    單位轉換：成交股數 -> 張數（/1000），成交金額 -> 萬元（/10000）。
    """
    settings = get_settings()
    target_date = trade_date or date.today()

    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(settings.twse_stock_day_all_url)
            resp.raise_for_status()
            records = resp.json()

    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    updated = 0

    for row in records:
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

        if stock_id not in existing_stocks:
            db.add(Stock(stock_id=stock_id, name=name, market="TWSE", industry="上市"))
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
        updated += 1

    db.commit()
    logger.info("Synced %d TWSE daily prices for %s", updated, target_date)
    return updated


def sync_twse_institutional(db: Session, trade_date: date | None = None, payload_override: dict | None = None) -> int:
    """抓取證交所三大法人買賣超 T86（換算成張數寫入 `daily_institutional`）"""
    settings = get_settings()
    target_date = trade_date or date.today()

    if payload_override is not None:
        data = payload_override
    else:
        url = f"{settings.twse_t86_url}&date={target_date.strftime('%Y%m%d')}"
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            data = resp.json()

    rows = data.get("data") or []
    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    updated = 0

    for row in rows:
        if len(row) < 19:
            continue
        stock_id = str(row[0]).strip()
        if stock_id not in existing_stocks:
            continue

        foreign_net = _to_int(row[4]) // 1000
        trust_net = _to_int(row[10]) // 1000
        dealer_net = _to_int(row[11]) // 1000
        total_net = _to_int(row[18]) // 1000

        existing = (
            db.query(DailyInstitutional).filter_by(stock_id=stock_id, trade_date=target_date).first()
        )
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
    """抓取櫃買中心 OpenAPI 每日上櫃收盤行情"""
    settings = get_settings()
    target_date = trade_date or date.today()

    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(settings.tpex_daily_quotes_url)
            resp.raise_for_status()
            records = resp.json()

    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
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
        updated += 1

    db.commit()
    logger.info("Synced %d TPEx daily prices for %s", updated, target_date)
    return updated
