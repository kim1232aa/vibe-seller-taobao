"""Structured LLM output validation and targeted local repair.

Ported conceptually from tiktok-workbench (``validator.go``, ``stage3.go``,
``service.go``, ``stage3-repair-v1.md``): extracts JSON safely (never
promoting example JSON inside refusal prose), validates schema and domain
rules, builds localized repair prompts preserving valid fields, and runs an
async caller-injected repair loop with per-attempt checkpoint reports.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
import inspect
import json
import math
import re
import time
from typing import Any, Literal, Protocol

FieldType = Literal['str', 'int', 'float', 'number', 'bool', 'list', 'dict', 'any']
AsyncModelFn = Callable[[str], Awaitable[str]]
AttemptHook = Callable[['RepairAttempt'], Awaitable[None] | None]

_MAX_PREAMBLE_CHARS, _MAX_PREAMBLE_LINES, _MAX_FAILED_CHARS = 240, 4, 16000
_IDENTITY_PREFIX_RE = re.compile(
    r'^(?:Gemini\s+is\s+developed\s+by\s+Google|I[\'\u2019]?m\s+Gemini,?\s+developed\s+by\s+Google|I\s+am\s+Gemini,?\s+developed\s+by\s+Google)[.!?:。！？：]?(?=\s|$|\{|\[|```)',
    re.I,
)
_REFUSAL_RE = re.compile(
    r'(?:(?:无法|不能|未能|难以|没办法|做不到|恕无法|暂不支持|拒绝)(?:查看|读取|访问|识别|判断|分析|生成|完成|处理|提供|确认|核实|执行|满足|获取|保证|输出))'
    r'|(?:(?:抱歉|对不起|很遗憾)[^。\n]{0,40}(?:无法|不能|未能|难以|没办法|不支持|看不到|没有收到))'
    r'|(?:作为(?:一个)?\s*(?:AI|人工智能|语言模型))|(?:(?:未收到|没有收到|缺少)[^。\n]{0,20}(?:图片|视频|文件|输入|内容))'
    r'|\b(?:(?:i\s+am\s+)?(?:sorry|apologize|apologies)|as\s+an\s+ai'
    r'|(?:i\s+)?(?:cannot|can\'t|can\s+not|unable\s+to|not\s+able\s+to|decline\s+to|refuse\s+to|do\s+not\s+have\s+access)'
    r'|insufficient\s+information|missing\s+(?:input|image|video|context))\b',
    re.I,
)
_EXAMPLE_RE = re.compile(
    r'(?:示例|样例|模板|占位|假数据|模拟数据|虚构数据|格式说明|结构参考|仅供参考|并非真实|仅作参考|示范)'
    r'|\b(?:example|sample|placeholder|template|mock|dummy|hypothetical|illustrative|for\s+reference)\b',
    re.I,
)
_TIME_MM_SS_RE = re.compile(r'^(\d+):(\d{1,2}(?:[.,]\d+)?)$')
_TIME_HH_MM_SS_RE = re.compile(r'^(\d+):(\d{1,2}):(\d{1,2}(?:[.,]\d+)?)$')
_TIME_NUM_RE = re.compile(r'^([+-]?\d+(?:\.\d+)?)\s*(?:s|sec|秒)?$', re.I)


class ValidationErrorCode(StrEnum):
    """Structured error codes for LLM output extraction and validation."""

    EMPTY_OUTPUT = 'empty_output'
    REFUSAL_OUTPUT = 'refusal_output'
    JSON_EXTRACT_ERROR = 'json_extract_error'
    JSON_SYNTAX_ERROR = 'json_syntax_error'
    ROOT_TYPE_ERROR = 'root_type_error'
    MISSING_FIELD = 'missing_field'
    EMPTY_VALUE = 'empty_value'
    TYPE_ERROR = 'type_error'
    INVALID_ENUM = 'invalid_enum'
    OUT_OF_RANGE = 'out_of_range'
    PATTERN_MISMATCH = 'pattern_mismatch'
    ARRAY_LENGTH_MISMATCH = 'array_length_mismatch'
    DUPLICATE_ID = 'duplicate_id'
    NON_INCREASING_TIMESTAMP = 'non_increasing_timestamp'
    UNKNOWN_FIELD = 'unknown_field'
    BUSINESS_RULE_VIOLATION = 'business_rule_violation'
    MODEL_ERROR = 'model_error'


def _short_repr(value: Any, limit: int = 120) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except TypeError:
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + '...'


@dataclass(frozen=True)
class ValidationIssue:
    """Single validation or extraction issue tied to a JSON path."""

    code: ValidationErrorCode
    path: str
    message: str
    expected: str | None = None
    actual: str | None = None
    rule: str | None = None

    def format_line(self) -> str:
        parts = [f'[{self.code.value}] {self.path}: {self.message}']
        for lbl, val in (('期望', self.expected), ('实际', self.actual), ('规则', self.rule)):
            if val is not None and val != '':
                parts.append(f'{lbl}={val}')
        return ' | '.join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {'code': self.code.value, 'path': self.path, 'message': self.message, 'expected': self.expected, 'actual': self.actual, 'rule': self.rule}


class ValidationRule(Protocol):
    """Protocol implemented by reusable domain validation rules."""

    name: str

    def describe(self) -> str: ...

    def validate(self, payload: Any) -> list[ValidationIssue]: ...


def parse_timestamp_seconds(value: Any) -> float:
    """Parse numeric or ``MM:SS`` / ``HH:MM:SS`` timestamps strictly."""
    if isinstance(value, bool):
        raise ValueError('boolean is not a valid timestamp')
    if isinstance(value, int | float):
        if not math.isfinite(num := float(value)):
            raise ValueError('timestamp must be finite')
        return num
    if not isinstance(value, str) or not (text := value.strip()):
        raise ValueError('invalid or empty timestamp')
    if m := _TIME_NUM_RE.match(text):
        if not math.isfinite(num := float(m.group(1))):
            raise ValueError('timestamp must be finite')
        return num
    if m := _TIME_HH_MM_SS_RE.match(text):
        h, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3).replace(',', '.'))
        if mins >= 60 or secs >= 60.0:
            raise ValueError(f'invalid HH:MM:SS timestamp: {text}')
        return h * 3600.0 + mins * 60.0 + secs
    if m := _TIME_MM_SS_RE.match(text):
        mins, secs = int(m.group(1)), float(m.group(2).replace(',', '.'))
        if secs >= 60.0:
            raise ValueError(f'invalid MM:SS timestamp: {text}')
        return mins * 60.0 + secs
    raise ValueError(f'unrecognized timestamp format: {text}')


def _iter_path_targets(payload: Any, path_expr: str) -> list[tuple[str, Any]]:
    clean = path_expr.strip()
    if clean in ('', '$'):
        return [('$', payload)]
    tokens = [t for t in (clean[2:] if clean.startswith('$.') else clean).split('.') if t]

    def _walk(node: Any, idx: int, prefix: str) -> list[tuple[str, Any]]:
        if idx == len(tokens):
            return [(prefix, node)]
        tok = tokens[idx]
        if tok.endswith('[*]'):
            key = tok[:-3]
            sub = node.get(key) if (key and isinstance(node, dict)) else (node if not key else None)
            sub_prefix = f'{prefix}.{key}' if key else prefix
            return [r for p, el in enumerate(sub) for r in _walk(el, idx + 1, f'{sub_prefix}[{p}]')] if isinstance(sub, list) else []
        return _walk(node[tok], idx + 1, f'{prefix}.{tok}') if isinstance(node, dict) and tok in node else []

    return _walk(payload, 0, '$')


@dataclass(frozen=True)
class UniqueFieldRule:
    """Ensure an identifier field is unique across items in an array."""

    array_path: str
    id_field: str = 'shot_id'
    case_sensitive: bool = True
    name: str = 'unique_id'

    def describe(self) -> str:
        mode = '区分大小写' if self.case_sensitive else '不区分大小写'
        return f'数组 `{self.array_path}` 中 `{self.id_field}` 必须唯一（{mode}）'

    def validate(self, payload: Any) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        for tpath, target in _iter_path_targets(payload, self.array_path):
            if not isinstance(target, list):
                continue
            seen: dict[Any, int] = {}
            for idx, item in enumerate(target):
                if not isinstance(item, dict) or item.get(self.id_field) is None:
                    continue
                raw_id = item[self.id_field]
                if isinstance(raw_id, str):
                    if not (norm := raw_id.strip()):
                        continue
                    key: Any = ('str', norm if self.case_sensitive else norm.lower())
                elif isinstance(raw_id, int | float) and not isinstance(raw_id, bool):
                    key = ('num', float(raw_id))
                else:
                    key = (type(raw_id).__name__, _short_repr(raw_id))
                if key in seen:
                    issues.append(ValidationIssue(ValidationErrorCode.DUPLICATE_ID, f'{tpath}[{idx}].{self.id_field}', f'重复的 {self.id_field} 值，与第 {seen[key]} 项重复', expected=f'唯一的 {self.id_field}', actual=_short_repr(raw_id), rule=self.name))
                else:
                    seen[key] = idx
        return issues


@dataclass(frozen=True)
class MonotonicTimestampRule:
    """Enforce non-negative, strictly ordered timestamps across array items."""

    array_path: str
    start_field: str = 'start'
    end_field: str | None = 'end'
    allow_equal: bool = False
    allow_overlap: bool = False
    allow_negative: bool = False
    require_end_after_start: bool = True
    min_duration: float | None = None
    max_total_duration: float | None = None
    epsilon: float = 1e-6
    name: str = 'monotonic_timestamp'

    def describe(self) -> str:
        if self.end_field is None:
            return f'数组 `{self.array_path}` 中 `{self.start_field}` 必须{"非递减 (>=)" if self.allow_equal else "严格递增 (>)"}'
        ov = '允许衔接但 start 递增' if self.allow_overlap else '不可重叠(start >= 前项 end)'
        ec = 'end > start' if self.require_end_after_start else 'end >= start'
        extra = ''.join([
            f'；单段时长 >= {self.min_duration}s' if self.min_duration is not None else '',
            f'；结束时间 <= {self.max_total_duration}s' if self.max_total_duration is not None else '',
        ])
        return f'数组 `{self.array_path}` 的 `{self.start_field}`/`{self.end_field}` 需 {ec} 且{ov}{extra}'

    def _parse(self, item: dict[str, Any], fname: str, ipath: str, issues: list[ValidationIssue]) -> float | None:
        if (raw := item.get(fname)) is None:
            return None
        try:
            sec = parse_timestamp_seconds(raw)
        except ValueError as exc:
            issues.append(ValidationIssue(ValidationErrorCode.TYPE_ERROR, f'{ipath}.{fname}', f'时间戳格式非法: {exc}', expected='数值秒或 MM:SS / HH:MM:SS', actual=_short_repr(raw), rule=self.name))
            return None
        if not self.allow_negative and sec < -self.epsilon:
            issues.append(ValidationIssue(ValidationErrorCode.OUT_OF_RANGE, f'{ipath}.{fname}', '时间戳不能为负数', expected='>= 0', actual=str(sec), rule=self.name))
            return None
        return sec

    def validate(self, payload: Any) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        for tpath, target in _iter_path_targets(payload, self.array_path):
            if isinstance(target, list):
                self._validate_seq(target, tpath, issues)
        return issues

    def _validate_seq(self, items: list[Any], tpath: str, issues: list[ValidationIssue]) -> None:
        prev_start: float | None = None
        prev_idx, high_end, high_idx = -1, None, -1
        ts_code, rng_code = ValidationErrorCode.NON_INCREASING_TIMESTAMP, ValidationErrorCode.OUT_OF_RANGE
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            ipath = f'{tpath}[{idx}]'
            s_val = self._parse(item, self.start_field, ipath, issues)
            e_val = self._parse(item, self.end_field, ipath, issues) if self.end_field else None
            if self.end_field is not None and s_val is not None and e_val is not None:
                if e_val <= s_val + self.epsilon if self.require_end_after_start else e_val < s_val - self.epsilon:
                    issues.append(ValidationIssue(ts_code, f'{ipath}.{self.end_field}', '结束时间必须大于开始时间', expected=f'{">" if self.require_end_after_start else ">="} {s_val}', actual=str(e_val), rule=self.name))
                elif self.min_duration is not None and (e_val - s_val) < self.min_duration - self.epsilon:
                    issues.append(ValidationIssue(rng_code, f'{ipath}.{self.end_field}', '片段时长低于最小要求', expected=f'>= {self.min_duration}', actual=f'{e_val - s_val:.3f}', rule=self.name))
            if s_val is not None and prev_start is not None:
                if self.end_field is None:
                    if s_val < prev_start - self.epsilon if self.allow_equal else s_val <= prev_start + self.epsilon:
                        issues.append(ValidationIssue(ts_code, f'{ipath}.{self.start_field}', f'时间戳未递增（相对 [{prev_idx}] 倒退或相等）', expected=f'{">=" if self.allow_equal else ">"} {prev_start}', actual=str(s_val), rule=self.name))
                elif not self.allow_overlap and high_end is not None and s_val < high_end - self.epsilon:
                    issues.append(ValidationIssue(ts_code, f'{ipath}.{self.start_field}', f'开始时间倒退或与 [{high_idx}] 重叠', expected=f'>= {high_end}', actual=str(s_val), rule=self.name))
                elif (self.allow_overlap or high_end is None) and s_val <= prev_start + self.epsilon:
                    issues.append(ValidationIssue(ts_code, f'{ipath}.{self.start_field}', f'开始时间相对 [{prev_idx}] 未递增', expected=f'> {prev_start}', actual=str(s_val), rule=self.name))
            if e_val is not None and self.max_total_duration is not None and e_val > self.max_total_duration + self.epsilon:
                issues.append(ValidationIssue(rng_code, f'{ipath}.{self.end_field}', '结束时间超过总时长上限', expected=f'<= {self.max_total_duration}', actual=str(e_val), rule=self.name))
            if s_val is not None:
                prev_start, prev_idx = (s_val if prev_start is None else max(prev_start, s_val)), idx
            if e_val is not None and (high_end is None or e_val > high_end):
                high_end, high_idx = e_val, idx


@dataclass(frozen=True)
class ArrayLengthRule:
    """Enforce exact, minimum, or maximum length on a target array."""

    array_path: str
    exact_length: int | None = None
    min_length: int | None = None
    max_length: int | None = None
    name: str = 'array_length'

    def describe(self) -> str:
        parts = [f'{op} {v}' for op, v in (('==', self.exact_length), ('>=', self.min_length), ('<=', self.max_length)) if v is not None]
        return f'数组 `{self.array_path}` 长度 ' + ('且'.join(parts) or '合法')

    def validate(self, payload: Any) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        for tpath, target in _iter_path_targets(payload, self.array_path):
            if isinstance(target, list):
                _check_array_bounds(target, tpath, issues, exact_length=self.exact_length, min_length=self.min_length, max_length=self.max_length, rule=self.name)
        return issues


@dataclass(frozen=True)
class CustomRule:
    """Caller-provided business invariant callback."""

    name: str
    description: str
    check: Callable[[Any], Sequence[ValidationIssue]]

    def describe(self) -> str:
        return self.description

    def validate(self, payload: Any) -> list[ValidationIssue]:
        return list(self.check(payload))


@dataclass(frozen=True)
class FieldSpec:
    """Schema constraint for one object field or array element."""

    name: str
    field_type: FieldType | tuple[FieldType, ...] = 'any'
    required: bool = True
    nullable: bool = False
    non_empty: bool = False
    enum: tuple[Any, ...] | None = None
    case_insensitive_enum: bool = False
    min_value: int | float | None = None
    max_value: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    exact_length: int | None = None
    pattern: str | None = None
    item_schema: SchemaSpec | FieldSpec | None = None
    nested_schema: SchemaSpec | None = None
    description: str = ''

    def __post_init__(self) -> None:
        if isinstance(self.field_type, list):
            object.__setattr__(self, 'field_type', tuple(self.field_type))
        if isinstance(self.enum, list):
            object.__setattr__(self, 'enum', tuple(self.enum))

    def describe(self) -> str:
        t_desc = '|'.join(self.field_type) if isinstance(self.field_type, tuple) else self.field_type
        flags = ['必填' if self.required else '可选']
        flags.extend(t for cond, t in (
            (self.nullable, '可null'), (self.non_empty, '非空'),
            (self.enum is not None, f'枚举={list(self.enum)}' if self.enum is not None else ''),
            (self.exact_length is not None, f'长度=={self.exact_length}'),
            (self.min_length is not None or self.max_length is not None, f'长度[{self.min_length or 0}..{self.max_length or "∞"}]'),
            (self.min_value is not None or self.max_value is not None, f'范围[{self.min_value}..{self.max_value}]'),
            (bool(self.pattern), f'正则/{self.pattern}/'), (bool(self.description), self.description),
        ) if cond)
        return f'{self.name}: {t_desc} ({", ".join(flags)})'


@dataclass(frozen=True)
class SchemaSpec:
    """Declarative JSON schema + business rule bundle."""

    root_type: Literal['object', 'array'] = 'object'
    fields: tuple[FieldSpec, ...] = ()
    item_schema: SchemaSpec | FieldSpec | None = None
    exact_length: int | None = None
    min_length: int | None = None
    max_length: int | None = None
    allow_additional_fields: bool = True
    rules: tuple[ValidationRule, ...] = ()
    description: str = ''

    def __post_init__(self) -> None:
        if isinstance(self.fields, list):
            object.__setattr__(self, 'fields', tuple(self.fields))
        if isinstance(self.rules, list):
            object.__setattr__(self, 'rules', tuple(self.rules))

    def render_constraints(self, *, indent: int = 0) -> str:
        pad = '  ' * indent
        lines = [f'{pad}说明: {self.description}'] if self.description else []
        lines.append(f'{pad}顶层类型: {self.root_type}' + ('' if self.allow_additional_fields else '（禁止未定义字段）'))
        if self.root_type == 'array' and any(v is not None for v in (self.exact_length, self.min_length, self.max_length)):
            lines.append(f'{pad}顶层数组长度: exact={self.exact_length}, range=[{self.min_length or 0}..{self.max_length or "∞"}]')
        for fs in self.fields:
            lines.append(f'{pad}- {fs.describe()}')
            if fs.nested_schema is not None:
                lines.append(fs.nested_schema.render_constraints(indent=indent + 1))
            elif isinstance(fs.item_schema, SchemaSpec):
                lines.append(f'{pad}  数组元素结构:\n{fs.item_schema.render_constraints(indent=indent + 2)}')
            elif isinstance(fs.item_schema, FieldSpec):
                lines.append(f'{pad}  数组元素: {fs.item_schema.describe()}')
        if self.root_type == 'array' and self.item_schema is not None:
            lines.append(f'{pad}数组元素结构:\n{self.item_schema.render_constraints(indent=indent + 1)}' if isinstance(self.item_schema, SchemaSpec) else f'{pad}数组元素: {self.item_schema.describe()}')
        if self.rules:
            lines.append(f'{pad}业务约束:')
            lines.extend(f'{pad}- {rule.describe()}' for rule in self.rules)
        return '\n'.join(lines)


@dataclass(frozen=True)
class ExtractionResult:
    """Outcome of extracting JSON from raw LLM output."""

    ok: bool
    json_text: str | None = None
    payload: Any = None
    is_refusal: bool = False
    issue: ValidationIssue | None = None


@dataclass(frozen=True)
class ValidationResult:
    """Structured validation outcome; ``data`` is ``None`` on any failure."""

    ok: bool
    data: Any = None
    parsed_payload: Any = None
    issues: tuple[ValidationIssue, ...] = ()
    raw_text: str = ''
    extracted_json_text: str | None = None
    is_refusal: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {'ok': self.ok, 'is_refusal': self.is_refusal, 'issues': [i.to_dict() for i in self.issues], 'raw_text': self.raw_text, 'extracted_json_text': self.extracted_json_text}


def detect_refusal_prose(text: str, *, include_example_cues: bool = True) -> str | None:
    """Return matched refusal/disclaimer excerpt if *text* looks like refusal."""
    if not text or not text.strip():
        return None
    if m := _REFUSAL_RE.search(text):
        return m.group(0)
    return m.group(0) if (include_example_cues and (m := _EXAMPLE_RE.search(text))) else None


def _reject_nonfinite(const: str) -> Any:
    raise ValueError(f'non-standard JSON constant {const!r} is forbidden')


def _extract_single_fence(text: str) -> tuple[str, str, str] | None:
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        marker = line.strip()
        if not marker.startswith('```'):
            continue
        rest, preamble = marker[3:].strip(), '\n'.join(lines[:idx]).strip()
        if rest.endswith('```') and len(rest) > 3:
            inner = rest[:-3].strip()
            body = inner[4:].lstrip() if inner.lower().startswith('json') else inner
            return (preamble, body, '\n'.join(lines[idx + 1 :]).strip()) if body.startswith(('{', '[')) else None
        if rest.lower() not in ('', 'json'):
            return None
        for j in range(idx + 1, len(lines)):
            if lines[j].strip() == '```':
                return preamble, '\n'.join(lines[idx + 1 : j]).strip(), '\n'.join(lines[j + 1 :]).strip()
        return None
    return None


def _fail_prose(prose: str, default_msg: str) -> ExtractionResult:
    cue = detect_refusal_prose(prose, include_example_cues=True)
    if cue is not None:
        return ExtractionResult(ok=False, is_refusal=True, issue=ValidationIssue(ValidationErrorCode.REFUSAL_OUTPUT, '$', f'检测到拒绝话术或示例说明（命中: {cue!r}），拒绝采纳内嵌 JSON', expected='纯有效 JSON（不得包含拒绝说明或占位示例）', actual=_short_repr(prose)))
    return ExtractionResult(ok=False, issue=ValidationIssue(ValidationErrorCode.JSON_EXTRACT_ERROR, '$', default_msg, expected='纯 JSON 或单个 ```json 代码块', actual=_short_repr(prose)))


def extract_json_payload(raw_text: str) -> ExtractionResult:
    """Safely extract and parse JSON; reject refusal prose + embedded examples."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return ExtractionResult(ok=False, issue=ValidationIssue(ValidationErrorCode.EMPTY_OUTPUT, '$', '模型输出为空', expected='非空 JSON 文本', actual=repr(raw_text)))
    stripped = raw_text.lstrip('\ufeff').strip()
    m_id = _IDENTITY_PREFIX_RE.match(stripped)
    if m_id is not None:
        rest = stripped[m_id.end() :].lstrip()
        if not rest.startswith(('{', '[', '```')):
            return _fail_prose(stripped, '模型身份声明后未直接给出 JSON')
        cand = rest
    else:
        cand = stripped

    if cand.startswith(('{', '[')):
        try:
            payload, end = json.JSONDecoder(parse_constant=_reject_nonfinite).raw_decode(cand)
        except ValueError as exc:
            return ExtractionResult(ok=False, issue=ValidationIssue(ValidationErrorCode.JSON_SYNTAX_ERROR, '$', f'JSON 解析失败: {exc}', expected='合法 JSON 语法', actual=_short_repr(cand)))
        trailing = cand[end:].strip()
        return _fail_prose(trailing, 'JSON 结束后存在额外正文，疑似说明或示例') if trailing else ExtractionResult(ok=True, json_text=cand, payload=payload)

    fenced = _extract_single_fence(cand)
    if fenced is None:
        return _fail_prose(cand, '未输出合法 JSON 或标准单一 ```json 代码块（禁止正文夹带内联 JSON）')
    preamble, body, postamble = fenced
    if postamble:
        return _fail_prose(postamble, '代码块结束后存在额外正文，疑似说明/示例文本')
    if preamble:
        if detect_refusal_prose(preamble, include_example_cues=True) is not None:
            return _fail_prose(preamble, '代码块前包含拒绝话术或示例说明')
        if len(preamble) > _MAX_PREAMBLE_CHARS or len(preamble.splitlines()) > _MAX_PREAMBLE_LINES:
            return ExtractionResult(ok=False, issue=ValidationIssue(ValidationErrorCode.JSON_EXTRACT_ERROR, '$', '代码块前导正文过长，不视为纯结构化回复', expected='纯 JSON 或仅含简短引导语的单一代码块', actual=_short_repr(preamble)))
    if not body:
        return ExtractionResult(ok=False, issue=ValidationIssue(ValidationErrorCode.EMPTY_OUTPUT, '$', 'JSON 代码块内容为空', expected='非空 JSON'))
    try:
        payload = json.loads(body, parse_constant=_reject_nonfinite)
    except ValueError as exc:
        return ExtractionResult(ok=False, issue=ValidationIssue(ValidationErrorCode.JSON_SYNTAX_ERROR, '$', f'代码块内 JSON 解析失败: {exc}', expected='合法 JSON 语法', actual=_short_repr(body)))
    return ExtractionResult(ok=True, json_text=body, payload=payload)


