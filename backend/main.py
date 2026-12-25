from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from api.routes import router
from config import get_settings
from database import SessionLocal, engine, init_db
from scrapers.scheduler import create_scheduler
from scrapers.tdcc_scraper import sync_tdcc_major_history_from_bundle
from seed_data import seed_sample_database
from services.auto_sync import maybe_trigger_daily_catchup, refresh_health_meta_cache, trigger_background_ranking_warm
from services.history_sync import purge_demo_seed_data


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    init_db()
    if engine.dialect.name == "postgresql":
        # 雲端正式庫：自動清除任何殘留模擬假種子，秒速補齊全市場前週千張集保基準，並於背景檢查補更至今日最新真實資料
        db = SessionLocal()
        try:
            res = purge_demo_seed_data(db, only_if_detected=True)
            purged = bool(res.get("purged"))
            try:
                sync_tdcc_major_history_from_bundle(db, weeks=6)
            except Exception:
                pass
            try:
                refresh_health_meta_cache(db)
            except Exception:
                pass
        finally:
            db.close()
        started_etl = maybe_trigger_daily_catchup(include_tdcc=purged, force=purged)
        if not started_etl:
            trigger_background_ranking_warm()
    elif settings.auto_seed_if_empty:
        # 本機 SQLite 開發／測試環境仍自動植入樣本供離線驗證
        db = SessionLocal()
        try:
            seed_sample_database(db, force=False)
        finally:
            db.close()

    scheduler = None
    if settings.enable_scheduler:
        scheduler = create_scheduler()
        scheduler.start()
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="《籌碼大股東》iOS App 後端 RESTful API（TDCC 集保股權分散、TWSE/TPEx 法人行情、多因子策略選股與 APNs 推播）",
        lifespan=lifespan,
    )
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router, prefix=settings.api_prefix)

    pwa_dir = Path(__file__).resolve().parent / "pwa"
    if pwa_dir.exists():
        no_cache_headers = {
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }

        @app.api_route("/app", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/app/", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/app/index.html", methods=["GET", "HEAD"], include_in_schema=False)
        def pwa_index():
            return FileResponse(pwa_dir / "index.html", headers=no_cache_headers)

        @app.api_route("/app/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
        def pwa_sw():
            return FileResponse(pwa_dir / "sw.js", media_type="application/javascript", headers=no_cache_headers)

        @app.api_route("/admin", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/admin/", methods=["GET", "HEAD"], include_in_schema=False)
        def admin_console():
            return FileResponse(pwa_dir / "admin.html", headers=no_cache_headers)

        app.mount("/app", StaticFiles(directory=str(pwa_dir), html=True), name="pwa")

    @app.api_route("/", methods=["GET", "HEAD"], tags=["System"])
    def root(request: Request):
        accept = request.headers.get("accept", "")
        if "text/html" in accept and pwa_dir.exists():
            return RedirectResponse(url="/app")
        return {
            "service": settings.app_name,
            "version": settings.app_version,
            "pwa": "/app",
            "docs": "/docs",
            "health": f"{settings.api_prefix}/health",
        }

    return app


app = create_app()
