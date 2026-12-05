import asyncio
import io
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
from PIL import Image
import pytest

from app import vision
from app.auth import get_current_user
from app.free_studio.service import FreeStudioService, get_free_studio_service
from app.routers.free_studio import router

pytestmark = pytest.mark.unit
_ROOT = '/api/free-studio/prompts'


@pytest.fixture
async def library(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_FAKE', '1')
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    calls = []
    image = io.BytesIO()
    Image.new('RGB', (16, 16), 'white').save(image, format='PNG')

    async def generate(**kwargs):
        calls.append(kwargs['prompt'])
        return image.getvalue()

    service = FreeStudioService(tmp_path / 'studio', generate_fn=generate)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='test-user',
        role='admin',
    )
    app.dependency_overrides[get_free_studio_service] = lambda: service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url='http://test',
    ) as client:
        yield client, service, app, calls
    await service.shutdown()


async def _create(client, **overrides):
    response = await client.post(
        _ROOT,
        json={
            'title': '自用棚拍',
            'category': '商业摄影',
            'prompt': '商品居中，柔和自然光，保留商品外观',
            **overrides,
        },
    )
    assert response.status_code == 201
    return response.json()


async def test_prompt_crud_persists_without_changing_builtins(library):
    client, service, app, _ = library
    before = await client.get(_ROOT)
    assert before.status_code == 200
    builtins = before.json()
    assert builtins and all(r['source'] == 'builtin' for r in builtins)
    created = await _create(client)
    assert created['source'] == 'user'
    ident = created['id']
    assert (await client.get(f'{_ROOT}/{ident}')).json() == created
    updated = await client.put(
        f'{_ROOT}/{ident}',
        json={
            'title': '暖阳棚拍',
            'category': '场景',
            'prompt': '暖阳与木质桌面',
        },
    )
    assert updated.status_code == 200
    assert updated.json()['prompt'] == '暖阳与木质桌面'

    reopened = FreeStudioService(service.storage.root)
    app.dependency_overrides[get_free_studio_service] = lambda: reopened
    rows = (await client.get(_ROOT)).json()
    assert [r for r in rows if r['source'] == 'builtin'] == builtins
    assert next(r for r in rows if r['id'] == ident)['title'] == '暖阳棚拍'
    assert (await client.delete(f'{_ROOT}/{ident}')).status_code == 200
    assert (await client.get(f'{_ROOT}/{ident}')).status_code == 404
    assert (await client.delete(f'{_ROOT}/{ident}')).status_code == 404
    assert (await client.get(_ROOT)).json() == builtins


async def test_builtin_prompts_are_readable_and_immutable(library):
    client, _, _, calls = library
    rows = (await client.get(_ROOT)).json()
    assert isinstance(rows, list) and rows
    item = rows[0]
    ident = item['id']
    assert (await client.get(f'{_ROOT}/{ident}')).json() == item
    generated = await client.post(
        '/api/free-studio/turns',
        json={
            'prompt_template_id': ident,
            'wait': True,
        },
    )
    assert generated.status_code == 200
    assert calls == [item['prompt']]
    assert (await client.delete(f'{_ROOT}/{ident}')).status_code == 403
    assert (
        await client.put(
            f'{_ROOT}/{ident}',
            json={
                'title': '覆盖内置',
                'category': '场景',
                'prompt': '不可覆盖',
            },
        )
    ).status_code == 403
    assert (await client.get(f'{_ROOT}/{ident}')).json() == item


async def test_generation_resolves_user_prompt_and_keeps_snapshot(library):
    client, _, _, calls = library
    created = await _create(client)
    response = await client.post(
        '/api/free-studio/turns',
        json={
            'prompt_template_id': created['id'],
            'count': 1,
            'wait': True,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data['turn']['status'] == 'success'
    assert data['turn']['prompt'] == '商品居中，柔和自然光，保留商品外观'
    assert calls == ['商品居中，柔和自然光，保留商品外观']
    assert (await client.delete(f'{_ROOT}/{created["id"]}')).status_code == 200
    regenerated = await client.post(
        f'/api/free-studio/sessions/{data["session"]["id"]}'
        f'/turns/{data["turn"]["id"]}/regenerate',
        json={'wait': True},
    )
    assert regenerated.status_code == 200
    assert regenerated.json()['turn']['prompt'] == calls[0]
    assert calls == [calls[0], calls[0]]


async def test_edited_selection_uses_visible_prompt(library):
    client, _, _, calls = library
    created = await _create(client)
    response = await client.post(
        '/api/free-studio/turns',
        json={
            'prompt_template_id': created['id'],
            'prompt': '改成冷光摄影',
            'wait': True,
        },
    )
    assert response.status_code == 200
    assert calls == ['改成冷光摄影']
    assert (await client.get(f'{_ROOT}/{created["id"]}')).json()[
        'prompt'
    ] == created['prompt']


async def test_missing_template_and_empty_prompt_do_not_generate(library):
    client, _, _, calls = library
    missing = await client.post(
        '/api/free-studio/turns',
        json={
            'prompt_template_id': 'prompt_missing',
            'wait': True,
        },
    )
    assert missing.status_code == 404
    empty = await client.post('/api/free-studio/turns', json={'prompt': '  '})
    assert empty.status_code == 400
    assert calls == []


@pytest.mark.parametrize(
    'body',
    [
        {'title': ' ', 'prompt': '有效内容'},
        {'title': '标题', 'prompt': ' '},
        {'title': '标题', 'prompt': 'x' * 8001},
    ],
)
async def test_invalid_prompt_records_are_rejected(library, body):
    client, _, _, _ = library
    assert (await client.post(_ROOT, json=body)).status_code == 422
    rows = (await client.get(_ROOT)).json()
    assert all(r['source'] == 'builtin' for r in rows)


async def test_concurrent_creates_do_not_lose_entries(library):
    client, _, _, _ = library
    rows = await asyncio.gather(
        *(_create(client, title=f'模板 {number}') for number in range(8))
    )
    stored = (await client.get(_ROOT)).json()
    assert {r['id'] for r in stored if r['source'] == 'user'} == {
        r['id'] for r in rows
    }
