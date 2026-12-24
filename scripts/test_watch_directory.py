"""SEC ticker import checks. Uses synthetic rows and disposable directories only.

Run with: python3 -IB scripts/test_watch_directory.py
"""

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "update_watch_directory", Path(__file__).with_name("update_watch_directory.py")
)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

FIELDS = ["cik", "name", "ticker", "exchange"]
AT = "2026-12-24T05:00:00+00:00"
LATER = "2026-12-24T06:00:00+00:00"


def packet(*records):
    return {"fields": FIELDS, "data": list(records)}


def raw(nasdaq=1000, nyse=1000, *, version=1):
    rows = [
        [i + 1, f"Issuer {version} {i}", f"N{i:05d}", "Nasdaq"] for i in range(nasdaq)
    ]
    rows.extend([i + 100001, f"Other {i}", f"Y{i:05d}", "NYSE"] for i in range(nyse))
    return json.dumps({"fields": FIELDS, "data": rows}).encode()


def snapshot(nasdaq=1000, nyse=1000, *, at=AT, version=1):
    return updater.snapshot(raw(nasdaq, nyse, version=version), at)


class SecIndex(unittest.TestCase):
    def test_field_order_and_normalization(self):
        value = {
            "fields": ["name", "exchange", "extra", "cik", "ticker"],
            "data": [[" Capital\t Research  ", "Nasdaq", None, 21, "Q4"]],
        }
        self.assertEqual(
            updater.normalize_index(value), [["NASDAQ:Q4", "Capital Research", 21]]
        )

    def test_same_issuer_repeated_multiclass_and_cross_market(self):
        a = [25, "One", "ONE-A", "Nasdaq"]
        b = [25, "One", "ONE-B", "NASDAQ"]
        c = [26, "Other", "ONE-A", "nyse"]
        duplicate = [25, "  One ", "ONE-A", "NASDAQ"]
        expect = [
            ["NASDAQ:ONE-A", "One", 25],
            ["NASDAQ:ONE-B", "One", 25],
            ["NYSE:ONE-A", "Other", 26],
        ]
        for records in ((a, a, b, c, duplicate), (c, b, duplicate, a)):
            with self.subTest(records=records):
                self.assertEqual(updater.normalize_index(packet(*records)), expect)

    def test_conflicting_same_listing_rejected(self):
        initial = [23, "ABC", "ABC", "Nasdaq"]
        for cik, name in ((24, "ABC"), (23, "Different issuer")):
            with self.subTest(cik=cik, name=name), self.assertRaises(ValueError):
                updater.normalize_index(packet(initial, [cik, name, "ABC", "NASDAQ"]))

    def test_unsupported_or_unlisted_cannot_override(self):
        value = packet(
            [1, "One", "ONE", "NYSE"],
            [2, "Two", "ONE", None],
            [3, "Three", "ONE", "OTC"],
        )
        self.assertEqual(updater.normalize_index(value), [["NYSE:ONE", "One", 1]])
        with self.assertRaises(ValueError):
            updater.normalize_index(packet([2, "Two", "TWO", None]))

    def test_malformed_schema_or_rows_rejected(self):
        for value in (
            None,
            [],
            {},
            {"fields": FIELDS},
            {"fields": FIELDS, "data": {}},
            {"fields": FIELDS[:-1], "data": [[1, "X", "X"]]},
            {"fields": FIELDS + ["name"], "data": [[1, "X", "X", "NYSE", "Y"]]},
            {"fields": FIELDS + [0], "data": [[1, "X", "X", "NYSE", 2]]},
            packet({}),
            packet(),
            packet([1, "X", "X"]),
            packet([1, "X", "X", "NYSE", 0]),
            packet([1, "Valid", "TEST", "NYSE"], [2, "Bad", "BAD", 22]),
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                updater.normalize_index(value)

    def test_invalid_values_fail_the_whole_document(self):
        good = [1, "Good", "GOOD", "NYSE"]
        for index, invalid in (
            (0, (True, False, 0, -1, 1.2, None, "1", 10**10, 2**53)),
            (1, (None, 123, " \n ", "a" * 201, "x" * 199 + "\U0001f600")),
            (2, (None, [], 34, "", "a", "A?", "A/B", "A:B", "A\n", "A" * 13, "1ABC")),
        ):
            for value in invalid:
                row = [2, "Issuer", "ANOTHER", "Nasdaq"]
                row[index] = value
                with (
                    self.subTest(index=index, value=value),
                    self.assertRaises(ValueError),
                ):
                    updater.normalize_index(packet(good, row))

    def test_valid_boundary_values(self):
        row = [9999999999, "A" * 200, "A" * 12, "NYSE"]
        self.assertEqual(
            updater.normalize_index(packet(row)),
            [["NYSE:" + row[2], row[1], row[0]]],
        )

    def test_missing_or_truncated_payloads(self):
        for value in (b"", b'{"fields":[', raw(999, 1200), raw(1200, 999)):
            with self.subTest(length=len(value)), self.assertRaises(ValueError):
                updater.snapshot(value, AT)

    def test_minimum_counts_apply_after_deduplication(self):
        item = json.loads(raw(999, 1000))
        item["data"].extend(item["data"][:3])
        with self.assertRaises(ValueError):
            updater.snapshot(json.dumps(item).encode(), AT)

    def test_cannot_publish_more_rows_than_browser_reads(self):
        with self.assertRaises(ValueError):
            updater.snapshot(raw(25000, 25001), AT)

    def test_snapshot_binds_source_time_content_and_raw_hash(self):
        body = raw()
        item = updater.snapshot(body, AT)
        self.assertEqual(item["schema"], 1)
        self.assertEqual(item["source"], "SEC company_tickers_exchange.json")
        self.assertEqual(item["retrieved"], AT)
        self.assertEqual(item["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(len(item["rows"]), 2000)
        self.assertEqual(item["rows"], sorted(item["rows"]))
        changed = updater.snapshot(body + b" ", AT)
        self.assertEqual(changed["rows"], item["rows"])
        self.assertNotEqual(changed["sha256"], item["sha256"])


class Publication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.dest = self.directory / "issuer-index.json"

    def seed(self, data):
        self.dest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.original = self.dest.read_bytes()

    def unchanged(self):
        self.assertEqual(self.dest.read_bytes(), self.original)
        self.assertEqual(list(self.directory.iterdir()), [self.dest])

    def refusal(self, candidate):
        with self.assertRaises(ValueError):
            updater.publish(candidate, self.dest)
        self.unchanged()

    def test_initial_create_and_identical_refresh_no_rewrite(self):
        item = snapshot()
        self.assertTrue(updater.publish(item, self.dest))
        self.assertEqual(json.loads(self.dest.read_bytes()), item)
        self.original = self.dest.read_bytes()
        with patch("os.replace", side_effect=AssertionError("unchanged index")):
            self.assertFalse(updater.publish(dict(item, retrieved=LATER), self.dest))
        self.unchanged()

    def test_no_cross_source_or_schema_replacement(self):
        item = snapshot()
        changed = snapshot(at=LATER, version=2)
        for field, value in (("source", "unverified directory"), ("schema", 77)):
            with self.subTest(field=field, side="candidate"):
                self.seed(item)
                self.refusal(dict(changed, **{field: value}))
            with self.subTest(field=field, side="prior"):
                self.seed(dict(item, **{field: value}))
                self.refusal(changed)

    def test_relisting_same_issuer_changes_the_key_only_in_new_directory(self):
        # A stock may move between markets. The old artifact holds its old key.
        original = json.loads(raw(1001, 1000))
        old = updater.snapshot(json.dumps(original).encode(), AT)
        self.seed(old)
        original["data"][0][-1] = "NYSE"
        new = updater.snapshot(json.dumps(original).encode(), LATER)
        self.assertTrue(updater.publish(new, self.dest))
        previous = {x[0]: x[2] for x in old["rows"]}
        current = {x[0]: x[2] for x in json.loads(self.dest.read_bytes())["rows"]}
        self.assertEqual(previous["NASDAQ:N00000"], current["NYSE:N00000"])
        self.assertNotIn("NASDAQ:N00000", current)
        self.assertNotIn("NYSE:N00000", previous)

    def test_stale_revision_does_not_replace_current(self):
        self.seed(snapshot(at=LATER))
        self.refusal(snapshot(at=AT, version=2))

    def test_invalid_or_older_time_cannot_win_by_text_order(self):
        item = snapshot()
        changed = snapshot(at=LATER, version=2)
        for stamp in (
            "2026-12-24T12:00:00+08:00",  # UTC 04:00, earlier than our UTC 05:00.
            "2026-12-24T07:00:00",
            "2026-12-99T07:00:00Z",
        ):
            with self.subTest(stamp=stamp):
                self.seed(item)
                self.refusal(dict(changed, retrieved=stamp))

    def test_shrink_limit_and_per_venue_failure(self):
        self.seed(snapshot(1200, 1200))
        self.refusal(snapshot(1079, 1079, at=LATER))
        # Total loss is under 10%, but an entire slice of one venue was lost.
        for counts in ((1000, 1200), (1200, 1000)):
            with self.subTest(counts=counts):
                self.seed(snapshot(1200, 1200))
                self.refusal(snapshot(*counts, at=LATER))
        self.seed(snapshot(1200, 1200))
        self.assertTrue(updater.publish(snapshot(1080, 1080, at=LATER), self.dest))
        self.assertEqual(len(json.loads(self.dest.read_bytes())["rows"]), 2160)

    def test_damaged_prior_document_never_replaced(self):
        self.original = b'{"rows": ['
        self.dest.write_bytes(self.original)
        self.refusal(snapshot())

    def test_replacement_is_atomic_and_staged_in_destination_directory(self):
        self.seed(snapshot())
        after = snapshot(at=LATER, version=2)
        real_replace = os.replace

        def replace(path, destination):
            self.assertEqual(Path(destination), self.dest)
            self.assertEqual(Path(path).parent, self.directory)
            self.assertEqual(self.dest.read_bytes(), self.original)
            self.assertEqual(json.loads(Path(path).read_bytes()), after)
            real_replace(path, destination)

        with patch("os.replace", side_effect=replace) as call:
            self.assertTrue(updater.publish(after, self.dest))
        call.assert_called_once()
        self.assertEqual(json.loads(self.dest.read_bytes()), after)
        self.assertEqual(list(self.directory.iterdir()), [self.dest])

    def test_unsuccessful_write_does_not_leave_partial_file(self):
        for name in ("replace", "fsync"):
            with self.subTest(failure=name):
                self.seed(snapshot())
                with (
                    patch("os." + name, side_effect=OSError("failed")),
                    self.assertRaises(OSError),
                ):
                    updater.publish(snapshot(at=LATER, version=2), self.dest)
                self.unchanged()


if __name__ == "__main__":
    unittest.main()
