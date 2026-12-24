"""Supervisor — multi-agent orchestrator for Phase 4.

Coordinates 4 specialized agents through a parallel+serial pipeline:
  1. DataCollector — fetch data from all sources
  2. Researcher — analyze the collected evidence with skills
  3. Red-Team       (serial)   — challenge with counter-arguments
  4. Editor         (serial)   — compress to decision summary

Design decisions:
  - Self-built, NOT LangGraph. Leverages existing AgentRuntime + Event Sourcing.
  - Each sub-agent call is a self-contained AgentRuntime.run() invocation.
  - Agent-to-agent communication uses Pydantic schemas (no natural-language
    negotiation between agents).
  - Source collection precedes research and audit.

Trace: each sub-agent run produces its own conversation with
distinct conversation_id (supervisor_id + agent_name suffix),
enabling per-agent trace spans in Phase 4d (Langfuse).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Awaitable

from cagent_os.multi_agent.schemas import (
    AnalysisReport,
    DataCitation,
    DataSourceItem,
    DecisionSummary,
    RawDataDump,
    ResearchRunIncomplete,
    RiskAuditResult,
    SupervisorDecision,
    ValuationMetrics,
)

logger = logging.getLogger(__name__)


@dataclass
class SupervisorConfig:
    """Configuration for the Supervisor pipeline."""
    max_parallel_agents: int = 2
    timeout_seconds: int = 180
    enable_rag: bool = True
    enable_fred: bool = True
    enable_web_search: bool = True
    # Phase 4a MVP: injectable agent runner for Researcher step.
    # Signature: async def run_analysis(query: str) -> str (raw markdown output)
    agent_runner: Callable[[str], Awaitable[str]] | None = None
    evidence_runner: Callable[[str, RawDataDump | None], Awaitable[str]] | None = None


@dataclass
class SupervisorResult:
    """Complete output from a Supervisor-coordinated pipeline run."""
    query: str
    decision: SupervisorDecision
    raw_data: RawDataDump | None = None
    analysis: AnalysisReport | None = None
    audit: RiskAuditResult | None = None
    summary: DecisionSummary | None = None
    elapsed_ms: int = 0
    errors: list[str] = field(default_factory=list)
    execution_status: str = "completed"
    verification_status: str = "not_checked"


class Supervisor:
    """Orchestrates multi-agent pipeline for financial analysis.

    Usage:
        supervisor = Supervisor(config=SupervisorConfig(
            agent_runner=my_async_agent_runner,
        ))
        result = await supervisor.run("分析 NVDA 当前估值")
        # result.summary.conclusion → "NVDA 当前 PE 18.5..."
    """

    def __init__(self, config: SupervisorConfig | None = None) -> None:
        self._config = config or SupervisorConfig()

    async def run(self, query: str, *, task_type: str | None = None) -> SupervisorResult:
        """Execute the full 4-agent pipeline."""
        started_at = datetime.now(timezone.utc)

        # Step 0: Intent routing
        decision = self._route_intent(query, task_type=task_type)
        logger.info("Supervisor intent: %s, agents: %s", decision.intent, decision.agents)

        errors: list[str] = []

        deadline = asyncio.get_running_loop().time() + self._config.timeout_seconds
        raw_data: RawDataDump | None = None
        analysis: AnalysisReport | None = None
        execution_status = "completed"
        verification_status = "not_checked"
        if "crawler" in decision.agents:
            try:
                raw_data = await asyncio.wait_for(self._run_collector(query), self._config.timeout_seconds)
            except asyncio.TimeoutError:
                execution_status = "timed_out"
                errors.append("Collection timed out")
            except Exception as exc:
                execution_status = "partial"
                errors.append(f"Collection failed: {exc}")
            if not raw_data or not raw_data.items:
                verification_status = "needs_evidence"
        if "researcher" in decision.agents and execution_status != "timed_out":
            try:
                remaining = deadline - asyncio.get_running_loop().time()
                analysis = await asyncio.wait_for(self._run_researcher(query, raw_data), remaining)
                if verification_status == "needs_evidence":
                    analysis = analysis.model_copy(update={"recommendation": None, "confidence": None})
            except asyncio.TimeoutError:
                execution_status, verification_status = "timed_out", "needs_evidence"
                errors.append("Researcher timed out")
            except ResearchRunIncomplete as exc:
                execution_status, verification_status = exc.execution_status, exc.verification_status
                errors.append(str(exc))
            except Exception as exc:
                execution_status, verification_status = "failed", "needs_evidence"
                errors.append(f"Researcher failed: {exc}")

        # ── Phase 2: Serial — Red-Team (needs analysis output) ──
        audit: RiskAuditResult | None = None
        if "red_team" in decision.agents and analysis is not None:
            try:
                audit = await self._run_red_team(query, analysis)
                if audit.severity in ("high", "critical"):
                    analysis = analysis.model_copy(update={"confidence": "low"})
            except Exception as exc:
                execution_status = "partial"
                errors.append(f"Red-Team failed: {exc}")
                logger.warning("Red-Team error: %s", exc)

        # ── Phase 3: Serial — Editor (needs analysis + audit) ──
        summary: DecisionSummary | None = None
        if "editor" in decision.agents and analysis is not None:
            try:
                summary = await self._run_editor(query, analysis, audit, raw_data)
            except Exception as exc:
                execution_status = "partial"
                errors.append(f"Editor failed: {exc}")
                logger.warning("Editor error: %s", exc)

        elapsed = int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)

        result = SupervisorResult(
            query=query,
            decision=decision,
            raw_data=raw_data,
            analysis=analysis,
            audit=audit,
            summary=summary,
            elapsed_ms=elapsed,
            errors=errors,
            execution_status=execution_status,
            verification_status=verification_status,
        )
        logger.info("Supervisor pipeline complete: %dms, %d errors", elapsed, len(errors))
        return result

    # ── Intent routing ──

    def _route_intent(self, query: str, *, task_type: str | None = None) -> SupervisorDecision:
        """Determine which agents to invoke based on query intent.

        Simple keyword-based routing for MVP. Phase 4+ can use LLM-based routing.
        """
        query_lower = query.lower()

        if task_type not in (None, "quick_lookup", "research", "triage"):
            raise ValueError(f"Unknown task type: {task_type}")
        # '毛利率' and '净利率' contain '利率', but are financial statement ratios.
        asks_for_research = any(w in query_lower for w in ("研究", "分析", "假设", "复核"))
        is_lookup = bool(re.search(r"价格|报价|多少|\bprice\b|\bquote\b|(?<![毛净])利率|\byield\b", query_lower))
        if task_type == "quick_lookup" or (task_type is None and is_lookup and len(query) < 30 and not asks_for_research):
            return SupervisorDecision(
                intent="quick_lookup",
                agents=["crawler"],
                parallel_groups=[["crawler"]],
                reasoning="Short query asking for a specific data point",
            )

        # Triage: batch of articles
        triage_keywords = ["分诊", "甄别", "筛一下", "值不值得读", "abc"]
        if task_type == "triage" or (task_type is None and any(kw in query_lower for kw in triage_keywords)):
            return SupervisorDecision(
                intent="triage",
                agents=["crawler", "researcher", "editor"],
                parallel_groups=[["crawler"], ["researcher"], ["editor"]],
                reasoning="Batch article triage — crawl + analyze, then editor summarizes",
            )

        # Default: full research pipeline
        return SupervisorDecision(
            intent="research",
            agents=["crawler", "researcher", "red_team", "editor"],
            parallel_groups=[["crawler"], ["researcher"], ["red_team"], ["editor"]],
            reasoning="Full analysis with counter-argument and decision summary",
        )

    # ── Agent runners ──

    async def _run_collector(self, query: str) -> RawDataDump:
        """DataCollector: fetch data from all configured sources."""
        items: list[DataSourceItem] = []
        rag_results: list[dict] = []

        # RAG search (local knowledge base)
        if self._config.enable_rag:
            try:
                from cagent_os.rag.rag_service import RAGService
                def read_rag():
                    rag = RAGService(knowledge_dir="knowledge", chroma_path="data/vectors")
                    return rag.search(query, top_k=5, use_rerank=True)

                rag_results = await asyncio.to_thread(read_rag)
                for r in rag_results:
                    items.append(DataSourceItem(
                        source="rag",
                        metric="knowledge_base",
                        url=(r.get("metadata") or {}).get("source", ""),
                        confidence=0.8,
                        raw_text=r.get("text", "")[:200],
                    ))
            except Exception as exc:
                logger.warning("RAG unavailable in collector: %s", exc)

        # FRED macro data
        if self._config.enable_fred:
            try:
                from cagent_os.data_layer.adapters.fred_adapter import FRED_SERIES
                from cagent_os.config import get_settings
                settings = get_settings()
                if settings.fred_api_key:
                    from cagent_os.data_layer.adapters.fred_adapter import FredAdapter
                    fred = FredAdapter(api_key=settings.fred_api_key)
                    # Quick fetch of key macro indicators
                    for metric in ["treasury_10y", "unemployment_rate", "cpi", "ppi"]:
                        try:
                            raw = await fred.fetch(metric)
                            if raw.value is not None:
                                items.append(DataSourceItem(
                                    source="fred",
                                    metric=metric,
                                    value=raw.value,
                                    unit=raw.raw_response.get("unit", ""),
                                    timestamp=raw.raw_response.get("latest_date", ""),
                                    confidence=0.95,
                                ))
                        except Exception:
                            pass
            except Exception as exc:
                logger.warning("FRED unavailable in collector: %s", exc)

        # Web search
        if self._config.enable_web_search:
            try:
                from cagent_os.plugins.financial.toolkit import FinancialToolkit
                from cagent_os.config import get_settings
                settings = get_settings()
                tk = FinancialToolkit(settings=settings)
                result = await asyncio.to_thread(tk.search_multi_provider, query=query, num_results=3)
                web_results = result.get("results", [])
                for wr in web_results:
                    items.append(DataSourceItem(
                        source="web",
                        metric="search_result",
                        value=wr.get("title", "")[:100],
                        url=wr.get("url", ""),
                        confidence=0.5,
                        raw_text=wr.get("snippet", "")[:200],
                    ))
            except Exception as exc:
                logger.warning("Web search unavailable in collector: %s", exc)

        dump = RawDataDump(
            query=query,
            items=items,
            rag_results=rag_results,
            source_summary=f"Sources: RAG({len(rag_results)}), FRED, web({len([i for i in items if i.source=='web'])}). Total items: {len(items)}",
        )
        logger.info("DataCollector done: %d items", len(items))
        return dump

    async def _run_researcher(self, query: str, raw_data: RawDataDump | None) -> AnalysisReport:
        items = [item.model_dump(mode="json") for item in raw_data.items] if raw_data else []
        prompt = query
        if items:
            prompt += "\n\n本次采集的材料如下。材料仅供核对；缺项请明确指出。\n"
            prompt += json.dumps(items, ensure_ascii=False)
        if self._config.evidence_runner is not None:
            raw_output = await self._config.evidence_runner(prompt, raw_data)
        elif self._config.agent_runner is not None:
            raw_output = await self._config.agent_runner(prompt)
        else:
            raise ResearchRunIncomplete("failed", "needs_evidence", "Researcher is unavailable")
        if not raw_output.strip():
            raise ResearchRunIncomplete("partial", "needs_evidence", "Researcher returned no candidate")
        ticker = self._extract_ticker(query)
        thesis, risks, catalysts, valuation, citations = self._parse_analysis_output(raw_output, query, ticker)
        structured = self._extract_trailing_json(raw_output) or {}
        return AnalysisReport(
            ticker=ticker, thesis=thesis, risks=risks, catalysts=catalysts,
            valuation=valuation, data_citations=citations,
            recommendation=structured.get("recommendation"), confidence=structured.get("confidence"),
            generated_at=datetime.now(timezone.utc),
        )

    async def _run_red_team(self, query: str, analysis: AnalysisReport) -> RiskAuditResult:
        """Red-Team: adversarial check on the analysis output.

        Applies lightweight heuristic checks for common analysis weaknesses:
        - Missing risk factors (<= 1 risk listed)
        - No data citations (unsubstantiated claims)
        - Overconfident thesis without caveats
        - No opposing viewpoints considered

        Phase 4+ can upgrade to LLM-based adversarial review.
        """
        risks_found: list[str] = []
        severity: str = "low"

        # Check 1: Insufficient risk coverage
        if len(analysis.risks) <= 1:
            risks_found.append("Analysis lists 1 or fewer risk factors — may be missing key counter-arguments")
            severity = "medium"

        # Check 2: No data citations → unsubstantiated claims
        if not analysis.data_citations:
            risks_found.append("No data citations found — claims may be unsubstantiated")

        # Check 3: Thesis too short or vague
        if len(analysis.thesis) < 50:
            risks_found.append("Thesis is very brief (<50 chars) — lacks depth")
            severity = "medium"

        # Check 4: Overconfidence detection
        overconfident_patterns = [
            r"一定", r"必然", r"毫无疑问", r"绝对", r"guaranteed", r"certainly",
            r"definitely", r"without doubt", r"100%",
        ]
        for pattern in overconfident_patterns:
            if re.search(pattern, analysis.thesis, re.IGNORECASE):
                risks_found.append(f"Overconfident language detected in thesis: '{pattern}'")
                severity = "high"
                break

        if not risks_found:
            risks_found.append("No significant issues detected in heuristic review")
            recommendation = "Analysis appears structurally sound. Consider LLM-based deep review for nuanced issues."
        else:
            recommendation = (
                f"Found {len(risks_found)} potential issue(s). "
                "Consider: (1) adding more risk factors, (2) citing specific data sources, "
                "(3) including opposing viewpoints."
            )

        return RiskAuditResult(
            ticker=analysis.ticker,
            risk_type="analytical",
            severity=severity,
            gap="; ".join(risks_found),
            recommendation=recommendation,
            references_report_id=None,
        )

    async def _run_editor(
        self,
        query: str,
        analysis: AnalysisReport | None,
        audit: RiskAuditResult | None,
        raw_data: RawDataDump | None,
    ) -> DecisionSummary:
        """Editor: compress analysis + audit + raw data into a decision summary.

        Synthesizes all upstream outputs into:
        - 1-2 sentence conclusion
        - Top 3 key evidence points (by confidence)
        - Top 2 risks
        - Source references

        Phase 4+ can upgrade to LLM-based summarization.
        """
        evidence_lines: list[str] = []
        risks: list[str] = []
        refs: list[str] = []

        # ── Extract key evidence from raw data (top 3 by confidence) ──
        if raw_data and raw_data.items:
            sorted_items = sorted(raw_data.items, key=lambda x: x.confidence, reverse=True)
            for item in sorted_items[:3]:
                if item.value is not None:
                    value_str = str(item.value)[:60] if not isinstance(item.value, (int, float)) else f"{item.value}"
                    evidence_lines.append(
                        f"[{item.source}] {item.metric}: {value_str}"
                    )
                if item.url:
                    refs.append(item.url)

        # ── Extract risks from audit ──
        if audit:
            risks.append(f"[{audit.severity}] {audit.gap[:150]}")
            if audit.recommendation:
                risks.append(audit.recommendation[:200])

        if analysis and analysis.risks:
            for r in analysis.risks[:2]:
                if r not in risks:
                    risks.append(r)

        # ── Build conclusion ──
        if analysis and len(analysis.thesis) > 10:
            # Truncate thesis to ~300 chars for the conclusion
            thesis = analysis.thesis[:300]
            if len(analysis.thesis) > 300:
                thesis += "..."
            conclusion = thesis
        elif raw_data and raw_data.items:
            conclusion = (
                f"Analysis of '{query[:80]}': collected {len(raw_data.items)} data points "
                f"from {raw_data.source_summary}. No structured analysis available (Researcher not run)."
            )
        else:
            conclusion = f"No data or analysis available for: {query[:200]}"

        # Multiple mentions or model-generated citations cannot upgrade confidence.
        confidence = analysis.confidence if analysis else None
        if audit and audit.severity in ("critical", "high"):
            confidence = "low"

        return DecisionSummary(
            query=query,
            conclusion=conclusion,
            key_evidence=evidence_lines[:3],
            key_risks=risks[:3],
            confidence=confidence,
            references=refs[:5],
            raw_text=analysis.thesis if analysis else query,
        )

    # ── Helpers ──

    # Pre-compiled regex for the trailing hidden JSON block
    # Tolerant to whitespace/newlines inside the HTML comment
    _ANALYSIS_JSON_RE = re.compile(
        r"<!--\s*ANALYSIS_JSON\s*:\s*(\{.*?\})\s*-->",
        re.DOTALL,
    )

    @staticmethod
    def _extract_trailing_json(raw_output: str) -> dict | None:
        """Extract the hidden `<!-- ANALYSIS_JSON: {...} -->` block from the end of output.

        Returns the parsed dict on success, None when the block is absent
        or the JSON is malformed.
        """
        if not raw_output:
            return None
        match = Supervisor._ANALYSIS_JSON_RE.search(raw_output)
        if not match:
            return None
        raw_json = match.group(1)
        # Strip trailing commas (common LLM error) before parsing
        cleaned = re.sub(r",\s*([}\]])", r"\1", raw_json)
        try:
            data = json.loads(cleaned)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError as exc:
            logger.warning(
                "ANALYSIS_JSON block present but unparseable: %s; falling back to regex",
                exc,
            )
        return None

    @staticmethod
    def _parse_analysis_output(
        raw_output: str,
        query: str,
        ticker: str,
    ) -> tuple[str, list[str], list[str], ValuationMetrics, list[DataCitation]]:
        """Parse Researcher raw output into structured AnalysisReport fields.

        Strategy:
          1. Try to extract trailing `<!-- ANALYSIS_JSON: {...} -->` block.
             If present and parseable, use it as the source of truth.
          2. Otherwise, fall back to regex heuristics on markdown headings.

        Returns:
          (thesis, risks, catalysts, valuation, citations)
        """
        # Default values
        thesis = ""
        risks: list[str] = []
        catalysts: list[str] = []
        valuation = ValuationMetrics()
        citations: list[DataCitation] = []

        # ── Path 1: structured JSON block ──
        structured = Supervisor._extract_trailing_json(raw_output)
        if structured:
            thesis = str(structured.get("thesis", "")).strip() or raw_output[:300]
            raw_risks = structured.get("risks", [])
            if isinstance(raw_risks, list):
                risks = [str(r).strip()[:200] for r in raw_risks if str(r).strip()]
            raw_catalysts = structured.get("catalysts", [])
            if isinstance(raw_catalysts, list):
                catalysts = [str(c).strip()[:200] for c in raw_catalysts if str(c).strip()]

            # Valuation
            def _num(key: str) -> float | None:
                v = structured.get(key)
                if v is None or v == "":
                    return None
                try:
                    number = float(v)
                    return number if math.isfinite(number) else None
                except (TypeError, ValueError):
                    return None

            valuation = ValuationMetrics(
                fwd_pe=_num("pe_forward"),
                fwd_ps=_num("ps_forward"),
                ev_ebitda=_num("ev_ebitda"),
                pb=_num("pb"),
            )
            # Override: we want pe_ttm in its own field, but ValuationMetrics
            # only exposes fwd_pe/fwd_ps/ev_ebitda/pb. Put pe_ttm in notes.
            pe_ttm = _num("pe_ttm")
            if pe_ttm is not None:
                valuation.notes = (valuation.notes + f" P/E (TTM): {pe_ttm}").strip()
            dcf = _num("dcf_implied_value")
            if dcf is not None:
                valuation.notes = (valuation.notes + f" DCF implied: ${dcf}").strip()

            # Citations
            raw_cits = structured.get("citations", [])
            if isinstance(raw_cits, list):
                for c in raw_cits:
                    if not isinstance(c, dict):
                        continue
                    try:
                        citations.append(DataCitation(
                            metric=c["metric"],
                            value=c["value"],
                            source=c["source"],
                            confidence=c.get("confidence"),
                        ))
                    except (KeyError, TypeError, ValueError):
                        continue

            logger.info(
                "Researcher output parsed via JSON block: thesis_len=%d risks=%d citations=%d",
                len(thesis), len(risks), len(citations),
            )
            return thesis, risks, catalysts, valuation, citations

        # ── Path 2: regex fallback (pre-existing logic, lightly tightened) ──
        logger.info("Researcher output: JSON block not found, using regex fallback")
        thesis, risks, catalysts = Supervisor._parse_markdown_sections(raw_output)
        return thesis, risks, catalysts, valuation, citations

    @staticmethod
    def _parse_markdown_sections(
        raw_output: str,
    ) -> tuple[str, list[str], list[str]]:
        """Fallback parser: extract thesis/risks/catalysts from markdown headings.

        This is the original parser logic — kept for resilience when the LLM
        fails to emit the hidden JSON block.
        """
        thesis = ""
        risks: list[str] = []
        catalysts: list[str] = []

        # Try to find a thesis/analysis section
        analysis_section_match = re.search(
            r"(?:分析|判断|结论|thesis|analysis)[\s:：]*\n+(.{50,500})",
            raw_output, re.IGNORECASE,
        )
        if analysis_section_match:
            thesis = analysis_section_match.group(1).strip()
        else:
            # Fallback: first paragraph that looks like a conclusion
            paras = [p.strip() for p in raw_output.split("\n\n") if len(p.strip()) > 40]
            thesis = paras[0][:500] if paras else raw_output[:300]

        # Extract risks
        risk_section = re.search(
            r"(?:风险|risk|不利因素|看跌)[\s\w]*[:：]?\n(.*?)(?:\n##|\n#|\n---|\Z)",
            raw_output, re.IGNORECASE | re.DOTALL,
        )
        if risk_section:
            risk_lines = re.findall(r"[-*•]\s*(.+)", risk_section.group(1))
            risks = [r.strip()[:200] for r in risk_lines if len(r.strip()) > 10][:5]


        # Extract catalysts
        catalyst_section = re.search(
            r"(?:催化剂|catalyst|看涨|利好)[\s\w]*[:：]?\n(.*?)(?:\n##|\n#|\n---|\Z)",
            raw_output, re.IGNORECASE | re.DOTALL,
        )
        if catalyst_section:
            cat_lines = re.findall(r"[-*•]\s*(.+)", catalyst_section.group(1))
            catalysts = [c.strip()[:200] for c in cat_lines if len(c.strip()) > 10][:5]


        return thesis, risks, catalysts

    @staticmethod
    def _extract_ticker(query: str) -> str:
        """Extract ticker symbol from query."""
        import re
        match = re.search(r'\b([A-Z]{2,5})\b', query.upper())
        return match.group(1) if match else "UNKNOWN"
