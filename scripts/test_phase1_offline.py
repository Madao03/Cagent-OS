"""Run the local suite with checkout sources, no user state or live data providers."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RUNNER = """\
import os, sys
from pathlib import Path

def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("External access disabled for offline tests")

sys.addaudithook(offline)
sandbox = Path.cwd()
sys.path.insert(0, str(sandbox / "src"))
import cagent_os
# cagent_os is a namespace package. Exclude the editable installation.
cagent_os.__path__ = [str(sandbox / "src/cagent_os")]
import pytest
raise SystemExit(pytest.main(["-q", "-rs", "--tb=short", "-m", "not sec",
                              "-p", "no:cacheprovider", *(sys.argv[1:] or ["tests"])]))
"""


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cagent-offline-") as folder:
        stage = Path(folder).resolve()
        for directory in (
            "src",
            "skills",
            "tests",
            "examples/arti_review",
            "examples/phase1",
            "examples/phase4b",
        ):
            source = ROOT / directory
            if source.is_dir():
                shutil.copytree(
                    source,
                    stage / directory,
                    ignore=shutil.ignore_patterns(
                        "__pycache__", "*.egg-info", "*.pyc", ".env*", "*.db"
                    ),
                )
        shutil.copyfile(ROOT / "pyproject.toml", stage / "pyproject.toml")
        (stage / "offline.py").write_text(RUNNER, encoding="utf-8")
        for directory in ("home", "tmp"):
            (stage / directory).mkdir()
        env = {
            "HOME": str(stage / "home"),
            "TMPDIR": str(stage / "tmp"),
            "PATH": os.defpath,
            "LANG": "en_US.UTF-8",
            "PYTHON_DOTENV_DISABLED": "1",
        }
        return subprocess.run(
            [sys.executable, "-IB", "offline.py", *sys.argv[1:]],
            cwd=stage,
            env=env,
            check=False,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
