"""A vision model that cannot see pixels must be refused before it writes a
brief or a verdict: Magpie's ``auto/qwen4-max`` once answered "White" for a
solid red square and invented a tote bag for a nose-strip photo."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
from PIL import Image
import pytest

from app.main_3_4 import auto_brief, sight_check, vision_reviewer
from app.main_3_4.ai_generator_prompts import AIGenerationError
from app.main_3_4.review import AIReviewVerdict, VisionReviewInput

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fresh_cache():
    sight_check.clear_cache()
    yield
    sight_check.clear_cache()


def _client(answer: str | None, *, status: int = 200, calls: list | None = None):
    async def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if answer is None:
            raise httpx.ConnectError('down', request=request)
        body: Any = {'choices': [{'message': {'content': answer}}]}
        return httpx.Response(status, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_model_that_names_red_is_seeing():
    async with _client('Red.') as client:
        result = await sight_check.check_model_sees(
            'auto/m', base='https://gw.example.com', keys=['k'], gateway_model='m', client=client
        )
    assert result.sees is True


async def test_model_that_misses_red_is_blind_and_cached():
    calls: list = []
    async with _client('White', calls=calls) as client:
        first = await sight_check.check_model_sees(
            'auto/blind', base='https://gw.example.com', keys=['k'], gateway_model='blind', client=client
        )
        second = await sight_check.check_model_sees(
            'auto/blind', base='https://gw.example.com', keys=['k'], gateway_model='blind', client=client
        )
    assert first.sees is False and second.sees is False
    assert 'White' in first.answer
    assert len(calls) == 1


async def test_transport_failure_is_unknown_not_blind():
    async with _client(None) as client:
        result = await sight_check.check_model_sees(
            'auto/flaky', base='https://gw.example.com', keys=['k'], gateway_model='flaky', client=client
        )
    assert result.sees is None


async def test_http_error_is_unknown_and_not_cached():
    calls: list = []
    async with _client('Red', status=500, calls=calls) as client:
        first = await sight_check.check_model_sees(
            'auto/m5', base='https://gw.example.com', keys=['k'], gateway_model='m5', client=client
        )
        await sight_check.check_model_sees(
            'auto/m5', base='https://gw.example.com', keys=['k'], gateway_model='m5', client=client
        )
    assert first.sees is None
    assert len(calls) == 2


async def test_probe_sends_an_image():
    calls: list = []
    async with _client('red', calls=calls) as client:
        await sight_check.check_model_sees(
            'auto/m', base='https://gw.example.com', keys=['k'], gateway_model='m', client=client
        )

    body = json.loads(calls[0].content)
    parts = body['messages'][0]['content']
    assert any(p.get('type') == 'image_url' for p in parts)
    assert body['model'] == 'm'
    assert calls[0].headers['authorization'] == 'Bearer k'


def test_answer_parsing_is_strict():
    assert sight_check.names_red('Red') is True
    assert sight_check.names_red('The image is red.') is True
    assert sight_check.names_red('红色') is True
    assert sight_check.names_red('White') is False
    assert sight_check.names_red('reddish white') is False
    assert sight_check.names_red('') is False


async def test_brief_refuses_a_blind_model(monkeypatch: pytest.MonkeyPatch, tmp_path):

    img = tmp_path / 'ref.jpg'
    Image.new('RGB', (64, 64), 'white').save(img)

    async def blind(*_a, **_k):
        return SimpleNamespace(sees=False, answer='White')

    monkeypatch.setattr(auto_brief, 'check_model_sees', blind)
    monkeypatch.setattr(
        auto_brief,
        '_resolve_brief_gateway_keys',
        lambda model: ('https://gw.example.com', ['k'], 'blind'),
    )
    with pytest.raises(AIGenerationError) as exc:
        await auto_brief.write_auto_brief(img, model='auto/blind')
    assert 'auto/blind' in str(exc.value)


async def test_reviewer_never_passes_with_a_blind_model(monkeypatch: pytest.MonkeyPatch, tmp_path):

    cand = tmp_path / 'c.jpg'
    Image.new('RGB', (750, 1000), 'white').save(cand)

    async def blind(*_a, **_k):
        return SimpleNamespace(sees=False, answer='White')

    async def must_not_post(*_a, **_k):
        raise AssertionError('a blind model must not be asked for a verdict')

    monkeypatch.setattr(vision_reviewer, 'check_model_sees', blind)
    reviewer = vision_reviewer.MagpieVisionReviewer(
        api_key='k', base_url='https://gw.example.com', model='auto/blind'
    )
    monkeypatch.setattr(reviewer, '_post', must_not_post)
    outcome = await reviewer.inspect(VisionReviewInput(
        item_id='1', title='t', candidate_image_path=str(cand)
    ))
    assert outcome.verdict == AIReviewVerdict.NEEDS_HUMAN
    assert any(r.startswith('model_cannot_see_images') for r in outcome.reasons)
