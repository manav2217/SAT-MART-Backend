"""Unit tests for sync.py. Run from agent/:  python3 -m unittest discover -s tests -v

No network, database or Turnover Center needed: the API is replaced by a fake.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sync  # noqa: E402


class ToNumber(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(sync.to_number(5), 5.0)
        self.assertEqual(sync.to_number(5.5), 5.5)

    def test_strings_with_symbols(self):
        self.assertEqual(sync.to_number(" 1,234.50 "), 1234.5)
        self.assertEqual(sync.to_number("₹99"), 99.0)

    def test_blank_none_and_junk_are_zero(self):
        for v in (None, "", "   ", "abc", "1.2.3"):
            self.assertEqual(sync.to_number(v), 0.0, v)

    def test_negative(self):
        self.assertEqual(sync.to_number("-3"), -3.0)

    def test_decimal_type(self):
        from decimal import Decimal
        self.assertEqual(sync.to_number(Decimal("12.50")), 12.5)


class IsTrue(unittest.TestCase):
    def test_values(self):
        for v in (1, "1", True, "True", "yes", "Y", "1.0", " 1 "):
            self.assertTrue(sync.is_true(v), repr(v))
        for v in (0, "0", False, "False", None, "", "no", "2"):
            self.assertFalse(sync.is_true(v), repr(v))


class PlaceholderNames(unittest.TestCase):
    def test_placeholders(self):
        for n in ("10/-", "100/-", " 50/- ", "Rs 20", "XXXX", "AAA", "", "  ", "5.00"):
            self.assertTrue(sync.is_placeholder_name(n), repr(n))

    def test_real_items(self):
        for n in ("5 STAR 20/-", "A HING 10/-", "TATA SALT 1KG", "AA BATTERY", "7UP 250ML",
                  "BALAJI RATLAMI 10/-"):
            self.assertFalse(sync.is_placeholder_name(n), repr(n))


class Sanitize(unittest.TestCase):
    def row(self, **kw):
        return {"code": "1", "name": "A", **kw}

    def test_good_rows_untouched(self):
        rows, notes = sync.sanitize([self.row(price=275.0, mrp=305.0, stock=3.0)])
        self.assertEqual(rows[0]["mrp"], 305.0)
        self.assertEqual(notes, [])

    def test_barcode_after_mrp_is_recovered(self):
        rows, notes = sync.sanitize([self.row(price=540.0, mrp=735510000000000.0)])
        self.assertEqual(rows[0]["mrp"], 735.0)
        self.assertEqual(notes[0]["problem"], "MRP wrong")
        self.assertEqual(notes[0]["app_value"], "735")
        self.assertIn("worked out", notes[0]["text"])

    def test_mrp_that_fits_but_is_absurd_is_recovered(self):
        rows, _ = sync.sanitize([self.row(price=65.0, mrp=7589018.0)])
        self.assertEqual(rows[0]["mrp"], 75.0)

    def test_unrecoverable_mrp_falls_back_to_price(self):
        rows, notes = sync.sanitize([self.row(price=34.0, mrp=1200.0)])
        self.assertEqual(rows[0]["mrp"], 34.0)
        self.assertIn("selling price", notes[0]["text"])

    def test_mrp_exactly_ten_times_is_allowed(self):
        rows, notes = sync.sanitize([self.row(price=10.0, mrp=100.0)])
        self.assertEqual(rows[0]["mrp"], 100.0)
        self.assertEqual(notes, [])

    def test_negative_mrp(self):
        rows, _ = sync.sanitize([self.row(price=10.0, mrp=-5.0)])
        self.assertEqual(rows[0]["mrp"], 10.0)

    def test_big_mrp_with_zero_price(self):
        rows, _ = sync.sanitize([self.row(price=0.0, mrp=1e12)])
        self.assertEqual(rows[0]["mrp"], 0.0)

    def test_impossible_price_skips_item(self):
        rows, notes = sync.sanitize([self.row(price=1e9, mrp=1e9), self.row(code="2", price=5.0)])
        self.assertEqual([r["code"] for r in rows], ["2"])
        self.assertIn("skipped", notes[0]["text"])

    def test_impossible_stock_becomes_zero(self):
        rows, notes = sync.sanitize([self.row(price=5.0, stock=17802524030267.0)])
        self.assertEqual(rows[0]["stock"], 0.0)
        self.assertIn("stock", notes[0]["text"])

    def test_large_but_real_stock_kept(self):
        rows, notes = sync.sanitize([self.row(price=5.0, stock=-20.0), self.row(code="2", price=1.0, stock=50000.0)])
        self.assertEqual([r["stock"] for r in rows], [-20.0, 50000.0])
        self.assertEqual(notes, [])

    def test_missing_numbers_are_fine(self):
        rows, notes = sync.sanitize([self.row()])
        self.assertEqual(len(rows), 1)
        self.assertEqual(notes, [])


class RecoverMrp(unittest.TestCase):
    # (selling price, MRP typed in TOC, expected MRP) - all from the real export
    CASES = [
        (10, 1089, 10), (10, 1090, 10), (20, 20890, 20), (30, 30901, 30),
        (60, 6001, 60), (470, 542895, 542), (950, 120089, 1200), (50, 508, 50),
        (40, 5533, 55), (5, 58, 5), (14, 168902, 16), (249, 28906, 289),
        (1075, 137508, 1375), (29.55, 308, 30), (20, 2036620, 20), (440, 79960, 799),
        (65, 7589018, 75), (540, 735510000000000, 735),
    ]

    def test_real_cases(self):
        for price, bad, want in self.CASES:
            self.assertEqual(sync.recover_mrp(price, bad), want, f"{price} / {bad}")

    def test_never_below_price_or_above_three_times(self):
        for price, bad, _ in self.CASES:
            v = sync.recover_mrp(price, bad)
            self.assertGreaterEqual(v, price)
            self.assertLessEqual(v, price * 3)

    def test_no_sensible_prefix(self):
        self.assertIsNone(sync.recover_mrp(34, 1200))      # 1, 12, 120: none in 34..102
        self.assertIsNone(sync.recover_mrp(30859, 2.35891e15))

    def test_bad_inputs(self):
        for price, bad in [(0, 1089), (None, 1089), (-5, 1089), (10, None), (10, 0), (10, -1089)]:
            self.assertIsNone(sync.recover_mrp(price, bad), f"{price} / {bad}")

    def test_whole_number_is_never_returned(self):
        # Only a shorter leading part counts; the full (wrong) number is never used.
        self.assertIsNone(sync.recover_mrp(100, 250))


class FixReport(unittest.TestCase):
    def test_report_columns(self):
        _, notes = sync.sanitize([
            {"code": "1", "name": "KIT KAT 10/-", "price": 10.0, "mrp": 1090.0},
            {"code": "2", "name": "NESCAFE", "price": 5.0, "stock": 1.7e13},
        ])
        path = Path(tempfile.mkdtemp()) / "fix.csv"
        sync.write_fix_report(notes, path)
        import csv as _csv
        with path.open(encoding="utf-8-sig") as f:
            rows = list(_csv.reader(f))
        self.assertEqual(rows[0], ["TOC item no", "item name", "problem", "value in TOC", "app uses"])
        self.assertEqual(rows[1], ["1", "KIT KAT 10/-", "MRP wrong", "1090", "10"])
        self.assertEqual(rows[2][2:], ["Stock wrong", "17000000000000", "0"])

    def test_read_source_writes_report_next_to_config(self):
        base = Path(tempfile.mkdtemp())
        orig = sync.read_csv
        sync.read_csv = lambda src, cols: [{"code": "1", "name": "KIT KAT", "price": 10.0, "mrp": 1090.0}]
        try:
            sync.read_source({"source": {"type": "csv", "path": "x"}, "_base_dir": str(base)})
        finally:
            sync.read_csv = orig
        self.assertTrue((base / "fix_in_toc.csv").exists())

    def test_no_report_when_nothing_fixed(self):
        base = Path(tempfile.mkdtemp())
        orig = sync.read_csv
        sync.read_csv = lambda src, cols: [{"code": "1", "name": "A", "price": 10.0, "mrp": 12.0}]
        try:
            sync.read_source({"source": {"type": "csv", "path": "x"}, "_base_dir": str(base)})
        finally:
            sync.read_csv = orig
        self.assertFalse((base / "fix_in_toc.csv").exists())


class CounterItems(unittest.TestCase):
    def test_default_loose_items(self):
        rule = sync.skip_rule({})
        for n in ("TEA", "tea", " Masala ", "WHEAT", "BISCUIT", "CAKE", "SAT MART 1", "SAT  MART 1"):
            self.assertTrue(rule({"code": "1", "name": n}), n)

    def test_real_products_are_kept(self):
        rule = sync.skip_rule({})
        for n in ("TATA TEA 500GM", "TEA MASALA 50GM", "PARLE BISCUIT", "SAT MART DABUR AMLA 275ML", "CAKE RUSK"):
            self.assertFalse(rule({"code": "1", "name": n}), n)

    def test_config_adds_names_and_codes(self):
        rule = sync.skip_rule({"skip_names": ["loose sugar"], "skip_codes": [31588, " 999 "]})
        self.assertTrue(rule({"code": "5", "name": "LOOSE  SUGAR"}))
        self.assertTrue(rule({"code": "31588", "name": "anything"}))
        self.assertTrue(rule({"code": "999", "name": "x"}))
        self.assertTrue(rule({"code": "5", "name": "TEA"}), "defaults still apply")
        self.assertFalse(rule({"code": "5", "name": "SUGAR 1KG"}))


class ShortOutput(unittest.TestCase):
    def run_read(self, n_bad, verbose=False):
        orig = sync.read_csv
        sync.read_csv = lambda src, cols: [
            {"code": str(i), "name": f"ITEM {i}", "price": 10.0, "mrp": 1089.0} for i in range(n_bad)]
        try:
            with self.assertLogs("sat-sync", level="WARNING") as cm:
                sync.read_source({"source": {"type": "csv", "path": "x"}, "fix_report": None,
                                  "_verbose": verbose})
        finally:
            sync.read_csv = orig
        return cm.output

    def test_few_lines_by_default(self):
        out = self.run_read(40)
        self.assertLessEqual(len(out), 7)
        self.assertTrue(any("and 35 more" in l for l in out))

    def test_verbose_lists_everything(self):
        self.assertEqual(len(self.run_read(12, verbose=True)), 13)


class Clean(unittest.TestCase):
    def test_trims(self):
        self.assertEqual(sync.clean("  Atta "), "Atta")

    def test_blank_is_none(self):
        self.assertIsNone(sync.clean("   "))
        self.assertIsNone(sync.clean(""))
        self.assertIsNone(sync.clean(None))

    def test_non_strings(self):
        self.assertEqual(sync.clean(1001), "1001")


class Normalise(unittest.TestCase):
    COLS = {"code": "Item Code", "name": "Item Name", "price": "Sale Rate", "stock": "Stock"}

    def test_maps_columns(self):
        r = sync.normalise({"Item Code": "TC-1", "Item Name": " Atta ", "Sale Rate": "275", "Stock": "3"}, self.COLS)
        self.assertEqual(r, {"code": "TC-1", "name": "Atta", "price": 275.0, "stock": 3.0})

    def test_missing_code_or_name_skips_row(self):
        self.assertIsNone(sync.normalise({"Item Code": "", "Item Name": "Atta"}, self.COLS))
        self.assertIsNone(sync.normalise({"Item Code": "TC-1", "Item Name": "  "}, self.COLS))
        self.assertIsNone(sync.normalise({}, self.COLS))

    def test_unmapped_fields_default_to_same_name(self):
        r = sync.normalise({"code": "1", "name": "A", "mrp": "10"}, {})
        self.assertEqual(r["mrp"], 10.0)

    def test_absent_columns_are_left_out_not_zeroed(self):
        # Important: a missing "stock" column must not set stock to 0 in the app.
        r = sync.normalise({"Item Code": "1", "Item Name": "A"}, self.COLS)
        self.assertNotIn("stock", r)
        self.assertNotIn("price", r)

    def test_column_mapped_to_none_is_ignored(self):
        r = sync.normalise({"code": "1", "name": "A", "brand": "X"}, {"brand": None})
        self.assertNotIn("brand", r)


class ReadCsv(unittest.TestCase):
    def write(self, text: str, encoding="utf-8") -> Path:
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding=encoding, newline="")
        f.write(text)
        f.close()
        self.addCleanup(Path(f.name).unlink)
        return Path(f.name)

    def test_reads_sample_with_bom(self):
        p = self.write("﻿Item Code,Item Name,Sale Rate\nTC-1,Atta,275\n,No code,1\nTC-2,,5\n")
        rows = sync.read_csv({"path": str(p)}, {"code": "Item Code", "name": "Item Name", "price": "Sale Rate"})
        self.assertEqual(rows, [{"code": "TC-1", "name": "Atta", "price": 275.0}])

    def test_semicolon_delimiter(self):
        p = self.write("code;name;price\n1;A;10\n")
        rows = sync.read_csv({"path": str(p), "delimiter": ";"}, {})
        self.assertEqual(rows[0]["price"], 10.0)

    def test_quoted_commas(self):
        p = self.write('code,name,price\n1,"Biscuits, Cream",10\n')
        self.assertEqual(sync.read_csv({"path": str(p)}, {})[0]["name"], "Biscuits, Cream")

    def test_bundled_sample_file(self):
        cfg_cols = {"code": "Item Code", "name": "Item Name", "barcode": "Barcode", "group": "Group",
                    "brand": "Brand", "unit": "Pack", "mrp": "MRP", "price": "Sale Rate",
                    "stock": "Stock", "gst": "GST %"}
        rows = sync.read_csv({"path": str(Path(sync.__file__).with_name("sample_items.csv"))}, cfg_cols)
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(r["code"] and r["name"] for r in rows))


class BuildQuery(unittest.TestCase):
    BASE = "SELECT {CATEGORY_EXPR} WHERE p = {PROFILE_ID} {ECOMMERCE_FILTER}"

    def test_fills_placeholders(self):
        q = sync.build_query({"query": self.BASE, "profile_id": 1317}, Path("."))
        self.assertIn("p = 1317", q)
        self.assertNotIn("{", q)

    def test_default_category_is_category_then_drug_group(self):
        q = sync.build_query({"query": self.BASE}, Path("."))
        self.assertIn("COALESCE(", q)
        self.assertLess(q.index("GlobalVals"), q.index("dbo.Generic"))
        self.assertIn("NULLIF(g.CompanyName, 'NA')", q)

    def test_category_text_is_cast_safely(self):
        q = sync.build_query({"query": self.BASE, "category_from": "category"}, Path("."))
        self.assertIn("TRY_CAST(im.Category AS int)", q)

    def test_generic_only(self):
        q = sync.build_query({"query": self.BASE, "category_from": "generic"}, Path("."))
        self.assertIn("dbo.Generic", q)
        self.assertNotIn("GlobalVals", q)

    def test_ecommerce_filter(self):
        q = sync.build_query({"query": self.BASE, "ecommerce_only": True}, Path("."))
        self.assertIn("IsEcommerce = 1", q)

    def test_category_source(self):
        q = sync.build_query({"query": self.BASE, "category_from": "category"}, Path("."))
        self.assertIn("GlobalVals", q)

    def test_bad_category_source(self):
        with self.assertRaises(ValueError):
            sync.build_query({"query": self.BASE, "category_from": "x; DROP TABLE"}, Path("."))

    def test_profile_id_must_be_a_number(self):
        with self.assertRaises(ValueError):
            sync.build_query({"query": self.BASE, "profile_id": "1; DROP TABLE x"}, Path("."))

    def test_default_profile(self):
        self.assertIn("p = 1", sync.build_query({"query": self.BASE}, Path(".")))

    def test_query_file_relative_to_config(self):
        q = sync.build_query({"query_file": "toc/toc_items.sql", "profile_id": 7},
                             Path(sync.__file__).parent)
        self.assertIn("im.ProfileId = 7", q)
        self.assertIn("dbo.ItemCmpBar", q)
        self.assertNotIn("{", q)


class ReadSource(unittest.TestCase):
    SRC = {"type": "csv", "path": "x"}

    def cfg(self, **extra):
        return {"source": self.SRC, "categorize": False, "fix_report": None, **extra}

    def test_counter_items_skipped(self):
        self.rows = [{"code": "1", "name": "TEA", "price": 1.0},
                     {"code": "2", "name": "TATA TEA 250GM", "price": 120.0}]
        self.assertEqual([r["code"] for r in sync.read_source(self.cfg())], ["2"])

    def setUp(self):
        self.rows = []
        self._orig = sync.read_csv
        sync.read_csv = lambda src, cols: list(self.rows)

    def tearDown(self):
        sync.read_csv = self._orig

    def test_zero_price_items_skipped_by_default(self):
        self.rows = [{"code": "1", "name": "A", "price": 0.0}, {"code": "2", "name": "B", "price": 5.0}]
        out = sync.read_source(self.cfg())
        self.assertEqual([r["code"] for r in out], ["2"])

    def test_negative_price_skipped(self):
        self.rows = [{"code": "1", "name": "A", "price": -1.0}]
        self.assertEqual(sync.read_source(self.cfg()), [])

    def test_zero_price_kept_when_disabled(self):
        self.rows = [{"code": "1", "name": "A", "price": 0.0}]
        out = sync.read_source(self.cfg(skip_zero_price=False))
        self.assertEqual(len(out), 1)

    def test_rows_without_price_column_are_kept(self):
        self.rows = [{"code": "1", "name": "A"}]
        self.assertEqual(len(sync.read_source(self.cfg())), 1)

    def test_duplicate_codes_last_wins(self):
        self.rows = [{"code": "1", "name": "Old", "price": 1.0}, {"code": "1", "name": "New", "price": 2.0}]
        out = sync.read_source(self.cfg())
        self.assertEqual(out, [{"code": "1", "name": "New", "price": 2.0}])

    def test_placeholder_items_skipped(self):
        self.rows = [{"code": "1", "name": "10/-", "price": 10.0},
                     {"code": "2", "name": "XXXX", "price": 1.0},
                     {"code": "3", "name": "5 STAR 20/-", "price": 20.0}]
        self.assertEqual([r["code"] for r in sync.read_source(self.cfg())], ["3"])

    def test_include_all_is_default(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0, "stock": 0.0}]
        self.assertEqual(len(sync.read_source(self.cfg())), 1)

    def test_include_in_stock(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0, "stock": 0.0},
                     {"code": "2", "name": "B", "price": 5.0, "stock": -3.0},
                     {"code": "3", "name": "C", "price": 5.0, "stock": 0.5}]
        out = sync.read_source(self.cfg(include="in_stock"))
        self.assertEqual([r["code"] for r in out], ["3"])

    def test_include_in_stock_without_stock_column_keeps_items(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        self.assertEqual(len(sync.read_source(self.cfg(include="in_stock"))), 1)

    def test_include_ecommerce_flag_formats(self):
        self.rows = [{"code": str(i), "name": "A", "price": 5.0, "stock": 0.0, "ecommerce": v}
                     for i, v in enumerate(["1", "True", "true", "0", "False", None, "", "1.0"])]
        out = sync.read_source(self.cfg(include="ecommerce"))
        self.assertEqual(sorted(r["code"] for r in out), ["0", "1", "2", "7"])

    def test_include_in_stock_or_ecommerce(self):
        self.rows = [{"code": "dead", "name": "A", "price": 5.0, "stock": 0.0, "ecommerce": "0"},
                     {"code": "live", "name": "B", "price": 5.0, "stock": 4.0, "ecommerce": "0"},
                     {"code": "picked", "name": "C", "price": 5.0, "stock": 0.0, "ecommerce": "1"}]
        out = sync.read_source(self.cfg(include="in_stock_or_ecommerce"))
        self.assertEqual(sorted(r["code"] for r in out), ["live", "picked"])

    def test_unknown_include_value(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        with self.assertRaises(ValueError):
            sync.read_source(self.cfg(include="everything"))

    def test_categorize_on_by_default(self):
        self.rows = [{"code": "1", "name": "TOOR DAL 1KG", "price": 5.0, "hsn": "00", "group": None},
                     {"code": "2", "name": "X", "price": 5.0, "hsn": "09021010", "group": None},
                     {"code": "3", "name": "X", "price": 5.0, "hsn": "00", "group": "PERSONAL CARE"},
                     {"code": "4", "name": "ZQ 123", "price": 5.0}]
        out = {r["code"]: r["group"] for r in sync.read_source({"source": self.SRC})}
        self.assertEqual(out, {"1": "Atta, Rice & Dal", "2": "Tea & Coffee",
                               "3": "Personal Care", "4": "Others"})

    def test_categorize_off_keeps_group(self):
        self.rows = [{"code": "1", "name": "TOOR DAL", "price": 5.0, "group": "GRP-KIRANA"}]
        self.assertEqual(sync.read_source(self.cfg())[0]["group"], "GRP-KIRANA")

    def test_filter_runs_before_dedupe_and_categorize(self):
        self.rows = [{"code": "1", "name": "OLD", "price": 5.0, "stock": 3.0},
                     {"code": "1", "name": "NEW", "price": 5.0, "stock": 0.0}]
        out = sync.read_source(self.cfg(include="in_stock"))
        self.assertEqual([r["name"] for r in out], ["OLD"])

    def test_unknown_source_type(self):
        with self.assertRaises(ValueError):
            sync.read_source({"source": {"type": "ftp"}})


class FakeApi:
    """Records calls; answers like the SAT MART API does."""

    instances: list["FakeApi"] = []

    def __init__(self, existing=(), fail_on=None):
        self.calls = []
        self.existing = set(existing)
        self.fail_on = fail_on
        FakeApi.instances.append(self)

    def start_run(self):
        self.calls.append(("start",))
        return "run-1"

    def send_items(self, run_id, items):
        if self.fail_on == "items":
            raise sync.ApiError("API POST /sync-runs/run-1/items -> 500: server.error")
        self.calls.append(("items", run_id, items))
        created = sum(1 for i in items if i["external_id"] not in self.existing)
        self.existing |= {i["external_id"] for i in items}
        return {"upserted": len(items), "created": created}

    def complete_run(self, run_id, discontinue_missing, message):
        self.calls.append(("complete", run_id, discontinue_missing, message))
        return {"status": "ok", "items_discontinued": 1 if discontinue_missing else 0}

    def fail_run(self, run_id, message):
        self.calls.append(("fail", run_id, message))
        return {"status": "error"}

    def sent(self):
        return [i for c in self.calls if c[0] == "items" for i in c[2]]

    def batches(self):
        return [c[2] for c in self.calls if c[0] == "items"]

    def completed(self):
        return next(c for c in self.calls if c[0] == "complete")


class SyncOnce(unittest.TestCase):
    def setUp(self):
        FakeApi.instances.clear()
        self._orig_api, self._orig_read = sync.api_from_config, sync.read_source
        self.rows = []
        sync.read_source = lambda cfg: list(self.rows)
        self.api_kwargs = {}
        sync.api_from_config = lambda cfg: FakeApi(**self.api_kwargs)

    def tearDown(self):
        sync.api_from_config, sync.read_source = self._orig_api, self._orig_read

    def run_sync(self, **cfg):
        sync.sync_once({"api_url": "u", "api_key": "k", **cfg})
        return FakeApi.instances[-1]

    def test_dry_run_never_connects(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        sync.sync_once({"api_url": "u", "api_key": "k"}, dry_run=True)
        self.assertEqual(FakeApi.instances, [])

    def test_dry_run_summary_and_csv(self):
        import io, contextlib, csv as _csv
        self.rows = [{"code": "1", "name": "TOOR DAL", "price": 5.0, "stock": 2.0,
                      "group": "Atta, Rice & Dal", "barcode": "890"},
                     {"code": "2", "name": "X", "price": 1.0, "stock": 0.0, "group": "Others"}]
        out_csv = Path(tempfile.mkdtemp()) / "preview.csv"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sync.sync_once({"api_url": "u", "api_key": "k",
                            "dry_run_csv": str(out_csv)}, dry_run=True)
        text = buf.getvalue()
        self.assertIn("With barcode: 1   In stock: 1", text)
        self.assertIn("Atta, Rice & Dal", text)
        with out_csv.open(encoding="utf-8-sig") as f:
            rows = list(_csv.DictReader(f))
        self.assertEqual([r["category"] for r in rows], ["Atta, Rice & Dal", "Others"])
        self.assertEqual(FakeApi.instances, [])

    def test_run_is_started_filled_and_completed_in_order(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        api = self.run_sync()
        self.assertEqual([c[0] for c in api.calls], ["start", "items", "complete"])
        self.assertEqual({c[1] for c in api.calls[1:]}, {"run-1"})

    def test_category_name_is_sent_for_the_api_to_apply_to_new_items(self):
        self.rows = [{"code": "1", "name": "New", "group": "Kirana", "price": 10.0},
                     {"code": "2", "name": "Loose", "group": None, "price": 20.0}]
        sent = self.run_sync().sent()
        self.assertEqual([i["category"] for i in sent], ["Kirana", None])

    def test_no_groups_no_category_field(self):
        self.rows = [{"code": "1", "name": "A", "price": 1.0}]
        self.assertNotIn("category", self.run_sync().sent()[0])

    def test_hsn_and_ecommerce_are_not_sent(self):
        self.rows = [{"code": "1", "name": "A", "price": 1.0, "hsn": "1006", "ecommerce": "1"}]
        item = self.run_sync().sent()[0]
        self.assertNotIn("hsn", item)
        self.assertNotIn("ecommerce", item)

    def test_dashboard_fields_never_sent(self):
        self.rows = [{"code": "1", "name": "A", "price": 1.0}]
        item = self.run_sync().sent()[0]
        self.assertEqual(set(item), {"external_id", "name", "price_paise"})

    def test_money_is_sent_in_paise(self):
        self.rows = [{"code": "1", "name": "A", "price": 27.5, "mrp": 28.0}]
        item = self.run_sync().sent()[0]
        self.assertEqual((item["price_paise"], item["mrp_paise"]), (2750, 2800))

    def test_fields_not_in_source_are_not_sent(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        item = self.run_sync().sent()[0]
        for f in ("stock", "barcode", "brand", "unit", "gst_rate", "mrp_paise"):
            self.assertNotIn(f, item)

    def test_a_field_only_some_rows_have_is_sent_for_every_row(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0, "brand": "Tata"},
                     {"code": "2", "name": "B", "price": 6.0}]
        sent = self.run_sync().sent()
        self.assertEqual([i["brand"] for i in sent], ["Tata", None])

    def test_gst_and_stock_are_sent_as_exact_decimals(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0, "gst": 18.0, "stock": 2.5}]
        item = self.run_sync().sent()[0]
        self.assertEqual((item["gst_rate"], item["stock"]), ("18.00", "2.500"))

    def test_large_catalogue_goes_in_batches(self):
        self.rows = [{"code": str(n), "name": "A", "price": 5.0} for n in range(sync.BATCH * 2 + 1)]
        api = self.run_sync()
        self.assertEqual([len(b) for b in api.batches()], [sync.BATCH, sync.BATCH, 1])

    def test_missing_items_discontinued_by_default(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        self.assertTrue(self.run_sync().completed()[2])

    def test_discontinue_can_be_turned_off(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        self.assertFalse(self.run_sync(discontinue_missing=False).completed()[2])

    def test_empty_source_sends_no_items_and_still_closes_the_run(self):
        self.rows = []
        api = self.run_sync()
        self.assertEqual([c[0] for c in api.calls], ["start", "complete"])

    def test_fixed_items_noted_in_run_message(self):
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        message = self.run_sync(_fixed_count=3).completed()[3]
        self.assertEqual(message, "1 new; 3 items had wrong MRP/stock in TOC")

    def test_nothing_new_nothing_fixed_no_message(self):
        self.api_kwargs = {"existing": ["1"]}
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        self.assertIsNone(self.run_sync().completed()[3])

    def test_failure_recorded_and_raised(self):
        self.api_kwargs = {"fail_on": "items"}
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        with self.assertRaises(sync.ApiError):
            self.run_sync()
        calls = FakeApi.instances[-1].calls
        self.assertEqual([c[0] for c in calls], ["start", "fail"])

    def test_failure_message_is_truncated(self):
        class Boom(FakeApi):
            def send_items(self, *a, **k):
                raise RuntimeError("x" * 2000)
        sync.api_from_config = lambda cfg: Boom()
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        with self.assertRaises(RuntimeError):
            self.run_sync()
        self.assertLessEqual(len(FakeApi.instances[-1].calls[-1][2]), 500)

    def test_original_error_is_raised_even_if_the_failure_cannot_be_recorded(self):
        class Down(FakeApi):
            def send_items(self, *a, **k):
                raise RuntimeError("first")
            def fail_run(self, *a, **k):
                raise RuntimeError("second")
        sync.api_from_config = lambda cfg: Down()
        self.rows = [{"code": "1", "name": "A", "price": 5.0}]
        with self.assertRaisesRegex(RuntimeError, "first"):
            self.run_sync()


class ToPaise(unittest.TestCase):
    def test_exact(self):
        for rupees, paise in [(0, 0), (1, 100), (27.5, 2750), (0.1, 10), (19.99, 1999),
                              (1.005, 101), (0.295, 30), (99999999.0, 9999999900), (None, 0)]:
            self.assertEqual(sync.to_paise(rupees), paise, rupees)


class ApiItems(unittest.TestCase):
    def test_values_over_the_api_limits_are_trimmed_not_sent(self):
        rows = [{"code": "1", "name": "N" * 400, "price": 1.0, "barcode": "9" * 80,
                 "brand": "B" * 300, "unit": "U" * 60, "group": "G" * 250, "gst": 250.0}]
        item = sync.api_items(rows)[0]
        self.assertEqual(len(item["name"]), 300)
        self.assertIsNone(item["barcode"])
        self.assertEqual((len(item["brand"]), len(item["unit"]), len(item["category"])), (200, 50, 200))
        self.assertEqual(item["gst_rate"], "0.00")

    def test_item_with_an_overlong_code_is_skipped(self):
        rows = [{"code": "C" * 101, "name": "A", "price": 1.0}, {"code": "2", "name": "B", "price": 1.0}]
        with self.assertLogs("sat-sync", level="WARNING"):
            items = sync.api_items(rows)
        self.assertEqual([i["external_id"] for i in items], ["2"])


class ApiConfig(unittest.TestCase):
    def test_missing_key(self):
        with self.assertRaises(SystemExit):
            sync.api_from_config({"api_url": "u"})


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class ApiClient(unittest.TestCase):
    """The HTTP client: retries, and what it puts in error messages."""

    def make(self, responses):
        api = sync.Api.__new__(sync.Api)

        class Requests:
            RequestException = ConnectionError

        class Session:
            sent = []

            def request(self, method, url, timeout, data):
                Session.sent.append((method, url, data))
                r = responses.pop(0)
                if isinstance(r, Exception):
                    raise r
                return r

        api._requests, api.base, api.s = Requests, "https://api.test/v1/agent", Session()
        api.RETRY_WAIT_SECONDS = 0
        return api, Session.sent

    def test_server_errors_and_lost_connections_are_retried(self):
        api, sent = self.make([FakeResponse(503, {}), ConnectionError("x"), FakeResponse(201, {"id": "r"})])
        self.assertEqual(api.start_run(), "r")
        self.assertEqual(len(sent), 3)

    def test_gives_up_after_three_tries(self):
        api, sent = self.make([FakeResponse(500, {"code": "server.error"})] * 3)
        with self.assertRaisesRegex(sync.ApiError, "500: server.error"):
            api.start_run()
        self.assertEqual(len(sent), 3)

    def test_a_refused_request_is_not_retried(self):
        api, sent = self.make([FakeResponse(401, {"code": "auth.invalid_agent_key", "title": "The agent key is not valid"})])
        with self.assertRaisesRegex(sync.ApiError, "auth.invalid_agent_key"):
            api.start_run()
        self.assertEqual(len(sent), 1)

    def test_validation_errors_name_the_field(self):
        body = {"code": "request.invalid", "errors": [{"field": "body.items.0.name", "message": "too long"}]}
        api, _ = self.make([FakeResponse(422, body)])
        with self.assertRaisesRegex(sync.ApiError, "body.items.0.name: too long"):
            api.send_items("r", [{"external_id": "1", "name": "A"}])

    def test_the_key_never_appears_in_an_error(self):
        api, _ = self.make([ConnectionError("failed for Bearer sm_agent_secret")] * 3)
        with self.assertRaises(sync.ApiError) as e:
            api.start_run()
        self.assertNotIn("sm_agent_secret", str(e.exception))



class ApiAddress(unittest.TestCase):
    def test_https_is_allowed(self):
        self.assertEqual(sync.check_api_url("https://api.example.in"), "https://api.example.in")

    def test_plain_http_only_on_this_computer(self):
        self.assertEqual(sync.check_api_url("http://localhost:8000"), "http://localhost:8000")
        self.assertEqual(sync.check_api_url("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
        for url in ("http://api.example.in", "http://192.168.1.5:8000", "ftp://x", "api.example.in"):
            with self.assertRaises(SystemExit):
                sync.check_api_url(url)

    def test_the_key_is_never_sent_over_plain_http(self):
        with self.assertRaises(SystemExit):
            sync.api_from_config({"api_url": "http://api.example.in", "api_key": "sm_agent_x"})


if __name__ == "__main__":
    unittest.main()
