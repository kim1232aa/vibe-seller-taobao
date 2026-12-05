from __future__ import annotations

import importlib

import pytest

from app.taobao_collect import compile_execution, load_recipe, run_dsl, run_ops
from app.taobao_collect.models import RpaError
from tests.unit.test_collect_capabilities import no_sleep, recipe, row

pytestmark = pytest.mark.unit


async def test_inventory_header_row_is_ignored_and_final_page_must_be_reached():
    loaded = load_recipe('tb_inventory_product')
    plan = compile_execution(loaded['raw'], params={'scope': 'all'})
    plan['ops'] = [
        {'op': 'eval', 'expr': 'page', 'output_key': 'inventory_pagination'},
        {'op': 'eval', 'expr': 'rows', 'output_key': 'inventory_rows'},
    ]

    async def send(_method, params):
        value = (
            '1/3'
            if params['expression'] == 'page'
            else [
                {key: '' for key in row()},
                row(),
            ]
        )
        return {'result': {'value': value}}

    result = await run_ops(plan, send=send, sleep=no_sleep)
    assert not result.ok
    assert result.code == 'INVENTORY_CAPTURE_FAILED'
    assert 'final page' in result.error


async def test_top_query_parameters_are_validated_at_compile_time():
    loaded = load_recipe('tb_shop_top_items')
    with pytest.raises(RpaError) as err:
        compile_execution(
            loaded['raw'],
            params={
                'page': "1';alert('acme');'",
                'shopId': '100000000001',
            },
        )
    assert err.value.code == 'INVALID_DSL'


async def test_unknown_after_handler_never_silently_disappears(monkeypatch):
    caps = importlib.import_module('app.taobao_collect.capabilities')
    monkeypatch.setitem(caps.AFTER_HANDLERS, 'acme_unimplemented', lambda: None)

    async def send(_method, _params):
        return {'result': {'value': {'ok': True, 'value': 'acme'}}}

    result = await run_dsl(
        recipe(after=['acme_unimplemented']),
        send=send,
        sleep=no_sleep,
    )
    assert not result.ok
    assert result.code == 'UNSUPPORTED_CAPABILITY'


@pytest.mark.parametrize('bad', ['pdd_decrypt', [], None])
def test_invalid_capabilities_container_is_structured_error(bad):
    dsl = recipe()
    dsl['collection']['capabilities'] = bad
    with pytest.raises(RpaError) as err:
        compile_execution(dsl)
    assert err.value.code == 'INVALID_DSL'
