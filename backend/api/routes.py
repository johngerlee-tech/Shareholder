from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from config import get_settings
from database import SessionLocal, engine, get_db
from models.entities import (
    AlertRule,
    BrokerBranchTrade,
    DailyInstitutional,
    DailyPrice,
    DeviceToken,
    MarketOverview,
    Stock,
    StockNews,
    TrackedBroker,
    User,
)
from models.schemas import (
    AlertRuleCreate,
    AlertRuleDTO,
    AlignedChartResponseDTO,
    APNsRegisterRequest,
    BrokerBranchDTO,
    DailyInstitutionalDTO,
    HealthResponse,
    MarketOverviewDTO,
    RankingResponseDTO,
    StockChipDetailDTO,
    StockDetailResponseDTO,
    StockNewsDTO,
    StockSummaryDTO,
    StrategyPresetDTO,
    StrategyScreenRequest,
    StrategyScreenResponseDTO,
    TrackedBrokerCreate,
    TrackedBrokerDTO,
)
from scrapers.gov_major_scraper import backfill_gov_bank_20d
from scrapers.phase2_scraper import (
    sync_tpex_foreign_holdings,
    sync_tpex_sbl,
    sync_twse_day_trading,
    sync_twse_foreign_holdings,
    sync_twse_margin_trading,
    sync_twse_sbl,
    sync_warnings_and_dispositions,
)
from scrapers.route1_official_scraper import (
    sync_official_fundamentals,
    sync_taifex_futures_chips,
    sync_tpex_emerging_prices,
)
from scrapers.tdcc_scraper import sync_tdcc_weekly_data
from scrapers.twse_tpex_scraper import (
    sync_market_overview,
    sync_tpex_daily_prices,
    sync_tpex_institutional,
    sync_tpex_margin_trading,
    sync_twse_daily_prices,
    sync_twse_institutional,
)
from seed_data import seed_sample_database
from services.apns_service import apns_service
from services.auth_service import (
    admin_delete_member,
    admin_update_member,
    get_free_permissions,
    get_user_from_bearer,
    is_super_admin_email,
    login_local_user,
    login_with_google_id_token,
    register_local_user,
    require_super_admin,
    resend_local_email_code,
    serialize_user,
    update_free_permissions,
    verify_local_email_code,
)
from services.auto_sync import maybe_trigger_daily_catchup, warm_ranking_cache
from services.cache import cache_service
from services.chip_engine import (
    build_stock_summaries_batch,
    build_stock_summary,
    compute_aligned_chart,
    compute_broker_daily_report,
    compute_broker_main_force_series,
    compute_chip_detail,
    compute_inst_and_margin_series,
    compute_rankings,
    get_latest_dates,
    list_strategy_presets,
    run_strategy_screen,
)
from services.fundamentals_service import (
    diagnose_finmind_and_backups,
    fetch_dividend_series,
    fetch_earnings_series,
    fetch_revenue_series,
)
from services.history_sync import (
    ensure_real_stock_history,
    purge_demo_seed_data,
    trigger_background_stock_history,
)
from services.market_board import (
    compute_hot_stocks,
    compute_sector_performance,
    compute_taiex_contributions,
)
from services.realtime_and_news import (
    fetch_batch_intraday_sparklines,
    fetch_batch_realtime_quotes,
    fetch_intraday_data,
    fetch_market_intraday,
    fetch_market_news,
    fetch_media_news,
    fetch_multi_interval_kline,
    is_taiwan_market_open,
)

router = APIRouter()

_PWA_VERSION_CACHE: dict[str, object] | None = None
_PWA_RELEASE_NOTES = (
    "信箱註冊驗證碼安全防護、大股東週報近 10 週明細（支援剔除零股與 VIP 持股人數）與開盤即時走勢推進"
)


def get_server_pwa_version() -> tuple[str, int]:
    """自動從伺服器端 backend/pwa/app.js 讀取最新 PWA_VERSION（單一真相來源，零手動同步遺漏）"""
    global _PWA_VERSION_CACHE
    if _PWA_VERSION_CACHE is not None:
        return str(_PWA_VERSION_CACHE["ver"]), int(_PWA_VERSION_CACHE["num"])
    import re
    from pathlib import Path

    ver, num = "v1", 1
    try:
        app_js_path = Path(__file__).resolve().parents[1] / "pwa" / "app.js"
        txt = app_js_path.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'PWA_VERSION\s*=\s*"(v(\d+))"', txt)
        if m:
            ver, num = m.group(1), int(m.group(2))
    except Exception:
        pass
    _PWA_VERSION_CACHE = {"ver": ver, "num": num}
    return ver, num


@router.get("/app/version", tags=["System"])
def get_app_version_info(response: Response):
    """極速 0-DB 版本檢查端點（強制 no-store，供手機 PWA 開啟時自動偵測是否有新版本可升級）"""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    settings = get_settings()
    pwa_ver, pwa_num = get_server_pwa_version()
    return {
        "app_name": settings.app_name,
        "api_version": settings.app_version,
        "pwa_version": pwa_ver,
        "pwa_version_num": pwa_num,
        "release_notes": _PWA_RELEASE_NOTES,
        "force_update": False,
    }


def _optional_user_id(db: Session, authorization: str | None) -> int | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        return get_user_from_bearer(db, authorization).id
    except HTTPException:
        return None


@router.api_route("/health", methods=["GET", "HEAD"], response_model=HealthResponse, tags=["System"])
def health_check():
    """極速健康檢查：命中快取時 0 DB 連線、非阻塞背景觸發補更，杜絕 Render 5 秒探活逾時"""
    settings = get_settings()
    pwa_ver, _ = get_server_pwa_version()
    if engine.dialect.name == "postgresql":
        maybe_trigger_daily_catchup()
    cached = cache_service.get_json("system:health_meta")
    if cached:
        cached.setdefault("pwa_version", pwa_ver)
        return HealthResponse(**cached)
    db = SessionLocal()
    try:
        latest_trade, latest_tdcc = get_latest_dates(db)
        resp = HealthResponse(
            status="ok",
            app_name=settings.app_name,
            version=settings.app_version,
            pwa_version=pwa_ver,
            latest_trade_date=latest_trade,
            latest_tdcc_date=latest_tdcc,
            stock_count=db.query(Stock).count(),
        )
    finally:
        db.close()
    if engine.dialect.name == "postgresql":
        cache_service.set_json("system:health_meta", resp.model_dump(mode="json"), ttl_seconds=300)
    return resp


