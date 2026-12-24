"""Tests use invented SEC-format metadata and text, never network or account state."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from cagent_os.llm.protocol import ChatMessage, ModelResponse, ToolCall
from cagent_os.research.brief_model import ApprovedBackend, analyze, prepare
from cagent_os.research.brief_rules import evaluate

DOC = {
    "title": "Synthetic test issuer",
    "url": "https://www.sec.gov/Archives/edgar/data/123/000000012325000001/dummy.htm",
    "symbol": "NASDAQ:DEMO",
    "source": "SEC EDGAR",
    "event_id": "sec:123:8-K:2.02:2025-02-11:99.1",
    "published_at": "2025-02-11T08:05:42Z",
    "occurred_at": "2025-02-11",
    "received_at": "2025-02-11T08:10:00Z",
    "raw_sha256": "a" * 64,
    "text": "Other data will not be sent.\nWe completed a financing in January.",
}
PLAN = {
    "symbol": "NASDAQ:DEMO",
    "confirmed_at": "2025-02-01T00:00:00Z",
    "topic": "financing",
    "thesis": "资金来源仍需确认，等融资落地公告。",
    "owner": "private-account",
    "holding": "private-lot",
    "notes": "private-notes",
}
DRAFT = {
    "effect": "counter",
    "reason": "公告显示融资已完成，对资金仍未落实的假设构成反证，但未确认客户验收。",
    "next_step": "核对融资成本、可用资金和后续客户验收文件。",
    "quote": DOC["text"].splitlines()[1],
}


@pytest.fixture
def case():
    rule = evaluate(DOC, PLAN)
    assert rule["route"] == "review"
    sent = prepare(DOC, PLAN, rule, approved=True)
    assert sent and "private-" not in str(sent) and "Other data" not in str(sent)
    return rule, sent, DRAFT | {"binding": sent["binding"], "model": "Codex SA"}


def test_draft_binds_one_line_without_mutating_rule_or_thesis(case):
    rule, sent, receipt = case
    before = deepcopy((DOC, PLAN, rule))
    draft = analyze(DOC, PLAN, rule, receipt=receipt, approved=True)
    assert draft["status"] == "draft" and draft["effect"] == "counter"
    assert draft["line"] == 2 and draft["quote"] == sent["source"]["quote"]
    assert draft["url"] == DOC["url"] and draft["via"] == "receipt"
    assert (DOC, PLAN, rule) == before and not (
        draft.keys() & {"route", "confirmed", "decision"}
    )
    retry = DOC | {"received_at": "2025-02-12T00:00:00Z"}
    assert analyze(retry, PLAN, rule, approved=True, receipt=receipt) == draft


@pytest.mark.parametrize(
    "update",
    [
        {
            "url": "https://www.sec.gov.example.org/Archives/edgar/data/1/000000012325000001/sample.htm"
        },
        {"url": DOC["url"] + "?other=extra"},
        {"url": DOC["url"].replace("https:", "http:")},
        {"source": "personal"},
        {"source": "fixture"},
        {"event_id": ""},
        {"published_at": "2025-02-11T08:05:42"},
        {"received_at": "2025-02-10T22:00:00Z"},
        {"as_of": "2025-02-11T08:06:00Z"},
        {"symbol": "NYSE:DEMO"},
    ],
)
def test_input_scope_blocks_dispatch(case, update):
    rule, sent, receipt = case
    backend = ApprovedBackend(Mock(), "offline", sent["binding"])
    d = DOC | update
    assert prepare(d, PLAN, rule, approved=True) is None
    assert analyze(d, PLAN, rule, approved=True, backend=backend)["status"] == "pending"
    assert analyze(d, PLAN, rule, approved=True, receipt=receipt)["status"] == "pending"
    backend.client.complete.assert_not_called()


def test_never_use_approval_from_payload_or_changed_baseline(case):
    rule, sent, receipt = case
    backend = ApprovedBackend(Mock(), "offline", sent["binding"])
    assert not prepare(DOC, PLAN | {"approved": True}, rule)
    assert analyze(DOC, PLAN, rule, receipt=receipt)["status"] == "pending"
    assert analyze(DOC, PLAN, rule, backend=backend)["status"] == "pending"
    assert analyze(DOC, PLAN, rule, approved=True)["status"] == "pending"
    for p, d in (
        (PLAN | {"thesis": "私人修改后的新假设"}, DOC),
        (PLAN | {"confirmed_at": "2025-02-11T08:05:42Z"}, DOC),
        (PLAN | {"threshold": "100"}, DOC),
        (PLAN | {"topic": "payment"}, DOC),
        (PLAN | {"thesis": ""}, DOC),
        (PLAN, DOC | {"text": DOC["text"] + "\nLater correction."}),
        (PLAN, DOC | {"raw_sha256": "b" * 64}),
        (PLAN, DOC | {"event_id": DOC["event_id"] + "-change"}),
    ):
        changed_rule = evaluate(d, p)
        assert (
            analyze(d, p, changed_rule, approved=True, receipt=receipt)["status"]
            == "pending"
        )
        assert (
            analyze(d, p, changed_rule, approved=True, backend=backend)["status"]
            == "pending"
        )
    backend.client.complete.assert_not_called()


def test_rule_must_be_reproducible(case):
    rule, _, receipt = case
    for override in (
        {"quote": "We completed a financing"},
        {"quote": "wrong"},
        {"line": 1},
        {"line": True},
        {"reason": "替换理由"},
        {"route": "quiet"},
        {"value": "88.8"},
    ):
        assert (
            analyze(DOC, PLAN, rule | override, approved=True, receipt=receipt)[
                "status"
            ]
            == "pending"
        )


@pytest.mark.parametrize(
    "change",
    [
        {"quote": "Conclusion not stated."},
        {"next_step": "立即卖出"},
        {"reason": "实际已交付８０％。"},
        {"reason": "客户增长三倍。"},
        {"reason": "买入"},
        {"effect": "alert"},
        {"binding": "b" * 64},
        {"decision": "改判"},
        {"next_step": " "},
        {"model": "unknown"},
    ],
)
def test_reject_bad_receipts(case, change):
    rule, _, receipt = case
    result = analyze(DOC, PLAN, rule, approved=True, receipt=receipt | change)
    assert (
        result["status"] == "pending"
        and result["effect"] is None
        and result["model"] is None
    )


def test_injected_model_uses_cagent_protocol_and_safe_failure(case):
    rule, sent, _ = case
    client = Mock()
    backend = ApprovedBackend(client, "offline", sent["binding"])
    answer = json.dumps(DRAFT)
    client.complete.return_value = ModelResponse(
        ChatMessage("assistant", answer), "stop"
    )
    draft = analyze(DOC, PLAN, rule, approved=True, backend=backend)
    assert draft["status"] == "draft" and draft["via"] == "backend"
    request = client.complete.call_args.args[0]
    assert request.tools == [] and len(request.messages) == 2
    assert json.loads(request.messages[-1].content) == sent
    for response in (
        ModelResponse(ChatMessage("assistant", answer), "length"),
        ModelResponse(
            ChatMessage("assistant", answer, tool_calls=[ToolCall("c", "send")]), "stop"
        ),
        ModelResponse(ChatMessage("assistant", "not json"), "stop"),
        ModelResponse(ChatMessage("user", answer), "stop"),
        ModelResponse(
            ChatMessage("assistant", json.dumps(DRAFT | {"quote": "fabricated"})),
            "stop",
        ),
        TimeoutError("private-test-connection-data"),
        RuntimeError("private-test-connection-data"),
    ):
        client.complete.side_effect = [response]
        pending = analyze(DOC, PLAN, rule, approved=True, backend=backend)
        assert pending["status"] == "pending" and "private" not in str(pending)
