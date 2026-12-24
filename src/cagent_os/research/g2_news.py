"""Owner-filtered, point-in-time event clustering and local paragraph retrieval."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta

from .active_brief import stamp
from .contracts import fingerprint
from .g2_daily_feed import FeedSocial, archive
from .g2_news_sources import Sources, _append, check_owner, clean, validate
from .portfolio import canonical_body, canonical_instrument
from .store import Conflict, NotFound

# These are mention candidates, never a substitute for an explicit task/lot link.
_ALIASES = {
    "NASDAQ:MU": ("美光", "micron", "mu"),
    "NASDAQ:NVDA": ("英伟达", "nvidia", "nvda"),
    "NASDAQ:AMD": ("超微半导体", "advanced micro devices", "amd"),
    "NASDAQ:CRWV": ("coreweave", "crwv"),
    "NASDAQ:SOXX": ("soxx",),
    "NASDAQ:QQQ": ("qqq",),
    "NYSE:SPY": ("spy",),
    "OKX:BTC-USDT": ("比特币", "bitcoin", "btc"),
    "OKX:ETH-USDT": ("以太坊", "ethereum", "eth"),
}
_TOPICS = {
    "利率与货币政策": r"美联储|(?<![毛净盈赢获纯红])利率|降息|加息|fomc|federal reserve|monetary policy",
    "业绩与指引": r"财报|业绩|指引|营收|收入|利润|毛利|净利|earnings|financial results|guidance|revenue|gross margin|net margin",
    "订单与交付": r"订单|交付|出货|验收|orders?\b|shipments?|deliver(?:y|ies)",
    "融资与资本开支": r"融资|资本开支|资本支出|capex|financing|debt|capital expenditure",
    "供应与产能": r"产能|供给|供应|库存|hbm|supply|capacity|inventory",
    "监管与限制": r"管制|制裁|监管|禁令|export control|regulat|sanction",
    "产品与合作": r"产品|发布|合作|launch|partner|introduc|unveil",
}
_OTHER = "其他动态"
_WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")


def _fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _mentions(text):
    text = _fold(text)
    symbols = {
        s.upper() for s in re.findall(
            r"(?<![a-z0-9])(?:nasdaq|nyse|amex|okx):[a-z0-9]+(?:[.-][a-z0-9]+)*", text
        )
    }
    for symbol, aliases in _ALIASES.items():
        for name in aliases:
            if not name.isascii():
                match = name in text
            else:
                match = re.search(r"(?<![a-z0-9_:])" + re.escape(name) + r"(?![a-z0-9_-])", text)
            if match:
                symbols.add(symbol)
                break
    return symbols


def _topic(title, text):
    for part in (title, text[:2000]):
        for topic, pattern in _TOPICS.items():
            if re.search(pattern, part, re.IGNORECASE):
                return topic
    return _OTHER


def _terms(value):
    terms = set()
    for token in _WORDS.findall(_fold(value)):
        if token.isascii() or len(token) == 1:
            terms.add(token)
        else:
            terms.update(token[i:i + 2] for i in range(len(token) - 1))
    return terms


def _prepare(owner, item):
    text = clean(item["text"])
    title = canonical_body(item["title"])
    thread = item.get("thread", (item["source"], item["locator"]))
    inferred = _mentions(title + "\n" + text) - set(item["instruments"])
    instruments = sorted(set(item["instruments"]) | inferred)
    # Private editions can have the same source and locator under different owners.
    key = {"owner": owner, "thread": thread, "revision": item["revision"]}
    content = fingerprint({"text": item["text"]})
    return {
        "id": fingerprint(key | {"content": content}),
        "origin_id": item.get("id"),
        "source": item["source"],
        "kind": item["kind"],
        "synthetic": item["kind"] == "synthetic",
        "title": title,
        "locator": item["locator"],
        "url": item["url"],
        "published_at": item["published_at"],
        "received_at": item["received_at"],
        "available_at": item["received_at"],
        "revision": item["revision"],
        "instruments": instruments,
        "inferred_instruments": sorted(inferred),
        "task_ids": item.get("task_ids", []),
        "topic": _topic(title, text),
        "duplicates": [],
        "text": text,
        "original": item["text"],
        "thread": thread,
        "fingerprint": content,
        "parser": "g2-1",
        "is_latest": True,
    }


def _passage(doc, terms):
    # Paragraphs are 1-based lines of the reproducible plain-text projection.
    lines = doc["text"].split("\n")
    if terms:
        scored = ((len(terms & _terms(line)), -i) for i, line in enumerate(lines))
        score, index = max(scored)
        index = -index
    else:
        score, index = 0, 0
    line = lines[index]
    offset = 0
    if len(line) > 220 and score:
        folded = _fold(line)
        pos = min((folded.index(t) for t in terms if t in folded), default=0)
        offset = max(0, min(pos - 60, len(line) - 220))
    return score, {
        "paragraph": index + 1,
        "excerpt": line[offset:offset + 220],
        "offset": offset,
        "excerpt_truncated": len(line) > 220,
    }


def _evidence(doc, terms=frozenset()):
    default_passage = not terms and doc["kind"] == "sec"
    if default_passage:
        terms = _terms("revenue earnings income results quarter guidance 业绩 营收 指引")
    score, passage = _passage(doc, terms)
    meta = {k: v for k, v in doc.items() if k not in {"text", "original", "thread"}}
    return (0 if default_passage else score), meta | passage


def _copy_key(row):
    return row["synthetic"], canonical_body(row["text"]).casefold() or row["id"]


def _versions(owner, items):
    docs = {}
    threads = defaultdict(list)
    for item in items:
        doc = _prepare(owner, item)
        if doc["id"] in docs:
            continue
        docs[doc["id"]] = doc
        threads[doc["thread"]].append(doc)
    latest = []
    corrected = defaultdict(list)
    for versions in threads.values():
        versions.sort(key=lambda d: d["revision"])
        previous = None
        for row in versions:
            row["is_latest"] = row is versions[-1]
            row["replaces_id"] = previous
            previous = row["id"]
            if not row["is_latest"]:
                corrected[_copy_key(row)].append((row, versions[-1]))
        latest.append(versions[-1])
    return docs, latest, corrected


def _deduplicate(latest, corrected, *, symbol=None):
    copies = defaultdict(list)
    for doc in latest:
        copies[_copy_key(doc)].append(doc)
    unique = []
    for key, group in copies.items():
        # A stale private repost must not revive a corrected disclosure. An
        # edit to a private copy can never supersede a public source.
        for row in group:
            if row["url"] or row["revision"] > 1:
                continue
            for prior, update in corrected.get(key, []):
                # The same boilerplate can occur in two issuers' filings.
                # A correction shadows copies of the original issuer only.
                if symbol and symbol not in prior["instruments"]:
                    continue
                if (row["instruments"] and prior["instruments"]
                        and set(row["instruments"]).isdisjoint(prior["instruments"])):
                    continue
                if row["published_at"] and row["published_at"] > update["received_at"]:
                    continue
                row["superseded_by"] = update["id"]
                row["is_latest"] = False
                break
        group = [d for d in group if "superseded_by" not in d]
        if not group:
            continue
        # Keep the public original in preference to a quoted or republished copy.
        group.sort(key=lambda d: (not d["url"], d["received_at"], d["id"]))
        # Official stories can use identical boilerplate summaries. Their
        # distinct headlines are evidence of different releases.
        originals = {}
        for row in group:
            headline = _fold(row["title"])
            if not originals or (row["url"] and headline not in originals):
                originals[headline] = row
                unique.append(row)
            else:
                origin = originals.get(headline, group[0])
                origin["duplicates"].append({
                    k: row[k] for k in ("id", "source", "locator", "revision", "published_at")
                })
    unique.sort(key=lambda d: (d["available_at"], d["published_at"] or "", d["id"]), reverse=True)
    return unique


def _editions(owner, items):
    docs, latest, corrected = _versions(owner, items)
    return docs, _deduplicate(latest, corrected)


def _clusters(unique):
    groups = defaultdict(list)
    for row in unique:
        day = row["published_at"] or row["received_at"]
        key = {
            "synthetic": row["synthetic"],
            "public_time_known": row["published_at"] is not None,
            "day": day[:10],
            "instruments": row["instruments"],
            "topic": row["topic"],
        }
        if row["topic"] == _OTHER or not row["instruments"] or (row["kind"] == "ir" and row["url"]):
            key["title"] = _fold(row["title"])
        row["event_id"] = fingerprint(key)
        groups[row["event_id"]].append(row)
    return groups


def _snapshot(owner, docs, checks, at, limit, *, include_feed=False):
    editions, unique = _editions(owner, docs)
    groups = _clusters(unique)
    events = []
    for key, rows in groups.items():
        if len(events) >= limit:
            break
        lead = rows[0]
        events.append({
            "id": key, "title": lead["title"], "topic": lead["topic"],
            "instruments": lead["instruments"], "synthetic": lead["synthetic"],
            "published_at": lead["published_at"], "available_at": lead["available_at"],
            "evidence": [_evidence(row)[1] for row in rows],
        })
    result = {
        "as_of": at,
        "events": events,
        "truncated": len(events) < len(groups),
        "sources": checks,
        "counts": {
            "events": len(groups),
            "evidence": len(unique),
            "duplicates": sum(len(d["duplicates"]) for d in unique)
                          + sum("superseded_by" in d for d in editions.values()),
            "revisions": sum(
                not d["is_latest"] and "superseded_by" not in d for d in editions.values()
            ),
        },
    }
    if include_feed:
        excerpts = {d["id"]: d for event in events for d in event["evidence"]}
        result["feed"] = archive(
            unique, editions, lambda doc: excerpts.get(doc["id"]) or _evidence(doc)[1]
        )
    return result, editions


def _document(doc):
    return _evidence(doc)[1] | {"text": doc["text"], "original": doc["original"]}


class News(Sources):
    """Never send private evidence or search terms to an external model or index."""

    @staticmethod
    def capture_social(db, owner, cmd: FeedSocial, now):
        """Use the authorized file archive and the caller's receipt transaction."""
        check_owner(owner)
        at = stamp(now)
        item = validate({
            "kind": "social", "source": cmd.source, "locator": cmd.locator,
            "title": cmd.title, "text": cmd.text, "instruments": [cmd.instrument],
        }, at)
        try:
            added = _append(db, owner, item, at)
        except ValueError as exc:
            raise Conflict("该来源和位置已有不同内容，请核对原帖或按修订版归档") from exc
        if not added:
            # Formatting-only duplicates keep the exact first text and its ID.
            row = db.execute(
                """SELECT revision,received_at,payload FROM g2_news_materials
                   WHERE owner=? AND source=? AND locator=? ORDER BY revision DESC LIMIT 1""",
                (owner, item["source"], item["locator"]),
            ).fetchone()
            if row["revision"] > 1 or row["received_at"] > at:
                raise Conflict("这条社媒材料已有更新，请核对最新版本")
            item = json.loads(row["payload"])
            at = row["received_at"]
        doc = _prepare(owner, item | {"received_at": at})
        return {"document_id": doc["id"], "duplicate": not added}

    def snapshot(self, owner, now, *, limit=60, include_feed=False):
        at = stamp(now)
        items, checks = self._materials(owner, at)
        return _snapshot(owner, items, checks, at, limit, include_feed=include_feed)[0]

    def review_documents(self, owner, symbols, close, *, demo=None):
        """Resolve visible revisions once. A display feed is not a review corpus."""
        at = stamp(close)
        scoped = {symbol: [] for symbol in symbols}
        if not scoped:
            return scoped
        if demo is None:
            items, _ = self._materials(owner, at)
        else:
            check_owner(owner)
            items = [validate(row, at, preview=True) | {"received_at": at} for row in demo]
        _, latest, corrected = _versions(owner, items)
        # Apply revisions BEFORE filtering, so removing a ticker in a correction
        # cannot resurrect that ticker's old story. Then deduplicate WITHIN each
        # ticker: an unrelated copy (or a note without a publication time)
        # must not hide the actual filing or enter its duplicate list.
        for doc in latest:
            if not doc["published_at"] or doc["synthetic"] != (demo is not None):
                continue
            published = datetime.fromisoformat(doc["published_at"])
            received = datetime.fromisoformat(doc["received_at"])
            available = datetime.fromisoformat(doc["available_at"])
            if not close - timedelta(days=30) <= published <= received <= available <= close:
                continue
            for symbol in scoped.keys() & set(doc["instruments"]):
                # Dedupe and event clustering annotate documents in place.
                scoped[symbol].append(dict(doc, duplicates=[]))
        for symbol, docs in scoped.items():
            scoped[symbol] = _deduplicate(docs, corrected, symbol=symbol)
            _clusters(scoped[symbol])
        return scoped

    def search(self, owner, query, now, *, instrument=None, limit=12):
        at = stamp(now)
        if not 1 <= limit <= 100 or len(query) > 500:
            raise ValueError("检索范围超出限制")
        items, checks = self._materials(owner, at)
        _, unique = _editions(owner, items)
        _clusters(unique)
        terms, entities = _terms(query), _mentions(query)
        hits = []
        for doc in unique:
            if instrument and canonical_instrument(instrument) not in doc["instruments"]:
                continue
            body, hit = _evidence(doc, terms)
            title = len(terms & _terms(doc["title"]))
            topic = len(terms & _terms(doc["topic"]))
            entity = len(entities.intersection(doc["instruments"]))
            score = 3 * title + 2 * body + topic + 2 * entity
            if score or not query.strip():
                hits.append(hit | {"score": score})
        hits.sort(key=lambda d: d["score"], reverse=True)
        return {
            "hits": hits[:limit], "truncated": len(hits) > limit,
            "as_of": at, "sources": checks,
        }

    def document(self, owner, doc_id, now):
        items, _ = self._materials(owner, stamp(now))
        editions, _ = _editions(owner, items)
        if doc_id not in editions:
            raise NotFound("未找到此时点可见的材料版本")
        return _document(editions[doc_id])

    def preview(self, owner, rows, now):
        """Run the same parser on synthetic inputs without reading or changing the archive."""
        check_owner(owner)
        at = stamp(now)
        items = [validate(row, at, preview=True) | {"received_at": at} for row in rows]
        result, docs = _snapshot(owner, items, [], at, 60)
        result["documents"] = {key: _document(doc) for key, doc in docs.items()}
        return result
