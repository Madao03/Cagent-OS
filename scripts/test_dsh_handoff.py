"""Offline tests of the supervisor. No model calls, live keys or private accounts."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "dsh_handoff", Path(__file__).with_name("dsh_handoff.py")
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
SID = "session-candidate-01"
REPLY = "<<<JS>>>\nconst f=1;\n<<<CSS>>>\n.a{}\n<<<REPORT>>>\n# Ready to verify"


def stream(answer=REPLY):
    events = [
        {"type": "session", "sessionId": SID},
        {"type": "status"},
        {
            "type": "final",
            "sessionId": SID,
            "reason": {"kind": "completed"},
            "text": answer,
        },
    ]
    return "\n".join(json.dumps(x) for x in events)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        root = Path(base.name).resolve()
        self.ticket = root / "handoff" / "goal-x" / "T01"
        self.ticket.mkdir(parents=True)
        (self.ticket / "TASK.md").write_text("Limits")
        (self.ticket / "CONTEXT.md").write_text("Local snippet")
        (self.ticket / "REVIEW.md").write_text("hidden independent checks")
        self.revision = self.ticket / "RETURN-1.md"
        self.revision.write_text("Fix input")
        self.shared = root / "handoff/shared"
        self.shared.mkdir()
        (self.shared / "DEVELOPMENT.md").write_text("Shared overview")
        (self.shared / "ROADMAP.md").write_text("Phase priorities")
        (self.ticket.parent / "GOAL.md").write_text("This goal")
        self.store = root / "fake-login.yml"
        self.store.touch(mode=0o600)
        ctx = patch.multiple(runner, BASE=root, DOCS=root / "handoff", STORE=self.store)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.job = runner.prepare(self.ticket, mode="code")
        self.output = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "DEEPSEEK_API_KEY": "sk-" + "x" * 24,
                    "OTHER_PRIVATE": "excluded",
                },
                clear=True,
            )
        )
        self.proc = stack.enter_context(
            patch.object(subprocess, "run", side_effect=AssertionError("no network"))
        )

    def answer(self, raw=None):
        self.proc.side_effect = None
        self.proc.return_value = subprocess.CompletedProcess(
            [], 0, stream() if raw is None else raw, "diagnostic"
        )

    def test_prepare_preview(self):
        text = (self.job / "packet.md").read_text()
        order = [
            "Shared overview",
            "Phase priorities",
            "This goal",
            "Limits",
            "Local snippet",
        ]
        self.assertEqual(
            [text.index(s) for s in order], sorted(text.index(s) for s in order)
        )
        self.assertNotIn("hidden independent checks", text)
        self.assertNotIn("Fix input", text)
        info = runner.validate_job(self.job)
        self.assertEqual(len(info["sources"]), 5)
        self.assertEqual(info["provider"], "deepseek-account")
        runner.send(self.job)
        self.proc.assert_not_called()
        self.assertFalse((self.job / "session").exists())

    def test_isolated_invocation_and_rework(self):
        self.answer()
        runner.send(self.job)
        runner.send(self.job, live=True)
        args = self.proc.call_args.args[0]
        kw = self.proc.call_args.kwargs
        self.assertIn("read-only", args)
        self.assertIn("never", args)
        self.assertNotIn("OTHER_PRIVATE", kw["env"])
        self.assertNotIn("DEEPSEEK_API_KEY", kw["env"])
        self.assertEqual(kw["env"]["CAGENT_DSH_STORE"], str(self.store))
        self.assertNotIn(str(self.store), kw["input"])
        self.assertIn(
            "provider: deepseek-account", (self.job / "policy.yml").read_text()
        )
        self.assertNotIn(
            os.environ["DEEPSEEK_API_KEY"],
            str(args) + kw["input"] + self.output.getvalue(),
        )
        self.assertEqual(kw["cwd"], self.job / "workspace")
        self.assertEqual(kw["env"]["DSH_TELEMETRY_MODE"], "DISABLED")
        round1 = self.job / "round-01"
        self.assertEqual((round1 / "DSH.md").read_text(), "# Ready to verify\n")
        self.assertEqual((round1 / "js.txt").read_text(), "const f=1;\n")
        self.assertEqual(
            json.loads((round1 / "progress.json").read_text())["status"], "needs_review"
        )
        self.assertFalse((self.ticket / "DSH.md").exists())
        self.assertFalse(any((self.job / "workspace").iterdir()))
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True, revision=self.ticket / "REVIEW.md")
        runner.send(self.job, revision=self.revision)
        runner.send(self.job, live=True, revision=self.revision)
        self.assertIn(SID, self.proc.call_args.args[0])
        self.assertEqual(self.proc.call_args.kwargs["input"], "Fix input")
        self.assertEqual(self.proc.call_count, 2)

    def test_fail_closed_and_reject_invalid_artifacts(self):
        for raw in (
            "{}",
            "<<<JS>>>\nno report",
            REPLY + REPLY,
            "<<<CODE>>>\n<<<REPORT>>>\nempty",
            REPLY + "\n<<<SHELL>>>\nreject",
        ):
            with self.assertRaises(ValueError):
                runner.split_reply(raw)
        runner.send(self.job)
        self.answer(stream("missing report"))
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        self.assertEqual(
            json.loads((self.job / "round-01/progress.json").read_text())["status"],
            "failed",
        )
        self.assertFalse((self.job / "round-01/DSH.md").exists())
        self.assertFalse((self.job / "session").exists())
        with self.assertRaises(ValueError):
            runner.send(self.job)

    def test_injected_profile_and_edits_after_preview(self):
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        runner.send(self.job)
        (self.ticket / "TASK.md").write_text("new scope")
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        (self.ticket / "TASK.md").write_text("Limits")
        (self.job / "workspace/.env").write_text("must never be loaded")
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        self.proc.assert_not_called()

    def test_wrong_review_and_changed_payload(self):
        self.answer()
        runner.send(self.job)
        runner.send(self.job, live=True)
        other = self.ticket / "RETURN-2.md"
        other.write_text("skip round")
        with self.assertRaises(ValueError):
            runner.send(self.job, revision=other)
        runner.send(self.job, revision=self.revision)
        self.revision.write_text("changed")
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True, revision=self.revision)
        self.assertEqual(self.proc.call_count, 1)

    def test_bad_input_never_dispatched(self):
        (self.job / "packet.md").write_text("changed")
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        with self.assertRaises(ValueError):
            runner.prepare(self.ticket.parents[1])
        (self.ticket / "TASK.md").write_text("token=" + "z" * 20)
        with self.assertRaises(ValueError):
            runner.prepare(self.ticket, mode="code")
        self.proc.assert_not_called()

    def test_links_refused(self):
        (self.ticket / "CONTEXT.md").unlink()
        (self.ticket / "CONTEXT.md").symlink_to(self.ticket / "REVIEW.md")
        with self.assertRaises(ValueError):
            runner.prepare(self.ticket, mode="code")
        (self.job / "session").symlink_to(self.ticket / "TASK.md")
        with self.assertRaises(ValueError):
            runner.send(self.job)
        self.proc.assert_not_called()

    def test_only_one_empty_closing_report_tag_is_allowed(self):
        wrapped = REPLY + "\n<<<REPORT>>>"
        self.assertEqual(runner.split_reply(wrapped), runner.split_reply(REPLY))
        for bad in (
            wrapped + "\nsecond answer",
            wrapped + "\n<<<REPORT>>>",
            REPLY + "<<<JS>>>\nunexpected",
            REPLY + "\n<<<END>>>",
            REPLY + "\n<<<CODE>>>\nother",
            REPLY + "\n<<<REPORT>>>\nsecond",
        ):
            with self.assertRaises(ValueError):
                runner.split_reply(bad)

    def test_wrong_session_incomplete_and_tool_events(self):
        for raw in (
            stream().replace("completed", "cancelled"),
            stream().replace('"status"', '"tool_result"'),
            stream().replace(SID, "session-other-01", 1),
        ):
            with self.assertRaises(ValueError):
                runner.parse_events(raw, SID)

    def test_default_plan_excludes_source_and_only_accepts_receipt(self):
        job = runner.prepare(self.ticket)
        self.assertNotIn("Local snippet", (job / "packet.md").read_text())
        self.assertEqual(len(runner.validate_job(job)["sources"]), 4)
        self.answer(stream("<<<REPORT>>>\nPlan only"))
        runner.send(job)
        runner.send(job, live=True)
        self.assertEqual((job / "round-01/DSH.md").read_text(), "Plan only\n")
        self.assertFalse((job / "round-01/js.txt").exists())
        with self.assertRaises(ValueError):
            runner.split_reply(REPLY, mode="plan")

    def test_shared_roadmap_or_goal_update_invalidates_preview(self):
        runner.send(self.job)
        for f in (
            self.shared / "ROADMAP.md",
            self.shared / "DEVELOPMENT.md",
            self.ticket.parent / "GOAL.md",
        ):
            old = f.read_text()
            f.write_text(old + " changed")
            with self.assertRaises(ValueError):
                runner.send(self.job, live=True)
            f.write_text(old)
        self.proc.assert_not_called()

    def test_private_source_or_aggregate_too_large(self):
        (self.shared / "DEVELOPMENT.md").write_text("x" * 35000)
        (self.shared / "ROADMAP.md").write_text("y" * 35000)
        with self.assertRaises(ValueError):
            runner.prepare(self.ticket)
        (self.shared / "ROADMAP.md").write_text("token=" + "z" * 20)
        with self.assertRaises(ValueError):
            runner.prepare(self.ticket)
        self.proc.assert_not_called()

    def test_no_harness_sign_in_stops_before_process_launch(self):
        self.store.unlink()
        runner.send(self.job)
        with self.assertRaisesRegex(ValueError, "sign-in"):
            runner.send(self.job, live=True)
        self.proc.assert_not_called()

    def test_sign_in_rejected_does_not_trigger_fallback(self):
        self.answer()
        self.proc.return_value = subprocess.CompletedProcess(
            [], 1, "", "ACCOUNT_SIGN_IN_REQUIRED"
        )
        runner.send(self.job)
        with self.assertRaisesRegex(ValueError, "Harness sign-in"):
            runner.send(self.job, live=True)
        self.assertEqual(self.proc.call_count, 1)
        self.assertFalse((self.job / "session").exists())

    def full_job(self):
        (self.ticket / "OUTPUTS.txt").write_text("widget.js\nwidget.css\nDSH.md\n")
        job = runner.prepare(self.ticket, mode="files")
        runner.send(job)
        return job

    def write_files(self, cmd, **kw):
        self.assertIn("danger-full-access", cmd)
        self.assertIn("never", cmd)
        self.assertIn("full.yml", cmd[cmd.index("--json") - 1])
        self.assertEqual(kw["env"]["DSH_PERMISSION_MODE"], "danger-full-access")
        self.assertNotIn("DEEPSEEK_API_KEY", kw["env"])
        self.assertEqual(kw["env"]["DSH_TELEMETRY_MODE"], "DISABLED")
        location = kw["cwd"]
        (location / "DSH.md").write_text("# Work complete")
        (location / "widget.js").write_text("const data = {};")
        (location / "widget.css").write_text(".x { display:flex }")
        events = [
            {"type": "session", "sessionId": SID},
            {"type": "thinking"},
            {"type": "tool_call"},
            {"type": "tool_result"},
            {
                "type": "final",
                "sessionId": SID,
                "reason": {"kind": "completed"},
                "text": "Done",
            },
        ]
        return subprocess.CompletedProcess(
            [], 0, "\n".join(json.dumps(x) for x in events), ""
        )

    def test_file_delivery_requires_the_explicit_profile(self):
        job = self.full_job()
        self.proc.side_effect = self.write_files
        runner.send(job, live=True)
        actual = (job / "full.yml").read_text()
        self.assertIn("provider: deepseek-account", actual)
        self.assertIn("model: deepseek-flash", actual)
        self.assertEqual(actual.count("reasoningEffort: max"), 2)
        self.assertIn("thinking: enabled", actual)
        item = runner.history(job)[0]
        self.assertEqual(item["status"], "needs_review")
        self.assertEqual(set(item["files"]), {"widget.js", "widget.css", "DSH.md"})
        self.assertEqual((job / "round-01/widget.js").read_text(), "const data = {};")
        self.assertFalse((self.ticket / "widget.js").exists())
        runner.send(job, revision=self.revision)
        runner.send(job, revision=self.revision, live=True)
        self.assertIn(SID, self.proc.call_args.args[0])

    def test_rejects_file_changes_between_review_and_revision(self):
        job = self.full_job()
        self.proc.side_effect = self.write_files
        runner.send(job, live=True)
        runner.send(job, revision=self.revision)
        (job / "workspace/widget.js").write_text("different")
        with self.assertRaises(ValueError):
            runner.send(job, revision=self.revision, live=True)
        self.assertEqual(self.proc.call_count, 1)

    def test_rejects_unlisted_missing_or_linked_artifacts(self):
        for kind in ("extra", "missing", "symlink", "hardlink", "empty"):
            job = self.full_job()

            def unsafe(*args, scenario=kind, **kw):
                reply = self.write_files(*args, **kw)
                root = kw["cwd"]
                if scenario == "extra":
                    (root / ".env").write_text("ignored")
                else:
                    p = root / "DSH.md"
                    p.unlink()
                    if scenario == "symlink":
                        p.symlink_to(root / "widget.js")
                    if scenario == "hardlink":
                        os.link(root / "widget.js", p)
                    if scenario == "empty":
                        p.touch()
                return reply

            self.proc.side_effect = unsafe
            with self.assertRaises(ValueError):
                runner.send(job, live=True)
            self.assertFalse((job / "session").exists())
            self.assertFalse((job / "round-01/widget.js").exists())

    def test_files_allowlist_cannot_contain_paths_or_config(self):
        for name in (
            "../bad.js",
            ".env",
            ".dsh/hidden",
            "file.yml",
            "DSH.md",
            "abc.js\nabc.js",
        ):
            (self.ticket / "OUTPUTS.txt").write_text("DSH.md\n" + name)
            with self.assertRaises(ValueError):
                runner.prepare(self.ticket, mode="files")

    def test_profile_and_output_manifest_are_bound_to_preview(self):
        job = self.full_job()
        (job / "full.yml").write_text("changed")
        with self.assertRaises(ValueError):
            runner.send(job, live=True)
        job = self.full_job()
        (self.ticket / "OUTPUTS.txt").write_text("a.js\nDSH.md")
        with self.assertRaises(ValueError):
            runner.send(job, live=True)
        self.proc.assert_not_called()

    def test_wrong_model_or_effort_stops_before_launch(self):
        originals = runner.FULL_POLICY.read_text()
        self.full_job()
        test_policy = self.ticket.parent / "test.yml"
        with patch.object(runner, "FULL_POLICY", test_policy):
            for value in ("deepseek-flash", "max", "enabled", "deepseek-account"):
                test_policy.write_text(originals.replace(value, "other", 1))
                with self.assertRaises(ValueError):
                    runner.prepare(self.ticket, mode="files")
        self.proc.assert_not_called()

    def test_archive_link_is_not_followed(self):
        job = self.full_job()

        def write(cmd, **kw):
            res = self.write_files(cmd, **kw)
            (job / "round-01/DSH.md").symlink_to(self.ticket / "TASK.md")
            return res

        self.proc.side_effect = write
        with self.assertRaises(FileExistsError):
            runner.send(job, live=True)
        self.assertEqual((self.ticket / "TASK.md").read_text(), "Limits")
        self.assertFalse((job / "session").exists())

    def test_changed_prior_archive_cannot_be_resumed(self):
        job = self.full_job()
        self.proc.side_effect = self.write_files
        runner.send(job, live=True)
        (job / "round-01/widget.js").write_text("edited after approval")
        with self.assertRaises(ValueError):
            runner.send(job, revision=self.revision)
        self.assertEqual(self.proc.call_count, 1)

    def test_tool_event_rejected_for_text_only_handoffs(self):
        for kind in ("tool_call", "tool_result", "error"):
            with self.assertRaises(ValueError):
                runner.parse_events(
                    stream().replace('"status"', json.dumps(kind)), None
                )
        self.answer()
        runner.send(self.job)
        runner.send(self.job, live=True)
        self.assertNotIn("danger-full-access", self.proc.call_args.args[0])
        self.assertEqual(
            self.proc.call_args.kwargs["env"]["DSH_PERMISSION_MODE"], "read-only"
        )

    def test_no_key_in_artifacts_or_progress(self):
        dummy = os.environ["DEEPSEEK_API_KEY"]
        runner.send(self.job)
        self.answer(stream(REPLY + dummy))
        with self.assertRaises(ValueError):
            runner.send(self.job, live=True)
        for p in (self.job / "round-01").iterdir():
            self.assertNotIn(dummy, p.read_text())
        self.assertNotIn(dummy, self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
