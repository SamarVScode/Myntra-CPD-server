"""
Ultra-fast Excel / ODS parser powered by python-calamine (Rust).
Reads an ~8.8 MB workbook in a fraction of a second with minimal memory.

Rules (matched 1:1 with gas/Pipeline.gs & Supabase constraints):
  - Match tabs ['East', 'North', 'West', 'South'] after .strip() (handles 'North ').
  - Normalize headers with .strip().lower(); FIRST occurrence wins
    (handles ' packet_id', blank headers, duplicate trailing columns).
  - Required columns: tracking_number, latest status, dc code, source dc.
  - Skip rows with blank tracking_number.
  - Strictly exclude status == 'delivered' (case-insensitive).
  - Count DISTINCT tracking_number per (region, dc_code, source_dc, latest_status).
"""

from collections import defaultdict
from io import BytesIO
from pathlib import Path
from typing import Any

from python_calamine import CalamineWorkbook

TARGET_TABS = ["East", "North", "West", "South"]
REQUIRED_HEADERS = {
    "tracking_number": "tracking_number",
    "latest_status": "latest status",
    "dc_code": "dc code",
    "source_dc": "source dc",
}
EXCLUDED_STATUSES = {"delivered"}


def _clean(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def parse_breach_workbook(source: bytes | str | Path) -> dict[str, Any]:
    """
    Parse raw bytes or file path of .xlsx/.ods/.xlsb/.xls workbook.
    Returns { rows, raw_rows_read, excluded_delivered_count, total_breaches, by_region }.
    """
    if isinstance(source, (bytes, bytearray)):
        wb = CalamineWorkbook.from_filelike(BytesIO(source))
    else:
        wb = CalamineWorkbook.from_path(str(source))

    # Map trimmed region name -> exact sheet title
    actual_tabs: dict[str, str] = {}
    for sheet_name in wb.sheet_names:
        norm = sheet_name.strip()
        if norm in TARGET_TABS and norm not in actual_tabs:
            actual_tabs[norm] = sheet_name

    missing_tabs = [t for t in TARGET_TABS if t not in actual_tabs]
    if missing_tabs:
        raise ValueError(f"Missing required tabs: {', '.join(missing_tabs)}")

    buckets: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    raw_rows_read = 0
    excluded_delivered = 0
    by_region: dict[str, int] = {}

    for region in TARGET_TABS:
        actual_name = actual_tabs[region]
        sheet_data = wb.get_sheet_by_name(actual_name).to_python(skip_empty_area=False)
        if not sheet_data:
            raise ValueError(f'Tab "{actual_name}" is empty')

        header_row = sheet_data[0]
        header_map: dict[str, int] = {}
        for idx, h in enumerate(header_row):
            key = _clean(h).lower()
            if key and key not in header_map:
                header_map[key] = idx

        col_idx: dict[str, int] = {}
        missing_cols: list[str] = []
        for field, hdr in REQUIRED_HEADERS.items():
            if hdr in header_map:
                col_idx[field] = header_map[hdr]
            else:
                missing_cols.append(hdr)
        if missing_cols:
            raise ValueError(
                f'Tab "{actual_name}" missing required columns: {", ".join(missing_cols)}'
            )

        i_tid = col_idx["tracking_number"]
        i_status = col_idx["latest_status"]
        i_dc = col_idx["dc_code"]
        i_src = col_idx["source_dc"]

        region_tids: set[str] = set()
        for row in sheet_data[1:]:
            if not row:
                continue
            tid = _clean(row[i_tid]) if i_tid < len(row) else ""
            if not tid:
                continue

            raw_rows_read += 1
            raw_status = _clean(row[i_status]) if i_status < len(row) else ""
            if raw_status.lower() in EXCLUDED_STATUSES:
                excluded_delivered += 1
                continue

            latest_status = raw_status or "(BLANK)"
            dc_code = (_clean(row[i_dc]) if i_dc < len(row) else "") or "(BLANK)"
            source_dc = (_clean(row[i_src]) if i_src < len(row) else "") or "(BLANK)"

            buckets[(region, dc_code, source_dc, latest_status)].add(tid)
            region_tids.add(tid)

        by_region[region] = len(region_tids)

    rows = [
        {
            "region": region,
            "dc_code": dc_code,
            "source_dc": source_dc,
            "latest_status": latest_status,
            "tracking_count": len(tids),
        }
        for (region, dc_code, source_dc, latest_status), tids in sorted(buckets.items())
    ]

    if not rows:
        raise ValueError("Zero breached rows found after excluding Delivered; aborting.")

    return {
        "rows": rows,
        "raw_rows_read": raw_rows_read,
        "excluded_delivered_count": excluded_delivered,
        "total_breaches": sum(r["tracking_count"] for r in rows),
        "aggregated_rows": len(rows),
        "by_region": by_region,
    }
