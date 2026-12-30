from datetime import date
import re
from typing import Any

from fastapi import HTTPException

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
VALID_GROUP_BY = {"zone", "mensa_cl", "mensa_al", "source_dc", "dc_code"}
VALID_SORT_DIR = {"asc", "desc"}


def parse_csv_array(val: str | None) -> list[str] | None:
    if not val:
        return None
    items = [s.strip() for s in val.split(",") if s.strip()]
    return items if items else None


def parse_iso_date(val: str, field_name: str) -> date:
    if not val or not ISO_DATE_RE.match(val):
        raise HTTPException(status_code=400, detail=f"{field_name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid calendar date for {field_name}") from exc


def validate_date_window(start_str: str, end_str: str, max_days: int = 120) -> tuple[str, str]:
    s = parse_iso_date(start_str, "start_date")
    e = parse_iso_date(end_str, "end_date")
    if s > e:
        raise HTTPException(status_code=400, detail="start_date must be <= end_date")
    if (e - s).days + 1 > max_days:
        raise HTTPException(status_code=400, detail=f"Date window cannot exceed {max_days} days")
    return s.isoformat(), e.isoformat()


def build_filter_params(
    start_date: str,
    end_date: str,
    zones: str | None = None,
    mensa_cls: str | None = None,
    mensa_als: str | None = None,
    source_dcs: str | None = None,
    dc_codes: str | None = None,
    statuses: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    s_iso, e_iso = validate_date_window(start_date, end_date)
    z = parse_csv_array(zones)
    cl = parse_csv_array(mensa_cls)
    al = parse_csv_array(mensa_als)
    src = parse_csv_array(source_dcs)
    dc = parse_csv_array(dc_codes)
    st = parse_csv_array(statuses)

    key_params = {
        "start_date": s_iso,
        "end_date": e_iso,
        "zones": z,
        "mensa_cls": cl,
        "mensa_als": al,
        "source_dcs": src,
        "dc_codes": dc,
        "statuses": st,
    }
    rpc_params = {
        "p_start_date": s_iso,
        "p_end_date": e_iso,
        "p_zones": z,
        "p_mensa_cls": cl,
        "p_mensa_als": al,
        "p_source_dcs": src,
        "p_dc_codes": dc,
        "p_statuses": st,
    }
    return key_params, rpc_params
