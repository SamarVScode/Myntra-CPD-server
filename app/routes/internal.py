import hmac
import time
from typing import Literal

import httpx
from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.config import settings
from app.excel_parser import parse_breach_workbook
from app.supabase_client import supabase
from app.validation import parse_iso_date


def _verify_secret(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _require_cache_secret(x_cache_secret: str | None) -> None:
    if not settings.cache_flush_secret:
        raise HTTPException(
            status_code=503, detail="CACHE_FLUSH_SECRET is not configured on server"
        )
    if not _verify_secret(x_cache_secret, settings.cache_flush_secret):
        raise HTTPException(status_code=401, detail="Unauthorized")


def _require_admin(x_admin_key: str | None, x_cache_secret: str | None) -> None:
    if not settings.admin_trigger_key and not settings.cache_flush_secret:
        raise HTTPException(
            status_code=503, detail="ADMIN_TRIGGER_KEY is not configured on server"
        )
    ok_admin = settings.admin_trigger_key and _verify_secret(
        x_admin_key, settings.admin_trigger_key
    )
    ok_cache = settings.cache_flush_secret and _verify_secret(
        x_cache_secret, settings.cache_flush_secret
    )
    if not (ok_admin or ok_cache):
        raise HTTPException(status_code=401, detail="Invalid admin key")


class CacheFlushBody(BaseModel):
    source: str = "internal"


class TriggerIngestBody(BaseModel):
    action: Literal["today", "date"] = "date"
    date: str | None = None
    force: bool = True


def make_internal_router(cache) -> APIRouter:
    r = APIRouter(prefix="/api/internal", tags=["internal"])

    @r.post("/cache-flush")
    async def cache_flush(
        body: CacheFlushBody | None = None,
        x_cache_secret: str | None = Header(default=None),
    ):
        _require_cache_secret(x_cache_secret)
        source = body.source if body else "internal"
        version = cache.flush(source)
        cache.last_run_id = None
        cache.last_run_check_at = 0.0
        return {"ok": True, "cacheVersion": version}

    @r.get("/cache-stats")
    async def cache_stats(x_cache_secret: str | None = Header(default=None)):
        _require_cache_secret(x_cache_secret)
        return {"ok": True, "stats": cache.stats()}

    @r.post("/trigger-ingest")
    async def trigger_ingest(
        body: TriggerIngestBody,
        x_admin_key: str | None = Header(default=None),
        x_cache_secret: str | None = Header(default=None),
    ):
        _require_admin(x_admin_key, x_cache_secret)

        if not settings.gas_webapp_url or not settings.gas_trigger_secret:
            raise HTTPException(
                status_code=503,
                detail="GAS_WEBAPP_URL or GAS_TRIGGER_SECRET is not configured on server",
            )

        if body.action == "date":
            if not body.date:
                raise HTTPException(
                    status_code=400, detail='date is required when action is "date"'
                )
            parse_iso_date(body.date, "date")

        payload = {
            "action": body.action,
            "date": body.date,
            "force": body.force,
            "secret": settings.gas_trigger_secret,
        }
        try:
            async with httpx.AsyncClient(timeout=90.0, follow_redirects=True) as client:
                resp = await client.post(settings.gas_webapp_url, json=payload)
        except httpx.TimeoutException:
            return JSONResponse(
                status_code=504,
                content={
                    "ok": False,
                    "error": "GAS ingestion timed out after 90s. Check Sync Health in a moment.",
                },
            )

        try:
            data = resp.json()
        except Exception:
            return JSONResponse(
                status_code=502,
                content={
                    "ok": False,
                    "error": f"Unexpected non-JSON response from GAS (HTTP {resp.status_code}).",
                },
            )

        if data.get("status") == "success":
            cache.flush("manual_ingest")
            cache.last_run_id = None
            cache.last_run_check_at = 0.0

        http_status = (
            200
            if data.get("ok")
            else 502
            if data.get("status") == "unauthorized"
            else 409
            if data.get("status") == "busy"
            else 422
        )
        return JSONResponse(status_code=http_status, content=data)

    @r.post("/ingest-excel")
    async def ingest_excel(
        file: UploadFile = File(...),
        report_date: str = Form(...),
        x_admin_key: str | None = Header(default=None),
        x_cache_secret: str | None = Header(default=None),
    ):
        """
        Ultra-fast direct Excel/ODS ingestion powered by python-calamine (Rust).
        Accepts .xlsx / .ods / .xlsb / .xls, excludes 'Delivered', saves atomically to Supabase.
        """
        _require_admin(x_admin_key, x_cache_secret)
        parsed_date = parse_iso_date(report_date, "report_date").isoformat()

        filename = (file.filename or "upload.xlsx").lower()
        if not filename.endswith((".xlsx", ".xlsm", ".xlsb", ".xls", ".ods")):
            raise HTTPException(
                status_code=400, detail="Unsupported file type (use .xlsx, .ods, .xlsb, or .xls)"
            )

        t0 = time.perf_counter()
        raw_bytes = await file.read()
        if len(raw_bytes) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        if len(raw_bytes) > 50 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="File exceeds 50 MB limit")

        try:
            agg = parse_breach_workbook(raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        parse_ms = round((time.perf_counter() - t0) * 1000, 1)

        meta = {
            "gmail_message_id": None,
            "email_subject": f"excel_upload:{file.filename}",
            "sheet_id": None,
            "raw_rows_read": agg["raw_rows_read"],
            "excluded_delivered_count": agg["excluded_delivered_count"],
        }
        db_result = await supabase.rpc(
            "replace_daily_breaches",
            {
                "p_report_date": parsed_date,
                "p_meta": meta,
                "p_rows": agg["rows"],
            },
        )

        cache.flush("excel_upload")
        cache.last_run_id = None
        cache.last_run_check_at = 0.0

        return {
            "ok": True,
            "status": "success",
            "report_date": parsed_date,
            "parse_ms": parse_ms,
            "by_region": agg["by_region"],
            "excluded_delivered_count": agg["excluded_delivered_count"],
            "db": db_result,
        }

    return r