def _matches_field_type(value: Any, expected: FieldType) -> bool:
    if expected == 'any':
        return value is not None
    if expected == 'int':
        return isinstance(value, int) and not isinstance(value, bool)
    if expected in ('float', 'number'):
        return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(float(value))
    cls = {'str': str, 'bool': bool, 'list': list, 'dict': dict}.get(expected)
    return isinstance(value, cls) if cls is not None else False


def _check_bounds(val: int | float, path: str, issues: list[ValidationIssue], checks: tuple[tuple[bool, ValidationErrorCode, str, str], ...], actual: str, rule: str | None = None) -> None:
    for bad, code, msg, exp in checks:
        if bad:
            issues.append(ValidationIssue(code, path, msg, expected=exp, actual=actual, rule=rule))


def _check_array_bounds(value: list[Any], path: str, issues: list[ValidationIssue], *, exact_length: int | None, min_length: int | None, max_length: int | None, rule: str | None = None) -> None:
    n, code = len(value), ValidationErrorCode.ARRAY_LENGTH_MISMATCH
    _check_bounds(n, path, issues, (
        (exact_length is not None and n != exact_length, code, f'数组长度必须为 {exact_length}', f'len == {exact_length}'),
        (exact_length is None and min_length is not None and n < min_length, code, f'数组长度少于下限 {min_length}', f'len >= {min_length}'),
        (exact_length is None and max_length is not None and n > max_length, code, f'数组长度超过上限 {max_length}', f'len <= {max_length}'),
    ), str(n), rule=rule)


