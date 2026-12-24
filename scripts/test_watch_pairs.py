"""Offline verification of the public Binance spot-directory builder.

Run with: .venv/bin/python -IB scripts/test_watch_pairs.py
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "update_watch_directory", Path(__file__).with_name("update_watch_directory.py")
)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)
AT = "2026-12-24T05:00:00+00:00"
LATER = "2026-12-24T06:00:00+00:00"
PUBLIC = "https://data-api.binance.vision/api/v3/exchangeInfo"


def entry(base="ENA", quote="USDT", **fields):
    return {
        "symbol": base + quote,
        "baseAsset": base,
        "quoteAsset": quote,
        "status": "TRADING",
        "isSpotTradingAllowed": True,
        **fields,
    }


def raw(usdt=100, usdc=100):
    symbols = [
        entry(f"T{i}", quote)
        for quote, n in (("USDT", usdt), ("USDC", usdc))
        for i in reversed(range(n))
    ]
    return json.dumps({"symbols": symbols}).encode()


class SpotDirectory(unittest.TestCase):
    def test_pair_identity_order_deduplication_and_numeric_base(self):
        entries = [entry(), entry("ENA", "USDC"), entry(), entry("1000ABC")]
        self.assertEqual(
            updater.normalize_pairs({"symbols": entries}),
            [
                ["BINANCE:1000ABCUSDT", "1000ABC", "USDT"],
                ["BINANCE:ENAUSDC", "ENA", "USDC"],
                ["BINANCE:ENAUSDT", "ENA", "USDT"],
            ],
        )

    def test_disabled_contracts_invalid_shapes_and_non_ascii_are_ignored(self):
        invalid = [
            None,
            [],
            {},
            entry(status="BREAK"),
            entry(status="END_OF_DAY"),
            entry(isSpotTradingAllowed=False),
            entry(isSpotTradingAllowed=1),
            entry(isSpotTradingAllowed="true"),
            entry(symbol="OTHERUSDT"),
            entry(symbol="ENAUSDT.P"),
            entry("BTC", "EUR"),
            entry("ENA-"),
            entry("中文"),
            entry("Ａ"),
            entry("ena"),
            entry(""),
            entry("X" * 33),
            entry(".BTC"),
            entry("USDT"),
            entry("ABC\n"),
            entry(baseAsset=123),
            entry(quoteAsset=[]),
            entry(symbol=None),
        ]
        self.assertEqual(
            updater.normalize_pairs({"symbols": [*invalid, entry()]}),
            [["BINANCE:ENAUSDT", "ENA", "USDT"]],
        )
        with self.assertRaises(ValueError):
            updater.normalize_pairs({"symbols": invalid})

    def test_empty_or_truncated_files_cannot_seed_snapshot(self):
        for value in (
            b"",
            b'{"symbols":[',
            b"null",
            b'{"symbols":{}}',
            raw(99, 120),
            raw(100, 0),
        ):
            with self.subTest(length=len(value)), self.assertRaises(ValueError):
                updater.pair_snapshot(value, AT)

    def test_snapshot_metadata_and_minimum_apply_after_deduplication(self):
        body = raw()
        index = updater.pair_snapshot(body, "2026-12-24T13:00:00+08:00")
        self.assertEqual(index["source"], "Binance exchangeInfo")
        self.assertEqual(index["schema"], 1)
        self.assertEqual(index["retrieved"], AT)
        self.assertEqual(index["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(index["rows"], sorted(index["rows"]))
        short = json.loads(raw(99, 100))
        short["symbols"].extend(short["symbols"][:50])
        with self.assertRaises(ValueError):
            updater.pair_snapshot(json.dumps(short).encode(), AT)

    def test_large_loss_within_a_quote_currency_preserves_prior_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pair-index.json"
            self.assertTrue(
                updater.publish(updater.pair_snapshot(raw(120, 120), AT), path)
            )
            old = path.read_bytes()
            with self.assertRaises(ValueError):
                updater.publish(updater.pair_snapshot(raw(107, 120), LATER), path)
            self.assertEqual(path.read_bytes(), old)
            self.assertTrue(
                updater.publish(updater.pair_snapshot(raw(108, 120), LATER), path)
            )

    def test_binance_only_fetches_public_endpoint_without_cookies_or_redirects(self):
        class Response:
            status_code = 200

            def iter_bytes(self, chunk_size):
                self.chunk_size = chunk_size
                yield raw()

        @contextlib.contextmanager
        def local_source(*args, **kwargs):
            yield Response()

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(updater, "_OUTPUT", Path(tmp)),
            patch("httpx.stream", side_effect=local_source) as request,
            patch("sys.argv", ["update_watch_directory.py", "--fetch-binance"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            updater.main()
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args, ("GET", PUBLIC))
            options = request.call_args.kwargs
            self.assertFalse(options["follow_redirects"])
            self.assertFalse(options["trust_env"])
            self.assertEqual(options["headers"], {"Accept-Encoding": "identity"})
            self.assertNotIn("cookies", options)
            self.assertNotIn("auth", options)
            dest = Path(tmp) / "pair-index.json"
            self.assertEqual(list(Path(tmp).iterdir()), [dest])
            self.assertEqual(len(json.loads(dest.read_bytes())["rows"]), 200)

    def test_redirect_or_unavailable_response_stops_before_reading(self):
        with patch("httpx.stream") as request:
            reply = request.return_value.__enter__.return_value
            for status in (302, 403, 429, 500):
                reply.status_code = status
                with self.assertRaises(ValueError):
                    updater._fetch_binance()
                reply.iter_bytes.assert_not_called()

    def test_must_choose_one_source_no_automatic_network(self):
        for argv in (
            [],
            ["--fetch-sec", "--fetch-binance"],
            ["--url", "https://example.invalid"],
        ):
            with (
                patch("sys.argv", ["update_watch_directory.py", *argv]),
                patch("httpx.stream", side_effect=AssertionError("no provider")),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as caught,
            ):
                updater.main()
            self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
