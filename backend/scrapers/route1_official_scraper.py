from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
# pyrefly: ignore[missing-import]
import httpx
# pyrefly: ignore[missing-import]
from sqlalchemy.orm import Session

from models.entities import (
    DailyPrice,
    Fundamental,
    MarketOverview,
    Stock,
    StockFundamentalHistory,
    SystemConfig,
)
from scrapers.twse_tpex_scraper import HTTP_HEADERS, _parse_tw_date, _to_float, _to_int

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))

# 期交所官方 OpenAPI（台指期三大法人未平倉＋全市場期貨未平倉）
TAIFEX_FUT_3INSTI_URL = "https://openapi.taifex.com.tw/v1/MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate"
TAIFEX_FUT_DAILY_URL = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"

# 櫃買中心官方 OpenAPI（興櫃每日最新行情）
TPEX_EMERGING_QUOTES_URL = "https://www.tpex.org.tw/openapi/v1/tpex_esb_latest_statistics"

# 證交所 & 櫃買中心官方 OpenAPI（全市場月營收、損益三率、資產負債 ROE/ROA、EPS、本益比、董監持股）
TWSE_REV_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
TPEX_REV_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"
TWSE_INCOME_CI_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci"
TPEX_INCOME_CI_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci"
TWSE_BS_CI_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ci"
TWSE_BS_EXTRA_URLS = (
    "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_fh",
    "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_basi",
    "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_bd",
    "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ins",
)
TPEX_BS_CI_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap07_O_ci"
TWSE_EPS_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap14_L"
TPEX_EPS_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O"
TWSE_BWIBBU_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
TPEX_PE_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"
TWSE_INSIDER_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap11_L"
TPEX_INSIDER_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O"

# 證交所 & 櫃買中心官方除權息結果與預告表（100% 官方免費可商用）
TWSE_TWT49U_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={start}&endDate={end}&response=json"
TWSE_TWT48U_URL = "https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL"
TPEX_EXDAILY_URL = "https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate={start}&endDate={end}&response=json"
TPEX_EXRIGHT_PREPOST_URL = "https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost"


def _fetch_json_safe(client: httpx.Client, url: str) -> list[dict]:
    try:
        r = client.get(url)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list):
                return data
    except Exception as exc:
        logger.warning("Official OpenAPI fetch failed (%s): %s", url, exc)
    return []


def sync_taifex_futures_chips(
    db: Session,
    inst_override: list[dict] | None = None,
    daily_override: list[dict] | None = None,
) -> dict:
    """
    抓取台灣期貨交易所官方 OpenAPI：
    1) 台指期（TX）外資及陸資未平倉淨口數與日變動
    2) 散戶小台（MTX）多空比 (%) = (散戶小台未平倉淨口數 / 小台全市場總未平倉口數) × 100%
       其中 散戶小台未平倉淨口數 = -(三大法人小台未平倉淨口數合計)
    """
    with httpx.Client(timeout=25.0, headers=HTTP_HEADERS) as client:
        inst_rows = inst_override if inst_override is not None else _fetch_json_safe(client, TAIFEX_FUT_3INSTI_URL)
        daily_rows = daily_override if daily_override is not None else _fetch_json_safe(client, TAIFEX_FUT_DAILY_URL)

    if not inst_rows:
        return {"updated": 0, "reason": "no_taifex_3insti"}

    tx_foreign_oi_net = 0
    tx_foreign_vol_net = 0
    found_tx_foreign = False
    mtx_inst_oi_net = 0
    found_mtx_inst = False
    taifex_date: date | None = None

    for row in inst_rows:
        contract = str(row.get("ContractCode") or "").strip()
        item = str(row.get("Item") or "").strip()
        d_raw = row.get("Date")
        if d_raw and taifex_date is None:
            taifex_date = _parse_tw_date(str(d_raw))

        if contract in ("臺股期貨", "台股期貨", "TX") and "外資" in item:
            tx_foreign_oi_net = _to_int(row.get("OpenInterest(Net)"))
            tx_foreign_vol_net = _to_int(row.get("TradingVolume(Net)"))
            found_tx_foreign = True
        elif contract in ("小型臺指期貨", "小型台指期貨", "MTX"):
            mtx_inst_oi_net += _to_int(row.get("OpenInterest(Net)"))
            found_mtx_inst = True

    if not found_tx_foreign:
        return {"updated": 0, "reason": "tx_foreign_not_found"}

    # 計算小台（MTX）一般交易時段單式契約全市場總未平倉口數
    mtx_total_oi = 0
    for row in daily_rows:
        if str(row.get("Contract") or "").strip() != "MTX":
            continue
        session = str(row.get("TradingSession") or "").strip()
        if session and session != "一般":
            continue
        month_code = str(row.get("ContractMonth(Week)") or "").strip()
        if "/" in month_code:
            continue
        mtx_total_oi += max(0, _to_int(row.get("OpenInterest")))

    mtx_retail_net = -mtx_inst_oi_net if found_mtx_inst else 0
    mtx_retail_ratio_pct = (
        round((mtx_retail_net / mtx_total_oi) * 100.0, 2)
        if mtx_total_oi > 0 and found_mtx_inst
        else 0.0
    )

    target_date = taifex_date or datetime.now(TAIPEI_TZ).date()

    # 寫入對應日期與最新一筆 MarketOverview（讓大盤總覽即時呈現最新期交所數據）
    target_ov = db.query(MarketOverview).filter_by(trade_date=target_date).first()
    latest_ov = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()

    prev_ov = (
        db.query(MarketOverview)
        .filter(MarketOverview.trade_date < target_date)
        .order_by(MarketOverview.trade_date.desc())
        .first()
    )
    oi_change = (
        tx_foreign_oi_net - prev_ov.tx_foreign_oi_net
        if (prev_ov and prev_ov.tx_foreign_oi_net != 0)
        else tx_foreign_vol_net
    )

    updated = 0
    for ov in {x for x in (target_ov, latest_ov) if x is not None}:
        ov.tx_foreign_oi_net = tx_foreign_oi_net
        ov.tx_foreign_oi_change = oi_change
        ov.mtx_retail_ratio_pct = mtx_retail_ratio_pct
        updated += 1

    if updated:
        db.commit()

    logger.info(
        "Synced TAIFEX futures (%s): TX foreign OI=%d (chg=%+d), MTX retail net=%d / total OI=%d -> %.2f%%",
        target_date, tx_foreign_oi_net, oi_change, mtx_retail_net, mtx_total_oi, mtx_retail_ratio_pct,
    )
    return {
        "trade_date": str(target_date),
        "tx_foreign_oi_net": tx_foreign_oi_net,
        "tx_foreign_oi_change": oi_change,
        "mtx_retail_net": mtx_retail_net,
        "mtx_total_oi": mtx_total_oi,
        "mtx_retail_ratio_pct": mtx_retail_ratio_pct,
        "updated": updated,
    }


