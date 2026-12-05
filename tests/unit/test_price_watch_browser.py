from __future__ import annotations

import importlib
import json
import subprocess

import pytest

pytestmark = pytest.mark.unit


def module():
    assert importlib.util.find_spec('app.taobao_collect.price_watch_browser')
    return importlib.import_module('app.taobao_collect.price_watch_browser')


def test_public_price_script_rejects_challenge_and_ambiguous_candidates():
    mod = module()
    expr = mod.price_expression('')
    harness = r"""
      const expr = JSON.parse(process.argv[1]);
      global.location = {href:'https://item.taobao.com/item.htm?id=100000000001',
        hostname:'item.taobao.com'};
      let text = '', prices = [];
      global.document = {
        get body() { return {innerText: text}; },
        querySelectorAll: (s) => s.includes('iframe') ? [] : prices.map(p => ({
          innerText:p, getAttribute:()=>null,
          getClientRects:()=>[{}],
        })),
      };
      global.getComputedStyle = () => ({visibility:'visible',display:'block'});
      function read(t, p) {text=t; prices=p; return eval(expr);}
      process.stdout.write(JSON.stringify([
        read('请拖动滑块完成验证', ['100']),
        read('', ['100', '80']), read('', ['100']),
        read('登录后查看', ['100']),
      ]));
    """
    result = subprocess.run(
        ['node', '-e', harness, json.dumps(expr)],
        capture_output=True,
        text=True,
        check=True,
        encoding='utf-8',
    )
    blocked, ambiguous, valid, login = json.loads(result.stdout)
    assert blocked['status'] == 'human_required'
    assert ambiguous['status'] == 'error'
    assert valid['price_text'] == '100'
    assert login['status'] == 'human_required'
    assert login['reason'] == 'login_required'


async def test_sampler_reuses_recipe_executor_and_retains_human_tab(
    monkeypatch,
):
    mod = module()
    watch = {
        'id': 'watch-acme',
        'url': 'https://item.taobao.com/item.htm?id=100000000001',
        'price_selector': '',
    }

    class Lease:
        closed = False
        page = None

        async def close(self):
            self.closed = True

        async def send(self, method, params):
            if method == 'Page.navigate':
                return {'frameId': 'acme'}
            if params.get('expression') == 'location.href':
                return {'result': {'value': watch['url']}}
            return {
                'result': {
                    'value': {
                        'ok': True,
                        'value': {
                            'status': 'human_required',
                            'message': '请人工验证',
                        },
                    }
                }
            }

    lease = Lease()

    async def open_lease(_watch):
        return lease

    async def no_sleep(_ms):
        pass

    monkeypatch.setattr(mod, '_open_lease', open_lease)
    result = await mod.collect_public_price(watch, sleep=no_sleep)
    assert result['status'] == 'human_required'
    assert not lease.closed
    assert mod._HUMAN_SESSIONS.pop(watch['id']) is lease
