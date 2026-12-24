"""Append-only public disclosure archive. No plan, owner or decision data here."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from .brief_rules import _WITHDRAWAL, _fold, _periods
from .public_feed import FeedError

_SEC_EVENT = re.compile(r"sec:([0-9]{1,10}):8-K:2\.02:(\d{4}-\d{2}-\d{2}):99\.1")
_SEC_PATH = re.compile(
    r"/Archives/edgar/data/([0-9]{1,10})/([0-9]{18})/[^/]+\.html?", re.IGNORECASE
)


def _issuer(doc):
    """Only share classes where EDGAR's filing path and resolved event agree."""
    if doc["source"] == "SEC EDGAR" and (
        event := _SEC_EVENT.fullmatch(doc["event_id"])
    ):
        path = _SEC_PATH.fullmatch(urlsplit(doc["url"]).path)
        if (
            not path
            or int(path[1]) != int(event[1])
            or doc.get("occurred_at") != event[2]
        ):
            raise ValueError("SEC 发行人或披露日期不符")
        return f"cik:{int(event[1])}"
    # Synthetic and older opaque identifiers convey no cross-symbol authority.
    return "symbol:" + doc["symbol"]


def _link(db, doc, issuer, doc_id, pub):
    db.execute(
        """INSERT INTO brief_origins
           (source,issuer,symbol,event_id,doc_id,published_at,url,locator,raw_sha256)
           VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
        (
            doc["source"],
            issuer,
            doc["symbol"],
            doc["event_id"],
            doc_id,
            pub,
            doc["url"],
            doc["locator"],
            doc.get("raw_sha256") or "",
        ),
    )


def initialize_archive(db):
    db.execute("""CREATE TABLE IF NOT EXISTS brief_origins (
        source TEXT NOT NULL, issuer TEXT NOT NULL, symbol TEXT NOT NULL,
        event_id TEXT NOT NULL, doc_id INTEGER NOT NULL REFERENCES brief_docs(id),
        published_at TEXT NOT NULL, url TEXT NOT NULL, locator TEXT NOT NULL,
        raw_sha256 TEXT NOT NULL,
        PRIMARY KEY(source,issuer,event_id,symbol,doc_id,published_at,url,locator,raw_sha256)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS brief_origins_doc ON brief_origins(doc_id)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS brief_origins_symbol ON brief_origins(symbol,source,issuer)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS brief_docs_body ON brief_docs(source,body_key)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS brief_quarantine (
        id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, source TEXT NOT NULL,
        event_id TEXT NOT NULL, published_at TEXT NOT NULL, received_at TEXT NOT NULL,
        current_doc_id INTEGER NOT NULL REFERENCES brief_docs(id),
        url TEXT NOT NULL, raw_sha256 TEXT NOT NULL, document TEXT NOT NULL, reason TEXT NOT NULL,
        UNIQUE(symbol,source,event_id,url,raw_sha256)
    )""")
    # A late, independently verified filing still identifies its share class.
    # It must never be linked to the newer document as an identical copy.
    db.execute("""CREATE VIEW IF NOT EXISTS brief_issuer_symbols AS
        SELECT source,issuer,symbol FROM brief_origins
        UNION SELECT o.source,o.issuer,q.symbol FROM brief_quarantine q
              JOIN brief_origins o ON o.doc_id=q.current_doc_id""")
    # Backfill existing original references without rewriting evidence or review ids.
    for row in db.execute("""SELECT id,document,published_at FROM brief_docs d
                              WHERE NOT EXISTS (SELECT 1 FROM brief_origins WHERE doc_id=d.id)"""):
        doc = json.loads(row["document"])
        _link(db, doc, _issuer(doc), row["id"], row["published_at"])


def quarantine_summary(db, symbol):
    row = db.execute(
        """SELECT reason,published_at,COUNT(*) OVER () AS total
           FROM brief_quarantine WHERE symbol=? ORDER BY id DESC LIMIT 1""",
        (symbol,),
    ).fetchone()
    return {
        "count": row["total"] if row else 0,
        "last_reason": row["reason"] if row else None,
        "last_published_at": row["published_at"] if row else None,
    }


def symbols_for(db, doc_id):
    return {
        row[0]
        for row in db.execute(
            """SELECT DISTINCT s.symbol FROM brief_origins o
           JOIN brief_issuer_symbols s USING(source,issuer) WHERE o.doc_id=?""",
            (doc_id,),
        )
    }


def latest_for(db, symbol):
    return db.execute(
        """SELECT d.* FROM brief_docs d WHERE d.id IN (
             SELECT doc_id FROM brief_origins WHERE (source,issuer) IN (
                 SELECT source,issuer FROM brief_issuer_symbols WHERE symbol=?
             )
           ) AND NOT EXISTS (SELECT 1 FROM brief_docs n WHERE n.symbol=d.symbol
                AND n.source=d.source AND n.event_id=d.event_id AND n.edition>d.edition)
           ORDER BY d.published_at,d.id""",
        (symbol,),
    ).fetchall()


def _latest(db, source, issuer, event):
    # A correction to a deduplicated copy belongs to the original review thread.
    return db.execute(
        """SELECT d.* FROM brief_origins o JOIN brief_docs ref ON ref.id=o.doc_id
           JOIN brief_docs d ON d.source=ref.source AND d.symbol=ref.symbol AND d.event_id=ref.event_id
           WHERE o.source=? AND o.issuer=? AND o.event_id=?
           ORDER BY d.published_at DESC,d.edition DESC LIMIT 1""",
        (source, issuer, event),
    ).fetchone()


def _reinstates(doc, old):
    # An unversioned link change is not a reinstatement. Sources using the
    # same revision number must mark their new locator as an explicit restoration.
    rev = doc.get("revision")
    prior = old.get("revision")
    return bool(
        rev is not None
        and prior is not None
        and (
            rev > prior
            or (
                rev == prior
                and doc["locator"] != old["locator"]
                and re.search(
                    r"恢复版|重新生效|\breinstat(?:ed|ement)\b",
                    doc["locator"],
                    re.IGNORECASE,
                )
            )
        )
    )


def _quarantine(db, doc, previous, pub, received, payload):
    # Only a separately identifiable, validated SEC filing may advance the
    # cursor here. An unexplained change at an existing address is a page error.
    if (
        not _issuer(doc).startswith("cik:")
        or db.execute(
            """SELECT 1 FROM brief_origins WHERE source=? AND url=?""",
            (doc["source"], doc["url"]),
        ).fetchone()
    ):
        raise ValueError("旧版不能覆盖已收原件")
    db.execute(
        """INSERT INTO brief_quarantine(symbol,source,event_id,published_at,received_at,
            current_doc_id,url,raw_sha256,document,reason) VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(symbol,source,event_id,url,raw_sha256) DO NOTHING""",
        (
            doc["symbol"],
            doc["source"],
            doc["event_id"],
            pub,
            received,
            previous["id"],
            doc["url"],
            doc["raw_sha256"],
            payload,
            f"保留 {previous['published_at'][:10]} 已采用版本，迟到披露未覆盖原件。",
        ),
    )


def archive(db, doc, key, pub, received, payload):
    """Return (current row to index, added edition), in the page's transaction."""
    issuer = _issuer(doc)
    source, event = doc["source"], doc["event_id"]
    if (
        issuer.startswith("cik:")
        and db.execute(
            """SELECT 1 FROM brief_issuer_symbols WHERE source=? AND symbol=?
           AND issuer LIKE 'cik:%' AND issuer<>? LIMIT 1""",
            (source, doc["symbol"], issuer),
        ).fetchone()
    ):
        raise FeedError("SEC 交易代码对应的发行人发生变化，请复核原有跟踪计划。")
    if "revision" in doc and (type(doc["revision"]) is not int or doc["revision"] < 1):
        raise ValueError("来源修订号无效")
    previous = _latest(db, source, issuer, event)
    # If the event is known, dedupe only within its own thread. Two distinct
    # events can legitimately use the same withdrawal wording.
    if previous:
        seen = db.execute(
            """SELECT id,event_id FROM brief_docs WHERE source=? AND symbol=? AND event_id=?
               AND body_key=? ORDER BY edition DESC LIMIT 1""",
            (source, previous["symbol"], previous["event_id"], key),
        ).fetchone()
    elif issuer.startswith("cik:"):
        # Different authenticated EDGAR report dates are distinct events
        # even when rounded numbers or boilerplate happen to be identical.
        seen = None
    else:
        seen = db.execute(
            """SELECT d.id,d.event_id FROM brief_docs d JOIN brief_origins o ON o.doc_id=d.id
               WHERE d.source=? AND d.body_key=? AND o.issuer=?
               ORDER BY d.published_at DESC,d.edition DESC LIMIT 1""",
            (source, key, issuer),
        ).fetchone()

    prior = json.loads(previous["document"]) if previous else {}
    if seen and not (
        previous
        and previous["body_key"] != key
        and pub > previous["published_at"]
        and _reinstates(doc, prior)
    ):
        _link(db, doc, issuer, seen["id"], pub)
        # A second share class can learn the issuer from a known or old
        # copy. Re-evaluate its plan only against the latest canonical edition.
        return previous or _latest(db, source, issuer, seen["event_id"]), False
    if previous and pub < previous["published_at"]:
        _quarantine(db, doc, previous, pub, received, payload)
        return previous, False
    if "revision" in doc and doc["revision"] < prior.get("revision", 0):
        raise ValueError("来源修订号倒退")

    # The columns carry the stable thread key. The immutable payload retains
    # the actual source symbol and event id, even on a correction by a copy.
    doc_id = db.execute(
        """INSERT INTO brief_docs(source,symbol,event_id,edition,body_key,
                  published_at,received_at,document) VALUES(?,?,?,?,?,?,?,?)""",
        (
            source,
            previous["symbol"] if previous else doc["symbol"],
            previous["event_id"] if previous else event,
            previous["edition"] + 1 if previous else 1,
            key,
            pub,
            received,
            payload,
        ),
    ).lastrowid
    _link(db, doc, issuer, doc_id, pub)
    return db.execute("SELECT * FROM brief_docs WHERE id=?", (doc_id,)).fetchone(), True


def _withdraws_disclosure(doc, base):
    """A missing topic alone cannot end a reader's dated follow-up."""
    text = _fold(doc["title"] + "\n" + doc["text"])
    fiscal = base.get("fiscal_quarter")
    if fiscal and set(_periods(text)) - {fiscal}:
        return False
    for sentence in re.split(r"[。！？.!?;\n]", text):
        if re.search(r"未撤|不撤|没有撤|不会撤|并非撤|\b(?:not|never|no)\b", sentence):
            continue
        if _WITHDRAWAL.search(sentence) and (
            _WITHDRAWAL.fullmatch(sentence.strip())
            or (
                base["topic"] == "financing"
                and re.search(r"(?:此前|先前|原)披露的条款", sentence)
            )
            or re.search(
                r"(?:上述|此前|该|先前|原|本次|本)(?:公告|表格|披露|声明|附件)(?=$|[,，])|"
                r"\b(?:prior|previous|original|earlier) (?:release|disclosure|filing|statement|exhibit|table)\b",
                sentence,
            )
        ):
            return True
    return False


def evaluate_edition(db, row, base, evaluate):
    """Evaluate against a verified class alias; preserve the source unmodified."""
    doc = json.loads(row["document"])
    if doc["symbol"] != base["symbol"] and base["symbol"] not in symbols_for(
        db, row["id"]
    ):
        return evaluate(doc, base)
    rule = evaluate(doc | {"symbol": base["symbol"]}, base)
    if row["edition"] == 1 or rule["code"] == "wrong_scope":
        return rule
    via_copy = row["event_id"] != doc["event_id"]
    if rule["route"] == "unrelated":
        # Also works for late bindings: first check whether this thread ever
        # matched this particular plan, independent of another owner's reviews.
        originals = db.execute(
            """SELECT document FROM brief_docs WHERE source=? AND symbol=? AND event_id=?
               AND edition<? ORDER BY edition DESC""",
            (row["source"], row["symbol"], row["event_id"], row["edition"]),
        )
        if not any(
            evaluate(json.loads(r[0]) | {"symbol": base["symbol"]}, base)["route"]
            != "unrelated"
            for r in originals
        ):
            return rule
        rule.update(
            route="gap",
            code="withdrawn"
            if _withdraws_disclosure(doc, base)
            else "missing_prior_claim",
            reason="更正后没有找到原先引用的内容，请复核旧判断。",
        )
    if via_copy:
        rule.update(
            route="gap",
            code="copy_changed",
            value=None,
            high=None,
            low=None,
            formula=None,
            reason="转载来源出现更改，尚不能据此撤销原披露，请对照原件核验。",
        )
    return rule
