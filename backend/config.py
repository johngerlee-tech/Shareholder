from __future__ import annotations

import os
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "籌碼追追追 API"
    app_version: str = "2.0.0"
    api_prefix: str = "/api/v1"

    # 預設使用本機 SQLite，生產環境可設定為 postgresql+psycopg://user:pass@host:5432/chip_db
    database_url: str = "sqlite:///./chip_shareholder.db"

    # 可選 Redis 快取，未設定或連線失敗時自動退回記憶體 TTL 快取
    redis_url: str | None = None
    cache_ttl_seconds: int = 300

    # 外部 Open Data 端點
    tdcc_opendata_url: str = "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5"
    twse_stock_day_all_url: str = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    twse_t86_url: str = "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999"
    tpex_daily_quotes_url: str = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"

    # APNs 推播組態（正式環境透過環境變數注入）
    apns_team_id: str = ""
    apns_key_id: str = ""
    apns_bundle_id: str = "com.chipshareholder.app"
    apns_use_sandbox: bool = True

    # 排程與安全控制
    enable_scheduler: bool = False
    auto_seed_if_empty: bool = True
    etl_secret: str = ""

    # 第三方資料源 API 金鑰（選填：填入後自動升級真實券商分點與更高額度基本面）
    finmind_token: str = ""
    fugle_api_key: str = ""

    # 外部即時推播通道（選填：Telegram Bot / LINE Messaging API / 自訂 Webhook，免上架即可收手機通知）
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    line_channel_access_token: str = ""
    line_user_id: str = ""
    push_webhook_url: str = ""

    # 會員認證與 Google OAuth 登入設定（商用 VIP 金流留待上架時補齊）
    auth_jwt_secret: str = ""
    google_client_id: str = ""
    super_admin_emails: str = "johngerlee@gmail.com"

    # 信箱驗證碼（OTP）與寄信服務設定（優先 HTTPS 443 通道：Brevo / Google Apps Script Webhook / Resend，其次 SMTP；Google 登入自動免收驗證碼）
    email_verification_required: bool = True
    brevo_api_key: str = ""
    email_webhook_url: str = ""
    email_webhook_secret: str = ""
    resend_api_key: str = ""
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = False
    email_from: str = ""

    @property
    def resolved_database_url(self) -> str:
        """優先支援 CHIP_DATABASE_URL 或 Render 注入之 DATABASE_URL，並自動轉換為 psycopg v3 格式"""
        raw = self.database_url
        if raw == "sqlite:///./chip_shareholder.db" and os.getenv("DATABASE_URL"):
            raw = os.environ["DATABASE_URL"]
        if raw.startswith("postgres://"):
            return raw.replace("postgres://", "postgresql+psycopg://", 1)
        if raw.startswith("postgresql://") and "+psycopg" not in raw:
            return raw.replace("postgresql://", "postgresql+psycopg://", 1)
        return raw

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="CHIP_",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
