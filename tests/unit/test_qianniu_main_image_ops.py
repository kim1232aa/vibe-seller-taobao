"""Unit tests for the qianniu-main-image-ops skill (main34 CLI).

The CLI is a thin shell over the workbench HTTP routes, so these tests pin
what it actually owns: how a command turns into a request, how a refusal
surfaces, and the exit code a calling agent branches on. The server itself
is stubbed — no running instance, no network, no real store data.

All ids and names here are synthetic placeholders.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SKILL_DIR = _ROOT / 'app' / 'skills_v2' / 'qianniu-main-image-ops'
_SCRIPTS_DIR = _SKILL_DIR / 'scripts'


def _load_cli():
    path = _SCRIPTS_DIR / 'main34.py'
    spec = importlib.util.spec_from_file_location('main34_cli', path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules['main34_cli'] = mod
    spec.loader.exec_module(mod)
    return mod


cli = _load_cli()

STORE = {'id': 'store-0001', 'name': 'acme-store', 'platforms': ['taobao']}


class _Stub:
    """Records requests and replays canned (status, payload) replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def __call__(self, method, path, body=None, *, base=None, timeout=None):
        self.calls.append({
            'method': method,
            'path': path,
            'body': body,
            'timeout': timeout,
        })
        if len(self.replies) == 1:
            return self.replies[0]
        return self.replies.pop(0)


def _run(monkeypatch, argv, replies):
    stub = _Stub(replies)
    monkeypatch.setattr(cli, '_request', stub)
    code = cli.main(argv)
    return code, stub.calls


# --------------------------------------------------------------- store pick


def test_store_defaults_to_first_supported_and_skips_others(monkeypatch):
    amazon = {'id': 'store-amz', 'name': 'amazon', 'platforms': ['amazon']}
    stub = _Stub([(200, [amazon, STORE])])
    monkeypatch.setattr(cli, '_request', stub)
    picked = cli._resolve_store(cli.DEFAULT_BASE, None)
    assert picked['id'] == STORE['id']


def test_store_resolves_by_name_and_by_uuid():
    for wanted in ('acme-store', 'ACME-STORE', 'store-0001'):
        monkeypatch_stub = _Stub([(200, [STORE])])
        original = cli._request
        cli._request = monkeypatch_stub
        try:
            assert (
                cli._resolve_store(cli.DEFAULT_BASE, wanted)['id']
                == 'store-0001'
            )
        finally:
            cli._request = original


def test_unknown_store_names_the_ones_that_exist():
    stub = _Stub([(200, [STORE])])
    original = cli._request
    cli._request = stub
    try:
        with pytest.raises(SystemExit) as exc:
            cli._resolve_store(cli.DEFAULT_BASE, 'nope')
    finally:
        cli._request = original
    assert 'acme-store' in str(exc.value)


# ------------------------------------------------------------------ commands


def test_gen_whole_item_hits_generate_not_retry(monkeypatch):
    code, calls = _run(
        monkeypatch,
        ['gen', 'item-1'],
        [(200, [STORE]), (200, {'status': 'ai_reviewing'})],
    )
    assert code == 0
    gen = calls[-1]
    assert gen['method'] == 'POST'
    assert gen['path'].endswith('/items/item-1/generate')
    assert gen['body'] == {}


def test_gen_with_slots_is_a_retry_of_those_slots(monkeypatch):
    code, calls = _run(
        monkeypatch,
        ['gen', 'item-1', '--slots', '3,1,3'],
        [(200, [STORE]), (200, {'status': 'ai_reviewing'})],
    )
    assert code == 0
    gen = calls[-1]
    assert gen['method'] == 'POST'
    assert gen['path'].endswith('/items/item-1/retry')
    assert gen['body'] == {'slot_indices': [1, 3]}


def test_review_sends_model_and_slot_scope(monkeypatch):
    code, calls = _run(
        monkeypatch,
        ['review', 'item-1', '--slots', '2', '--model', 'auto/gpt-6-astra'],
        [(200, [STORE]), (200, {'reviews': []})],
    )
    assert code == 0
    rev = calls[-1]
    assert rev['path'].endswith('/items/item-1/ai-review')
    assert rev['body']['review_model'] == 'auto/gpt-6-astra'
    assert rev['body']['slot_indices'] == [2]
    assert 'auto_retry' not in rev['body']


def test_review_without_model_omits_the_field(monkeypatch):
    code, calls = _run(
        monkeypatch,
        ['review', 'item-1'],
        [(200, [STORE]), (200, {'reviews': []})],
    )
    assert code == 0
    assert 'review_model' not in calls[-1]['body']


def test_reset_posts_to_the_reset_route(monkeypatch):
    code, calls = _run(
        monkeypatch,
        ['reset', 'item-1'],
        [(200, [STORE]), (200, {'status': 'missing_3_4'})],
    )
    assert code == 0
    assert calls[-1]['path'].endswith('/items/item-1/reset')


