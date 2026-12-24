"""Validate pasted simulated reports. Identity and receipt time come from the service."""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BeforeValidator,
    PlainSerializer,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from .contracts import Identifier, Instant, Record
from .notebook import EventID, Note, Operation

_LIMIT = 256
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,12})?")
_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def _amount(value) -> Decimal:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        raise ValueError("请用非负十进制字符串，整数至多 16 位，小数至多 12 位")
    return Decimal(value)


def _plain(value: Decimal) -> str:
    # Preserve tiny amounts through JSON replay, and give 4 and 4.00 one spelling.
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


Amount = Annotated[
    Decimal, BeforeValidator(_amount), PlainSerializer(_plain, when_used="json")
]
Kind = Literal[
    "intent",
    "self_report",
    "timeout",
    "order",
    "fill",
    "cancel",
    "reject",
    "expire",
    "balance",
    "outcome",
]
_REQUIRED = {
    "intent": {"note"},
    "self_report": {"note"},
    "timeout": {"note"},
    "order": {"side", "qty"},
    "fill": {"order_id", "qty", "price"},
    "cancel": {"order_id"},
    "reject": {"order_id"},
    "expire": {"order_id"},
    "balance": {"qty"},
    "outcome": set(),
}
_PRICES = {"price", "low", "benchmark_price"}
_OPTIONAL = {
    "order": {"price", "expires_at"},
    "fill": {"fee"},
    "cancel": {"qty"},
    "reject": {"qty"},
    "expire": {"qty"},
    "outcome": _PRICES | {"benchmark_cost"},
}


class Event(Record):
    kind: Kind
    event_id: Identifier
    at: Instant
    note: Note | None = None
    replaces: Identifier | None = None
    side: Literal["buy", "sell"] | None = None
    order_id: Identifier | None = None
    qty: Amount | None = None
    price: Amount | None = None
    fee: Amount | None = None
    expires_at: Instant | None = None
    low: Amount | None = None
    benchmark_price: Amount | None = None
    benchmark_cost: Amount | None = None

    @field_validator("at", "expires_at", mode="before")
    @classmethod
    def timestamp(cls, value):
        # AwareDatetime alone also accepts numeric Unix timestamps.
        if value is None or isinstance(value, datetime):
            return value
        if not isinstance(value, str) or not _STAMP.fullmatch(value):
            raise ValueError("请填写带时区的日期时间")
        return value

    @field_validator("*", mode="before")
    @classmethod
    def blank(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def check(self):
        supplied = {k for k in self.model_fields_set if getattr(self, k) is not None}
        required = _REQUIRED[self.kind]
        optional = _OPTIONAL.get(self.kind, set())
        common = {"kind", "event_id", "at", "note", "replaces"}
        if missing := required - supplied:
            raise ValueError(f"{self.kind} 缺少 {', '.join(sorted(missing))}")
        if extra := supplied - common - required - optional:
            raise ValueError(f"{self.kind} 不接受 {', '.join(sorted(extra))}")
        if self.kind == "outcome" and not supplied & _PRICES:
            raise ValueError("请至少填写期末价、等待期最低价或基准期末价中的一项")
        if self.qty == 0 and self.kind != "balance":
            raise ValueError("只有已核余量可以填零数量")
        if 0 in (self.price, self.low, self.benchmark_price):
            raise ValueError("价格必须大于零")
        if self.expires_at is not None and self.expires_at <= self.at:
            raise ValueError("失效时间必须晚于委托时间")
        if self.kind == "order" and self.replaces:
            raise ValueError("委托不可替换，请保留原委托号")
        if self.event_id == self.replaces:
            raise ValueError("更正请使用新的回报编号")
        return self


class Batch(Operation):
    plan: EventID
    revision: EventID
    account: Identifier
    venue: Identifier
    format: Literal["manual", "csv", "json"]
    content: Annotated[
        str,
        StringConstraints(
            strict=True, strip_whitespace=False, min_length=1, max_length=262144
        ),
    ]


def _object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("JSON 字段重复")
    return row


def _rows(batch: Batch):
    content = batch.content.removeprefix("\ufeff")
    if batch.format == "csv":
        reader = csv.reader(io.StringIO(content, newline=""), strict=True)
        names = next(reader, [])
        if (
            not names
            or len(names) != len(set(names))
            or set(names) - Event.model_fields.keys()
        ):
            raise ValueError("请检查 CSV 表头是否缺失、重复或含未知字段")
        for row in reader:
            if not row:
                continue
            if len(row) != len(names):
                raise ValueError(f"CSV 第 {reader.line_num} 行列数与表头不符")
            yield dict(zip(names, row))
    else:
        data = json.loads(content, object_pairs_hook=_object)
        if batch.format == "manual":
            if not isinstance(data, dict):
                raise ValueError("手工录入每次仅接受一个事件对象")
            yield data
        elif isinstance(data, list):
            yield from data
        else:
            raise ValueError("JSON 文件须为事件数组")


def parse(batch: Batch) -> list[Event]:
    """Return the whole batch in input order. The ledger checks IDs against history."""
    events = []
    try:
        for index, row in enumerate(_rows(batch), 1):
            if index > _LIMIT:
                raise ValueError(f"每次至多导入 {_LIMIT} 条模拟记录")
            if not isinstance(row, dict) or row.keys() - Event.model_fields.keys():
                raise ValueError(f"第 {index} 条须为事件对象且不得有未知字段")
            try:
                events.append(Event.model_validate(row))
            except ValidationError as exc:
                error = exc.errors(include_input=False)[0]
                field = ".".join(error["loc"])
                reason = error.get("ctx", {}).get("error", "字段缺失或格式有误")
                raise ValueError(f"第 {index} 条 {field} {reason}") from None
    except (json.JSONDecodeError, csv.Error, RecursionError, OverflowError):
        raise ValueError("请检查模拟记录的文件格式和时间范围") from None
    if not events:
        raise ValueError("请至少提交一条模拟记录")
    return events
