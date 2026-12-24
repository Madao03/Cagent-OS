"""Check local workflow wiring; do not contact GitHub or invoke a hosted runner."""

import json
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def verify(root):
    workflow = yaml.load(
        (root / ".github/workflows/verify.yml").read_text(), Loader=yaml.BaseLoader
    )
    if set(workflow["on"]) != {"workflow_dispatch", "pull_request"} or workflow[
        "permissions"
    ] != {"contents": "read"}:
        raise ValueError("Unexpected workflow triggers or permissions")
    steps = workflow["jobs"]["verify"]["steps"]
    if steps[0]["with"].get("persist-credentials") != "false":
        raise ValueError("checkout must not retain a repository token")
    commands = "\n".join(step["run"] for step in steps if "run" in step)
    for step in steps:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], check=True, text=True)
    for job in (
        "dev/setup.sh",
        "scripts/dev.py contract",
        "scripts/test_phase1_offline.py tests",
        "scripts/dev.py test all --ui",
        "deploy/dual/test_preflight.py",
        "scripts/check_release.py",
        "scripts/check_docs.py",
        "scripts/test_dsh_handoff.py",
    ):
        if job not in commands or not (root / job.split()[0]).is_file():
            raise ValueError("CI command missing " + job)
    for policy in ("headless.yml", "full-access.yml"):
        if not (root / "docs/handoff" / policy).is_file():
            raise ValueError("Missing offline harness test policy " + policy)
    deps = json.loads((root / "dev/package.json").read_text())["devDependencies"]
    lock = json.loads((root / "dev/package-lock.json").read_text())["packages"]
    if deps != lock[""]["devDependencies"]:
        raise ValueError("Browser dependency lock mismatch")
    for key in ("playwright", "playwright-core"):
        module = lock["node_modules/" + key]
        if module["version"] != deps["playwright"] or not module[
            "integrity"
        ].startswith("sha512-"):
            raise ValueError("Unexpected browser runtime version")
    print("Workflow structure, local shell syntax and browser lock verified")


if __name__ == "__main__":
    verify(ROOT)