def _enum_matches(value: Any, allowed: tuple[Any, ...], *, case_insensitive: bool) -> bool:
    for opt in allowed:
        if isinstance(value, bool) != isinstance(opt, bool):
            continue
        if case_insensitive and isinstance(value, str) and isinstance(opt, str) and value.strip().lower() == opt.strip().lower():
            return True
        if isinstance(value, int | float) and isinstance(opt, int | float) and float(value) == float(opt):
            return True
        if type(value) is type(opt) and value == opt:
            return True
    return False


def _validate_items(items: list[Any], item_schema: SchemaSpec | FieldSpec | None, path: str, issues: list[ValidationIssue]) -> None:
    if item_schema is None:
        return
    fn = _validate_schema_node if isinstance(item_schema, SchemaSpec) else _validate_field_value
    for idx, item in enumerate(items):
        fn(item, item_schema, f'{path}[{idx}]', issues)  # type: ignore[arg-type]


def _validate_field_value(value: Any, spec: FieldSpec, path: str, issues: list[ValidationIssue]) -> None:
    if value is None:
        if not spec.nullable:
            issues.append(ValidationIssue(ValidationErrorCode.TYPE_ERROR, path, '字段不允许为 null', expected=str(spec.field_type), actual='null'))
        return
    types = spec.field_type if isinstance(spec.field_type, tuple) else (spec.field_type,)
    if not any(_matches_field_type(value, t) for t in types):
        issues.append(ValidationIssue(ValidationErrorCode.TYPE_ERROR, path, '字段类型不匹配', expected='|'.join(types), actual=type(value).__name__))
        return
    if spec.non_empty and ((isinstance(value, str) and not value.strip()) or (isinstance(value, list | dict) and len(value) == 0)):
        issues.append(ValidationIssue(ValidationErrorCode.EMPTY_VALUE, path, '必填字段不能为空', expected='非空值', actual=_short_repr(value)))
    if spec.enum is not None and not _enum_matches(value, spec.enum, case_insensitive=spec.case_insensitive_enum):
        issues.append(ValidationIssue(ValidationErrorCode.INVALID_ENUM, path, '枚举值非法', expected=f'one of {list(spec.enum)}', actual=_short_repr(value)))
    rng = ValidationErrorCode.OUT_OF_RANGE
    if isinstance(value, int | float) and not isinstance(value, bool):
        _check_bounds(value, path, issues, (
            (spec.min_value is not None and value < spec.min_value, rng, f'数值低于最小值 {spec.min_value}', f'>= {spec.min_value}'),
            (spec.max_value is not None and value > spec.max_value, rng, f'数值高于最大值 {spec.max_value}', f'<= {spec.max_value}'),
        ), str(value))
    if isinstance(value, str):
        slen = len(value)
        _check_bounds(slen, path, issues, (
            (spec.exact_length is not None and slen != spec.exact_length, rng, f'字符串长度必须等于 {spec.exact_length}', f'len == {spec.exact_length}'),
            (spec.min_length is not None and slen < spec.min_length, rng, f'字符串长度少于 {spec.min_length}', f'len >= {spec.min_length}'),
            (spec.max_length is not None and slen > spec.max_length, rng, f'字符串长度超过 {spec.max_length}', f'len <= {spec.max_length}'),
        ), str(slen))
        if spec.pattern is not None and re.search(spec.pattern, value) is None:
            issues.append(ValidationIssue(ValidationErrorCode.PATTERN_MISMATCH, path, '字符串不符合正则格式要求', expected=f'/{spec.pattern}/', actual=_short_repr(value)))
    if isinstance(value, list):
        _check_array_bounds(value, path, issues, exact_length=spec.exact_length, min_length=spec.min_length, max_length=spec.max_length)
        _validate_items(value, spec.item_schema, path, issues)
    if isinstance(value, dict) and spec.nested_schema is not None:
        _validate_schema_node(value, spec.nested_schema, path, issues)


