"""Run only with a disposable workspace and loopback processes. No network providers."""

import http.client
import json
import os
import secrets
import selectors
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from configparser import ConfigParser
from contextlib import closing, contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANAGE = [sys.executable, "-IB", str(HERE / "manage.py")]
DUAL = [sys.executable, "-IB", "-m", "cagent_os.research.dual"]


def call(port, path, data=None, token=None):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request(
            "POST" if data is not None else "GET",
            path,
            json.dumps(data) if data is not None else None,
            headers,
        )
        res = conn.getresponse()
        return res.status, json.loads(res.read())


class Preview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.state = self.folder / "slot-a"
        self.backup = self.folder / "backup"
        self.restored = self.folder / "slot-b"
        self.decoy = self.folder / "unused-main-root"
        self.env = {
            "HOME": str(self.folder),
            "PATH": os.defpath,
            "PYTHON_DOTENV_DISABLED": "1",
            "CAGENT_DUAL_ROOT": str(self.decoy),
            "DATABASE_URL": "unused",
        }
        self.logs = []
        self.cmd(self.state, "init")

    def cmd(self, state, *operation, rejected=False):
        command = [*MANAGE, "--state", state, *operation]
        res = subprocess.run(
            command,
            check=False,
            timeout=35,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=self.env,
        )
        self.logs.append(res.stdout)
        self.assertEqual(res.returncode != 0, rejected)
        return res.stdout

    @contextmanager
    def server(self, state):
        proc = subprocess.Popen(
            [*MANAGE, "--state", state, "serve", "--port", "0"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            with selectors.DefaultSelector() as wait:
                wait.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(wait.select(timeout=15))
            line = proc.stdout.readline()
            self.logs.append(line)
            port = json.loads(line)["port"]
            for _ in range(150):
                try:
                    status, data = call(port, "/health/ready")
                except (ConnectionError, http.client.RemoteDisconnected):
                    time.sleep(0.05)
                    continue
                self.assertEqual(status, 200)
                self.assertIs(data["ready"], True)
                self.assertEqual(data["sources"], "not_connected")
                break
            else:
                self.fail("Readiness timeout")
            yield port
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                tail, _ = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise
            self.logs.append(tail)

    def test_guard_maintenance_and_newer_format(self):
        self.assertFalse(self.decoy.exists())
        self.cmd(self.state, "check")
        self.cmd(self.state, "init", rejected=True)
        self.cmd(self.folder, "check", rejected=True)
        self.cmd(self.state / "workspace", "check", rejected=True)
        self.cmd(self.folder / "missing", "serve", rejected=True)
        self.assertFalse((self.folder / "missing").exists())
        linked = self.folder / "alias"
        linked.symlink_to(self.state)
        self.cmd(linked, "check", rejected=True)
        stamp = self.state / "dual-release.json"
        original = json.loads(stamp.read_bytes())
        stamp.write_text(json.dumps({**original, "version": 99}))
        self.cmd(self.state, "serve", rejected=True)
        stamp.write_text(json.dumps(original))
        with closing(sqlite3.connect(self.state / "workspace/desk/research.db")) as db:
            db.execute("PRAGMA user_version=99")
        self.cmd(self.state, "check", rejected=True)
        self.assertFalse(self.decoy.exists())

    def test_process_login_recovery_and_rollback(self):
        accounts = self.state / "workspace/members.sqlite"
        with closing(sqlite3.connect(accounts)) as db:
            codes = [r[0] for r in db.execute("SELECT code FROM invitation_codes")]
        self.assertEqual(len(codes), 2)
        users = [
            {
                "username": "preview." + secrets.token_hex(4),
                "pin": f"{secrets.randbelow(1000000):06d}",
            }
            for _ in codes
        ]
        tokens = []
        with self.server(self.state) as port:
            self.assertEqual(call(port, "/health/live"), (200, {"live": True}))
            self.assertEqual(call(port, "/api/v2/research/daily")[0], 401)
            self.assertEqual(call(port, "/api/v2/research/demo/session", {})[0], 404)
            for user, code in zip(users, codes, strict=True):
                status, result = call(
                    port, "/api/v1/auth/register", dict(user, invitation_code=code)
                )
                self.assertEqual(status, 200)
                tokens.append(result["token"])
            for token, user in zip(tokens, users, strict=True):
                self.assertEqual(
                    call(port, "/api/v1/auth/me", token=token)[1]["user"]["username"],
                    user["username"],
                )
            self.cmd(self.state, "backup", self.backup, rejected=True)
            self.cmd(self.state, "serve", "--port", "0", rejected=True)
            self.assertFalse(self.backup.exists())
        self.cmd(self.state, "backup", self.backup)
        self.cmd(self.state, "restore", self.backup, rejected=True)
        self.cmd(self.restored, "restore", self.backup)
        self.cmd(self.restored, "check")
        with self.server(self.restored) as port:
            for token in tokens:
                self.assertEqual(call(port, "/api/v1/auth/me", token=token)[0], 401)
            for user in users:
                self.assertEqual(call(port, "/api/v1/auth/login", user)[0], 401)
            subprocess.run(
                [
                    *DUAL,
                    "--root",
                    self.restored / "workspace",
                    "--enable",
                    users[0]["username"],
                ],
                env=self.env,
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=20,
            )
            self.assertEqual(call(port, "/api/v1/auth/login", users[0])[0], 200)
            self.assertEqual(call(port, "/api/v1/auth/login", users[1])[0], 401)
        with self.server(self.state) as port:
            self.assertEqual(call(port, "/api/v1/auth/me", token=tokens[0])[0], 401)
            self.assertEqual(call(port, "/api/v1/auth/login", users[1])[0], 200)
        self.assertFalse(self.decoy.exists())
        for line in b"".join(self.logs).splitlines():
            record = json.loads(line)
            self.assertLessEqual(
                set(record), {"event", "at", "port", "reason", "status", "layout"}
            )
            for value in codes + tokens + [u["username"] for u in users]:
                self.assertFalse(value.encode() in line)

    def test_service_is_separate(self):
        unit = ConfigParser(interpolation=None)
        unit.read(HERE / "cagent-dual.service")
        service = unit["Service"]
        self.assertEqual(service["User"], "cagent-dual")
        self.assertNotIn("EnvironmentFile", service)
        self.assertEqual(service["UMask"], "0077")
        self.assertIn(
            "deploy/dual/manage.py --state /var/lib/cagent-dual/slot-a serve --port 18431",
            service["ExecStart"],
        )
        self.assertNotIn("app:create_app", service["ExecStart"])

    def test_both_databases_must_match_the_release_identity(self):
        root = self.state / "workspace"
        for rel, table in (
            ("members.sqlite", "private_space"),
            ("desk/research.db", "workspace"),
        ):
            with self.subTest(table=table), closing(sqlite3.connect(root / rel)) as db:
                original = db.execute(f"SELECT workspace_id FROM {table}").fetchone()[0]
                with db:
                    db.execute(f"UPDATE {table} SET workspace_id='other'")
                self.cmd(self.state, "check", rejected=True)
                self.cmd(self.state, "serve", "--port", "0", rejected=True)
                self.cmd(self.state, "backup", self.backup, rejected=True)
                self.assertFalse(self.backup.exists())
                with db:
                    db.execute(f"UPDATE {table} SET workspace_id=?", (original,))
        self.cmd(self.state, "check")

    def test_missing_events_fail_closed_and_restore_keeps_decision(self):
        root = self.state / "workspace"
        user = {
            "username": "preview." + secrets.token_hex(4),
            "pin": f"{secrets.randbelow(1000000):06d}",
        }
        with closing(sqlite3.connect(root / "members.sqlite")) as db:
            code = db.execute("SELECT code FROM invitation_codes LIMIT 1").fetchone()[0]
        lesson = "/api/v2/research/g2/lesson"
        with self.server(self.state) as port:
            status, result = call(
                port, "/api/v1/auth/register", dict(user, invitation_code=code)
            )
            self.assertEqual(status, 200)
            token = result["token"]
            example = call(port, lesson, token=token)[1]["example"]
            for op, fields in (
                ("trial", {"expected_version": 0, "wait_days": 3}),
                (
                    "decision",
                    {
                        "expected_version": 1,
                        "trial": 1,
                        "action": "keep",
                        "reason": "original",
                    },
                ),
                ("feedback", {"expected_version": 1, "trial": 1, "note": "reviewed"}),
            ):
                data = dict(fields, example=example, request_id=op)
                self.assertEqual(call(port, lesson + "/" + op, data, token)[0], 200)
            before = call(port, lesson, token=token)[1]["trials"][0]
            self.assertEqual(before["revision"], 2)
        self.cmd(self.state, "backup", self.backup)
        db_file = root / "desk/research.db"
        with closing(sqlite3.connect(db_file)) as db:
            db.execute("DROP TABLE p2b_lesson_events")
        self.cmd(self.state, "check", rejected=True)
        self.cmd(self.state, "serve", "--port", "0", rejected=True)
        self.cmd(self.state, "backup", self.folder / "broken", rejected=True)
        with closing(sqlite3.connect(db_file)) as db:
            self.assertIsNone(
                db.execute(
                    "SELECT name FROM sqlite_master WHERE name='p2b_lesson_events'"
                ).fetchone()
            )
        # Even a consistent low-level backup of this partial schema is not a
        # pre-lesson release. Never allow its data to reach an initializer.
        rejected = self.folder / "broken-restore"
        self.old_snapshot(root, self.folder / "partial")
        self.cmd(rejected, "restore", self.folder / "partial", rejected=True)
        self.assertFalse(rejected.exists())
        self.cmd(self.restored, "restore", self.backup)
        subprocess.run(
            [
                *DUAL,
                "--root",
                self.restored / "workspace",
                "--enable",
                user["username"],
            ],
            env=self.env,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=20,
        )
        with self.server(self.restored) as port:
            token = call(port, "/api/v1/auth/login", user)[1]["token"]
            after = call(port, lesson, token=token)[1]["trials"][0]
            self.assertEqual(after, before)
            repeat = {
                "expected_version": 1,
                "trial": 1,
                "action": "adopt",
                "reason": "repeat",
                "example": example,
                "request_id": "again",
            }
            self.assertEqual(call(port, lesson + "/decision", repeat, token)[0], 409)

    def old_snapshot(self, source, target):
        target.mkdir(mode=0o700)
        stamp = "dual-release.json"
        meta = json.loads((self.state / stamp).read_bytes())
        (target / stamp).write_text(json.dumps({**meta, "kind": "snapshot"}))
        subprocess.run(
            [*DUAL, "--root", source, "--backup", target / "snapshot"],
            check=True,
            env=self.env,
            timeout=20,
            stdout=subprocess.DEVNULL,
        )

    def test_additive_upgrade_on_new_copy_and_bad_snapshot_rejection(self):
        # Simulate a valid pre-lesson workspace in this test's empty private directory.
        source = self.state / "workspace"
        with closing(sqlite3.connect(source / "desk/research.db")) as db:
            db.executescript("DROP TABLE p2b_lesson_events; DROP TABLE p2b_lessons;")
        self.old_snapshot(source, self.backup)
        self.cmd(self.state, "check", rejected=True)
        self.cmd(self.restored, "restore", self.backup)
        self.cmd(self.restored, "check")
        self.cmd(self.state, "check", rejected=True)
        damage = self.backup / "snapshot/data/desk/research.db"
        with damage.open("ab") as f:
            f.write(b"invalid")
        rejected = self.folder / "refused"
        self.cmd(rejected, "restore", self.backup, rejected=True)
        self.assertFalse(rejected.exists())


if __name__ == "__main__":
    unittest.main()
