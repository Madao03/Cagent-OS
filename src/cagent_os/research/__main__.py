"""Offline research CLI. A trusted local operator creates and backs up a workspace."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from .service import ReplayRequest, ResearchSession, command_schema
from .store import ResearchStore, StoreError


def command(user: ResearchSession, payload: dict) -> dict:
    return user.execute(command_schema.validate_python(payload))


def demo(fixtures: Path) -> list[dict]:
    """Use two fictitious identities and a disposable workspace. Never open a configured DB."""
    mu, btc = (
        json.loads((fixtures / f"{name}.json").read_text(encoding="utf8")) for name in ("mu", "btc")
    )
    report = []

    def check(store, person, tid, source, expected):
        user = ResearchSession(store, person)
        status = user.resume(tid)
        key = f"{tid}-{source['revision']}"
        active = command(
            user,
            {
                "action": "start",
                "task_id": tid,
                "request_id": key + "-start",
                "expected_version": status["version"],
            },
        )
        submission = {
            "action": "submit",
            "task_id": tid,
            "request_id": key + "-done",
            "expected_version": active["version"],
            "run_id": active["run_id"],
            "as_of": source["available_at"],
            "evidence": source,
        }
        answer = command(user, submission)
        out = answer["outcome"]
        if (
            command(user, submission) != answer
            or out["route"] != expected
            or not user.replay(tid)["reproduced"]
        ):
            raise RuntimeError("离线验收异常")
        report.append(
            {
                "person": person,
                "task": tid,
                "revision": source["revision"],
                "status": answer["status"],
                "route": out["route"],
                "reason": out["reason"],
            }
        )

    with TemporaryDirectory(prefix="cagent-research-demo-") as tmp:
        root = Path(tmp).resolve()
        with ResearchStore.create(root, "demo") as store:
            for person, spec in [("甲", mu["plan_a"]), ("乙", mu["plan_b"])]:
                command(
                    ResearchSession(store, person),
                    {"action": "create", "task_id": "mu", "request_id": "init", "spec": spec},
                )
                check(store, person, "mu", mu["gaap"], "gap")
        with ResearchStore.open(root, "demo") as store:
            check(store, "甲", "mu", mu["table"], "quiet")
            check(store, "乙", "mu", mu["table"], "review")
            command(
                ResearchSession(store, "甲"),
                {"action": "create", "task_id": "btc", "request_id": "init", "spec": btc["plan"]},
            )
            for name, expected in (("intraday", "quiet"), ("perp", "gap"), ("spot", "review")):
                check(store, "甲", "btc", btc[name], expected)
            for person, expected in (("甲", ["btc"]), ("乙", ["mu"])):
                if [r["task_id"] for r in store.alerts(person)] != expected:
                    raise RuntimeError("个人待办与预期不符")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CagentOS 本地研究工作区")
    parser.add_argument("mode", choices=("demo", "init", "backup", "session"))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--workspace")
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--fixtures", type=Path, default=Path("examples/phase1"))
    args = parser.parse_args(argv)
    try:
        if args.mode == "demo":
            for row in demo(args.fixtures):
                print(
                    f"{row['person']} · {row['task'].upper()} v{row['revision']}  "
                    f"{row['status']} / {row['route']}  {row['reason']}"
                )
            print("模拟验收通过。临时工作区已释放。")
            return 0
        if not args.root or not args.workspace:
            parser.error("必须给出 --root 绝对路径与 --workspace 标识")
        if args.mode == "init":
            with ResearchStore.create(args.root, args.workspace):
                print("已创建独立研究库")
            return 0
        if args.mode == "backup":
            if not args.destination:
                parser.error("需要 --destination")
            with ResearchStore.open(args.root, args.workspace) as store:
                print(store.backup(args.destination))
            return 0

        # The actor is derived from a signed session, never supplied by the command body.
        from cagent_os.auth.jwt_utils import JWTError, decode_access_token

        token = os.environ.get("CAGENT_RESEARCH_TOKEN", "")
        if not token or not os.environ.get("JWT_SECRET_KEY", "").strip():
            parser.error("本地独占会话需要现有的 CAGENT_RESEARCH_TOKEN 和 JWT_SECRET_KEY")

        def principal() -> str:
            try:
                subject = decode_access_token(token).get("sub")
            except JWTError:
                parser.error("身份不可用，请重新登录")
            if not isinstance(subject, str) or not subject.strip():
                parser.error("令牌没有用户标识")
            return subject

        principal()  # Reject an expired session before opening or recovering anything.
        with ResearchStore.open(args.root, args.workspace) as store:
            for line in sys.stdin:
                user = ResearchSession(store, principal())
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise TypeError("请输入 JSON 对象")
                if payload.get("action") == "context":
                    value = user.context(
                        task_id=payload.get("task_id"),
                        instrument=payload.get("instrument"),
                        independent=payload.get("independent", False),
                    )
                elif payload.get("action") == "tasks":
                    value = user.tasks(payload.get("instrument"))
                elif payload.get("action") == "alerts":
                    value = store.alerts(user.owner)
                elif payload.get("action") == "replay":
                    filters = ReplayRequest.model_validate(payload)
                    value = user.replay(
                        filters.task_id,
                        version=filters.version,
                        revision=filters.revision,
                        as_of=filters.as_of,
                    )
                else:
                    value = command(user, payload)
                print(json.dumps(value, ensure_ascii=False), flush=True)
    except (StoreError, OSError, ValidationError, TypeError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
