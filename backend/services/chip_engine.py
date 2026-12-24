from __future__ import annotations

from collections import defaultdict
from datetime import date
# pyrefly: ignore[missing-import]
from sqlalchemy import desc, func
# pyrefly: ignore[missing-import]
from sqlalchemy.orm import Session

from models.entities import (
    BrokerBranchTrade,
    DailyGovBank,
    DailyInstitutional,
    DailyPrice,
    Fundamental,
    Stock,
    WeeklyTDCCChip,
)
from models.schemas import (
    AlignedChartPointDTO,
    AlignedChartResponseDTO,
    ChipSummaryDTO,
    FundamentalDTO,
    RankingItemDTO,
    RankingResponseDTO,
    StockChipDetailDTO,
    StockSummaryDTO,
    StrategyMatchedStockDTO,
    StrategyPresetDTO,
    StrategyScreenRequest,
    StrategyScreenResponseDTO,
    SupportResistanceDTO,
    TDCCLevelDTO,
    WeeklyChipHistoryPointDTO,
)
from scrapers.gov_major_scraper import fetch_dj_ranking, sync_gov_bank_day
from scrapers.tdcc_scraper import TDCC_LEVEL_LABELS, TDCC_LEVEL_MIN_LOTS, sync_tdcc_major_history_from_bundle
from services.cache import cache_service


def levels_for_major(threshold_lots: int) -> set[int]:
    """依使用者自訂大股東張數門檻（如 400 / 600 / 800 / 1000 張）切分對應 TDCC 級距"""
    matched = {lvl for lvl, min_lots in TDCC_LEVEL_MIN_LOTS.items() if min_lots >= threshold_lots}
    return matched or {15}


def levels_for_minor(threshold_lots: int) -> set[int]:
    """依使用者自訂小股東張數門檻（如 10 / 50 張）切分對應 TDCC 級距"""
    matched = {lvl for lvl, min_lots in TDCC_LEVEL_MIN_LOTS.items() if min_lots < threshold_lots}
    return matched or {1, 2, 3}


def get_latest_dates(db: Session) -> tuple[date | None, date | None]:
    latest_trade = db.query(func.max(DailyPrice.trade_date)).scalar()
    latest_tdcc = db.query(func.max(WeeklyTDCCChip.data_date)).scalar()
    return latest_trade, latest_tdcc


def compute_chip_detail(
    db: Session,
    stock_id: str,
    major_threshold_lots: int = 1000,
    minor_threshold_lots: int = 10,
) -> StockChipDetailDTO:
    """動態門檻切分演算法：即時重算大／小股東持股比例、人數、週增減與連買／連賣週數"""
    rows = (
        db.query(WeeklyTDCCChip)
        .filter(WeeklyTDCCChip.stock_id == stock_id)
        .order_by(WeeklyTDCCChip.data_date.asc(), WeeklyTDCCChip.level.asc())
        .all()
    )
    if not rows:
        return StockChipDetailDTO(
            stock_id=stock_id,
            major_threshold_lots=major_threshold_lots,
            minor_threshold_lots=minor_threshold_lots,
            summary=None,
            levels=[],
            history=[],
        )

    major_lvls = levels_for_major(major_threshold_lots)
    minor_lvls = levels_for_minor(minor_threshold_lots)

    by_date: dict[date, list[WeeklyTDCCChip]] = defaultdict(list)
    for r in rows:
        by_date[r.data_date].append(r)

    # 若該股已具備完整 1~15 級距週報（單週 >= 10 級距），排除僅有單一 level=15 基準佔位的舊日期，
    # 徹底杜絕個股詳情頁出現小股東 0.0%、人數暴衝或 >400 張門檻缺級距之失真數據！
    complete_dates = [d for d, drows in by_date.items() if len(drows) >= 10]
    if complete_dates:
        sorted_dates = sorted(complete_dates)
    else:
        sorted_dates = sorted(by_date.keys())
    history: list[WeeklyChipHistoryPointDTO] = []

    for d in sorted_dates:
        day_rows = by_date[d]
        maj_ratio = round(sum(r.ratio_pct for r in day_rows if r.level in major_lvls), 2)
        maj_holders = sum(r.holders for r in day_rows if r.level in major_lvls)
        min_ratio = round(sum(r.ratio_pct for r in day_rows if r.level in minor_lvls), 2)
        min_holders = sum(r.holders for r in day_rows if r.level in minor_lvls)
        tot_holders = sum(r.holders for r in day_rows)
        history.append(
            WeeklyChipHistoryPointDTO(
                data_date=d,
                major_ratio_pct=maj_ratio,
                major_holders=maj_holders,
                minor_ratio_pct=min_ratio,
                minor_holders=min_holders,
                total_holders=tot_holders,
            )
        )

    latest = history[-1]
    prev = history[-2] if len(history) >= 2 else latest

    # 計算連續大戶增持週數與散戶連減週數
    consec_major_up = 0
    consec_minor_down = 0
    for idx in range(len(history) - 1, 0, -1):
        if history[idx].major_ratio_pct > history[idx - 1].major_ratio_pct:
            consec_major_up += 1
        else:
            break
    for idx in range(len(history) - 1, 0, -1):
        if history[idx].minor_ratio_pct < history[idx - 1].minor_ratio_pct:
            consec_minor_down += 1
        else:
            break

    summary = ChipSummaryDTO(
        data_date=latest.data_date,
        major_threshold_lots=major_threshold_lots,
        minor_threshold_lots=minor_threshold_lots,
        major_ratio_pct=latest.major_ratio_pct,
        major_ratio_wow=round(latest.major_ratio_pct - prev.major_ratio_pct, 2),
        major_holders=latest.major_holders,
        major_holders_wow=latest.major_holders - prev.major_holders,
        minor_ratio_pct=latest.minor_ratio_pct,
        minor_ratio_wow=round(latest.minor_ratio_pct - prev.minor_ratio_pct, 2),
        minor_holders=latest.minor_holders,
        minor_holders_wow=latest.minor_holders - prev.minor_holders,
        consecutive_major_up_weeks=consec_major_up,
        consecutive_minor_down_weeks=consec_minor_down,
    )

    latest_rows = by_date[sorted_dates[-1]]
    levels = [
        TDCCLevelDTO(
            level=r.level,
            label=TDCC_LEVEL_LABELS.get(r.level, f"級距{r.level}"),
            holders=r.holders,
            shares=r.shares,
            ratio_pct=round(r.ratio_pct, 2),
            is_major=r.level in major_lvls,
            is_minor=r.level in minor_lvls,
        )
        for r in sorted(latest_rows, key=lambda x: x.level)
    ]

    return StockChipDetailDTO(
        stock_id=stock_id,
        major_threshold_lots=major_threshold_lots,
        minor_threshold_lots=minor_threshold_lots,
        summary=summary,
        levels=levels,
        history=history,
    )


def compute_aligned_chart(
    db: Session,
    stock_id: str,
    major_threshold_lots: int = 1000,
    minor_threshold_lots: int = 10,
    days: int = 60,
) -> AlignedChartResponseDTO:
    """
    量價與籌碼時間軸對齊（Time-series Alignment）：
    將週頻率 TDCC 集保比例與日頻率 K 線／MA5／MA20／三大法人以交易日向後對齊（as-of join），
    同時計算近 20 日支撐／壓力關鍵價位。
    """
    prices = (
        db.query(DailyPrice)
        .filter(DailyPrice.stock_id == stock_id)
        .order_by(DailyPrice.trade_date.desc())
        .limit(days)
        .all()
    )
    prices.reverse()

    inst_rows = (
        db.query(DailyInstitutional)
        .filter(DailyInstitutional.stock_id == stock_id)
        .all()
    )
    inst_map = {r.trade_date: r for r in inst_rows}

    chip_detail = compute_chip_detail(db, stock_id, major_threshold_lots, minor_threshold_lots)
    chip_history = chip_detail.history

    closes: list[float] = []
    points: list[AlignedChartPointDTO] = []

    for p in prices:
        closes.append(p.close)
        ma5 = round(sum(closes[-5:]) / 5.0, 2) if len(closes) >= 5 else None
        ma20 = round(sum(closes[-20:]) / 20.0, 2) if len(closes) >= 20 else None

        # As-of join：取小於等於 trade_date 的最近一筆週集保紀錄；若早於最早集保日則取第一筆
        matched_chip = None
        for h in chip_history:
            if h.data_date <= p.trade_date:
                matched_chip = h
            else:
                break
        if matched_chip is None and chip_history:
            matched_chip = chip_history[0]

        inst = inst_map.get(p.trade_date)
        points.append(
            AlignedChartPointDTO(
                trade_date=p.trade_date,
                open=p.open,
                high=p.high,
                low=p.low,
                close=p.close,
                volume=p.volume,
                ma5=ma5,
                ma20=ma20,
                tdcc_date=matched_chip.data_date if matched_chip else None,
                major_ratio_pct=matched_chip.major_ratio_pct if matched_chip else None,
                minor_ratio_pct=matched_chip.minor_ratio_pct if matched_chip else None,
                foreign_net=inst.foreign_net if inst else 0,
                trust_net=inst.trust_net if inst else 0,
                dealer_net=inst.dealer_net if inst else 0,
            )
        )

    key_levels = None
    if prices:
        recent = prices[-20:]
        support = round(min(r.low for r in recent), 2)
        resistance = round(max(r.high for r in recent), 2)
        last = recent[-1]
        pivot = round((last.high + last.low + last.close) / 3.0, 2)
        key_levels = SupportResistanceDTO(
            support_price=support,
            resistance_price=resistance,
            pivot_price=pivot,
        )

    return AlignedChartResponseDTO(
        stock_id=stock_id,
        major_threshold_lots=major_threshold_lots,
        minor_threshold_lots=minor_threshold_lots,
        latest_trade_date=prices[-1].trade_date if prices else None,
        latest_tdcc_date=chip_history[-1].data_date if chip_history else None,
        key_levels=key_levels,
        points=points,
    )