def _validate_schema_node(payload: Any, schema: SchemaSpec, path: str, issues: list[ValidationIssue]) -> None:
    expected_root = list if schema.root_type == 'array' else dict
    if not isinstance(payload, expected_root):
        issues.append(ValidationIssue(ValidationErrorCode.ROOT_TYPE_ERROR if path == '$' else ValidationErrorCode.TYPE_ERROR, path, f'期望类型为 {schema.root_type}', expected=schema.root_type, actual=type(payload).__name__))
        return
    if schema.root_type == 'array':
        _check_array_bounds(payload, path, issues, exact_length=schema.exact_length, min_length=schema.min_length, max_length=schema.max_length)
        _validate_items(payload, schema.item_schema, path, issues)
    else:
        defined = {fs.name for fs in schema.fields}
        for fs in schema.fields:
            fpath = f'{path}.{fs.name}'
            if fs.name not in payload:
                if fs.required:
                    issues.append(ValidationIssue(ValidationErrorCode.MISSING_FIELD, fpath, f'缺少必填字段 {fs.name}', expected=fs.describe(), actual='missing'))
                continue
            _validate_field_value(payload[fs.name], fs, fpath, issues)
        if not schema.allow_additional_fields:
            for key in payload:
                if key not in defined:
                    issues.append(ValidationIssue(ValidationErrorCode.UNKNOWN_FIELD, f'{path}.{key}', f'包含未定义的额外字段 {key}', expected='仅允许 schema 定义的字段', actual=repr(key)))
    for rule in schema.rules:
        issues.extend(rule.validate(payload))


