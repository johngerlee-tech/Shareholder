# 《籌碼大股東》iOS App 設計規格書與系統架構（SPEC）

## 1. 專案定位與技術架構

| 項目 | 技術選型 | 說明 |
|---|---|---|
| **iOS 客戶端** | Swift 5.9+、SwiftUI、iOS 16+（SwiftData 採 iOS 17+ 並附 iOS 16 JSON 儲存相容層） | MVVM + `async/await`、支援深色模式與 iPhone / Mac Catalyst |
| **圖表引擎** | 原生 Swift Charts | 雙軸股價／大戶持股趨勢圖、K 線（OHLC）+ 均線 + 成交量柱狀圖、Sparkline 迷你趨勢線 |
| **後端框架** | Python 3.11+、FastAPI、SQLAlchemy 2.0、Pydantic v2 | RESTful API，支援非同步與 OpenAPI 文件 |
| **資料庫與快取** | PostgreSQL（本機開發可無痛切換 SQLite）+ Redis（附記憶體 TTL Fallback） | 支援大規模時序查詢與盤中快取分流 |
| **排程與推播** | APScheduler / Cron / Cloud Scheduler + APNs | 每日盤後行情法人、每週五盤後 TDCC 集保、即時到價／週更推播 |
| **商業權限** | Freemium + Feature Flag | 免費版（基礎集保查詢、群組上限 2 組、近 26 週歷史）vs. VIP（完整歷史、進階策略選股、無限群組、無廣告） |

---

## 2. 系統四層架構設計

### 2.1 資料擷取與清洗層（ETL Pipeline）
1. **週頻率集保資料（TDCC Open Data）**
   - 來源：`https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5`（每週五盤後／週末更新）
   - 結構：解析 1～15 級距（1-999股 至 1,000,001股以上）持股人數、股數、佔集保庫存比例，涵蓋 1,700+ 檔上市、上櫃、興櫃股票。
   - 清洗：統一股票代號、剔除合計列（第 17 級距做總數校驗）、計算各級距累計股數與佔比。
2. **日頻率籌碼與行情（TWSE / TPEx Open API）**
   - 來源：證交所 `STOCK_DAY_ALL`、`T86`（三大法人）、`MI_MARGN`（融資融券）、`TWTB4U`（當沖）、注意／處置股公告；櫃買中心對應 Open API。
   - 大盤總覽：加權指數、櫃買指數、漲跌家數比、三大法人買賣超金額（億元）、融資融券餘額變化、台指期外資未平倉淨口數、散戶小台多空比。
3. **盤中即時報價與券商分點分流**
   - 提供統一 `QuoteProvider` 與 `BrokerBranchProvider` 抽象介面，可串接證交所 MIS、永豐 Shioaji 或富果 Fugle，經由 Redis 快取分流降低高併發壓力，並計算關鍵支撐／壓力價位。
4. **季頻率基本面與財經新聞**
   - 整合 MOPS / FinMind 營收、毛利率、營益率、淨利率、ROE、ROA、董監持股比例與個股相關財經新聞聚合。

### 2.2 核心演算法與指標運算邏輯
1. **動態門檻切分（Dynamic Threshold Filtering）**
   - TDCC 15 級距對應張數：
     - 級距 1～5：`≤ 10 張`（預設小股東門檻可選 10 / 50 張）
     - 級距 12：`400～600 張`（`> 400 張` 起點）
     - 級距 13：`600～800 張`（`> 600 張` 起點）
     - 級距 14：`800～1,000 張`（`> 800 張` 起點）
     - 級距 15：`> 1,000 張`（千張大戶）
   - 使用者可依個股股本大小自訂「大股東張數門檻」（如 `400`、`600`、`800`、`1000` 張）與「小股東張數門檻」（如 `10`、`50` 張），後端即時重算最新持股比例、人數、週增減（% / 張數）與連買／連賣週數。