def build_stock_summary(
    db: Session,
    stock: Stock,
    major_threshold_lots: int = 1000,
    minor_threshold_lots: int = 10,
) -> StockSummaryDTO:
    recent_prices = (
        db.query(DailyPrice)
        .filter(DailyPrice.stock_id == stock.stock_id)
        .order_by(DailyPrice.trade_date.desc())
        .limit(15)
        .all()
    )
    recent_prices.reverse()
    latest_p = recent_prices[-1] if recent_prices else None
    sparkline = [p.close for p in recent_prices]

    chip_detail = compute_chip_detail(db, stock.stock_id, major_threshold_lots, minor_threshold_lots)
    fund = (
        db.query(Fundamental)
        .filter(Fundamental.stock_id == stock.stock_id)
        .order_by(Fundamental.period.desc())
        .first()
    )

    fund_dto = (
        FundamentalDTO(
            period=fund.period,
            monthly_revenue_million=fund.monthly_revenue_million,
            revenue_yoy_pct=fund.revenue_yoy_pct,
            gross_margin_pct=fund.gross_margin_pct,
            operating_margin_pct=fund.operating_margin_pct,
            net_margin_pct=fund.net_margin_pct,
            roe_pct=fund.roe_pct,
            roa_pct=fund.roa_pct,
            eps=fund.eps,
            pe_ratio=fund.pe_ratio,
            insider_holding_pct=fund.insider_holding_pct,
            insider_change_pct=fund.insider_change_pct,
        )
        if fund
        else None
    )

    return StockSummaryDTO(
        stock_id=stock.stock_id,
        name=stock.name,
        market=stock.market,
        industry=stock.industry,
        capital_billion=stock.capital_billion,
        is_attention=stock.is_attention,
        is_disposition=stock.is_disposition,
        price=latest_p.close if latest_p else 0.0,
        change=latest_p.change if latest_p else 0.0,
        change_pct=latest_p.change_pct if latest_p else 0.0,
        volume=latest_p.volume if latest_p else 0,
        sparkline=sparkline,
        chip_summary=chip_detail.summary,
        fundamental=fund_dto,
    )


def _batch_latest_prices(db: Session, stock_ids: list[str]) -> dict[str, DailyPrice]:
    """一次批次查詢所有標的最新交易日收盤行情（消除 N+1 查詢）"""
    if not stock_ids:
        return {}
    sub = (
        db.query(
            DailyPrice.stock_id.label("sid"),
            func.max(DailyPrice.trade_date).label("max_date"),
        )
        .filter(DailyPrice.stock_id.in_(stock_ids))
        .group_by(DailyPrice.stock_id)
        .subquery()
    )
    rows = (
        db.query(DailyPrice)
        .join(sub, (DailyPrice.stock_id == sub.c.sid) & (DailyPrice.trade_date == sub.c.max_date))
        .all()
    )
    return {r.stock_id: r for r in rows}