@router.get("/auth/config", tags=["Auth"])
def get_auth_config(db: Session = Depends(get_db)):
    settings = get_settings()
    return {
        "google_enabled": bool(settings.google_client_id),
        "google_client_id": settings.google_client_id,
        "email_verification_required": bool(settings.email_verification_required),
        "email_delivery_configured": bool(
            settings.brevo_api_key
            or settings.email_webhook_url
            or settings.resend_api_key
            or (settings.smtp_host and settings.smtp_user and settings.smtp_password)
        ),
        "default_plan": "free",
        "vip_commerce_enabled": False,
        "free_permissions": get_free_permissions(db),
    }


@router.post("/auth/register", tags=["Auth"])
def auth_register(payload: dict, db: Session = Depends(get_db)):
    if payload.get("accepted_disclaimer") is not True:
        raise HTTPException(status_code=400, detail="請先詳閱並同意《使用者服務條款暨投資風險免責同意書》")
    return register_local_user(
        db,
        email=str(payload.get("email") or ""),
        password=str(payload.get("password") or ""),
        display_name=str(payload.get("display_name") or ""),
    )


@router.post("/auth/verify-email", tags=["Auth"])
def auth_verify_email(payload: dict, db: Session = Depends(get_db)):
    return verify_local_email_code(
        db,
        email=str(payload.get("email") or ""),
        code=str(payload.get("code") or ""),
    )


@router.post("/auth/resend-verification", tags=["Auth"])
def auth_resend_verification(payload: dict, db: Session = Depends(get_db)):
    return resend_local_email_code(
        db,
        email=str(payload.get("email") or ""),
    )


@router.post("/auth/login", tags=["Auth"])
def auth_login(payload: dict, db: Session = Depends(get_db)):
    return login_local_user(
        db,
        email=str(payload.get("email") or ""),
        password=str(payload.get("password") or ""),
    )


@router.post("/auth/google", tags=["Auth"])
def auth_google_login(payload: dict, db: Session = Depends(get_db)):
    if payload.get("accepted_disclaimer") is not True:
        raise HTTPException(status_code=400, detail="請先詳閱並同意《使用者服務條款暨投資風險免責同意書》")
    return login_with_google_id_token(db, id_token=str(payload.get("id_token") or ""))