2. **多維度策略選股器（Multi-Factor Screener）**
   - **千張大戶核心模型**：大戶持股週增 + 內部人（董監）持股穩定（月變動 ≥ -0.5%）+ 外資與投信近 5 日合計買超。
   - **大戶連買散戶連賣**：大股東持股連續 ≥ 2 週上升，同時小股東人數／持股連續下降。
   - **主力融資同步策略**：大戶持股增加 + 法人買超 + 融資適度增溫且股價站上 20 日均線。
   - **外資投信同買焦點**：外資與投信連續買超天數 ≥ 3 日。
3. **量價與籌碼時間軸對齊（Time-Series Alignment）**
   - 將「週頻率」TDCC 集保數據以每個資料基準日（通常為週五）映射至「日頻率」OHLCV K 線時間軸，對每個交易日向前對齊（Forward-fill / As-of Join）最近一期集保大戶比例，使雙軸圖表能精準呈現股價與籌碼的同步或背離。

### 2.3 客戶端架構與介面規範（五大主頁 Bottom Tab Bar）

1. **Tab 1｜自選股（Watchlist）**
   - 自訂群組分類（主題、產業、波段策略、持股狀態），免費版上限 2 組、VIP 無限組。
   - 每檔股票可獨立設定「大股東張數門檻」（400 / 600 / 800 / 1000 張）。
   - 列表欄位：股票名稱／代碼、最新股價、漲跌點數與漲跌幅（%）、大股東／小股東持股比例與週增減、簡易 Sparkline 趨勢圖、可切換檢視基本面指標（營收、毛利率、營益率、淨利率、ROE、ROA）。
2. **Tab 2｜籌碼排行／大盤（Ranking & Market Overview，三層架構）**
   - **上層｜大盤資訊總覽**：加權指數／櫃買指數卡片、漲跌家數比橫向比例條、三大法人買賣超（億元）、融資融券變化、台指期外資未平倉淨口數、散戶小台多空比（點擊卡片可展開完整詳情 Sheet）。
   - **中層｜Sticky 雙層切換列**：
     - 第一列：市場範圍（全部／上市／上櫃／興櫃）
     - 第二列：排行維度（集保大股東週更、法人籌碼日更 1/5/20 日、行情與熱度、警示與特殊籌碼）
     - 固定標註資料基準日期（明確區分「集保週更日」與「行情日更日」，避免混看）。
   - **下層｜排行清單**（預設前 50 名，支援升降冪切換與低流動性成交量篩選）：
     - 左側 40%：名次、股票名稱、代號、市場標籤（市／櫃／興）
     - 中間 25%：最新股價、漲跌幅（%）
     - 右側 35%：動態主／次籌碼數值
     - 互動：點擊進入個股詳情對應分頁；左滑／長按可快速「加入自選」或「設定到價通知」。
3. **Tab 3｜策略選股（Strategy Screener）**
   - 內建多組籌碼與法人複合策略（千張大戶＋內部人穩定＋外投連買、大戶連買散戶連賣、主力融資策略等），支援自訂參數篩選（最小大戶門檻、最小連續買超日數、內部人持股下限、排除低流動性）。
   - 支援免費／VIP 權限控管（進階策略卡片顯示 VIP 標記與解鎖預覽）。
4. **Tab 4｜個股搜尋與詳情（Stock Detail）**
   - 頂部固定資訊列：最新報價、漲跌點數與漲跌幅、股票代號／名稱、市場別、自選星號與到價通知按鈕。
   - 四大分段內容：
     1. **技術走勢**：日 K 線（開高低收）、MA5/MA20 均線、成交量柱狀圖、支撐／壓力價位。
     2. **籌碼動向**：股價與大戶持股雙軸對齊趨勢圖（Swift Charts）、動態張數門檻切換器、集保 15 級距分佈條、外資／投信／自營商買賣超、券商分點買超／賣超前五大排行。
     3. **基本面**：單月營收與年增率、毛利率、營益率、淨利率、ROE、ROA、董監持股比例。
     4. **相關新聞**：個股即時財經新聞與情緒標籤。