def _batch_tdcc_summaries(
    db: Session,
    stock_ids: list[str],
    major_threshold_lots: int = 1000,
    minor_threshold_lots: int = 10,
    weeks: int = 6,
) -> dict[str, ChipSummaryDTO]:
    """批次取最近數週集保資料並在記憶體計算每檔的大戶／散戶比例與連買週數"""
    if not stock_ids:
        return {}
    recent_dates = [
        r[0]
        for r in db.query(WeeklyTDCCChip.data_date)
        .distinct()
        .order_by(WeeklyTDCCChip.data_date.desc())
        .limit(weeks)
        .all()
    ]
    if not recent_dates:
        return {}

    major_lvls = levels_for_major(major_threshold_lots)
    minor_lvls = levels_for_minor(minor_threshold_lots)

    rows = (
        db.query(WeeklyTDCCChip)
        .filter(
            WeeklyTDCCChip.stock_id.in_(stock_ids),
            WeeklyTDCCChip.data_date.in_(recent_dates),
        )
        .all()
    )

    by_stock_date: dict[str, dict[date, list[WeeklyTDCCChip]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by_stock_date[r.stock_id][r.data_date].append(r)

    summaries: dict[str, ChipSummaryDTO] = {}
    for sid, dmap in by_stock_date.items():
        dates = sorted(dmap.keys())
        hist: list[tuple[date, float, int, float, int]] = []
        for d in dates:
            drows = dmap[d]
            maj_r = round(sum(x.ratio_pct for x in drows if x.level in major_lvls), 2)
            maj_h = sum(x.holders for x in drows if x.level in major_lvls)
            min_r = round(sum(x.ratio_pct for x in drows if x.level in minor_lvls), 2)
            min_h = sum(x.holders for x in drows if x.level in minor_lvls)
            hist.append((d, maj_r, maj_h, min_r, min_h))

        latest = hist[-1]
        prev = hist[-2] if len(hist) >= 2 else latest
        up_w = 0
        for i in range(len(hist) - 1, 0, -1):
            if hist[i][1] > hist[i - 1][1]:
                up_w += 1
            else:
                break
        dn_w = 0
        for i in range(len(hist) - 1, 0, -1):
            if hist[i][3] < hist[i - 1][3]:
                dn_w += 1
            else:
                break

        summaries[sid] = ChipSummaryDTO(
            data_date=latest[0],
            major_threshold_lots=major_threshold_lots,
            minor_threshold_lots=minor_threshold_lots,
            major_ratio_pct=latest[1],
            major_ratio_wow=round(latest[1] - prev[1], 2),
            major_holders=latest[2],
            major_holders_wow=latest[2] - prev[2],
            minor_ratio_pct=latest[3],
            minor_ratio_wow=round(latest[3] - prev[3], 2),
            minor_holders=latest[4],
            minor_holders_wow=latest[4] - prev[4],
            consecutive_major_up_weeks=up_w,
            consecutive_minor_down_weeks=dn_w,
        )
    return summaries


def _batch_institutional_recent_with_meta(
    db: Session,
    stock_ids: list[str],
    period_days: int,
    require_margin: bool = False,
) -> tuple[dict[str, list[DailyInstitutional]], date | None, int, bool]:
    """
    批次取得最近 N 個「完整全市場交易日」的三大法人與融資融券紀錄。
    回傳：(stock_id -> rows, 最新完整交易日, 實際完整交易日數, 是否為正式全市場庫)。
    """
    if not stock_ids:
        return {}, None, 0, False

    q = db.query(
        DailyInstitutional.trade_date,
        func.count(DailyInstitutional.stock_id).label("cnt"),
    )
    if require_margin:
        q = q.filter(
            (DailyInstitutional.margin_balance > 0)
            | (DailyInstitutional.margin_change != 0)
            | (DailyInstitutional.short_balance > 0)
            | (DailyInstitutional.short_change != 0)
        )
    date_counts = (
        q.group_by(DailyInstitutional.trade_date)
        .order_by(DailyInstitutional.trade_date.desc())
        .limit(max(30, period_days * 2))
        .all()
    )
    if not date_counts:
        return {}, None, 0, False

    # 正式庫有完整盤後資料（單日 >= 50 檔）時，排除僅有零星 1~20 檔的不完整日期；
    # 小型測試庫（總檔數 < 50）則保留全部有效日期。
    max_cnt = max(c for _, c in date_counts)
    is_full_market_db = max_cnt >= 50
    min_complete = 50 if is_full_market_db else 1
    complete_dates = [d for d, c in date_counts if c >= min_complete][: max(1, period_days)]
    if not complete_dates:
        complete_dates = [d for d, _ in date_counts[: max(1, period_days)]]

    rows = (
        db.query(DailyInstitutional)
        .filter(
            DailyInstitutional.stock_id.in_(stock_ids),
            DailyInstitutional.trade_date.in_(complete_dates),
        )
        .order_by(DailyInstitutional.trade_date.desc())
        .all()
    )
    grouped: dict[str, list[DailyInstitutional]] = defaultdict(list)
    for r in rows:
        grouped[r.stock_id].append(r)
    return grouped, complete_dates[0], len(complete_dates), is_full_market_db


def _batch_institutional_recent(
    db: Session,
    stock_ids: list[str],
    period_days: int,
    require_margin: bool = False,
) -> tuple[dict[str, list[DailyInstitutional]], date | None]:
    """向後相容 2-tuple 介面（供策略選股與既有測試使用）"""
    grouped, latest_d, _days, _is_full = _batch_institutional_recent_with_meta(
        db, stock_ids, period_days=period_days, require_margin=require_margin
    )
    return grouped, latest_d


def _batch_gov_bank_recent(
    db: Session,
    period_days: int,
) -> tuple[dict[str, dict], date | None, int]:
    """批次取得最近 N 個完整交易日的八大官股買賣超累計金額（萬元）與估算張數"""
    date_counts = (
        db.query(DailyGovBank.trade_date, func.count(DailyGovBank.stock_id).label("cnt"))
        .group_by(DailyGovBank.trade_date)
        .order_by(DailyGovBank.trade_date.desc())
        .limit(max(30, period_days * 2))
        .all()
    )
    if not date_counts:
        return {}, None, 0

    max_cnt = max(c for _, c in date_counts)
    min_complete = 20 if max_cnt >= 20 else 1
    complete_dates = [d for d, c in date_counts if c >= min_complete][: max(1, period_days)]
    if not complete_dates:
        complete_dates = [d for d, _ in date_counts[: max(1, period_days)]]

    rows = (
        db.query(DailyGovBank)
        .filter(DailyGovBank.trade_date.in_(complete_dates))
        .all()
    )
    agg: dict[str, dict] = {}
    for r in rows:
        entry = agg.setdefault(
            r.stock_id,
            {"stock_name": r.stock_name, "net_amount_10k": 0.0, "net_lots": 0, "days_hit": 0},
        )
        if r.stock_name:
            entry["stock_name"] = r.stock_name
        entry["net_amount_10k"] = round(entry["net_amount_10k"] + float(r.net_amount_10k), 2)
        entry["net_lots"] += int(r.net_lots)
        entry["days_hit"] += 1
    return agg, complete_dates[0], len(complete_dates)


def _format_gov_amount_10k(amt_10k: float) -> str:
    """將萬元格式化為易讀億元／萬元字串（例：+59.89億、-8,420萬）"""
    if abs(amt_10k) >= 10000.0:
        return f"{amt_10k / 10000.0:+.2f}億"
    return f"{amt_10k:+,.0f}萬"


def _build_sparklines_map(db: Session, stock_ids: list[str]) -> dict[str, list[float]]:
    spark_by_sid: dict[str, list[float]] = defaultdict(list)
    if not stock_ids:
        return spark_by_sid
    recent_sp_dates = [
        r[0]
        for r in db.query(DailyPrice.trade_date)
        .distinct()
        .order_by(DailyPrice.trade_date.desc())
        .limit(12)
        .all()
    ]
    if recent_sp_dates:
        sp_rows = (
            db.query(DailyPrice.stock_id, DailyPrice.trade_date, DailyPrice.close)
            .filter(DailyPrice.stock_id.in_(stock_ids), DailyPrice.trade_date.in_(recent_sp_dates))
            .order_by(DailyPrice.trade_date.asc())
            .all()
        )
        for sid, _td, close_v in sp_rows:
            spark_by_sid[sid].append(round(float(close_v), 2))
    return spark_by_sid


def _is_individual_stock(stock_id: str, name: str = "") -> bool:
    """
    判斷是否為上市櫃／興櫃「個股（普通股）」：
    嚴格排除所有 ETF（00xxx）、債券 ETF（00xxxB）、槓反 ETF（00xxxL/R）、主動 ETF（00xxxA）、
    ETN（02xxxx）、REITs（01xxxx）、權證（03xxxx~08xxxx）、TDR（91xxxx）與特別股（2881A）。
    """
    sid = str(stock_id or "").strip().upper()
    if not (len(sid) == 4 and sid.isdigit()):
        return False
    if sid.startswith("0"):
        return False
    nm = str(name or "").upper()
    non_stock_keywords = ("ETF", "ETN", "美債", "投等債", "公司債", "金融債", "公債", "正2", "反1")
    if any(kw in nm for kw in non_stock_keywords):
        return False
    return True


def _build_dj_live_ranking(
    db: Session,
    kind: str,
    dimension: str,
    market: str,
    period_days: int,
    sort_order: str,
    exclude_low_volume: bool,
    min_volume_lots: int,
    limit: int,
) -> RankingResponseDTO | None:
    """使用精誠 JustData 券商報表（主力買賣超，或冷啟動時外資／投信即時備援）組裝排行"""
    ref_date, dj_rows = fetch_dj_ranking(
        kind=kind,
        market=market,
        period_days=period_days,
        sort_order=sort_order,
    )
    if not dj_rows:
        return None

    sids = [r["stock_id"] for r in dj_rows]
    stock_map = {s.stock_id: s for s in db.query(Stock).filter(Stock.stock_id.in_(sids)).all()}
    price_map = _batch_latest_prices(db, sids)

    filtered: list[dict] = []
    for row in dj_rows:
        sid = row["stock_id"]
        st = stock_map.get(sid)
        if not _is_individual_stock(sid, st.name if st else row.get("name", "")):
            continue
        lp = price_map.get(sid)
        if exclude_low_volume and lp is not None:
            if lp.volume < min_volume_lots and lp.turnover < 5000.0:
                continue
        filtered.append(row)

    sliced = filtered[:limit]
    spark_by_sid = _build_sparklines_map(db, [r["stock_id"] for r in sliced])

    lbl_prefix = "主力" if kind == "major" else ("外資" if kind == "foreign" else "投信")
    items: list[RankingItemDTO] = []
    for idx, row in enumerate(sliced):
        sid = row["stock_id"]
        st = stock_map.get(sid)
        lp = price_map.get(sid)
        price_v = lp.close if lp and lp.close > 0 else row["price"]
        chg_v = lp.change if lp and lp.close > 0 else row["change"]
        pct_v = lp.change_pct if lp and lp.close > 0 else row["change_pct"]
        vol_v = lp.volume if lp else (row["buy_lots"] + row["sell_lots"])
        net_v = int(row["net_lots"])
        if kind == "major" and (row["buy_lots"] or row["sell_lots"]):
            sec_lbl = "買/賣張"
            sec_val = float(row["buy_lots"])
            sec_disp = f"買{row['buy_lots']:,d} 賣{row['sell_lots']:,d}"
        else:
            sec_lbl = "成交量"
            sec_val = float(vol_v)
            sec_disp = f"量 {vol_v:,d}張"

        items.append(
            RankingItemDTO(
                rank=idx + 1,
                stock_id=sid,
                name=st.name if st else row["name"],
                market=st.market if st else row.get("market", "TWSE"),
                price=price_v,
                prev_close=round(price_v - chg_v, 2),
                change=chg_v,
                change_pct=pct_v,
                volume=vol_v,
                is_attention=st.is_attention if st else False,
                is_disposition=st.is_disposition if st else False,
                primary_label=f"{lbl_prefix}{period_days}日",
                primary_value=float(net_v),
                primary_display=f"{net_v:+,d}張",
                secondary_label=sec_lbl,
                secondary_value=sec_val,
                secondary_display=sec_disp,
                target_tab="chips",
                sparkline=spark_by_sid.get(sid, []),
            )
        )

    date_label = (
        f"分點主力日更基準日：{ref_date.isoformat()}"
        if (kind == "major" and ref_date)
        else (f"盤後日更基準日：{ref_date.isoformat()}" if ref_date else "尚無資料")
    )
    return RankingResponseDTO(
        market=market,
        dimension=dimension,
        period_days=period_days,
        data_date=ref_date,
        date_label=date_label,
        total_count=len(filtered),
        items=items,
    )


def _batch_latest_day_trade(db: Session, stock_ids: list[str]) -> tuple[dict[str, DailyPrice], date | None]:
    """取得最近一個有完整現股當沖資料（TWTB4U）的交易日行情，避免 15:30 前當沖排行變 0 筆"""
    if not stock_ids:
        return {}, None
    date_counts = (
        db.query(DailyPrice.trade_date, func.count(DailyPrice.stock_id))
        .filter(DailyPrice.day_trade_ratio > 0)
        .group_by(DailyPrice.trade_date)
        .order_by(DailyPrice.trade_date.desc())
        .limit(10)
        .all()
    )
    if not date_counts:
        return {}, None
    max_cnt = max(c for _, c in date_counts)
    min_complete = 20 if max_cnt >= 20 else 1
    target_d = next((d for d, c in date_counts if c >= min_complete), date_counts[0][0])
    rows = (
        db.query(DailyPrice)
        .filter(
            DailyPrice.stock_id.in_(stock_ids),
            DailyPrice.trade_date == target_d,
            DailyPrice.day_trade_ratio > 0,
        )
        .all()
    )
    return {r.stock_id: r for r in rows}, target_d


def compute_rankings(
    db: Session,
    market: str = "ALL",
    dimension: str = "tdcc_major",
    period_days: int = 5,
    sort_order: str = "desc",
    exclude_low_volume: bool = True,
    min_volume_lots: int = 300,
    major_threshold_lots: int = 1000,
    limit: int = 50,
) -> RankingResponseDTO:
    """
    籌碼排行引擎（批次 SQL 查詢＋快取，支援 2,400+ 檔台股毫秒級回應）：
    - market: ALL / TWSE / TPEx / EMERGING
    - dimension: tdcc_major / institutional / momentum / alert_special
    """
    cache_key = f"rank:{market}:{dimension}:{period_days}:{sort_order}:{exclude_low_volume}:{min_volume_lots}:{major_threshold_lots}:{limit}"
    cached = cache_service.get_json(cache_key)
    if cached:
        return RankingResponseDTO(**cached)

    # 主力買賣超排行（1/3/5/10/20日分點主力真實統計）
    if dimension == "major_broker_net":
        dj_dto = _build_dj_live_ranking(
            db=db,
            kind="major",
            dimension=dimension,
            market=market,
            period_days=period_days,
            sort_order=sort_order,
            exclude_low_volume=exclude_low_volume,
            min_volume_lots=min_volume_lots,
            limit=limit,
        )
        if dj_dto is not None:
            cache_service.set_json(cache_key, dj_dto.model_dump(mode="json"), ttl_seconds=180)
            return dj_dto

    latest_trade, latest_tdcc = get_latest_dates(db)
    query = db.query(Stock)
    if market != "ALL":
        query = query.filter(Stock.market == market)
    stocks = query.all()
    stock_ids = [s.stock_id for s in stocks]

    latest_prices = _batch_latest_prices(db, stock_ids)
    # 挖寶排行全面排除所有 ETF／債券／ETN／特別股等非個股標的，並篩掉無行情或低量標的
    eligible_stocks = [
        s for s in stocks
        if _is_individual_stock(s.stock_id, s.name)
        and (p := latest_prices.get(s.stock_id)) is not None
        and (not exclude_low_volume or p.volume >= min_volume_lots or p.turnover >= 5000.0)
    ]
    eligible_ids = [s.stock_id for s in eligible_stocks]

    # 千張大股東排行冷啟動保護：若正式庫上週千張資料不足 500 檔，0.3 秒自本機基準檔秒速補齊（絕不發起會逾時的同步外部爬蟲！）
    if dimension == "tdcc_major" and db.bind is not None and db.bind.dialect.name == "postgresql":
        tdcc_top2 = [
            r[0]
            for r in db.query(WeeklyTDCCChip.data_date)
            .distinct()
            .order_by(WeeklyTDCCChip.data_date.desc())
            .limit(2)
            .all()
        ]
        need_full_prev = len(tdcc_top2) < 2
        if not need_full_prev:
            prev_cnt = (
                db.query(WeeklyTDCCChip.stock_id)
                .filter(WeeklyTDCCChip.data_date == tdcc_top2[1], WeeklyTDCCChip.level == 15)
                .distinct()
                .count()
            )
            need_full_prev = prev_cnt < 500
        if need_full_prev:
            try:
                sync_tdcc_major_history_from_bundle(db, weeks=6)
            except Exception:
                pass

    tdcc_map = (
        _batch_tdcc_summaries(db, eligible_ids, major_threshold_lots=major_threshold_lots, weeks=2)
        if dimension == "tdcc_major"
        else {}
    )
    inst_dims = {
        "institutional", "foreign_net", "trust_net",
        "foreign_streak", "trust_streak",
        "foreign_ratio", "trust_ratio",
        "margin_change", "short_change",
    }
    fetch_days = 20 if dimension in ("foreign_streak", "trust_streak") else (1 if dimension in ("margin_change", "short_change") else period_days)
    inst_map: dict[str, list[DailyInstitutional]] = {}
    effective_inst_date: date | None = None
    inst_complete_days = 0
    inst_is_full_db = False
    if dimension in inst_dims:
        inst_map, effective_inst_date, inst_complete_days, inst_is_full_db = _batch_institutional_recent_with_meta(
            db,
            eligible_ids,
            period_days=fetch_days,
            require_margin=dimension in ("margin_change", "short_change"),
        )
        # 冷啟動期間若資料庫尚未補滿 period_days 個完整官方交易日，即時以精誠 JustData 對應天期真實排行無縫接手，絕不回傳截斷假數字！
        if (
            dimension in ("foreign_net", "trust_net")
            and inst_is_full_db
            and inst_complete_days < period_days
            and market != "EMERGING"
        ):
            dj_kind = "foreign" if dimension == "foreign_net" else "trust"
            dj_fallback = _build_dj_live_ranking(
                db=db,
                kind=dj_kind,
                dimension=dimension,
                market=market,
                period_days=period_days,
                sort_order=sort_order,
                exclude_low_volume=exclude_low_volume,
                min_volume_lots=min_volume_lots,
                limit=limit,
            )
            if dj_fallback is not None:
                cache_service.set_json(cache_key, dj_fallback.model_dump(mode="json"), ttl_seconds=90)
                return dj_fallback

    gov_map: dict[str, dict] = {}
    effective_gov_date: date | None = None
    if dimension == "gov_bank_net":
        gov_map, effective_gov_date, _gov_days = _batch_gov_bank_recent(db, period_days=period_days)
        if not gov_map and db.bind is not None and db.bind.dialect.name == "postgresql":
            try:
                sync_gov_bank_day(db)
                gov_map, effective_gov_date, _gov_days = _batch_gov_bank_recent(db, period_days=period_days)
            except Exception:
                pass

    day_trade_map: dict[str, DailyPrice] = {}
    effective_dt_date: date | None = None
    if dimension == "day_trade":
        day_trade_map, effective_dt_date = _batch_latest_day_trade(db, eligible_ids)

    # 成交爆大量：批次取近 6 日成交量算 5 日均量倍數
    vol_avg_map: dict[str, float] = {}
    if dimension == "volume_surge" and eligible_ids:
        recent_p_dates = [
            r[0]
            for r in db.query(DailyPrice.trade_date)
            .distinct()
            .order_by(DailyPrice.trade_date.desc())
            .limit(6)
            .all()
        ]
        if recent_p_dates:
            p_rows = (
                db.query(DailyPrice.stock_id, DailyPrice.trade_date, DailyPrice.volume)
                .filter(DailyPrice.stock_id.in_(eligible_ids), DailyPrice.trade_date.in_(recent_p_dates))
                .order_by(DailyPrice.trade_date.desc())
                .all()
            )
            by_sid_v: dict[str, list[int]] = defaultdict(list)
            for sid, _td, vol in p_rows:
                by_sid_v[sid].append(vol)
            for sid, vols in by_sid_v.items():
                prev_vols = vols[1:6] if len(vols) > 1 else vols
                vol_avg_map[sid] = sum(prev_vols) / max(1, len(prev_vols))

    candidates: list[dict] = []

    def _calc_streak(rows: list[DailyInstitutional], attr: str, want_buy: bool) -> int:
        days_cnt = 0
        for r in rows:
            v = getattr(r, attr)
            if (want_buy and v > 0) or (not want_buy and v < 0):
                days_cnt += 1
            else:
                break
        return days_cnt

    want_buy = sort_order.lower() != "asc"

    for s in eligible_stocks:
        latest_price = latest_prices[s.stock_id]

        if dimension == "tdcc_major":
            # 千張大股東週增減排行排除 00xxx ETF／債券 ETF，聚焦真實上市櫃個股籌碼流向
            if s.stock_id.startswith("00"):
                continue
            chip = tdcc_map.get(s.stock_id)
            if not chip:
                continue
            # 排除公開收購／合併下市之 100% 單一股東異常暴增（如 6141 柏承 40.48% -> 100.00%）
            if chip.major_ratio_pct >= 99.9 and chip.major_ratio_wow > 20.0:
                continue
            primary_val = chip.major_ratio_wow
            secondary_val = chip.major_ratio_pct
            # 排序鍵：優先依「千張大股東增加(%)」排序，同值時以大戶持股比例決勝
            sort_val = (primary_val, secondary_val if want_buy else -secondary_val)
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": sort_val,
                    "primary_label": "千張增減%",
                    "primary_value": primary_val,
                    "primary_display": f"{primary_val:+.2f}%",
                    "secondary_label": "千張持股",
                    "secondary_value": secondary_val,
                    "secondary_display": f"{secondary_val:.2f}%",
                    "target_tab": "chips",
                }
            )
        elif dimension == "gov_bank_net":
            g = gov_map.get(s.stock_id)
            if not g or abs(g["net_amount_10k"]) < 0.01:
                continue
            amt_10k = float(g["net_amount_10k"])
            est_lots = int(g["net_lots"])
            if est_lots == 0 and latest_price.close > 0:
                est_lots = int(round((amt_10k * 10.0) / latest_price.close))
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": amt_10k,
                    "primary_label": f"官股{period_days}日",
                    "primary_value": amt_10k,
                    "primary_display": _format_gov_amount_10k(amt_10k),
                    "secondary_label": "估算張數",
                    "secondary_value": float(est_lots),
                    "secondary_display": f"約{est_lots:+,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension in ("institutional", "foreign_net", "trust_net"):
            inst_rows = inst_map.get(s.stock_id) or []
            if not inst_rows:
                continue
            f_net = sum(r.foreign_net for r in inst_rows)
            t_net = sum(r.trust_net for r in inst_rows)
            tot_net = sum(r.total_inst_net for r in inst_rows)
            if dimension == "foreign_net":
                val, lbl, sec_lbl, sec_v = f_net, f"外資{period_days}日", "投信", t_net
            elif dimension == "trust_net":
                val, lbl, sec_lbl, sec_v = t_net, f"投信{period_days}日", "外資", f_net
            else:
                val, lbl, sec_lbl, sec_v = tot_net, f"法人{period_days}日", "外資", f_net
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": float(val),
                    "primary_label": lbl,
                    "primary_value": float(val),
                    "primary_display": f"{val:+,d}張",
                    "secondary_label": sec_lbl,
                    "secondary_value": float(sec_v),
                    "secondary_display": f"{sec_v:+,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension in ("foreign_streak", "trust_streak"):
            inst_rows = inst_map.get(s.stock_id) or []
            if not inst_rows:
                continue
            attr = "foreign_net" if dimension == "foreign_streak" else "trust_net"
            streak = _calc_streak(inst_rows, attr, want_buy=want_buy)
            if streak <= 0:
                continue
            cum_net = sum(getattr(r, attr) for r in inst_rows[:streak])
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": float(streak) + abs(cum_net) * 1e-7,
                    "primary_label": "連買天數" if want_buy else "連賣天數",
                    "primary_value": float(streak if want_buy else -streak),
                    "primary_display": f"{streak}天",
                    "secondary_label": "累計",
                    "secondary_value": float(cum_net),
                    "secondary_display": f"{cum_net:+,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension in ("foreign_ratio", "trust_ratio"):
            inst_rows = inst_map.get(s.stock_id) or []
            if not inst_rows or s.issued_shares <= 0:
                continue
            attr = "foreign_net" if dimension == "foreign_ratio" else "trust_net"
            net = sum(getattr(r, attr) for r in inst_rows)
            ratio = round((net / s.issued_shares) * 100.0, 2)
            lbl = "外本比" if dimension == "foreign_ratio" else "投本比"
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": ratio,
                    "primary_label": f"{lbl}({period_days}日)",
                    "primary_value": ratio,
                    "primary_display": f"{ratio:+.2f}%",
                    "secondary_label": "淨買賣",
                    "secondary_value": float(net),
                    "secondary_display": f"{net:+,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension == "foreign_holding":
            if s.foreign_holding_pct <= 0:
                continue
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": s.foreign_holding_pct,
                    "primary_label": "外資持股比",
                    "primary_value": s.foreign_holding_pct,
                    "primary_display": f"{s.foreign_holding_pct:.2f}%",
                    "secondary_label": "股本",
                    "secondary_value": s.capital_billion,
                    "secondary_display": f"{s.capital_billion:.1f}億",
                    "target_tab": "chips",
                }
            )
        elif dimension in ("margin_change", "short_change"):
            inst_rows = inst_map.get(s.stock_id) or []
            if not inst_rows:
                continue
            r0 = inst_rows[0]
            chg = r0.margin_change if dimension == "margin_change" else r0.short_change
            bal = r0.margin_balance if dimension == "margin_change" else r0.short_balance
            lbl = "融資增減" if dimension == "margin_change" else "融券增減"
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": float(chg),
                    "primary_label": lbl,
                    "primary_value": float(chg),
                    "primary_display": f"{chg:+,d}張",
                    "secondary_label": "餘額",
                    "secondary_value": float(bal),
                    "secondary_display": f"{bal:,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension == "day_trade":
            dt_p = day_trade_map.get(s.stock_id) or latest_price
            if dt_p.day_trade_ratio <= 0:
                continue
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": dt_p.day_trade_ratio,
                    "primary_label": "現股當沖率",
                    "primary_value": dt_p.day_trade_ratio,
                    "primary_display": f"{dt_p.day_trade_ratio:.1f}%",
                    "secondary_label": "當沖量",
                    "secondary_value": float(dt_p.day_trade_volume),
                    "secondary_display": f"{dt_p.day_trade_volume:,d}張",
                    "target_tab": "technical",
                }
            )
        elif dimension == "volume_surge":
            avg5 = vol_avg_map.get(s.stock_id, 0.0)
            if avg5 <= 0:
                continue
            mult = round(latest_price.volume / avg5, 2)
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": mult,
                    "primary_label": "5日均量倍數",
                    "primary_value": mult,
                    "primary_display": f"{mult:.1f}倍",
                    "secondary_label": "今量",
                    "secondary_value": float(latest_price.volume),
                    "secondary_display": f"{latest_price.volume:,d}張",
                    "target_tab": "technical",
                }
            )
        elif dimension == "disposition":
            if not s.is_disposition:
                continue
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": latest_price.turnover,
                    "primary_label": "處置股",
                    "primary_value": 100.0,
                    "primary_display": s.disposition_period or "處置中",
                    "secondary_label": "成交量",
                    "secondary_value": float(latest_price.volume),
                    "secondary_display": f"{latest_price.volume:,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension == "attention":
            if not s.is_attention:
                continue
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": latest_price.day_trade_ratio or latest_price.change_pct,
                    "primary_label": "注意股",
                    "primary_value": latest_price.day_trade_ratio,
                    "primary_display": f"當沖 {latest_price.day_trade_ratio:.1f}%" if latest_price.day_trade_ratio > 0 else "注意交易",
                    "secondary_label": "量",
                    "secondary_value": float(latest_price.volume),
                    "secondary_display": f"{latest_price.volume:,d}張",
                    "target_tab": "chips",
                }
            )
        elif dimension == "momentum":
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": latest_price.turnover,
                    "primary_label": "成交金額",
                    "primary_value": latest_price.turnover,
                    "primary_display": f"{latest_price.turnover / 10000:.2f}億",
                    "secondary_label": "當沖比率",
                    "secondary_value": latest_price.day_trade_ratio,
                    "secondary_display": f"{latest_price.day_trade_ratio:.1f}%",
                    "target_tab": "technical",
                }
            )
        else:  # alert_special
            score = (100.0 if s.is_disposition else 0.0) + (50.0 if s.is_attention else 0.0) + latest_price.day_trade_ratio
            badge = "處置股" if s.is_disposition else ("注意股" if s.is_attention else "高當沖")
            candidates.append(
                {
                    "stock": s,
                    "price": latest_price,
                    "sort_key": score,
                    "primary_label": "狀態標記",
                    "primary_value": score,
                    "primary_display": badge,
                    "secondary_label": "當沖率",
                    "secondary_value": latest_price.day_trade_ratio,
                    "secondary_display": f"{latest_price.day_trade_ratio:.1f}%",
                    "target_tab": "chips",
                }
            )

    # 千張大股東週增減排行：當市場已有真實變動標的（>=10 檔）時，過濾掉 0.00% 無變動標的，讓榜首與前 50 名全為真實增持／減持股
    if dimension == "tdcc_major":
        movers = [c for c in candidates if (c["primary_value"] > 0.0001 if want_buy else c["primary_value"] < -0.0001)]
        if len(movers) >= 10:
            candidates = movers

    reverse = True if dimension in ("foreign_streak", "trust_streak") else (sort_order.lower() != "asc")
    candidates.sort(key=lambda x: x["sort_key"], reverse=reverse)
    sliced = candidates[:limit]

    # 批次補上近 12 日收盤價作為初始縮圖基準（前端載入後會再非同步換上當日 5 分即時走勢縮圖）
    spark_by_sid = _build_sparklines_map(db, [c["stock"].stock_id for c in sliced])

    items = [
        RankingItemDTO(
            rank=idx + 1,
            stock_id=c["stock"].stock_id,
            name=c["stock"].name,
            market=c["stock"].market,
            price=c["price"].close,
            prev_close=round(c["price"].close - c["price"].change, 2),
            change=c["price"].change,
            change_pct=c["price"].change_pct,
            volume=c["price"].volume,
            is_attention=c["stock"].is_attention,
            is_disposition=c["stock"].is_disposition,
            primary_label=c["primary_label"],
            primary_value=c["primary_value"],
            primary_display=c["primary_display"],
            secondary_label=c["secondary_label"],
            secondary_value=c["secondary_value"],
            secondary_display=c["secondary_display"],
            target_tab=c["target_tab"],
            sparkline=spark_by_sid.get(c["stock"].stock_id, []),
        )
        for idx, c in enumerate(sliced)
    ]

    is_weekly = dimension == "tdcc_major"
    if is_weekly:
        ref_date = latest_tdcc
    elif dimension == "gov_bank_net" and effective_gov_date:
        ref_date = effective_gov_date
    elif dimension in inst_dims and effective_inst_date:
        ref_date = effective_inst_date
    elif dimension == "day_trade" and effective_dt_date:
        ref_date = effective_dt_date
    else:
        ref_date = latest_trade
    date_label = (
        f"集保週更基準日：{ref_date.isoformat()}" if (is_weekly and ref_date)
        else (f"八大官股日更基準日：{ref_date.isoformat()}" if (dimension == "gov_bank_net" and ref_date)
        else (f"盤後日更基準日：{ref_date.isoformat()}" if ref_date else "尚無資料"))
    )

    dto = RankingResponseDTO(
        market=market,
        dimension=dimension,
        period_days=period_days,
        data_date=ref_date,
        date_label=date_label,
        total_count=len(candidates),
        items=items,
    )
    cache_service.set_json(cache_key, dto.model_dump(mode="json"), ttl_seconds=120)
    return dto


