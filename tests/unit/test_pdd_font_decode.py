"""Unit tests for PDD spider-font glyph decode (offline, fake CDP).

These tests pin the restored behavior: private-use code points are
replaced with digits via a single page evaluate, unknown glyphs fail
loudly, and recipes that do not declare ``pdd_decrypt`` (or pages
without private-use characters) are left untouched. They are written
to catch a regression back to "list code points only".
"""

from __future__ import annotations

import json

import pytest

from app.taobao_collect import run_dsl, run_ops
from app.taobao_collect.capabilities import CapabilityRunner
from app.taobao_collect.font_decode import (
    FONT_DECODE_EXPR_FN,
    font_decode_expression,
    is_font_decode_expression,
)
from app.taobao_collect.models import RpaError
from app.taobao_collect.protected_text import (
    decode_private_use_text,
    private_use_codes,
)

pytestmark = pytest.mark.unit


async def no_sleep(_ms):
    pass


def recipe(*, after=None, steps=None):
    return {
        'id': 'acme_font_decode',
        'template': {
            'steps': steps
            or [
                {
                    'action': 'evaluate',
                    'expression': 'return null;',
                    'outputKey': 'text',
                }
            ],
        },
        'collection': {
            'capabilities': {'before': [], 'after': after or []},
        },
    }


def decode_reply(mapping, **extra):
    payload = {
        'ok': True,
        'mapping': mapping,
        'referenceFamily': 'spider-font',
        'decoded': len(mapping),
        'conflicts': [],
        'unresolved': [],
    }
    payload.update(extra)
    return {'result': {'value': payload}}


def is_probe(params) -> bool:
    return is_font_decode_expression(params.get('expression'))


async def test_expression_is_single_iife_injection():
    codes = ['U+E001', 'U+E3F7']
    expr = font_decode_expression(codes)
    assert expr.startswith('(')
    assert json.dumps(codes) in expr
    assert expr.count(FONT_DECODE_EXPR_FN) == 1
    assert is_font_decode_expression(expr)
    # The injected script must keep the upstream matcher: 32x48 grid,
    # IoU thresholds, family fallback, symbol list.
    for marker in (
        'FAMILY_FALLBACK',
        'spider-font',
        'W = 32, H = 48',
        'iou',
        '0.55',
        '0.06',
        'SYMBOLS',
    ):
        assert marker in FONT_DECODE_EXPR_FN


def test_private_use_codes_sorted_and_deduped():
    text = '\ue3f7甲\ue001\ue3f7'
    assert private_use_codes(text) == ['U+E001', 'U+E3F7']
    assert private_use_codes({'a': ['ok', 3]}) == []


def test_decode_private_use_text_unknown_becomes_marker():
    mapping = {'E001': '1'}
    assert decode_private_use_text('\ue001\ue0025', mapping) == '1[?U+E002]5'
    assert decode_private_use_text('12.00', mapping) == '12.00'
    # Bare-hex and U+-prefixed keys both work (upstream dual keying).
    assert decode_private_use_text('\ue001', {'U+E001': '7'}) == '7'


async def test_runner_replaces_known_codepoints_and_reports_stats():
    outputs = {'text': {'rows': [{'price': '\ue001\ue0025'}], 'count': 3}}
    probes = []

    async def evaluate(expr):
        probes.append(expr)
        return {
            'ok': True,
            'mapping': {'E001': '1', 'E002': '2'},
            'referenceFamily': 'spider-font',
            'conflicts': [],
        }

    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    runner.bind_evaluate(evaluate)
    await runner.after()
    assert len(probes) == 1
    assert is_font_decode_expression(probes[0])
    # The private-use characters are gone; digits are in their place.
    assert outputs['text']['rows'][0]['price'] == '125'
    stats = runner.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt'
    assert stats['mapping'] == {'E001': '1', 'E002': '2'}
    assert stats['decodedCodes'] == 2
    assert stats['totalCodes'] == 2
    assert stats['unresolved'] == []
    assert stats['replacedLeaves'] >= 1
    assert stats['codes'] == ['U+E001', 'U+E002']
    assert stats['referenceFamily'] == 'spider-font'