def validate_parsed_payload(payload: Any, schema: SchemaSpec, *, raw_text: str = '', extracted_json_text: str | None = None) -> ValidationResult:
    """Validate an already-decoded JSON object/array against *schema*."""
    issues: list[ValidationIssue] = []
    _validate_schema_node(payload, schema, '$', issues)
    return ValidationResult(ok=not issues, data=None if issues else payload, parsed_payload=payload, issues=tuple(issues), raw_text=raw_text, extracted_json_text=extracted_json_text)


def validate_structured_output(raw_text: str, schema: SchemaSpec) -> ValidationResult:
    """Extract JSON from *raw_text* and validate against *schema* and rules."""
    ext = extract_json_payload(raw_text)
    if not ext.ok:
        return ValidationResult(ok=False, issues=(ext.issue,) if ext.issue else (), raw_text=raw_text if isinstance(raw_text, str) else '', is_refusal=ext.is_refusal)
    return validate_parsed_payload(ext.payload, schema, raw_text=raw_text, extracted_json_text=ext.json_text)


def build_repair_prompt(
    failed_output: str, issues: Sequence[ValidationIssue], schema: SchemaSpec | None = None, *,
    schema_constraints: str | None = None, round_index: int = 1, max_rounds: int | None = None,
    extra_instruction: str | None = None, max_failed_output_chars: int = _MAX_FAILED_CHARS,
) -> str:
    """Build a targeted local-repair prompt (preserve all valid fields)."""
    r_tag = f'（第 {round_index}/{max_rounds} 轮修复）' if max_rounds is not None else f'（第 {round_index} 轮修复）'
    c_parts = [p.strip() for p in (schema_constraints,) if p and p.strip()]
    if schema is not None:
        c_parts.append(schema.render_constraints())
    constraints = '\n\n'.join(c_parts) or '（保持合法 JSON 并修正错误）'
    errors = '\n'.join(f'{i}. {e.format_line()}' for i, e in enumerate(issues, 1)) if issues else '1. 输出未通过校验'
    snap = failed_output or ''
    if len(snap) > max_failed_output_chars:
        snap = snap[:max_failed_output_chars] + '\n...[已截断]...'
    sections = [
        f'【结构化输出局部定点修复指令】{r_tag}',
        '你正在执行 JSON 局部 Repair。请严格遵守：\n'
        '1. 只修错误字段/错误元素：精准修正下方【具体错误列表】指出的问题，不要重写、删改或重新编造其他已经校验通过的字段与数组内容；\n'
        '2. 若原输出为拒绝话术、空响应或夹带示例说明，请停止拒绝并输出完整真实 JSON；\n'
        '3. 严格满足【Schema 与业务规则约束】；\n'
        '4. 只输出 1 个合法 JSON（不要 Markdown 代码块、不要解释文字、不要免责声明）。',
        f'【Schema 与业务规则约束】\n{constraints}',
        f'【具体错误列表】\n{errors}',
        f'【原失败输出】\n<<<FAILED_OUTPUT>>>\n{snap}\n<<<END_FAILED_OUTPUT>>>',
    ]
    if extra_instruction and extra_instruction.strip():
        sections.append(f'【补充修复要求】\n{extra_instruction.strip()}')
    return '\n\n'.join(sections)


