import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.cache import CacheStore
from app.config import settings
from app.routes.dashboard import (
    compute_overview_bundle,
    fetch_three_day_snapshot,
    make_dashboard_router,
)
from app.routes.internal import make_internal_router
from app.supabase_client import SupabaseError, supabase

STARTED_AT = time.monotonic()

cache = CacheStore(
    ttl_seconds=settings.cache_ttl_seconds,
    max_entries=settings.cache_max_entries,
    run_check_interval_sec=settings.run_check_interval_sec,
)


async def prewarm_default_cache() -> None:
    """Pre-warm bootstrap + default 7D Overview so the first user hits memory cache instantly."""
    try:
        meta, filters = await asyncio.gather(
            supabase.rpc("get_meta_summary"),
            supabase.rpc("get_filter_options"),
        )
        max_date = (meta or {}).get("max_date")
        min_date = (meta or {}).get("min_date")
        if not max_date:
            return
        three_day = await fetch_three_day_snapshot(max_date)
        cache.set(
            cache.make_key("bootstrap", {}),
            {"meta": meta, "filters": filters, "three_day_pan_india": three_day},
        )
        # Pre-warm default 7-day rolling Overview
        start_7d = (date.fromisoformat(max_date) - timedelta(days=6)).isoformat()
        if min_date and start_7d < min_date:
            start_7d = min_date
        key_p = {
            "start_date": start_7d,
            "end_date": max_date,
            "zones": None,
            "mensa_cls": None,
            "mensa_als": None,
            "source_dcs": None,
            "dc_codes": None,
            "statuses": None,
            "latest_date": max_date,
        }
        rpc_p = {
            "p_start_date": start_7d,
            "p_end_date": max_date,
            "p_zones": None,
            "p_mensa_cls": None,
            "p_mensa_als": None,
            "p_source_dcs": None,
            "p_dc_codes": None,
            "p_statuses": None,
        }
        bundle = await compute_overview_bundle(key_p, rpc_p, max_date)
        cache.set(cache.make_key("overview", key_p), bundle)
        cache.last_run_id = await supabase.rpc("get_latest_run_id")
        print(f"[warmup] Pre-warmed bootstrap + 7D overview ({start_7d} -> {max_date})", flush=True)
    except Exception as exc:
        print(f"[warmup] Non-fatal prewarm error: {exc}", flush=True)


async def background_freshness_loop() -> None:
    """Checks latest_run_id every 5 min OFF the request path so user API calls never block."""
    while True:
        await asyncio.sleep(max(60.0, settings.run_check_interval_sec))
        try:
            latest_id = await supabase.rpc("get_latest_run_id")
            if cache.last_run_id is not None and latest_id != cache.last_run_id:
                cache.flush(f"bg_new_run_{latest_id}")
                await prewarm_default_cache()
            else:
                cache.last_run_id = latest_id
        except Exception as exc:
            print(f"[freshness] Check failed: {exc}", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.assert_required()
    print(f"[api] CPD Breach Python API started ({settings.env})", flush=True)
    warm_task = asyncio.create_task(prewarm_default_cache())
    bg_task = asyncio.create_task(background_freshness_loop())
    yield
    warm_task.cancel()
    bg_task.cancel()
    await supabase.close()


app = FastAPI(
    title="CPD Breach Monitor API",
    version="3.0.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=500)

allow_all = "*" in settings.allowed_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if allow_all else settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Cache-Secret", "X-Admin-Key"],
    expose_headers=["Content-Disposition", "X-Cache"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


@app.exception_handler(SupabaseError)
async def supabase_error_handler(request: Request, exc: SupabaseError):
    print(f"[api] Supabase error: {exc}", flush=True)
    return JSONResponse(status_code=exc.status_code, content={"error": "Database query failed"})


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "runtime": "python-fastapi-calamine-xlsx",
        "uptimeSec": round(time.monotonic() - STARTED_AT),
        "cacheMode": cache.mode,
        "cacheVersion": cache.version,
        "cacheEntries": cache.stats()["entries"],
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


app.include_router(make_dashboard_router(cache))
app.include_router(make_internal_router(cache))
