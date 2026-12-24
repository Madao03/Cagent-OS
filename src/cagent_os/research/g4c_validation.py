"""Owner-scoped P2b validation. Read inputs from sealed runs, never today's prices."""

from __future__ import annotations

import json
import zlib
from datetime import datetime
from typing import Literal

from pydantic import Field

from . import g4c_evidence
from .contracts import Text, fingerprint
from .g2_strategy import P2bConfig, version_fields
from .g4c_compare import compare
from .g4c_frames import replay
from .notebook import EventID, Operation
from .store import Conflict, NotFound


class Trial(Operation):
    wait_days: int = Field(strict=True, ge=1, le=30)


class Decision(Operation):
    trial: EventID
    action: Literal["keep", "adopt"]
    reason: Text


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS g4c_archives(
       owner TEXT NOT NULL, edition INTEGER NOT NULL,
       kind TEXT NOT NULL DEFAULT 'strategy' CHECK(kind='strategy'),
       payload BLOB NOT NULL, PRIMARY KEY(owner,edition),
       FOREIGN KEY(owner,kind,edition) REFERENCES g2_editions(owner,kind,version)
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS g4c_trials(
       owner TEXT NOT NULL, number INTEGER NOT NULL, edition INTEGER NOT NULL,
       at TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(owner,number),
       FOREIGN KEY(owner,edition) REFERENCES g4c_archives(owner,edition)
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS g4c_choices(
       owner TEXT NOT NULL, number INTEGER NOT NULL, at TEXT NOT NULL, action TEXT NOT NULL,
       reason TEXT NOT NULL, result INTEGER NOT NULL, PRIMARY KEY(owner,number),
       FOREIGN KEY(owner,number) REFERENCES g4c_trials(owner,number)
    ) WITHOUT ROWID""")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _identity(capture):
    # A repeated query clock does not make another day or a new opinion.
    return fingerprint(
        [{k: v for k, v in frame.items() if k != "as_of"} for frame in capture]
    )


def prepare(run, capture):
    """Commit the observation window, comparison policy and split before computing returns."""
    n = len(run["days"])
    holdout = min(40, n - 30) if n >= 60 else 20 if n >= 30 else 0
    run["validation"] = {
        "archive": _identity(capture),
        "policy": "04C-1",
        "test_start": run["days"][-holdout]["date"] if holdout else None,
        "test_sessions": holdout,
    }


def archive(db, owner, run, capture):
    days = [dict(d, version=run["version"]) for d in run["days"]]
    # Exercise opinions are separate from the user's gated G2 review and G4 decisions.
    fixtures = g4c_evidence.fixture(days) if run["source"] == "demo" else []
    body = {"data": capture, "fixtures": fixtures}
    payload = zlib.compress(_json({**body, "check": fingerprint(body)}).encode())
    db.execute(
        "INSERT INTO g4c_archives(owner,edition,payload) VALUES(?,?,?)",
        (owner, run["edition"], payload),
    )


def _frozen(db, owner, edition):
    from .g2_desk import _get

    run = _get(db, owner, "strategy", edition)
    data = db.execute(
        "SELECT payload FROM g4c_archives WHERE owner=? AND edition=?", (owner, edition)
    ).fetchone()
    if not data or not run.get("validation"):
        raise Conflict("该版没有留存逐日输入。请在策略页重新运行，原版会保留。")
    try:
        saved = json.loads(zlib.decompress(data[0]))
    except (zlib.error, ValueError) as exc:
        raise Conflict("本版封存的输入不可读，停止比较") from exc
    if (
        not isinstance(saved, dict)
        or saved.pop("check", None) != fingerprint(saved)
        or _identity(saved["data"]) != run["validation"]["archive"]
    ):
        raise Conflict("样本与存档版本不一致，停止比较")
    return run, saved


def _days(run, capture):
    cfg = P2bConfig(**run["config"])
    days = replay(capture, cfg)
    if len(days) != len(run["days"]) or any(
        old != {k: v for k, v in cur.items() if k not in ("quotes", "exits", "timing")}
        for old, cur in zip(run["days"], days, strict=True)
    ):
        raise Conflict("复算与当时保留的信号不一致，请保留原版核查")
    return [dict(d, version=run["version"]) for d in days]


def _personal(db, owner, edition):
    notes = []
    for row in db.execute(
        """SELECT instrument,action,at,note,payload FROM g2_actions
        WHERE owner=? AND kind='strategy' AND edition=? ORDER BY at,version""",
        (owner, edition),
    ):
        notes.append(
            {
                "instrument": row["instrument"],
                "action": row["action"],
                "at": row["at"],
                "note": row["note"],
                "choice": json.loads(row["payload"]).get("choice"),
            }
        )
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='g4_events'").fetchone():
        plans = {}
        for row in db.execute(
            """SELECT plan,kind,at,payload FROM g4_events WHERE owner=?
            AND kind IN ('start','confirm') ORDER BY plan,seq""",
            (owner,),
        ):
            entry = json.loads(row["payload"])
            if row["kind"] == "start":
                origin = entry.get("origin") or {}
                if origin.get("kind") != "strategy":
                    origin = origin.get("upstream") or {}
                if (
                    origin.get("kind") == "strategy"
                    and origin.get("version") == edition
                ):
                    plans[row["plan"]] = entry["instrument"]
            if row["plan"] in plans:
                notes.append(
                    {
                        "instrument": plans[row["plan"]],
                        "plan": row["plan"],
                        "at": row["at"],
                        "action": row["kind"],
                        "choice": entry["choice"],
                        "revision": entry.get("revision"),
                        "note": entry.get("words")
                        or entry.get("reason")
                        or entry["terms"]["thesis"],
                    }
                )
    return sorted(notes, key=lambda x: x["at"])


def _journal(db, owner, run):
    """Only a saved end-of-day receipt is a contemporaneous check.

    A historical window supplies prices, not evidence of a review. Never
    classify the text triage model as an independent AI screening decision.
    """
    from .g2_desk import _gate_review

    history = []
    for row in db.execute(
        """SELECT version,summary FROM g2_editions
        WHERE owner=? AND kind='strategy' AND version<=?
        AND json_extract(summary,'$.version')=? AND json_extract(summary,'$.source')=?
        AND json_extract(summary,'$.latest.date') BETWEEN ? AND ? ORDER BY version DESC""",
        (
            owner,
            run["edition"],
            run["version"],
            run["source"],
            run["days"][0]["date"],
            run["days"][-1]["date"],
        ),
    ):
        item = json.loads(row["summary"])
        _gate_review(db, owner, item)
        day = item["latest"]
        history.append(
            {
                "edition": item["edition"],
                "date": day["date"],
                "at": item["at"],
                "close_time": day["close_time"],
                "bindings": [
                    g4c_evidence.binding(dict(day, version=item["version"]), s)[
                        "candidate_id"
                    ]
                    for s in day["signals"]
                    if s["state"] == "triggered"
                ],
                "signals": day["signals"],
                "candidates": day["candidates"],
                "reviews": item.get("reviews", {}),
                "notes": _personal(db, owner, item["edition"]),
            }
        )
    return history


def _opinion_rows(days, history):
    """Look up the exact original candidate. Historical receipts cannot be backdated."""
    records = []
    for d in days:
        for s in d["signals"]:
            if s["state"] != "triggered":
                continue
            identity = g4c_evidence.binding(d, s)
            for receipt in history:
                if identity["candidate_id"] not in receipt["bindings"]:
                    continue
                review = receipt["reviews"].get(s["instrument"]) or {}
                if not review.get("locked") and review.get("model"):
                    records.append(
                        dict(
                            **identity,
                            source="rule",
                            model=review["model"],
                            rule_grade=review.get("grade"),
                            ai_at=receipt["at"],
                        )
                    )
                break
    return records


def _experiments(db, owner, edition):
    result = []
    for row in db.execute(
        """SELECT t.number,t.at,t.payload,c.at AS decided,c.action,c.reason,c.result
        FROM g4c_trials t LEFT JOIN g4c_choices c USING(owner,number)
        WHERE t.owner=? AND t.edition=? ORDER BY t.number DESC""",
        (owner, edition),
    ):
        item = dict(row)
        result.append({**json.loads(item.pop("payload")), **item})
    return result


def report(service, owner, edition, *, missing=False):
    with service.store._access() as db:
        run, saved = _frozen(db, owner, edition)
        history = _journal(db, owner, run)
        trials = _experiments(db, owner, edition)
        editions = [
            dict(r) | version_fields(r["version"])
            for r in db.execute(
                """SELECT a.edition,e.at,
            json_extract(e.summary,'$.source') AS source,json_extract(e.summary,'$.version') AS version
            FROM g4c_archives a JOIN g2_editions e ON a.owner=e.owner AND a.edition=e.version
              AND e.kind='strategy' WHERE a.owner=? ORDER BY a.edition DESC""",
                (owner,),
            )
        ]
    return projection(run, saved, history, trials, editions, missing=missing)


def projection(run, saved, history, trials, editions, *, missing=False):
    edition = run["edition"]
    # An old edition stores its decisions and trials, but not every derived
    # score. Never regenerate those scores with today's implementation.
    if run["version"] != P2bConfig(**run["config"]).version:
        if missing:
            raise Conflict("旧版只供查阅，无法重新演练")
        return {
            **{
                k: run[k]
                for k in (
                    "edition",
                    "version",
                    "at",
                    "source",
                    "label",
                    "validation",
                    "config",
                    "days",
                )
            },
            **version_fields(run["version"]),
            "editions": editions,
            "history": history,
            "trials": trials,
            "synthetic": run["source"] == "demo",
            "missing": False,
            "rows": [],
            "comparison": {},
            "read_only": True,
            "gap": "规则版本已变化，保留当时的试验结果。未用当前规则重算历史评分。",
        }
    days = _days(run, saved["data"])
    synthetic = run["source"] == "demo"
    opinions = (
        [dict(x) for x in saved["fixtures"]]
        if synthetic
        else _opinion_rows(days, history)
    )
    if missing:
        if not synthetic:
            raise Conflict("只在合成演练里移除引用")
        for opinion in opinions:
            if opinion["date"] != days[-1]["date"]:
                opinion["doc_id"] = None
                break
    decisions, rows = g4c_evidence.validate(days, opinions, synthetic=synthetic)
    comparison = compare(
        days, decisions, cost_bps=run["config"]["cost_bps"], synthetic=synthetic
    )
    # No private G2 review is served here without the per-edition initial judgment.
    return {
        "edition": edition,
        "editions": editions,
        "version": run["version"],
        **version_fields(run["version"]),
        "at": run["at"],
        "source": run["source"],
        "label": run["label"],
        "validation": run["validation"],
        "config": run["config"],
        "synthetic": synthetic,
        "missing": missing,
        "days": run["days"],
        "history": history,
        "rows": rows,
        "comparison": comparison,
        "trials": trials,
    }


def _test_leg(capture, cfg, start):
    days = replay(capture, cfg, start=start)
    result = compare(days, {}, cost_bps=cfg.cost_bps)
    score = next(g for g in result["groups"] if g["key"] == "C")
    signals = [
        {
            "date": d["date"],
            "instrument": s["instrument"],
            "signal_date": s["signal_date"],
            "state": s["state"],
            "age": s["age"],
            "candidate_id": g4c_evidence.binding(dict(d, version=cfg.version), s)[
                "candidate_id"
            ],
        }
        for d in days
        for s in d["signals"]
        if s["state"] in ("expired", "triggered", "invalidated")
    ]
    return {
        "version": cfg.version,
        "algorithm_version": cfg.algorithm_version,
        "parameter_version": cfg.parameter_version,
        "cost_bps": cfg.cost_bps,
        "wait_days": cfg.wait_days,
        "score": score,
        "signals": signals,
    }


def _check_current(db, owner, edition):
    current = db.execute(
        "SELECT MAX(version) FROM g2_editions WHERE owner=? AND kind='strategy'",
        (owner,),
    ).fetchone()[0]
    if not edition or current != edition:
        raise Conflict("策略版本已变化，请刷新并核对当前版")


def compare_wait(run, tape, wait_days):
    if run["version"] != P2bConfig(**run["config"]).version:
        raise Conflict("该版规则已更新，请在当前版本试验")
    start = run["validation"]["test_start"]
    old = _test_leg(tape, P2bConfig(**run["config"]), start)
    new = _test_leg(tape, P2bConfig(**{**run["config"], "wait_days": wait_days}), start)
    change = None
    if (
        old["score"]["return_pct"] is not None
        and new["score"]["return_pct"] is not None
    ):
        change = new["score"]["return_pct"] - old["score"]["return_pct"]
    result = {
        "old": old,
        "new": new,
        "change_pp": change,
        "start": start,
        "end": run["days"][-1]["date"],
        "archive": run["validation"]["archive"],
        "sessions": run["validation"]["test_sessions"],
    }
    return result


def trial(service, owner, cmd: Trial):
    from .g2_desk import _receipt, _save

    with service.locks[owner, "strategy"]:
        with service.store._access() as db:
            if prior := _receipt(db, owner, cmd):
                return prior
            _check_current(db, owner, cmd.expected_version)
            run, saved = _frozen(db, owner, cmd.expected_version)
        start = run["validation"]["test_start"]
        if not start:
            raise Conflict("样本外演练至少需要 30 个交易日，保留前段和末段")
        if run["config"]["wait_days"] == cmd.wait_days:
            raise Conflict("请选择与当前版不同的等待天数")
        tape = saved["data"]
        result = compare_wait(run, tape, cmd.wait_days)
        with service.store._access(write=True) as db:
            _check_current(db, owner, cmd.expected_version)
            now = service.now()
            if now < datetime.fromisoformat(run["at"]):
                raise Conflict("系统时间早于本次策略运行")
            number = db.execute(
                "SELECT COALESCE(MAX(number),0)+1 FROM g4c_trials WHERE owner=?",
                (owner,),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO g4c_trials VALUES(?,?,?,?,?)",
                (
                    owner,
                    number,
                    cmd.expected_version,
                    now.isoformat(),
                    _json(result),
                ),
            )
            return _save(
                db, owner, cmd, {"number": number, "edition": cmd.expected_version}
            )


def _open_trial(db, owner, cmd):
    _check_current(db, owner, cmd.expected_version)
    row = db.execute(
        """SELECT payload,at FROM g4c_trials WHERE owner=? AND number=? AND edition=?""",
        (owner, cmd.trial, cmd.expected_version),
    ).fetchone()
    if not row:
        raise NotFound("未找到本人的这次规则试验")
    if db.execute(
        "SELECT 1 FROM g4c_choices WHERE owner=? AND number=?", (owner, cmd.trial)
    ).fetchone():
        raise Conflict("本次试验已处理，原决定已保留")
    return json.loads(row["payload"]), datetime.fromisoformat(row["at"])


def decide(service, owner, cmd: Decision):
    from .g2_desk import Run, _receipt, _save

    with service.locks[owner, "strategy"]:
        with service.store._access(write=True) as db:
            if prior := _receipt(db, owner, cmd):
                return prior
            experiment, created = _open_trial(db, owner, cmd)
            run, _ = _frozen(db, owner, cmd.expected_version)
            if run["version"] != P2bConfig(**run["config"]).version:
                raise Conflict("旧版只供查阅，无法更改历史试验")
            now = service.now()
            if now < created:
                raise Conflict("系统时间早于本次试验")
            if cmd.action == "keep":
                _save_choice(db, owner, cmd, cmd.expected_version, now)
                return _save(db, owner, cmd, {"edition": cmd.expected_version})
            if experiment["change_pp"] is None or not any(
                experiment[leg]["score"]["trades"] for leg in ("old", "new")
            ):
                raise Conflict("样本不完整或两版均无成交，暂不能启用")
        new = Run(
            request_id=cmd.request_id,
            expected_version=cmd.expected_version,
            source=run["source"],
            sessions=run["sessions"],
            config=P2bConfig(
                **{**run["config"], "wait_days": experiment["new"]["wait_days"]}
            ),
        )
        if new.config.version != experiment["new"]["version"]:
            raise Conflict("试验参数已变化")
        return service._strategy(owner, new, approval=cmd)


def _save_choice(db, owner, cmd, edition, now):
    db.execute(
        "INSERT INTO g4c_choices VALUES(?,?,?,?,?,?)",
        (owner, cmd.trial, now.isoformat(), cmd.action, cmd.reason, edition),
    )


def commit_adoption(db, owner, cmd, edition, now):
    # Called by the G2 write transaction after the new edition has been inserted.
    created = db.execute(
        "SELECT at FROM g4c_trials WHERE owner=? AND number=?", (owner, cmd.trial)
    ).fetchone()
    if not created or now < datetime.fromisoformat(created["at"]):
        raise Conflict("试验已变化或系统时间早于本次试验")
    if edition != cmd.expected_version + 1:
        raise Conflict("新规则未形成独立版本")
    _save_choice(db, owner, cmd, edition, now)