STRATEGY_PRESETS: list[dict] = [
    {
        "id": "thousand_lot_core",
        "name": "千張大戶＋內部人穩定＋外投同買",
        "subtitle": "核心多因子複合模型",
        "description": "千張大戶週增持、董監持股穩定且外資與投信近 5 日合計買超。",
        "is_vip_only": False,
        "tags": ["千張大戶", "董監穩定", "外投連買"],
        "params": StrategyScreenRequest(
            preset_id="thousand_lot_core",
            major_threshold_lots=1000,
            min_major_wow_pct=0.05,
            require_insider_stable=True,
            min_inst_5d_net=500,
            min_foreign_trust_buy_days=2,
        ),
    },
    {
        "id": "major_buy_minor_sell",
        "name": "大戶連買＋散戶連賣",
        "subtitle": "籌碼集中度翻多模型",
        "description": "400 張以上大股東連週加碼，同時 10 張以下小股東持股比例下降。",
        "is_vip_only": False,
        "tags": ["大戶連買", "散戶退場", "籌碼集中"],
        "params": StrategyScreenRequest(
            preset_id="major_buy_minor_sell",
            major_threshold_lots=400,
            min_major_up_weeks=2,
            require_minor_down=True,
        ),
    },
    {
        "id": "main_force_margin",
        "name": "主力融資同步推進策略",
        "subtitle": "波段攻擊動能篩選（VIP）",
        "description": "大戶持股增溫、三大法人 5 日買超且融資餘額順勢增加。",
        "is_vip_only": True,
        "tags": ["VIP進階", "主力融資", "波段攻擊"],
        "params": StrategyScreenRequest(
            preset_id="main_force_margin",
            major_threshold_lots=600,
            min_major_wow_pct=0.1,
            min_inst_5d_net=800,
            require_margin_up=True,
        ),
    },
    {
        "id": "foreign_trust_combo",
        "name": "外資投信連 3 日同買焦點",
        "subtitle": "土洋法人共識策略（VIP）",
        "description": "外資與投信連續至少 3 個交易日同步站在買方，且千張大戶佔比穩定上升。",
        "is_vip_only": True,
        "tags": ["VIP進階", "土洋同買", "法人共識"],
        "params": StrategyScreenRequest(
            preset_id="foreign_trust_combo",
            major_threshold_lots=1000,
            min_major_wow_pct=0.0,
            min_foreign_trust_buy_days=3,
        ),
    },
]