def sync_tpex_emerging_prices(
    db: Session,
    payload_override: list[dict] | None = None,
) -> int:
    """
    抓取櫃買中心官方 OpenAPI「興櫃股票最新行情統計」（~375 檔興櫃股票）：
    同步寫入 stocks (market='EMERGING') 與 daily_prices，讓「興櫃」市場排行與個股查詢完整呈現真實數據！
    """
    if payload_override is not None:
        records = payload_override
    else:
        with httpx.Client(timeout=30.0, headers=HTTP_HEADERS) as client:
            records = _fetch_json_safe(client, TPEX_EMERGING_QUOTES_URL)

    if not records:
        return 0

    target_date = _parse_tw_date(records[0].get("Date"))
    existing_stocks = {s.stock_id: s for s in db.query(Stock).all()}
    existing_prices = {
        p.stock_id: p
        for p in db.query(DailyPrice).filter(DailyPrice.trade_date == target_date).all()
    }

    updated = 0
    to_insert_prices: list[DailyPrice] = []

    for row in records:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        name = str(row.get("CompanyName") or sid).strip()
        if not sid or len(sid) > 6:
            continue

        latest_p = _to_float(row.get("LatestPrice"))
        avg_p = _to_float(row.get("Average"))
        prev_avg = _to_float(row.get("PreviousAveragePrice"))
        close_p = latest_p if latest_p > 0 else (avg_p if avg_p > 0 else prev_avg)
        if close_p <= 0:
            continue

        high_p = _to_float(row.get("Highest"), close_p)
        low_p = _to_float(row.get("Lowest"), close_p)
        if high_p <= 0:
            high_p = close_p
        if low_p <= 0:
            low_p = close_p
        open_p = avg_p if avg_p > 0 else close_p

        change = round(close_p - prev_avg, 2) if prev_avg > 0 else 0.0
        change_pct = round((change / prev_avg) * 100.0, 2) if prev_avg > 0 else 0.0
        vol_shares = _to_int(row.get("TransactionVolume"))
        vol_lots = vol_shares // 1000
        turnover_10k = round((vol_shares * (avg_p if avg_p > 0 else close_p)) / 10000.0, 2)

        st = existing_stocks.get(sid)
        if not st:
            st = Stock(stock_id=sid, name=name, market="EMERGING", industry="興櫃")
            db.add(st)
            db.flush()
            existing_stocks[sid] = st
        elif st.market != "EMERGING" and st.industry in ("待分類", "興櫃"):
            st.market = "EMERGING"

        ep = existing_prices.get(sid)
        if ep:
            ep.open = open_p
            ep.high = high_p
            ep.low = low_p
            ep.close = close_p
            ep.change = change
            ep.change_pct = change_pct
            ep.volume = vol_lots
            ep.turnover = turnover_10k
        else:
            p_obj = DailyPrice(
                stock_id=sid,
                trade_date=target_date,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                change=change,
                change_pct=change_pct,
                volume=vol_lots,
                turnover=turnover_10k,
            )
            to_insert_prices.append(p_obj)
            existing_prices[sid] = p_obj
        updated += 1

    if to_insert_prices:
        db.bulk_save_objects(to_insert_prices)

    db.commit()
    logger.info("Synced %d TPEx Emerging (興櫃) daily prices for %s", updated, target_date)
    return updated


def _pick_first_float(row: dict, keys: tuple[str, ...]) -> float | None:
    for k in keys:
        if k in row and str(row[k] or "").strip() not in ("", "-", "--", "N/A"):
            return _to_float(row[k])
    return None


