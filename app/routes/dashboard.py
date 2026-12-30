import asyncio
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, HTTPException, Query, Response

from app.supabase_client import supabase
from app.validation import (
    VALID_GROUP_BY,
    VALID_SORT_DIR,
    build_filter_params,
    validate_date_window,
)

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


async def _with_cache(
    cache,
    response: Response,
    prefix: str,
    key_params: dict[str, Any],
    fetcher: Callable[[], Awaitable[Any]],
) -> Any:
    await cache.ensure_fresh(lambda: supabase.rpc("get_latest_run_id"))
    key = cache.make_key(prefix, key_params)
    cached = cache.get(key)
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        response.headers["Cache-Control"] = "public, max-age=120"
        return cached

    data = await fetcher()
    cache.set(key, data)
    response.headers["X-Cache"] = "MISS"
    response.headers["Cache-Control"] = "public, max-age=120"
    return data


def make_dashboard_router(cache) -> APIRouter:
    r = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

    @r.get("/meta")
    async def get_meta(response: Response):
        return await _with_cache(
            cache, response, "meta", {}, lambda: supabase.rpc("get_meta_summary")
        )

    @r.get("/filters")
    async def get_filters(response: Response):
        return await _with_cache(
            cache, response, "filters", {}, lambda: supabase.rpc("get_filter_options")
        )

    @r.get("/kpis")
    async def get_kpis(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        key_p, rpc_p = build_filter_params(
            start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses
        )
        return await _with_cache(
            cache, response, "kpis", key_p, lambda: supabase.rpc("get_kpi_summary", rpc_p)
        )

    @r.get("/trend")
    async def get_trend(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        key_p, rpc_p = build_filter_params(
            start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses
        )
        return await _with_cache(
            cache, response, "trend", key_p, lambda: supabase.rpc("get_daily_trend", rpc_p)
        )

    @r.get("/zone-trend")
    async def get_zone_trend(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        """Daily trend pivoted by Zone (reuses get_daily_trend in parallel — zero SQL changes)."""
        key_p, rpc_p = build_filter_params(
            start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses
        )
        selected_zones = key_p["zones"] or ["North", "South", "West", "East"]

        async def _fetch_pivoted():
            async def _fetch_one(z: str):
                p = {**rpc_p, "p_zones": [z]}
                rows = await supabase.rpc("get_daily_trend", p)
                return z, (rows or [])

            results = await asyncio.gather(*[_fetch_one(z) for z in selected_zones])
            by_date: dict[str, dict[str, Any]] = {}
            for z, rows in results:
                for row in rows:
                    d = row["report_date"]
                    if d not in by_date:
                        by_date[d] = {"report_date": d, "North": 0, "South": 0, "West": 0, "East": 0}
                    by_date[d][z] = int(row.get("total_breaches", 0) or 0)
            return [by_date[d] for d in sorted(by_date.keys())]

        return await _with_cache(cache, response, "zone-trend", key_p, _fetch_pivoted)

    @r.get("/hubs")
    async def get_hubs(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
        group_by: str = Query("dc_code"),
        search: str | None = Query(None, max_length=100),
        sort_dir: str = Query("desc"),
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0, le=10000),
    ):
        if group_by not in VALID_GROUP_BY:
            raise HTTPException(status_code=400, detail=f"Invalid group_by: {group_by}")
        if sort_dir not in VALID_SORT_DIR:
            raise HTTPException(status_code=400, detail=f"Invalid sort_dir: {sort_dir}")

        key_p, rpc_p = build_filter_params(
            start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses
        )
        clean_search = search.strip() if search and search.strip() else None
        key_p.update(
            {
                "group_by": group_by,
                "search": clean_search,
                "sort_dir": sort_dir,
                "limit": limit,
                "offset": offset,
            }
        )
        rpc_p.update(
            {
                "p_group_by": group_by,
                "p_search": clean_search,
                "p_sort_dir": sort_dir,
                "p_limit": limit,
                "p_offset": offset,
            }
        )
        return await _with_cache(
            cache, response, "hubs", key_p, lambda: supabase.rpc("get_hub_breakdown", rpc_p)
        )

    @r.get("/statuses")
    async def get_statuses(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        key_p, rpc_p = build_filter_params(
            start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses
        )
        return await _with_cache(
            cache,
            response,
            "statuses",
            key_p,
            lambda: supabase.rpc("get_status_breakdown", rpc_p),
        )

    @r.get("/status-trend")
    async def get_status_trend(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        key_p, rpc_p = build_filter_params(
            start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses
        )
        return await _with_cache(
            cache,
            response,
            "status-trend",
            key_p,
            lambda: supabase.rpc("get_status_trend", rpc_p),
        )

    @r.get("/unmapped")
    async def get_unmapped(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
    ):
        s_iso, e_iso = validate_date_window(start_date, end_date)
        return await _with_cache(
            cache,
            response,
            "unmapped",
            {"start_date": s_iso, "end_date": e_iso},
            lambda: supabase.rpc(
                "get_unmapped_dcs", {"p_start_date": s_iso, "p_end_date": e_iso}
            ),
        )

    return r
