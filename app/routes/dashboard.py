import asyncio
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from app.excel_exporter import build_xlsx_bytes
from app.supabase_client import supabase
from app.validation import (
    VALID_GROUP_BY,
    VALID_SORT_DIR,
    build_filter_params,
    parse_iso_date,
    validate_date_window,
)


async def _with_cache(
    cache,
    response: Response | None,
    prefix: str,
    key_params: dict[str, Any],
    fetcher: Callable[[], Awaitable[Any]],
) -> Any:
    key = cache.make_key(prefix, key_params)
    cached = cache.get(key)
    if cached is not None:
        if response is not None:
            response.headers["X-Cache"] = "HIT"
            response.headers["Cache-Control"] = "public, max-age=180"
        return cached

    data = await fetcher()
    cache.set(key, data)
    if response is not None:
        response.headers["X-Cache"] = "MISS"
        response.headers["Cache-Control"] = "public, max-age=180"
    return data


def _shift_iso(iso: str, delta_days: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=delta_days)).isoformat()


async def fetch_three_day_snapshot(
    latest_date: str,
    extra_filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch exact breach totals for Latest (D), Yesterday (D-1), Day Before (D-2) in parallel."""
    base = extra_filters or {
        "p_zones": None,
        "p_mensa_cls": None,
        "p_mensa_als": None,
        "p_source_dcs": None,
        "p_dc_codes": None,
        "p_statuses": None,
    }
    d0 = latest_date
    d1 = _shift_iso(latest_date, -1)
    d2 = _shift_iso(latest_date, -2)

    async def _one(day: str) -> dict[str, Any]:
        params = {**base, "p_start_date": day, "p_end_date": day}
        k = await supabase.rpc("get_kpi_summary", params)
        return {
            "date": day,
            "total_breaches": int((k or {}).get("total_breaches", 0) or 0),
            "distinct_dcs": int((k or {}).get("distinct_dcs", 0) or 0),
            "distinct_source_dcs": int((k or {}).get("distinct_source_dcs", 0) or 0),
            "top_status": (k or {}).get("top_status"),
            "top_status_count": int((k or {}).get("top_status_count", 0) or 0),
            "zone_split": (k or {}).get("zone_split", []),
        }

    r0, r1, r2 = await asyncio.gather(_one(d0), _one(d1), _one(d2))
    return {"latest": r0, "yesterday": r1, "day_before": r2}


async def compute_overview_bundle(
    key_p: dict[str, Any], rpc_p: dict[str, Any], latest_date: str | None = None
) -> dict[str, Any]:
    """Single parallel fan-out returning EVERYTHING the Overview page needs."""
    ref_date = latest_date or key_p["end_date"]
    selected_zones = key_p["zones"] or ["North", "South", "West", "East"]

    async def _zone_trend():
        async def _one(z: str):
            rows = await supabase.rpc("get_daily_trend", {**rpc_p, "p_zones": [z]})
            return z, (rows or [])

        results = await asyncio.gather(*[_one(z) for z in selected_zones])
        by_date: dict[str, dict[str, Any]] = {}
        for z, rows in results:
            for row in rows:
                d = row["report_date"]
                if d not in by_date:
                    by_date[d] = {"report_date": d, "North": 0, "South": 0, "West": 0, "East": 0}
                by_date[d][z] = int(row.get("total_breaches", 0) or 0)
        return [by_date[d] for d in sorted(by_date.keys())]

    pan_india_filters = {
        "p_zones": None,
        "p_mensa_cls": None,
        "p_mensa_als": None,
        "p_source_dcs": None,
        "p_dc_codes": None,
        "p_statuses": None,
    }

    (
        three_day_pan_india,
        kpis,
        trend,
        zone_trend,
        statuses,
        top_als,
        top_dexters,
        top_source_dcs,
    ) = await asyncio.gather(
        fetch_three_day_snapshot(ref_date, pan_india_filters),
        supabase.rpc("get_kpi_summary", rpc_p),
        supabase.rpc("get_daily_trend", rpc_p),
        _zone_trend(),
        supabase.rpc("get_status_breakdown", rpc_p),
        supabase.rpc(
            "get_hub_breakdown",
            {**rpc_p, "p_group_by": "mensa_al", "p_search": None, "p_sort_dir": "desc", "p_limit": 5, "p_offset": 0},
        ),
        supabase.rpc(
            "get_hub_breakdown",
            {**rpc_p, "p_group_by": "dc_code", "p_search": None, "p_sort_dir": "desc", "p_limit": 20, "p_offset": 0},
        ),
        supabase.rpc(
            "get_hub_breakdown",
            {**rpc_p, "p_group_by": "source_dc", "p_search": None, "p_sort_dir": "desc", "p_limit": 20, "p_offset": 0},
        ),
    )

    return {
        "three_day_pan_india": three_day_pan_india,
        "kpis": kpis,
        "trend": trend or [],
        "zone_trend": zone_trend,
        "statuses": statuses or [],
        "top_als": (top_als or {}).get("rows", []),
        "top_dexters": (top_dexters or {}).get("rows", []),
        "top_source_dcs": (top_source_dcs or {}).get("rows", []),
    }


def make_dashboard_router(cache) -> APIRouter:
    r = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

    # ------------------------------------------------------------------
    # COMPOSITE 1-CALL ENDPOINTS (cut 6-7 browser round-trips down to 1!)
    # ------------------------------------------------------------------
    @r.get("/bootstrap")
    async def get_bootstrap(response: Response):
        """App startup in 1 call: meta + filters + Pan-India 3-day snapshot."""
        async def _load():
            meta, filters = await asyncio.gather(
                supabase.rpc("get_meta_summary"),
                supabase.rpc("get_filter_options"),
            )
            max_date = (meta or {}).get("max_date")
            three_day = await fetch_three_day_snapshot(max_date) if max_date else None
            return {"meta": meta, "filters": filters, "three_day_pan_india": three_day}

        return await _with_cache(cache, response, "bootstrap", {}, _load)

    @r.get("/overview")
    async def get_overview(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        latest_date: str | None = None,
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
        if latest_date:
            parse_iso_date(latest_date, "latest_date")
            key_p["latest_date"] = latest_date
        return await _with_cache(
            cache,
            response,
            "overview",
            key_p,
            lambda: compute_overview_bundle(key_p, rpc_p, latest_date),
        )

    @r.get("/profile")
    async def get_profile(
        response: Response,
        level: str = Query(...),
        entity: str = Query(...),
        start_date: str = Query(...),
        end_date: str = Query(...),
        latest_date: str | None = None,
        child_level: str | None = None,
    ):
        """1-call profile bundle: Latest/D-1/D-2 snapshot + KPIs + trend + statuses + children."""
        if level not in VALID_GROUP_BY:
            raise HTTPException(status_code=400, detail=f"Invalid level: {level}")
        if child_level and child_level not in VALID_GROUP_BY:
            raise HTTPException(status_code=400, detail=f"Invalid child_level: {child_level}")

        s_iso, e_iso = validate_date_window(start_date, end_date)
        ref_date = parse_iso_date(latest_date, "latest_date").isoformat() if latest_date else e_iso

        base_filter = {
            "p_zones": [entity] if level == "zone" else None,
            "p_mensa_cls": [entity] if level == "mensa_cl" else None,
            "p_mensa_als": [entity] if level == "mensa_al" else None,
            "p_source_dcs": [entity] if level == "source_dc" else None,
            "p_dc_codes": [entity] if level == "dc_code" else None,
            "p_statuses": None,
        }
        rpc_p = {**base_filter, "p_start_date": s_iso, "p_end_date": e_iso}
        key_p = {
            "level": level,
            "entity": entity,
            "start_date": s_iso,
            "end_date": e_iso,
            "latest_date": ref_date,
            "child_level": child_level,
        }

        async def _load():
            tasks = [
                fetch_three_day_snapshot(ref_date, base_filter),
                supabase.rpc("get_kpi_summary", rpc_p),
                supabase.rpc("get_daily_trend", rpc_p),
                supabase.rpc("get_status_breakdown", rpc_p),
            ]
            if child_level:
                tasks.append(
                    supabase.rpc(
                        "get_hub_breakdown",
                        {
                            **rpc_p,
                            "p_group_by": child_level,
                            "p_search": None,
                            "p_sort_dir": "desc",
                            "p_limit": 500,
                            "p_offset": 0,
                        },
                    )
                )
            results = await asyncio.gather(*tasks)
            return {
                "three_day": results[0],
                "kpis": results[1],
                "trend": results[2] or [],
                "statuses": results[3] or [],
                "children": (results[4] or {}).get("rows", []) if child_level else [],
            }

        return await _with_cache(cache, response, "profile", key_p, _load)

    @r.get("/compare")
    async def get_compare(
        response: Response,
        start_a: str = Query(...),
        end_a: str = Query(...),
        start_b: str = Query(...),
        end_b: str = Query(...),
        group_by: str = Query("mensa_al"),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        """1-call Period A vs Period B comparison bundle."""
        if group_by not in VALID_GROUP_BY:
            raise HTTPException(status_code=400, detail=f"Invalid group_by: {group_by}")
        key_a, rpc_a = build_filter_params(start_a, end_a, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        key_b, rpc_b = build_filter_params(start_b, end_b, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        key_p = {"a": key_a, "b": key_b, "group_by": group_by}

        async def _load():
            kpi_a, kpi_b, st_a, st_b, hub_a, hub_b = await asyncio.gather(
                supabase.rpc("get_kpi_summary", rpc_a),
                supabase.rpc("get_kpi_summary", rpc_b),
                supabase.rpc("get_status_breakdown", rpc_a),
                supabase.rpc("get_status_breakdown", rpc_b),
                supabase.rpc("get_hub_breakdown", {**rpc_a, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
                supabase.rpc("get_hub_breakdown", {**rpc_b, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
            )
            return {
                "kpi_a": kpi_a,
                "kpi_b": kpi_b,
                "statuses_a": st_a or [],
                "statuses_b": st_b or [],
                "rows_a": (hub_a or {}).get("rows", []),
                "rows_b": (hub_b or {}).get("rows", []),
            }

        return await _with_cache(cache, response, "compare", key_p, _load)

    @r.get("/matrix")
    async def get_matrix(
        response: Response,
        start_date: str = Query(...),
        end_date: str = Query(...),
        row_by: str = Query("zone"),
        col_by: str = Query("date"),  # 'date' | 'status'
        limit: int = Query(50, ge=1, le=200),
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        """
        Cross-tab matrix (Rows: Region/CL/AL/Source DC/Dexter x Columns: Dates OR Top Statuses).
        Uses parallel RPC fan-out so PostgREST's 1,000-row cap never truncates totals.
        """
        if row_by not in VALID_GROUP_BY:
            raise HTTPException(status_code=400, detail=f"Invalid row_by: {row_by}")
        if col_by not in {"date", "status"}:
            raise HTTPException(status_code=400, detail="col_by must be 'date' or 'status'")
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        key_p.update({"row_by": row_by, "col_by": col_by, "limit": limit})

        async def _load():
            # First get row headers ranked by total breaches
            top_rows_resp = await supabase.rpc(
                "get_hub_breakdown",
                {**rpc_p, "p_group_by": row_by, "p_search": None, "p_sort_dir": "desc", "p_limit": limit, "p_offset": 0},
            )
            base_rows = (top_rows_resp or {}).get("rows", [])
            if not base_rows:
                return {"row_by": row_by, "col_by": col_by, "columns": [], "rows": []}

            if col_by == "date":
                trend = await supabase.rpc("get_daily_trend", rpc_p)
                cols = sorted([d["report_date"] for d in (trend or [])])[-14:]  # cap to 14 visible date cols

                async def _col_date(d: str):
                    res = await supabase.rpc(
                        "get_hub_breakdown",
                        {**rpc_p, "p_start_date": d, "p_end_date": d, "p_group_by": row_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0},
                    )
                    return d, {x["group_key"]: int(x["breach_count"]) for x in (res or {}).get("rows", [])}

                col_results = await asyncio.gather(*[_col_date(d) for d in cols])
            else:
                st_resp = await supabase.rpc("get_status_breakdown", rpc_p)
                cols = [s["latest_status"] for s in (st_resp or [])[:10]]  # top 10 statuses

                async def _col_status(st: str):
                    res = await supabase.rpc(
                        "get_hub_breakdown",
                        {**rpc_p, "p_statuses": [st], "p_group_by": row_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0},
                    )
                    return st, {x["group_key"]: int(x["breach_count"]) for x in (res or {}).get("rows", [])}

                col_results = await asyncio.gather(*[_col_status(st) for st in cols])

            col_map = dict(col_results)
            matrix_rows = []
            for r in base_rows:
                k = r["group_key"]
                cells = {c: col_map.get(c, {}).get(k, 0) for c in cols}
                matrix_rows.append({
                    "key": k,
                    "zone": r.get("zone"),
                    "mensa_cl": r.get("mensa_cl"),
                    "mensa_al": r.get("mensa_al"),
                    "source_dc": r.get("source_dc"),
                    "total": int(r.get("breach_count", 0)),
                    "cells": cells,
                })
            return {"row_by": row_by, "col_by": col_by, "columns": cols, "rows": matrix_rows}

        return await _with_cache(cache, response, "matrix", key_p, _load)

    # ------------------------------------------------------------------
    # REAL .XLSX REPORT EXPORTS (powered by xlsxwriter)
    # ------------------------------------------------------------------
    @r.get("/export-xlsx")
    async def export_xlsx(
        report_type: str = Query("hubs"),  # overview | hubs | statuses | matrix | profile | compare
        start_date: str = Query(...),
        end_date: str = Query(...),
        group_by: str = Query("dc_code"),
        col_by: str = Query("date"),
        level: str | None = None,
        entity: str | None = None,
        start_b: str | None = None,
        end_b: str | None = None,
        zones: str | None = None,
        mensa_cls: str | None = None,
        mensa_als: str | None = None,
        source_dcs: str | None = None,
        dc_codes: str | None = None,
        statuses: str | None = None,
    ):
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        sheets: list[dict[str, Any]] = []
        filename = f"cpd_breaches_{report_type}_{start_date}_to_{end_date}.xlsx"

        if report_type == "overview":
            bundle = await compute_overview_bundle(key_p, rpc_p, end_date)
            td = bundle["three_day_pan_india"]
            sheets.append({
                "name": "Pan_India_3Day",
                "headers": ["Snapshot", "Date", "Total Breaches", "Impacted Dexters", "Top Status", "Top Status Count"],
                "rows": [
                    ["Latest", td["latest"]["date"], td["latest"]["total_breaches"], td["latest"]["distinct_dcs"], td["latest"]["top_status"] or "", td["latest"]["top_status_count"]],
                    ["Yesterday", td["yesterday"]["date"], td["yesterday"]["total_breaches"], td["yesterday"]["distinct_dcs"], td["yesterday"]["top_status"] or "", td["yesterday"]["top_status_count"]],
                    ["Day Before", td["day_before"]["date"], td["day_before"]["total_breaches"], td["day_before"]["distinct_dcs"], td["day_before"]["top_status"] or "", td["day_before"]["top_status_count"]],
                ],
                "num_cols": [2, 3, 5],
            })
            sheets.append({
                "name": "Top_5_ALs",
                "headers": ["Area Lead", "Cluster Lead", "Region", "Dexters", "Breaches", "Share %"],
                "rows": [[r["group_key"], r.get("mensa_cl"), r.get("zone"), r.get("dc_count"), r.get("breach_count"), float(r.get("share_pct", 0))] for r in bundle["top_als"]],
                "num_cols": [3, 4],
                "pct_cols": [5],
            })
            sheets.append({
                "name": "Top_20_Source_DCs",
                "headers": ["Source DC", "Area Lead", "Cluster Lead", "Region", "Dexters", "Breaches", "Share %"],
                "rows": [[r["group_key"], r.get("mensa_al"), r.get("mensa_cl"), r.get("zone"), r.get("dc_count"), r.get("breach_count"), float(r.get("share_pct", 0))] for r in bundle["top_source_dcs"]],
                "num_cols": [4, 5],
                "pct_cols": [6],
            })
            sheets.append({
                "name": "Top_20_Dexters",
                "headers": ["Dexter (DC Code)", "Source DC", "Area Lead", "Cluster Lead", "Region", "Breaches", "Share %", "Top Status"],
                "rows": [[r["group_key"], r.get("source_dc"), r.get("mensa_al"), r.get("mensa_cl"), r.get("zone"), r.get("breach_count"), float(r.get("share_pct", 0)), r.get("top_status_sample")] for r in bundle["top_dexters"]],
                "num_cols": [5],
                "pct_cols": [6],
            })
            sheets.append({
                "name": "Status_Categories",
                "headers": ["Latest Status", "Breaches", "Impacted Dexters", "Share %"],
                "rows": [[s["latest_status"], s["breach_count"], s["distinct_dcs"], float(s["share_pct"])] for s in bundle["statuses"]],
                "num_cols": [1, 2],
                "pct_cols": [3],
            })
        elif report_type == "statuses":
            st_rows, by_al, by_dc = await asyncio.gather(
                supabase.rpc("get_status_breakdown", rpc_p),
                supabase.rpc("get_hub_breakdown", {**rpc_p, "p_group_by": "mensa_al", "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
                supabase.rpc("get_hub_breakdown", {**rpc_p, "p_group_by": "dc_code", "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
            )
            sheets.append({
                "name": "Status_Summary",
                "headers": ["Latest Status", "Breaches", "Impacted Dexters", "Share %"],
                "rows": [[s["latest_status"], s["breach_count"], s["distinct_dcs"], float(s["share_pct"])] for s in (st_rows or [])],
                "num_cols": [1, 2],
                "pct_cols": [3],
            })
            sheets.append({
                "name": "By_Area_Lead",
                "headers": ["Area Lead", "Cluster Lead", "Region", "Dexters", "Breaches", "Share %"],
                "rows": [[r["group_key"], r.get("mensa_cl"), r.get("zone"), r.get("dc_count"), r.get("breach_count"), float(r.get("share_pct", 0))] for r in (by_al or {}).get("rows", [])],
                "num_cols": [3, 4],
                "pct_cols": [5],
            })
            sheets.append({
                "name": "By_Dexter",
                "headers": ["Dexter", "Source DC", "Area Lead", "Cluster Lead", "Region", "Breaches", "Share %"],
                "rows": [[r["group_key"], r.get("source_dc"), r.get("mensa_al"), r.get("mensa_cl"), r.get("zone"), r.get("breach_count"), float(r.get("share_pct", 0))] for r in (by_dc or {}).get("rows", [])],
                "num_cols": [5],
                "pct_cols": [6],
            })
        elif report_type == "matrix":
            if group_by not in VALID_GROUP_BY:
                group_by = "zone"
            # Reuse /matrix logic cleanly via inline fetch
            top_resp = await supabase.rpc("get_hub_breakdown", {**rpc_p, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 200, "p_offset": 0})
            base_rows = (top_resp or {}).get("rows", [])
            if col_by == "status":
                st_resp = await supabase.rpc("get_status_breakdown", rpc_p)
                cols = [s["latest_status"] for s in (st_resp or [])[:12]]
                col_res = await asyncio.gather(*[
                    supabase.rpc("get_hub_breakdown", {**rpc_p, "p_statuses": [st], "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0})
                    for st in cols
                ])
            else:
                tr = await supabase.rpc("get_daily_trend", rpc_p)
                cols = sorted([d["report_date"] for d in (tr or [])])[-31:]
                col_res = await asyncio.gather(*[
                    supabase.rpc("get_hub_breakdown", {**rpc_p, "p_start_date": d, "p_end_date": d, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0})
                    for d in cols
                ])
            cmap = {c: {x["group_key"]: int(x["breach_count"]) for x in (res or {}).get("rows", [])} for c, res in zip(cols, col_res)}
            headers = [group_by.upper(), "Region", "Total"] + cols
            mrows = [[r["group_key"], r.get("zone") or "", int(r["breach_count"])] + [cmap[c].get(r["group_key"], 0) for c in cols] for r in base_rows]
            sheets.append({"name": f"Matrix_{group_by}_{col_by}", "headers": headers, "rows": mrows, "num_cols": list(range(2, len(headers)))})
        elif report_type == "profile" and level in VALID_GROUP_BY and entity:
            filename = f"cpd_profile_{level}_{entity}_{start_date}_to_{end_date}.xlsx".replace(" ", "_")
            pf = {
                "p_zones": [entity] if level == "zone" else None,
                "p_mensa_cls": [entity] if level == "mensa_cl" else None,
                "p_mensa_als": [entity] if level == "mensa_al" else None,
                "p_source_dcs": [entity] if level == "source_dc" else None,
                "p_dc_codes": [entity] if level == "dc_code" else None,
                "p_statuses": None,
            }
            prpc = {**pf, "p_start_date": start_date, "p_end_date": end_date}
            td, st_rows, tr_rows, dc_rows = await asyncio.gather(
                fetch_three_day_snapshot(end_date, pf),
                supabase.rpc("get_status_breakdown", prpc),
                supabase.rpc("get_daily_trend", prpc),
                supabase.rpc("get_hub_breakdown", {**prpc, "p_group_by": "dc_code", "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
            )
            sheets.append({
                "name": "3Day_Snapshot",
                "headers": ["Snapshot", "Date", "Breaches", "Top Status"],
                "rows": [
                    ["Latest", td["latest"]["date"], td["latest"]["total_breaches"], td["latest"]["top_status"] or ""],
                    ["Yesterday", td["yesterday"]["date"], td["yesterday"]["total_breaches"], td["yesterday"]["top_status"] or ""],
                    ["Day Before", td["day_before"]["date"], td["day_before"]["total_breaches"], td["day_before"]["top_status"] or ""],
                ],
                "num_cols": [2],
            })
            sheets.append({
                "name": "Daily_Trend",
                "headers": ["Date", "Breaches", "Impacted Dexters"],
                "rows": [[d["report_date"], d["total_breaches"], d["distinct_dcs"]] for d in (tr_rows or [])],
                "num_cols": [1, 2],
            })
            sheets.append({
                "name": "Status_Breakdown",
                "headers": ["Latest Status", "Breaches", "Share %"],
                "rows": [[s["latest_status"], s["breach_count"], float(s["share_pct"])] for s in (st_rows or [])],
                "num_cols": [1],
                "pct_cols": [2],
            })
            sheets.append({
                "name": "Dexters",
                "headers": ["Dexter", "Source DC", "Area Lead", "Cluster Lead", "Region", "Breaches", "Share %"],
                "rows": [[r["group_key"], r.get("source_dc"), r.get("mensa_al"), r.get("mensa_cl"), r.get("zone"), r.get("breach_count"), float(r.get("share_pct", 0))] for r in (dc_rows or {}).get("rows", [])],
                "num_cols": [5],
                "pct_cols": [6],
            })
        elif report_type == "compare" and start_b and end_b:
            _, rpc_b = build_filter_params(start_b, end_b, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
            if group_by not in VALID_GROUP_BY:
                group_by = "mensa_al"
            ha, hb = await asyncio.gather(
                supabase.rpc("get_hub_breakdown", {**rpc_p, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
                supabase.rpc("get_hub_breakdown", {**rpc_b, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0}),
            )
            mb = {x["group_key"]: x for x in (hb or {}).get("rows", [])}
            ma = {x["group_key"]: x for x in (ha or {}).get("rows", [])}
            all_keys = sorted(set(ma.keys()) | set(mb.keys()))
            crows = []
            for k in all_keys:
                a_cnt = int((ma.get(k) or {}).get("breach_count", 0))
                b_cnt = int((mb.get(k) or {}).get("breach_count", 0))
                pct = round(((a_cnt - b_cnt) / b_cnt) * 100, 2) if b_cnt > 0 else 0.0
                zone = (ma.get(k) or mb.get(k) or {}).get("zone", "")
                crows.append([k, zone, b_cnt, a_cnt, a_cnt - b_cnt, pct])
            crows.sort(key=lambda x: -abs(x[4]))
            sheets.append({
                "name": f"Compare_{group_by}",
                "headers": [group_by.upper(), "Region", f"Prev ({start_b} to {end_b})", f"Curr ({start_date} to {end_date})", "Net Shift", "% Change"],
                "rows": crows,
                "num_cols": [2, 3, 4],
                "pct_cols": [5],
            })
        else:
            if group_by not in VALID_GROUP_BY:
                group_by = "dc_code"
            resp = await supabase.rpc("get_hub_breakdown", {**rpc_p, "p_group_by": group_by, "p_search": None, "p_sort_dir": "desc", "p_limit": 500, "p_offset": 0})
            rows = (resp or {}).get("rows", [])
            sheets.append({
                "name": f"By_{group_by}",
                "headers": [group_by.upper(), "Source DC", "Area Lead", "Cluster Lead", "Region", "Dexters", "Days", "Breaches", "Share %", "Top Status"],
                "rows": [[r["group_key"], r.get("source_dc") or "", r.get("mensa_al") or "", r.get("mensa_cl") or "", r.get("zone") or "", r.get("dc_count"), r.get("days_reported"), r.get("breach_count"), float(r.get("share_pct", 0)), r.get("top_status_sample") or ""] for r in rows],
                "num_cols": [5, 6, 7],
                "pct_cols": [8],
            })

        xlsx_bytes = build_xlsx_bytes(sheets)
        return StreamingResponse(
            iter([xlsx_bytes]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # EXISTING GRANULAR ENDPOINTS (kept 100% backward compatible)
    # ------------------------------------------------------------------
    @r.get("/meta")
    async def get_meta(response: Response):
        return await _with_cache(cache, response, "meta", {}, lambda: supabase.rpc("get_meta_summary"))

    @r.get("/filters")
    async def get_filters(response: Response):
        return await _with_cache(cache, response, "filters", {}, lambda: supabase.rpc("get_filter_options"))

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
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        return await _with_cache(cache, response, "kpis", key_p, lambda: supabase.rpc("get_kpi_summary", rpc_p))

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
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        return await _with_cache(cache, response, "trend", key_p, lambda: supabase.rpc("get_daily_trend", rpc_p))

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
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        selected_zones = key_p["zones"] or ["North", "South", "West", "East"]

        async def _fetch_pivoted():
            async def _fetch_one(z: str):
                rows = await supabase.rpc("get_daily_trend", {**rpc_p, "p_zones": [z]})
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
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        clean_search = search.strip() if search and search.strip() else None
        key_p.update({"group_by": group_by, "search": clean_search, "sort_dir": sort_dir, "limit": limit, "offset": offset})
        rpc_p.update({"p_group_by": group_by, "p_search": clean_search, "p_sort_dir": sort_dir, "p_limit": limit, "p_offset": offset})
        return await _with_cache(cache, response, "hubs", key_p, lambda: supabase.rpc("get_hub_breakdown", rpc_p))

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
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        return await _with_cache(cache, response, "statuses", key_p, lambda: supabase.rpc("get_status_breakdown", rpc_p))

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
        key_p, rpc_p = build_filter_params(start_date, end_date, zones, mensa_cls, mensa_als, source_dcs, dc_codes, statuses)
        return await _with_cache(cache, response, "status-trend", key_p, lambda: supabase.rpc("get_status_trend", rpc_p))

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
            lambda: supabase.rpc("get_unmapped_dcs", {"p_start_date": s_iso, "p_end_date": e_iso}),
        )

    return r