def aggregate_board_insider_holdings(rows: list[dict]) -> dict[str, tuple[int, int]]:
    """
    依公開資訊觀測站「全體董監事持股」口徑彙總（與 TEJ／富邦 DJ／Yahoo 股市一致）：
    1. 僅計入「董事長／董事／監察人」本人（排除法人代表人重複列報、經理人與大股東重複身分）。
    2. 同一公司同一法人董事若佔多席董事（例如樺漢科技於 6416 佔 2 席董事＋1 筆大股東），
       依 (公司代號, 姓名) 去重取單一持股數，杜絕 2 倍／3 倍灌水。
    3. 同時相容 TWSE 欄位名「選任時持股 」（尾端空白）與 TPEx「選任時持股」。
    回傳：{stock_id: (cur_shares, init_shares)}
    """
    by_stock_cur: dict[str, dict[str, int]] = defaultdict(dict)
    by_stock_init: dict[str, dict[str, int]] = defaultdict(dict)

    for row in rows or []:
        sid = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
        if not sid:
            continue
        title = str(row.get("職稱") or "").strip()
        # 全體董監持股口徑：含董事長、董事、獨立董事、監察人本人；排除法人代表人、經理人、大股東重複列
        if not any(k in title for k in ("董事長", "董事", "監察人")) or "代表人" in title:
            continue
        name = str(row.get("姓名") or "").strip()
        if not name:
            continue
        cur_s = max(0, _to_int(row.get("目前持股")))
        raw_init = row.get("選任時持股 ") if "選任時持股 " in row else row.get("選任時持股")
        init_s = max(0, _to_int(raw_init))
        prev_cur = by_stock_cur[sid].get(name, 0)
        if cur_s > prev_cur or name not in by_stock_cur[sid]:
            by_stock_cur[sid][name] = max(prev_cur, cur_s)
        prev_init = by_stock_init[sid].get(name, 0)
        if init_s > prev_init or name not in by_stock_init[sid]:
            by_stock_init[sid][name] = max(prev_init, init_s)

    return {
        sid: (sum(cur_map.values()), sum(by_stock_init[sid].values()))
        for sid, cur_map in by_stock_cur.items()
    }


def _mark_insider_dedup_synced(db: Session) -> None:
    from models.entities import SystemConfig

    cfg = db.query(SystemConfig).filter_by(key="insider_dedup_v2").first()
    val = '{"version":2,"rule":"board_dedup_by_name"}'
    if cfg:
        cfg.value_json = val
    else:
        db.add(SystemConfig(key="insider_dedup_v2", value_json=val, updated_by="system"))