def run_strategy_screen(db: Session, req: StrategyScreenRequest) -> StrategyScreenResponseDTO:
    """多維度策略選股器（批次 SQL 查詢版本）：支援預設策略與自訂交集運算"""
    effective = req
    if req.preset_id:
        for preset in STRATEGY_PRESETS:
            if preset["id"] == req.preset_id:
                base_params: StrategyScreenRequest = preset["params"]
                effective = base_params.model_copy(update={"market": req.market})
                break

    latest_trade, latest_tdcc = get_latest_dates(db)
    query = db.query(Stock)
    if effective.market != "ALL":
        query = query.filter(Stock.market == effective.market)
    stocks = query.all()
    stock_ids = [s.stock_id for s in stocks]

    latest_prices = _batch_latest_prices(db, stock_ids)
    eligible = [
        s for s in stocks
        if (p := latest_prices.get(s.stock_id)) is not None
        and (not effective.exclude_low_volume or p.volume >= effective.min_volume_lots)
    ]
    eligible_ids = [s.stock_id for s in eligible]

    tdcc_map = _batch_tdcc_summaries(db, eligible_ids, major_threshold_lots=effective.major_threshold_lots, weeks=6)
    inst_map, _ = _batch_institutional_recent(db, eligible_ids, period_days=5)
    tdcc_weeks_available = db.query(WeeklyTDCCChip.data_date).distinct().count()
    fund_rows = (
        db.query(Fundamental)
        .filter(Fundamental.stock_id.in_(eligible_ids))
        .order_by(Fundamental.period.desc())
        .all()
        if eligible_ids
        else []
    )
    fund_map: dict[str, Fundamental] = {}
    for f in fund_rows:
        if f.stock_id not in fund_map:
            fund_map[f.stock_id] = f

    matched: list[StrategyMatchedStockDTO] = []

    for s in eligible:
        latest_price = latest_prices[s.stock_id]
        chip = tdcc_map.get(s.stock_id)
        if not chip:
            continue

        inst_5d = inst_map.get(s.stock_id) or []
        inst_5d_net = sum(r.total_inst_net for r in inst_5d)
        margin_5d_chg = sum(r.margin_change for r in inst_5d)

        # 計算外資與投信連續同買天數
        ft_buy_days = 0
        for r in inst_5d:
            if r.foreign_net > 0 and r.trust_net > 0:
                ft_buy_days += 1
            else:
                break

        fund = fund_map.get(s.stock_id)
        insider_pct = fund.insider_holding_pct if fund else 0.0
        insider_chg = fund.insider_change_pct if fund else 0.0

        # 條件交集檢查（若資料庫首次同步尚僅有 1 週 TDCC，改以大戶高持股比例 >= 45% 取代週變動門檻，待下週五滿 2 週自動切換嚴格週增減）
        single_week_tdcc = tdcc_weeks_available < 2
        if single_week_tdcc:
            if chip.major_ratio_pct < 45.0:
                continue
        else:
            if chip.major_ratio_wow < effective.min_major_wow_pct:
                continue
            if chip.consecutive_major_up_weeks < effective.min_major_up_weeks:
                continue
            if effective.require_minor_down and chip.minor_ratio_wow >= 0:
                continue
        if effective.require_insider_stable and insider_chg < -0.5:
            continue
        if insider_pct < effective.min_insider_pct:
            continue
        if inst_5d_net < effective.min_inst_5d_net:
            continue
        if ft_buy_days < effective.min_foreign_trust_buy_days:
            continue
        if effective.require_margin_up and margin_5d_chg <= 0:
            continue

        reasons: list[str] = (
            [f"{effective.major_threshold_lots}張大戶集中 {chip.major_ratio_pct:.1f}%"]
            if single_week_tdcc
            else [f"{effective.major_threshold_lots}張大戶週變動 {chip.major_ratio_wow:+.2f}%"]
        )
        if chip.consecutive_major_up_weeks >= 2:
            reasons.append(f"大戶連 {chip.consecutive_major_up_weeks} 週增持")
        if chip.minor_ratio_wow < 0:
            reasons.append(f"散戶持股減少 {chip.minor_ratio_wow:.2f}%")
        if ft_buy_days >= 2:
            reasons.append(f"外資投信連 {ft_buy_days} 日同買")
        if insider_chg >= 0:
            reasons.append(f"董監持股穩定 ({insider_pct:.1f}%)")

        matched.append(
            StrategyMatchedStockDTO(
                stock_id=s.stock_id,
                name=s.name,
                market=s.market,
                industry=s.industry,
                price=latest_price.close,
                change_pct=latest_price.change_pct,
                volume=latest_price.volume,
                major_ratio_pct=chip.major_ratio_pct,
                major_ratio_wow=chip.major_ratio_wow,
                minor_ratio_wow=chip.minor_ratio_wow,
                inst_5d_net=inst_5d_net,
                foreign_trust_buy_days=ft_buy_days,
                insider_holding_pct=insider_pct,
                matched_reasons=reasons,
            )
        )

    matched.sort(key=lambda x: (x.major_ratio_wow, x.inst_5d_net), reverse=True)

    return StrategyScreenResponseDTO(
        preset_id=effective.preset_id,
        trade_date=latest_trade,
        tdcc_date=latest_tdcc,
        total_matched=len(matched),
        items=matched,
    )


