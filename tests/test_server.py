import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException
from app.cache import CacheStore, canonicalize
from app.excel_parser import parse_breach_workbook
from app.validation import build_filter_params, validate_date_window

SAMPLE_XLSX = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "E2E RCA_Required_CPD_Breached_Order_28_Dec_2026.xlsx",
)


class TestServer(unittest.TestCase):
    def test_canonicalize_sorts_deterministically(self):
        a = canonicalize({"end_date": "2026-12-28", "start_date": "2026-12-20", "zones": ["West", "East"], "empty": ""})
        b = canonicalize({"zones": ["East", "West"], "start_date": "2026-12-20", "end_date": "2026-12-28"})
        self.assertEqual(a, b)

    def test_cache_get_set_flush(self):
        store = CacheStore(ttl_seconds=60, max_entries=10, run_check_interval_sec=300)
        k1 = store.make_key("kpis", {"start_date": "2026-12-28", "end_date": "2026-12-28"})
        self.assertIsNone(store.get(k1))
        store.set(k1, {"total_breaches": 18539})
        self.assertEqual(store.get(k1), {"total_breaches": 18539})
        v = store.flush("test")
        self.assertEqual(v, 2)
        k2 = store.make_key("kpis", {"start_date": "2026-12-28", "end_date": "2026-12-28"})
        self.assertNotEqual(k1, k2)
        self.assertIsNone(store.get(k2))

    def test_validation_date_window(self):
        self.assertEqual(validate_date_window("2026-11-15", "2026-12-28"), ("2026-11-15", "2026-12-28"))
        with self.assertRaises(HTTPException):
            validate_date_window("2026-12-29", "2026-12-28")
        with self.assertRaises(HTTPException):
            validate_date_window("2026-01-01", "2026-12-28")

    def test_filter_params_parsing(self):
        key_p, rpc_p = build_filter_params(
            "2026-12-01",
            "2026-12-28",
            mensa_als="Sudhanshu Ranjan, Anil Rathour ",
            statuses="Undelivered_HeavyLoad",
        )
        self.assertEqual(rpc_p["p_mensa_als"], ["Sudhanshu Ranjan", "Anil Rathour"])
        self.assertEqual(rpc_p["p_statuses"], ["Undelivered_HeavyLoad"])
        self.assertIsNone(rpc_p["p_zones"])
        self.assertEqual(key_p["start_date"], "2026-12-01")

    def test_calamine_excel_parser_parity(self):
        if not os.path.exists(SAMPLE_XLSX):
            self.skipTest("Sample xlsx not present")
        t0 = time.perf_counter()
        result = parse_breach_workbook(SAMPLE_XLSX)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        print(f"\n[benchmark] python-calamine parsed 8.8 MB xlsx in {elapsed_ms:.1f} ms")
        self.assertEqual(result["raw_rows_read"], 18550)
        self.assertEqual(result["excluded_delivered_count"], 11)
        self.assertEqual(result["total_breaches"], 18539)
        self.assertEqual(result["aggregated_rows"], 3274)
        self.assertEqual(
            result["by_region"],
            {"East": 2347, "North": 6776, "West": 4332, "South": 5084},
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