@dataclass(frozen=True)
class RepairAttempt:
    """Diagnostic record of one generation/validation/repair attempt."""

    attempt: int
    round_index: int
    kind: Literal['initial', 'generate', 'repair']
    prompt: str | None
    raw_output: str | None
    validation: ValidationResult | None
    model_error: str | None = None
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {'attempt': self.attempt, 'round_index': self.round_index, 'kind': self.kind, 'prompt': self.prompt, 'raw_output': self.raw_output, 'validation': self.validation.to_dict() if self.validation else None, 'model_error': self.model_error, 'duration_ms': round(self.duration_ms, 2)}


@dataclass(frozen=True)
class RepairOutcome:
    """Final result of validation + repair loop; never fabricates success."""

    ok: bool
    data: Any = None
    raw_output: str | None = None
    issues: tuple[ValidationIssue, ...] = ()
    attempts: tuple[RepairAttempt, ...] = ()
    repair_rounds_used: int = 0
    error_summary: str = ''
    final_validation: ValidationResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {'ok': self.ok, 'data': self.data, 'raw_output': self.raw_output, 'repair_rounds_used': self.repair_rounds_used, 'error_summary': self.error_summary, 'issues': [i.to_dict() for i in self.issues], 'attempts': [a.to_dict() for a in self.attempts]}