5. **Tab 5｜設定與通知（Settings & Alerts）**
   - 自訂追蹤券商分點管理（新增／刪除關注分點，如凱基台北、摩根大通、元大總公司等）。
   - 到價通知門檻管理（突破／跌破價位、大戶單週增減幅度警示）。
   - 推播開關（週五集保更新推播、盤後法人更新推播、自選股警示推播，串接 APNs 註冊流程）。
   - 顯示與帳號設定（深色模式、模擬／線上 API 切換、VIP 訂閱 Feature Flag 測試開關）。

---

## 3. RESTful API 規格摘要

| Method | Endpoint | 說明 |
|---|---|---|
| `GET` | `/api/v1/health` | 系統健康檢查與最新資料日期 |
| `GET` | `/api/v1/market/overview` | 大盤總覽（加權／櫃買、漲跌家數比、三大法人、融資融券、期貨與小台多空比） |
| `GET` | `/api/v1/rankings` | 籌碼排行榜（市場別、維度、週期 1/5/20 日、排序方向、排除低量、大戶門檻、前 50 名） |
| `GET` | `/api/v1/stocks` | 股票搜尋與清單查詢 |
| `GET` | `/api/v1/stocks/{stock_id}` | 個股完整詳情（即時報價、基本面、最新集保動態門檻計算、新聞） |
| `GET` | `/api/v1/stocks/{stock_id}/charts/aligned` | 週集保與日 K 線時間軸對齊資料（供雙軸圖表與 K 線圖渲染） |
| `GET` | `/api/v1/stocks/{stock_id}/chips` | 個股集保 15 級距歷史與自訂大／小股東門檻重算結果 |
| `GET` | `/api/v1/stocks/{stock_id}/institutional` | 個股三大法人買賣超與融資融券日資料 |
| `GET` | `/api/v1/stocks/{stock_id}/brokers` | 個股券商分點進出排行 |
| `POST` | `/api/v1/strategies/screen` | 多維度複合策略選股（支援預設策略與自訂複合參數） |
| `GET` | `/api/v1/strategies/presets` | 取得系統預設策略清單與權限標記 |
| `GET/POST/DELETE` | `/api/v1/alerts` | 到價通知與籌碼異動推播規則管理 |
| `POST` | `/api/v1/devices/apns` | 註冊 iOS 裝置 APNs Token 與推播偏好 |
| `GET/POST/DELETE` | `/api/v1/tracked-brokers` | 使用者自訂追蹤券商分點清單 |
| `POST` | `/api/v1/etl/run` | 手動觸發指定 ETL 任務（TDCC / TWSE / TPEx / Seed） |

---

## 4. 資料庫主要資料表

- `stocks`: 股票基本資料（代號、名稱、市場別 `TWSE`/`TPEx`/`EMERGING`、產業別、發行股本、是否注意/處置股）
- `weekly_tdcc_chips`: 週頻率 TDCC 1～15 級距股權分散表（`stock_id`, `data_date`, `level`, `holders`, `shares`, `ratio_pct`）
- `daily_prices`: 日 K 線行情與交易熱度（`stock_id`, `trade_date`, `open`, `high`, `low`, `close`, `change`, `change_pct`, `volume`, `turnover`, `day_trade_ratio`）
- `daily_institutional`: 日三大法人與融資融券（`foreign_net`, `trust_net`, `dealer_net`, `margin_balance`, `margin_change`, `short_balance`, `short_change`）
- `market_overview`: 每日大盤總覽與期貨籌碼（加權／櫃買、漲跌平家數、法人金額、外資台指期淨口數、散戶小台多空比）
- `fundamentals`: 季基本面與董監持股（單月營收、YoY、毛利率、營益率、淨利率、ROE、ROA、董監持股比例與月變動）
- `broker_branch_trades`: 券商分點買賣超日報
- `stock_news`: 個股財經新聞
- `alert_rules` / `device_tokens` / `tracked_brokers`: 推播規則、APNs Token、自訂追蹤分點