async def test_runner_no_private_use_returns_outputs_unchanged():
    outputs = {'text': '12.00', 'n': 3}
    probes = []

    async def evaluate(expr):
        probes.append(expr)
        return {'ok': True, 'mapping': {}}

    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    runner.bind_evaluate(evaluate)
    await runner.after()
    assert probes == []
    assert outputs == {'text': '12.00', 'n': 3}
    assert runner.postprocess['pdd_decrypt']['action'] == 'skip'
    assert (
        runner.postprocess['pdd_decrypt']['reason']
        == 'no-private-use-characters'
    )


async def test_runner_unknown_glyph_is_explicit_failure():
    outputs = {'text': '\ue001\ue002'}

    async def evaluate(_expr):
        return {'ok': True, 'mapping': {}, 'conflicts': []}

    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    runner.bind_evaluate(evaluate)
    with pytest.raises(RpaError) as err:
        await runner.after()
    assert err.value.code == 'PDD_FONT_DECRYPT_FAILED'
    assert err.value.step_id == 'after:pdd_decrypt'
    assert runner.postprocess['pdd_decrypt']['action'] == 'decrypt-failed'
    # Original text is kept, not silently dropped or guessed.
    assert outputs['text'] == '\ue001\ue002'
    assert runner.postprocess['pdd_decrypt']['unresolved'] == [
        'U+E001',
        'U+E002',
    ]


async def test_runner_no_reference_digits_fails_loudly():
    outputs = {'text': '\ue001'}

    async def evaluate(_expr):
        return {
            'ok': False,
            'reason': 'no-reference-digits',
            'tried': ['spider-font', 'sans-serif'],
        }

    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    runner.bind_evaluate(evaluate)
    with pytest.raises(RpaError) as err:
        await runner.after()
    assert err.value.code == 'PDD_FONT_DECRYPT_FAILED'
    stats = runner.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt-failed'
    assert stats['reason'] == 'no-reference-digits'
    assert 'no-reference-digits' in str(err.value)


async def test_runner_partial_decode_marks_remaining_symbols():
    outputs = {'text': '\ue001\ue002'}

    async def evaluate(_expr):
        return {
            'ok': True,
            'mapping': {'E001': '1'},
            'referenceFamily': 'spider-font',
            'conflicts': [],
        }

    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    runner.bind_evaluate(evaluate)
    await runner.after()
    # Digit restored; unknown (likely a symbol) stays visible, not guessed.
    assert outputs['text'] == '1[?U+E002]'
    stats = runner.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt-partial'
    assert stats['decodedCodes'] == 1
    assert stats['totalCodes'] == 2
    assert stats['remaining'] == ['U+E002']
    assert stats['unresolved'] == ['U+E002']


async def test_runner_without_evaluate_transport_fails_not_silent():
    outputs = {'text': '\ue001'}
    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    with pytest.raises(RpaError) as err:
        await runner.after()
    assert err.value.code == 'PDD_FONT_DECRYPT_FAILED'
    assert (
        runner.postprocess['pdd_decrypt']['reason'] == 'no-evaluate-transport'
    )
    assert outputs['text'] == '\ue001'


async def test_runner_eval_exception_fails_loudly():
    outputs = {'text': '\ue001'}

    async def evaluate(_expr):
        raise RuntimeError('page gone')

    runner = CapabilityRunner(
        {
            'dsl': {
                'collection': {
                    'capabilities': {'after': ['pdd_decrypt']},
                }
            },
        },
        outputs,
    )
    runner.bind_evaluate(evaluate)
    with pytest.raises(RpaError) as err:
        await runner.after()
    assert err.value.code == 'PDD_FONT_DECRYPT_FAILED'
    assert 'page gone' in str(err.value)


