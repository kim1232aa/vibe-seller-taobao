"""Offline API, batch orchestration, and ZIP export tests for Detail Studio."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import vision
from app.auth import get_current_user, require_admin
from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.storage.memory import MemoryStorageBackend
from app.database import get_db
from app.detail_studio import batch_runner, planner, service
from app.detail_studio.schemas import (
    BatchGenerateDetailRequest,
    CreateDetailProjectRequest,
    DetailAIReviewOut,
    DetailProductProfileOut,
)
from app.models.base import Base
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.material_center import MaterialCenterItem
from app.models.store import Store
from app.models.user import User
from app.routers import chatgpt_core
from app.routers.detail_studio import router

pytestmark = pytest.mark.unit


def _make_image_bytes(
    size: tuple[int, int] = (750, 1000), color=(90, 140, 200)
) -> bytes:
    img = Image.new('RGB', size, color)
    for x in range(min(30, size[0])):
        for y in range(min(30, size[1])):
            img.putpixel((x, y), (240, 230, 220))
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=90)
    return buf.getvalue()


@pytest.fixture
async def client_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('DETAIL_STUDIO_DIR', str(tmp_path / 'detail_studio'))
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'vibe_home'))
    monkeypatch.setattr(
        'app.main_3_4.ecommerce_presets.PRESET_PROMPTS_FILE',
        tmp_path / 'studio_preset_prompts.json',
    )

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async with sessions() as db:
        db.add(
            Store(
                id='acme',
                name='Acme Store',
                browser_backend='chrome',
                platforms='["taobao"]',
            )
        )
        db.add(
            MaterialCenterItem(
                store_id='acme',
                item_id='100000000001',
                title='示例隔热陶瓷杯',
                cover_url='https://example.com/cup.jpg',
                reference_images=[{'slot': 1, 'url': 'https://example.com/cup.jpg'}],
                copy_draft={'sell_point_1': '双层隔热'},
            )
        )
        db.add(
            Main34Item(
                store_id='acme',
                item_id='100000000002',
                title='示例硅藻泥茶垫',
                source_images=json.dumps(['https://example.com/mat.jpg']),
            )
        )
        await db.commit()

    app = FastAPI()
    app.include_router(router)

    async def fake_user():
        return User(id='u1', username='tester', role='admin', password_hash='x')

    async def override_db():
        db = sessions()
        try:
            yield db
        finally:
            await db.close()

    app.dependency_overrides[get_current_user] = fake_user
    app.dependency_overrides[get_db] = override_db

    async def fake_refresh_catalog(*, force: bool = False):
        return None

    monkeypatch.setattr(
        'app.routers.detail_studio.refresh_gateway_catalog',
        fake_refresh_catalog,
    )

    with TestClient(app) as client:
        yield client, sessions, tmp_path

    await engine.dispose()


def test_imported_pool_model_is_selectable_with_custom_generation_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    app.include_router(router)
    app.include_router(chatgpt_core.router)
    admin = User(id='synthetic-user', username='tester', role='admin')
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin

    config = CoreConfig(enabled=True, data_dir=tmp_path / 'pool')
    runtime = BridgeRuntime(
        config, AccountService(MemoryStorageBackend(), config=config),
    )
    monkeypatch.setattr('app.chatgpt_core.runtime._default_runtime', runtime)
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('CHATGPT_ACCESS_TOKEN', raising=False)
    monkeypatch.setattr(
        'app.buyershow.same_conv.importlib.util.find_spec',
        lambda name: object() if name == 'curl_cffi' else None,
    )
    monkeypatch.setattr(
        'app.main_3_4.model_registry.cached_gateway_catalog', lambda: None,
    )

    async def skip_gateway_discovery(*, force: bool = False):
        return None

    monkeypatch.setattr(
        'app.routers.detail_studio.refresh_gateway_catalog',
        skip_gateway_discovery,
    )
    configured = ['example/gateway-image-a', 'example/gateway-image-b']
    vision.save_vision_config(extra={
        'workbench_generation_models': configured,
        'workbench_default_generation_model': configured[1],
    })

    with TestClient(app) as client:
        imported = client.post('/api/chatgpt-core/accounts', json={
            'items': [{
                'access_token': 'synthetic-test-account',
                'type': 'Plus',
                'quota': 120,
            }],
        })
        assert imported.status_code == 200
        assert imported.json()['added'] == 1

        response = client.get('/api/detail-studio/ai-models')
        assert response.status_code == 200
        body = response.json()

    model_id = 'chatgpt-pool/gpt-image-2'
    assert body['chatgpt_pool']['available'] is True
    assert body['generation_models'] == [*configured, model_id]
    assert body['default_generation_model'] == configured[1]
    assert body['model_labels'][model_id] == 'ChatGPT 号池 / GPT Image 2'
    assert model_id in body['model_capabilities']


def test_models_store_items_and_seven_slot_crud(client_ctx) -> None:
    client, _sessions, _tmp = client_ctx

    m_resp = client.get('/api/detail-studio/ai-models')
    assert m_resp.status_code == 200
    m_data = m_resp.json()
    assert 'generation_models' in m_data
    assert 'model_capabilities' in m_data
    assert m_data['spec']['default_width_px'] == 750
    assert m_data['spec']['default_resolution'] == '2K'
    assert 620 in m_data['spec']['allowed_widths']
    assert len(m_data['spec']['unverified_notes']) >= 1

    s_resp = client.get('/api/detail-studio/store-items?store_id=acme')
    assert s_resp.status_code == 200
    items = s_resp.json()
    assert [i['item_id'] for i in items] == ['100000000001', '100000000002']

    c_resp = client.post(
        '/api/detail-studio/projects',
        json={
            'store_id': 'acme',
            'item_id': '100000000001',
            'product_name': '示例隔热陶瓷杯',
            'target_width_px': 750,
        },
    )
    assert c_resp.status_code == 200
    proj = c_resp.json()
    assert len(proj['slots']) == 7
    assert [s['slot_id'] for s in proj['slots']] == [
        'detail_01',
        'detail_02',
        'detail_03',
        'detail_04',
        'detail_05',
        'detail_06',
        'detail_07',
    ]

    up_resp = client.post(
        f'/api/detail-studio/projects/{proj["id"]}/references/upload',
        files=[('files', ('cup.jpg', _make_image_bytes((800, 800)), 'image/jpeg'))],
    )
    assert up_resp.status_code == 200
    assert len(up_resp.json()['references']) == 1

    plan_resp = client.post(
        f'/api/detail-studio/projects/{proj["id"]}/plan',
        json={
            'use_ai_extract': False,
            'product_name': '示例隔热陶瓷杯',
            'selling_points': ['双层防烫', '细腻哑光釉'],
            'preset_style': '暖阳轻奢侘寂风',
            'user_hints': '突出温暖桌面光影',
        },
    )
    assert plan_resp.status_code == 200
    planned = plan_resp.json()
    assert '示例隔热陶瓷杯' in planned['slots'][0]['prompt']
    assert '突出温暖桌面光影' in planned['slots'][0]['prompt']


async def test_batch_generate_review_export_and_main34_isolation(
    client_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, sessions, tmp_path = client_ctx

    create = client.post(
        '/api/detail-studio/projects',
        json={
            'store_id': 'acme',
            'item_id': '100000000001',
            'product_name': '示例隔热陶瓷杯',
            'target_width_px': 750,
        },
    )
    project_id = create.json()['id']
    client.post(
        f'/api/detail-studio/projects/{project_id}/references/upload',
        files=[('files', ('cup.jpg', _make_image_bytes((800, 800)), 'image/jpeg'))],
    )

    gen_calls: list[str] = []

    async def fake_generate_slot_image(**kwargs):
        gen_calls.append(kwargs['stage_name'])
        return {
            'image_bytes': _make_image_bytes((750, 1000)),
            'width': 750,
            'height': 1000,
            'raw_width': 1500,
            'raw_height': 2000,
            'size_bytes': 12345,
            'model_used': 'fake/model',
            'prompt_used': kwargs['prompt'],
        }

    async def fake_review_candidate(**kwargs):
        return DetailAIReviewOut(
            verdict='pass',
            reasons=[],
            checks={'same_product': True, 'compliance_and_safety': True},
            observed_subject='示例隔热陶瓷杯',
            model='fake/reviewer',
        )

    monkeypatch.setattr(
        'app.detail_studio.generator.generate_detail_slot_image',
        fake_generate_slot_image,
    )
    monkeypatch.setattr(
        'app.detail_studio.reviewer.review_detail_candidate',
        fake_review_candidate,
    )

    batch_resp = client.post(
        f'/api/detail-studio/projects/{project_id}/generate-batch',
        json={'only_pending': True, 'concurrency': 3, 'wait': True},
    )
    assert batch_resp.status_code == 200
    done = batch_resp.json()
    assert len(gen_calls) == 7
    assert done['batch_state']['running'] is False
    assert done['batch_state']['succeeded'] == 7
    for slot in done['slots']:
        assert slot['status'] == 'succeeded'
        assert slot['width'] == 750
        assert slot['height'] == 1000
        assert slot['ai_review']['verdict'] == 'pass'

    # Approved-only export rejects before human confirmation
    empty_zip = client.get(
        f'/api/detail-studio/projects/{project_id}/export.zip?approved_only=1'
    )
    assert empty_zip.status_code == 400

    # Approve detail_01 and reject detail_02
    h1 = client.post(
        f'/api/detail-studio/projects/{project_id}/slots/detail_01/human-review',
        json={'decision': 'approve', 'checklist': {'same_product': True}},
    )
    assert h1.status_code == 200
    h2 = client.post(
        f'/api/detail-studio/projects/{project_id}/slots/detail_02/human-review',
        json={'decision': 'reject', 'note': '细节不够清晰'},
    )
    assert h2.status_code == 200

    # Full ZIP has all 7 images + detail_manifest.txt
    full_zip = client.get(
        f'/api/detail-studio/projects/{project_id}/export.zip'
    )
    assert full_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(full_zip.content)) as zf:
        names = zf.namelist()
        assert 'detail_manifest.txt' in names
        jpgs = [n for n in names if n.endswith('.jpg')]
        assert len(jpgs) == 7

    # Approved-only ZIP has exactly 1 image + manifest
    app_zip = client.get(
        f'/api/detail-studio/projects/{project_id}/export.zip?approved_only=1'
    )
    assert app_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(app_zip.content)) as zf:
        jpgs = [n for n in zf.namelist() if n.endswith('.jpg')]
        assert len(jpgs) == 1
        assert jpgs[0].startswith('01_')

    # Confirm zero pollution in main_3_4 candidates & directory
    async with sessions() as db:
        m34_count = (
            await db.execute(select(func.count()).select_from(Main34Candidate))
        ).scalar_one()
        assert m34_count == 0
    assert not (tmp_path / 'vibe_home' / 'main_3_4').exists()


def test_model_change_normalizes_saved_slots_before_batch(
    client_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _sessions, _tmp = client_ctx
    create = client.post(
        '/api/detail-studio/projects',
        json={'ai_model': 'doubao-seedream-4-5'},
    ).raise_for_status().json()
    path = f'/api/detail-studio/projects/{create["id"]}'
    slot_path = f'{path}/slots/detail_01'
    client.post(
        f'{path}/references/upload',
        files={'files': ('cup.jpg', _make_image_bytes(), 'image/jpeg')},
    ).raise_for_status()
    client.put(
        slot_path,
        json={'resolution': '4K', 'aspect_ratio': '21:9', 'prompt': '测试提示词'},
    ).raise_for_status()
    rejected = client.put(
        slot_path, json={'resolution': 'rec', 'aspect_ratio': '9:16'}
    )
    assert rejected.status_code == 400
    assert rejected.json()['detail']['code'] == 'INVALID_SIZE_COMBINATION'

    calls: list[tuple[str, str, str]] = []

    async def fake_generate_slot_image(**kwargs):
        calls.append((
            kwargs['model'], kwargs['resolution'], kwargs['aspect_ratio']
        ))
        return {
            'image_bytes': _make_image_bytes(),
            'width': 750,
            'height': 1000,
            'size_bytes': 1000,
        }

    monkeypatch.setattr(
        'app.detail_studio.generator.generate_detail_slot_image',
        fake_generate_slot_image,
    )
    model = 'qwen_image_2_0_pro'
    # The workbench saves configuration, then starts a batch without a size override.
    saved = client.patch(path, json={
        'ai_model': model,
        'default_resolution': 'rec',
        'default_aspect_ratio': '3:4',
    }).raise_for_status().json()
    done = client.post(f'{path}/generate-batch', json={
        'only_pending': True,
        'wait': True,
        'auto_review': False,
    }).raise_for_status().json()
    batch = done['batch_state']
    assert batch['succeeded'] == 7, (batch['succeeded'], batch['failed'])
    assert calls == [(model, 'rec', '3:4')] * 7
    assert all(
        (slot['resolution'], slot['aspect_ratio']) == ('rec', '3:4')
        for slot in saved['slots']
    )
    assert saved['slots'][0]['prompt'] == '测试提示词'
    edited = client.put(
        slot_path, json={'resolution': 'rec', 'aspect_ratio': '9:16'}
    ).raise_for_status().json()
    assert edited['slots'][0]['aspect_ratio'] == '9:16'

    old_model = 'doubao-seedream-4-5'
    capabilities = client.get(
        '/api/detail-studio/model-capabilities', params={'model_id': old_model}
    ).raise_for_status().json()
    assert {
        row['value']: row['default_aspect'] for row in capabilities['resolutions']
    } == {'2K': '3:4', '4K': '1:1'}
    image = client.get(edited['slots'][0]['image_url']).raise_for_status()
    restored = (
        client.patch(path, json={'ai_model': old_model}).raise_for_status().json()
    )
    assert restored['default_resolution'] == '2K'
    restored_slot = restored['slots'][0]
    assert restored_slot['resolution'] == '2K'
    assert restored_slot['aspect_ratio'] == '9:16'
    assert restored_slot['status'] == 'succeeded'
    assert restored_slot['image_rel_path'] == done['slots'][0]['image_rel_path']
    assert (
        client.get(restored_slot['image_url']).raise_for_status().content
        == image.content
    )


async def test_refine_and_ai_extract_and_delete(
    client_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _sessions, _tmp = client_ctx
    proj = client.post(
        '/api/detail-studio/projects',
        json={'product_name': '测试茶具'},
    ).json()
    pid = proj['id']
    client.post(
        f'/api/detail-studio/projects/{pid}/references/upload',
        files=[('files', ('tea.jpg', _make_image_bytes((800, 800)), 'image/jpeg'))],
    )

    async def fake_extract(**kwargs):
        return (
            {'product_name': '手绘陶瓷茶壶', 'selling_points': ['手工釉彩']},
            DetailProductProfileOut(
                primary_scene='原木茶台',
                pain_point_test='倾倒茶水不滴漏演示',
                layer_structure='高岭土内胆与磨砂釉面',
            ),
        )

    async def fake_refine(**kwargs):
        return 'AI 优化后的首屏海报提示词：突出茶壶倾倒质感'

    monkeypatch.setattr(
        planner, 'extract_detail_product_info', fake_extract
    )
    monkeypatch.setattr(planner, 'refine_slot_prompt_with_ai', fake_refine)

    p_resp = client.post(
        f'/api/detail-studio/projects/{pid}/plan',
        json={'use_ai_extract': True},
    )
    assert p_resp.status_code == 200
    assert '原木茶台' in p_resp.json()['slots'][0]['prompt']
    assert '倾倒茶水不滴漏演示' in p_resp.json()['slots'][1]['prompt']

    r_resp = client.post(
        f'/api/detail-studio/projects/{pid}/slots/detail_01/refine',
        json={'feedback': '强化倾倒质感'},
    )
    assert r_resp.status_code == 200
    assert (
        r_resp.json()['slots'][0]['prompt']
        == 'AI 优化后的首屏海报提示词：突出茶壶倾倒质感'
    )

    del_resp = client.delete(f'/api/detail-studio/projects/{pid}')
    assert del_resp.status_code == 200
    assert client.get(f'/api/detail-studio/projects/{pid}').status_code == 404


async def test_stop_batch_cancels_remaining_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('DETAIL_STUDIO_DIR', str(tmp_path / 'detail_studio'))

    proj = await service.create_project(
        CreateDetailProjectRequest(product_name='停机测试')
    )
    proj = await service.upload_references(
        proj.id, [('ref.jpg', _make_image_bytes((800, 800)))]
    )

    started: list[str] = []

    async def slow_gen(**kwargs):
        started.append(kwargs['stage_name'])
        await batch_runner.stop_batch_generate(proj.id)
        return {
            'image_bytes': _make_image_bytes((750, 1000)),
            'width': 750,
            'height': 1000,
            'size_bytes': 1000,
            'model_used': 'fake',
        }

    done = await batch_runner.start_batch_generate(
        proj.id,
        BatchGenerateDetailRequest(
            concurrency=1, auto_review=False, wait=True
        ),
        generate_fn=slow_gen,
    )
    assert len(started) == 1
    assert done.batch_state.succeeded == 1
    assert done.batch_state.running is False


def test_composed_detail_archive_slices_long_image_and_keeps_order(client_ctx):
    client, _, _ = client_ctx
    root = '/api/detail-studio/projects'
    project = client.post(root, json={'title': 'Example', 'target_width_px': 750}).raise_for_status().json()
    path = f'{root}/{project["id"]}'
    colors = {'prefix': (215, 30, 30), 'long': (30, 200, 30), 'suffix': (30, 30, 215)}
    for role, color in colors.items():
        size = (375, 1300 if role == 'long' else 100)
        data = _make_image_bytes(size, color)
        saved = client.put(f'{path}/composition/{role}', files={'file': (f'{role}.jpg', data, 'image/jpeg')}).raise_for_status().json()
        assert saved['composition'][role]['width'] == 375
        assert client.get(saved['composition'][role]['url']).status_code == 200
    assert client.get(f'{path}/export.zip').status_code == 400
    assert client.get(f'{path}/export.zip', params={'layout': 'sliced', 'slice_height_px': 0}).status_code == 422
    response = client.get(f'{path}/export.zip', params={'layout': 'sliced', 'slice_height_px': 1200}).raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = [name for name in archive.namelist() if name.endswith('.jpg')]
        assert names == [f'{i:03d}_detail.jpg' for i in range(1, 4)]
        images = [Image.open(io.BytesIO(archive.read(name))) for name in names]
        assert [image.size for image in images] == [(750, 1200), (750, 1200), (750, 600)]
        assert images[0].getpixel((500, 10))[0] > 180
        assert images[1].getpixel((500, 300))[1] > 180
        assert images[-1].getpixel((500, 550))[2] > 180
    assert client.get(f'{path}/export.zip', params={'layout': 'sliced', 'approved_only': True}).status_code == 400
    assert client.delete(f'{path}/composition/long').raise_for_status().json()['composition']['long'] is None


async def test_per_slot_resolution_size_validation_batch_update_and_legacy_compat(
    client_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _sessions, tmp_path = client_ctx

    # Create project bound to Seedream 4.5 (supports 2K/4K; 4K does not allow 3:4)
    proj = (
        client.post(
            '/api/detail-studio/projects',
            json={
                'store_id': 'acme',
                'product_name': '测试分辨率杯垫',
                'ai_model': 'doubao-seedream-4-5',
                'target_width_px': 750,
            },
        )
        .raise_for_status()
        .json()
    )
    pid = proj['id']
    assert proj['default_resolution'] == '2K'
    assert proj['slots'][0]['resolution'] == '2K'

    # Reject illegal (1K or 4K + 3:4) on Seedream 4.5
    bad_tier = client.put(
        f'/api/detail-studio/projects/{pid}/slots/detail_01',
        json={'resolution': '1K', 'aspect_ratio': '3:4'},
    )
    assert bad_tier.status_code == 400
    assert bad_tier.json()['detail']['code'] == 'INVALID_SIZE_COMBINATION'

    bad_combo = client.put(
        f'/api/detail-studio/projects/{pid}/slots/detail_01',
        json={'resolution': '4K', 'aspect_ratio': '3:4'},
    )
    assert bad_combo.status_code == 400
    assert bad_combo.json()['detail']['code'] == 'INVALID_SIZE_COMBINATION'

    # Valid per-slot selections: detail_01=4K 16:9, detail_02=2K 9:16
    s1 = (
        client.put(
            f'/api/detail-studio/projects/{pid}/slots/detail_01',
            json={'resolution': '4K', 'aspect_ratio': '16:9'},
        )
        .raise_for_status()
        .json()
    )
    assert s1['slots'][0]['resolution'] == '4K'
    assert s1['slots'][0]['aspect_ratio'] == '16:9'

    s2 = (
        client.put(
            f'/api/detail-studio/projects/{pid}/slots/detail_02',
            json={'resolution': '2K', 'aspect_ratio': '9:16'},
        )
        .raise_for_status()
        .json()
    )
    assert s2['slots'][1]['resolution'] == '2K'
    assert s2['slots'][1]['aspect_ratio'] == '9:16'

    client.post(
        f'/api/detail-studio/projects/{pid}/references/upload',
        files=[('files', ('cup.jpg', _make_image_bytes((800, 800)), 'image/jpeg'))],
    )

    recorded_gen: list[dict] = []

    async def fake_generate_slot_image(**kwargs):
        recorded_gen.append(kwargs)
        aspect = kwargs['aspect_ratio']
        dims = (1600, 900) if aspect == '16:9' else (900, 1600)
        return {
            'image_bytes': _make_image_bytes(dims),
            'width': 750,
            'height': round(750 * dims[1] / dims[0]),
            'raw_width': dims[0],
            'raw_height': dims[1],
            'size_bytes': 8888,
            'model_used': kwargs.get('model') or 'doubao-seedream-4-5',
            'resolution_used': kwargs.get('resolution') or '',
            'aspect_ratio_used': aspect,
            'prompt_used': kwargs['prompt'],
        }

    async def fake_review(**_kwargs):
        return DetailAIReviewOut(
            verdict='pass',
            reasons=[],
            checks={'same_product': True},
            observed_subject='杯垫',
            model='fake/rev',
        )

    monkeypatch.setattr(
        'app.detail_studio.generator.generate_detail_slot_image',
        fake_generate_slot_image,
    )
    monkeypatch.setattr(
        'app.detail_studio.reviewer.review_detail_candidate',
        fake_review,
    )

    # Single-slot generate preserves slot_01's 4K + 16:9
    gen1 = (
        client.post(
            f'/api/detail-studio/projects/{pid}/slots/detail_01/generate',
            json={'auto_review': True},
        )
        .raise_for_status()
        .json()
    )
    assert gen1['slots'][0]['resolution'] == '4K'
    assert gen1['slots'][0]['aspect_ratio'] == '16:9'
    assert recorded_gen[-1]['resolution'] == '4K'
    assert recorded_gen[-1]['aspect_ratio'] == '16:9'

    # Batch generate preserves detail_02's 2K + 9:16
    batch_res = (
        client.post(
            f'/api/detail-studio/projects/{pid}/generate-batch',
            json={'slot_ids': ['detail_02'], 'wait': True},
        )
        .raise_for_status()
        .json()
    )
    assert batch_res['slots'][1]['resolution'] == '2K'
    assert batch_res['slots'][1]['aspect_ratio'] == '9:16'
    assert recorded_gen[-1]['resolution'] == '2K'
    assert recorded_gen[-1]['aspect_ratio'] == '9:16'

    # Batch update slot sizes applies across all 7 slots
    batch_size_resp = (
        client.put(
            f'/api/detail-studio/projects/{pid}/slots/batch-size',
            json={'resolution': '4K', 'aspect_ratio': '16:9'},
        )
        .raise_for_status()
        .json()
    )
    assert all(
        s['resolution'] == '4K' and s['aspect_ratio'] == '16:9'
        for s in batch_size_resp['slots']
    )

    # Historical manifest without `resolution` or `default_resolution` still loads cleanly
    manifest_file = next((tmp_path / 'detail_studio').rglob('manifest.json'))
    legacy_raw = json.loads(manifest_file.read_text(encoding='utf-8'))
    legacy_raw.pop('default_resolution', None)
    for slot in legacy_raw['slots']:
        slot.pop('resolution', None)
    manifest_file.write_text(json.dumps(legacy_raw, ensure_ascii=False), encoding='utf-8')

    reloaded = client.get(f'/api/detail-studio/projects/{pid}').raise_for_status().json()
    assert reloaded['default_resolution'] == ''
    assert reloaded['slots'][0]['resolution'] == ''
    # Generating on a legacy slot falls back cleanly and populates resolution
    gen_legacy = (
        client.post(
            f'/api/detail-studio/projects/{pid}/slots/detail_03/generate',
            json={'auto_review': False},
        )
        .raise_for_status()
        .json()
    )
    assert gen_legacy['slots'][2]['resolution'] == '2K'
