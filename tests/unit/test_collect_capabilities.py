from __future__ import annotations

from copy import deepcopy
import json

import pytest

from app.taobao_collect import compile_execution, load_recipe, run_dsl, run_ops
from app.taobao_collect.font_decode import FONT_DECODE_EXPR_FN
from app.taobao_collect.models import RpaError

pytestmark = pytest.mark.unit


async def no_sleep(_ms):
    pass


def recipe(*, before=None, after=None, steps=None):
    return {
        'id': 'acme_capabilities',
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
            'capabilities': {'before': before or [], 'after': after or []},
            'artifacts': [{'kind': 'raw_envelope'}],
        },
    }


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_unknown_capability_rejected_in_each_phase(phase):
    with pytest.raises(RpaError) as err:
        compile_execution(recipe(**{phase: ['acme_missing']}))
    assert err.value.code == 'UNSUPPORTED_CAPABILITY'
    assert 'acme_missing' in str(err.value)


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_malformed_capability_list_rejected(phase):
    with pytest.raises(RpaError) as err:
        compile_execution(recipe(**{phase: 'pdd_decrypt'}))
    assert err.value.code == 'INVALID_DSL'


async def test_runtime_rechecks_capabilities_before_touching_browser():
    compiled = compile_execution(recipe())
    compiled['postprocess'] = ['acme_missing']

    async def send(_method, _params):
        pytest.fail('unsupported plan must fail before browser I/O')

    result = await run_ops(compiled, send=send, sleep=no_sleep)
    assert not result.ok
    assert result.code == 'UNSUPPORTED_CAPABILITY'


async def test_protected_nested_text_is_decoded_via_font_probe():
    probes: list[str] = []

    async def send(_method, params):
        expr = str(params.get('expression') or '')
        if FONT_DECODE_EXPR_FN[:64] in expr:
            probes.append(expr)
            return {
                'result': {
                    'value': {
                        'ok': True,
                        'mapping': {'E001': '1', 'E002': '2'},
                        'referenceFamily': 'spider-font',
                        'conflicts': [],
                    }
                }
            }
        return {
            'result': {
                'value': {
                    'ok': True,
                    'value': {
                        'rows': [{'price': '\ue001\ue0025'}],
                        'count': 3,
                    },
                }
            }
        }

    result = await run_dsl(
        recipe(after=['pdd_decrypt']),
        send=send,
        sleep=no_sleep,
    )
    assert result.ok, result.error
    assert len(probes) == 1
    assert result.outputs['text'] == {
        'rows': [{'price': '125'}],
        'count': 3,
    }
    stats = result.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt'
    assert stats['mapping'] == {'E001': '1', 'E002': '2'}
    assert stats['decodedCodes'] == 2
    assert stats['totalCodes'] == 2
    assert stats['unresolved'] == []
    assert stats['replacedLeaves'] >= 1


async def test_decrypt_skips_plain_text_without_font_probe():
    reads = 0

    async def send(_method, params):
        nonlocal reads
        reads += 1
        return {'result': {'value': {'ok': True, 'value': '12.00'}}}

    result = await run_dsl(
        recipe(after=['pdd_decrypt']),
        send=send,
        sleep=no_sleep,
    )
    assert result.ok
    assert result.outputs['text'] == '12.00'
    assert result.postprocess['pdd_decrypt']['action'] == 'skip'
    assert reads == 1  # only the recipe's own evaluate; no font probe


@pytest.mark.parametrize('payload', ['\ue001\ue002', {'rows': ['\ue001']}])
async def test_unknown_glyph_is_explicit_failure_not_silent_passthrough(
    payload,
):
    async def send(_method, params):
        if FONT_DECODE_EXPR_FN[:64] in str(params.get('expression') or ''):
            return {
                'result': {
                    'value': {
                        'ok': True,
                        'mapping': {},
                        'conflicts': [],
                    }
                }
            }
        return {'result': {'value': {'ok': True, 'value': payload}}}

    result = await run_dsl(
        recipe(after=['pdd_decrypt']),
        send=send,
        sleep=no_sleep,
    )
    assert not result.ok
    assert result.code == 'PDD_FONT_DECRYPT_FAILED'
    assert result.outputs['text'] == payload
    stats = result.postprocess['pdd_decrypt']
    assert stats['action'] == 'decrypt-failed'
    assert stats['unresolved']


def test_inventory_original_recipe_compiles_with_context():
    loaded = load_recipe('tb_inventory_product')
    plan = compile_execution(
        loaded['raw'],
        params={
            'scope': 'single',
            'productId': '100000000001',
        },
    )
    assert plan['preprocess'] == ['inventory_context']
    assert plan['postprocess'] == ['inventory_capture']


