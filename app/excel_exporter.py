"""
Fast, styled .xlsx report builder powered by xlsxwriter.
Produces clean executive workbooks with frozen header rows, auto-filters,
number formatting, and auto-sized columns — in milliseconds.
"""

from io import BytesIO
from typing import Any
import xlsxwriter


def _safe_sheet_name(name: str) -> str:
    cleaned = "".join(ch for ch in str(name) if ch not in r'[]:*?/\\')
    return (cleaned.strip() or "Sheet")[:31]


def build_xlsx_bytes(sheets: list[dict[str, Any]]) -> bytes:
    """
    sheets: list of { "name": str, "headers": list[str], "rows": list[list[Any]], "num_cols"?: list[int], "pct_cols"?: list[int] }
    """
    buf = BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "constant_memory": False})

    hdr_fmt = wb.add_format({
        "bold": True,
        "font_name": "Calibri",
        "font_size": 10,
        "font_color": "#FFFFFF",
        "bg_color": "#1E3A5F",
        "border": 1,
        "border_color": "#D1D5DB",
        "valign": "vcenter",
        "text_wrap": True,
    })
    text_fmt = wb.add_format({
        "font_name": "Calibri",
        "font_size": 10,
        "border": 1,
        "border_color": "#E5E7EB",
        "valign": "vcenter",
    })
    num_fmt = wb.add_format({
        "font_name": "Calibri",
        "font_size": 10,
        "num_format": "#,##0",
        "border": 1,
        "border_color": "#E5E7EB",
        "valign": "vcenter",
        "align": "right",
    })
    pct_fmt = wb.add_format({
        "font_name": "Calibri",
        "font_size": 10,
        "num_format": "0.00\"%\"",
        "border": 1,
        "border_color": "#E5E7EB",
        "valign": "vcenter",
        "align": "right",
    })
    total_fmt = wb.add_format({
        "bold": True,
        "font_name": "Calibri",
        "font_size": 10,
        "bg_color": "#F1F5F9",
        "border": 1,
        "border_color": "#CBD5E1",
        "valign": "vcenter",
    })

    for spec in sheets:
        ws = wb.add_worksheet(_safe_sheet_name(spec["name"]))
        headers: list[str] = spec.get("headers", [])
        rows: list[list[Any]] = spec.get("rows", [])
        num_cols = set(spec.get("num_cols", []))
        pct_cols = set(spec.get("pct_cols", []))
        bold_last = bool(spec.get("bold_last_row", False))

        col_widths = [max(10, len(str(h)) + 3) for h in headers]
        ws.set_row(0, 22)
        for c_idx, h in enumerate(headers):
            ws.write(0, c_idx, h, hdr_fmt)

        for r_idx, row in enumerate(rows, start=1):
            is_total = bold_last and r_idx == len(rows)
            for c_idx, val in enumerate(row):
                if c_idx >= len(col_widths):
                    col_widths.append(12)
                sval = "" if val is None else str(val)
                if len(sval) + 3 > col_widths[c_idx]:
                    col_widths[c_idx] = min(44, len(sval) + 3)

                if is_total:
                    ws.write(r_idx, c_idx, val, total_fmt)
                elif c_idx in pct_cols and isinstance(val, (int, float)):
                    ws.write_number(r_idx, c_idx, float(val), pct_fmt)
                elif c_idx in num_cols and isinstance(val, (int, float)):
                    ws.write_number(r_idx, c_idx, float(val), num_fmt)
                else:
                    ws.write(r_idx, c_idx, val if val is not None else "", text_fmt)

        for c_idx, w in enumerate(col_widths):
            ws.set_column(c_idx, c_idx, w)

        ws.freeze_panes(1, 1 if len(headers) > 2 else 0)
        if headers:
            ws.autofilter(0, 0, max(1, len(rows)), len(headers) - 1)

    wb.close()
    return buf.getvalue()
