from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# 確保 backend/ 在 sys.path 中且使用獨立暫存目錄 SQLite 資料庫（避免雲端硬碟鎖定延遲）
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_DB_FILE = Path(tempfile.gettempdir()) / "test_chip_shareholder.db"
os.environ["CHIP_DATABASE_URL"] = f"sqlite:///{TEST_DB_FILE.as_posix()}"
os.environ["CHIP_ENABLE_SCHEDULER"] = "false"
os.environ["CHIP_EMAIL_VERIFICATION_REQUIRED"] = "false"

# pyrefly: ignore[missing-import]
import pytest
# pyrefly: ignore[missing-import]
from fastapi.testclient import TestClient

from main import app
from scrapers.tdcc_scraper import parse_tdcc_csv


@pytest.fixture(scope="module")
def client():
    if TEST_DB_FILE.exists():
        TEST_DB_FILE.unlink()
    with TestClient(app) as c:
        yield c
    if TEST_DB_FILE.exists():
        try:
            TEST_DB_FILE.unlink()
        except OSError:
            pass


def test_health_and_seed(client: TestClient):
    head_resp = client.head("/api/v1/health")
    assert head_resp.status_code == 200
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["stock_count"] == 20
    assert data["latest_trade_date"] == "2026-12-18"
    assert data["latest_tdcc_date"] == "2026-12-18"


def test_tdcc_csv_parser_filters_1_to_15():
    sample_csv = "\n".join(
        [
            "資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%",
            "20261218,2330,1,300000,90000000,0.35",
            "20261218,2330,15,1500,20000000000,77.12",
            "20261218,2330,16,0,0,0.00",
            "20261218,2330,17,1500000,25930000000,100.00",
        ]
    )
    rows = parse_tdcc_csv(sample_csv)
    assert len(rows) == 2
    assert {r["level"] for r in rows} == {1, 15}
    assert rows[1]["stock_id"] == "2330"
    assert rows[1]["ratio_pct"] == 77.12


def test_dynamic_threshold_monotonic(client: TestClient):
    r400 = client.get("/api/v1/stocks/2330/chips?major_threshold_lots=400").json()
    r600 = client.get("/api/v1/stocks/2330/chips?major_threshold_lots=600").json()
    r1000 = client.get("/api/v1/stocks/2330/chips?major_threshold_lots=1000").json()

    assert len(r1000["levels"]) == 15
    assert r400["summary"]["major_ratio_pct"] >= r600["summary"]["major_ratio_pct"]
    assert r600["summary"]["major_ratio_pct"] >= r1000["summary"]["major_ratio_pct"]
    assert r400["summary"]["major_ratio_pct"] > r1000["summary"]["major_ratio_pct"]


def test_aligned_chart_time_series(client: TestClient):
    resp = client.get("/api/v1/stocks/2330/charts/aligned?major_threshold_lots=1000&days=30")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["points"]) == 30
    assert body["key_levels"]["support_price"] <= body["key_levels"]["resistance_price"]
    # 確認每一根日 K 線皆對齊到週集保大戶持股比例
    assert all(p["major_ratio_pct"] is not None for p in body["points"])
    assert body["points"][-1]["ma5"] is not None
    assert body["points"][-1]["ma20"] is not None


def test_market_overview_and_rankings(client: TestClient):
    ov = client.get("/api/v1/market/overview")
    assert ov.status_code == 200
    assert ov.json()["taiex_close"] > 20000

    # 測試集保大股東週更排行 + 排除低量（應濾掉成交量 240 張的興櫃 7705）
    r_tdcc = client.get("/api/v1/rankings?market=ALL&dimension=tdcc_major&exclude_low_volume=true")
    assert r_tdcc.status_code == 200
    data = r_tdcc.json()
    assert "集保週更基準日" in data["date_label"]
    assert all(item["stock_id"] != "7705" for item in data["items"])

    # 測試法人籌碼日更（5日與20日）
    r_inst = client.get("/api/v1/rankings?market=TPEx&dimension=institutional&period_days=5")
    assert r_inst.status_code == 200
    assert all(item["market"] == "TPEx" for item in r_inst.json()["items"])
    assert "盤後日更基準日" in r_inst.json()["date_label"]

    # 測試警示與特殊籌碼
    r_alert = client.get("/api/v1/rankings?dimension=alert_special")
    assert r_alert.status_code == 200
    assert r_alert.json()["items"][0]["primary_display"] == "處置股"


def test_strategy_presets_and_custom_screen(client: TestClient):
    presets = client.get("/api/v1/strategies/presets")
    assert presets.status_code == 200
    assert len(presets.json()) == 4

    screen = client.post(
        "/api/v1/strategies/screen",
        json={"preset_id": "thousand_lot_core", "market": "ALL"},
    )
    assert screen.status_code == 200
    assert screen.json()["total_matched"] >= 1


def test_alerts_brokers_and_apns(client: TestClient):
    # APNs 註冊
    reg = client.post(
        "/api/v1/devices/apns",
        json={"device_token": "test-ios-token-001", "weekly_tdcc_push": True},
    )
    assert reg.status_code == 200

    # 未登入不可存取個人警示與追蹤分點（帳號隔離防護）
    assert client.get("/api/v1/alerts").status_code == 401
    assert client.get("/api/v1/tracked-brokers").status_code == 401

    # 註冊登入取得會員憑證
    u_reg = client.post(
        "/api/v1/auth/register",
        json={"email": "alerts_owner@example.com", "password": "password123", "accepted_disclaimer": True},
    )
    assert u_reg.status_code == 200
    hdrs = {"Authorization": f"Bearer {u_reg.json()['access_token']}"}

    # 建立一定會觸發的到價通知（台積電收盤 1085 >= 1000）
    created = client.post(
        "/api/v1/alerts",
        headers=hdrs,
        json={"stock_id": "2330", "alert_type": "price_above", "threshold_value": 1000.0},
    )
    assert created.status_code == 200
    alert_id = created.json()["id"]

    eval_res = client.post("/api/v1/alerts/evaluate", headers=hdrs)
    assert eval_res.status_code == 200
    assert eval_res.json()["triggered_count"] >= 1

    del_res = client.delete(f"/api/v1/alerts/{alert_id}", headers=hdrs)
    assert del_res.status_code == 200

    # 追蹤券商分點 CRUD
    b_res = client.post(
        "/api/v1/tracked-brokers",
        headers=hdrs,
        json={"broker_code": "1470", "broker_name": "台灣摩根士丹利", "note": "外資重點分點"},
    )
    assert b_res.status_code == 200
    bid = b_res.json()["id"]
    assert client.delete(f"/api/v1/tracked-brokers/{bid}", headers=hdrs).status_code == 200


def test_render_cloud_readiness(client: TestClient, monkeypatch):
    from config import Settings, get_settings

    # 1. 根路徑健康回應（避免 Render 預設首頁 404）
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["docs"] == "/docs"

    # 2. PostgreSQL URL 自動相容 Render 的 postgres:// 與 postgresql://
    s1 = Settings(database_url="postgres://u:p@host:5432/db")
    assert s1.resolved_database_url == "postgresql+psycopg://u:p@host:5432/db"
    s2 = Settings(database_url="postgresql://u:p@host:5432/db")
    assert s2.resolved_database_url == "postgresql+psycopg://u:p@host:5432/db"

    # 3. ETL 端點安全金鑰驗證
    monkeypatch.setenv("CHIP_ETL_SECRET", "super-secret-token")
    get_settings.cache_clear()
    try:
        denied = client.post("/api/v1/etl/run?source=seed")
        assert denied.status_code == 401
        allowed = client.post(
            "/api/v1/etl/run?source=seed",
            headers={"X-ETL-Token": "super-secret-token"},
        )
        assert allowed.status_code == 200
    finally:
        monkeypatch.delenv("CHIP_ETL_SECRET", raising=False)
        get_settings.cache_clear()


def test_postgres_strict_fk_and_bigint_columns():
    # pyrefly: ignore[missing-import]
    from sqlalchemy import BigInteger, text
    from database import SessionLocal
    from models.entities import DailyPrice, Stock, WeeklyTDCCChip
    from seed_data import seed_sample_database

    # 驗證高股數欄位皆為 BigInteger（防止 PostgreSQL INT4 21.47 億溢位）
    assert isinstance(WeeklyTDCCChip.__table__.c.shares.type, BigInteger)
    assert isinstance(Stock.__table__.c.issued_shares.type, BigInteger)
    assert isinstance(DailyPrice.__table__.c.volume.type, BigInteger)

    # 在 SQLite 強制啟用外鍵檢查（模擬 PostgreSQL 嚴格 FK 行為）重跑 seed
    db = SessionLocal()
    try:
        db.execute(text("PRAGMA foreign_keys=ON"))
        stats = seed_sample_database(db, force=True)
        assert stats["stocks"] == 20
        assert stats["tdcc_rows"] > 0
    finally:
        db.close()


def test_iphone_pwa_endpoints(client: TestClient):
    # 手機瀏覽器開根網址自動導向 /app
    browser_root = client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert browser_root.status_code in (302, 307)
    assert browser_root.headers["location"] == "/app"

    # PWA 主頁、Manifest、charts.js 與 Apple PNG 圖示
    page = client.get("/app")
    assert page.status_code == 200
    assert "apple-mobile-web-app-capable" in page.text
    assert "籌碼追追追" in page.text

    charts_js = client.get("/app/charts.js")
    assert charts_js.status_code == 200
    assert "mountLinkedKLineChart" in charts_js.text

    manifest = client.get("/app/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["display"] == "standalone"
    assert manifest.json()["name"] == "籌碼追追追"

    icon = client.get("/app/icons/apple-touch-icon.png")
    assert icon.status_code == 200
    assert icon.content.startswith(b"\x89PNG")


def test_twse_rwd_mi_index_and_market_overview_parser():
    from datetime import date
    from database import SessionLocal
    from models.entities import DailyPrice, MarketOverview
    from scrapers.twse_tpex_scraper import sync_market_overview, sync_twse_daily_prices

    sample_mi = {
        "stat": "OK",
        "date": "20261221",
        "tables": [
            {
                "title": "115年12月21日 價格指數(臺灣證券交易所)",
                "fields": ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)"],
                "data": [
                    ["發行量加權股價指數", "39,520.69", "<p style ='color:red'>+</p>", "1,083.31", "2.82", ""]
                ],
            },
            {
                "title": "115年12月21日 大盤統計資訊",
                "fields": ["成交統計", "成交金額(元)", "成交股數(股)", "成交筆數"],
                "data": [
                    ["1.一般股票", "689,426,269,220", "4,305,582,884", "2,904,565"],
                    ["總計", "750,200,000,000", "7,500,000,000", "3,600,000"],
                ],
            },
            {
                "title": "漲跌證券數合計",
                "fields": ["類型", "整體市場", "股票"],
                "data": [
                    ["上漲(漲停)", "7,833(104)", "868(28)"],
                    ["下跌(跌停)", "3,740(158)", "157(0)"],
                    ["持平", "694", "57"],
                ],
            },
            {
                "title": "115年12月21日 每日收盤行情",
                "fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌(+/-)", "漲跌價差"],
                "data": [
                    ["2330", "台積電", "28,841,692", "84,807", "62,875,317,915", "2,160.00", "2,200.00", "2,145.00", "2,195.00", "<p style= color:red>+</p>", "70.00"]
                ],
            },
        ],
    }
    sample_bfi = {
        "data": [
            ["自營商(自行買賣)", "0", "0", "7,507,574,917"],
            ["自營商(避險)", "0", "0", "2,274,397,894"],
            ["投信", "0", "0", "4,180,039,564"],
            ["外資及陸資(不含外資自營商)", "0", "0", "50,558,666,200"],
        ]
    }
    sample_tpex = [{"Date": "20261221", "Close": "304.80", "Change": "4.64"}]

    db = SessionLocal()
    try:
        res = sync_market_overview(db, mi_index_payload=sample_mi, bfi82u_payload=sample_bfi, tpex_index_payload=sample_tpex)
        assert res["taiex_close"] == 39520.69
        assert res["tpex_close"] == 304.80

        ov = db.query(MarketOverview).filter_by(trade_date=date(2026, 12, 21)).first()
        assert ov is not None
        assert ov.advancing_count == 868
        assert ov.declining_count == 157
        assert ov.foreign_net_billion == 505.59

        cnt = sync_twse_daily_prices(db, mi_index_override=sample_mi)
        assert cnt == 1
        p = db.query(DailyPrice).filter_by(stock_id="2330", trade_date=date(2026, 12, 21)).first()
        assert p is not None and p.close == 2195.0 and p.change == 70.0
    finally:
        db.close()