def inventory_steps(pages):
    steps = []
    for index, rows in enumerate(pages):
        suffix = '_next' if index else ''
        for key, value in (
            ('inventory_pagination', f'{index + 1}/{len(pages)}'),
            ('inventory_total', f'共 {sum(map(len, pages))} 件'),
            ('inventory_rows', rows),
        ):
            steps.append({
                'action': 'evaluate',
                'expression': json.dumps(value),
                'outputKey': key + suffix,
            })
    return steps


def row(pid='100000000001', stock='12', reserved='0'):
    return {
        'productIdText': f'商品ID：{pid}',
        'productDetailUrl': f'https://item.taobao.com/item.htm?id={pid}',
        'productName': 'widget-006',
        'availableStock': stock,
        'preDeductedStock': reserved,
    }


async def run_inventory(pages, params):
    steps = inventory_steps(pages)
    queue = iter(json.loads(s['expression']) for s in steps)

    async def send(_method, _params):
        return {'result': {'value': {'ok': True, 'value': next(queue)}}}

    return await run_dsl(
        recipe(
            before=['inventory_context'],
            after=['inventory_capture'],
            steps=steps,
        ),
        params=params,
        send=send,
        sleep=no_sleep,
    )


async def test_inventory_retains_every_page_including_repeated_output_key():
    pages = [[row()], [row('100000000002')], [row('100000000003')]]
    result = await run_inventory(pages, {'scope': 'all'})
    assert result.ok, result.error
    capture = result.outputs['inventory_capture']
    assert capture['schema'] == 'ecommerce.inventory-capture.v1'
    assert [r['product_id'] for r in capture['items']] == [
        '100000000001',
        '100000000002',
        '100000000003',
    ]
    assert capture['items'][0]['available_stock'] == 12
    assert capture['items'][0]['pre_deducted_stock'] == 0
    assert capture['complete'] is True


@pytest.mark.parametrize(
    'pages,code',
    [
        ([[row('100000000002')]], 'INVENTORY_CAPTURE_FAILED'),
        ([[row(), row()]], 'INVENTORY_CAPTURE_FAILED'),
        ([[row(stock='--')]], 'INVENTORY_CAPTURE_FAILED'),
    ],
)
async def test_inventory_single_requires_unique_id_and_numeric_stock(
    pages, code
):
    result = await run_inventory(
        pages,
        {
            'scope': 'single',
            'productId': '100000000001',
        },
    )
    assert not result.ok
    assert result.code == code


async def test_inventory_repeated_page_is_failure_not_truncated_success():
    result = await run_inventory([[row()], [row()]], {'scope': 'all'})
    assert not result.ok
    assert result.code == 'INVENTORY_CAPTURE_FAILED'


async def test_inventory_top_respects_requested_limit():
    result = await run_inventory(
        [[row(), row('100000000002')]],
        {
            'scope': 'top',
            'requestedLimit': 1,
        },
    )
    assert result.ok
    assert len(result.outputs['inventory_capture']['items']) == 1


async def test_missing_inventory_context_is_explicit_failure():
    dsl = recipe(after=['inventory_capture'])
    result = await run_dsl(dsl, send=lambda *_: None, sleep=no_sleep)
    assert not result.ok
    assert result.code == 'INVENTORY_CAPTURE_FAILED'


@pytest.mark.parametrize(
    'params',
    [
        {'scope': 'single', 'productId': 'wrong'},
        {'scope': 'top', 'requestedLimit': 0},
        {'scope': 'all', 'productId': '100000000001'},
    ],
)
async def test_invalid_inventory_context_stops_before_browser(params):
    dsl = recipe(before=['inventory_context'], after=['inventory_capture'])

    async def send(_method, _params):
        pytest.fail('invalid context must stop before browser I/O')

    result = await run_dsl(dsl, params=params, send=send, sleep=no_sleep)
    assert not result.ok
    assert result.code == 'INVALID_DSL'


async def test_runtime_cannot_erase_original_after_declaration():
    compiled = compile_execution(recipe(after=['pdd_decrypt']))
    tampered = deepcopy(compiled)
    tampered['postprocess'] = []

    async def send(_method, _params):
        return {'result': {'value': {'ok': True, 'value': '\ue001'}}}

    result = await run_ops(tampered, send=send, sleep=no_sleep)
    assert not result.ok
    assert result.code == 'INVALID_DSL'