def list_strategy_presets(db: Session) -> list[StrategyPresetDTO]:
    result: list[StrategyPresetDTO] = []
    for preset in STRATEGY_PRESETS:
        screened = run_strategy_screen(db, StrategyScreenRequest(preset_id=preset["id"]))
        result.append(
            StrategyPresetDTO(
                id=preset["id"],
                name=preset["name"],
                subtitle=preset["subtitle"],
                description=preset["description"],
                is_vip_only=preset["is_vip_only"],
                tags=preset["tags"],
                match_count=screened.total_matched,
            )
        )
    return result


_DEMO_BROKER_POOL = [
    ("9268", "凱基-台北"),
    ("8440", "摩根大通"),
    ("1470", "摩根士丹利"),
    ("1440", "美林"),
    ("1590", "花旗環球"),
    ("1650", "新加坡商瑞銀"),
    ("1560", "港商野村"),
    ("1480", "美商高盛"),
    ("9800", "元大總公司"),
    ("981B", "元大-淡水"),
    ("9862", "元大-台中中港"),
    ("9600", "富邦-建國"),
    ("9632", "富邦-內湖"),
    ("9667", "富邦-新莊"),
    ("8880", "國泰-桃園"),
    ("7790", "國票-長城"),
    ("9200", "凱基-竹科"),
    ("5850", "統一-桃園"),
    ("8840", "玉山-桃園"),
    ("9100", "群益金鼎"),
]