async def test_recipe_declaring_pdd_decrypt_invokes_decode():
    probes = []

    async def send(_method, params):
        if is_probe(params):
            probes.append(params['expression'])
            return decode_reply({'E001': '1', 'E002': '2'})
        return {'result': {'value': {'ok': True, 'value': '\ue001\ue002 元'}}}

    result = await run_dsl(
        recipe(after=['pdd_decrypt']),
        send=send,
        sleep=no_sleep,
    )
    assert result.ok, result.error
    assert len(probes) == 1
    assert result.outputs['text'] == '12 元'
    stats = result.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt'
    assert stats['decodedCodes'] == 2


async def test_recipe_without_pdd_decrypt_leaves_private_use_untouched():
    probes = []

    async def send(_method, params):
        if is_probe(params):
            probes.append(params['expression'])
            return decode_reply({'E001': '1'})
        return {'result': {'value': {'ok': True, 'value': '\ue001\ue002'}}}

    result = await run_dsl(
        recipe(after=[]),
        send=send,
        sleep=no_sleep,
    )
    assert result.ok
    assert probes == []
    assert result.outputs['text'] == '\ue001\ue002'
    assert 'pdd_decrypt' not in result.postprocess


async def test_run_ops_decodes_and_does_not_list_only_codepoints():
    """Regression guard: listing U+ codes without restoring digits fails."""

    async def send(_method, params):
        if is_probe(params):
            return decode_reply({'E001': '5'})
        return {'result': {'value': {'ok': True, 'value': {'stock': '\ue001'}}}}

    compiled = {
        'recipe_id': 'acme_decode',
        'dsl': {
            'id': 'acme_decode',
            'collection': {
                'capabilities': {'after': ['pdd_decrypt']},
            },
        },
        'ops': [
            {
                'op': 'eval',
                'expr': 'page',
                'output_key': 'text',
                'step_id': 's:eval',
            }
        ],
        'window': {},
        'defaults': {},
        'params': {},
        'preprocess': [],
        'postprocess': ['pdd_decrypt'],
    }
    result = await run_ops(compiled, send=send, sleep=no_sleep)
    assert result.ok, result.error
    # Old behavior would have left {'stock': '\ue001'} (or an unsupported
    # error) — the digit must actually be restored.
    assert result.outputs['text'] == {'stock': '5'}
    assert result.postprocess['pdd_decrypt']['action'] == 'decrypt'
    assert result.postprocess['pdd_decrypt']['mapping'] == {'E001': '5'}


async def test_page_font_lazy_first_empty_then_retry():
    calls = []

    async def send(_method, params):
        if is_probe(params):
            calls.append(1)
            if len(calls) == 1:
                return {'result': {'value': {'ok': True, 'mapping': {}}}}
            return decode_reply({'E001': '9'})
        return {'result': {'value': {'ok': True, 'value': '\ue001'}}}

    sleeps = []

    async def sleep(ms):
        sleeps.append(ms)

    result = await run_dsl(
        recipe(after=['pdd_decrypt']),
        send=send,
        sleep=sleep,
    )
    assert result.ok, result.error
    assert len(calls) == 2
    assert result.outputs['text'] == '9'
    assert result.postprocess['pdd_decrypt']['attempts'] == 2
    assert sleeps  # waited before the retry, matching upstream 600ms


async def test_conflicts_are_surfaced_in_stats():
    async def send(_method, params):
        if is_probe(params):
            return decode_reply(
                {'E001': '1'},
                conflicts=[{'digit': '1', 'codes': ['U+E001', 'U+E002']}],
            )
        return {'result': {'value': {'ok': True, 'value': '\ue001\ue002'}}}

    result = await run_dsl(
        recipe(after=['pdd_decrypt']),
        send=send,
        sleep=no_sleep,
    )
    # Page-side conflict already dropped E002 from the mapping; the run
    # is partial (E002 unresolved) rather than a silent wrong digit.
    assert result.ok, result.error
    stats = result.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt-partial'
    assert stats['conflicts']
    assert stats['remaining'] == ['U+E002']
    assert result.outputs['text'] == '1[?U+E002]'
