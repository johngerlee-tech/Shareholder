from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta
from sqlalchemy.orm import Session

from models.entities import (
    AlertRule,
    BrokerBranchTrade,
    DailyInstitutional,
    DailyPrice,
    Fundamental,
    MarketOverview,
    Stock,
    StockNews,
    TrackedBroker,
    WeeklyTDCCChip,
)

# 20 檔涵蓋上市、上櫃、興櫃之具代表性台股樣本（含不同股本與籌碼型態）
SAMPLE_STOCKS = [
    ("2330", "台積電", "TWSE", "半導體", 2593.0, 1085.0, 1.4, 0.35, False, False, 88.2, 6.2),
    ("2317", "鴻海", "TWSE", "其他電子", 1386.0, 214.5, 1.1, 0.25, False, False, 76.5, 12.4),
    ("2454", "聯發科", "TWSE", "半導體", 160.0, 1340.0, 0.9, 0.28, False, False, 79.4, 8.9),
    ("2382", "廣達", "TWSE", "電腦週邊", 386.0, 312.0, 1.3, 0.32, False, False, 74.1, 16.8),
    ("2603", "長榮", "TWSE", "航運業", 215.0, 228.0, 0.7, 0.20, False, False, 71.8, 22.5),
    ("3231", "緯創", "TWSE", "電腦週邊", 290.0, 118.5, 0.5, 0.12, False, False, 63.2, 11.3),
    ("3017", "奇鋐", "TWSE", "電腦週邊", 38.8, 692.0, 1.8, 0.48, True, False, 69.5, 19.2),
    ("3661", "世芯-KY", "TWSE", "半導體", 8.1, 2860.0, 1.5, 0.40, True, False, 75.0, 14.7),
    ("2308", "台達電", "TWSE", "電子零組件", 259.8, 418.0, 0.6, 0.18, False, False, 82.1, 20.4),
    ("2345", "智邦", "TWSE", "通信網路", 56.0, 648.0, 1.6, 0.42, False, False, 78.3, 15.1),
    ("6669", "緯穎", "TWSE", "電腦週邊", 18.6, 2410.0, 1.2, 0.36, False, False, 84.6, 42.1),
    ("2881", "富邦金", "TWSE", "金融保險", 1366.0, 91.8, 0.3, 0.08, False, False, 81.2, 24.5),
    ("2882", "國泰金", "TWSE", "金融保險", 1467.0, 68.4, -0.2, -0.10, False, False, 79.6, 26.8),
    ("8069", "元太", "TPEx", "光電業", 114.6, 294.5, 1.4, 0.38, False, False, 72.4, 18.6),
    ("3529", "力旺", "TPEx", "半導體", 7.5, 3180.0, 1.1, 0.30, True, True, 70.8, 17.4),
    ("6488", "環球晶", "TPEx", "半導體", 47.8, 452.0, -0.8, -0.26, False, False, 73.1, 51.2),
    ("5274", "信驊", "TPEx", "半導體", 3.8, 4120.0, 1.7, 0.45, True, False, 83.4, 21.8),
    ("3293", "鈊象", "TPEx", "文化創意", 28.2, 986.0, 0.9, 0.24, False, False, 67.2, 13.5),
    ("6789", "采鈺", "TWSE", "半導體", 31.6, 336.0, -0.5, -0.18, False, False, 85.4, 67.3),
    ("7705", "三商餐飲", "EMERGING", "觀光餐旅", 6.6, 82.4, 0.4, 0.15, False, False, 64.8, 56.0),
]

BROKERS = [
    ("9268", "凱基-台北"),
    ("8440", "摩根大通"),
    ("1440", "美林"),
    ("1590", "花旗環球"),
    ("1650", "新加坡商瑞銀"),
    ("9800", "元大總公司"),
    ("9600", "富邦建國"),
    ("9100", "群益金鼎"),
    ("5920", "元富城中"),
    ("7000", "兆豐民生"),
]

# 基準 15 級距權重曲線（總和 100%）
BASE_LEVEL_SHARES_WEIGHTS = {
    1: 0.3,
    2: 2.4,
    3: 2.8,
    4: 1.9,
    5: 1.6,
    6: 2.1,
    7: 1.8,
    8: 1.5,
    9: 3.1,
    10: 3.6,
    11: 4.5,
    12: 3.8,
    13: 3.4,
    14: 3.2,
    15: 64.0,
}


def _trading_days(end_date: date, count: int) -> list[date]:
    days: list[date] = []
    cur = end_date
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    return days