def compute_broker_daily_report(db: Session, stock_id: str, days: int = 1) -> dict:
    """
    分點日報（支援 1/3/5/10/20/60/120 日，左右對稱買超 Top10 vs 賣超 Top10）：
    - 若設定 CHIP_FINMIND_TOKEN，自動串接 FinMind `TaiwanStockTradingDailyReport` 真實券商分點日報。
    - 未設定金鑰時，自動呈現多日示範模型並清楚標註資料模式。
    """
    import hashlib
    import random
    from datetime import timedelta
    # pyrefly: ignore[missing-import]
    import httpx
    from config import get_settings
    from models.entities import TrackedBroker

    tracked_codes = {tb.broker_code for tb in db.query(TrackedBroker).all()}
    latest_p = (
        db.query(DailyPrice)
        .filter_by(stock_id=stock_id)
        .order_by(DailyPrice.trade_date.desc())
        .first()
    )
    base_vol = max(300, int(latest_p.volume if latest_p else 1500))
    ref_date = latest_p.trade_date.isoformat() if latest_p else ""

    # 1. 若已設定 FinMind Token，優先抓真實券商分點日報
    settings = get_settings()
    if settings.finmind_token and latest_p:
        try:
            start_d = (latest_p.trade_date - timedelta(days=max(days * 2, 5))).isoformat()
            with httpx.Client(timeout=15.0) as client:
                r = client.get(
                    "https://api.finmindtrade.com/api/v4/data",
                    params={
                        "dataset": "TaiwanStockTradingDailyReport",
                        "data_id": stock_id,
                        "start_date": start_d,
                        "token": settings.finmind_token,
                    },
                )
                if r.status_code == 200 and r.json().get("status") == 200:
                    raw = r.json().get("data") or []
                    if raw:
                        distinct_dates = sorted({x["date"] for x in raw})[-days:]
                        date_set = set(distinct_dates)
                        agg: dict[str, dict] = {}
                        for x in raw:
                            if x["date"] not in date_set:
                                continue
                            code = str(x.get("securities_trader_id") or "")
                            name = str(x.get("securities_trader") or code)
                            net = int(round((float(x.get("buy", 0)) - float(x.get("sell", 0))) / 1000.0))
                            ent = agg.setdefault(code, {"broker_code": code, "broker_name": name, "net_lots": 0, "is_tracked": code in tracked_codes})
                            ent["net_lots"] += net
                        buys = sorted([v for v in agg.values() if v["net_lots"] > 0], key=lambda k: k["net_lots"], reverse=True)[:10]
                        sells = sorted([{"broker_code": v["broker_code"], "broker_name": v["broker_name"], "net_lots": abs(v["net_lots"]), "is_tracked": v["is_tracked"]} for v in agg.values() if v["net_lots"] < 0], key=lambda k: k["net_lots"], reverse=True)[:10]
                        return {
                            "stock_id": stock_id,
                            "days": days,
                            "data_date": distinct_dates[-1],
                            "data_mode": "finmind_live",
                            "note": f"真實券商分點統計（近 {len(distinct_dates)} 個交易日）",
                            "buy_top10": buys,
                            "sell_top10": sells,
                            "total_buy_top10": sum(x["net_lots"] for x in buys),
                            "total_sell_top10": sum(x["net_lots"] for x in sells),
                        }
        except Exception:
            pass

    # 2. 未設金鑰或無資料時：依個股代碼與天數產生穩定示範分點進出
    seed_int = int(hashlib.md5(f"{stock_id}:{days}".encode()).hexdigest()[:8], 16)
    rng = random.Random(seed_int)
    pool = list(_DEMO_BROKER_POOL)
    rng.shuffle(pool)

    scale = (days ** 0.72) * max(0.25, min(6.0, base_vol / 2500.0))
    buy_top10 = []
    sell_top10 = []

    for idx in range(10):
        b_code, b_name = pool[idx]
        net = max(5, int(round(rng.uniform(18, 220) * scale * (1.25 - idx * 0.08))))
        buy_top10.append(
            {
                "broker_code": b_code,
                "broker_name": b_name,
                "net_lots": net,
                "is_tracked": b_code in tracked_codes,
            }
        )
    for idx in range(10):
        s_code, s_name = pool[10 + idx]
        net = max(5, int(round(rng.uniform(16, 210) * scale * (1.25 - idx * 0.08))))
        sell_top10.append(
            {
                "broker_code": s_code,
                "broker_name": s_name,
                "net_lots": net,
                "is_tracked": s_code in tracked_codes,
            }
        )

    buy_top10.sort(key=lambda x: x["net_lots"], reverse=True)
    sell_top10.sort(key=lambda x: x["net_lots"], reverse=True)

    return {
        "stock_id": stock_id,
        "days": days,
        "data_date": ref_date,
        "data_mode": "demo_broker_model",
        "note": "分點明細預留 FinMind／富果 API 金鑰串接，目前以示範模型呈現天數切換與 Top10 結構",
        "buy_top10": buy_top10,
        "sell_top10": sell_top10,
        "total_buy_top10": sum(x["net_lots"] for x in buy_top10),
        "total_sell_top10": sum(x["net_lots"] for x in sell_top10),
    }


