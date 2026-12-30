from contextlib import asynccontextmanager
from datetime import datetime, timezone
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.cache import CacheStore
from app.config import settings
from app.routes.dashboard import make_dashboard_router
from app.routes.internal import make_internal_router
from app.supabase_client import SupabaseError, supabase

STARTED_AT = time.monotonic()

cache = CacheStore(
    ttl_seconds=settings.cache_ttl_seconds,
    max_entries=settings.cache_max_entries,
    run_check_interval_sec=settings.run_check_interval_sec,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.assert_required()
    print(f"[api] CPD Breach Python API started ({settings.env})", flush=True)
    yield
    await supabase.close()


app = FastAPI(
    title="CPD Breach Monitor API",
    version="2.0.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

# GZip responses (dashboard JSON shrinks to ~2-3 KB)
app.add_middleware(GZipMiddleware, minimum_size=500)

# CORS locked to Vercel frontend + localhost dev
allow_all = "*" in settings.allowed_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if allow_all else settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Cache-Secret", "X-Admin-Key"],
)


# Security response headers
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
        "runtime": "python-fastapi-calamine",
        "uptimeSec": round(time.monotonic() - STARTED_AT),
        "cacheMode": cache.mode,
        "cacheVersion": cache.version,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


app.include_router(make_dashboard_router(cache))
app.include_router(make_internal_router(cache))