def sync_official_fundamentals(
    db: Session,
    twse_rev_override: list[dict] | None = None,
    tpex_rev_override: list[dict] | None = None,
    twse_inc_override: list[dict] | None = None,
    tpex_inc_override: list[dict] | None = None,
    twse_bs_override: list[dict] | None = None,
    tpex_bs_override: list[dict] | None = None,
    twse_eps_override: list[dict] | None = None,
    tpex_eps_override: list[dict] | None = None,
    twse_pe_override: list[dict] | None = None,
    tpex_pe_override: list[dict] | None = None,
    twse_ins_override: list[dict] | None = None,
    tpex_ins_override: list[dict] | None = None,
) -> dict[str, int]:
    """
    全市場官方免費基本面一次同步（上市 + 上櫃 ~1,900 檔）：
    - 月營收 & YoY + 真實產業別（t187ap05_L / mopsfin_t187ap05_O）
    - 毛利率 / 營益率 / 淨利率 / EPS（t187ap06_L_ci / mopsfin_t187ap06_O_ci + t187ap14_L / mopsfin_t187ap14_O）
    - ROE / ROA & 股本（t187ap07_L_ci / mopsfin_t187ap07_O_ci）
    - 本益比 PE（BWIBBU_ALL / tpex_mainboard_peratio_analysis）
    - 董監事及內部人持股比例與變動（t187ap11_L / mopsfin_t187ap11_O）
    """
    with httpx.Client(timeout=35.0, headers=HTTP_HEADERS) as client:
        twse_rev = twse_rev_override if twse_rev_override is not None else _fetch_json_safe(client, TWSE_REV_URL)
        tpex_rev = tpex_rev_override if tpex_rev_override is not None else _fetch_json_safe(client, TPEX_REV_URL)
        twse_inc = twse_inc_override if twse_inc_override is not None else _fetch_json_safe(client, TWSE_INCOME_CI_URL)
        tpex_inc = tpex_inc_override if tpex_inc_override is not None else _fetch_json_safe(client, TPEX_INCOME_CI_URL)
        twse_bs = twse_bs_override if twse_bs_override is not None else _fetch_json_safe(client, TWSE_BS_CI_URL)
        if twse_bs_override is None:
            for extra_u in TWSE_BS_EXTRA_URLS:
                twse_bs = twse_bs + _fetch_json_safe(client, extra_u)
        tpex_bs = tpex_bs_override if tpex_bs_override is not None else _fetch_json_safe(client, TPEX_BS_CI_URL)
        twse_eps = twse_eps_override if twse_eps_override is not None else _fetch_json_safe(client, TWSE_EPS_URL)
        tpex_eps = tpex_eps_override if tpex_eps_override is not None else _fetch_json_safe(client, TPEX_EPS_URL)
        twse_pe = twse_pe_override if twse_pe_override is not None else _fetch_json_safe(client, TWSE_BWIBBU_URL)
        tpex_pe = tpex_pe_override if tpex_pe_override is not None else _fetch_json_safe(client, TPEX_PE_URL)
        twse_ins = twse_ins_override if twse_ins_override is not None else _fetch_json_safe(client, TWSE_INSIDER_URL)
        tpex_ins = tpex_ins_override if tpex_ins_override is not None else _fetch_json_safe(client, TPEX_INSIDER_URL)

    stock_map = {s.stock_id: s for s in db.query(Stock).all()}
    if not stock_map:
        return {"updated": 0, "revenue": 0, "insider": 0, "financials": 0}

    # 彙整每檔個股的最新官方基本面資料
    agg: dict[str, dict] = {}
    default_period = f"{datetime.now(TAIPEI_TZ).year}Q3"

    def _get(sid: str) -> dict:
        if sid not in agg:
            agg[sid] = {
                "period": default_period,
                "monthly_revenue_million": 0.0,
                "revenue_yoy_pct": 0.0,
                "gross_margin_pct": 0.0,
                "operating_margin_pct": 0.0,
                "net_margin_pct": 0.0,
                "roe_pct": 0.0,
                "roa_pct": 0.0,
                "eps": 0.0,
                "pe_ratio": 0.0,
                "insider_holding_pct": 0.0,
                "insider_change_pct": 0.0,
                "_has_insider": False,
                "_net_income_k": 0.0,
                "_quarter": 3,
                "_capital_k": 0.0,
            }
        return agg[sid]

    # 1. 月營收 + 產業別
    rev_cnt = 0
    for row in (twse_rev or []) + (tpex_rev or []):
        sid = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
        if sid not in stock_map:
            continue
        ind = str(row.get("產業別") or "").strip()
        if ind and stock_map[sid].industry in ("上市", "上櫃", "待分類", ""):
            stock_map[sid].industry = ind
        cur_rev_k = _to_float(row.get("營業收入-當月營收"))
        yoy = _to_float(row.get("營業收入-去年同月增減(%)"))
        rec = _get(sid)
        if cur_rev_k > 0:
            rec["monthly_revenue_million"] = round(cur_rev_k / 1000.0, 2)
            rec["revenue_yoy_pct"] = round(yoy, 2)
            rev_cnt += 1

    # 2. EPS 彙總表（涵蓋一般產業＋金融／金控／保險，覆蓋率最高！）
    fin_cnt = 0
    for row in (twse_eps or []) + (tpex_eps or []):
        sid = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
        if sid not in stock_map:
            continue
        rec = _get(sid)
        yr_raw = _to_int(row.get("年度") or row.get("Year"))
        q_raw = _to_int(row.get("季別") or row.get("Season"), 3)
        if yr_raw > 0:
            ad_yr = yr_raw + 1911 if yr_raw < 1911 else yr_raw
            rec["period"] = f"{ad_yr}Q{max(1, min(4, q_raw))}"
            rec["_quarter"] = max(1, min(4, q_raw))

        eps_v = _pick_first_float(row, ("基本每股盈餘(元)", "基本每股盈餘（元）", "基本每股盈餘"))
        if eps_v is not None:
            rec["eps"] = round(eps_v, 2)

        rev_q = _to_float(row.get("營業收入"))
        op_inc = _to_float(row.get("營業利益"))
        net_inc = _to_float(row.get("稅後淨利"))
        if rev_q > 0:
            rec["operating_margin_pct"] = round((op_inc / rev_q) * 100.0, 2)
            rec["net_margin_pct"] = round((net_inc / rev_q) * 100.0, 2)
        if net_inc != 0:
            rec["_net_income_k"] = net_inc
        fin_cnt += 1

    # 3. 損益表（一般產業：補齊精準營業毛利率、營業利益率、淨利率、EPS）
    for row in (twse_inc or []) + (tpex_inc or []):
        sid = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
        if sid not in stock_map:
            continue
        rec = _get(sid)
        yr_raw = _to_int(row.get("年度") or row.get("Year"))
        q_raw = _to_int(row.get("季別") or row.get("Season"), rec["_quarter"])
        if yr_raw > 0:
            ad_yr = yr_raw + 1911 if yr_raw < 1911 else yr_raw
            rec["period"] = f"{ad_yr}Q{max(1, min(4, q_raw))}"
            rec["_quarter"] = max(1, min(4, q_raw))

        rev_q = _to_float(row.get("營業收入"))
        gross_p = _pick_first_float(row, ("營業毛利（毛損）淨額", "營業毛利（毛損）", "營業毛利(毛損)淨額", "營業毛利(毛損)"))
        op_inc = _pick_first_float(row, ("營業利益（損失）", "營業利益(損失)", "營業利益"))
        net_inc = _pick_first_float(row, ("本期淨利（淨損）", "本期淨利(淨損)", "淨利（淨損）歸屬於母公司業主"))
        eps_v = _pick_first_float(row, ("基本每股盈餘（元）", "基本每股盈餘(元)", "基本每股盈餘"))

        if rev_q > 0:
            if gross_p is not None:
                rec["gross_margin_pct"] = round((gross_p / rev_q) * 100.0, 2)
            if op_inc is not None:
                rec["operating_margin_pct"] = round((op_inc / rev_q) * 100.0, 2)
            if net_inc is not None:
                rec["net_margin_pct"] = round((net_inc / rev_q) * 100.0, 2)
        if net_inc is not None:
            rec["_net_income_k"] = net_inc
        if eps_v is not None:
            rec["eps"] = round(eps_v, 2)

    # 4. 資產負債表（計算年化 ROE / ROA 與補齊發行股本）
    for row in (twse_bs or []) + (tpex_bs or []):
        sid = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
        if sid not in stock_map:
            continue
        rec = _get(sid)
        assets_k = _pick_first_float(row, ("資產總計", "資產總額")) or 0.0
        equity_k = _pick_first_float(row, ("權益總計", "權益總額", "歸屬於母公司業主之權益合計")) or 0.0
        capital_k = _pick_first_float(row, ("股本", "普通股股本")) or 0.0
        if capital_k > 0:
            rec["_capital_k"] = capital_k
            st = stock_map[sid]
            if st.issued_shares <= 0:
                st.issued_shares = int(round(capital_k / 10.0))  # 仟元 / 10元面額 = 張數(千股)
            if st.capital_billion <= 0:
                st.capital_billion = round(capital_k / 1e5, 2)  # 仟元 -> 億元

        ann_mult = 4.0 / max(1, rec["_quarter"])
        ni_k = rec["_net_income_k"]
        if equity_k > 0 and ni_k != 0:
            rec["roe_pct"] = round(max(-200.0, min(200.0, (ni_k * ann_mult / equity_k) * 100.0)), 2)
        if assets_k > 0 and ni_k != 0:
            rec["roa_pct"] = round(max(-100.0, min(100.0, (ni_k * ann_mult / assets_k) * 100.0)), 2)

    # 5. 本益比 PE（TWSE BWIBBU_ALL + TPEx PE）
    for row in twse_pe or []:
        sid = str(row.get("Code") or "").strip()
        if sid not in stock_map:
            continue
        pe = _to_float(row.get("PEratio"))
        if pe > 0:
            _get(sid)["pe_ratio"] = round(pe, 2)
    for row in tpex_pe or []:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        if sid not in stock_map:
            continue
        pe = _to_float(row.get("PriceEarningRatio"))
        if pe > 0:
            _get(sid)["pe_ratio"] = round(pe, 2)

    # 6. 全體董監持股（去重法人多席董事與經理人重複列報，對齊公開資訊觀測站／TEJ 口徑）
    board_holdings = aggregate_board_insider_holdings((twse_ins or []) + (tpex_ins or []))

    insider_cnt = 0
    for sid, (cur_shares, init_shares) in board_holdings.items():
        if sid not in stock_map:
            continue
        st = stock_map[sid]
        rec = _get(sid)
        # 總發行股數（股）：優先使用 Stock.issued_shares(張)*1000，其次資產負債表股本(仟元)*100
        total_shares = (
            st.issued_shares * 1000
            if st.issued_shares > 0
            else int(round(rec["_capital_k"] * 100.0))
        )
        if total_shares <= 0:
            continue
        cur_pct = min(99.5, round((cur_shares / total_shares) * 100.0, 2))
        init_pct = min(99.5, round((init_shares / total_shares) * 100.0, 2)) if init_shares > 0 else cur_pct
        rec["insider_holding_pct"] = cur_pct
        rec["insider_change_pct"] = round(max(-50.0, min(50.0, cur_pct - init_pct)), 2)
        rec["_has_insider"] = True
        insider_cnt += 1

    # 批次載入既有 Fundamental 紀錄並寫入最新官方期別
    all_existing = db.query(Fundamental).all()
    existing_map: dict[tuple[str, str], Fundamental] = {
        (f.stock_id, f.period): f for f in all_existing
    }
    existing_by_sid: dict[str, list[Fundamental]] = defaultdict(list)
    for f in all_existing:
        existing_by_sid[f.stock_id].append(f)

    to_insert: list[Fundamental] = []
    updated = 0
    for sid, rec in agg.items():
        period = rec["period"]
        key = (sid, period)
        ef = existing_map.get(key)
        if ef:
            if rec["monthly_revenue_million"] > 0:
                ef.monthly_revenue_million = rec["monthly_revenue_million"]
                ef.revenue_yoy_pct = rec["revenue_yoy_pct"]
            if rec["gross_margin_pct"] != 0:
                ef.gross_margin_pct = rec["gross_margin_pct"]
            if rec["operating_margin_pct"] != 0:
                ef.operating_margin_pct = rec["operating_margin_pct"]
            if rec["net_margin_pct"] != 0:
                ef.net_margin_pct = rec["net_margin_pct"]
            if rec["roe_pct"] != 0:
                ef.roe_pct = rec["roe_pct"]
            if rec["roa_pct"] != 0:
                ef.roa_pct = rec["roa_pct"]
            if rec["eps"] != 0:
                ef.eps = rec["eps"]
            if rec["pe_ratio"] > 0:
                ef.pe_ratio = rec["pe_ratio"]
            if rec["_has_insider"]:
                ef.insider_holding_pct = rec["insider_holding_pct"]
                ef.insider_change_pct = rec["insider_change_pct"]
        else:
            f_obj = Fundamental(
                stock_id=sid,
                period=period,
                monthly_revenue_million=rec["monthly_revenue_million"],
                revenue_yoy_pct=rec["revenue_yoy_pct"],
                gross_margin_pct=rec["gross_margin_pct"],
                operating_margin_pct=rec["operating_margin_pct"],
                net_margin_pct=rec["net_margin_pct"],
                roe_pct=rec["roe_pct"],
                roa_pct=rec["roa_pct"],
                eps=rec["eps"],
                pe_ratio=rec["pe_ratio"],
                insider_holding_pct=rec["insider_holding_pct"],
                insider_change_pct=rec["insider_change_pct"],
            )
            to_insert.append(f_obj)
            existing_map[key] = f_obj
        # 同步修正該個股所有已存期別的董監持股，避免舊期別或較高期別字串殘留未去重灌水值
        if rec["_has_insider"]:
            for old_f in existing_by_sid.get(sid, []):
                old_f.insider_holding_pct = rec["insider_holding_pct"]
                old_f.insider_change_pct = rec["insider_change_pct"]
        updated += 1

    if to_insert:
        for i in range(0, len(to_insert), 1000):
            db.bulk_save_objects(to_insert[i : i + 1000])

    if insider_cnt > 0:
        _mark_insider_dedup_synced(db)

    if updated > 0:
        now_tw_str = datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")
        ts_val = json.dumps(
            {
                "synced_at": now_tw_str,
                "updated": updated,
                "revenue": rev_cnt,
                "financials": fin_cnt,
                "insider": insider_cnt,
            },
            ensure_ascii=False,
        )
        cfg = db.query(SystemConfig).filter_by(key="official_fundamentals_last_sync").first()
        if cfg:
            cfg.value_json = ts_val
            cfg.updated_by = "system"
        else:
            db.add(SystemConfig(key="official_fundamentals_last_sync", value_json=ts_val, updated_by="system"))

    db.commit()
    logger.info(
        "Synced official fundamentals: total=%d (rev=%d, fin=%d, insider=%d)",
        updated, rev_cnt, fin_cnt, insider_cnt,
    )
    return {
        "updated": updated,
        "revenue": rev_cnt,
        "financials": fin_cnt,
        "insider": insider_cnt,
    }