def _weekly_fridays(end_date: date, weeks: int) -> list[date]:
    cur = end_date
    while cur.weekday() != 4:
        cur -= timedelta(days=1)
    fridays = [cur - timedelta(weeks=i) for i in range(weeks)]
    fridays.reverse()
    return fridays


def seed_sample_database(db: Session, force: bool = False) -> dict[str, int]:
    """植入完整且具真實感之台股籌碼、行情、大盤、基本面、分點與新聞樣本資料"""
    if not force and db.query(Stock).count() > 0:
        return {"stocks": db.query(Stock).count(), "seeded": 0}

    # 無論 force 或首次空庫植入，先清掉可能殘留的孤兒紀錄，避免 UniqueConstraint 衝突
    for model in (
        StockNews,
        BrokerBranchTrade,
        Fundamental,
        DailyInstitutional,
        DailyPrice,
        WeeklyTDCCChip,
        MarketOverview,
        AlertRule,
        TrackedBroker,
        Stock,
    ):
        db.query(model).delete()
    db.flush()

    rng = random.Random(20261218)
    anchor_date = date(2026, 12, 18)  # 週五收盤基準日
    trade_days = _trading_days(anchor_date, 60)
    tdcc_fridays = _weekly_fridays(anchor_date, 12)

    # 1. 大盤資訊總覽
    db.add(
        MarketOverview(
            trade_date=anchor_date,
            taiex_close=23482.65,
            taiex_change=198.42,
            taiex_change_pct=0.85,
            taiex_volume_billion=4186.5,
            tpex_close=264.18,
            tpex_change=2.36,
            tpex_change_pct=0.90,
            tpex_volume_billion=1042.8,
            advancing_count=1086,
            declining_count=612,
            unchanged_count=142,
            foreign_net_billion=184.6,
            trust_net_billion=42.8,
            dealer_net_billion=16.2,
            margin_balance_billion=3284.5,
            margin_change_billion=18.4,
            short_balance_lots=296420,
            short_change_lots=4280,
            tx_foreign_oi_net=-31420,
            tx_foreign_oi_change=2680,
            mtx_retail_ratio_pct=-8.45,
        )
    )

    # 2. 預置追蹤券商與到價通知
    db.add_all(
        [
            TrackedBroker(broker_code="9268", broker_name="凱基-台北", note="隔日沖與波段大戶觀察"),
            TrackedBroker(broker_code="8440", broker_name="摩根大通", note="外資半導體主買分點"),
            TrackedBroker(broker_code="9800", broker_name="元大總公司", note="本土長線主力指標"),
        ]
    )
    db.add_all(
        [
            AlertRule(stock_id="2330", stock_name="台積電", alert_type="price_above", threshold_value=1100.0, is_enabled=True),
            AlertRule(stock_id="2454", stock_name="聯發科", alert_type="major_chip_jump", threshold_value=0.5, is_enabled=True),
            AlertRule(stock_id="3017", stock_name="奇鋐", alert_type="price_below", threshold_value=660.0, is_enabled=True),
        ]
    )

    total_tdcc = 0
    total_prices = 0

    for (
        stock_id,
        name,
        market,
        industry,
        capital_b,
        target_close,
        trend_bias,
        chip_drift,
        is_att,
        is_disp,
        base_major_pct,
        insider_pct,
    ) in SAMPLE_STOCKS:
        issued_lots = int(capital_b * 10000)  # 1億元股本 = 10,000張
        db.add(
            Stock(
                stock_id=stock_id,
                name=name,
                market=market,
                industry=industry,
                issued_shares=issued_lots,
                capital_billion=capital_b,
                is_attention=is_att,
                is_disposition=is_disp,
                disposition_period="115/12/18~115/12/25" if is_disp else "",
                foreign_holding_pct=round(max(1.0, min(82.0, base_major_pct * 0.65)), 2),
            )
        )
        # 先 flush 主表 stocks，確保 PostgreSQL 嚴格檢查外鍵時子表插入順序完全正確
        db.flush()

        # 生成 60 日 K 線與三大法人／融資融券
        price_path: list[float] = []
        p = target_close / (1.0 + 0.0022 * trend_bias * 59)
        for i in range(60):
            drift = 0.0022 * trend_bias
            shock = rng.gauss(0, 0.015)
            p = max(10.0, p * (1.0 + drift + shock))
            price_path.append(p)
        # 校準最後一日收盤價貼近 target_close
        scale = target_close / price_path[-1]
        price_path = [round(v * scale, 2) for v in price_path]

        margin_bal = rng.randint(6000, 48000)
        short_bal = rng.randint(400, 4500)
        sbl_bal = rng.randint(800, 12000)
        base_vol = int(max(450, min(65000, capital_b * rng.uniform(18, 85))))
        if market == "EMERGING":
            base_vol = 120  # 測試低流動性篩選（確保低於預設 300 張門檻）

        for idx, d in enumerate(trade_days):
            close_p = price_path[idx]
            prev_p = price_path[idx - 1] if idx > 0 else round(close_p * 0.995, 2)
            change = round(close_p - prev_p, 2)
            change_pct = round((change / prev_p) * 100, 2) if prev_p else 0.0
            open_p = round(prev_p * (1.0 + rng.uniform(-0.008, 0.008)), 2)
            high_p = round(max(open_p, close_p) * (1.0 + rng.uniform(0.002, 0.018)), 2)
            low_p = round(min(open_p, close_p) * (1.0 - rng.uniform(0.002, 0.018)), 2)
            vol = max(80, int(base_vol * rng.uniform(0.65, 1.75)))
            turnover = round((vol * 1000 * close_p) / 10000.0, 2)
            day_trade_ratio = round(rng.uniform(18.0, 58.0) if market != "EMERGING" else 0.0, 1)
            dt_vol = int(round(vol * (day_trade_ratio / 100.0)))
            dt_pnl = round(rng.gauss(trend_bias * 45, 160), 1)

            db.add(
                DailyPrice(
                    stock_id=stock_id,
                    trade_date=d,
                    open=open_p,
                    high=high_p,
                    low=low_p,
                    close=close_p,
                    change=change,
                    change_pct=change_pct,
                    volume=vol,
                    turnover=turnover,
                    day_trade_ratio=day_trade_ratio,
                    day_trade_volume=dt_vol,
                    day_trade_pnl_10k=dt_pnl,
                )
            )
            total_prices += 1

            # 法人連買設計：trend_bias > 1.0 時近 5 天外資投信偏向連買
            is_recent = idx >= 54
            if is_recent and trend_bias >= 1.1:
                f_net = int(rng.uniform(0.04, 0.14) * vol)
                t_net = int(rng.uniform(0.015, 0.06) * vol)
            elif is_recent and trend_bias < 0:
                f_net = -int(rng.uniform(0.03, 0.12) * vol)
                t_net = -int(rng.uniform(0.01, 0.04) * vol)
            else:
                f_net = int(rng.gauss(trend_bias * 0.03, 0.07) * vol)
                t_net = int(rng.gauss(trend_bias * 0.012, 0.025) * vol)
            d_net = int(rng.gauss(0.004 * trend_bias, 0.02) * vol)
            m_chg = int(rng.gauss(trend_bias * 60, 180))
            s_chg = int(rng.gauss(10, 45))
            sbl_chg = int(rng.gauss(-trend_bias * 25, 110))
            margin_bal = max(500, margin_bal + m_chg)
            short_bal = max(50, short_bal + s_chg)
            sbl_bal = max(100, sbl_bal + sbl_chg)

            db.add(
                DailyInstitutional(
                    stock_id=stock_id,
                    trade_date=d,
                    foreign_net=f_net,
                    trust_net=t_net,
                    dealer_net=d_net,
                    total_inst_net=f_net + t_net + d_net,
                    margin_balance=margin_bal,
                    margin_change=m_chg,
                    short_balance=short_bal,
                    short_change=s_chg,
                    sbl_balance=sbl_bal,
                    sbl_change=sbl_chg,
                    foreign_holding_pct=round(max(1.0, min(82.0, base_major_pct * 0.65)), 2),
                )
            )

        # 生成 12 週 15 級距 TDCC 集保資料
        total_shares = issued_lots * 1000
        for w_idx, friday in enumerate(tdcc_fridays):
            # 隨週數累積大戶比例漂移（正值＝大戶吸籌、散戶減少）
            weeks_from_end = len(tdcc_fridays) - 1 - w_idx
            major_ratio_target = max(
                25.0,
                min(92.0, base_major_pct - weeks_from_end * chip_drift + rng.uniform(-0.08, 0.08)),
            )
            # 級距 12~15 為大戶群（>400張），級距 15 約佔大戶群 78%
            l15 = round(major_ratio_target * 0.78, 2)
            l14 = round(major_ratio_target * 0.07, 2)
            l13 = round(major_ratio_target * 0.07, 2)
            l12 = round(major_ratio_target - l15 - l14 - l13, 2)
            rem = max(5.0, 100.0 - (l15 + l14 + l13 + l12))

            low_keys = list(range(1, 12))
            low_base_sum = sum(BASE_LEVEL_SHARES_WEIGHTS[k] for k in low_keys)
            ratios: dict[int, float] = {}
            for k in low_keys:
                ratios[k] = round(rem * (BASE_LEVEL_SHARES_WEIGHTS[k] / low_base_sum), 2)
            ratios[12] = l12
            ratios[13] = l13
            ratios[14] = l14
            ratios[15] = round(100.0 - sum(ratios[k] for k in range(1, 15)), 2)

            # 估算人數
            base_holders = int(max(12000, min(1400000, capital_b * 420)))
            holder_factor = 1.0 - (w_idx * chip_drift * 0.008)
            for lvl in range(1, 16):
                r_pct = max(0.05, ratios[lvl])
                shares = int(total_shares * (r_pct / 100.0))
                if lvl <= 3:
                    holders = max(120, int(base_holders * (r_pct / 15.0) * holder_factor))
                elif lvl <= 11:
                    holders = max(25, int(shares / ((lvl * 15) * 1000)))
                elif lvl < 15:
                    holders = max(5, int(shares / ((400 + (lvl - 12) * 200) * 1000)))
                else:
                    holders = max(8, int(shares / max(2_500_000, total_shares * 0.004)))

                db.add(
                    WeeklyTDCCChip(
                        stock_id=stock_id,
                        data_date=friday,
                        level=lvl,
                        holders=holders,
                        shares=shares,
                        ratio_pct=round(r_pct, 2),
                    )
                )
                total_tdcc += 1

        # 基本面指標
        gm = round(rng.uniform(24.0, 62.0), 1)
        om = round(gm * rng.uniform(0.45, 0.78), 1)
        nm = round(om * rng.uniform(0.72, 0.92), 1)
        roe = round(rng.uniform(12.0, 36.0), 1)
        roa = round(roe * rng.uniform(0.42, 0.68), 1)
        rev_m = round(capital_b * rng.uniform(180.0, 980.0), 1)
        db.add(
            Fundamental(
                stock_id=stock_id,
                period="2026Q3",
                monthly_revenue_million=rev_m,
                revenue_yoy_pct=round(trend_bias * 14.5 + rng.uniform(-5, 18), 1),
                gross_margin_pct=gm,
                operating_margin_pct=om,
                net_margin_pct=nm,
                roe_pct=roe,
                roa_pct=roa,
                eps=round(target_close / rng.uniform(13.0, 26.0), 2),
                pe_ratio=round(rng.uniform(13.0, 26.0), 1),
                insider_holding_pct=insider_pct,
                insider_change_pct=round(0.15 if trend_bias > 0 else -0.35, 2),
            )
        )

        # 券商分點日報（最新交易日買超與賣超分點）
        shuffled = list(BROKERS)
        rng.shuffle(shuffled)
        for b_idx, (b_code, b_name) in enumerate(shuffled):
            if b_idx < 5:
                buy = rng.randint(320, 4800)
                sell = rng.randint(40, int(buy * 0.55))
            else:
                sell = rng.randint(300, 4200)
                buy = rng.randint(30, int(sell * 0.55))
            db.add(
                BrokerBranchTrade(
                    stock_id=stock_id,
                    trade_date=anchor_date,
                    broker_code=b_code,
                    broker_name=b_name,
                    buy_lots=buy,
                    sell_lots=sell,
                    net_lots=buy - sell,
                    avg_price=round(target_close * rng.uniform(0.992, 1.008), 2),
                )
            )

        # 個股財經新聞
        sentiment = "bullish" if trend_bias >= 0.8 else ("bearish" if trend_bias < 0 else "neutral")
        db.add_all(
            [
                StockNews(
                    stock_id=stock_id,
                    title=f"{name}({stock_id})法說釋出正向展望，千張大戶連週增持引市場關注",
                    source="鉅亨網",
                    published_at=datetime(2026, 12, 18, 16, 20),
                    url=f"https://news.example.com/tw/{stock_id}/1",
                    sentiment=sentiment,
                    summary=f"{name} 單月營收動能穩健，外資與投信近五日籌碼同步轉趨積極。",
                ),
                StockNews(
                    stock_id=stock_id,
                    title=f"集保週報出爐：{name} 400張以上大戶持股比例變動解析",
                    source="經濟日報",
                    published_at=datetime(2026, 12, 18, 19, 45),
                    url=f"https://news.example.com/tw/{stock_id}/2",
                    sentiment="neutral",
                    summary=f"最新集保戶股權分散表顯示，{name} 籌碼持續向高張數級距集中，散戶人數呈現緩步收斂。",
                ),
            ]
        )

    db.commit()
    return {"stocks": len(SAMPLE_STOCKS), "prices": total_prices, "tdcc_rows": total_tdcc, "seeded": 1}
