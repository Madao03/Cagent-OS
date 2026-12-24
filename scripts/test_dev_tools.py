"""Regression tests for the co-development tooling, using the current checkout."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("dev", Path(__file__).with_name("dev.py"))
dev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev)


class DevelopmentTools(unittest.TestCase):
    def test_registry_and_contract(self):
        dev.check()
        dev.contract()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(dev, "ROOT", Path(tmp)),
            self.assertRaises(SystemExit),
        ):
            dev.contract()

    def test_shared_ownership(self):
        self.assertEqual(dev.owners(dev.path_for("r/g2_strategy.py")), ["strategy"])
        self.assertEqual(
            set(dev.owners(dev.path_for("ui/goal01/desk.js"))),
            {"portfolio", "web", "instruments"},
        )
        self.assertFalse(dev.owners("src/unassigned.py"))
        self.assertIn("identity", dev.owners("tests/test_g4d_members.py"))

    def test_no_direct_account_or_web_dependency_in_p2b(self):
        for stmt in [
            "from ..auth import User",
            "from . import dual_members",
            "import httpx as h",
            "def execute():\n    from cagent_os.research import portfolio",
            "from cagent_os.interfaces.http import app",
            "import requests",
        ]:
            self.assertTrue(list(dev.violations(stmt, "new_rule.py")), stmt)
        self.assertFalse(
            list(dev.violations("from .g1_market import bounds", "rule.py"))
        )

    def test_demo_and_daily_state_are_separate(self):
        before_after = dev.demo(3)
        self.assertEqual(before_after["sessions"], 40)
        old, new = before_after["old"], before_after["new"]
        self.assertEqual((old["wait_days"], new["wait_days"]), (10, 3))
        self.assertEqual((old["score"]["entries"], new["score"]["entries"]), (2, 1))
        self.assertEqual((old["score"]["trades"], new["score"]["trades"]), (4, 2))

        def nvda(leg):
            return next(
                s
                for s in leg["signals"]
                if s["instrument"] == "NASDAQ:NVDA" and s["state"] == "triggered"
            )

        self.assertEqual(nvda(old)["date"], nvda(new)["date"])
        self.assertNotEqual(nvda(old)["candidate_id"], nvda(new)["candidate_id"])

    def test_contract_break_is_visible(self):
        old = {
            "paths": {"/daily": {"get": {}}},
            "components": {"schemas": {"Position": {"required": ["symbol"]}}},
        }
        self.assertEqual(list(dev.compatibility(old, old)), [])
        self.assertEqual(len(list(dev.compatibility(old, {"paths": {}}))), 2)

    def test_profile_cannot_escape_development_area(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(dev, "ROOT", Path(folder)),
        ):
            cfg = Path(folder) / ".cagent-dev.toml"
            for name in ("../goal04d", "/tmp/workspace", "a/b"):
                cfg.write_text(f'profile = "{name}"\nopen_browser = false\n')
                with self.assertRaises(SystemExit):
                    dev.persistent_settings()
            cfg.write_text('profile = "trial"\nopen_browser = false\n')
            self.assertEqual(
                dev.persistent_settings(), (Path(folder) / "temp/dev-trial", False)
            )

    def test_serve_is_disposable(self):
        with (
            patch.object(dev, "run") as execute,
            patch.object(dev.sys, "argv", ["dev.py", "serve", "--no-browser"]),
        ):
            dev.main()
        args = execute.call_args.args
        self.assertEqual(args[1], "--root")
        self.assertNotEqual(Path(args[2]), dev.ROOT / "temp/goal04d")
        self.assertFalse(Path(args[2]).parent.exists())


if __name__ == "__main__":
    unittest.main()
