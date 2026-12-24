"""Offline contract tests for public, exchange-wide symbol imports."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "update_watch_directory", Path(__file__).with_name("update_watch_directory.py")
)
u = importlib.util.module_from_spec(spec)
spec.loader.exec_module(u)
NEW = "ZQTEST946"
FIRST = "2026-12-20T05:00:00+00:00"
SECOND = "2026-12-21T05:00:00+00:00"


def okx(base, family, unit="USDT"):
    pair = base + "-" + unit
    common = {
        "instType": family,
        "state": "live",
        "instCategory": "1",
        "ruleType": "normal",
    }
    if family == "SPOT":
        return dict(common, instId=pair, baseCcy=base, quoteCcy=unit)
    return dict(
        common, instId=pair + "-SWAP", uly=pair, ctType="linear", settleCcy=unit
    )


def future(base):
    return {
        "baseAsset": base,
        "quoteAsset": "USDC",
        "marginAsset": "USDC",
        "pair": base + "USDC",
        "symbol": base + "USDC",
        "contractType": "PERPETUAL",
        "status": "TRADING",
        "underlyingType": "COIN",
    }


def coin(base):
    return {
        "id": base + "-USD",
        "base_currency": base,
        "quote_currency": "USD",
        "trading_disabled": False,
        "cancel_only": False,
        "status": "online",
    }


def equity(venue, base):
    return {
        "ticker": base,
        "figi": "ID" + base,
        "name": "Sample  Issuer",
        "exchCode": venue,
        "marketSector": "Equity",
        "securityType": "Common Stock",
    }


def raw(source, size=240, base=NEW):
    entries = [base] + [f"TEST{i}" for i in range(size - 1)]
    if source in ("okxspot", "okxswap"):
        family = "SPOT" if source == "okxspot" else "SWAP"
        data = {"code": "0", "data": [okx(x, family) for x in entries]}
    elif source == "binperp":
        data = {"symbols": [future(x) for x in entries]}
    elif source == "currency":
        data = [coin(x) for x in entries]
    else:
        data = {"total": size, "data": [equity(source, x) for x in entries]}
    return json.dumps(data).encode()


class WatchProducts(unittest.TestCase):
    def test_new_ticker_requires_no_code_changes(self):
        for source, instrument, ticker, kind in [
            ("okxspot", f"OKX:{NEW}-USDT", f"OKX:{NEW}USDT", "SPOT"),
            ("okxswap", f"OKX:{NEW}-USDT-SWAP", f"OKX:{NEW}USDT.P", "SWAP"),
            ("binperp", f"BINANCE:{NEW}USDC.P", f"BINANCE:{NEW}USDC.P", "SWAP"),
            ("currency", f"COINBASE:{NEW}USD", f"COINBASE:{NEW}USD", "SPOT"),
            ("CT", f"TSX:{NEW}", f"TSX:{NEW}", "STOCK"),
            ("IM", f"MIL:{NEW}", f"MIL:{NEW}", "STOCK"),
            ("PW", f"GPW:{NEW}", f"GPW:{NEW}", "STOCK"),
        ]:
            with self.subTest(source=source):
                data = u.products(source, raw(source), FIRST)
                self.assertEqual(len(data["rows"]), 240)
                self.assertEqual(
                    [(r[0], r[4], r[3]) for r in data["rows"] if r[1] == NEW],
                    [(instrument, ticker, kind)],
                )

    def test_okx_crypto_spot_and_swaps_keep_quote_and_multiplier(self):
        for family in ("SPOT", "SWAP"):
            with self.subTest(family=family):
                a = okx("1000Q", family, "USDC")
                b = okx(NEW, family)
                rows = [
                    a,
                    a,
                    dict(b, state="suspend"),
                    dict(b, instCategory="3"),
                    dict(b, instCategory="4"),
                    dict(b, ruleType="pre_market"),
                    okx(NEW, family, "EUR"),
                    okx("OTHER", "SWAP" if family == "SPOT" else "SPOT"),
                ]
                if family == "SPOT":
                    rows.extend(
                        [dict(b, quoteCcy="USDC"), dict(b, baseCcy="UNRELATED")]
                    )
                else:
                    rows.extend(
                        [
                            dict(b, uly="MIX-USDT"),
                            dict(b, settleCcy="USD"),
                            dict(b, ctType="inverse"),
                        ]
                    )
                actual = u.okx_products({"code": "0", "data": rows}, family)
                self.assertEqual(
                    [r[4] for r in actual],
                    ["OKX:1000QUSDC" + (".P" if family == "SWAP" else "")],
                )

    def test_binance_equity_index_and_expired_products_excluded(self):
        b = future("OTHER")
        result = u._other_pairs(
            "binperp",
            {
                "symbols": [
                    future(NEW),
                    dict(b, underlyingType="INDEX"),
                    dict(b, contractType="TRADIFI_PERPETUAL"),
                    dict(b, underlyingType="EQUITY"),
                    dict(b, status="SETTLING"),
                    dict(b, marginAsset="USDT"),
                    dict(b, symbol="MIXUSDC"),
                ]
            },
        )
        self.assertEqual([r[1] for r in result], [NEW])

    def test_coinbase_paused_and_unrelated_pairs_excluded(self):
        b = coin("OTHER")
        result = u._other_pairs(
            "currency",
            [
                coin(NEW),
                coin(NEW),
                dict(b, status="offline"),
                dict(b, trading_disabled=True),
                dict(b, cancel_only=True),
                dict(b, id="MIX-USD"),
                dict(b, quote_currency="EUR"),
            ],
        )
        self.assertEqual([r[1] for r in result], [NEW])

    def test_equity_pages_merge_and_ambiguous_listing_is_dropped(self):
        a = equity("IM", NEW)
        b = equity("IM", "OTHER")
        post = Mock(
            side_effect=[
                {"total": 5, "data": [a, b], "next": "continue"},
                {
                    "total": 5,
                    "data": [
                        dict(b, figi="SECOND"),
                        equity("CT", "ALSO"),
                        dict(b, ticker="A/B"),
                    ],
                },
            ]
        )
        data = json.loads(u._fetch_equities("IM", post))
        self.assertNotIn("start", post.call_args_list[0].args[0])
        self.assertEqual(post.call_args.args[0]["start"], "continue")
        self.assertEqual(post.call_args.args[0]["currency"], "EUR")
        self.assertEqual(
            u._equities("IM", data),
            [[f"MIL:{NEW}", NEW, "EUR", "STOCK", f"MIL:{NEW}", "Sample Issuer"]],
        )

    def test_invalid_page_chain_must_stop(self):
        first = {"total": 3, "data": [equity("PW", NEW)], "next": "seen"}
        for last in [
            first,
            dict(first, total=4),
            dict(first, next=None),
            dict(first, data=[]),
        ]:
            with self.subTest(last=last), self.assertRaises(ValueError):
                u._fetch_equities("PW", Mock(side_effect=[first, last]))

    def test_rejected_sources_cannot_replace_previous_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.json"
            self.assertEqual(
                u.update_products(path, lambda source, url: (raw(source), FIRST)), []
            )
            old = path.read_bytes()
            # All groups remain over the absolute minimum. Shrinkage alone must block each one.
            issues = u.update_products(
                path, lambda source, url: (raw(source, 210), SECOND)
            )
            self.assertEqual({name for name, _ in issues}, set(u.product_urls()))
            self.assertEqual(old, path.read_bytes())
            issues = u.update_products(
                path,
                lambda source, url: (raw(source, base="OTHER"), "2026-01-01T00:00:00Z"),
            )
            self.assertEqual({name for name, _ in issues}, set(u.product_urls()))
            self.assertEqual(old, path.read_bytes())

    def test_one_failed_provider_preserves_its_rows_and_does_not_block_other_updates(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.json"
            self.assertEqual(
                u.update_products(path, lambda source, url: (raw(source), FIRST)), []
            )
            before = json.loads(path.read_bytes())["sources"]

            def fail_one(source, url):
                if source == "okxswap":
                    raise TimeoutError
                return raw(source, base="NEXT"), SECOND

            self.assertEqual(
                [name for name, _ in u.update_products(path, fail_one)], ["okxswap"]
            )
            after = json.loads(path.read_bytes())["sources"]
            self.assertEqual(before["okxswap"], after["okxswap"])
            self.assertIn("NEXT", [r[1] for r in after["binperp"]["rows"]])

    def test_invalid_provider_shapes_fail_closed(self):
        for bad in [
            None,
            {"total": 1, "data": [None]},
            {"total": 1, "data": [dict(equity("CT", NEW), name=None)]},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                u.products("CT", json.dumps(bad).encode(), FIRST)
        with self.assertRaises(ValueError):
            u._fetch_equities("IM", lambda query: None)

    def test_atomic_replace_failure_leaves_original_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.json"
            u.update_products(path, lambda source, url: (raw(source), FIRST))
            original = path.read_bytes()
            with (
                patch.object(u.os, "replace", side_effect=OSError),
                self.assertRaises(OSError),
            ):
                u.update_products(
                    path, lambda source, url: (raw(source, base="OTHER"), SECOND)
                )
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