@router.get("/auth/me", tags=["Auth"])
def auth_me(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    return {"user": serialize_user(user)}


@router.put("/auth/watchlist", tags=["Auth"])
def auth_sync_watchlist(
    payload: dict,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    import json
    user = get_user_from_bearer(db, authorization)
    groups = payload.get("groups")
    if not isinstance(groups, list):
        raise HTTPException(status_code=400, detail="groups 必須為陣列")
    # 權限檢核：免費版預設僅提供 5 檔權值股唯讀瀏覽，不允許自建或編修自選股；VIP 與超級總管完全開放
    perms = get_free_permissions(db)
    is_privileged = user.plan == "vip" or is_super_admin_email(user.email)
    if not is_privileged:
        if not perms.get("free_watchlist_editable", False):
            raise HTTPException(
                status_code=403,
                detail="免費版僅提供預設 5 檔台股權值股瀏覽，不支援編輯或自建自選股；請升級 VIP 或待管理員核准解鎖",
            )
        free_max = int(perms.get("free_watchlist_max_groups", 2))
        if len(groups) > free_max:
            raise HTTPException(status_code=403, detail=f"免費版自選群組上限為 {free_max} 組")
    user.watchlist_json = json.dumps(groups, ensure_ascii=False)
    db.commit()
    return {"status": "saved", "count": len(groups)}


@router.put("/auth/preferences", tags=["Auth"])
def auth_sync_preferences(
    payload: dict,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    """個人化設定雲端同步（各股大股東門檻、深色主題等，嚴格依登入帳號隔離）"""
    import json
    user = get_user_from_bearer(db, authorization)
    prefs = payload.get("preferences")
    if not isinstance(prefs, dict):
        raise HTTPException(status_code=400, detail="preferences 必須為物件")
    clean_prefs: dict = {}
    if isinstance(prefs.get("thresholds"), dict):
        clean_prefs["thresholds"] = prefs["thresholds"]
    if prefs.get("theme") in ("dark", "light"):
        clean_prefs["theme"] = prefs["theme"]
    if isinstance(prefs.get("major_days"), int):
        clean_prefs["major_days"] = prefs["major_days"]
    if isinstance(prefs.get("kline_interval"), str):
        clean_prefs["kline_interval"] = prefs["kline_interval"][:12]
    user.preferences_json = json.dumps(clean_prefs, ensure_ascii=False)
    db.commit()
    return {"status": "saved", "preferences": clean_prefs}


# ==================== 超級總管專屬管理後台 API（僅限 johngerlee@gmail.com） ====================


@router.get("/admin/users", tags=["Admin"])
def admin_list_users(
    q: str = Query("", description="搜尋 Email 或暱稱"),
    plan: str = Query("ALL", pattern="^(ALL|free|vip)$"),
    status: str = Query("ALL", pattern="^(ALL|pending|approved|rejected)$"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    admin_user = require_super_admin(db, authorization)
    all_users = db.query(User).order_by(User.created_at.desc()).all()
    serialized_all = [serialize_user(u, include_admin_fields=True) for u in all_users]

    stats = {
        "total_users": len(serialized_all),
        "vip_users": sum(1 for u in serialized_all if u["is_vip"]),
        "free_users": sum(1 for u in serialized_all if not u["is_vip"]),
        "pending_users": sum(1 for u in serialized_all if u["approval_status"] == "pending"),
        "approved_users": sum(1 for u in serialized_all if u["approval_status"] == "approved"),
    }

    q_clean = q.strip().lower()
    filtered = []
    for u in serialized_all:
        if plan != "ALL" and u["plan"] != plan:
            continue
        if status != "ALL" and u["approval_status"] != status:
            continue
        if q_clean and (q_clean not in u["email"].lower() and q_clean not in u["display_name"].lower()):
            continue
        filtered.append(u)

    return {
        "admin": admin_user.email,
        "stats": stats,
        "items": filtered,
    }


@router.patch("/admin/users/{user_id}", tags=["Admin"])
def admin_patch_user(
    user_id: int,
    payload: dict,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    admin_user = require_super_admin(db, authorization)
    updated = admin_update_member(
        db,
        admin_user,
        user_id,
        plan=payload.get("plan"),
        approval_status=payload.get("approval_status"),
        is_active=payload.get("is_active"),
        admin_note=payload.get("admin_note"),
    )
    return {"user": updated}


@router.post("/admin/users/{user_id}/approve-vip", tags=["Admin"])
def admin_approve_vip(
    user_id: int,
    payload: dict | None = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    """一鍵審批註冊會員於未參加商用繳費下直接升級 VIP"""
    admin_user = require_super_admin(db, authorization)
    note = (payload or {}).get("admin_note")
    updated = admin_update_member(
        db,
        admin_user,
        user_id,
        plan="vip",
        approval_status="approved",
        admin_note=note,
    )
    return {"status": "approved_vip", "user": updated}


@router.post("/admin/users/{user_id}/revoke-vip", tags=["Admin"])
def admin_revoke_vip(
    user_id: int,
    payload: dict | None = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    """降回免費版會員"""
    admin_user = require_super_admin(db, authorization)
    note = (payload or {}).get("admin_note")
    updated = admin_update_member(
        db,
        admin_user,
        user_id,
        plan="free",
        approval_status=(payload or {}).get("approval_status", "approved"),
        admin_note=note,
    )
    return {"status": "revoked_vip", "user": updated}


@router.delete("/admin/users/{user_id}", tags=["Admin"])
def admin_delete_user(
    user_id: int,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    """超級總管永久刪除指定一般會員帳號（含關聯之到價通知與追蹤分點；禁止刪除超級總管）"""
    admin_user = require_super_admin(db, authorization)
    return admin_delete_member(db, admin_user, user_id)


@router.get("/admin/permissions", tags=["Admin"])
def admin_get_permissions(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    admin_user = require_super_admin(db, authorization)
    return {"admin": admin_user.email, "free_permissions": get_free_permissions(db)}


@router.put("/admin/permissions", tags=["Admin"])
def admin_put_permissions(
    payload: dict,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    admin_user = require_super_admin(db, authorization)
    updated = update_free_permissions(db, admin_user, payload or {})
    return {"status": "saved", "admin": admin_user.email, "free_permissions": updated}


@router.get("/admin/diagnostics/finmind", tags=["Admin"])
def admin_diagnose_finmind(
    stock_id: str = Query("2330", description="抽測股票代號"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    """超級總管專屬：即時診斷 FinMind Token / 機房 IP 狀態、免 Token 備援來源與資料庫落地筆數"""
    admin_user = require_super_admin(db, authorization)
    report = diagnose_finmind_and_backups(db, stock_id=stock_id.strip() or "2330")
    return {"admin": admin_user.email, **report}


@router.get("/quotes/batch", tags=["Realtime"])
def get_batch_realtime_quotes(
    response: Response,
    ids: str = Query("", description="逗號分隔之股票代碼清單（最多 50 檔），同時回傳即時加權與櫃買指數"),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    id_list = [x.strip() for x in ids.split(",") if x.strip()]
    return fetch_batch_realtime_quotes(db, id_list)


@router.get("/quotes/sparklines", tags=["Realtime"])
def get_batch_intraday_sparklines(
    response: Response,
    ids: str = Query("", description="逗號分隔之股票代碼清單（最多 50 檔），回傳當日即時分時走勢縮圖與當日 OHLC"),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    id_list = [x.strip() for x in ids.split(",") if x.strip()]
    return fetch_batch_intraday_sparklines(db, id_list)


@router.get("/market/intraday", tags=["Market"])
def get_market_intraday_chart(
    response: Response,
    index: str = Query("TAIEX", pattern="^(TAIEX|TPEx|TPEX|OTC)$"),
    db: Session = Depends(get_db),
):
    """取得加權指數（TAIEX）或櫃買指數（TPEx）盤中 1 分鐘即時走勢圖與即時行情"""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return fetch_market_intraday(db, index_code=index)


@router.get("/market/contributions", tags=["Market"])
def get_market_contributions(
    limit: int = Query(20, ge=5, le=50),
    db: Session = Depends(get_db),
):
    """加權指數權值股貢獻點數（上漲 Top20 / 下跌 Top20）"""
    return compute_taiex_contributions(db, limit=limit)


@router.get("/market/sectors", tags=["Market"])
def get_market_sectors(
    market: str = Query("TWSE", pattern="^(TWSE|TPEx|TPEX|OTC)$"),
    db: Session = Depends(get_db),
):
    """上市／上櫃類股表現熱力圖與產業漲跌清單"""
    return compute_sector_performance(db, market=market)


@router.get("/market/hot", tags=["Market"])
def get_market_hot_stocks(
    kind: str = Query("gain", pattern="^(gain|loss|turnover|volume|turnover_rate)$"),
    scope: str = Query("LISTED", pattern="^(LISTED|EMERGING)$"),
    limit: int = Query(50, ge=10, le=100),
    db: Session = Depends(get_db),
):
    """熱門股五大即時排行（漲幅／跌幅／成交值／成交量／週轉率）"""
    return compute_hot_stocks(db, kind=kind, scope=scope, limit=limit)


@router.get("/market/news", tags=["News"])
def get_market_news_feed(
    tab: str = Query("focus", pattern="^(focus|watchlist)$"),
    ids: str = Query("", description="自選股新聞查詢用之逗號分隔股票代號"),
    limit: int = Query(20, ge=5, le=40),
    db: Session = Depends(get_db),
):
    """台股大盤焦點新聞或自選股新聞快訊"""
    id_list = [x.strip() for x in ids.split(",") if x.strip()]
    return fetch_market_news(db, tab=tab, stock_ids=id_list, limit=limit)


@router.get("/market/overview", response_model=MarketOverviewDTO, tags=["Market"])
def get_market_overview(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    is_pg = engine.dialect.name == "postgresql"
    cache_key = "market:overview:live" if is_pg else "market:overview"
    cached = cache_service.get_json(cache_key)
    if cached:
        return MarketOverviewDTO(**cached)

    row = db.query(MarketOverview).order_by(MarketOverview.trade_date.desc()).first()
    if not row:
        raise HTTPException(status_code=404, detail="尚無大盤總覽資料")
    _, latest_tdcc = get_latest_dates(db)

    trade_date = row.trade_date
    taiex_close = row.taiex_close
    taiex_change = row.taiex_change
    taiex_change_pct = row.taiex_change_pct
    taiex_volume_billion = row.taiex_volume_billion
    tpex_close = row.tpex_close
    tpex_change = row.tpex_change
    tpex_change_pct = row.tpex_change_pct
    tpex_volume_billion = row.tpex_volume_billion

    # 雲端正式環境：盤中即時覆寫鉅亨網／TWSE MIS 加權與櫃買即時點數與成交額（億元）；
    # 嚴格保留資料庫真實盤後籌碼基準日 trade_date，絕不將前一日法人／漲跌家數誤標成今日！
    if is_pg:
        try:
            live = fetch_batch_realtime_quotes(db, [])
            tx = live.get("taiex")
            tp = live.get("tpex")
            if tx and tx.get("price", 0) > 0:
                taiex_close = tx["price"]
                taiex_change = tx["change"]
                taiex_change_pct = tx["change_pct"]
                if tx.get("volume_billion", 0) > 0:
                    taiex_volume_billion = tx["volume_billion"]
            if tp and tp.get("price", 0) > 0:
                tpex_close = tp["price"]
                tpex_change = tp["change"]
                tpex_change_pct = tp["change_pct"]
                if tp.get("volume_billion", 0) > 0:
                    tpex_volume_billion = tp["volume_billion"]
        except Exception:
            pass

    dto = MarketOverviewDTO(
        trade_date=trade_date,
        tdcc_data_date=latest_tdcc,
        taiex_close=taiex_close,
        taiex_change=taiex_change,
        taiex_change_pct=taiex_change_pct,
        taiex_volume_billion=taiex_volume_billion,
        tpex_close=tpex_close,
        tpex_change=tpex_change,
        tpex_change_pct=tpex_change_pct,
        tpex_volume_billion=tpex_volume_billion,
        advancing_count=row.advancing_count,
        declining_count=row.declining_count,
        unchanged_count=row.unchanged_count,
        foreign_net_billion=row.foreign_net_billion,
        trust_net_billion=row.trust_net_billion,
        dealer_net_billion=row.dealer_net_billion,
        margin_balance_billion=row.margin_balance_billion,
        margin_change_billion=row.margin_change_billion,
        short_balance_lots=row.short_balance_lots,
        short_change_lots=row.short_change_lots,
        tx_foreign_oi_net=row.tx_foreign_oi_net,
        tx_foreign_oi_change=row.tx_foreign_oi_change,
        mtx_retail_ratio_pct=row.mtx_retail_ratio_pct,
    )
    ttl = (3 if is_taiwan_market_open() else 15) if is_pg else 120
    cache_service.set_json(cache_key, dto.model_dump(mode="json"), ttl_seconds=ttl)
    return dto


@router.get("/rankings", response_model=RankingResponseDTO, tags=["Rankings"])
def get_rankings(
    market: str = Query("ALL", pattern="^(ALL|TWSE|TPEx|EMERGING)$"),
    dimension: str = Query(
        "tdcc_major",
        pattern="^(tdcc_major|institutional|foreign_net|trust_net|gov_bank_net|major_broker_net|foreign_streak|trust_streak|foreign_ratio|trust_ratio|foreign_holding|margin_change|short_change|day_trade|volume_surge|disposition|attention|momentum|alert_special)$",
    ),
    period_days: int = Query(5, ge=1, le=60),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    exclude_low_volume: bool = Query(True),
    min_volume_lots: int = Query(300, ge=0),
    major_threshold_lots: int = Query(1000, ge=10, le=1000),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    res = compute_rankings(
        db=db,
        market=market,
        dimension=dimension,
        period_days=period_days,
        sort_order=sort_order,
        exclude_low_volume=exclude_low_volume,
        min_volume_lots=min_volume_lots,
        major_threshold_lots=major_threshold_lots,
        limit=limit,
    )
    if engine.dialect.name == "postgresql" and res.items and is_taiwan_market_open():
        try:
            live = fetch_batch_realtime_quotes(db, [x.stock_id for x in res.items[:50]])
            qmap = live.get("quotes") or {}
            for item in res.items:
                q = qmap.get(item.stock_id)
                if q and q.get("price", 0) > 0:
                    item.price = q["price"]
                    item.change = q["change"]
                    item.change_pct = q["change_pct"]
                    if q.get("volume", 0) > 0:
                        item.volume = q["volume"]
        except Exception:
            pass
    return res


@router.get("/stocks", response_model=list[StockSummaryDTO], tags=["Stocks"])
def search_stocks(
    q: str = Query("", description="依股票代碼、名稱或產業搜尋"),
    market: str = Query("ALL", pattern="^(ALL|TWSE|TPEx|EMERGING)$"),
    ids: str | None = Query(None, description="逗號分隔之股票代碼清單，供自選股批次查詢"),
    major_threshold_lots: int = Query(1000, ge=10, le=1000),
    minor_threshold_lots: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
):
    query = db.query(Stock)
    if ids:
        id_list = [x.strip() for x in ids.split(",") if x.strip()]
        query = query.filter(Stock.stock_id.in_(id_list))
        stocks = query.order_by(Stock.stock_id.asc()).limit(100).all()
    else:
        if market != "ALL":
            query = query.filter(Stock.market == market)
        q_clean = q.strip()
        if q_clean:
            like = f"%{q_clean}%"
            if q_clean.isdigit():
                # 純數字搜尋只比對股票代碼，避免誤中文字描述
                query = query.filter(Stock.stock_id.ilike(like))
            else:
                query = query.filter(
                    or_(Stock.stock_id.ilike(like), Stock.name.ilike(like), Stock.industry.ilike(like))
                )
        stocks = query.order_by(Stock.stock_id.asc()).limit(100).all()
        if q_clean:
            q_up = q_clean.upper()
            # 精準排序：完全符合代碼 > 代碼前綴符合 > 名稱完全符合 > 其他包含
            stocks.sort(
                key=lambda s: (
                    0 if s.stock_id.upper() == q_up else (
                        1 if s.stock_id.upper().startswith(q_up) else (
                            2 if s.name == q_clean else 3
                        )
                    ),
                    s.stock_id,
                )
            )
    summaries = build_stock_summaries_batch(
        db,
        stocks,
        major_threshold_lots=major_threshold_lots,
        minor_threshold_lots=minor_threshold_lots,
    )
    if engine.dialect.name == "postgresql" and summaries and is_taiwan_market_open() and (ids or len(summaries) <= 25):
        try:
            live = fetch_batch_realtime_quotes(db, [x.stock_id for x in summaries[:50]])
            qmap = live.get("quotes") or {}
            for item in summaries:
                q = qmap.get(item.stock_id)
                if q and q.get("price", 0) > 0:
                    item.price = q["price"]
                    item.change = q["change"]
                    item.change_pct = q["change_pct"]
                    if q.get("volume", 0) > 0:
                        item.volume = q["volume"]
        except Exception:
            pass
    return summaries


@router.get("/stocks/{stock_id}", response_model=StockDetailResponseDTO, tags=["Stocks"])
def get_stock_detail(
    stock_id: str,
    major_threshold_lots: int = Query(1000, ge=10, le=1000),
    minor_threshold_lots: int = Query(10, ge=1, le=100),
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    stock = db.query(Stock).filter_by(stock_id=stock_id).first()
    if not stock:
        raise HTTPException(status_code=404, detail=f"找不到股票代號 {stock_id}")

    summary = build_stock_summary(
        db,
        stock,
        major_threshold_lots=major_threshold_lots,
        minor_threshold_lots=minor_threshold_lots,
    )
    if engine.dialect.name == "postgresql":
        try:
            live = fetch_batch_realtime_quotes(db, [stock_id])
            q = (live.get("quotes") or {}).get(stock_id)
            if q and q.get("price", 0) > 0:
                summary.price = q["price"]
                summary.change = q["change"]
                summary.change_pct = q["change_pct"]
                if q.get("volume", 0) > 0:
                    summary.volume = q["volume"]
        except Exception:
            pass
    aligned = compute_aligned_chart(db, stock_id, major_threshold_lots, minor_threshold_lots, days=20)

    latest_inst = (
        db.query(DailyInstitutional)
        .filter_by(stock_id=stock_id)
        .order_by(DailyInstitutional.trade_date.desc())
        .first()
    )
    inst_dto = (
        DailyInstitutionalDTO(
            trade_date=latest_inst.trade_date,
            foreign_net=latest_inst.foreign_net,
            trust_net=latest_inst.trust_net,
            dealer_net=latest_inst.dealer_net,
            total_inst_net=latest_inst.total_inst_net,
            margin_balance=latest_inst.margin_balance,
            margin_change=latest_inst.margin_change,
            short_balance=latest_inst.short_balance,
            short_change=latest_inst.short_change,
        )
        if latest_inst
        else None
    )

    uid = _optional_user_id(db, authorization)
    tracked_codes = (
        {tb.broker_code for tb in db.query(TrackedBroker).filter_by(user_id=uid).all()}
        if uid is not None
        else set()
    )
    broker_rows = (
        db.query(BrokerBranchTrade)
        .filter_by(stock_id=stock_id)
        .order_by(BrokerBranchTrade.trade_date.desc(), BrokerBranchTrade.net_lots.desc())
        .all()
    )
    if broker_rows:
        latest_b_date = broker_rows[0].trade_date
        latest_brokers = [b for b in broker_rows if b.trade_date == latest_b_date]
    else:
        latest_brokers = []

    top_buy = [
        BrokerBranchDTO(
            broker_code=b.broker_code,
            broker_name=b.broker_name,
            buy_lots=b.buy_lots,
            sell_lots=b.sell_lots,
            net_lots=b.net_lots,
            avg_price=b.avg_price,
            is_tracked=b.broker_code in tracked_codes,
        )
        for b in sorted([b for b in latest_brokers if b.net_lots > 0], key=lambda x: x.net_lots, reverse=True)[:5]
    ]
    top_sell = [
        BrokerBranchDTO(
            broker_code=b.broker_code,
            broker_name=b.broker_name,
            buy_lots=b.buy_lots,
            sell_lots=b.sell_lots,
            net_lots=b.net_lots,
            avg_price=b.avg_price,
            is_tracked=b.broker_code in tracked_codes,
        )
        for b in sorted([b for b in latest_brokers if b.net_lots < 0], key=lambda x: x.net_lots)[:5]
    ]

    news_rows = (
        db.query(StockNews)
        .filter_by(stock_id=stock_id)
        .order_by(StockNews.published_at.desc())
        .limit(10)
        .all()
    )
    news_dtos = [
        StockNewsDTO(
            id=n.id,
            title=n.title,
            source=n.source,
            published_at=n.published_at,
            url=n.url,
            sentiment=n.sentiment,
            summary=n.summary,
        )
        for n in news_rows
    ]

    return StockDetailResponseDTO(
        stock=summary,
        key_levels=aligned.key_levels,
        latest_institutional=inst_dto,
        top_buy_brokers=top_buy,
        top_sell_brokers=top_sell,
        news=news_dtos,
    )


@router.get("/stocks/{stock_id}/charts/aligned", response_model=AlignedChartResponseDTO, tags=["Charts"])
def get_stock_aligned_chart(
    stock_id: str,
    response: Response,
    major_threshold_lots: int = Query(1000, ge=10, le=1000),
    minor_threshold_lots: int = Query(10, ge=1, le=100),
    days: int = Query(245, ge=10, le=260),
    exclude_odd_lots: bool = Query(False),
    db: Session = Depends(get_db),
):
    if not db.query(Stock).filter_by(stock_id=stock_id).first():
        raise HTTPException(status_code=404, detail=f"找不到股票代號 {stock_id}")
    if engine.dialect.name == "postgresql":
        # 若無歷史日 K 先 180ms 走鉅亨網秒補股價；52 週官方 TDCC 一律背景非同步補齊，絕不卡死使用者 5 秒！
        if db.query(DailyPrice).filter_by(stock_id=stock_id).count() < 15:
            ensure_real_stock_history(db, stock_id, min_days=max(245, days), chips_scope="prices")
        if trigger_background_stock_history(db, stock_id, min_days=max(245, days), chips_scope="tdcc"):
            response.headers["X-History-Backfilling"] = "1"
    else:
        ensure_real_stock_history(db, stock_id, min_days=max(245, days), chips_scope="tdcc")
    return compute_aligned_chart(
        db, stock_id, major_threshold_lots, minor_threshold_lots, days=days, exclude_odd_lots=exclude_odd_lots
    )


@router.get("/stocks/{stock_id}/chips", response_model=StockChipDetailDTO, tags=["Chips"])
def get_stock_chips(
    stock_id: str,
    response: Response,
    major_threshold_lots: int = Query(1000, ge=10, le=1000),
    minor_threshold_lots: int = Query(10, ge=1, le=100),
    exclude_odd_lots: bool = Query(False),
    db: Session = Depends(get_db),
):
    if not db.query(Stock).filter_by(stock_id=stock_id).first():
        raise HTTPException(status_code=404, detail=f"找不到股票代號 {stock_id}")
    if engine.dialect.name == "postgresql":
        if trigger_background_stock_history(db, stock_id, min_days=245, chips_scope="tdcc"):
            response.headers["X-History-Backfilling"] = "1"
    else:
        ensure_real_stock_history(db, stock_id, min_days=245, chips_scope="tdcc")
    return compute_chip_detail(
        db, stock_id, major_threshold_lots, minor_threshold_lots, exclude_odd_lots=exclude_odd_lots
    )


@router.get("/stocks/{stock_id}/institutional", response_model=list[DailyInstitutionalDTO], tags=["Chips"])
def get_stock_institutional(
    stock_id: str,
    days: int = Query(20, ge=1, le=120),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(DailyInstitutional)
        .filter_by(stock_id=stock_id)
        .order_by(DailyInstitutional.trade_date.desc())
        .limit(days)
        .all()
    )
    rows.reverse()
    return [
        DailyInstitutionalDTO(
            trade_date=r.trade_date,
            foreign_net=r.foreign_net,
            trust_net=r.trust_net,
            dealer_net=r.dealer_net,
            total_inst_net=r.total_inst_net,
            margin_balance=r.margin_balance,
            margin_change=r.margin_change,
            short_balance=r.short_balance,
            short_change=r.short_change,
        )
        for r in rows
    ]


@router.get("/stocks/{stock_id}/brokers", response_model=list[BrokerBranchDTO], tags=["Chips"])
def get_stock_brokers(
    stock_id: str,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    uid = _optional_user_id(db, authorization)
    tracked_codes = (
        {tb.broker_code for tb in db.query(TrackedBroker).filter_by(user_id=uid).all()}
        if uid is not None
        else set()
    )
    rows = (
        db.query(BrokerBranchTrade)
        .filter_by(stock_id=stock_id)
        .order_by(BrokerBranchTrade.trade_date.desc(), BrokerBranchTrade.net_lots.desc())
        .all()
    )
    return [
        BrokerBranchDTO(
            broker_code=b.broker_code,
            broker_name=b.broker_name,
            buy_lots=b.buy_lots,
            sell_lots=b.sell_lots,
            net_lots=b.net_lots,
            avg_price=b.avg_price,
            is_tracked=b.broker_code in tracked_codes,
        )
        for b in rows
    ]


@router.get("/stocks/{stock_id}/intraday", tags=["Charts"])
def get_stock_intraday(stock_id: str, db: Session = Depends(get_db)):
    return fetch_intraday_data(db, stock_id)


@router.get("/stocks/{stock_id}/kline", tags=["Charts"])
def get_stock_kline(
    stock_id: str,
    interval: str = Query("1d", pattern="^(1d|1wk|1mo|60m|30m|15m|5m|1m)$"),
    adjusted: bool = Query(False),
    limit: int = Query(120, ge=20, le=300),
    db: Session = Depends(get_db),
):
    return fetch_multi_interval_kline(db, stock_id, interval=interval, adjusted=adjusted, limit=limit)


@router.get("/stocks/{stock_id}/brokers/report", tags=["Chips"])
def get_broker_daily_report(
    stock_id: str,
    days: int = Query(1, ge=1, le=240),
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    uid = _optional_user_id(db, authorization)
    tracked_codes = (
        {tb.broker_code for tb in db.query(TrackedBroker).filter_by(user_id=uid).all()}
        if uid is not None
        else set()
    )
    return compute_broker_daily_report(db, stock_id, days=days, tracked_codes=tracked_codes)


@router.get("/stocks/{stock_id}/brokers/main-force", tags=["Chips"])
def get_broker_main_force(
    stock_id: str,
    top_n: int = Query(3, ge=3, le=20),
    days: int = Query(80, ge=20, le=180),
    db: Session = Depends(get_db),
):
    kline = fetch_multi_interval_kline(db, stock_id, interval="1d", adjusted=False, limit=days)
    return compute_broker_main_force_series(db, stock_id, kline["bars"], top_n=top_n)


@router.get("/stocks/{stock_id}/chips-series", tags=["Chips"])
def get_stock_inst_and_margin_series(
    stock_id: str,
    response: Response,
    days: int = Query(120, ge=20, le=180),
    db: Session = Depends(get_db),
):
    if engine.dialect.name == "postgresql":
        if db.query(DailyPrice).filter_by(stock_id=stock_id).count() < 15:
            ensure_real_stock_history(db, stock_id, min_days=max(160, days), chips_scope="prices")
        if trigger_background_stock_history(db, stock_id, min_days=max(160, days), chips_scope="all"):
            response.headers["X-History-Backfilling"] = "1"
    else:
        ensure_real_stock_history(db, stock_id, min_days=max(160, days), include_full_chips=True)
    kline = fetch_multi_interval_kline(db, stock_id, interval="1d", adjusted=False, limit=days)
    return compute_inst_and_margin_series(db, stock_id, kline["bars"])


@router.get("/stocks/{stock_id}/news", tags=["News"])
def get_stock_media_news(
    stock_id: str,
    limit: int = Query(15, ge=1, le=30),
    db: Session = Depends(get_db),
):
    return fetch_media_news(db, stock_id, limit=limit)


@router.get("/stocks/{stock_id}/fundamentals/revenue", tags=["Fundamentals"])
def get_stock_revenue(
    stock_id: str,
    mode: str = Query("month", pattern="^(month|year)$"),
    db: Session = Depends(get_db),
):
    return fetch_revenue_series(db, stock_id, mode=mode)


@router.get("/stocks/{stock_id}/fundamentals/earnings", tags=["Fundamentals"])
def get_stock_earnings(
    stock_id: str,
    mode: str = Query("quarter", pattern="^(quarter|year)$"),
    db: Session = Depends(get_db),
):
    return fetch_earnings_series(db, stock_id, mode=mode)


@router.get("/stocks/{stock_id}/fundamentals/dividends", tags=["Fundamentals"])
def get_stock_dividends(stock_id: str, db: Session = Depends(get_db)):
    return fetch_dividend_series(db, stock_id)


@router.get("/strategies/presets", response_model=list[StrategyPresetDTO], tags=["Strategies"])
def get_strategy_presets(db: Session = Depends(get_db)):
    return list_strategy_presets(db)


@router.post("/strategies/screen", response_model=StrategyScreenResponseDTO, tags=["Strategies"])
def screen_strategies(payload: StrategyScreenRequest, db: Session = Depends(get_db)):
    res = run_strategy_screen(db, payload)
    if engine.dialect.name == "postgresql" and res.items and is_taiwan_market_open():
        try:
            live = fetch_batch_realtime_quotes(db, [x.stock_id for x in res.items[:50]])
            qmap = live.get("quotes") or {}
            for item in res.items:
                q = qmap.get(item.stock_id)
                if q and q.get("price", 0) > 0:
                    item.price = q["price"]
                    item.change_pct = q["change_pct"]
                    if q.get("volume", 0) > 0:
                        item.volume = q["volume"]
        except Exception:
            pass
    return res


@router.get("/alerts", response_model=list[AlertRuleDTO], tags=["Alerts"])
def list_alerts(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    rows = db.query(AlertRule).filter_by(user_id=user.id).order_by(AlertRule.created_at.desc()).all()
    return [
        AlertRuleDTO(
            id=r.id,
            stock_id=r.stock_id,
            stock_name=r.stock_name,
            alert_type=r.alert_type,
            threshold_value=r.threshold_value,
            is_enabled=r.is_enabled,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/alerts", response_model=AlertRuleDTO, tags=["Alerts"])
def create_alert(
    payload: AlertRuleCreate,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    stock_name = payload.stock_name
    if not stock_name:
        s = db.query(Stock).filter_by(stock_id=payload.stock_id).first()
        stock_name = s.name if s else payload.stock_id
    row = AlertRule(
        user_id=user.id,
        stock_id=payload.stock_id,
        stock_name=stock_name,
        alert_type=payload.alert_type,
        threshold_value=payload.threshold_value,
        is_enabled=payload.is_enabled,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return AlertRuleDTO(
        id=row.id,
        stock_id=row.stock_id,
        stock_name=row.stock_name,
        alert_type=row.alert_type,
        threshold_value=row.threshold_value,
        is_enabled=row.is_enabled,
        created_at=row.created_at,
    )


@router.delete("/alerts/{alert_id}", tags=["Alerts"])
def delete_alert(
    alert_id: int,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    row = db.query(AlertRule).filter_by(id=alert_id, user_id=user.id).first()
    if not row:
        raise HTTPException(status_code=404, detail="找不到通知規則或無權限操作")
    db.delete(row)
    db.commit()
    return {"deleted": alert_id}


@router.post("/devices/apns", tags=["Push"])
def register_apns_device(payload: APNsRegisterRequest, db: Session = Depends(get_db)):
    existing = db.query(DeviceToken).filter_by(device_token=payload.device_token).first()
    if existing:
        existing.weekly_tdcc_push = payload.weekly_tdcc_push
        existing.daily_inst_push = payload.daily_inst_push
        existing.price_alert_push = payload.price_alert_push
    else:
        db.add(DeviceToken(**payload.model_dump()))
    db.commit()
    return {"status": "registered", "device_token": payload.device_token}


@router.post("/alerts/evaluate", tags=["Push"])
def evaluate_alerts_now(
    payload: dict | None = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    body = payload or {}
    live_quotes = None
    if engine.dialect.name == "postgresql":
        try:
            sids = [r.stock_id for r in db.query(AlertRule).filter_by(user_id=user.id, is_enabled=True).all()]
            if sids:
                live_quotes = (fetch_batch_realtime_quotes(db, sids) or {}).get("quotes")
        except Exception:
            pass
    triggered = apns_service.evaluate_price_alerts(
        db,
        user_id=user.id,
        live_quotes=live_quotes,
        telegram_bot_token=str(body.get("telegram_bot_token") or ""),
        telegram_chat_id=str(body.get("telegram_chat_id") or ""),
        line_channel_access_token=str(body.get("line_channel_access_token") or ""),
        line_user_id=str(body.get("line_user_id") or ""),
        webhook_url=str(body.get("webhook_url") or ""),
        dispatch=bool(body.get("dispatch", False)),
    )
    return {"triggered_count": len(triggered), "events": triggered}


@router.post("/alerts/test-push", tags=["Push"])
def test_external_push(
    payload: dict,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    """測試發送 Telegram Bot / LINE Messaging API / Webhook 推播通知（須登入驗證防濫用）"""
    get_user_from_bearer(db, authorization)
    title = str(payload.get("title") or "測試通知成功")
    body = str(payload.get("body") or "《籌碼追追追》即時到價與大戶異動推播通道已連線成功！")
    delivery = apns_service.dispatch_external_push(
        title,
        body,
        telegram_bot_token=str(payload.get("telegram_bot_token") or ""),
        telegram_chat_id=str(payload.get("telegram_chat_id") or ""),
        line_channel_access_token=str(payload.get("line_channel_access_token") or ""),
        line_user_id=str(payload.get("line_user_id") or ""),
        webhook_url=str(payload.get("webhook_url") or ""),
    )
    return {"configured_channels": list(delivery.keys()), "delivery": delivery}


@router.get("/tracked-brokers", response_model=list[TrackedBrokerDTO], tags=["Brokers"])
def list_tracked_brokers(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    rows = db.query(TrackedBroker).filter_by(user_id=user.id).order_by(TrackedBroker.created_at.desc()).all()
    return [
        TrackedBrokerDTO(
            id=r.id,
            broker_code=r.broker_code,
            broker_name=r.broker_name,
            note=r.note,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/tracked-brokers", response_model=TrackedBrokerDTO, tags=["Brokers"])
def add_tracked_broker(
    payload: TrackedBrokerCreate,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    existing = db.query(TrackedBroker).filter_by(user_id=user.id, broker_code=payload.broker_code).first()
    if existing:
        existing.broker_name = payload.broker_name
        existing.note = payload.note
        db.commit()
        db.refresh(existing)
        row = existing
    else:
        row = TrackedBroker(user_id=user.id, **payload.model_dump())
        db.add(row)
        db.commit()
        db.refresh(row)
    return TrackedBrokerDTO(
        id=row.id,
        broker_code=row.broker_code,
        broker_name=row.broker_name,
        note=row.note,
        created_at=row.created_at,
    )


@router.delete("/tracked-brokers/{broker_id}", tags=["Brokers"])
def remove_tracked_broker(
    broker_id: int,
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
):
    user = get_user_from_bearer(db, authorization)
    row = db.query(TrackedBroker).filter_by(id=broker_id, user_id=user.id).first()
    if not row:
        raise HTTPException(status_code=404, detail="找不到追蹤分點或無權限操作")
    db.delete(row)
    db.commit()
    return {"deleted": broker_id}


@router.post("/etl/run", tags=["ETL"])
def trigger_etl(
    source: str = Query(
        "seed",
        pattern="^(seed|tdcc|twse|tpex|emerging|taifex|fundamentals|twse_inst|gov_bank|market|margin|day_trade|sbl|qfiis|warnings|all_phase2)$",
    ),
    x_etl_token: str | None = Header(default=None, alias="X-ETL-Token"),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if settings.etl_secret and x_etl_token != settings.etl_secret:
        raise HTTPException(status_code=401, detail="缺少或無效的 X-ETL-Token")
    if source == "seed" and engine.dialect.name == "postgresql":
        raise HTTPException(status_code=403, detail="正式環境禁止寫入模擬種子資料")
    cache_service.clear()
    if source == "seed":
        stats = seed_sample_database(db, force=True)
        return {"source": "seed", "stats": stats}
    if source == "market":
        return {
            "source": "market",
            "stats": sync_market_overview(db),
            "taifex": sync_taifex_futures_chips(db),
        }
    if source == "tdcc":
        return {"source": "tdcc", "updated": sync_tdcc_weekly_data(db)}
    if source == "twse":
        return {"source": "twse", "updated": sync_twse_daily_prices(db)}
    if source == "tpex":
        return {"source": "tpex", "updated": sync_tpex_daily_prices(db)}
    if source == "emerging":
        return {"source": "emerging", "updated": sync_tpex_emerging_prices(db)}
    if source == "taifex":
        return {"source": "taifex", "stats": sync_taifex_futures_chips(db)}
    if source == "fundamentals":
        return {"source": "fundamentals", "stats": sync_official_fundamentals(db)}
    if source == "twse_inst":
        return {
            "source": "twse_inst",
            "twse": sync_twse_institutional(db),
            "tpex": sync_tpex_institutional(db),
        }
    if source == "gov_bank":
        return {"source": "gov_bank", "stats": backfill_gov_bank_20d(db, target_days=20)}
    if source == "margin":
        return {
            "source": "margin",
            "twse": sync_twse_margin_trading(db),
            "tpex": sync_tpex_margin_trading(db),
        }
    if source == "day_trade":
        return {"source": "day_trade", "updated": sync_twse_day_trading(db)}
    if source == "sbl":
        return {
            "source": "sbl",
            "twse": sync_twse_sbl(db),
            "tpex": sync_tpex_sbl(db),
        }
    if source == "qfiis":
        return {
            "source": "qfiis",
            "twse": sync_twse_foreign_holdings(db),
            "tpex": sync_tpex_foreign_holdings(db),
        }
    if source == "warnings":
        return {"source": "warnings", "stats": sync_warnings_and_dispositions(db)}
    # all_phase2: 一次執行全部官方進階籌碼（含上市櫃興櫃行情、期交所、官股、上櫃外資/借券、基本面、TDCC 集保）並預熱排行快取
    res = {
        "source": "all_phase2",
        "market": sync_market_overview(db),
        "emerging": sync_tpex_emerging_prices(db),
        "taifex": sync_taifex_futures_chips(db),
        "twse_inst": sync_twse_institutional(db),
        "tpex_inst": sync_tpex_institutional(db),
        "gov_bank": backfill_gov_bank_20d(db, target_days=20),
        "margin": sync_twse_margin_trading(db),
        "tpex_margin": sync_tpex_margin_trading(db),
        "day_trade": sync_twse_day_trading(db),
        "sbl": sync_twse_sbl(db),
        "tpex_sbl": sync_tpex_sbl(db),
        "qfiis": sync_twse_foreign_holdings(db),
        "tpex_qfiis": sync_tpex_foreign_holdings(db),
        "warnings": sync_warnings_and_dispositions(db),
        "tdcc": sync_tdcc_weekly_data(db),
        "fundamentals": sync_official_fundamentals(db),
    }
    res["warmed_rankings"] = warm_ranking_cache()
    return res


@router.post("/etl/purge-seed", tags=["ETL"])
def purge_seed_endpoint(
    x_etl_token: str | None = Header(default=None, alias="X-ETL-Token"),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if settings.etl_secret and x_etl_token != settings.etl_secret:
        raise HTTPException(status_code=401, detail="缺少或無效的 X-ETL-Token")
    cache_service.clear()
    return purge_demo_seed_data(db, only_if_detected=False)
