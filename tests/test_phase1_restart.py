"""Kill one isolated worker after its start commit, before any delivery."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from cagent_os.research.service import ResearchSession, Submit, Transition
from cagent_os.research.store import Conflict, ResearchStore

ROOT = Path(__file__).resolve().parents[1]
MU = json.loads((ROOT / "examples/phase1/mu.json").read_text(encoding="utf-8"))

WORKER = """
import json, os, signal, sys
from pathlib import Path

def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Network disabled")

sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
import cagent_os
cagent_os.__path__ = [str(Path(sys.argv[1]) / "cagent_os")]
from cagent_os.research.service import ResearchSession, Create, Transition
from cagent_os.research.store import ResearchStore

store = ResearchStore.create(Path.cwd() / "workspace", "lab")
user = ResearchSession(store, "alice")
task = user.execute(Create(action="create", task_id="mu", request_id="init", spec=json.load(sys.stdin)))
user.execute(Transition(action="start", task_id="mu", request_id="first", expected_version=task["version"]))
# Bypass cleanup, including SQLite close and the directory lock's exit stack.
os.kill(os.getpid(), signal.SIGKILL)
"""


def test_killed_worker_resume_and_replay_from_backup(tmp_path, monkeypatch):
    child = subprocess.run(
        [sys.executable, "-IB", "-c", WORKER, str(ROOT / "src")],
        cwd=tmp_path,
        input=json.dumps(MU["plan_a"]),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
        env={
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "PATH": os.defpath,
            "PYTHON_DOTENV_DISABLED": "1",
        },
    )
    assert child.returncode == -signal.SIGKILL, child.stderr

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    with ResearchStore.open(tmp_path / "workspace", "lab") as store:
        user = ResearchSession(store, "alice")
        state = user.resume("mu")
        assert state["status"] == "interrupted" and state["run_id"] is None
        events = store.events("alice", "mu")
        assert [e["kind"] for e in events] == ["created", "started", "interrupted"]
        old = events[1]
        active = user.execute(
            Transition(
                action="start", task_id="mu", request_id="restart", expected_version=state["version"]
            )
        )
        assert active["run_id"] != old["run_id"]
        table = MU["table"]
        submission = {
            "action": "submit",
            "task_id": "mu",
            "evidence": table,
            "as_of": table["available_at"],
        }
        with pytest.raises(Conflict):
            user.execute(
                Submit(
                    **submission,
                    request_id="late",
                    run_id=old["run_id"],
                    expected_version=old["version"],
                )
            )
        assert not store.history("alice", "mu")
        result = user.execute(
            Submit(
                **submission,
                request_id="finish",
                run_id=active["run_id"],
                expected_version=active["version"],
            )
        )
        assert result["status"] == "completed"
        backup = store.backup(tmp_path / "snapshot")

    with ResearchStore.open(backup, "lab") as restored:
        replay = ResearchSession(restored, "alice").replay("mu")
        assert replay["reproduced"] and replay["recomputed"] == result["outcome"]
        assert replay["outcome"]["value"] == "59" and replay["outcome"]["route"] == "quiet"
        assert len(restored.history("alice", "mu")) == 1 and not restored.alerts("alice")