def test_phase1_indicators_rss_brokers_and_6x6_thresholds(client: TestClient):
    from services.indicators import enrich_kline_bars, resample_ohlcv
    from services.realtime_and_news import parse_google_news_rss

    # 1. 技術指標 (MA/KD/MACD) 與週線重採樣
    bars = [
        {"time": f"2026-10-{d:02d}", "open": 100 + d, "high": 102 + d, "low": 99 + d, "close": 101 + d, "volume": 1000 + d * 10}
        for d in range(1, 31)
    ]
    enriched = enrich_kline_bars(bars)
    assert len(enriched) == 30
    assert enriched[-1]["ma5"] is not None
    assert enriched[-1]["ma20"] is not None
    assert enriched[-1]["k"] is not None and 0 <= enriched[-1]["k"] <= 100
    assert enriched[-1]["d"] is not None
    weekly = resample_ohlcv(bars, "1wk")
    assert 4 <= len(weekly) <= 6

    # 2. Google News 台灣財經 RSS 解析
    sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>台積電11月營收創高 - 鉅亨網</title>
        <link>https://news.cnyes.com/news/id/12345</link>
        <pubDate>Mon, 21 Dec 2026 03:23:02 GMT</pubDate>
        <source>鉅亨網</source>
      </item>
    </channel></rss>""".encode("utf-8")
    parsed_news = parse_google_news_rss(sample_xml, limit=5)
    assert len(parsed_news) == 1
    assert parsed_news[0]["source"] == "鉅亨網"
    assert parsed_news[0]["category"] == "營收"
    assert parsed_news[0]["published_at"].startswith("2026/12/21")

    # 3. 6x6 大/小股東張數彈性門檻（100~1000 / 10~100）
    c100 = client.get("/api/v1/stocks/2330/chips?major_threshold_lots=100&minor_threshold_lots=50").json()
    c1000 = client.get("/api/v1/stocks/2330/chips?major_threshold_lots=1000&minor_threshold_lots=10").json()
    assert c100["summary"]["major_ratio_pct"] > c1000["summary"]["major_ratio_pct"]
    assert c100["summary"]["minor_ratio_pct"] > c1000["summary"]["minor_ratio_pct"]

    # 4. 分點日報（真實富邦／國泰 DJ 免費來源，零假數據）＋ 分點主力（未設付費金鑰誠實回傳 unavailable）
    rep = client.get("/api/v1/stocks/2330/brokers/report?days=20")
    assert rep.status_code == 200
    rep_body = rep.json()
    assert rep_body["data_mode"] in ("dj_live", "finmind_live", "unavailable")
    assert rep_body["data_mode"] != "demo_broker_model"
    if rep_body["data_mode"] in ("dj_live", "finmind_live"):
        assert len(rep_body["buy_top10"]) > 0
        assert len(rep_body["sell_top10"]) > 0

    mf = client.get("/api/v1/stocks/2330/brokers/main-force?top_n=5&days=30")
    assert mf.status_code == 200
    assert mf.json()["top_n"] == 5
    assert mf.json()["data_mode"] in ("finmind_live", "unavailable")
    assert mf.json()["data_mode"] != "demo_broker_model"

    # 5. 三大法人＋資券聯動序列
    cs = client.get("/api/v1/stocks/2330/chips-series?days=30")
    assert cs.status_code == 200
    assert len(cs.json()["points"]) > 0
    assert "short_margin_ratio" in cs.json()["points"][-1]
    assert "day_trade_ratio" in cs.json()["points"][-1]
    assert "sbl_balance" in cs.json()["points"][-1]
    assert len(cs.json()["distribution"]["slices"]) >= 5


def test_phase2_scrapers_and_new_ranking_dimensions(client: TestClient):
    from database import SessionLocal
    from models.entities import DailyInstitutional, DailyPrice, Stock
    from scrapers.phase2_scraper import (
        sync_twse_day_trading,
        sync_twse_foreign_holdings,
        sync_twse_margin_trading,
        sync_twse_sbl,
        sync_warnings_and_dispositions,
    )

    db = SessionLocal()
    try:
        # 驗證 MI_MARGN 解析（融資融券＋大盤信用統計）
        m_cnt = sync_twse_margin_trading(
            db,
            payload_override={
                "stat": "OK",
                "date": "20261221",
                "tables": [
                    {
                        "data": [
                            ["融資(交易單位)", "0", "0", "0", "8,474,049", "8,464,746"],
                            ["融券(交易單位)", "0", "0", "0", "187,983", "192,975"],
                            ["融資金額(仟元)", "0", "0", "0", "421,972,224", "424,005,710"],
                        ]
                    },
                    {
                        "data": [
                            ["2330", "台積電", "100", "50", "0", "25,000", "25,400", "999999", "0", "0", "0", "1,200", "1,260"]
                        ]
                    },
                ],
            },
        )
        assert m_cnt == 1

        # 驗證 TWTB4U 現股當沖張數／比率／損益
        dt_cnt = sync_twse_day_trading(
            db,
            payload_override={
                "stat": "OK",
                "date": "20261221",
                "tables": [
                    {"data": []},
                    {"data": [["2330", "台積電", "", "5,000,000", "10,900,000,000", "10,950,000,000"]]},
                ],
            },
        )
        assert dt_cnt == 1
        from datetime import date as _d
        p = db.query(DailyPrice).filter_by(stock_id="2330", trade_date=_d(2026, 12, 21)).first()
        assert p is not None and p.day_trade_volume == 5000 and p.day_trade_pnl_10k == 5000.0

        # 驗證 TWT93U 借券賣出餘額
        sbl_cnt = sync_twse_sbl(
            db,
            payload_override={
                "stat": "OK",
                "date": "20261221",
                "data": [["2330", "台積電", "0", "0", "0", "0", "0", "0", "10,000,000", "500,000", "0", "0", "10,500,000"]],
            },
        )
        assert sbl_cnt == 1
        inst = db.query(DailyInstitutional).filter_by(stock_id="2330", trade_date=_d(2026, 12, 21)).first()
        assert inst is not None and inst.sbl_balance == 10500 and inst.sbl_change == 500

        # 驗證 MI_QFIIS 外資持股比與發行股本
        q_cnt = sync_twse_foreign_holdings(
            db,
            payload_override={
                "stat": "OK",
                "date": "20261221",
                "data": [["2330", "台積電", "TW0002330008", "25,932,000,000", "0", "0", 25.0, 74.12]],
            },
        )
        assert q_cnt == 1
        st = db.query(Stock).filter_by(stock_id="2330").first()
        assert st is not None and st.foreign_holding_pct == 74.12

        # 驗證注意／處置公告解析
        w_res = sync_warnings_and_dispositions(
            db,
            twse_notice_override=[{"Code": "3017"}],
            twse_punish_override=[],
            tpex_warning_override=[],
            tpex_disposal_override=[{"SecuritiesCompanyCode": "3529", "DispositionPeriod": "1151222~1151229"}],
        )
        assert w_res["attention_count"] == 1 and w_res["disposition_count"] == 1
    finally:
        db.close()

    # 驗證全部 Phase 2 新挖寶區排行維度 API 回傳 200
    for dim in (
        "foreign_net",
        "trust_net",
        "foreign_streak",
        "trust_streak",
        "foreign_ratio",
        "trust_ratio",
        "foreign_holding",
        "margin_change",
        "short_change",
        "day_trade",
        "volume_surge",
        "disposition",
        "attention",
    ):
        resp = client.get(f"/api/v1/rankings?dimension={dim}&period_days=5")
        assert resp.status_code == 200, f"Dimension {dim} failed"


def test_phase3_fundamentals_revenue_earnings_dividends(client: TestClient):
    # 1. 月營收與年營收雙軸資料
    rev_m = client.get("/api/v1/stocks/2330/fundamentals/revenue?mode=month")
    assert rev_m.status_code == 200
    assert len(rev_m.json()["points"]) >= 6
    assert len(rev_m.json()["table"]) >= 1

    rev_y = client.get("/api/v1/stocks/2330/fundamentals/revenue?mode=year")
    assert rev_y.status_code == 200
    assert len(rev_y.json()["points"]) >= 2

    # 2. 獲利 EPS／三率雙軸與跨年度 Q1~Q4 比較表
    earn_q = client.get("/api/v1/stocks/2330/fundamentals/earnings?mode=quarter")
    assert earn_q.status_code == 200
    ebody = earn_q.json()
    assert len(ebody["points"]) >= 4
    assert len(ebody["cross_year_table"]) == 4

    earn_y = client.get("/api/v1/stocks/2330/fundamentals/earnings?mode=year")
    assert earn_y.status_code == 200
    assert len(earn_y.json()["points"]) >= 2

    # 3. 歷年股利與現金殖利率雙軸資料
    div = client.get("/api/v1/stocks/2330/fundamentals/dividends")
    assert div.status_code == 200
    assert len(div.json()["points"]) >= 3
    assert len(div.json()["table"]) >= 3


def test_realtime_batch_quotes_and_purge_demo_seed(client: TestClient):
    from datetime import date
    from database import SessionLocal
    from models.entities import DailyPrice
    from services.history_sync import purge_demo_seed_data

    # 1. 驗證 TWSE MIS 批次即時報價端點（大盤 + 個股）
    bq = client.get("/api/v1/quotes/batch?ids=2330,6218")
    assert bq.status_code == 200
    bdata = bq.json()
    assert "is_market_open" in bdata
    assert "quotes" in bdata

    # 2. 驗證 K 線端點改走真實資料庫路線（不卡 Yahoo）
    kl = client.get("/api/v1/stocks/2330/kline?interval=1d&limit=30")
    assert kl.status_code == 200
    assert kl.json()["source"] == "finmind_db"
    assert len(kl.json()["bars"]) >= 20

    # 3. 驗證假種子自動清理只移除 2026-12-18 以前模擬資料，保留之後的真實交易日
    db = SessionLocal()
    try:
        res = purge_demo_seed_data(db, only_if_detected=True)
        assert res["purged"] == 1
        # 2026-12-18 模擬值已清掉，2026-12-21 真實資料仍保留
        assert db.query(DailyPrice).filter_by(stock_id="2330", trade_date=date(2026, 12, 18)).first() is None
        assert db.query(DailyPrice).filter_by(stock_id="2330", trade_date=date(2026, 12, 21)).first() is not None
    finally:
        db.close()


def test_twse_stock_day_fallback_parser_and_tdcc_level_map():
    from services.history_sync import _FINMIND_TDCC_LEVEL_MAP, fetch_twse_stock_day_fallback

    sample_payloads = [
        {
            "stat": "OK",
            "data": [
                ["115/12/21", "28,841,692", "62,875,317,915", "2,160.00", "2,200.00", "2,145.00", "2,195.00", "+70.00", "84,807", ""],
                ["115/12/22", "23,705,444", "51,144,747,147", "2,165.00", "2,180.00", "2,135.00", "2,145.00", "-50.00", "82,779", ""],
            ],
        }
    ]
    bars = fetch_twse_stock_day_fallback("2330", payloads_override=sample_payloads)
    assert len(bars) == 2
    assert bars[0]["date"] == "2026-12-21" and bars[0]["close"] == 2195.0
    assert bars[1]["date"] == "2026-12-22" and bars[1]["close"] == 2145.0 and bars[1]["spread"] == -50.0
    assert len(_FINMIND_TDCC_LEVEL_MAP) == 15
    assert _FINMIND_TDCC_LEVEL_MAP["more than 1,000,001"] == 15


def test_cnyes_parser_numeric_search_and_full_ma60(client: TestClient):
    from services.history_sync import fetch_cnyes_chart_bars
    from services.realtime_and_news import _resample_intraday_minutes

    # 1. Cnyes 反序回傳解析（需自動反轉為由舊到新並計算 spread）
    sample_cnyes = {
        "data": {
            "s": "ok",
            "t": [1797917400, 1797917100, 1797916800],  # 13:30, 13:25, 13:20 (降冪)
            "o": [147.5, 147.0, 146.5],
            "h": [148.5, 147.5, 147.0],
            "l": [147.0, 146.5, 146.0],
            "c": [148.0, 147.5, 147.0],
            "v": [500, 300, 200],
        }
    }
    bars = fetch_cnyes_chart_bars("8069", resolution="5", payload_override=sample_cnyes)
    assert len(bars) == 3
    assert bars[0]["close"] == 147.0 and bars[-1]["close"] == 148.0
    assert bars[-1]["spread"] == 0.5

    # 2. 5分K聚合為15分K
    bars_15m = _resample_intraday_minutes(bars, 15)
    assert len(bars_15m) >= 1 and bars_15m[-1]["volume"] >= 500

    # 3. 純數字搜尋精準比對（只出現涵蓋該數字之股票代碼且精準符合排第一）
    res = client.get("/api/v1/stocks?q=2330")
    assert res.status_code == 200
    ids = [x["stock_id"] for x in res.json()]
    assert ids == ["2330"]

    # 4. 元太(8069)日K回補與全圖60MA檢查（確保至少補齊 >160 根且顯示 100 根時第 1 根就有 60MA）
    kl = client.get("/api/v1/stocks/8069/kline?interval=1d&limit=100")
    assert kl.status_code == 200
    kbars = kl.json()["bars"]
    assert len(kbars) >= 60
    assert kbars[0]["ma60"] is not None and kbars[-1]["ma60"] is not None


def test_tpex_inst_margin_tdcc_bulk_and_complete_date_filter(client: TestClient):
    from datetime import date
    from database import SessionLocal
    from models.entities import DailyInstitutional, Stock
    from scrapers.tdcc_scraper import sync_tdcc_weekly_data
    from scrapers.twse_tpex_scraper import sync_tpex_institutional, sync_tpex_margin_trading
    from services.cache import cache_service
    from services.chip_engine import _batch_institutional_recent

    db = SessionLocal()
    try:
        # 1. 上櫃三大法人與融資融券同步解析（使用樣本庫既有的 8069 元太）
        inst_cnt = sync_tpex_institutional(
            db,
            payload_override=[
                {
                    "Date": "1151223",
                    "SecuritiesCompanyCode": "8069",
                    "ForeignInvestorsInclude MainlandAreaInvestors-Difference": "1500000",
                    "SecuritiesInvestmentTrustCompanies-Difference": "300000",
                    "Dealers-Difference": "-100000",
                    "TotalDifference": "1700000",
                }
            ],
        )
        assert inst_cnt == 1
        rec = db.query(DailyInstitutional).filter_by(stock_id="8069", trade_date=date(2026, 12, 23)).first()
        assert rec is not None and rec.foreign_net == 1500 and rec.trust_net == 300 and rec.total_inst_net == 1700

        m_cnt = sync_tpex_margin_trading(
            db,
            payload_override=[
                {
                    "Date": "1151223",
                    "SecuritiesCompanyCode": "8069",
                    "MarginPurchaseBalancePreviousDay": "10000",
                    "MarginPurchaseBalance": "10450",
                    "ShortSaleBalancePreviousDay": "500",
                    "ShortSaleBalance": "460",
                }
            ],
        )
        assert m_cnt == 1
        db.refresh(rec)
        assert rec.margin_balance == 10450 and rec.margin_change == 450 and rec.short_change == -40

        # 2. TDCC 批次 upsert 測試
        csv_text = "\n".join(
            [
                "資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%",
                "20261225,8069,1,12000,5000000,1.25",
                "20261225,8069,15,120,650000000,68.40",
            ]
        )
        assert sync_tdcc_weekly_data(db, csv_override=csv_text) == 2

        # 3. 完整交易日過濾測試：模擬完整日有 60 筆，但新的一天只有 1 筆零星回補 -> 1日排行自動跳過不完整日期！
        dummy_ids = [f"T{i:03d}" for i in range(60)]
        for sid in dummy_ids:
            if not db.query(Stock).filter_by(stock_id=sid).first():
                db.add(Stock(stock_id=sid, name=sid, market="TWSE", industry="測試"))
        db.flush()
        for sid in dummy_ids:
            db.add(DailyInstitutional(stock_id=sid, trade_date=date(2026, 12, 24), foreign_net=100, total_inst_net=100))
        db.add(DailyInstitutional(stock_id="T000", trade_date=date(2026, 12, 25), foreign_net=999, total_inst_net=999))
        db.commit()

        grouped, used_d = _batch_institutional_recent(db, dummy_ids, period_days=1)
        assert used_d == date(2026, 12, 24)
        assert len(grouped) == 60
        cache_service.clear()
    finally:
        db.close()

    # 4. 驗證前端 app.js 已宣告 stocksMap、免橫滑排行分類與策略 2 欄網格
    app_js = client.get("/app/app.js").text
    assert "const stocksMap = {};" in app_js
    assert "RANKING_CATEGORIES" in app_js
    assert "strategy-grid" in app_js
    assert "tabRenderSeq" in app_js


def test_route1_official_scrapers_and_route2_push_swipe_charts(client: TestClient):
    from database import SessionLocal
    from models.entities import MarketOverview, Stock
    from scrapers.route1_official_scraper import (
        sync_official_fundamentals,
        sync_taifex_futures_chips,
        sync_tpex_emerging_prices,
    )
    from services.chip_engine import build_stock_summary

    db = SessionLocal()
    try:
        # 1. 期交所台指期外資未平倉 + 散戶小台多空比解析
        tfx = sync_taifex_futures_chips(
            db,
            inst_override=[
                {"Date": "20261223", "ContractCode": "臺股期貨", "Item": "外資及陸資", "OpenInterest(Net)": "-42500", "TradingVolume(Net)": "1200"},
                {"Date": "20261223", "ContractCode": "小型臺指期貨", "Item": "自營商", "OpenInterest(Net)": "-5000"},
                {"Date": "20261223", "ContractCode": "小型臺指期貨", "Item": "投信", "OpenInterest(Net)": "-100"},
                {"Date": "20261223", "ContractCode": "小型臺指期貨", "Item": "外資及陸資", "OpenInterest(Net)": "1100"},
            ],
            daily_override=[
                {"Date": "20261223", "Contract": "MTX", "ContractMonth(Week)": "202701", "TradingSession": "一般", "OpenInterest": "20000"},
                {"Date": "20261223", "Contract": "MTX", "ContractMonth(Week)": "202701/202702", "TradingSession": "一般", "OpenInterest": "9999"},
            ],
        )
        assert tfx["tx_foreign_oi_net"] == -42500
        assert tfx["mtx_retail_net"] == 4000
        assert tfx["mtx_retail_ratio_pct"] == 20.0
        ov = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()
        assert ov is not None and ov.tx_foreign_oi_net == -42500 and ov.mtx_retail_ratio_pct == 20.0

        # 2. 櫃買中心興櫃行情同步
        emg = sync_tpex_emerging_prices(
            db,
            payload_override=[
                {
                    "Date": "1151223",
                    "SecuritiesCompanyCode": "7899",
                    "CompanyName": "測試興櫃",
                    "PreviousAveragePrice": "50.0",
                    "Highest": "55.0",
                    "Lowest": "49.5",
                    "Average": "52.0",
                    "LatestPrice": "54.0",
                    "TransactionVolume": "600000",
                }
            ],
        )
        assert emg == 1
        st_emg = db.query(Stock).filter_by(stock_id="7899").first()
        assert st_emg is not None and st_emg.market == "EMERGING"

        # 3. 全市場官方基本面同步（月營收 / 三率 / ROE / ROA / EPS / PE / 董監持股）
        f_res = sync_official_fundamentals(
            db,
            twse_rev_override=[{"公司代號": "2330", "產業別": "半導體業", "營業收入-當月營收": "300000000", "營業收入-去年同月增減(%)": "35.2"}],
            tpex_rev_override=[],
            twse_inc_override=[{"年度": "115", "季別": "3", "公司代號": "2330", "營業收入": "2000000000", "營業毛利（毛損）淨額": "1200000000", "營業利益（損失）": "1000000000", "本期淨利（淨損）": "900000000", "基本每股盈餘（元）": "34.7"}],
            tpex_inc_override=[],
            twse_bs_override=[{"公司代號": "2330", "資產總計": "6000000000", "權益總計": "4000000000", "股本": "259320000"}],
            tpex_bs_override=[],
            twse_eps_override=[],
            tpex_eps_override=[],
            twse_pe_override=[{"Code": "2330", "PEratio": "22.5"}],
            tpex_pe_override=[],
            twse_ins_override=[{"公司代號": "2330", "職稱": "董事本人", "姓名": "行政院國發基金", "目前持股": "1680000000", "選任時持股 ": "1650000000"}],
            tpex_ins_override=[],
        )
        assert f_res["updated"] >= 1
        s2330 = db.query(Stock).filter_by(stock_id="2330").first()
        summ = build_stock_summary(db, s2330)
        assert summ.fundamental is not None
        assert summ.fundamental.gross_margin_pct == 60.0
        assert summ.fundamental.roe_pct == 30.0
        assert summ.fundamental.roa_pct == 20.0
        assert summ.fundamental.pe_ratio == 22.5
        assert summ.fundamental.insider_holding_pct > 6.0
    finally:
        db.close()

    # 4. 路線 2 測試推播端點（需登入認證） + 前端自選左滑、Telegram/WebPush、270分分時軸與 K 線縮放平移
    assert client.post("/api/v1/alerts/test-push", json={"title": "測試", "body": "OK"}).status_code == 401
    login_owner = client.post(
        "/api/v1/auth/login",
        json={"email": "alerts_owner@example.com", "password": "password123"},
    )
    owner_hdrs = {"Authorization": f"Bearer {login_owner.json()['access_token']}"}
    tp = client.post("/api/v1/alerts/test-push", headers=owner_hdrs, json={"title": "測試", "body": "OK"})
    assert tp.status_code == 200 and "configured_channels" in tp.json()

    app_js = client.get("/app/app.js").text
    charts_js = client.get("/app/charts.js").text
    assert "swipe-row" in app_js and "push-tg-token" in app_js and "alerts/test-push" in app_js
    assert "timeToTradingRatio" in charts_js and "kl-pan-left" in charts_js and "chart-zoom-bar" in charts_js


def test_auth_register_login_google_free_plan_and_watchlist_sync(client: TestClient):
    from database import SessionLocal
    # pyrefly: ignore[missing-import]
    from services.auth_service import login_with_google_id_token

    # 1. 認證設定端點
    cfg = client.get("/api/v1/auth/config")
    assert cfg.status_code == 200
    assert cfg.json()["default_plan"] == "free"
    assert cfg.json()["vip_commerce_enabled"] is False

    # 2. 首次 Email 註冊 -> 預設一律免費版 (free, is_vip=False)，未勾選免責同意書必拒
    no_disc = client.post(
        "/api/v1/auth/register",
        json={"email": "investor@example.com", "password": "secret123", "display_name": "波段大戶"},
    )
    assert no_disc.status_code == 400
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "investor@example.com", "password": "secret123", "display_name": "波段大戶", "accepted_disclaimer": True},
    )
    assert reg.status_code == 200
    body = reg.json()
    token = body["access_token"]
    assert body["user"]["plan"] == "free"
    assert body["user"]["is_vip"] is False
    assert body["user"]["display_name"] == "波段大戶"

    # 重複註冊阻擋 (409)
    dup = client.post(
        "/api/v1/auth/register",
        json={"email": "investor@example.com", "password": "secret123", "accepted_disclaimer": True},
    )
    assert dup.status_code == 409

    # 3. Email 登入 + /auth/me 驗證
    login = client.post("/api/v1/auth/login", json={"email": "investor@example.com", "password": "secret123"})
    assert login.status_code == 200
    assert login.json()["user"]["plan"] == "free"

    bad = client.post("/api/v1/auth/login", json={"email": "investor@example.com", "password": "wrongpass"})
    assert bad.status_code == 401

    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["user"]["email"] == "investor@example.com"

    # 4. 雲端自選同步：免費版預設僅唯讀 5 檔台股權值股，嘗試編輯／自建自選股一律回 403
    free_wl_denied = client.put(
        "/api/v1/auth/watchlist",
        headers={"Authorization": f"Bearer {token}"},
        json={"groups": [{"id": "g1", "name": "核心", "stockIds": ["2330"]}]},
    )
    assert free_wl_denied.status_code == 403
    assert "權值股" in free_wl_denied.json()["detail"]

    # 個人偏好設定（大股東門檻／主題）仍可獨立保存至該登入帳號
    pref_ok = client.put(
        "/api/v1/auth/preferences",
        headers={"Authorization": f"Bearer {token}"},
        json={"preferences": {"theme": "light", "thresholds": {"2330": {"major": 600, "minor": 10}}}},
    )
    assert pref_ok.status_code == 200
    me_after = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["user"]
    assert me_after["preferences"]["theme"] == "light"
    assert me_after["preferences"]["thresholds"]["2330"]["major"] == 600

    # 5. Google 帳號首次登入 -> 自動建立帳號且預設為免費版 (free)
    db = SessionLocal()
    try:
        g_res = login_with_google_id_token(
            db,
            id_token="mock-token",
            tokeninfo_override={
                "sub": "google-sub-999888",
                "email": "googleuser@gmail.com",
                "email_verified": "true",
                "name": "Google看盤手",
                "picture": "https://example.com/a.png",
            },
        )
        assert g_res["user"]["auth_provider"] == "google"
        assert g_res["user"]["plan"] == "free"
        assert g_res["user"]["is_vip"] is False
    finally:
        db.close()

    # 6. 確認前端已載入 Google Identity Services 與註冊登入彈窗
    idx_html = client.get("/app").text
    app_js = client.get("/app/app.js").text
    assert "accounts.google.com/gsi/client" in idx_html
    assert "openAuthModal" in app_js and "/auth/register" in app_js and "/auth/google" in app_js


def test_super_admin_console_vip_approval_and_dynamic_permissions(client: TestClient):
    # 1. 一般會員登入後嘗試存取管理後台 API -> 必須嚴格拒絕 (403)
    normal = client.post("/api/v1/auth/login", json={"email": "investor@example.com", "password": "secret123"}).json()
    normal_token = normal["access_token"]
    normal_uid = normal["user"]["id"]
    assert normal["user"]["is_super_admin"] is False
    assert normal["user"]["approval_status"] == "pending"

    assert client.get("/api/v1/admin/users", headers={"Authorization": f"Bearer {normal_token}"}).status_code == 403
    assert client.get("/api/v1/admin/permissions", headers={"Authorization": f"Bearer {normal_token}"}).status_code == 403
    assert client.post(
        f"/api/v1/admin/users/{normal_uid}/approve-vip",
        headers={"Authorization": f"Bearer {normal_token}"},
    ).status_code == 403

    # 2. 超級總管 johngerlee@gmail.com 註冊並取得總管憑證
    admin_reg = client.post(
        "/api/v1/auth/register",
        json={"email": "johngerlee@gmail.com", "password": "admin-password-123", "display_name": "超級總管", "accepted_disclaimer": True},
    )
    assert admin_reg.status_code == 200
    admin_body = admin_reg.json()
    admin_token = admin_body["access_token"]
    assert admin_body["user"]["is_super_admin"] is True
    assert admin_body["user"]["is_vip"] is True

    # 3. 總管查詢會員清單，看到待審批一般會員
    ulist = client.get("/api/v1/admin/users", headers={"Authorization": f"Bearer {admin_token}"})
    assert ulist.status_code == 200
    assert ulist.json()["stats"]["total_users"] >= 2
    assert any(u["email"] == "investor@example.com" and u["approval_status"] == "pending" for u in ulist.json()["items"])

    # 4. 總管一鍵審批一般會員於免商用繳費下升級 VIP
    up = client.post(
        f"/api/v1/admin/users/{normal_uid}/approve-vip",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"admin_note": "親友團特批免繳費 VIP"},
    )
    assert up.status_code == 200
    up_user = up.json()["user"]
    assert up_user["plan"] == "vip"
    assert up_user["is_vip"] is True
    assert up_user["vip_source"] == "admin_approved"
    assert up_user["vip_approved_by"] == "johngerlee@gmail.com"
    assert up_user["admin_note"] == "親友團特批免繳費 VIP"

    # 5. 一般會員升 VIP 後立即解鎖無限自選群組（3 組通過）
    me_vip = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {normal_token}"}).json()["user"]
    assert me_vip["is_vip"] is True and me_vip["vip_source"] == "admin_approved"
    wl3 = client.put(
        "/api/v1/auth/watchlist",
        headers={"Authorization": f"Bearer {normal_token}"},
        json={"groups": [{"id": "g1"}, {"id": "g2"}, {"id": "g3"}]},
    )
    assert wl3.status_code == 200

    # 6. 總管調整回免費版 + 設定後台免費會員開放權限（即時分時/K線預設 True，自選群組上限改為 4）
    rev = client.post(f"/api/v1/admin/users/{normal_uid}/revoke-vip", headers={"Authorization": f"Bearer {admin_token}"})
    assert rev.status_code == 200 and rev.json()["user"]["plan"] == "free"

    p_get = client.get("/api/v1/admin/permissions", headers={"Authorization": f"Bearer {admin_token}"})
    assert p_get.status_code == 200
    assert p_get.json()["free_permissions"]["free_intraday_kline"] is True

    p_put = client.put(
        "/api/v1/admin/permissions",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"free_intraday_kline": True, "free_vip_strategies": True, "free_watchlist_editable": True, "free_watchlist_max_groups": 4},
    )
    assert p_put.status_code == 200
    assert p_put.json()["free_permissions"]["free_watchlist_editable"] is True
    assert p_put.json()["free_permissions"]["free_watchlist_max_groups"] == 4
    assert p_put.json()["free_permissions"]["free_vip_strategies"] is True

    # 確認 /auth/config 即時同步後台權限，且總管開放後免費會員可儲存 4 組自選群組
    cfg = client.get("/api/v1/auth/config").json()
    assert cfg["free_permissions"]["free_intraday_kline"] is True
    assert cfg["free_permissions"]["free_watchlist_editable"] is True
    assert cfg["free_permissions"]["free_watchlist_max_groups"] == 4
    wl4 = client.put(
        "/api/v1/auth/watchlist",
        headers={"Authorization": f"Bearer {normal_token}"},
        json={"groups": [{"id": "g1"}, {"id": "g2"}, {"id": "g3"}, {"id": "g4"}]},
    )
    assert wl4.status_code == 200

    # 恢復預設關閉免費版編輯自選股，確保後續測試維持預設唯讀五檔權值股政策
    assert client.put(
        "/api/v1/admin/permissions",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"free_watchlist_editable": False},
    ).status_code == 200

    # 7. 驗證獨立 /admin 頁面可存取（帶 no-store）且主 App index.html 不含管理後台入口
    adm_page = client.get("/admin")
    assert adm_page.status_code == 200
    assert "no-store" in adm_page.headers.get("cache-control", "")
    assert "johngerlee@gmail.com" in adm_page.text
    assert "免費會員開放權限設定" in adm_page.text
    app_html = client.get("/app").text
    assert "/admin" not in app_html


def test_tdcc_major_ranking_sparklines_and_exclude_etf(client: TestClient):
    # 1. 千張大股東週更排行：回傳 prev_close、sparkline、且排除 00xxx ETF
    r = client.get("/api/v1/rankings?market=ALL&dimension=tdcc_major&limit=50")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) > 0
    assert all(not it["stock_id"].startswith("00") for it in items)
    assert items[0]["primary_label"] == "千張增減%"
    assert items[0]["prev_close"] > 0
    assert len(items[0]["sparkline"]) >= 2

    # 2. 批次即時分時走勢縮圖 API (/api/v1/quotes/sparklines)
    sp = client.get("/api/v1/quotes/sparklines?ids=2330,8069")
    assert sp.status_code == 200
    assert "sparklines" in sp.json()
    assert len(sp.json()["sparklines"].get("2330", [])) >= 4

    # 3. 確認前端排行版面已含即時走勢縮圖欄與千張增加%表頭
    app_js = client.get("/app/app.js").text
    assert "col-spark" in app_js and "loadLiveSparklines" in app_js and "千張增加%" in app_js


def test_institutional_precision_gov_bank_and_major_broker_rankings(client: TestClient, monkeypatch):
    from datetime import date
    from database import SessionLocal
    from models.entities import DailyInstitutional
    # pyrefly: ignore[missing-import]
    from scrapers.gov_major_scraper import (
        parse_dj_ranking_html,
        parse_histock_broker8_html,
        sync_gov_bank_day,
    )
    from scrapers.twse_tpex_scraper import (
        _shares_to_lots,
        sync_tpex_institutional_by_date,
        sync_twse_institutional,
    )
    from services.cache import cache_service

    # 1. 驗證四捨五入張數精度與 TWSE T86 外資合計（含外資自營商）
    assert _shares_to_lots(28484706) == 28485
    assert _shares_to_lots(-3410843) == -3411
    assert _shares_to_lots(-3410200) == -3410

    db = SessionLocal()
    try:
        twse_mock = {
            "date": "20261223",
            "stat": "OK",
            "data": [
                [
                    "2330", "台積電",
                    "12,000,000", "15,400,000", "-3,410,400",
                    "500,000", "0", "500,000",
                    "383,272", "450,000", "-66,728",
                    "437,845", "0", "0", "0", "0", "0", "0",
                    "-2,539,283",
                ]
            ],
        }
        assert sync_twse_institutional(db, trade_date=date(2026, 12, 23), payload_override=twse_mock) == 1
        rec_2330 = db.query(DailyInstitutional).filter_by(stock_id="2330", trade_date=date(2026, 12, 23)).first()
        assert rec_2330 is not None
        assert rec_2330.foreign_net == -2910  # (-3,410,400 + 500,000) / 1000 = -2910.4 -> -2910
        assert rec_2330.trust_net == -67

        # 2. 驗證櫃買中心 24 欄歷史法人解析（sync_tpex_institutional_by_date）
        tpex_mock = {
            "tables": [
                {
                    "date": "115/12/23",
                    "data": [
                        [
                            "8069", "元太",
                            "2,000,000", "1,000,000", "1,000,000",
                            "0", "0", "0",
                            "2,000,000", "1,000,000", "1,234,600",
                            "500,000", "100,000", "400,700",
                            "0", "0", "0", "0", "0", "0",
                            "0", "0", "-50,400", "1,584,900",
                        ]
                    ],
                }
            ]
        }
        assert sync_tpex_institutional_by_date(db, trade_date=date(2026, 12, 23), payload_override=tpex_mock) == 1
        rec_8069 = db.query(DailyInstitutional).filter_by(stock_id="8069", trade_date=date(2026, 12, 23)).first()
        assert rec_8069 is not None
        assert rec_8069.foreign_net == 1235
        assert rec_8069.trust_net == 401
        assert rec_8069.dealer_net == -50
        assert rec_8069.total_inst_net == 1585

        # 3. 驗證八大官股 HTML 解析、2 日累計排行（gov_bank_net）與金額／估算張數
        from models.entities import DailyPrice
        if not db.query(DailyPrice).filter_by(stock_id="2317", trade_date=date(2026, 12, 23)).first():
            db.add(
                DailyPrice(
                    stock_id="2317",
                    trade_date=date(2026, 12, 23),
                    open=220.0,
                    high=222.0,
                    low=218.0,
                    close=219.5,
                    change=-1.5,
                    change_pct=-0.68,
                    volume=29000,
                    turnover=636550.0,
                )
            )
            db.commit()
        sample_gov_d1 = """
        <ul class="stock-list">
          <li onclick='goUrl("2330");' title="2026-12-23 八大公股行庫合計買超 Top.1 : 台積電 (2330) 合計：598,904萬元"><span class="w20">1</span><span class="w100">台積電</span><span class="w70">598,904</span></li>
          <li onclick='goUrl("2317");' title="2026-12-23 八大公股行庫合計賣超 Top.1 : 鴻海 (2317) 合計：-50,277萬元"><span class="w20">1</span><span class="w100">鴻海</span><span class="w70">-50,277</span></li>
        </ul>
        """
        sample_gov_d2 = """
        <ul class="stock-list">
          <li onclick='goUrl("2330");' title="2026-12-22 八大公股行庫合計買超 Top.1 : 台積電 (2330) 合計：230,187萬元"><span class="w20">1</span><span class="w100">台積電</span><span class="w70">230,187</span></li>
        </ul>
        """
        d_parsed, parsed_items = parse_histock_broker8_html(sample_gov_d1)
        assert d_parsed == date(2026, 12, 23) and len(parsed_items) == 2
        assert sync_gov_bank_day(db, trade_date=date(2026, 12, 23), html_override=sample_gov_d1) == (date(2026, 12, 23), 2)
        assert sync_gov_bank_day(db, trade_date=date(2026, 12, 22), html_override=sample_gov_d2) == (date(2026, 12, 22), 1)
    finally:
        db.close()

    cache_service.clear()
    g1 = client.get("/api/v1/rankings?market=ALL&dimension=gov_bank_net&period_days=1&sort_order=desc")
    g5 = client.get("/api/v1/rankings?market=ALL&dimension=gov_bank_net&period_days=5&sort_order=desc")
    g_sell = client.get("/api/v1/rankings?market=ALL&dimension=gov_bank_net&period_days=1&sort_order=asc")
    assert g1.status_code == 200 and g5.status_code == 200 and g_sell.status_code == 200
    assert g1.json()["items"][0]["stock_id"] == "2330"
    assert g1.json()["items"][0]["primary_value"] == 598904.0
    assert "億" in g1.json()["items"][0]["primary_display"]
    assert g5.json()["items"][0]["primary_value"] == 829091.0  # 598,904 + 230,187
    assert g_sell.json()["items"][0]["stock_id"] == "2317"

    # 4. 驗證精誠 JustData 主力買賣超 HTML 解析與 major_broker_net API 排行（並自動過濾 ETF／債券 ETF）
    dj_html = """
    <div>日期：12/23</div>
    <table>
      <tr><td>1</td><td><a href="javascript:Link2Stk('00937B')">00937B 群益ESG投等債20+</a></td><td>15.8</td><td>+0.1</td><td>+0.60%</td><td>50,000</td><td>10,000</td><td>40,000</td></tr>
      <tr><td>2</td><td><a href="javascript:Link2Stk('0050')">0050 元大台灣50</a></td><td>195.0</td><td>+2.0</td><td>+1.03%</td><td>45,000</td><td>15,000</td><td>30,000</td></tr>
      <tr><td>3</td><td><a href="javascript:Link2Stk('2330')">2330 台積電</a></td><td>1,085.0</td><td>+15.0</td><td>+1.40%</td><td>25,178</td><td>11,875</td><td>13,303</td></tr>
      <tr><td>4</td><td><a href="javascript:Link2Stk('2454')">2454 聯發科</a></td><td>1,350.0</td><td>+20.0</td><td>+1.50%</td><td>14,990</td><td>4,972</td><td>10,018</td></tr>
    </table>
    """
    dj_dt, dj_rows = parse_dj_ranking_html(dj_html, default_year=2026)
    assert dj_dt == date(2026, 12, 23) and len(dj_rows) == 4 and dj_rows[2]["net_lots"] == 13303

    monkeypatch.setattr(
        "services.chip_engine.fetch_dj_ranking",
        lambda kind="major", market="ALL", period_days=1, sort_order="desc": (
            date(2026, 12, 23),
            [{**r, "market": "TWSE"} for r in dj_rows],
        ),
    )
    cache_service.clear()
    mj = client.get("/api/v1/rankings?market=ALL&dimension=major_broker_net&period_days=5&sort_order=desc")
    assert mj.status_code == 200
    mj_items = mj.json()["items"]
    assert len(mj_items) == 2
    assert all(not it["stock_id"].startswith("0") and len(it["stock_id"]) == 4 for it in mj_items)
    assert mj_items[0]["stock_id"] == "2330" and mj_items[0]["primary_value"] == 13303.0
    assert mj_items[0]["primary_label"] == "主力5日"

    # 5. 確認 PWA 前端已移除「三大法人」排行頁籤，並加入官股買賣超、主力買賣超與 1/3/5/10/20 日
    app_js = client.get("/app/app.js").text
    assert '["institutional"' not in app_js
    assert '["gov_bank_net", "官股買賣超"' in app_js
    assert '["major_broker_net", "主力買賣超"' in app_js
    assert "[1, 3, 5, 10, 20]" in app_js


def test_norway_tdcc_1000_cnyes_realtime_market_intraday_and_watchlist_v16(client: TestClient):
    from datetime import date
    from database import SessionLocal
    from models.entities import WeeklyTDCCChip
    from scrapers.tdcc_scraper import parse_norway_tdcc_1000_html, sync_tdcc_major_history_from_norway
    from services.realtime_and_news import fetch_cnyes_batch_quotes

    # 1. 神秘金字塔全市場 >1000張 HTML 解析與補齊驗證
    sample_norway = """
    <table>
      <tr><td>編號</td><td>股票</td><td>類別</td><td>(%)差異</td><td>2026 1218</td><td>1211</td><td>1204</td></tr>
      <tr><td>1</td><td><a href="StockHolders.aspx?stock=2330">2330 台積電</a></td><td>半導體</td><td>+6.93</td><td>+6.93 86.82</td><td>+0.10 79.89</td><td>-0.05 79.79</td></tr>
      <tr><td>2</td><td><a href="StockHolders.aspx?stock=8069">8069 元太</a></td><td>光電</td><td>+2.50</td><td>+2.50 55.20</td><td>+0.20 52.70</td><td>+0.10 52.50</td></tr>
    </table>
    """
    wk_dates, recs = parse_norway_tdcc_1000_html(sample_norway, default_year=2026)
    assert wk_dates[:2] == [date(2026, 12, 18), date(2026, 12, 11)]
    assert len(recs) == 2 and recs[0]["stock_id"] == "2330" and recs[0]["latest_wow"] == 6.93

    db = SessionLocal()
    try:
        db.query(WeeklyTDCCChip).filter(
            WeeklyTDCCChip.stock_id == "2330",
            WeeklyTDCCChip.data_date == date(2026, 12, 11),
            WeeklyTDCCChip.level == 15,
        ).delete()
        db.commit()
        synced = sync_tdcc_major_history_from_norway(db, weeks=2, html_override=sample_norway)
        assert synced >= 1
        prev_row = db.query(WeeklyTDCCChip).filter_by(stock_id="2330", data_date=date(2026, 12, 11), level=15).first()
        assert prev_row is not None and abs(prev_row.ratio_pct - 79.89) < 0.01

        # 驗證本機壓縮基準檔（27 KB，全市場 1,983 檔）秒補不靠外網且精準寫入
        from scrapers.tdcc_scraper import sync_tdcc_major_history_from_bundle
        db.query(WeeklyTDCCChip).filter(
            WeeklyTDCCChip.stock_id == "2330",
            WeeklyTDCCChip.data_date == date(2026, 12, 11),
            WeeklyTDCCChip.level == 15,
        ).delete()
        db.commit()
        assert sync_tdcc_major_history_from_bundle(db, weeks=6) >= 1
        b_row = db.query(WeeklyTDCCChip).filter_by(stock_id="2330", data_date=date(2026, 12, 11), level=15).first()
        assert b_row is not None and abs(b_row.ratio_pct - 84.15) < 0.05

        # 驗證集保官方 qryStock HTML 解析與 1~15 級距覆寫補全（大戶＋散戶皆有真實值）
        from scrapers.tdcc_scraper import parse_tdcc_qrystock_html, sync_tdcc_stock_history_official
        sample_qrystock = """
        <table>
          <tr><td>1</td><td>1-999</td><td>17,190</td><td>304,572</td><td>0.41</td></tr>
          <tr><td>2</td><td>1,000-5,000</td><td>4,339</td><td>8,082,894</td><td>11.01</td></tr>
          <tr><td>3</td><td>5,001-10,000</td><td>600</td><td>3,900,000</td><td>5.36</td></tr>
          <tr><td>15</td><td>1,000,001以上</td><td>4</td><td>26,624,000</td><td>36.29</td></tr>
          <tr><td>16</td><td>合 計</td><td>22,566</td><td>73,348,460</td><td>100.00</td></tr>
        </table>
        """
        q_levels = parse_tdcc_qrystock_html(sample_qrystock)
        assert len(q_levels) == 4 and q_levels[-1]["level"] == 15 and q_levels[-1]["ratio_pct"] == 36.29
        override_rows = [{"stock_id": "2330", "data_date": date(2026, 12, 11), **item} for item in q_levels]
        assert sync_tdcc_stock_history_official(db, "2330", rows_override=override_rows) >= 3
        lvl1 = db.query(WeeklyTDCCChip).filter_by(stock_id="2330", data_date=date(2026, 12, 11), level=1).first()
        lvl15 = db.query(WeeklyTDCCChip).filter_by(stock_id="2330", data_date=date(2026, 12, 11), level=15).first()
        assert lvl1 is not None and lvl1.ratio_pct == 0.41 and lvl15.holders == 4
    finally:
        db.close()

    # 2. 鉅亨網即時批次報價解析（加權＋櫃買＋個股含成交金額億元）
    cnyes_mock = {
        "statusCode": 200,
        "data": [
            {"0": "TWS:TSE01:INDEX", "6": 38040.02, "11": 768.89, "56": 2.06, "12": 38215.63, "13": 37460.48, "19": 37460.48, "21": 37271.13, "200013": 7991929, "200067": 5.88294e11, "200007": 1798090405, "200009": "集中市場加權指數"},
            {"0": "TWS:OTC01:INDEX", "6": 290.22, "11": 0.28, "56": 0.10, "12": 293.91, "13": 286.76, "19": 290.96, "21": 289.94, "200013": 1336051, "200067": 1.41468e11, "200007": 1798090380, "200009": "櫃買市場加權指數"},
            {"0": "TWS:2330:STOCK", "200010": "2330", "6": 2120.0, "11": 55.0, "56": 2.66, "12": 2140.0, "13": 2095.0, "19": 2100.0, "21": 2065.0, "200013": 14879, "200007": 1798090200, "200009": "台積電"},
        ],
    }
    parsed_live = fetch_cnyes_batch_quotes(["2330"], payload_override=cnyes_mock)
    assert parsed_live["taiex"]["price"] == 38040.02 and parsed_live["taiex"]["volume_billion"] == 5882.9
    assert parsed_live["tpex"]["price"] == 290.22 and parsed_live["tpex"]["volume_billion"] == 1414.7
    assert parsed_live["quotes"]["2330"]["price"] == 2120.0 and parsed_live["quotes"]["2330"]["volume"] == 14879

    # 3. 驗證大盤即時分時 API（加權／櫃買）與 no-store 標頭
    for idx_name in ("TAIEX", "TPEx"):
        rm = client.get(f"/api/v1/market/intraday?index={idx_name}")
        assert rm.status_code == 200
        assert "no-store" in rm.headers.get("cache-control", "")
        body = rm.json()
        assert body["index"] == idx_name
        assert body["quote"]["price"] > 0 and len(body["points"]) >= 2

    rov = client.get("/api/v1/market/overview")
    assert rov.status_code == 200 and "no-store" in rov.headers.get("cache-control", "")

    # 4. 確認 PWA v16 前端：紅綠分界走勢縮圖、迷你日K棒、移除自選大戶/散戶列、圖形化大盤彈窗與背景不中斷輪詢
    app_js = client.get("/app/app.js").text
    assert "sp-up-" in app_js and "sp-dn-" in app_js
    assert "renderMiniKBarSVG" in app_js
    assert "wl-table-header" in app_js and "wl-row-inner" in app_js
    assert "大戶(&gt;" not in app_js
    assert "/market/intraday?index=" in app_js and "mkt-bi-pos" in app_js
    assert 'cache: "no-store"' in app_js and "pageshow" in app_js

    # 5. 確認註冊／Google 登入之投資風險免責同意書（前端強制勾選＋後端拒絕 accepted_disclaimer=False）
    assert "投資風險免責同意書" in app_js and "auth-agree-disclaimer" in app_js and "自負投資盈虧責任" in app_js
    rej_reg = client.post(
        "/api/v1/auth/register",
        json={"email": "noagree@example.com", "password": "password123", "accepted_disclaimer": False},
    )
    assert rej_reg.status_code == 400 and "免責同意書" in rej_reg.json()["detail"]
    rej_g = client.post("/api/v1/auth/google", json={"id_token": "dummy", "accepted_disclaimer": False})
    assert rej_g.status_code == 400 and "免責同意書" in rej_g.json()["detail"]


def test_board_insider_dedup_and_dividend_yield_eps_accuracy(client: TestClient):
    """
    驗證：
    1. 董監持股依公開資訊觀測站「全體董監事」口徑去重（杜絕法人佔多席董事／兼列大股東造成 2x-3x 灌水，並排除經理人）
    2. 歷年殖利率依「所屬盈餘年度」歸戶，改以「除息前一日收盤價」計算，並帶入年度每股盈餘 EPS
    """
    from database import SessionLocal
    from models.entities import Fundamental, Stock
    from scrapers.route1_official_scraper import aggregate_board_insider_holdings, sync_official_fundamentals
    from services.chip_engine import compute_inst_and_margin_series
    from services.fundamentals_service import fetch_dividend_series

    # 1. 模擬瑞祺電通 6416 真實 TWSE t187ap11_L（樺漢科技重複 3 筆 + 經理人多筆重複）
    mock_twse_ins = [
        {"公司代號": "6416", "職稱": "董事長本人", "姓名": "朱復銓", "目前持股": "50000", "選任時持股 ": "50000"},
        {"公司代號": "6416", "職稱": "董事本人", "姓名": "樺漢科技股份有限公司", "目前持股": "20000000", "選任時持股 ": "20000000"},
        {"公司代號": "6416", "職稱": "董事之法人代表人", "姓名": "樓朝宗", "目前持股": "0", "選任時持股 ": "0"},
        {"公司代號": "6416", "職稱": "董事本人", "姓名": "樺漢科技股份有限公司", "目前持股": "20000000", "選任時持股 ": "20000000"},
        {"公司代號": "6416", "職稱": "董事本人", "姓名": "洪德富", "目前持股": "188446", "選任時持股 ": "188446"},
        {"公司代號": "6416", "職稱": "總經理本人", "姓名": "洪德富", "目前持股": "188446", "選任時持股 ": "0"},
        {"公司代號": "6416", "職稱": "副總經理本人", "姓名": "黃慧青", "目前持股": "216272", "選任時持股 ": "0"},
        {"公司代號": "6416", "職稱": "大股東本人", "姓名": "樺漢科技股份有限公司", "目前持股": "20000000", "選任時持股 ": "0"},
    ]
    agg = aggregate_board_insider_holdings(mock_twse_ins)
    assert agg["6416"] == (20_238_446, 20_238_446)

    db = SessionLocal()
    try:
        st = db.query(Stock).filter_by(stock_id="6416").first()
        if not st:
            st = Stock(stock_id="6416", name="瑞祺電通", market="TWSE", industry="通信網路業", capital_billion=7.33, issued_shares=73348)
            db.add(st)
            db.commit()
        else:
            st.issued_shares = 73348
            db.commit()

        # 先塞入舊版錯誤的 84.1% 紀錄，確認同步會自動覆寫修正
        old_f = db.query(Fundamental).filter_by(stock_id="6416", period="2026Q3").first()
        if not old_f:
            db.add(Fundamental(stock_id="6416", period="2026Q3", insider_holding_pct=84.1, insider_change_pct=20.0))
        else:
            old_f.insider_holding_pct = 84.1
            old_f.insider_change_pct = 20.0
        db.commit()

        sync_official_fundamentals(
            db,
            twse_rev_override=[], tpex_rev_override=[],
            twse_inc_override=[], tpex_inc_override=[],
            twse_bs_override=[], tpex_bs_override=[],
            twse_eps_override=[], tpex_eps_override=[],
            twse_pe_override=[], tpex_pe_override=[],
            twse_ins_override=mock_twse_ins, tpex_ins_override=[],
        )
        fixed_f = db.query(Fundamental).filter_by(stock_id="6416").order_by(Fundamental.period.desc()).first()
        assert fixed_f is not None
        assert fixed_f.insider_holding_pct == 27.59
        assert fixed_f.insider_change_pct == 0.0

        # 驗證籌碼分布 API 回傳正確張數、比例與「月申報」標示
        dist = compute_inst_and_margin_series(db, "6416", [{"time": "2026-12-24", "close": 177.0}])["distribution"]
        board_slice = dist["slices"][0]
        assert board_slice["pct"] == 27.59
        assert board_slice["lots"] == 20237  # round(73348 * 27.59%)
        assert board_slice["change_text"] == "月申報"

        # 2. 驗證歷年殖利率（依所屬盈餘年度＋除息前一日收盤價）與每股盈餘 EPS
        div_res = fetch_dividend_series(
            db,
            "6416",
            # pyrefly: ignore[unexpected-keyword]
            dividend_rows_override=[
                {"date": "2025-08-05", "year": "113年", "CashEarningsDistribution": 2.9, "CashStatutorySurplus": 0.0, "StockEarningsDistribution": 0.0, "StockStatutorySurplus": 0.0, "CashExDividendTradingDate": "2025-07-30", "CashDividendPaymentDate": "2025-08-22"},
                {"date": "2026-08-03", "year": "114年", "CashEarningsDistribution": 2.8, "CashStatutorySurplus": 0.0, "StockEarningsDistribution": 0.0, "StockStatutorySurplus": 0.0, "CashExDividendTradingDate": "2026-07-28", "CashDividendPaymentDate": "2026-08-21"},
            ],
            # pyrefly: ignore[unexpected-keyword]
            daily_closes_override={
                "2025-07-29": 87.3,
                "2025-07-30": 85.5,
                "2026-07-27": 102.0,
                "2026-07-28": 95.8,
            },
            # pyrefly: ignore[unexpected-keyword]
            annual_eps_override={2024: 4.5, 2025: 4.3},
        )
        by_y = {r["year"]: r for r in div_res["table"]}
        assert by_y[2025]["cash_dividend"] == 2.8
        assert by_y[2025]["ex_ref_price"] == 102.0
        assert by_y[2025]["cash_yield_pct"] == 2.75
        assert by_y[2025]["eps"] == 4.3
        assert by_y[2024]["cash_dividend"] == 2.9
        assert by_y[2024]["ex_ref_price"] == 87.3
        assert by_y[2024]["cash_yield_pct"] == 3.32
        assert by_y[2024]["eps"] == 4.5
    finally:
        db.close()

    # 3. 驗證前端 PWA 版本一致性（index.html / sw.js / app.js 絕不同步漏改）、Google 登入、星星分類彈窗與推播通道總管鎖定
    import re
    app_js = client.get("/app/app.js").text
    sw_js = client.get("/app/sw.js").text
    idx_html = client.get("/app").text
    admin_html = client.get("/admin").text
    assert "每股盈餘" in app_js and "除息前一日收盤價" in app_js and "sl.change_text" in app_js
    assert "google-consent-gate" in app_js and "gsiInitialized" in app_js and "mountGoogleButton" in app_js
    assert "openWatchlistPickerModal" in app_js and "data-strategy-star" in app_js
    assert "canSeePushChannels" in app_js and "enable_push_channels" in app_js
    assert "p-push-channels" in admin_html and "enable_push_channels" in admin_html
    cfg = client.get("/api/v1/auth/config").json()
    assert cfg["free_permissions"]["enable_push_channels"] is False
    m_app = re.search(r'PWA_VERSION\s*=\s*"(v\d+)"', app_js)
    m_sw = re.search(r'chip-chaser-pwa-(v\d+)', sw_js)
    m_idx = re.search(r'/app/app\.js\?v=(\d+)', idx_html)
    assert m_app and m_sw and m_idx
    assert m_app.group(1) == m_sw.group(1) == f"v{m_idx.group(1)}"


def test_pre_launch_qa_zero_fake_data_isolation_tpex_and_dj_brokers(client: TestClient, monkeypatch):
    """
    上線前 QA 完整回歸測試：
    1. 零假數據：營收／獲利／股利於外部無資料時誠實回傳 source='unavailable' + 空陣列（絕不偽造曲線）
    2. 富邦／國泰 DJ 真實個股分點日報解析（含 UTF-16BE Hex 代碼解碼）＋ 分點主力零假模型
    3. 上櫃外資持股比 (tpex_3insti_qfii)、上櫃借券 (tpex_margin_sbl) 與處置期間格式正規化
    4. 大股東對齊圖早於最早集保日不硬塞左側水平直線 (major_ratio_pct=None)
    5. 免責同意書省略欄位即拒 (400) ＋ 多會員到價通知／追蹤分點完整帳號隔離（A 與 B 互不可見且可各自追蹤同一分點）
    """
    from datetime import date
    from database import SessionLocal
    from models.entities import DailyInstitutional, Stock, WeeklyTDCCChip
    from scrapers.gov_major_scraper import _decode_dj_broker_code, parse_dj_stock_broker_html
    from scrapers.phase2_scraper import (
        _normalize_disposition_period,
        sync_tpex_foreign_holdings,
        sync_tpex_sbl,
    )
    from services.cache import cache_service
    from services.chip_engine import compute_aligned_chart
    from services.fundamentals_service import (
        fetch_dividend_series,
        fetch_earnings_series,
        fetch_revenue_series,
    )

    # 1. 零假數據：模擬 FinMind 查無資料 -> 一律回傳 source='unavailable' 與空 points
    cache_service.clear()
    monkeypatch.setattr("services.fundamentals_service._finmind_get", lambda *a, **kw: [])
    db = SessionLocal()
    try:
        rev = fetch_revenue_series(db, "9999", mode="month")
        assert rev["source"] == "unavailable" and rev["points"] == [] and rev["table"] == []
        earn = fetch_earnings_series(db, "9999", mode="quarter")
        assert earn["source"] == "unavailable" and earn["points"] == [] and earn["cross_year_table"] == []
        div = fetch_dividend_series(db, "9999", dividend_rows_override=[], daily_closes_override={}, annual_eps_override={})
        assert div["source"] == "unavailable" and div["points"] == [] and div["table"] == []

        # 2. 富邦／國泰 DJ 個股分點 HTML 解析與 UTF-16BE Hex 分點代碼還原
        assert _decode_dj_broker_code("0039004100300030") == "9A00"
        assert _decode_dj_broker_code("9800") == "9800"
        sample_dj_broker = """
        <div>2026/12/24 ~ 2026/12/24</div>
        <table>
          <tr><td><a href="zco0.djhtm?a=2330&b=9800">元大證券</a></td><td>3,288</td><td>660</td><td>2,628</td><td>18.14%</td>
              <td><a href="zco0.djhtm?a=2330&b=0039004100300030">永豐金證券</a></td><td>1,109</td><td>1,990</td><td>881</td><td>6.08%</td></tr>
        </table>
        """
        dt_dj, b_list, s_list = parse_dj_stock_broker_html(sample_dj_broker)
        assert dt_dj == date(2026, 12, 24)
        assert len(b_list) == 1 and b_list[0]["broker_code"] == "9800" and b_list[0]["net_lots"] == 2628
        assert len(s_list) == 1 and s_list[0]["broker_code"] == "9A00" and s_list[0]["net_lots"] == 881

        # 3. 上櫃外資持股比、上櫃借券與處置期間格式正規化
        assert _normalize_disposition_period("1151221~1151228") == "115/12/21～115/12/28"
        q_cnt = sync_tpex_foreign_holdings(
            db,
            payload_override=[
                {
                    "Date": "1151224",
                    "SecuritiesCompanyCode": "8069",
                    "NumberOfSharesIssued": "1154360555",
                    "PercentageOfSharesOC/FMIHeld": "41.86%",
                }
            ],
        )
        assert q_cnt == 1
        s8069 = db.query(Stock).filter_by(stock_id="8069").first()
        assert s8069 is not None and s8069.foreign_holding_pct == 41.86

        sbl_cnt = sync_tpex_sbl(
            db,
            payload_override=[
                {
                    "Date": "1151224",
                    "SecuritiesCompanyCode": "8069",
                    "SecuritiesBorrowingBalancePreviousDay": "26426022",
                    "SecuritiesBorrowingBalanceOfTheMarketDay": "25829022",
                }
            ],
        )
        assert sbl_cnt == 1
        inst_8069 = db.query(DailyInstitutional).filter_by(stock_id="8069", trade_date=date(2026, 12, 24)).first()
        assert inst_8069 is not None and inst_8069.sbl_balance == 25829 and inst_8069.sbl_change == -597

        # 4. 大股東週報對齊圖：早於最早集保日的交易日不硬補左側水平直線
        db.query(WeeklyTDCCChip).filter(
            WeeklyTDCCChip.stock_id == "8069",
            WeeklyTDCCChip.data_date < date(2026, 12, 11),
        ).delete()
        db.commit()
        aligned_8069 = compute_aligned_chart(db, "8069", days=60)
        early_pts = [p for p in aligned_8069.points if p.trade_date < date(2026, 12, 11)]
        assert len(early_pts) > 0
        assert all(p.major_ratio_pct is None for p in early_pts)
    finally:
        db.close()

    # 5. 免責同意書省略欄位即拒 + 雙會員 (A vs B) 警示與追蹤分點完全隔離
    assert client.post("/api/v1/auth/google", json={"id_token": "dummy"}).status_code == 400

    ua = client.post(
        "/api/v1/auth/register",
        json={"email": "user_a_iso@example.com", "password": "password123", "accepted_disclaimer": True},
    )
    ub = client.post(
        "/api/v1/auth/register",
        json={"email": "user_b_iso@example.com", "password": "password123", "accepted_disclaimer": True},
    )
    assert ua.status_code == 200 and ub.status_code == 200
    ha = {"Authorization": f"Bearer {ua.json()['access_token']}"}
    hb = {"Authorization": f"Bearer {ub.json()['access_token']}"}

    a_alert = client.post(
        "/api/v1/alerts",
        headers=ha,
        json={"stock_id": "2330", "alert_type": "price_above", "threshold_value": 1000.0},
    )
    assert a_alert.status_code == 200
    a_aid = a_alert.json()["id"]

    # B 看不到 A 的通知，且無法刪除 A 的通知（404）
    assert client.get("/api/v1/alerts", headers=hb).json() == []
    assert client.delete(f"/api/v1/alerts/{a_aid}", headers=hb).status_code == 404
    assert len(client.get("/api/v1/alerts", headers=ha).json()) == 1

    # A 與 B 可各自獨立追蹤同一家券商分點 9268，互不衝突、互不可刪
    ba = client.post("/api/v1/tracked-brokers", headers=ha, json={"broker_code": "9268", "broker_name": "凱基-台北", "note": "A"})
    bb = client.post("/api/v1/tracked-brokers", headers=hb, json={"broker_code": "9268", "broker_name": "凱基-台北", "note": "B"})
    assert ba.status_code == 200 and bb.status_code == 200
    assert ba.json()["id"] != bb.json()["id"]
    assert client.delete(f"/api/v1/tracked-brokers/{ba.json()['id']}", headers=hb).status_code == 404
    assert client.delete(f"/api/v1/tracked-brokers/{ba.json()['id']}", headers=ha).status_code == 200
    assert len(client.get("/api/v1/tracked-brokers", headers=hb).json()) == 1

    # 7. auto_sync._safe_run 與 FinMind token 清理輔助函式驗證
    from services.auto_sync import _safe_run
    from services.fundamentals_service import _clean_finmind_token

    assert _safe_run("ok_step", lambda x: x + 1, 41) == 42
    assert _safe_run("fail_step", lambda: (_ for _ in ()).throw(RuntimeError("boom"))) is None
    assert _clean_finmind_token('  "Bearer abc123"  ') == "abc123"


def test_fundamentals_backup_persistence_and_admin_finmind_diagnostics(client: TestClient, monkeypatch):
    """
    驗證：
    1. 當 FinMind 遇 403 封鎖回傳空值時，自動無縫切換至富邦 DJ（月營收／季獲利）與 Yahoo 股市（歷年股利）免 Token 真實備援
    2. 取得之真實歷史自動落地保存於 StockFundamentalHistory；即使後續外部全斷仍可由資料庫提供真實歷史（且零假數據）
    3. 超級總管專屬 /api/v1/admin/diagnostics/finmind 僅允許 johngerlee@gmail.com 存取（一般會員 403）
    """
    from database import SessionLocal
    from models.entities import StockFundamentalHistory
    from services.cache import cache_service
    from services.fundamentals_service import (
        fetch_dividend_series,
        fetch_earnings_series,
        fetch_revenue_series,
        parse_dj_monthly_revenue_html,
        parse_dj_quarterly_earnings_html,
        parse_yahoo_tw_dividends_payload,
    )

    # 1. 解析器單元驗證（富邦 DJ zch / zce + Yahoo TW dividends）
    rev_html = """
    <table>
      <tr><td>年/月</td><td>營收</td><td>月增率</td></tr>
      <tr><td>115/11</td><td>502,213</td><td>-11.45%</td></tr>
      <tr><td>115/10</td><td>567,160</td><td>-19.79%</td></tr>
    </table>
    """
    parsed_rev = parse_dj_monthly_revenue_html(rev_html)
    assert len(parsed_rev) == 2
    assert parsed_rev[0] == {"revenue_year": 2026, "revenue_month": 11, "revenue": 502213000.0}

    earn_html = """
    <table>
      <tr><td>114.4Q</td><td>1,173</td><td>912</td><td>260</td><td>22.20%</td><td>96</td><td>8.23%</td><td>29</td><td>125</td><td>95</td><td>1.30</td></tr>
      <tr><td>114.3Q</td><td>966</td><td>747</td><td>220</td><td>22.72%</td><td>70</td><td>7.26%</td><td>29</td><td>99</td><td>73</td><td>1.00</td></tr>
      <tr><td>114.2Q</td><td>950</td><td>730</td><td>220</td><td>23.16%</td><td>80</td><td>8.42%</td><td>10</td><td>90</td><td>73</td><td>1.00</td></tr>
      <tr><td>114.1Q</td><td>920</td><td>710</td><td>210</td><td>22.83%</td><td>75</td><td>8.15%</td><td>12</td><td>87</td><td>73</td><td>1.00</td></tr>
    </table>
    """
    parsed_earn = parse_dj_quarterly_earnings_html(earn_html)
    assert len(parsed_earn) == 4
    assert sum(x["eps"] for x in parsed_earn) == 4.30
    assert parsed_earn[0]["gross_margin_pct"] == 22.2 and parsed_earn[0]["operating_margin_pct"] == 8.2

    yh_payload = {
        "dividends": [
            {"year": "2024", "period": "FY", "exDate": "2025-07-30T00:00:00+08:00", "ytmCashByExDate": "3.32", "exDividend": {"cash": "2.90", "cashPayDate": "2025-08-28T00:00:00+08:00", "date": "2025-07-30T00:00:00+08:00"}},
            {"year": "2025", "period": "FY", "exDate": "2026-07-28T00:00:00+08:00", "ytmCashByExDate": "2.75", "exDividend": {"cash": "2.80", "cashPayDate": "2026-08-28T00:00:00+08:00", "date": "2026-07-28T00:00:00+08:00"}},
        ]
    }
    parsed_div = parse_yahoo_tw_dividends_payload(yh_payload)
    assert len(parsed_div) == 2 and parsed_div[1]["_yahoo_ytm_pct"] == 2.75

    # 2. 模擬 FinMind 完全 403（回傳 []）-> 應自動走備援並落地寫入 StockFundamentalHistory
    cache_service.clear()
    monkeypatch.setattr("services.fundamentals_service._finmind_get", lambda *a, **kw: [])
    monkeypatch.setattr("services.fundamentals_service._fetch_dj_monthly_revenue", lambda sid: parsed_rev if sid == "6416" else [])
    monkeypatch.setattr("services.fundamentals_service._fetch_dj_quarterly_earnings", lambda sid: parsed_earn if sid == "6416" else [])
    monkeypatch.setattr("services.fundamentals_service._monthly_close_map", lambda db, sid: {"2026-11": 177.0, "2025-12": 91.2})

    db = SessionLocal()
    try:
        db.query(StockFundamentalHistory).filter_by(stock_id="6416").delete()
        db.commit()

        r1 = fetch_revenue_series(db, "6416", mode="month")
        assert r1["source"] == "fubon_dj" and len(r1["points"]) == 2
        assert r1["points"][-1]["revenue_billion"] == 5.02

        e1 = fetch_earnings_series(db, "6416", mode="quarter")
        assert e1["source"] == "fubon_dj" and len(e1["points"]) == 4

        d1 = fetch_dividend_series(
            db,
            "6416",
            dividend_rows_override=parsed_div,
            daily_closes_override={"2025-07-29": 87.3, "2026-07-27": 102.0},
            annual_eps_override=None,
        )
        by_y = {x["year"]: x for x in d1["table"]}
        assert by_y[2025]["cash_yield_pct"] == 2.75 and by_y[2025]["eps"] == 4.3
        assert by_y[2024]["cash_yield_pct"] == 3.32

        # 確認已落地寫入資料庫，接著模擬「連備援也全部斷線」，仍可由資料庫歷史正常回傳
        assert db.query(StockFundamentalHistory).filter_by(stock_id="6416", kind="revenue").first() is not None
        assert db.query(StockFundamentalHistory).filter_by(stock_id="6416", kind="earnings").first() is not None
        cache_service.clear()
        monkeypatch.setattr("services.fundamentals_service._fetch_dj_monthly_revenue", lambda sid: [])
        monkeypatch.setattr("services.fundamentals_service._fetch_dj_quarterly_earnings", lambda sid: [])
        r2 = fetch_revenue_series(db, "6416", mode="month")
        assert len(r2["points"]) == 2 and r2["points"][-1]["revenue_billion"] == 5.02
    finally:
        db.close()

    # 3. 超級總管診斷 API 權限隔離驗證（一般會員 403；超級總管 200 且不洩漏明文 Token）
    normal = client.post("/api/v1/auth/login", json={"email": "investor@example.com", "password": "secret123"}).json()
    assert client.get("/api/v1/admin/diagnostics/finmind", headers={"Authorization": f"Bearer {normal['access_token']}"}).status_code == 403

    monkeypatch.setattr(
        "api.routes.diagnose_finmind_and_backups",
        lambda db, stock_id="2330": {
            "checked_at": "2026-12-24T23:20:00+08:00",
            "sample_stock_id": stock_id,
            "token_configured": True,
            "token_length": 40,
            "token_tail": "...abcd",
            "verdict": "🚫 伺服器出口 IP 遭 FinMind 回傳 HTTP 403 封鎖",
            "finmind_with_token": {"ok": False, "http_status": 403, "rows": 0, "elapsed_ms": 210},
            "finmind_anonymous": {"ok": False, "http_status": 403, "rows": 0, "elapsed_ms": 195},
            "backup_sources": {"fubon_dj": {"ok": True, "revenue_months": 48, "earnings_quarters": 50}, "yahoo_tw_dividends": {"ok": True, "dividend_rows": 60}},
            "persisted_history_rows": 2,
        },
    )
    admin_login = client.post("/api/v1/auth/login", json={"email": "johngerlee@gmail.com", "password": "admin-password-123"}).json()
    diag = client.get("/api/v1/admin/diagnostics/finmind?stock_id=2330", headers={"Authorization": f"Bearer {admin_login['access_token']}"})
    assert diag.status_code == 200
    d_body = diag.json()
    assert d_body["token_configured"] is True and d_body["token_tail"] == "...abcd"
    assert d_body["backup_sources"]["fubon_dj"]["ok"] is True
    assert d_body["persisted_history_rows"] == 2
    assert "tab-diag" in client.get("/admin").text and "btn-run-diag" in client.get("/admin").text


def test_official_dividends_persistence_and_fundamentals_schedule(client: TestClient):
    """
    驗證 100% 官方自動累積歷史機制：
    1. should_sync_official_fundamentals（未同步 / 滿 7 天 / 每月 11 日營收 / 每月 16 日董監）
    2. should_sync_official_dividends（首次 5 年回補 / 每日 15:35 後同步當年）
    3. TWSE TWT49U / TWT48U + TPEx exDailyQ / prepost 官方除權息解析、非破壞性合併寫入 StockFundamentalHistory 與精準殖利率計算
    """
    from datetime import date, datetime
    from database import SessionLocal
    from models.entities import Stock, StockFundamentalHistory, SystemConfig
    from scrapers.route1_official_scraper import (
        parse_tpex_exdaily_rows,
        parse_twse_twt49u_rows,
        sync_official_dividends,
    )
    from services.auto_sync import (
        TAIPEI_TZ,
        should_sync_official_dividends,
        should_sync_official_fundamentals,
    )
    from services.cache import cache_service
    from services.fundamentals_service import fetch_dividend_series

    # 1. 官方基本面排程判斷：滿 7 天 + 每月 11 日 + 每月 16 日
    assert should_sync_official_fundamentals(None, datetime(2026, 12, 5, 10, 0, tzinfo=TAIPEI_TZ)) is True
    assert should_sync_official_fundamentals(datetime(2026, 12, 5, 10, 0, tzinfo=TAIPEI_TZ), datetime(2026, 12, 9, 10, 0, tzinfo=TAIPEI_TZ)) is False
    assert should_sync_official_fundamentals(datetime(2026, 12, 1, 10, 0, tzinfo=TAIPEI_TZ), datetime(2026, 12, 8, 10, 0, tzinfo=TAIPEI_TZ)) is True
    assert should_sync_official_fundamentals(datetime(2026, 12, 10, 22, 0, tzinfo=TAIPEI_TZ), datetime(2026, 12, 11, 9, 0, tzinfo=TAIPEI_TZ)) is True
    assert should_sync_official_fundamentals(datetime(2026, 12, 11, 12, 0, tzinfo=TAIPEI_TZ), datetime(2026, 12, 14, 9, 0, tzinfo=TAIPEI_TZ)) is False
    assert should_sync_official_fundamentals(datetime(2026, 12, 14, 22, 0, tzinfo=TAIPEI_TZ), datetime(2026, 12, 16, 9, 0, tzinfo=TAIPEI_TZ)) is True
    assert should_sync_official_fundamentals(datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI_TZ), datetime(2026, 12, 20, 9, 0, tzinfo=TAIPEI_TZ)) is False

    # 2. 官方除權息排程判斷：首次 5 年回補 + 平日 15:35 後每日同步
    assert should_sync_official_dividends(None, datetime(2026, 12, 24, 16, 0, tzinfo=TAIPEI_TZ)) == (True, True)
    assert should_sync_official_dividends(date(2026, 12, 23), datetime(2026, 12, 24, 14, 0, tzinfo=TAIPEI_TZ)) == (False, False)
    assert should_sync_official_dividends(date(2026, 12, 23), datetime(2026, 12, 24, 16, 0, tzinfo=TAIPEI_TZ)) == (True, False)
    assert should_sync_official_dividends(date(2026, 12, 24), datetime(2026, 12, 24, 16, 0, tzinfo=TAIPEI_TZ)) == (False, False)

    # 3. 官方 TWSE TWT49U + TPEx exDailyQ 解析與落地寫入驗證
    twse_sample = [
        ["114年07月30日", "6416", "瑞祺電通", "87.30", "84.40", "2.900000", "息", "92.80", "76.00", "84.40", "84.40", "6416,20250730"],
        ["115年07月28日", "6416", "瑞祺電通", "102.00", "99.20", "2.800000", "息", "109.00", "89.30", "99.20", "99.20", "6416,20260728"],
        ["115年01月06日", "2442", "新美齊", "24.80", "24.12", "0.671598", "權", "27.25", "21.75", "24.80", "24.80", "2442,20260106"],
    ]
    tpex_sample = [
        ["114/07/24", "8069", "元太", "216.00", "211.01", "0.000000", "4.990139", "4.990139", "除息", "232.00", "190.00", "211.00", "211.01", "4.9901393", "0.00000000", "0"],
        ["115/07/20", "8069", "元太", "181.50", "175.61", "0.000000", "5.888207", "5.888207", "除息", "193.00", "158.50", "175.50", "175.61", "5.88820682", "0.00000000", "0"],
    ]
    p_twse = parse_twse_twt49u_rows(twse_sample)
    assert len(p_twse["6416"]) == 2 and p_twse["6416"][1]["pre_ex_close"] == 102.0
    assert p_twse["2442"][0]["cash"] == 0.0 and p_twse["2442"][0]["stock"] > 0.25

    p_tpex = parse_tpex_exdaily_rows(tpex_sample)
    assert len(p_tpex["8069"]) == 2 and p_tpex["8069"][1]["pre_ex_close"] == 181.5

    db = SessionLocal()
    try:
        for sid, name, mkt in [("6416", "瑞祺電通", "TWSE"), ("8069", "元太", "TPEx")]:
            if not db.query(Stock).filter_by(stock_id=sid).first():
                db.add(Stock(stock_id=sid, name=name, market=mkt, industry="電子業"))
            db.query(StockFundamentalHistory).filter_by(stock_id=sid, kind="dividends").delete()
        db.commit()

        res = sync_official_dividends(
            db,
            years=[2025, 2026],
            twse_twt49u_override=twse_sample,
            twse_twt48u_override=[],
            tpex_exdaily_override=tpex_sample,
            tpex_prepost_override=[],
        )
        assert res["stocks_updated"] >= 2 and res["events_merged"] >= 4
        assert db.query(SystemConfig).filter_by(key="official_dividends_last_sync").first() is not None

        # 直接由官方落地表計算歷年殖利率，不需 FinMind／Yahoo 即精準命中 2.75% / 3.32% 與 3.24% / 2.31%
        cache_service.clear()
        d6416 = fetch_dividend_series(db, "6416", daily_closes_override={}, annual_eps_override={2024: 4.5, 2025: 4.3})
        by6416 = {r["year"]: r for r in d6416["table"]}
        assert d6416["source"] == "official_exright"
        assert by6416[2025]["cash_yield_pct"] == 2.75 and by6416[2024]["cash_yield_pct"] == 3.32

        d8069 = fetch_dividend_series(db, "8069", daily_closes_override={}, annual_eps_override={2024: 7.75, 2025: 9.13})
        by8069 = {r["year"]: r for r in d8069["table"]}
        assert d8069["source"] == "official_exright"
        assert by8069[2025]["cash_yield_pct"] == 3.24 and by8069[2024]["cash_yield_pct"] == 2.31
    finally:
        db.close()


def test_multi_account_complete_isolation_and_free_bluechip_readonly(client: TestClient):
    """
    驗證多帳號 100% 完整隔離與免費版 5 檔權值股唯讀機制：
    1. 超級總管 johngerlee@gmail.com 儲存之「庫存股／機會股」、個人偏好、到價通知、追蹤分點，其他新帳號完全看不到
    2. 新註冊免費會員預設無法編修自選股（403），但可獨立建立自己的到價通知、追蹤分點與個人偏好設定
    3. 升級為 VIP 後可建立自己的自選清單，且與總管及其他會員完全互不干擾
    4. 前端 PWA v22 具備五檔權值股預設唯讀、編輯提示與帳號命名空間隔離儲存
    """
    # 1. 超級總管登入並寫入私人「庫存股／機會股」、偏好與到價通知
    adm = client.post("/api/v1/auth/login", json={"email": "johngerlee@gmail.com", "password": "admin-password-123"}).json()
    h_adm = {"Authorization": f"Bearer {adm['access_token']}"}
    assert client.put(
        "/api/v1/auth/watchlist",
        headers=h_adm,
        json={"groups": [{"id": "adm1", "name": "庫存股", "stockIds": ["6416"]}, {"id": "adm2", "name": "機會股", "stockIds": ["8069"]}]},
    ).status_code == 200
    assert client.post(
        "/api/v1/alerts",
        headers=h_adm,
        json={"stock_id": "6416", "alert_type": "price_above", "threshold_value": 180.0},
    ).status_code == 200

    # 2. 兩位全新會員註冊登入 -> 皆不得看到總管的庫存股／機會股或到價通知
    u1 = client.post(
        "/api/v1/auth/register",
        json={"email": "fresh1@example.com", "password": "password123", "display_name": "新戶一", "accepted_disclaimer": True},
    ).json()
    u2 = client.post(
        "/api/v1/auth/register",
        json={"email": "fresh2@example.com", "password": "password123", "display_name": "新戶二", "accepted_disclaimer": True},
    ).json()
    h1 = {"Authorization": f"Bearer {u1['access_token']}"}
    h2 = {"Authorization": f"Bearer {u2['access_token']}"}

    assert u1["user"]["watchlist_groups"] is None and u2["user"]["watchlist_groups"] is None
    assert client.get("/api/v1/alerts", headers=h1).json() == []
    assert client.get("/api/v1/alerts", headers=h2).json() == []
    assert client.get("/api/v1/tracked-brokers", headers=h1).json() == []

    # 3. 免費會員禁止自建／編修自選股 (403)，但可建立彼此完全隔離的個人到價通知與偏好
    assert client.put("/api/v1/auth/watchlist", headers=h1, json={"groups": [{"id": "x", "name": "自建", "stockIds": ["2330"]}]}).status_code == 403
    a1 = client.post("/api/v1/alerts", headers=h1, json={"stock_id": "2330", "alert_type": "price_above", "threshold_value": 1200.0})
    assert a1.status_code == 200
    assert len(client.get("/api/v1/alerts", headers=h1).json()) == 1
    assert client.get("/api/v1/alerts", headers=h2).json() == []
    assert client.put("/api/v1/auth/preferences", headers=h1, json={"preferences": {"theme": "light", "thresholds": {"2330": {"major": 400, "minor": 10}}}}).status_code == 200
    assert client.get("/api/v1/auth/me", headers=h2).json()["user"]["preferences"] == {}

    # 4. 總管核准 u1 升級 VIP -> u1 可建立自己的自選清單，且與總管、u2 100% 隔離
    assert client.post(f"/api/v1/admin/users/{u1['user']['id']}/approve-vip", headers=h_adm, json={}).status_code == 200
    assert client.put(
        "/api/v1/auth/watchlist",
        headers=h1,
        json={"groups": [{"id": "u1g", "name": "新戶一專屬清單", "stockIds": ["2330", "2454"]}]},
    ).status_code == 200
    assert client.get("/api/v1/auth/me", headers=h1).json()["user"]["watchlist_groups"][0]["name"] == "新戶一專屬清單"
    assert client.get("/api/v1/auth/me", headers=h_adm).json()["user"]["watchlist_groups"][0]["name"] == "庫存股"
    assert client.get("/api/v1/auth/me", headers=h2).json()["user"]["watchlist_groups"] is None

    # 5. 前端五檔著名權值股唯讀、帳號命名空間隔離與後台開關檢查
    app_js = client.get("/app/app.js").text
    admin_html = client.get("/admin").text
    assert 'stockIds: ["2330", "2317", "2454", "2308", "2881"]' in app_js
    assert "loadUserScopedState" in app_js and "canEditWatchlist" in app_js and "promptWatchlistUpgrade" in app_js
    assert "isPersonalApiPath" in app_js and "/auth/preferences" in app_js
    assert "p-wl-editable" in admin_html and "free_watchlist_editable" in admin_html
    # 確認挖寶排行已移除第一列「全部/上市/上櫃/興櫃」與大盤卡片，並具備 AbortController 防卡頓切換
    assert "data-mkt=" not in app_js and "market-overview-card" not in app_js
    assert "activeRankingController" in app_js and "siblingDims" in app_js

    # 6. 驗證 /api/v1/health 快取命中時零 DB 連線（徹底杜絕 Render 5 秒健康檢查逾時）
    from services.cache import cache_service
    cache_service.set_json(
        "system:health_meta",
        {"status": "ok", "app_name": "籌碼追追追 API", "version": "2.0.0", "latest_trade_date": "2026-12-24", "latest_tdcc_date": "2026-12-24", "stock_count": 2797},
        ttl_seconds=300,
    )
    h_cached = client.get("/api/v1/health")
    assert h_cached.status_code == 200 and h_cached.json()["stock_count"] == 2797
    cache_service.delete("system:health_meta")


def test_phase_abc_market_board_news_and_warm_obsidian_ui(client: TestClient):
    """
    驗證 PWA v24 護眼暖黑極簡大字改版 ＋ 獨立「行情」4 大子分頁 ＋「新聞」API 與前端結構：
    1. /market/contributions：加權指數權值股貢獻點數（上漲/下跌 Top20）
    2. /market/sectors：上市／上櫃類股市值加權表現與熱力圖代表股
    3. /market/hot：漲幅／跌幅／成交值／成交量／週轉率（含上市櫃／興櫃切換）
    4. /market/news：台股焦點新聞與自選新聞
    5. 前端五格導覽（自選｜行情｜挖寶｜新聞｜設定）、暖黑無框配色、挖寶左滑加自選、個股頁 38px 報價＋🔔★
    """
    # 1. 加權指數貢獻點數
    c_resp = client.get("/api/v1/market/contributions?limit=20")
    assert c_resp.status_code == 200
    c_body = c_resp.json()
    assert c_body["taiex_close"] > 10000
    assert isinstance(c_body["top_up"], list) and isinstance(c_body["top_down"], list)
    assert len(c_body["top_up"]) + len(c_body["top_down"]) >= 1
    if c_body["top_up"]:
        assert c_body["top_up"][0]["points"] > 0

    # 2. 類股表現（上市 TWSE 與上櫃 TPEx）
    for mkt in ("TWSE", "TPEx"):
        s_resp = client.get(f"/api/v1/market/sectors?market={mkt}")
        assert s_resp.status_code == 200
        s_body = s_resp.json()
        assert s_body["market"] == mkt
        assert len(s_body["sectors"]) >= 1
        first_sec = s_body["sectors"][0]
        assert first_sec["market_cap_yi"] > 0 and len(first_sec["top_stocks"]) >= 1

    # 3. 熱門股五大排行＋上市櫃／興櫃
    for kind in ("gain", "loss", "turnover", "volume", "turnover_rate"):
        h_resp = client.get(f"/api/v1/market/hot?kind={kind}&scope=LISTED&limit=20")
        assert h_resp.status_code == 200
        h_body = h_resp.json()
        assert h_body["kind"] == kind
        assert len(h_body["items"]) >= 1
    h_emg = client.get("/api/v1/market/hot?kind=gain&scope=EMERGING&limit=20")
    assert h_emg.status_code == 200 and h_emg.json()["scope"] == "EMERGING"

    # 4. 新聞端點
    n_resp = client.get("/api/v1/market/news?tab=focus&limit=10")
    assert n_resp.status_code == 200 and n_resp.json()["tab"] == "focus"

    # 5. 前端 v24 暖黑大字設計系統與 5 格導覽檢核
    idx_html = client.get("/app").text
    css_text = client.get("/app/styles.css").text
    app_js = client.get("/app/app.js").text
    sw_js = client.get("/app/sw.js").text

    for tab_lbl in ("<span>自選</span>", "<span>行情</span>", "<span>挖寶</span>", "<span>新聞</span>", "<span>設定</span>"):
        assert tab_lbl in idx_html
    assert "#141413" in css_text and "#dfba76" in css_text and "detail-price-big" in css_text
    assert 'PWA_VERSION = "v29"' in app_js and "chip-chaser-pwa-v29" in sw_js and "styles.css?v=29" in idx_html
    assert "renderMarket" in app_js and "layoutSquarifiedTreemap" in app_js and "renderNews" in app_js
    assert "data-swipe-watch" in app_js and "data-quick-star" not in app_js
    assert "btn-det-back" in app_js and "btn-det-alert" in app_js and "btn-det-star" in app_js
    # 6. 驗證 Phase 1 4合1 極速優化（GZip、單股縮圖快取、可視區懶載入、FinMind 403 熔斷與非同步背景補齊）
    assert "IntersectionObserver" in app_js and "activeSparkController" in app_js and "X-History-Backfilling" in app_js
    gz = client.get("/api/v1/stocks/2330/kline?interval=1d&limit=120", headers={"Accept-Encoding": "gzip"})
    assert gz.status_code == 200 and gz.headers.get("content-encoding") == "gzip"
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from services.cache import cache_service
    from services.realtime_and_news import is_taiwan_market_open as _is_open
    _now_tw = _dt.now(_tz(_td(hours=8)))
    _sp_key = f"spark:1m:{'live' if _is_open(_now_tw) else 'eod'}:{_now_tw.strftime('%Y-%m-%d')}:2330"
    cache_service.set_json(_sp_key, {"pts": [1080.0, 1085.0], "meta": {"open": 1080.0, "high": 1086.0, "low": 1079.0, "close": 1085.0, "date": "2026-12-18"}}, ttl_seconds=60)
    sp = client.get("/api/v1/quotes/sparklines?ids=2330")
    assert sp.status_code == 200 and sp.json()["sparklines"]["2330"] == [1080.0, 1085.0]
    cache_service.delete(_sp_key)


def test_monday_0905_realtime_opening_simulation(client: TestClient, monkeypatch):
    """
    模擬下週一（2026-12-28）08:55 盤前 -> 09:05 開盤後完整即時行情與走勢切換驗證：
    1. 08:55 盤前先寫入上週五（2026-12-25）縮圖與盤後快取
    2. 時鐘跳轉至 09:05 盤中：所有盤前快取 100% 自動失效切換至 live 通道
    3. 驗證即使 Cnyes 1m 剛開盤僅有昨日資料，盤中分時圖與縮圖也絕不誤秀昨日 266 點，而是即時推進今日 09:00→09:05
    4. 驗證日 K 線（1d）在盤中自動於最右側補上「今日進行中的即時 K 棒」
    5. 驗證前端具備可見DOM自動收錄、跨日／開盤清快取與 15 秒分時圖自動重繪機制
    """
    from datetime import datetime, timedelta, timezone
    from services.cache import cache_service
    import services.realtime_and_news as rtn

    tw_tz = timezone(timedelta(hours=8))
    mon_0855 = datetime(2026, 12, 28, 8, 55, 0, tzinfo=tw_tz)
    mon_0905 = datetime(2026, 12, 28, 9, 5, 0, tzinfo=tw_tz)
    fake_clock = {"now": mon_0855}

    class _FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_clock["now"] if tz is None else fake_clock["now"].astimezone(tz)

    cache_service.clear()
    rtn._LIVE_INTRADAY_TICKS.clear()
    monkeypatch.setattr(rtn, "datetime", _FakeDateTime)

    friday_bars = [
        {"date": "2026-12-25", "time": f"09:{m:02d}", "open": 2100.0, "high": 2125.0, "low": 2095.0, "close": 2100.0 + m, "volume": 100}
        for m in range(1, 21)
    ]
    monday_live_batch = {
        "taiex": {
            "stock_id": "t00", "name": "加權指數", "price": 38250.0, "prev_close": 38040.02,
            "change": 209.98, "change_pct": 0.55, "volume": 1200000, "volume_billion": 85.4,
            "open": 38120.0, "high": 38280.0, "low": 38100.0,
            "trade_date": "2026-12-28", "updated_time": "20261228 09:05:00", "source": "cnyes_realtime",
        },
        "tpex": {
            "stock_id": "o00", "name": "櫃買指數", "price": 292.10, "prev_close": 290.22,
            "change": 1.88, "change_pct": 0.65, "volume": 280000, "volume_billion": 22.1,
            "open": 291.0, "high": 292.5, "low": 290.8,
            "trade_date": "2026-12-28", "updated_time": "20261228 09:05:00", "source": "cnyes_realtime",
        },
        "quotes": {
            "2330": {
                "stock_id": "2330", "name": "台積電", "price": 2145.0, "prev_close": 2120.0,
                "change": 25.0, "change_pct": 1.18, "volume": 4820, "volume_billion": 0.0,
                "open": 2135.0, "high": 2150.0, "low": 2130.0, "limit_up": 2330.0, "limit_down": 1910.0,
                "trade_date": "2026-12-28", "updated_time": "20261228 09:05:00", "source": "cnyes_realtime",
            }
        },
    }

    # --- 階段 A：08:55 盤前先載入昨日（2026-12-25）縮圖，建立 6 小時盤後快取 ---
    monkeypatch.setattr(rtn, "fetch_cnyes_chart_bars", lambda sid, resolution="1", span_seconds=432000: friday_bars)
    sp_pre = client.get("/api/v1/quotes/sparklines?ids=2330")
    assert sp_pre.status_code == 200
    assert sp_pre.json()["meta"]["2330"]["date"] == "2026-12-25"
    assert sp_pre.json()["sparklines"]["2330"][-1] == 2120.0

    # --- 階段 B：時鐘推進至下週一 09:05 開盤中！---
    fake_clock["now"] = mon_0905
    assert rtn.is_taiwan_market_open() is True
    monkeypatch.setattr(rtn, "fetch_cnyes_batch_quotes", lambda ids: monday_live_batch)
    # 模擬剛開盤最嚴苛情境：Cnyes 1m 歷史圖表還只回傳上週五（尚未出今日第 1 根 1m），只靠即時報價 tick
    monkeypatch.setattr(rtn, "fetch_cnyes_chart_bars", lambda sid, resolution="1", span_seconds=432000: friday_bars)

    # 1. /quotes/batch 立即回傳週一 09:05 即時價與 is_market_open=True（同時寫入 _LIVE_INTRADAY_TICKS）
    qb = client.get("/api/v1/quotes/batch?ids=2330")
    assert qb.status_code == 200
    qb_j = qb.json()
    assert qb_j["is_market_open"] is True
    assert qb_j["taiex"]["price"] == 38250.0 and qb_j["taiex"]["trade_date"] == "2026-12-28"
    assert qb_j["quotes"]["2330"]["price"] == 2145.0

    # 2. /quotes/sparklines 絕不可回傳 08:55 快取的上週五 2120.0！須回傳週一今日即時價 2145.0
    sp_live = client.get("/api/v1/quotes/sparklines?ids=2330")
    assert sp_live.status_code == 200
    assert sp_live.json()["meta"]["2330"]["date"] == "2026-12-28"
    assert sp_live.json()["sparklines"]["2330"][-1] == 2145.0

    # 3. /stocks/2330/intraday：絕不可誤秀上週五 20 筆！須即時建立今日 09:00 -> 09:05（2135 -> 2145）
    id_res = client.get("/api/v1/stocks/2330/intraday")
    assert id_res.status_code == 200
    id_j = id_res.json()
    assert id_j["is_market_open"] is True
    assert id_j["quote"]["price"] == 2145.0
    assert len(id_j["points"]) == 2
    assert id_j["points"][0]["time"] == "09:00" and id_j["points"][-1]["time"] == "09:05"
    assert id_j["points"][-1]["price"] == 2145.0

    # 4. /market/intraday：大盤即時分時走勢圖同樣不得誤秀上週五，須從今日 09:00 -> 09:05（38120 -> 38250）
    mkt_id = client.get("/api/v1/market/intraday?index=TAIEX")
    assert mkt_id.status_code == 200
    mkt_j = mkt_id.json()
    assert mkt_j["is_market_open"] is True
    assert mkt_j["quote"]["price"] == 38250.0
    assert mkt_j["points"][-1]["time"] == "09:05" and mkt_j["points"][-1]["price"] == 38250.0

    # 5. /stocks/2330/kline?interval=1d：最右側自動加上今日 2026-12-28 進行中即時日 K 棒（收 2145）
    kl_res = client.get("/api/v1/stocks/2330/kline?interval=1d&limit=120")
    assert kl_res.status_code == 200
    last_bar = kl_res.json()["bars"][-1]
    assert last_bar["time"] == "2026-12-28" and last_bar["close"] == 2145.0 and last_bar["open"] == 2135.0

    # 6. 前端即時機制檢查（DOM 可見股收錄、跨日／開盤清快取、15 秒分時圖自動重繪）
    app_js = client.get("/app/app.js").text
    assert 'querySelectorAll("[data-live-price]")' in app_js
    assert "lastLiveTradeDate" in app_js and "intradayChartTimer" in app_js and "drawMarketIntradayLoop" in app_js

    # 7. 驗證自動版本偵測 API (/api/v1/app/version) 與前端「升級至最新版本」開機提醒彈窗
    ver_resp = client.get("/api/v1/app/version")
    assert ver_resp.status_code == 200
    ver_body = ver_resp.json()
    assert ver_body["pwa_version"] == "v29" and ver_body["pwa_version_num"] == 29
    assert "no-store" in ver_resp.headers.get("cache-control", "")
    assert client.get("/api/v1/health").json()["pwa_version"] == "v29"
    assert "checkAppVersionUpdate" in app_js and "openAppUpdateModal" in app_js and "升級至最新版本" in app_js

    # 8. 驗證大股東週報改版：剔除零股 (exclude_odd_lots=true) 精準排除級距 1、移除 15 級距分佈並改為近 10 週大小股東持股明細＋VIP 持股人數
    from datetime import date as _d
    from database import SessionLocal
    from models.entities import Stock as _Stock, WeeklyTDCCChip as _TDCC

    with SessionLocal() as _db:
        if not _db.query(_Stock).filter_by(stock_id="6191").first():
            _db.add(_Stock(stock_id="6191", name="精成科", market="TWSE", industry="電子零組件業"))
        _db.query(_TDCC).filter_by(stock_id="6191").delete()
        for dt_v, h1, h2, h3, h15, p1, p2, p3, p15 in [
            (_d(2026, 12, 18), 18000, 35000, 14706, 62, 0.30, 15.21, 20.00, 56.74),
            (_d(2026, 12, 24), 17900, 34900, 14522, 64, 0.29, 15.10, 19.90, 57.00),
        ]:
            _db.add_all([
                _TDCC(stock_id="6191", data_date=dt_v, level=1, holders=h1, shares=1500000, ratio_pct=p1),
                _TDCC(stock_id="6191", data_date=dt_v, level=2, holders=h2, shares=75000000, ratio_pct=p2),
                _TDCC(stock_id="6191", data_date=dt_v, level=3, holders=h3, shares=100000000, ratio_pct=p3),
                _TDCC(stock_id="6191", data_date=dt_v, level=15, holders=h15, shares=285000000, ratio_pct=p15),
            ])
        _db.commit()

    c_inc = client.get("/api/v1/stocks/6191/chips?major_threshold_lots=1000&minor_threshold_lots=10&exclude_odd_lots=false").json()
    c_exc = client.get("/api/v1/stocks/6191/chips?major_threshold_lots=1000&minor_threshold_lots=10&exclude_odd_lots=true").json()
    assert c_exc["summary"]["minor_holders"] < c_inc["summary"]["minor_holders"]
    assert c_inc["summary"]["minor_holders"] - c_exc["summary"]["minor_holders"] == 17900
    assert c_exc["history"][-1]["total_holders"] < c_inc["history"][-1]["total_holders"]
    assert "最新集保 15 級距分佈" not in app_js
    assert "近 10 週大小股東持股明細" in app_js and "剔除零股" in app_js and "data-maj-tbl" in app_js
    cache_service.clear()


def test_email_otp_verification_and_strict_validation(client: TestClient, monkeypatch):
    """驗證 Email 註冊嚴格格式檢核、6 位數信箱驗證碼（未驗證不可登入）、60 秒重發冷卻，以及 Google 登入免驗證碼。"""
    import config as cfg_mod
    import services.auth_service as auth_svc

    sent_codes: list[tuple[str, str]] = []

    def fake_send_email(to_email: str, code: str, display_name: str = "") -> str:
        sent_codes.append((to_email, code))
        return "mock_resend"

    monkeypatch.setenv("CHIP_EMAIL_VERIFICATION_REQUIRED", "true")
    cfg_mod.get_settings.cache_clear()
    monkeypatch.setattr(auth_svc, "send_verification_email", fake_send_email)

    try:
        # 1. 不合法信箱、拼錯網域、拋棄式信箱必須直接跳出中文提醒並拒絕註冊
        for bad_email, expect_kw in [
            ("not-an-email", "@"),
            ("abc..def@gmail.com", "點號"),
            ("tester@gamil.com", "gmail.com"),
            ("tester@mailinator.com", "臨時"),
            ("tester@domain.123", "網域"),
        ]:
            r_bad = client.post(
                "/api/v1/auth/register",
                json={"email": bad_email, "password": "Password123", "display_name": "Bad", "accepted_disclaimer": True},
            )
            assert r_bad.status_code == 400, f"{bad_email} should be rejected, got {r_bad.status_code}: {r_bad.text}"
            assert expect_kw in r_bad.json()["detail"]

        # 2. 合法信箱註冊 -> 不可直接核發 access_token，必須寄出 6 位數驗證碼並進入待驗證狀態
        target_email = "otp.tester@gmail.com"
        r_reg = client.post(
            "/api/v1/auth/register",
            json={"email": target_email, "password": "Password123", "display_name": "OTP測試員", "accepted_disclaimer": True},
        )
        assert r_reg.status_code == 200, r_reg.text
        reg_j = r_reg.json()
        assert reg_j["requires_email_verification"] is True
        assert "access_token" not in reg_j
        assert len(sent_codes) == 1 and sent_codes[0][0] == target_email and len(sent_codes[0][1]) == 6
        otp_code = sent_codes[0][1]

        # 3. 尚未驗證前嘗試密碼登入 -> 強制阻擋（HTTP 403 + EMAIL_NOT_VERIFIED:）
        r_login_blocked = client.post(
            "/api/v1/auth/login",
            json={"email": target_email, "password": "Password123"},
        )
        assert r_login_blocked.status_code == 403
        assert r_login_blocked.json()["detail"].startswith("EMAIL_NOT_VERIFIED:")

        # 4. 60 秒冷卻內重寄驗證碼 -> 回 429 防濫發
        r_resend_fast = client.post("/api/v1/auth/resend-verification", json={"email": target_email})
        assert r_resend_fast.status_code == 429

        # 5. 輸入錯誤驗證碼 -> 400 並扣減剩餘次數
        r_wrong = client.post("/api/v1/auth/verify-email", json={"email": target_email, "code": "000000" if otp_code != "000000" else "999999"})
        assert r_wrong.status_code == 400
        assert "不正確" in r_wrong.json()["detail"]

        # 6. 輸入正確 6 位數驗證碼 -> 正式啟用帳號並核發 JWT，之後密碼登入立即放行
        r_ok = client.post("/api/v1/auth/verify-email", json={"email": target_email, "code": otp_code})
        assert r_ok.status_code == 200, r_ok.text
        ok_j = r_ok.json()
        assert ok_j["access_token"]
        assert ok_j["user"]["email"] == target_email
        assert ok_j["user"]["email_verified"] is True

        r_login_ok = client.post("/api/v1/auth/login", json={"email": target_email, "password": "Password123"})
        assert r_login_ok.status_code == 200 and r_login_ok.json()["access_token"]

        # 7. Google 帳號登入免驗證碼直接啟用
        monkeypatch.setenv("CHIP_GOOGLE_CLIENT_ID", "test-google-client-id.apps.googleusercontent.com")
        cfg_mod.get_settings.cache_clear()

        class _FakeResp:
            status_code = 200

            def json(self):
                return {
                    "aud": "test-google-client-id.apps.googleusercontent.com",
                    "sub": "google-sub-otp-bypass",
                    "email": "google.direct@gmail.com",
                    "email_verified": "true",
                    "name": "Google直登測試",
                    "picture": "",
                }

        orig_client_get = auth_svc.httpx.Client.get

        def _selective_get(self, url, *a, **kw):
            if "googleapis.com" in str(url):
                return _FakeResp()
            return orig_client_get(self, url, *a, **kw)

        monkeypatch.setattr(auth_svc.httpx.Client, "get", _selective_get)
        r_google = client.post(
            "/api/v1/auth/google",
            json={"id_token": "fake.google.jwt.token.for.testing.123456", "accepted_disclaimer": True},
        )
        assert r_google.status_code == 200, r_google.text
        assert r_google.json()["access_token"]
        assert r_google.json()["user"]["email_verified"] is True

        # 8. 前端 app.js 檢核與驗證碼流程檢查
        app_js = client.get("/app/app.js").text
        assert "validateClientEmail" in app_js
        assert "/auth/verify-email" in app_js and "/auth/resend-verification" in app_js
        assert "EMAIL_NOT_VERIFIED:" in app_js

        # 9. 超級總管後台「刪除帳號」：連動清除到價通知與追蹤分點、禁止刪除超級總管、一般會員禁止呼叫
        from database import SessionLocal
        from models.entities import User as _User

        with SessionLocal() as _db:
            _adm = _db.query(_User).filter_by(email="johngerlee@gmail.com").first()
            assert _adm is not None
            admin_token = auth_svc.create_access_token(_adm)
            admin_id = _adm.id
        target_id = ok_j["user"]["id"]
        target_token = ok_j["access_token"]

        # 先替目標會員建立一筆到價通知與追蹤分點，確保刪除帳號時一併級聯清除不觸發外鍵錯誤
        assert client.post(
            "/api/v1/alerts",
            headers={"Authorization": f"Bearer {target_token}"},
            json={"stock_id": "2330", "alert_type": "price_above", "threshold_value": 2500.0},
        ).status_code == 200
        assert client.post(
            "/api/v1/tracked-brokers",
            headers={"Authorization": f"Bearer {target_token}"},
            json={"broker_code": "9268", "broker_name": "凱基台北", "note": "測試分點"},
        ).status_code == 200

        # 一般會員呼叫刪除 -> 403
        assert client.delete(
            f"/api/v1/admin/users/{target_id}",
            headers={"Authorization": f"Bearer {target_token}"},
        ).status_code == 403

        # 超級總管刪除自己 -> 400
        assert client.delete(
            f"/api/v1/admin/users/{admin_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
        ).status_code == 400

        # 超級總管永久刪除一般會員 -> 200 且級聯清除通知與分點，之後該帳號無法再登入
        r_del = client.delete(
            f"/api/v1/admin/users/{target_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert r_del.status_code == 200, r_del.text
        del_j = r_del.json()
        assert del_j["status"] == "deleted" and del_j["deleted_email"] == target_email
        assert del_j["deleted_alerts"] >= 1 and del_j["deleted_brokers"] >= 1
        assert client.post("/api/v1/auth/login", json={"email": target_email, "password": "Password123"}).status_code == 401
        admin_html = client.get("/admin").text
        assert 'data-act="delete"' in admin_html and "刪除" in admin_html

        # 10. 驗證 Render-proof HTTPS 443 寄信通道（Brevo API 與 Google Apps Script Webhook）
        captured_posts: list[tuple[str, dict, dict]] = []

        class _FakeMailResp:
            status_code = 201
            text = '{"ok": true}'

        orig_client_post = auth_svc.httpx.Client.post

        def _selective_post(self, url, *a, **kw):
            u = str(url)
            if "brevo.com" in u or "script.google.com" in u:
                captured_posts.append((u, kw.get("headers") or {}, kw.get("json") or {}))
                return _FakeMailResp()
            return orig_client_post(self, url, *a, **kw)

        monkeypatch.undo()
        monkeypatch.setattr(auth_svc.httpx.Client, "post", _selective_post)
        # 10a. Brevo HTTPS API
        monkeypatch.setenv("CHIP_BREVO_API_KEY", "xkeysib-test-brevo-key")
        monkeypatch.setenv("CHIP_EMAIL_FROM", "籌碼追追追 <johngerlee@gmail.com>")
        cfg_mod.get_settings.cache_clear()
        assert auth_svc.send_verification_email("friend@gmail.com", "654321", "好友") == "brevo"
        assert captured_posts[-1][0] == auth_svc.BREVO_API_URL
        assert captured_posts[-1][1]["api-key"] == "xkeysib-test-brevo-key"
        assert captured_posts[-1][2]["sender"]["email"] == "johngerlee@gmail.com"
        assert "654321" in captured_posts[-1][2]["subject"]

        # 10b. Google Apps Script HTTPS Webhook
        monkeypatch.setenv("CHIP_BREVO_API_KEY", "")
        monkeypatch.setenv("CHIP_EMAIL_WEBHOOK_URL", "https://script.google.com/macros/s/TEST_DEPLOY_ID/exec")
        monkeypatch.setenv("CHIP_EMAIL_WEBHOOK_SECRET", "my-gas-secret")
        cfg_mod.get_settings.cache_clear()
        assert auth_svc.send_verification_email("friend2@gmail.com", "112233", "好友2") == "webhook"
        assert "script.google.com" in captured_posts[-1][0]
        assert captured_posts[-1][2]["secret"] == "my-gas-secret"
        assert captured_posts[-1][2]["to"] == "friend2@gmail.com"
        assert "112233" in captured_posts[-1][2]["subject"]
    finally:
        monkeypatch.setenv("CHIP_EMAIL_VERIFICATION_REQUIRED", "false")
        cfg_mod.get_settings.cache_clear()















