"""Score the Lane 2 extractor against manually transcribed SEC statement cells."""
import argparse
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "edgar"
MODULE = Path("src/cagent_os/data_layer/lane2/extractor.py")
BASE = "d79b53ba587ecc306f45681ac4ba6c5f473a93bc"

# Table numbers below count every HTML table, starting at zero. Values in the
# two statement rows are thousands of RMB; parentheses denote losses.
# Each tuple names an original SEC column, independently of extractor output.
CASES = [
    ("fy2025q4", "quarter", "2025-10-01", "2025-12-31", 33, 22_253_759, -44_258),
    ("fy2025q4", "fiscal_year", "2025-01-01", "2025-12-31", 37, 76_719_742, -2_771_402),
    ("2025q3", "quarter", "2025-07-01", "2025-09-30", 27, 20_380_950, -751_048),
    ("2025q1", "quarter", "2025-01-01", "2025-03-31", 26, 15_810_628, -1_041_447),
    ("2025q2", "half_year", "2025-01-01", "2025-06-30", 34, 34_085_033, -1_976_096),
    # The interim statement only reports H1. Q2 alone cannot be read from it.
    ("2025q2", "quarter", "2025-04-01", "2025-06-30", 34, None, None),
]


def load_extractor(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.EarningsReleaseExtractor


def score(path, name):
    extractor = load_extractor(path, name)
    cache = {}
    samples = []
    for filing, kind, start, end, table, revenue, profit in CASES:
        fixture = FIXTURES / f"xpev_6k_{filing}_earnings.html"
        if filing not in cache:
            raw = fixture.read_bytes()
            meta = json.loads(fixture.with_suffix(".meta.json").read_bytes())
            cache[filing] = (extractor().extract(raw, meta), meta["url"], hashlib.sha256(raw).hexdigest())
        data, url, digest = cache[filing]
        row = data.get_record(kind, start, end)
        expected = {"exact_period_present": revenue is not None}
        actual = {"exact_period_present": row is not None}
        if revenue is not None:
            expected.update(currency="CNY", revenue=revenue * 1000, operating_income=profit * 1000)
            actual.update({k: (row or {}).get(k) for k in ("currency", "revenue", "operating_income")})
        checks = {k: {"expected": v, "actual": actual[k], "pass": v == actual[k]} for k, v in expected.items()}
        samples.append(dict(fixture=fixture.name, source=url, input_sha256=digest, table_index=table,
                            period=[kind, start, end], checks=checks, passed=all(c["pass"] for c in checks.values())))
    checks = [c for s in samples for c in s["checks"].values()]
    return dict(extractor_sha256=hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                passed_checks=sum(c["pass"] for c in checks), total_checks=len(checks),
                passed_cases=sum(s["passed"] for s in samples), total_cases=len(samples), samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write JSON to this file (default: stdout).")
    parser.add_argument("--compare-base", action="store_true", help="Also score the pinned Git baseline; requires repository history.")
    args = parser.parse_args()
    result = dict(scope="One issuer, four source HTML files. Exact period, native currency and signed base-unit values. "
                        "Gold rows: Total revenues and Loss from operations; no LLM, latency or investment-quality score.")
    if args.compare_base:
        original = subprocess.check_output(["git", "show", f"{BASE}:{MODULE.as_posix()}"], cwd=ROOT)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "extractor.py"
            path.write_bytes(original)
            result.update(baseline_revision=BASE, baseline=score(path, "lane2_baseline"))
    result["current"] = score(ROOT / MODULE, "lane2_current")
    report = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    else:
        print(report)


if __name__ == "__main__":
    main()
