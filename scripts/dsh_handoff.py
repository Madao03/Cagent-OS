"""Stage a reviewed DSH account handoff. Default to a plan without source code."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/handoff"
CLI = Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh")
BASE = Path("/private/tmp")
POLICY = DOCS / "headless.yml"
STORE = Path.home() / ".dsh" / ".credentials.yaml"
FULL_POLICY = DOCS / "full-access.yml"
MAX_BYTES = 65536
SENSITIVE = re.compile(
    r"(?i)(?:sk-|github_pat_|gh[pousr]_|xox[bp]-)[\w-]{12,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|bearer\s+[\w.=-]{16,}|"
    r"#demo=[\w-]{16,}|/Users/[^/]+/|(?:password|token|secret|api_key)\s*[:=]\s*\S{8,}"
)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def packet(path: Path) -> str:
    check(path.is_file() and not path.is_symlink(), "Missing input or symbolic link")
    check(path.stat().st_size <= MAX_BYTES, "Packet too large")
    data = path.read_text(encoding="utf-8")
    check(data.strip() and not SENSITIVE.search(data), "Empty packet or sensitive text")
    return data


def digest(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


def output_names(folder: Path):
    names = packet(folder / "OUTPUTS.txt").strip().splitlines()
    check(
        2 <= len(names) <= 12
        and len(set(names)) == len(names)
        and "DSH.md" in names
        and all(
            re.fullmatch(
                r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,71}\.(?:py|js|css|md|html|cjs)", name
            )
            for name in names
        ),
        "Only named, top-level source files and DSH.md may be returned",
    )
    return names


def artifacts(job, ticket, *, empty=False):
    names = set() if empty else set(output_names(ticket))
    files = list((job / "workspace").iterdir())
    check(
        {p.name for p in files} == names,
        "Unexpected or missing files; inspect the workspace",
    )
    check(
        all(
            not p.is_symlink() and p.is_file() and p.stat().st_nlink == 1 for p in files
        ),
        "Linked output",
    )
    return {p.name: packet(p) for p in files}


def settings(mode):
    if mode != "files":
        return {}
    import yaml

    # Inspect the static overlay before asking the native CLI to compose it.
    # This validates routing and effort. The service version behind an alias
    # must still be checked separately when authorizing the job.
    raw = FULL_POLICY.read_text()
    layers = yaml.safe_load(raw)
    options = {item["id"]: item for item in layers}
    expected_tools = {"tool-bash", "tool-fs", "tool-fs-search", "tool-jobs"}
    check(
        len(layers) == len(options)
        and set(options)
        == expected_tools | {"agent-default-model", "llm-deepseek-account"}
        and all(options[name].get("disabled") is False for name in expected_tools),
        "Unexpected file-mode plugins",
    )
    selected = options["agent-default-model"]["config"]
    provider = options["llm-deepseek-account"]["config"]
    check(
        selected
        == {
            "provider": "deepseek-account",
            "model": "deepseek-flash",
            "reasoningEffort": "max",
        }
        and provider.get("thinking") == "enabled"
        and provider.get("reasoningEffort") == "max"
        and set(provider) == {"thinking", "reasoningEffort", "maxTokens"}
        and type(provider["maxTokens"]) is int
        and 0 < provider["maxTokens"] <= 65536,
        "Expected the Harness account Flash model, thinking enabled and max effort",
    )
    return {
        "full_policy": digest(raw),
        "permission": "danger-full-access",
        "model": selected["model"],
        "reasoningEffort": selected["reasoningEffort"],
        "thinking": provider["thinking"],
    }


def assemble(ticket: Path, mode: str) -> tuple[str, dict[str, str]]:
    """Send the approved overview before any task details, never whole folders."""
    check(mode in {"plan", "code", "files"}, "Invalid handoff mode")
    check(ticket.is_dir() and not ticket.is_symlink(), "Expected a ticket directory")
    folder = ticket.resolve()
    root = DOCS.resolve()
    check(
        folder.is_relative_to(root)
        and len(folder.relative_to(root).parts) == 2
        and not ticket.parent.is_symlink()
        and not (root / "shared").is_symlink(),
        "Expected a docs/handoff/<goal>/<ticket> directory",
    )
    paths = [
        root / "shared" / "DEVELOPMENT.md",
        root / "shared" / "ROADMAP.md",
        folder.parent / "GOAL.md",
        folder / "TASK.md",
    ]
    if mode in {"code", "files"} and (
        (folder / "CONTEXT.md").exists() or (folder / "CONTEXT.md").is_symlink()
    ):
        paths.append(folder / "CONTEXT.md")
    if mode == "files":
        output_names(folder)
        paths.append(folder / "OUTPUTS.txt")
    parts = [
        "先读总开发文档和路线图，再读阶段目标和本次任务。只处理最后指定的单项任务。"
    ]
    inputs = {}
    for path in paths:
        check(path.resolve().parent == path.parent, "Input path changed")
        data = packet(path)
        name = path.relative_to(root).as_posix()
        inputs[name] = digest(data)
        parts.append(f"--- {name} ---\n{data}")
    if mode == "plan":
        parts.append(
            "本轮只回执，不编码、不调用工具。请只返回标记行 <<<REPORT>>> 和一份简短中文 Markdown。"
            "说明任务编号、产品位置、需要保留的行为、变更范围、验收和待澄清项。不要返回任何代码。"
        )
    elif mode == "files":
        parts.append(
            "本单采用文件交付。请直接在当前工作区写完 OUTPUTS.txt 列出的文件，包含 DSH.md。不要在最终消息粘贴代码，仅简述完成情况。"
        )
    else:
        parts.append(
            "只返回本次任务指定的源码段及最后一个 <<<REPORT>>> 标志段。禁止调用工具。"
        )
    body = "\n\n".join(parts)
    check(len(body.encode()) <= MAX_BYTES, "Combined packet too large")
    check(not SENSITIVE.search(body), "Sensitive text in packet")
    return body, inputs


def prepare(ticket: Path, *, mode="plan") -> Path:
    body, inputs = assemble(ticket, mode)
    folder = ticket.resolve()
    options = settings(mode)
    job = Path(tempfile.mkdtemp(prefix="cagent-dsh-", dir=BASE))
    for sub in ("home", "workspace", "tmp"):
        (job / sub).mkdir(mode=0o700)
    policy = POLICY.read_text()
    (job / "packet.md").write_text(body)
    (job / "policy.yml").write_text(policy)
    if mode == "files":
        (job / "full.yml").write_text(FULL_POLICY.read_text())
    (job / "manifest.json").write_text(
        json.dumps(
            {
                "ticket": str(folder.relative_to(DOCS.resolve())),
                "mode": mode,
                "options": options,
                "sources": inputs,
                "digest": digest(body),
                "policy": digest(policy),
                "provider": "deepseek-account",
            },
            indent=2,
        )
    )
    return job


def validate_job(job: Path) -> dict:
    check(
        job.resolve().parent == BASE.resolve()
        and job.name.startswith("cagent-dsh-")
        and not job.is_symlink()
        and job.stat().st_uid == os.getuid()
        and not job.stat().st_mode & 0o077,
        "Invalid or shared job directory",
    )
    for name in (
        "manifest.json",
        "workspace",
        "tmp",
        "home",
        "policy.yml",
        "full.yml",
        "packet.md",
        "session",
        "lock",
        "preview",
    ):
        check(not (job / name).is_symlink(), "Unexpected link in job")
    data = json.loads((job / "manifest.json").read_text())
    check(
        data["digest"] == digest(packet(job / "packet.md")),
        "Input changed, prepare again",
    )
    check(
        data["policy"]
        == digest((job / "policy.yml").read_text())
        == digest(POLICY.read_text()),
        "Policy changed, prepare again",
    )
    check(data.get("options", {}) == settings(data["mode"]), "Handoff options changed")
    if data["mode"] == "files":
        check(
            digest((job / "full.yml").read_text()) == data["options"]["full_policy"],
            "Access profile changed",
        )
    folder = DOCS / data["ticket"]
    check(
        folder.resolve().is_relative_to(DOCS.resolve())
        and str(folder.resolve().relative_to(DOCS.resolve())) == data["ticket"]
        and data["provider"] == "deepseek-account",
        "Ticket changed, prepare a fresh packet",
    )
    body, sources = assemble(folder, data["mode"])
    check(
        digest(body) == data["digest"] and sources == data["sources"],
        "Shared documents or ticket changed; prepare again",
    )
    return data


def profile_digest(job):
    home = job / "home" / ".dsh"

    for path in (home, home / "profiles", home / "profiles/headless"):
        check(not path.is_symlink(), "Unexpected profile link")
    for p in (home / ".env", home / "cordis.patch.yml", job / "home" / ".env"):
        check(
            not p.is_symlink() and not p.exists(),
            "Unexpected authentication or patch override",
        )
    files = {}
    for p in (home / "profiles/headless").glob("*"):
        check(
            p.name
            in {"cordis.patch.yml", "cordis.yml", "pnpm-workspace.yaml", "package.json"}
            and not p.is_symlink()
            and p.is_file(),
            "Unexpected DSH profile file",
        )
        files[p.name] = digest(p.read_text())
    return digest(json.dumps(files, sort_keys=True))


def history(job):
    rows = []
    for n, folder in enumerate(sorted(job.glob("round-*")), 1):
        file = folder / "progress.json"
        check(
            folder.name == f"round-{n:02}"
            and not folder.is_symlink()
            and not file.is_symlink(),
            "Unexpected progress path",
        )
        row = json.loads(file.read_text())
        check(
            row["status"] in ("running", "failed", "needs_review")
            and isinstance(row["seconds"], (float, int))
            and re.fullmatch("[0-9a-f]{64}", row["input_sha256"]),
            "Invalid status",
        )
        rows.append(row)
    return rows


def split_reply(text: str, *, mode="code") -> dict[str, str]:
    """Names come from this allowlist only. Even source candidates remain inert text."""
    parts = re.split(r"(?m)^<<<([A-Z]+)>>>[ \t]*\r?$", text)
    # Some account-mode replies wrap the report in a matching pair of
    # markers. Only accept an empty closing delimiter at the very end.
    if (
        len(parts) >= 5
        and parts[-4] == parts[-2] == "REPORT"
        and parts[-3].strip()
        and not parts[-1].strip()
    ):
        parts = parts[:-2]
    names = parts[1::2]
    check(
        not parts[0].strip()
        and (names == ["REPORT"] if mode == "plan" else len(names) >= 2)
        and names[-1] == "REPORT"
        and len(names) == len(set(names))
        and set(names) <= {"CODE", "JS", "CSS", "REPORT"}
        and not any(re.search(r"<<<[A-Z]+>>>", section) for section in parts[2::2]),
        "Expected permitted sections and a final REPORT",
    )
    result = {}
    for name, value in zip(names, parts[2::2], strict=True):
        check(value.strip() and not SENSITIVE.search(value), "Empty or unsafe reply")
        result["DSH.md" if name == "REPORT" else name.lower() + ".txt"] = (
            value.strip() + "\n"
        )
    return result


def parse_events(out: str, session: str | None, *, files=False):
    events = [json.loads(l) for l in out.splitlines() if l.strip()]
    check(events and events[0].get("type") == "session", "No session event")
    sid = events[0].get("sessionId", "")
    check(
        re.fullmatch(r"session-[A-Za-z0-9-]{8,100}", sid)
        and (not session or sid == session),
        "Session mismatch",
    )
    allowed = {"status", "text", "reasoning", "usage", "thinking"}
    if files:
        allowed.update(("tool_call", "tool_result"))
    check(
        all(event.get("sessionId", sid) == sid for event in events)
        and all(event.get("type") in allowed for event in events[1:-1]),
        "Unexpected session event",
    )
    last = events[-1]
    check(
        last.get("type") == "final"
        and last.get("sessionId") == sid
        and last.get("reason", {}).get("kind") == "completed",
        "DSH did not complete",
    )
    return sid, last.get("text", "")


def invoke(job, prompt, session, *, files=False):
    # DSH uses its native store, with no inherited project keys. Full-access
    # tools are part of the trusted CLI process, not a separate security boundary.
    check(
        STORE.is_file()
        and not STORE.is_symlink()
        and STORE.resolve() == STORE
        and STORE.stat().st_uid == os.getuid()
        and not STORE.stat().st_mode & 0o077,
        "Private Harness sign-in unavailable; no fallback to project credentials",
    )
    env = {
        "HOME": str(job / "home"),
        "TMPDIR": str(job / "tmp"),
        "DSH_HOME": str(job / "home/.dsh"),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
        "DSH_TELEMETRY_MODE": "DISABLED",
        "CAGENT_DSH_STORE": str(STORE),
    }
    permission = "danger-full-access" if files else "read-only"
    env["DSH_PERMISSION_MODE"] = permission
    forbidden = {str(Path.home().resolve()), str(ROOT)}
    profile = "(version 1)(allow default)" + "".join(
        f"(deny file-read* file-write* (subpath {json.dumps(p)}))"
        for p in forbidden
        if not job.is_relative_to(p)
    )
    profile += f"(allow file-read* (literal {json.dumps(str(STORE))}))"
    profile += f"(deny file-write* (literal {json.dumps(str(STORE))}))"
    if files:
        # The model may edit its disposable workspace. Keep the supervisor's
        # original job manifest and review folders outside its writable scope.
        profile += f"(deny file-write* (subpath {json.dumps(str(job))}))"
        for directory in ("workspace", "tmp", "home"):
            profile += (
                f"(allow file-write* (subpath {json.dumps(str(job / directory))}))"
            )
        for folder in job.glob("round-*"):
            profile += (
                f"(deny file-read* file-write* (subpath {json.dumps(str(folder))}))"
            )
    cmd = [
        "/usr/bin/sandbox-exec",
        "-p",
        profile,
        str(CLI),
        "--profile",
        "headless",
        "--patch",
        str(job / "policy.yml"),
        *(["--patch", str(job / "full.yml")] if files else []),
        "--json",
        "--permission-mode",
        permission,
        "--approval-policy",
        "never",
    ]
    if session:
        cmd += ["--session-id", session]
    res = subprocess.run(
        [*cmd, "-"],
        input=prompt,
        env=env,
        cwd=job / "workspace",
        capture_output=True,
        check=False,
        timeout=600 if files else 210,
        text=True,
    )
    if res.returncode and "ACCOUNT_SIGN_IN_REQUIRED" in res.stdout + res.stderr:
        raise ValueError(
            "Harness sign-in required; stopped without using a project key"
        )
    if res.returncode and '"max-tokens"' in res.stdout:
        raise ValueError("DSH reached the output limit. Review scope before retrying.")
    check(
        res.returncode == 0,
        "DSH failed; check authentication, network or CLI version locally",
    )
    received, reply = parse_events(res.stdout, session, files=files)
    check(
        isinstance(reply, str) and not SENSITIVE.search(reply),
        "Rejected provider output",
    )
    return received, reply


def send(job: Path, *, live=False, revision: Path | None = None):
    job = job.absolute()
    info = validate_job(job)
    with (job / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = job / "session"
        sid = saved.read_text() if saved.exists() else None
        check(
            bool(sid) == bool(revision),
            "Use a review for an existing session and a fresh job for a new task",
        )
        records = history(job)
        check(
            all(r["status"] == "needs_review" for r in records)
            and bool(records) == bool(sid),
            "Unfinished or rejected round. Review it and prepare a fresh job.",
        )
        check(
            profile_digest(job)
            == (records[-1]["profile"] if records else digest("{}")),
            "Unexpected changes to DSH settings",
        )
        files = info["mode"] == "files"
        ticket = DOCS / info["ticket"]
        existing = artifacts(job, ticket, empty=not (files and sid))
        if files and sid:
            for n, record in enumerate(records, 1):
                for name in output_names(ticket):
                    path = job / f"round-{n:02}" / name
                    check(
                        digest(packet(path)) == record["files"][name],
                        "Prior candidate archive changed",
                    )
            check(
                {k: digest(v) for k, v in existing.items()} == records[-1]["files"],
                "Previously reviewed files changed",
            )
        if sid:
            check(
                re.fullmatch(r"session-[A-Za-z0-9-]{8,100}", sid)
                and digest(sid) == records[-1]["session"],
                "Session changed",
            )
        if revision:
            check(
                revision.resolve().parent == (DOCS / info["ticket"]).resolve()
                and revision.name == f"RETURN-{len(records)}.md",
                "Use a reviewed RETURN-N.md inside this ticket",
            )
        body = packet(revision or job / "packet.md")
        print("Packet", digest(body), "bytes", len(body.encode()), flush=True)
        check(
            all(r["input_sha256"] != digest(body) for r in records),
            "This input was already sent",
        )
        preview = job / "preview"
        if files:
            print("DSH account / deepseek-flash / max / danger-full-access")
        approval = digest((job / "manifest.json").read_text() + digest(body))
        if not live:
            preview.write_text(approval)
            print("Preview only. No model request.")
            return
        check(
            preview.is_file() and preview.read_text() == approval,
            "Preview this exact input before --live",
        )
        round_dir = job / f"round-{len(list(job.glob('round-*'))) + 1:02}"
        round_dir.mkdir(mode=0o700)
        log = round_dir / "progress.json"
        details = {"mode": info["mode"], "provider": info["provider"]}
        if files:
            details.update(info["options"])
        started = time.monotonic()

        def status(state):
            staged = round_dir / "progress.tmp"
            with staged.open("x", encoding="utf-8") as file:
                file.write(
                    json.dumps(
                        {
                            **details,
                            "status": state,
                            "input_sha256": digest(body),
                            "seconds": round(time.monotonic() - started, 2),
                        }
                    )
                )
            staged.replace(log)
            print(round_dir.name, state, flush=True)

        status("running")
        try:
            received, answer = invoke(job, body, sid, files=files)
            check(not sid or sid == received, "Session mismatch")
            check(
                validate_job(job) == info and not round_dir.is_symlink(),
                "Job changed during execution",
            )
            output = artifacts(job, ticket, empty=not files)
            if files:
                details["files"] = {k: digest(v) for k, v in output.items()}
            else:
                output = split_reply(answer, mode=info["mode"])
            for filename, contents in output.items():
                with (round_dir / filename).open("x", encoding="utf-8") as file:
                    file.write(contents)
            details.update(profile=profile_digest(job), session=digest(received))
            new_session = round_dir / "new-session"
            with new_session.open("x", encoding="utf-8") as file:
                file.write(received)
            new_session.replace(saved)
            status("needs_review")
        except BaseException:
            status("failed")
            raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("ticket", type=Path)
    modes = prep.add_mutually_exclusive_group()
    modes.add_argument(
        "--full-access",
        action="store_true",
        help="Authorize DSH full access for a file-delivery job in a disposable directory",
    )
    modes.add_argument(
        "--code",
        action="store_true",
        help="Include only reviewed CONTEXT.md and request source sections",
    )
    sub.add_parser("status").add_argument("job", type=Path)
    run = sub.add_parser("send")
    run.add_argument("job", type=Path)
    run.add_argument("--revision", type=Path)
    run.add_argument(
        "--live",
        action="store_true",
        help="Send the reviewed packet to the official DeepSeek model (paid)",
    )
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            print(
                prepare(
                    args.ticket,
                    mode="files"
                    if args.full_access
                    else "code"
                    if args.code
                    else "plan",
                )
            )
        elif args.action == "status":
            validate_job(args.job)
            for n, row in enumerate(history(args.job), 1):
                print(n, row["status"], row["seconds"], row["input_sha256"])
        else:
            send(
                args.job,
                live=args.live,
                revision=args.revision,
            )
    except (
        ValueError,
        KeyError,
        OSError,
        TypeError,
        subprocess.TimeoutExpired,
    ) as error:
        parser.exit(
            1,
            (str(error) if type(error) is ValueError else type(error).__name__) + "\n",
        )


if __name__ == "__main__":
    main()
