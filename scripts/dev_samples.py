"""Create missing development fixtures only. Never read a member database or a feed."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path("src/cagent_os/interfaces/http/static/workbench")
AS_OF = "2026-12-17T00:00:00+00:00"


def samples():
    # Offline UI examples with deliberately synthetic issuer identifiers. No prices.
    issuers = [
        ["NASDAQ:PLTR", "Palantir · 演练", 1],
        ["NASDAQ:NVDX", "NVDX · 演练", 2],
        ["NYSE:BTC", "BTC · ETF 演练", 3],
        ["NYSE:ETH", "ETH · ETF 演练", 4],
        ["NASDAQ:CASH", "Pathward · 演练", 5],
    ]
    pairs = []
    groups = {}

    def add(source, *row):
        group = groups.setdefault(
            source, {"source": source, "retrieved": AS_OF, "rows": [], "demo": True}
        )
        group["rows"].append(row)

    for base in ("BTC", "ETH", "SOL", "ENA"):
        for unit in ("USDT", "USDC"):
            pairs.append(["BINANCE:" + base + unit, base, unit])
            add(
                "okxspot", f"OKX:{base}-{unit}", base, unit, "SPOT", f"OKX:{base}{unit}"
            )
            future = f"BINANCE:{base}{unit}.P"
            add("binperp", future, base, unit, "SWAP", future)
        add(
            "okxswap",
            f"OKX:{base}-USDT-SWAP",
            base,
            "USDT",
            "SWAP",
            f"OKX:{base}USDT.P",
        )
        add(
            "currency",
            f"COINBASE:{base}USD",
            base,
            "USD",
            "SPOT",
            f"COINBASE:{base}USD",
        )
    for region, venue, unit in (
        ("PW", "GPW", "PLN"),
        ("IM", "MIL", "EUR"),
        ("CT", "TSX", "CAD"),
    ):
        for code in ("ENA", "PLTR", "NVDA") if region == "PW" else ("ENA",):
            symbol = f"{venue}:{code}"
            add(region, symbol, code, unit, "STOCK", symbol, f"{code} · {venue} 演练")
    return {
        "issuer-index.json": {
            "schema": 1,
            "source": "demo",
            "demo": True,
            "retrieved": AS_OF,
            "rows": issuers,
        },
        "pair-index.json": {
            "schema": 1,
            "source": "demo",
            "demo": True,
            "retrieved": AS_OF,
            "rows": pairs,
        },
        "product-index.json": {"schema": 1, "demo": True, "sources": groups},
    }


def initialize(root=ROOT):
    output = root / STATIC
    created = []
    config = root / ".cagent-dev.toml"
    if not config.exists():
        with config.open("xb") as stream:
            stream.write((root / "dev/config.example.toml").read_bytes())
        created.append(config.name)
    for name, data in samples().items():
        path = output / name
        if not path.exists():
            with path.open("x", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, sort_keys=True)
            created.append(name)
    print(
        "已初始化 " + ", ".join(created) if created else "沿用已有配置与目录，未覆盖。"
    )


if __name__ == "__main__":
    initialize()