async def _call_model_safely(model_fn: AsyncModelFn, prompt: str) -> tuple[str | None, str | None, float]:
    started = time.monotonic()
    try:
        raw = model_fn(prompt)
        if inspect.isawaitable(raw):
            raw = await raw
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return None, f'{type(exc).__name__}: {exc}', (time.monotonic() - started) * 1000.0
    elapsed = (time.monotonic() - started) * 1000.0
    return (raw, None, elapsed) if isinstance(raw, str) else (None, f'TypeError: model_fn returned {type(raw).__name__}, expected str', elapsed)


def _make_outcome(*, ok: bool, attempts: Sequence[RepairAttempt], raw_output: str | None, issues: tuple[ValidationIssue, ...], repair_rounds: int, final_val: ValidationResult | None, err: str | None = None) -> RepairOutcome:
    summary = '' if ok else ('; '.join(i.format_line() for i in issues) if issues else (err or 'unknown failure'))
    return RepairOutcome(ok=ok, data=final_val.data if (ok and final_val is not None) else None, raw_output=raw_output, issues=() if ok else issues, attempts=tuple(attempts), repair_rounds_used=repair_rounds, error_summary=summary, final_validation=final_val)


async def _emit(hook: AttemptHook | None, attempt: RepairAttempt) -> None:
    if hook is not None and inspect.isawaitable(res := hook(attempt)):
        await res


async def _invoke_and_record(*, model_fn: AsyncModelFn, prompt: str, schema: SchemaSpec, attempts: list[RepairAttempt], round_index: int, kind: Literal['generate', 'repair'], on_attempt: AttemptHook | None) -> tuple[RepairAttempt, str | None]:
    raw, model_err, dur_ms = await _call_model_safely(model_fn, prompt)
    if model_err is not None:
        val = ValidationResult(ok=False, issues=(ValidationIssue(ValidationErrorCode.MODEL_ERROR, '$', f'模型调用异常: {model_err}', rule='model_call'),))
    else:
        assert raw is not None
        val = validate_structured_output(raw, schema)
    attempt = RepairAttempt(attempt=len(attempts) + 1, round_index=round_index, kind=kind, prompt=prompt, raw_output=raw, validation=val, model_error=model_err, duration_ms=dur_ms)
    attempts.append(attempt)
    await _emit(on_attempt, attempt)
    return attempt, model_err


