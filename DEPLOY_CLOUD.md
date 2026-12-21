# 《籌碼大股東》Render 雲端平台部署與 iOS 連線指南

本指南專為 **Windows 開發者**設計，使用 **Render Blueprint（一鍵部署 FastAPI + 新加坡區 PostgreSQL）＋ GitHub Actions（免費盤後／週更抓資料與 macOS 雲端編譯驗證）**，全程免付費即可完成雲端上線。

---

## 步驟一：將專案推送至 GitHub

1. 登入 [GitHub](https://github.com) 並建立一個新的空 Repository（例：`chip-shareholder-app`，可設為 Private 或 Public）。
2. 在 Windows 開啟 PowerShell，進入 `chip_shareholder_app` 目錄並執行（將 `<你的帳號>` 換成你的 GitHub 帳號）：

```powershell
cd "f:\我的雲端硬碟\300程式開發\籌碼大股東\chip_shareholder_app"
git init
git branch -M main
git add .
git commit -m "Initial commit: ChipShareholderApp backend + iOS + Render Blueprint"
git remote add origin https://github.com/<你的帳號>/chip-shareholder-app.git
git push -u origin main
```

---

## 步驟二：在 Render 一鍵部署 FastAPI + PostgreSQL（Blueprint）

1. 前往 [Render Dashboard](https://dashboard.render.com/)，使用 GitHub 帳號登入。
2. 點擊右上角 **New +** → 選擇 **Blueprint**。
3. 連結剛剛建立的 `chip-shareholder-app` Repository（若看不到請點 *Configure account* 授權該 Repo）。
4. Render 會自動讀取專案根目錄的 [`render.yaml`](./render.yaml)，預覽以下兩項服務（皆已設定為 **Singapore 新加坡機房**、**Free 免費方案**）：
   - **PostgreSQL 資料庫**：`chip-shareholder-db`
   - **Python Web API**：`chip-shareholder-api`（自動帶入資料庫連線與隨機產生的 `CHIP_ETL_SECRET`）
5. 點擊 **Apply**，等待約 2～4 分鐘完成建置與啟動。
6. 啟動完成後，記下畫面上方的專屬 HTTPS 網址（例如 `https://chip-shareholder-api.onrender.com`）。

### 驗證雲端 API 是否上線成功
在瀏覽器開啟：
- API 狀態檢查：`https://<你的網址>.onrender.com/api/v1/health`（應回傳 `"status": "ok"` 與 `"stock_count": 20`）
- 互動式 Swagger API 文件：`https://<你的網址>.onrender.com/docs`（可直接於網頁點擊測試大盤、籌碼排行、策略選股與個股雙軸資料）

> **Render 免費方案小提醒**：
> - Web Service 閒置 15 分鐘後會自動休眠，下次連線需約 30 秒冷啟動。
> - Render Free PostgreSQL 資料庫有 30 天到期限制（到期後可重新建立，或免費改用 **Supabase PostgreSQL**，只需把 Render 的 `CHIP_DATABASE_URL` 環境變數換成 Supabase 連線字串即可永久保留資料）。

---

## 步驟三：啟用免費自動抓台股資料排程（GitHub Actions）

專案已內建 [`.github/workflows/etl_schedule.yml`](./.github/workflows/etl_schedule.yml)，免費幫你定時喚醒 Render 並抓取最新台股公開資料：
- **每週一～五 15:45（台北時間）**：自動抓取證交所／櫃買收盤行情與三大法人買賣超。
- **每週五 21:45（台北時間）**：自動抓取 TDCC 集保戶股權分散表。

### 設定方式（僅需設定 2 個 Secret）
1. 在 Render Dashboard 進入 `chip-shareholder-api` → 左側選單 **Environment** → 複製自動產生的 `CHIP_ETL_SECRET` 值。
2. 回到你的 GitHub Repository → **Settings** → **Secrets and variables** → **Actions** → 點擊 **New repository secret**，新增兩筆：
   - `RENDER_API_URL`：填入 `https://<你的網址>.onrender.com`（不含尾端斜線）
   - `CHIP_ETL_SECRET`：貼上剛剛從 Render 複製的金鑰值
3. 切換到 GitHub 上方分頁 **Actions** → 點選 **Daily & Weekly Taiwan Stock ETL** → 點擊 **Run workflow** 即可立即手動測試抓資料！

---

## 步驟四：在 Windows 上驗證與後續打包 iOS App

### 4-1. 立即於雲端驗證 iOS SwiftUI 編譯（免 Mac）
專案已內建 [`.github/workflows/ios_build.yml`](./.github/workflows/ios_build.yml)：
1. 推送至 GitHub 後，前往 **Actions** → **iOS Cloud Build Check (macOS)**。
2. 點擊 **Run workflow**，GitHub 會自動啟動雲端 macOS 15 機器安裝 `XcodeGen` 並完整編譯 `ChipShareholderApp`，確認 Swift 程式無編譯錯誤。

### 4-2. 讓 iOS App 連上你剛部署的雲端 API
你有兩種方式將 iOS App 指向 Render 雲端網址：
- **方式 A（在 App 內即時切換）**：打開 App → 底部第 5 個分頁「**設定通知**」→ 將「後端 API URL」改為 `https://<你的網址>.onrender.com/api/v1`。
- **方式 B（修改預設值後打包）**：將 [`ios/ChipShareholderApp/App/AppState.swift`](./ios/ChipShareholderApp/App/AppState.swift) 與 [`ios/ChipShareholderApp/Services/APIClient.swift`](./ios/ChipShareholderApp/Services/APIClient.swift) 中的預設網址改為你的 Render 網址。

### 4-3. 後續上架 TestFlight / 安裝至 iPhone 實機（兩種途徑）
1. **使用 Mac（或租用雲端 Mac，如 MacStadium / MacinCloud）**：
   ```bash
   brew install xcodegen
   cd chip_shareholder_app/ios
   xcodegen generate
   open ChipShareholderApp.xcodeproj
   ```
   於 Xcode 登入 Apple ID → 選取你的 iPhone 或點選 *Product → Archive* 上傳 TestFlight。
2. **無 Mac 全雲端上架（Codemagic / GitHub Actions + Apple Developer 帳號）**：
   準備 Apple Developer 帳號（US\$99/年）與 App Store Connect API Key 後，即可直接透過雲端 CI 自動簽章並推送到你的 iPhone TestFlight 安裝。