def compute_broker_main_force_series(
    db: Session,
    stock_id: str,
    bars: list[dict],
    top_n: int = 3,
) -> dict:
    """
    分點主力聯動序列（支援 Top3 / Top5 / Top10 / Top15 / Top20）：
    對齊日 K 線計算每日 TopN 主力買賣超、1日/20日籌碼集中度與分點買賣家數差。
    """
    import hashlib
    import random

    top_n = top_n if top_n in (3, 5, 10, 15, 20) else 3
    seed_int = int(hashlib.md5(f"mf:{stock_id}:{top_n}".encode()).hexdigest()[:8], 16)
    rng = random.Random(seed_int)

    top_scale = {3: 0.45, 5: 0.62, 10: 0.80, 15: 0.92, 20: 1.0}[top_n]
    cum_net = 0
    cum_diff = 0
    recent_nets: list[int] = []
    recent_vols: list[int] = []
    points: list[dict] = []

    for b in bars:
        vol = max(10, int(b.get("volume", 100)))
        chg_pct = float(b.get("change_pct", 0.0))
        bias = (chg_pct / 100.0) * 1.4
        mf_net = int(round((bias + rng.gauss(0.0, 0.07)) * vol * top_scale))
        conc_1d = round((mf_net / vol) * 100.0, 2)

        recent_nets.append(mf_net)
        recent_vols.append(vol)
        if len(recent_nets) > 20:
            recent_nets.pop(0)
            recent_vols.pop(0)
        tot_20_vol = max(1, sum(recent_vols))
        conc_20d = round((sum(recent_nets) / tot_20_vol) * 100.0, 2)

        # 家數差：負值代表少數大戶買、多數散戶賣（籌碼集中）
        branch_diff = int(round((-mf_net / max(10.0, vol * 0.008)) + rng.gauss(0, 18)))
        cum_net += mf_net
        cum_diff += branch_diff

        points.append(
            {
                **b,
                "mf_net": mf_net,
                "mf_cum": cum_net,
                "conc_1d": conc_1d,
                "conc_20d": conc_20d,
                "branch_diff": branch_diff,
                "branch_diff_cum": cum_diff,
            }
        )

    return {
        "stock_id": stock_id,
        "top_n": top_n,
        "data_mode": "demo_broker_model",
        "cumulative_net": cum_net,
        "cumulative_branch_diff": cum_diff,
        "points": points,
    }


def compute_inst_and_margin_series(db: Session, stock_id: str, bars: list[dict]) -> dict:
    """將真實 K 線與每日三大法人、融資融券、當沖、借券與籌碼分布對齊，供聯動十字標線副圖渲染"""
    stock = db.query(Stock).filter_by(stock_id=stock_id).first()
    fund = (
        db.query(Fundamental)
        .filter_by(stock_id=stock_id)
        .order_by(Fundamental.period.desc())
        .first()
    )
    inst_rows = (
        db.query(DailyInstitutional)
        .filter_by(stock_id=stock_id)
        .order_by(DailyInstitutional.trade_date.asc())
        .all()
    )
    inst_map = {r.trade_date.isoformat(): r for r in inst_rows}

    price_rows = (
        db.query(DailyPrice)
        .filter_by(stock_id=stock_id)
        .order_by(DailyPrice.trade_date.asc())
        .all()
    )
    price_map = {r.trade_date.isoformat(): r for r in price_rows}

    cum_f = 0
    cum_t = 0
    cum_d = 0
    last_m_bal = 0
    last_s_bal = 0
    last_sbl_bal = 0
    points: list[dict] = []

    for b in bars:
        d_key = str(b["time"])[:10]
        r = inst_map.get(d_key)
        pr = price_map.get(d_key)
        f_net = r.foreign_net if r else 0
        t_net = r.trust_net if r else 0
        d_net = r.dealer_net if r else 0
        m_chg = r.margin_change if r else 0
        s_chg = r.short_change if r else 0
        sbl_chg = r.sbl_change if r else 0
        if r and r.margin_balance > 0:
            last_m_bal = r.margin_balance
        if r and r.short_balance > 0:
            last_s_bal = r.short_balance
        if r and r.sbl_balance > 0:
            last_sbl_bal = r.sbl_balance

        cum_f += f_net
        cum_t += t_net
        cum_d += d_net
        ratio_sm = round((last_s_bal / last_m_bal) * 100.0, 2) if last_m_bal > 0 else 0.0

        points.append(
            {
                **b,
                "foreign_net": f_net,
                "trust_net": t_net,
                "dealer_net": d_net,
                "foreign_cum": cum_f,
                "trust_cum": cum_t,
                "dealer_cum": cum_d,
                "margin_balance": last_m_bal,
                "margin_change": m_chg,
                "short_balance": last_s_bal,
                "short_change": s_chg,
                "short_margin_ratio": ratio_sm,
                "day_trade_volume": pr.day_trade_volume if pr else 0,
                "day_trade_ratio": pr.day_trade_ratio if pr else 0.0,
                "day_trade_pnl_10k": pr.day_trade_pnl_10k if pr else 0.0,
                "sbl_balance": last_sbl_bal,
                "sbl_change": sbl_chg,
            }
        )

    # 籌碼分布環形圖統計（對標 IMG_0182；董監持股為公開資訊觀測站月申報，無當日變動）
    total_lots = max(1, stock.issued_shares if stock and stock.issued_shares > 0 else 100000)
    insider_pct = round(fund.insider_holding_pct, 2) if fund else 0.0
    insider_change_pct = round(fund.insider_change_pct, 2) if fund else 0.0
    foreign_pct = round(stock.foreign_holding_pct, 2) if stock else 0.0
    margin_pct = round(min(100.0, (last_m_bal / total_lots) * 100.0), 2)
    last_pt = points[-1] if points else {}
    used_pct = min(100.0, insider_pct + foreign_pct + margin_pct)
    other_pct = round(max(0.0, 100.0 - used_pct), 2)

    distribution = {
        "total_lots": total_lots,
        "trade_date": str(last_pt.get("time", "")),
        "note": "董監持股為公開資訊觀測站每月申報（無當日變動）；因董監可能兼具外資身分，各項佔比合計可能不等於 100%。",
        "slices": [
            {
                "label": "全體董監（月報）",
                "color": "#3b82f6",
                "pct": insider_pct,
                "lots": int(round(total_lots * insider_pct / 100.0)),
                "change_lots": 0,
                "change_text": "月申報",
                "change_pct": insider_change_pct,
            },
            {
                "label": "外資",
                "color": "#a855f7",
                "pct": foreign_pct,
                "lots": int(round(total_lots * foreign_pct / 100.0)),
                "change_lots": int(last_pt.get("foreign_net", 0)),
            },
            {
                "label": "投信（當日動向）",
                "color": "#ec4899",
                "pct": 0.0,
                "lots": 0,
                "change_lots": int(last_pt.get("trust_net", 0)),
            },
            {
                "label": "自營商（當日動向）",
                "color": "#fb923c",
                "pct": 0.0,
                "lots": 0,
                "change_lots": int(last_pt.get("dealer_net", 0)),
            },
            {
                "label": "融資",
                "color": "#facc15",
                "pct": margin_pct,
                "lots": last_m_bal,
                "change_lots": int(last_pt.get("margin_change", 0)),
            },
            {
                "label": "其他流通籌碼",
                "color": "#475569",
                "pct": other_pct,
                "lots": max(0, int(round(total_lots * other_pct / 100.0))),
                "change_lots": 0,
            },
        ],
    }

    return {
        "stock_id": stock_id,
        "cumulative_foreign": cum_f,
        "cumulative_trust": cum_t,
        "cumulative_dealer": cum_d,
        "latest_margin_balance": last_m_bal,
        "latest_short_balance": last_s_bal,
        "latest_sbl_balance": last_sbl_bal,
        "distribution": distribution,
        "points": points,
    }