# ==================== 全市場官方除權息（TWSE TWT49U/TWT48U ＋ TPEx exDailyQ/prepost） ====================


def _parse_roc_date_to_iso(raw: object) -> str:
    """相容 '115年07月28日'、'115/07/20'、'1150728'、'2026-07-28' -> 'YYYY-MM-DD'"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m_cn = re.match(r"^(\d{2,3})年(\d{1,2})月(\d{1,2})日?$", s)
    if m_cn:
        return f"{int(m_cn.group(1)) + 1911:04d}-{int(m_cn.group(2)):02d}-{int(m_cn.group(3)):02d}"
    d = _parse_tw_date(s)
    return d.isoformat() if d else ""


def parse_twse_twt49u_rows(data_rows: list[list]) -> dict[str, list[dict]]:
    """
    解析證交所 TWSE TWT49U（除權除息計算結果表）：
    fields: [0]資料日期, [1]股票代號, [2]股票名稱, [3]除權息前收盤價, [4]除權息參考價,
            [5]權值+息值, [6]權/息, ..., [10]減除股利參考價
    """
    by_sid: dict[str, list[dict]] = defaultdict(list)
    for row in data_rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 11:
            continue
        sid = str(row[1] or "").strip()
        ex_iso = _parse_roc_date_to_iso(row[0])
        if not sid or not ex_iso:
            continue
        pre_close = _to_float(row[3])
        ref_price = _to_float(row[4])
        total_val = _to_float(row[5])
        kind = str(row[6] or "").strip()
        ex_cash_ref = _to_float(row[10])

        cash = 0.0
        stock_div = 0.0
        if kind == "息":
            cash = max(0.0, total_val)
        elif kind == "權":
            if pre_close > 0 and ref_price > 0 and pre_close > ref_price:
                stock_div = round(((pre_close / ref_price) - 1.0) * 10.0, 4)
        else:
            # 權息併除：以「除權息前收盤價 - 減除股利參考價」精準還原現金股利，再推算股票股利
            if pre_close > 0 and ex_cash_ref > 0 and pre_close >= ex_cash_ref:
                cash = round(pre_close - ex_cash_ref, 6)
                if ref_price > 0 and ex_cash_ref > ref_price:
                    stock_div = round(((ex_cash_ref / ref_price) - 1.0) * 10.0, 4)
            else:
                cash = max(0.0, total_val)

        if cash <= 0 and stock_div <= 0:
            continue
        by_sid[sid].append(
            {
                "ex_date": ex_iso,
                "cash": round(cash, 6),
                "stock": round(stock_div, 6),
                "pre_ex_close": round(pre_close, 2) if pre_close > 0 else None,
            }
        )
    return dict(by_sid)


def parse_twse_twt48u_rows(rows: list[dict]) -> dict[str, list[dict]]:
    """解析證交所 TWSE TWT48U_ALL（除權息預告表）"""
    by_sid: dict[str, list[dict]] = defaultdict(list)
    for row in rows or []:
        sid = str(row.get("Code") or "").strip()
        ex_iso = _parse_roc_date_to_iso(row.get("Date"))
        if not sid or not ex_iso:
            continue
        cash = max(0.0, _to_float(row.get("CashDividend")))
        # StockDividendRatio 為無償配股率（每張配股數/1000 或配股率），若為比例(例 0.1=1元)轉成元/股
        raw_ratio = max(0.0, _to_float(row.get("StockDividendRatio")))
        stock_div = round(raw_ratio * 10.0, 6) if 0 < raw_ratio < 5.0 else round(raw_ratio / 100.0, 6) if raw_ratio >= 5.0 else 0.0
        if cash <= 0 and stock_div <= 0:
            continue
        by_sid[sid].append({"ex_date": ex_iso, "cash": round(cash, 6), "stock": stock_div, "pre_ex_close": None})
    return dict(by_sid)


def parse_tpex_exdaily_rows(data_rows: list[list]) -> dict[str, list[dict]]:
    """
    解析櫃買中心 TPEx exDailyQ（上櫃除權息計算結果表）：
    fields: [0]除權息日期, [1]代號, [2]名稱, [3]除權息前收盤價, [4]除權息參考價,
            ..., [13]現金股利, [14]每仟股無償配股
    """
    by_sid: dict[str, list[dict]] = defaultdict(list)
    for row in data_rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 15:
            continue
        sid = str(row[1] or "").strip()
        ex_iso = _parse_roc_date_to_iso(row[0])
        if not sid or not ex_iso:
            continue
        pre_close = _to_float(row[3])
        cash = max(0.0, _to_float(row[13]))
        per_1000_stock = max(0.0, _to_float(row[14]))
        stock_div = round(per_1000_stock / 100.0, 6)  # 每仟股配 100 股 = 股票股利 1.00 元
        if cash <= 0 and stock_div <= 0:
            continue
        by_sid[sid].append(
            {
                "ex_date": ex_iso,
                "cash": round(cash, 6),
                "stock": stock_div,
                "pre_ex_close": round(pre_close, 2) if pre_close > 0 else None,
            }
        )
    return dict(by_sid)


def parse_tpex_exright_prepost_rows(rows: list[dict]) -> dict[str, list[dict]]:
    """解析櫃買中心 TPEx tpex_exright_prepost（上櫃除權息預告表）"""
    by_sid: dict[str, list[dict]] = defaultdict(list)
    for row in rows or []:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        ex_iso = _parse_roc_date_to_iso(row.get("ExRrightsExDividendDate"))
        if not sid or not ex_iso:
            continue
        cash = max(0.0, _to_float(row.get("CashDividend")))
        raw_ratio = max(0.0, _to_float(row.get("StockDividendRatio")))
        stock_div = round(raw_ratio / 100.0, 6) if raw_ratio >= 5.0 else round(raw_ratio * 10.0, 6) if raw_ratio > 0 else 0.0
        if cash <= 0 and stock_div <= 0:
            continue
        by_sid[sid].append({"ex_date": ex_iso, "cash": round(cash, 6), "stock": stock_div, "pre_ex_close": None})
    return dict(by_sid)


def _official_events_to_dividend_rows(events: list[dict]) -> list[dict]:
    """
    將官方除權息事件列表轉為與 StockFundamentalHistory(kind='dividends') 相容的標準列：
    - 年配息／半年配息（單一年度除息 < 3 次）：歸戶至「所屬盈餘年度 = 除息年 - 1」
    - 季配息（單一年度除息 >= 3 次，如台積電）：1~6 月屬前年度 Q3/Q4，7~12 月屬當年度 Q1/Q2
    """
    dedup: dict[str, dict] = {}
    for ev in events:
        ex_d = str(ev.get("ex_date") or "")[:10]
        if len(ex_d) != 10:
            continue
        prev = dedup.get(ex_d)
        if not prev or (ev.get("pre_ex_close") and not prev.get("pre_ex_close")):
            dedup[ex_d] = ev

    counts_by_cal_y: dict[int, int] = defaultdict(int)
    for ex_d in dedup:
        counts_by_cal_y[int(ex_d[:4])] += 1

    out: list[dict] = []
    for ex_d in sorted(dedup.keys()):
        ev = dedup[ex_d]
        cal_y = int(ex_d[:4])
        cal_m = int(ex_d[5:7])
        is_quarterly = counts_by_cal_y[cal_y] >= 3
        earn_y = cal_y if (is_quarterly and cal_m >= 7) else (cal_y - 1)
        roc_y = earn_y - 1911
        period_lbl = f"{roc_y}年" if not is_quarterly else f"{roc_y}年({cal_m:02d}月除息)"
        out.append(
            {
                "date": ex_d,
                "year": period_lbl,
                "CashEarningsDistribution": round(float(ev.get("cash") or 0.0), 6),
                "CashStatutorySurplus": 0.0,
                "StockEarningsDistribution": round(float(ev.get("stock") or 0.0), 6),
                "StockStatutorySurplus": 0.0,
                "CashExDividendTradingDate": ex_d,
                "CashDividendPaymentDate": "",
                "_official_pre_ex_close": ev.get("pre_ex_close"),
            }
        )
    return out


def sync_official_dividends(
    db: Session,
    years: list[int] | None = None,
    twse_twt49u_override: list[list] | None = None,
    twse_twt48u_override: list[dict] | None = None,
    tpex_exdaily_override: list[list] | None = None,
    tpex_prepost_override: list[dict] | None = None,
) -> dict[str, int]:
    """
    全市場官方除權息同步（TWSE TWT49U/TWT48U ＋ TPEx exDailyQ/tpex_exright_prepost），
    並以非破壞性合併方式落地寫入 StockFundamentalHistory(kind='dividends')，
    100% 採用政府／交易所官方免費資料源、逐日自動累積歷史。
    """
    now_tw = datetime.now(TAIPEI_TZ)
    target_years = years if years else [now_tw.year]

    raw_events: dict[str, list[dict]] = defaultdict(list)

    def _merge_events(src_map: dict[str, list[dict]]) -> None:
        for sid, evs in src_map.items():
            raw_events[sid].extend(evs)

    if any(x is not None for x in (twse_twt49u_override, twse_twt48u_override, tpex_exdaily_override, tpex_prepost_override)):
        if twse_twt49u_override:
            _merge_events(parse_twse_twt49u_rows(twse_twt49u_override))
        if twse_twt48u_override:
            _merge_events(parse_twse_twt48u_rows(twse_twt48u_override))
        if tpex_exdaily_override:
            _merge_events(parse_tpex_exdaily_rows(tpex_exdaily_override))
        if tpex_prepost_override:
            _merge_events(parse_tpex_exright_prepost_rows(tpex_prepost_override))
    else:
        with httpx.Client(timeout=20.0, headers=HTTP_HEADERS) as client:
            for y in target_years:
                # 1. 上市 TWSE TWT49U
                try:
                    u1 = TWSE_TWT49U_URL.format(start=f"{y}0101", end=f"{y}1231")
                    r1 = client.get(u1)
                    if r1.status_code == 200:
                        j1 = r1.json()
                        if j1.get("stat") == "OK":
                            _merge_events(parse_twse_twt49u_rows(j1.get("data") or []))
                except Exception as exc:
                    logger.warning("TWSE TWT49U fetch failed for %d: %s", y, exc)

                # 2. 上櫃 TPEx exDailyQ
                try:
                    u2 = TPEX_EXDAILY_URL.format(start=f"{y}/01/01", end=f"{y}/12/31")
                    r2 = client.get(u2)
                    if r2.status_code == 200:
                        j2 = r2.json()
                        tbls = j2.get("tables") or []
                        if tbls and isinstance(tbls[0], dict):
                            _merge_events(parse_tpex_exdaily_rows(tbls[0].get("data") or []))
                except Exception as exc:
                    logger.warning("TPEx exDailyQ fetch failed for %d: %s", y, exc)

            # 3. 上市／上櫃除權息預告表（即將除權息標的）
            _merge_events(parse_twse_twt48u_rows(_fetch_json_safe(client, TWSE_TWT48U_URL)))
            _merge_events(parse_tpex_exright_prepost_rows(_fetch_json_safe(client, TPEX_EXRIGHT_PREPOST_URL)))

    if not raw_events:
        return {"stocks_updated": 0, "events_merged": 0}

    valid_sids = {s[0] for s in db.query(Stock.stock_id).all()}
    existing_map: dict[str, StockFundamentalHistory] = {
        h.stock_id: h
        for h in db.query(StockFundamentalHistory).filter_by(kind="dividends").all()
    }

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    stocks_updated = 0
    events_merged = 0
    to_insert: list[StockFundamentalHistory] = []

    for sid, evs in raw_events.items():
        if valid_sids and sid not in valid_sids:
            continue
        new_rows = _official_events_to_dividend_rows(evs)
        if not new_rows:
            continue

        existing = existing_map.get(sid)
        merged_by_ex: dict[str, dict] = {}
        if existing and existing.payload_json:
            try:
                old_rows = json.loads(existing.payload_json)
                if isinstance(old_rows, list):
                    for r in old_rows:
                        key = str(r.get("CashExDividendTradingDate") or r.get("date") or "")[:10]
                        if key:
                            merged_by_ex[key] = r
            except Exception:
                pass

        for nr in new_rows:
            ex_k = nr["CashExDividendTradingDate"]
            if ex_k in merged_by_ex:
                # 保留既有較完整之所屬期間／發放日，同時補上官方除息前收盤價與正確股利
                prev = dict(merged_by_ex[ex_k])
                if nr.get("_official_pre_ex_close") is not None:
                    prev["_official_pre_ex_close"] = nr["_official_pre_ex_close"]
                if not prev.get("CashEarningsDistribution") and nr["CashEarningsDistribution"] > 0:
                    prev["CashEarningsDistribution"] = nr["CashEarningsDistribution"]
                if not prev.get("StockEarningsDistribution") and nr["StockEarningsDistribution"] > 0:
                    prev["StockEarningsDistribution"] = nr["StockEarningsDistribution"]
                merged_by_ex[ex_k] = prev
            else:
                merged_by_ex[ex_k] = nr
            events_merged += 1

        final_rows = [merged_by_ex[k] for k in sorted(merged_by_ex.keys())]
        payload_str = json.dumps(final_rows, ensure_ascii=False, separators=(",", ":"))
        if existing:
            existing.payload_json = payload_str
            if existing.source not in ("finmind", "yahoo_tw"):
                existing.source = "official_exright"
            existing.updated_at = now_naive
        else:
            obj = StockFundamentalHistory(
                stock_id=sid,
                kind="dividends",
                source="official_exright",
                payload_json=payload_str,
                updated_at=now_naive,
            )
            to_insert.append(obj)
            existing_map[sid] = obj
        stocks_updated += 1

    if to_insert:
        for i in range(0, len(to_insert), 500):
            db.bulk_save_objects(to_insert[i : i + 500])

    if stocks_updated > 0:
        meta = json.dumps(
            {
                "synced_date": now_tw.date().isoformat(),
                "synced_at": now_tw.isoformat(timespec="seconds"),
                "years": sorted(target_years),
                "stocks_updated": stocks_updated,
                "events_merged": events_merged,
            },
            ensure_ascii=False,
        )
        cfg = db.query(SystemConfig).filter_by(key="official_dividends_last_sync").first()
        if cfg:
            cfg.value_json = meta
            cfg.updated_by = "system"
        else:
            db.add(SystemConfig(key="official_dividends_last_sync", value_json=meta, updated_by="system"))

    db.commit()
    logger.info(
        "Synced official dividends (years=%s): stocks=%d, events=%d",
        target_years, stocks_updated, events_merged,
    )
    return {"stocks_updated": stocks_updated, "events_merged": events_merged}
