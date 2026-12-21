from __future__ import annotations

import csv
import io
import logging
from datetime import date, datetime
import httpx
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import Stock, WeeklyTDCCChip

logger = logging.getLogger(__name__)

# TDCC 1~15 級距對照（張數＝千股）
TDCC_LEVEL_LABELS: dict[int, str] = {
    1: "1-999股",
    2: "1-5張",
    3: "5-10張",
    4: "10-15張",
    5: "15-20張",
    6: "20-30張",
    7: "30-40張",
    8: "40-50張",
    9: "50-100張",
    10: "100-200張",
    11: "200-400張",
    12: "400-600張",
    13: "600-800張",
    14: "800-1,000張",
    15: "1,000張以上",
}

# 各級距下界（張數）用於動態門檻切分
TDCC_LEVEL_MIN_LOTS: dict[int, float] = {
    1: 0.0,
    2: 1.0,
    3: 5.0,
    4: 10.0,
    5: 15.0,
    6: 20.0,
    7: 30.0,
    8: 40.0,
    9: 50.0,
    10: 100.0,
    11: 200.0,
    12: 400.0,
    13: 600.0,
    14: 800.0,
    15: 1000.0,
}


def parse_tdcc_csv(csv_text: str) -> list[dict]:
    """
    解析集保結算所 Open Data CSV（id=1-5）：
    欄位範例：資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%
    只保留 1~15 級距（排除 16 差異數與 17 合計列）。
    """
    rows: list[dict] = []
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    for raw in reader:
        date_str = (raw.get("資料日期") or raw.get("Date") or "").strip()
        stock_id = (raw.get("證券代號") or raw.get("SecurityCode") or "").strip()
        level_str = (raw.get("持股分級") or raw.get("Level") or "").strip()

        if not date_str or not stock_id or not level_str.isdigit():
            continue
        level = int(level_str)
        if level < 1 or level > 15:
            continue

        try:
            parsed_date = datetime.strptime(date_str, "%Y%m%d").date()
        except ValueError:
            try:
                parsed_date = date.fromisoformat(date_str)
            except ValueError:
                continue

        holders_str = (raw.get("人數") or "0").replace(",", "").strip()
        shares_str = (raw.get("股數") or "0").replace(",", "").strip()
        ratio_str = (raw.get("占集保庫存數比例%") or raw.get("佔集保庫存數比例%") or "0").replace(",", "").strip()

        rows.append(
            {
                "data_date": parsed_date,
                "stock_id": stock_id,
                "level": level,
                "holders": int(float(holders_str or 0)),
                "shares": int(float(shares_str or 0)),
                "ratio_pct": float(ratio_str or 0.0),
            }
        )
    return rows


def sync_tdcc_weekly_data(db: Session, csv_override: str | None = None) -> int:
    """抓取並寫入最新一週 TDCC 集保股權分散表，回傳寫入／更新筆數"""
    settings = get_settings()
    if csv_override is not None:
        csv_text = csv_override
    else:
        with httpx.Client(timeout=60.0, follow_redirects=True) as client:
            resp = client.get(settings.tdcc_opendata_url)
            resp.raise_for_status()
            csv_text = resp.text

    parsed = parse_tdcc_csv(csv_text)
    if not parsed:
        return 0

    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    count = 0
    for item in parsed:
        sid = item["stock_id"]
        if sid not in existing_stocks:
            db.add(Stock(stock_id=sid, name=sid, market="TWSE", industry="待分類"))
            db.flush()
            existing_stocks.add(sid)

        existing_row = (
            db.query(WeeklyTDCCChip)
            .filter_by(stock_id=sid, data_date=item["data_date"], level=item["level"])
            .first()
        )
        if existing_row:
            existing_row.holders = item["holders"]
            existing_row.shares = item["shares"]
            existing_row.ratio_pct = item["ratio_pct"]
        else:
            db.add(WeeklyTDCCChip(**item))
        count += 1

    db.commit()
    logger.info("Synced %d TDCC weekly rows", count)
    return count
