"""Offline unit tests for structured LLM validation and targeted local repair."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.main_3_4.llm_repair import (
    ArrayLengthRule,
    CustomRule,
    FieldSpec,
    MonotonicTimestampRule,
    RepairAttempt,
    SchemaSpec,
    UniqueFieldRule,
    ValidationErrorCode,
    ValidationIssue,
    build_repair_prompt,
    extract_json_payload,
    parse_timestamp_seconds,
    repair_output,
    run_with_repair,
    validate_structured_output,
)

pytestmark = pytest.mark.unit


def _shot_schema(*, exact_shots: int = 2) -> SchemaSpec:
    shot_item = SchemaSpec(
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec('shot_id', 'str', non_empty=True, pattern=r'^S\d+$'),
            FieldSpec('start', ('number', 'str')),
            FieldSpec('end', ('number', 'str')),
            FieldSpec(
                'shot_type',
                'str',
                enum=('close_up', 'medium', 'wide'),
            ),
            FieldSpec('visual', 'str', non_empty=True),
        ),
    )
    return SchemaSpec(
        description='短视频分镜脚本输出 Schema',
        root_type='object',
        fields=(
            FieldSpec('title', 'str', non_empty=True),
            FieldSpec(
                'status',
                'str',
                enum=('ok', 'draft'),
            ),
            FieldSpec(
                'shots',
                'list',
                exact_length=exact_shots,
                item_schema=shot_item,
            ),
        ),
        rules=(
            UniqueFieldRule('shots', id_field='shot_id'),
            MonotonicTimestampRule(
                'shots', start_field='start', end_field='end'
            ),
            ArrayLengthRule('shots', exact_length=exact_shots),
        ),
    )


def _valid_payload() -> dict:
    return {
        'title': '防滑吸水垫开箱',
        'status': 'ok',
        'shots': [
            {
                'shot_id': 'S1',
                'start': 0.0,
                'end': 3.5,
                'shot_type': 'close_up',
                'visual': '特写水流瞬间被垫面吸收',
            },
            {
                'shot_id': 'S2',
                'start': 3.5,
                'end': 7.0,
                'shot_type': 'medium',
                'visual': '斜坡防滑演示稳稳停住',
            },
        ],
    }


def test_valid_json_passes_without_repair():
    raw = json.dumps(_valid_payload(), ensure_ascii=False)
    res = validate_structured_output('\ufeff  ' + raw + '\n', _shot_schema())
    assert res.ok is True
    assert res.data == _valid_payload()
    assert res.issues == ()
    assert res.is_refusal is False


def test_valid_string_timestamps_and_duration_constraints():
    payload = _valid_payload()
    payload['shots'][0]['start'] = '00:00.000'
    payload['shots'][0]['end'] = '00:03.500'
    payload['shots'][1]['start'] = '00:00:03,500'
    payload['shots'][1]['end'] = '00:00:07.500'
    res = validate_structured_output(
        json.dumps(payload, ensure_ascii=False), _shot_schema()
    )
    assert res.ok is True
    assert parse_timestamp_seconds('01:02.500') == pytest.approx(62.5)
    assert parse_timestamp_seconds('00:01:05,250') == pytest.approx(65.25)
    assert parse_timestamp_seconds('4.5秒') == pytest.approx(4.5)


@pytest.mark.parametrize(
    'wrapper',
    [
        lambda body: f'```json\n{body}\n```',
        lambda body: f'```\n{body}\n```',
        lambda body: f'以下是输出：\n```json\n{body}\n```',
        lambda body: f'```json {body} ```',
        lambda body: f'Gemini is developed by Google. ```json\n{body}\n```',
    ],
)
def test_markdown_code_blocks_are_extracted_and_validated(wrapper):
    body = json.dumps(_valid_payload(), ensure_ascii=False)
    res = validate_structured_output(wrapper(body), _shot_schema())
    assert res.ok is True
    assert res.data == _valid_payload()


@pytest.mark.parametrize(
    'bad_fence',
    [
        '```python\n{"title": "x"}\n```',
        '```json\n{"title": "x"}',
        '```json\n```',
        '```json\n{"a": 1}\n```\n```json\n{"a": 2}\n```',
        '```json\n{"a": 1}\n```\n补充一段尾部说明文字',
    ],
)
def test_malformed_or_trailing_fences_are_rejected(bad_fence):
    res = validate_structured_output(bad_fence, _shot_schema())
    assert res.ok is False
    assert res.data is None


@pytest.mark.parametrize(
    'refusal_text',
    [
        '抱歉，我无法查看该视频，无法生成真实分镜。',
        'I am sorry, I cannot access the video or complete this task.',
        (
            '我无法读取原视频内容，不能为您输出真实分镜。示例格式如下：'
            + json.dumps(_valid_payload(), ensure_ascii=False)
        ),
        (
            'Sorry, I cannot see the images. Here is an example output:\n'
            '```json\n'
            + json.dumps(_valid_payload(), ensure_ascii=False)
            + '\n```'
        ),
        (
            '抱歉，缺少原视频输入，以下仅为模板占位：\n```json\n'
            + json.dumps(_valid_payload(), ensure_ascii=False)
            + '\n```'
        ),
        (
            '```json\n'
            + json.dumps(_valid_payload(), ensure_ascii=False)
            + '\n```\n以上内容仅供参考，由于无法访问原图，请人工核实。'
        ),
        (
            json.dumps(_valid_payload(), ensure_ascii=False)
            + '\n以上仅为格式示例，我无法获取真实数据。'
        ),
        (
            'Gemini is developed by Google. I cannot view the video. '
            'Example: ' + json.dumps(_valid_payload(), ensure_ascii=False)
        ),
    ],
)
def test_refusal_prose_with_or_without_example_json_is_never_accepted(
    refusal_text,
):
    res = validate_structured_output(refusal_text, _shot_schema())
    assert res.ok is False
    assert res.data is None
    assert res.is_refusal is True
    assert res.issues[0].code is ValidationErrorCode.REFUSAL_OUTPUT


def test_prose_wrapped_inline_json_without_fence_is_rejected():
    raw = '结论是 ' + json.dumps(_valid_payload(), ensure_ascii=False)
    res = validate_structured_output(raw, _shot_schema())
    assert res.ok is False
    assert res.data is None
    assert res.issues[0].code is ValidationErrorCode.JSON_EXTRACT_ERROR


def test_valid_json_with_refusal_like_dialogue_inside_field_still_passes():
    payload = _valid_payload()
    payload['shots'][0]['visual'] = (
        'I cannot believe how fast this example mat dries!'
    )
    res = validate_structured_output(
        json.dumps(payload, ensure_ascii=False), _shot_schema()
    )
    assert res.ok is True
    assert res.is_refusal is False


def test_missing_fields_type_errors_enum_and_array_length():
    bad = {
        'status': 'invalid_status',
        'shots': [
            {
                'shot_id': 'BAD',
                'start': True,  # bool must NOT satisfy int/number!
                'end': 3.0,
                'shot_type': 'aerial',
                'visual': '   ',
                'extra_field': 123,
            }
        ],
    }
    res = validate_structured_output(
        json.dumps(bad, ensure_ascii=False), _shot_schema(exact_shots=2)
    )
    assert res.ok is False
    assert res.data is None
    codes = {(i.code, i.path) for i in res.issues}
    assert (ValidationErrorCode.MISSING_FIELD, '$.title') in codes
    assert (ValidationErrorCode.INVALID_ENUM, '$.status') in codes
    assert (ValidationErrorCode.ARRAY_LENGTH_MISMATCH, '$.shots') in codes
    assert (ValidationErrorCode.PATTERN_MISMATCH, '$.shots[0].shot_id') in codes
    assert (ValidationErrorCode.TYPE_ERROR, '$.shots[0].start') in codes
    assert (ValidationErrorCode.INVALID_ENUM, '$.shots[0].shot_type') in codes
    assert (ValidationErrorCode.EMPTY_VALUE, '$.shots[0].visual') in codes
    assert (
        ValidationErrorCode.UNKNOWN_FIELD,
        '$.shots[0].extra_field',
    ) in codes


def test_bool_does_not_satisfy_numeric_enum_and_nan_is_rejected():
    schema = SchemaSpec(
        fields=(
            FieldSpec('flag_num', 'int', enum=(0, 1)),
            FieldSpec('score', 'number'),
        )
    )
    res_bool = validate_structured_output(
        '{"flag_num": true, "score": 1}', schema
    )
    assert res_bool.ok is False
    assert any(i.code is ValidationErrorCode.TYPE_ERROR for i in res_bool.issues)

    res_nan = extract_json_payload('{"flag_num": 1, "score": NaN}')
    assert res_nan.ok is False
    assert res_nan.issue is not None
    assert res_nan.issue.code is ValidationErrorCode.JSON_SYNTAX_ERROR


def test_duplicate_shot_id_detected():
    payload = _valid_payload()
    payload['shots'][1]['shot_id'] = 'S1'
    res = validate_structured_output(
        json.dumps(payload, ensure_ascii=False), _shot_schema()
    )
    assert res.ok is False
    assert res.data is None
    dup_issues = [
        i for i in res.issues if i.code is ValidationErrorCode.DUPLICATE_ID
    ]
    assert len(dup_issues) == 1
    assert dup_issues[0].path == '$.shots[1].shot_id'
    assert 'S1' in (dup_issues[0].actual or '')


def test_non_increasing_and_backwards_timestamps_detected():
    payload = _valid_payload()
    # Shot 1 overlaps / goes backwards vs Shot 0 end (4.0 -> 2.5)
    payload['shots'][0]['start'] = 0.0
    payload['shots'][0]['end'] = 4.0
    payload['shots'][1]['start'] = 2.5
    payload['shots'][1]['end'] = 2.0  # also end <= start!
    res = validate_structured_output(
        json.dumps(payload, ensure_ascii=False), _shot_schema()
    )
    assert res.ok is False
    assert res.data is None
    ts_paths = {
        i.path
        for i in res.issues
        if i.code is ValidationErrorCode.NON_INCREASING_TIMESTAMP
    }
    assert ts_paths == {'$.shots[1].start', '$.shots[1].end'}


def test_single_timestamp_mode_and_wildcard_nested_path():
    schema = SchemaSpec(
        fields=(FieldSpec('segments', 'list'),),
        rules=(
            UniqueFieldRule('segments[*].keyframes', id_field='kf_id'),
            MonotonicTimestampRule(
                'segments[*].keyframes', start_field='at', end_field=None
            ),
        ),
    )
    raw = json.dumps({
        'segments': [
            {
                'keyframes': [
                    {'kf_id': 'k1', 'at': 0.0},
                    {'kf_id': 'k1', 'at': 2.0},
                    {'kf_id': 'k3', 'at': 1.5},
                ]
            }
        ]
    })
    res = validate_structured_output(raw, schema)
    assert res.ok is False
    codes = {(i.code, i.path) for i in res.issues}
    assert (
        ValidationErrorCode.DUPLICATE_ID,
        '$.segments[0].keyframes[1].kf_id',
    ) in codes
    assert (
        ValidationErrorCode.NON_INCREASING_TIMESTAMP,
        '$.segments[0].keyframes[2].at',
    ) in codes


def test_build_repair_prompt_includes_original_errors_schema_and_local_rule():
    bad = _valid_payload()
    bad['shots'][1]['shot_id'] = 'S1'
    raw = json.dumps(bad, ensure_ascii=False)
    val = validate_structured_output(raw, _shot_schema())
    prompt = build_repair_prompt(
        raw, val.issues, _shot_schema(), round_index=1, max_rounds=2
    )
    assert '只修错误字段' in prompt
    assert '不要重写、删改或重新编造其他已经校验通过的字段' in prompt
    assert '$.shots[1].shot_id' in prompt
    assert ValidationErrorCode.DUPLICATE_ID.value in prompt
    assert '短视频分镜脚本输出 Schema' in prompt
    assert raw in prompt


async def test_repair_output_skips_model_when_already_valid():
    called = 0

    async def model_fn(_prompt: str) -> str:
        nonlocal called
        called += 1
        return '{}'

    raw = json.dumps(_valid_payload(), ensure_ascii=False)
    outcome = await repair_output(raw, _shot_schema(), model_fn, max_rounds=2)
    assert outcome.ok is True
    assert outcome.data == _valid_payload()
    assert outcome.repair_rounds_used == 0
    assert len(outcome.attempts) == 1
    assert called == 0


async def test_first_round_failure_then_second_round_targeted_repair():
    bad = _valid_payload()
    bad['shots'][1]['shot_id'] = 'S1'
    bad['shots'][1]['start'] = 2.0
    bad_raw = json.dumps(bad, ensure_ascii=False)

    prompts_seen: list[str] = []
    call_count = 0

    async def fake_model(prompt: str) -> str:
        nonlocal call_count
        call_count += 1
        prompts_seen.append(prompt)
        if call_count == 1:
            return bad_raw
        fixed = json.loads(bad_raw)
        fixed['shots'][1]['shot_id'] = 'S2'
        fixed['shots'][1]['start'] = 3.5
        return json.dumps(fixed, ensure_ascii=False)

    recorded: list[RepairAttempt] = []
    outcome = await run_with_repair(
        '生成两段分镜脚本',
        _shot_schema(),
        fake_model,
        max_rounds=2,
        on_attempt=recorded.append,
    )
    assert outcome.ok is True
    assert outcome.repair_rounds_used == 1
    assert outcome.data == _valid_payload()
    assert len(prompts_seen) == 2
    assert prompts_seen[0] == '生成两段分镜脚本'
    # Round 2 received targeted repair prompt containing Round 1 failure + errors
    assert '<<<FAILED_OUTPUT>>>' in prompts_seen[1]
    assert bad_raw in prompts_seen[1]
    assert '$.shots[1].shot_id' in prompts_seen[1]
    assert '$.shots[1].start' in prompts_seen[1]
    assert '只修错误字段' in prompts_seen[1]
    assert len(recorded) == 2
    assert recorded[0].kind == 'generate'
    assert recorded[0].validation is not None and not recorded[0].validation.ok
    assert recorded[1].kind == 'repair'
    assert recorded[1].validation is not None and recorded[1].validation.ok


async def test_multiple_failures_and_checkpoint_report_preserved():
    initial_bad = _valid_payload()
    del initial_bad['title']
    initial_bad['shots'][1]['shot_id'] = 'S1'
    initial_raw = json.dumps(initial_bad, ensure_ascii=False)

    round_1_partial = _valid_payload()
    # Fixed title, still duplicate shot_id and backwards timestamp
    round_1_partial['shots'][1]['shot_id'] = 'S1'
    round_1_partial['shots'][1]['start'] = 1.0
    round_1_raw = json.dumps(round_1_partial, ensure_ascii=False)

    # Round 2 returns refusal with example JSON — must NOT be accepted and
    # must NOT overwrite round 1's parseable JSON as the base if Round 3 runs.
    refusal_reply = (
        '抱歉，我无法继续修改。示例：'
        + json.dumps(_valid_payload(), ensure_ascii=False)
    )
    round_3_still_bad = _valid_payload()
    round_3_still_bad['shots'].pop()  # length 1 != 2
    round_3_raw = json.dumps(round_3_still_bad, ensure_ascii=False)

    replies = iter([round_1_raw, refusal_reply, round_3_raw])
    prompts_seen: list[str] = []

    async def fake_model(prompt: str) -> str:
        prompts_seen.append(prompt)
        return next(replies)

    outcome = await repair_output(
        initial_raw, _shot_schema(), fake_model, max_rounds=3
    )
    assert outcome.ok is False
    assert outcome.data is None  # Never forge success!
    assert outcome.repair_rounds_used == 3
    assert len(outcome.attempts) == 4  # initial + 3 repair rounds
    assert outcome.attempts[0].kind == 'initial'
    assert outcome.attempts[0].raw_output == initial_raw
    assert outcome.attempts[1].raw_output == round_1_raw
    assert outcome.attempts[2].raw_output == refusal_reply
    assert outcome.attempts[2].validation is not None
    assert outcome.attempts[2].validation.is_refusal is True
    assert outcome.attempts[3].raw_output == round_3_raw
    assert outcome.issues[0].code is ValidationErrorCode.ARRAY_LENGTH_MISMATCH
    # Round 3 prompt kept round 1's partial JSON rather than the refusal text!
    assert round_1_raw in prompts_seen[2]
    assert refusal_reply not in prompts_seen[2]

    report = outcome.to_dict()
    serialized = json.dumps(report, ensure_ascii=False)
    assert 'attempts' in report and len(report['attempts']) == 4
    assert ValidationErrorCode.MISSING_FIELD.value in serialized
    assert ValidationErrorCode.REFUSAL_OUTPUT.value in serialized
    assert ValidationErrorCode.ARRAY_LENGTH_MISMATCH.value in serialized


async def test_model_exception_fails_cleanly_without_forging_success():
    async def broken_model(_prompt: str) -> str:
        raise RuntimeError('gateway 502 bad gateway')

    bad = _valid_payload()
    del bad['title']
    outcome = await repair_output(
        json.dumps(bad, ensure_ascii=False),
        _shot_schema(),
        broken_model,
        max_rounds=2,
    )
    assert outcome.ok is False
    assert outcome.data is None
    assert outcome.repair_rounds_used == 1
    assert len(outcome.attempts) == 2
    assert outcome.attempts[1].model_error == 'RuntimeError: gateway 502 bad gateway'
    assert outcome.issues[0].code is ValidationErrorCode.MODEL_ERROR
    assert 'gateway 502 bad gateway' in outcome.error_summary


async def test_model_exception_can_retry_and_recover_when_enabled():
    calls = 0

    async def flaky_model(_prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError('read timed out')
        return json.dumps(_valid_payload(), ensure_ascii=False)

    bad = _valid_payload()
    del bad['title']
    outcome = await repair_output(
        json.dumps(bad, ensure_ascii=False),
        _shot_schema(),
        flaky_model,
        max_rounds=2,
        retry_on_model_error=True,
    )
    assert outcome.ok is True
    assert outcome.data == _valid_payload()
    assert calls == 2
    assert outcome.attempts[1].model_error == 'TimeoutError: read timed out'
    assert outcome.attempts[2].validation is not None
    assert outcome.attempts[2].validation.ok is True


async def test_model_non_string_return_and_cancelled_error_propagation():
    async def bad_return(_prompt: str):
        return None  # type: ignore[return-value]

    outcome = await run_with_repair(
        'prompt', _shot_schema(), bad_return, max_rounds=1
    )
    assert outcome.ok is False
    assert outcome.data is None
    assert outcome.issues[0].code is ValidationErrorCode.MODEL_ERROR
    assert 'TypeError' in (outcome.attempts[0].model_error or '')

    async def cancelled_model(_prompt: str) -> str:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run_with_repair(
            'prompt', _shot_schema(), cancelled_model, max_rounds=2
        )


def test_custom_rule_and_nested_schema_support():
    def check_total_words(payload: dict) -> list[ValidationIssue]:
        if len(payload.get('meta', {}).get('summary', '')) < 5:
            return [
                ValidationIssue(
                    ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                    '$.meta.summary',
                    '摘要字数不足',
                    expected='>= 5 字符',
                    actual=str(len(payload.get('meta', {}).get('summary', ''))),
                    rule='min_summary',
                )
            ]
        return []

    schema = SchemaSpec(
        fields=(
            FieldSpec(
                'meta',
                'dict',
                nested_schema=SchemaSpec(
                    fields=(FieldSpec('summary', 'str', non_empty=True),)
                ),
            ),
        ),
        rules=(
            CustomRule('min_summary', '摘要至少 5 个字符', check_total_words),
        ),
    )
    bad = validate_structured_output('{"meta": {"summary": "短"}}', schema)
    assert bad.ok is False
    assert bad.issues[0].code is ValidationErrorCode.BUSINESS_RULE_VIOLATION

    good = validate_structured_output(
        '{"meta": {"summary": "这是一段足够长的摘要"}}', schema
    )
    assert good.ok is True
    assert good.data == {'meta': {'summary': '这是一段足够长的摘要'}}
