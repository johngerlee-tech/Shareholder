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
    """抓取並批次寫入最新一週 TDCC 集保股權分散表（單次查詢＋批次寫入，3 萬筆 < 2 秒完成）"""
    settings = get_settings()
    if csv_override is not None:
        csv_text = csv_override
    else:
        urls = [
            settings.tdcc_opendata_url,
            "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5",
            "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5",
        ]
        # 去重保持順序
        dedup_urls = list(dict.fromkeys(urls))
        csv_text = ""
        last_exc: Exception | None = None
        headers = {"User-Agent": "Mozilla/5.0 (compatible; ChipChaserApp/2.0)"}
        with httpx.Client(timeout=45.0, follow_redirects=True, headers=headers) as client:
            for u in dedup_urls:
                try:
                    resp = client.get(u)
                    if resp.status_code == 200 and len(resp.text) > 1000:
                        csv_text = resp.text
                        break
                except Exception as exc:
                    last_exc = exc
                    logger.warning("TDCC fetch failed from %s: %s", u, exc)
        if not csv_text:
            if last_exc:
                raise last_exc
            return 0

    parsed = parse_tdcc_csv(csv_text)
    if not parsed:
        return 0

    existing_stocks = {s[0] for s in db.query(Stock.stock_id).all()}
    # 正式庫（已有完整上市櫃清單）只保留已知上市櫃/興櫃股票，避免寫入上萬筆權證／公司債
    filter_to_known = len(existing_stocks) >= 100

    # 依 data_date 批次載入既有資料，避免 40,000 次逐筆 SELECT 造成雲端逾時
    target_dates = {item["data_date"] for item in parsed}
    existing_map: dict[tuple[str, date, int], WeeklyTDCCChip] = {
        (r.stock_id, r.data_date, r.level): r
        for r in db.query(WeeklyTDCCChip)
        .filter(WeeklyTDCCChip.data_date.in_(target_dates))
        .all()
    }

    to_insert: list[WeeklyTDCCChip] = []
    seen_new_keys: set[tuple[str, date, int]] = set()
    count = 0
    for item in parsed:
        sid = item["stock_id"]
        if sid not in existing_stocks:
            if filter_to_known:
                continue
            db.add(Stock(stock_id=sid, name=sid, market="TWSE", industry="待分類"))
            db.flush()
            existing_stocks.add(sid)

        key = (sid, item["data_date"], item["level"])
        existing_row = existing_map.get(key)
        if existing_row:
            existing_row.holders = item["holders"]
            existing_row.shares = item["shares"]
            existing_row.ratio_pct = item["ratio_pct"]
        elif key not in seen_new_keys:
            to_insert.append(WeeklyTDCCChip(**item))
            seen_new_keys.add(key)
        count += 1

    if to_insert:
        chunk_size = 2000
        for idx in range(0, len(to_insert), chunk_size):
            db.bulk_save_objects(to_insert[idx : idx + chunk_size])

    db.commit()
    logger.info("Synced %d TDCC weekly rows (inserted=%d)", count, len(to_insert))
    return count
