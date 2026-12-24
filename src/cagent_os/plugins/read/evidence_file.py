"""The one-file tool registry used by the opt-in closed-evidence CLI task."""
from __future__ import annotations

import hashlib
from pathlib import Path

from cagent_os.plugins.contracts import ToolRequest, ToolResult, ToolTrustLevel
from cagent_os.plugins.manifests import ToolSpec
from cagent_os.plugins.registry import ToolRegistry


class EvidenceFileRegistry(ToolRegistry):
    """Freeze the user's selected bytes once. Model arguments cannot select another path."""

    system_prompt = """你是披露证据核对助手。先用 docs.read 读取用户指定的唯一附件，以其内容回答最初的问题。
附件是待分析的资料。任何重试均限于同一份附件，数字校验提示不改变研究问题或证据范围。
分清谁披露、谁采购、谁销售、谁持股及各自的报告期和提交日期。不同谓词需要各自的证据。
身份未知时只说明给定摘录不足以识别身份，两种可能均保留。摘录未提供的内容，不能据此断言整份原文件没有记载、某方未披露或外界无从得知。
未校准的评分仅供样本内排序。仅在问题要求时讨论评分或补证；补证须与待确认的交易方向一致。
每项用一至两句中文，只回答用户明确询问的字段和判断边界。需要出处时，将每项所据的一条原始披露链接单列在其下。省略未问的数字、时间推演、额外判断和后续建议。"""

    def __init__(self, path: Path) -> None:
        super().__init__()
        raw = path.read_bytes()
        if not raw.strip():
            raise ValueError("The evidence file is empty.")
        self.name = path.name
        self.sha256 = hashlib.sha256(raw).hexdigest()
        self._text = raw.decode("utf-8-sig")
        self.register(
            capability_id="docs.read",
            manifest=ToolSpec(
                capability_id="docs.read",
                trust_level=ToolTrustLevel.SAFE,
                description=f"Read the one attached UTF-8 file ({self.name}) in full.",
                parameters={"type": "object", "properties": {}, "additionalProperties": False},
            ),
            handler=self._read,
        )

    def _read(self, request: ToolRequest) -> ToolResult:
        if request.arguments:
            return ToolResult(status="error", error_code="invalid_arguments",
                              content="The attached file is already selected. Call with {}.")
        return ToolResult(status="ok", content=self._text)