async def _run_repair_rounds(
    *, schema: SchemaSpec, model_fn: AsyncModelFn, attempts: list[RepairAttempt],
    last_failed_output: str, last_issues: tuple[ValidationIssue, ...],
    start_round: int, end_round: int, display_total_rounds: int,
    schema_constraints: str | None, extra_instruction: str | None,
    retry_on_model_error: bool, on_attempt: AttemptHook | None,
) -> RepairOutcome:
    repairs, latest_raw, latest_val = 0, last_failed_output, (attempts[-1].validation if attempts else None)
    for round_idx in range(start_round, end_round + 1):
        repairs += 1
        prompt = build_repair_prompt(last_failed_output, last_issues, schema, schema_constraints=schema_constraints, round_index=repairs, max_rounds=display_total_rounds, extra_instruction=extra_instruction)
        attempt, model_err = await _invoke_and_record(model_fn=model_fn, prompt=prompt, schema=schema, attempts=attempts, round_index=round_idx, kind='repair', on_attempt=on_attempt)
        latest_val = attempt.validation
        if model_err is not None:
            if not retry_on_model_error:
                assert latest_val is not None
                return _make_outcome(ok=False, attempts=attempts, raw_output=latest_raw, issues=latest_val.issues, repair_rounds=repairs, final_val=latest_val, err=model_err)
            continue
        assert attempt.raw_output is not None and latest_val is not None
        latest_raw = attempt.raw_output
        if latest_val.ok:
            return _make_outcome(ok=True, attempts=attempts, raw_output=latest_raw, issues=(), repair_rounds=repairs, final_val=latest_val)
        if latest_val.parsed_payload is not None or (latest_val.raw_text.strip() and not latest_val.is_refusal and any(i.code == ValidationErrorCode.JSON_SYNTAX_ERROR for i in latest_val.issues)):
            last_failed_output, last_issues = latest_raw, latest_val.issues
    return _make_outcome(ok=False, attempts=attempts, raw_output=latest_raw, issues=latest_val.issues if latest_val else last_issues, repair_rounds=repairs, final_val=latest_val)


async def repair_output(
    raw_text: str, schema: SchemaSpec, model_fn: AsyncModelFn, *, max_rounds: int = 2,
    schema_constraints: str | None = None, extra_instruction: str | None = None,
    retry_on_model_error: bool = False, on_attempt: AttemptHook | None = None,
) -> RepairOutcome:
    """Validate *raw_text* and run up to *max_rounds* async repair calls."""
    if max_rounds < 0:
        raise ValueError('max_rounds must be >= 0')
    initial_val = validate_structured_output(raw_text, schema)
    first = RepairAttempt(attempt=1, round_index=0, kind='initial', prompt=None, raw_output=raw_text, validation=initial_val)
    attempts = [first]
    await _emit(on_attempt, first)
    if initial_val.ok or max_rounds == 0:
        return _make_outcome(ok=initial_val.ok, attempts=attempts, raw_output=raw_text, issues=initial_val.issues, repair_rounds=0, final_val=initial_val)
    return await _run_repair_rounds(schema=schema, model_fn=model_fn, attempts=attempts, last_failed_output=raw_text, last_issues=initial_val.issues, start_round=1, end_round=max_rounds, display_total_rounds=max_rounds, schema_constraints=schema_constraints, extra_instruction=extra_instruction, retry_on_model_error=retry_on_model_error, on_attempt=on_attempt)


async def run_with_repair(
    initial_prompt: str, schema: SchemaSpec, model_fn: AsyncModelFn, *, max_rounds: int = 3,
    schema_constraints: str | None = None, extra_instruction: str | None = None,
    retry_on_model_error: bool = False, on_attempt: AttemptHook | None = None,
) -> RepairOutcome:
    """Call *model_fn* with *initial_prompt*, then repair up to *max_rounds*."""
    if max_rounds < 1:
        raise ValueError('max_rounds must be >= 1')
    attempts: list[RepairAttempt] = []
    for round_idx in range(1, max_rounds + 1):
        attempt, model_err = await _invoke_and_record(model_fn=model_fn, prompt=initial_prompt, schema=schema, attempts=attempts, round_index=round_idx, kind='generate', on_attempt=on_attempt)
        val = attempt.validation
        assert val is not None
        if model_err is not None:
            if not retry_on_model_error or round_idx == max_rounds:
                return _make_outcome(ok=False, attempts=attempts, raw_output=None, issues=val.issues, repair_rounds=0, final_val=val, err=model_err)
            continue
        assert attempt.raw_output is not None
        if val.ok or round_idx == max_rounds:
            return _make_outcome(ok=val.ok, attempts=attempts, raw_output=attempt.raw_output, issues=val.issues, repair_rounds=0, final_val=val)
        return await _run_repair_rounds(schema=schema, model_fn=model_fn, attempts=attempts, last_failed_output=attempt.raw_output, last_issues=val.issues, start_round=round_idx + 1, end_round=max_rounds, display_total_rounds=max_rounds - round_idx, schema_constraints=schema_constraints, extra_instruction=extra_instruction, retry_on_model_error=retry_on_model_error, on_attempt=on_attempt)
    return _make_outcome(ok=False, attempts=attempts, raw_output=None, issues=(), repair_rounds=0, final_val=None, err='repair exhausted')