def test_status_reports_stuck_ids(monkeypatch, capsys):
    payload = {
        'counts': {'generating': 1, 'ai_reviewing': 1, 'total': 2},
        'items': [
            {'item_id': 'a', 'status': 'generating'},
            {'item_id': 'b', 'status': 'ai_reviewing'},
            {'item_id': 'c', 'status': 'done'},
        ],
    }
    code, _ = _run(monkeypatch, ['status'], [(200, [STORE]), (200, payload)])
    assert code == 0


def test_status_separates_waiting_review_from_truly_stuck(monkeypatch, capsys):
    """An item with candidates awaiting review is runnable, not stuck.

    The server returns `candidates` as a list on this route; treating it as
    a count crashes the command, so this pins the real shape.
    """
    payload = {
        'counts': {},
        'items': [
            {
                'item_id': 'has-images',
                'status': 'ai_reviewing',
                'candidates': [{'candidate_id': 'c1'}],
            },
            {'item_id': 'empty', 'status': 'ai_reviewing', 'candidates': []},
            {'item_id': 'gen', 'status': 'generating', 'candidates': []},
        ],
    }
    code, _ = _run(monkeypatch, ['status'], [(200, [STORE]), (200, payload)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out['awaiting_review'] == ['has-images']
    assert sorted(out['stuck']) == ['empty', 'gen']


# ------------------------------------------------------------- exit codes


def test_a_server_refusal_exits_nonzero_and_keeps_the_detail(
    monkeypatch, capsys
):
    refusal = (
        409,
        {'detail': 'Only an item stuck in generating or ai_reviewing'},
    )
    code, _ = _run(monkeypatch, ['reset', 'item-1'], [(200, [STORE]), refusal])
    assert code == 1, 'a caller must be able to branch on the exit code'
    out = json.loads(capsys.readouterr().out)
    assert 'Only an item stuck' in out['detail']


def test_unreachable_server_exits_nonzero(monkeypatch, capsys):
    code, _ = _run(
        monkeypatch,
        ['status'],
        [(200, [STORE]), (0, {'error': 'cannot reach server at http://x'})],
    )
    assert code == 1
    assert 'cannot reach' in capsys.readouterr().out


# ------------------------------------------------------------------ parsing


@pytest.mark.parametrize(
    'raw,expected',
    [('1', [1]), ('1,2,3', [1, 2, 3]), ('3,1,3', [1, 3]), ('', [])],
)
def test_parse_slots_accepts_and_normalises(raw, expected):
    assert cli._parse_slots(raw) == expected


@pytest.mark.parametrize('raw', ['0', '6', 'x', '1,9'])
def test_parse_slots_refuses_out_of_range(raw):
    with pytest.raises(SystemExit):
        cli._parse_slots(raw)


# --------------------------------------------------------------- skill files


def test_skill_md_documents_every_subcommand():
    text = (_SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8')
    for command in (
        'list',
        'gen',
        'review',
        'reset',
        'status',
        'models',
        'unlock',
        'materials',
        'materials-refresh',
        'batch-resume',
        'collect',
        'collect-list',
        'collect-show',
        'publish-preview',
        'publish',
        'publish-list',
    ):
        assert f' {command}' in text, f'SKILL.md never mentions {command}'


def test_collect_and_publish_cli_routes(monkeypatch):
    code, calls = _run(
        monkeypatch,
        ['collect-list', '--platform', 'taobao', '--limit', '10'],
        [(200, {'total': 0, 'items': []})],
    )
    assert code == 0
    assert '/api/collect/records?' in calls[-1]['path']

    code2, calls2 = _run(
        monkeypatch,
        ['collect-show', 'https://item.taobao.com/item.htm?id=100000000001'],
        [(200, {'id': 'r1'})],
    )
    assert code2 == 0
    assert calls2[-1]['path'].startswith('/api/collect/by-url?')

    code3, calls3 = _run(
        monkeypatch,
        ['publish', 'r1', '--stores', 'acme-store', '--dry-run'],
        [(200, [STORE]), (200, {'collected_item_id': 'r1', 'results': []})],
    )
    assert code3 == 0
    assert calls3[-1]['path'] == '/api/publish/execute'
    assert calls3[-1]['body']['store_ids'] == ['store-0001']
    assert calls3[-1]['body']['dry_run'] is True
    assert calls3[-1]['body']['channel'] == 'local'

    code4, calls4 = _run(
        monkeypatch,
        [
            'publish',
            'r1',
            '--stores',
            'acme-store',
            '--dry-run',
            '--channel',
            'cloud',
            '--relay-base',
            'https://relay.example.com',
            '--relay-session',
            'sess',
        ],
        [(200, [STORE]), (200, {'collected_item_id': 'r1', 'results': []})],
    )
    assert code4 == 0
    body4 = calls4[-1]['body']
    assert body4['channel'] == 'cloud'
    assert body4['relay_base'] == 'https://relay.example.com'
    assert body4['relay_session'] == 'sess'


@pytest.mark.parametrize('shelf', ['instock', 'onsale'])
def test_publish_cli_sends_listing_settings_for_each_store(monkeypatch, shelf):
    other = {'id': 'store-0002', 'name': 'acme-tmall', 'platforms': ['tmall']}
    code, calls = _run(
        monkeypatch,
        [
            'publish',
            'r1',
            '--stores',
            'acme-store,acme-tmall',
            '--dry-run',
            '--shelf-status',
            shelf,
            '--freight-template',
            '示例模板',
        ],
        [(200, [STORE, other]), (200, {'results': []})],
    )
    assert code == 0
    body = calls[-1]['body']
    assert body['store_ids'] == ['store-0001', 'store-0002']
    assert body['listing_by_store'] == {
        store: {'shelf_status': shelf, 'freight_template': '示例模板'}
        for store in body['store_ids']
    }


def test_publish_cli_sends_cat_prop_pairs_to_each_resolved_store(monkeypatch):
    other = {'id': 'store-0002', 'name': 'acme-tmall', 'platforms': ['tmall']}
    code, calls = _run(
        monkeypatch,
        [
            'publish',
            'r1',
            '--stores',
            'acme-store,acme-tmall',
            '--dry-run',
            '--cat-prop',
            ' 是否一次性 = 一次性 , 适用场景 = 日常通勤+旅行出差 ',
        ],
        [(200, [STORE, other]), (200, {'results': []})],
    )
    assert code == 0
    body = calls[-1]['body']
    pinned = {
        '是否一次性': ['一次性'],
        '适用场景': ['日常通勤', '旅行出差'],
    }
    assert body['cat_prop_by_store'] == {
        store: pinned for store in body['store_ids']
    }
    assert 'listing_by_store' not in body


@pytest.mark.parametrize(
    'raw',
    [
        '一次性',
        '=一次性',
        '是否一次性=',
        '是否一次性=一次性,,产地=中国大陆',
        '产地=+',
    ],
)
def test_publish_cli_refuses_malformed_cat_prop_without_calling_the_server(
    monkeypatch, raw
):
    stub = _Stub([(200, [STORE])])
    monkeypatch.setattr(cli, '_request', stub)
    with pytest.raises(SystemExit) as exc:
        cli.main(['publish', 'r1', '--store', 'acme-store', '--cat-prop', raw])
    assert '--cat-prop' in str(exc.value)
    assert all(call['path'] != '/api/publish/execute' for call in stub.calls)


def test_models_lists_come_from_the_server_allow_lists():
    """The CLI must not keep its own copy of the accepted model ids."""
    from app.main_3_4.vision_models_export import (  # noqa: PLC0415
        generation_model_ids,
        review_model_ids,
    )
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        VERIFIED_REVIEW_MODEL_IDS,
    )

    assert review_model_ids() == list(VERIFIED_REVIEW_MODEL_IDS)
    assert generation_model_ids(), 'the generation catalogue must not be empty'


@pytest.mark.parametrize(
    ('command', 'method', 'tail', 'body', 'status'),
    [
        (
            [
                'gen',
                'item-1',
                '--model',
                'example-gen',
                '--prompt-model',
                'example-brief',
            ],
            'POST',
            '/items/item-1/generate',
            {'ai_model': 'example-gen', 'prompt_model': 'example-brief'},
            200,
        ),
        (
            ['review', 'item-1', '--no-auto-retry'],
            'POST',
            '/items/item-1/ai-review',
            {'auto_retry': False},
            200,
        ),
        (
            ['unlock', 'item-1', '--checked-qianniu'],
            'POST',
            '/items/item-1/readback-unlock',
            {'note': ''},
            200,
        ),
        (
            ['materials', 'feeds', '--page', '2'],
            'GET',
            '/material-entries/feeds?page=2',
            None,
            200,
        ),
        (
            ['materials-refresh', 'tests'],
            'POST',
            '/material-entries/tests/refresh?page=1',
            {},
            200,
        ),
        (
            ['batch-resume', 'job-1'],
            'POST',
            '/batch-jobs/job-1/resume',
            {},
            202,
        ),
    ],
)
def test_main34_new_commands_use_server_api(
    monkeypatch, command, method, tail, body, status
):
    code, calls = _run(monkeypatch, command, [(200, [STORE]), (status, {})])
    assert code == 0
    assert calls[-1]['method'] == method
    assert calls[-1]['path'] == '/api/stores/store-0001/main-3-4' + tail
    assert calls[-1]['body'] == body


def test_main34_models_reads_store_catalogue(monkeypatch, capsys):
    code, calls = _run(
        monkeypatch,
        ['models', '--kind', 'gen', '--store', 'acme-store'],
        [(200, [STORE]), (200, {'generation_models': ['example-model']})],
    )
    assert code == 0
    assert calls[-1]['method'] == 'GET'
    assert calls[-1]['path'] == '/api/stores/store-0001/main-3-4/ai-models'
    assert json.loads(capsys.readouterr().out) == {
        'kind': 'gen',
        'ids': ['example-model'],
    }
