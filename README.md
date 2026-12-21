# 籌碼大股東（ChipShareholderApp）

《籌碼大股東》iOS App 完整專案：包含 **Python FastAPI 後端＋ETL 爬蟲＋核心籌碼運算引擎**，以及 **SwiftUI + Swift Charts iOS 客戶端（iOS 16+ / MVVM / async-await）**。

詳細系統與介面設計請見 [SPEC.md](./SPEC.md)。

---

## 目錄結構

```text
chip_shareholder_app/
├── backend/
│   ├── api/             # FastAPI RESTful API 路由
│   ├── models/          # SQLAlchemy 2.0 ORM 與 Pydantic v2 Schemas
│   ├── scrapers/        # TDCC 週集保、TWSE/TPEx 日行情與法人爬蟲、APScheduler 排程、報價轉接器
│   ├── services/        # 動態張數門檻切分、時間軸對齊、多因子策略選股、快取與 APNs 服務
│   ├── tests/           # pytest 單元與 API 整合測試
│   ├── main.py          # FastAPI 進入點
│   └── seed_data.py     # 20 檔代表性台股 12 週集保 + 60 日 K 線與分點模擬種子
├── ios/
│   ├── project.yml      # XcodeGen 專案設定檔
│   └── ChipShareholderApp/
│       ├── App/         # ChipShareholderApp、AppState、FeatureFlags（Freemium VIP）
│       ├── Models/      # Stock、ChipData、MarketOverview、WatchlistGroup、StrategyFilter
│       ├── Services/    # APIClient（含離線 Mock Fallback）、PersistenceService、PushNotificationService
│       ├── ViewModels/  # 五大主頁非同步資料管理
│       ├── Views/       # 自選股、三層吸頂籌碼排行／大盤、策略選股、個股詳情、設定通知、Swift Charts 圖表
│       └── Resources/   # Info.plist
└── SPEC.md
```

---

## 一、啟動後端 API（Windows / macOS）

```bash
cd chip_shareholder_app/backend
py -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

- 首次啟動會自動建立 SQLite 資料表並植入 20 檔台股樣本資料（可於 Swagger UI `http://127.0.0.1:8000/docs` 立即測試）。
- 生產環境可設定環境變數切換 PostgreSQL、Redis 與定時排程：
  ```bash
  CHIP_DATABASE_URL="postgresql+psycopg://user:pass@localhost:5432/chip_db"
  CHIP_REDIS_URL="redis://localhost:6379/0"
  CHIP_ENABLE_SCHEDULER=true
  ```
- 手動觸發真實公開資料抓取（需對外網路）：
  - `POST /api/v1/etl/run?source=tdcc`（TDCC 集保戶股權分散表）
  - `POST /api/v1/etl/run?source=twse`（證交所每日收盤價）
  - `POST /api/v1/etl/run?source=tpex`（櫃買中心每日收盤價）
  - `POST /api/v1/etl/run?source=twse_inst`（證交所三大法人買賣超）

### 執行後端自動化測試
```bash
cd chip_shareholder_app/backend
pytest -v
```

---

## 二、在 macOS Xcode 建置與執行 iOS App

> 因 Xcode 與 iOS Simulator 僅支援 macOS，請將 `chip_shareholder_app/ios/` 複製或同步至 Mac 後執行：

### 方法 A：使用 XcodeGen 一鍵產生 `.xcodeproj`（推薦）
```bash
brew install xcodegen
cd chip_shareholder_app/ios
xcodegen generate
open ChipShareholderApp.xcodeproj
```

### 方法 B：直接於 Xcode 建立 App 並匯入原始碼
1. 在 Xcode 建立 iOS App（Interface: SwiftUI、Language: Swift、Minimum Deployment: iOS 16.0）。
2. 將 `ChipShareholderApp/` 內的 `App/`、`Models/`、`Services/`、`ViewModels/`、`Views/` 拖入專案。
3. 在 **Signing & Capabilities** 加入 `Push Notifications`（實機 APNs 推播用）。
4. 若後端跑在同台 Mac，預設 `http://127.0.0.1:8000/api/v1` 可於 Simulator 直接連線；若以實體 iPhone 測試，請至 App 內的「設定與通知」將 API URL 改為 Mac 區網 IP（如 `http://192.168.1.10:8000/api/v1`），或開啟「強制離線模擬模式（Mock）」直接預覽完整 UI 與 Swift Charts。
