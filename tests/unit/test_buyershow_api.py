"""Offline FastAPI API tests for the independent AI Buyer Show module."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from app import config as app_config, vision
from app.auth import get_current_user
from app.buyershow.gateway import BuyerShowError, generate_buyershow_image
from app.buyershow.service import BuyerShowService, get_buyershow_service
from app.routers.buyershow import router as buyershow_router

pytestmark = pytest.mark.unit


def _solid_png_bytes(
    width: int = 180, height: int = 240, color: tuple[int, int, int] = (40, 40, 40)
) -> bytes:
    img = Image.new('RGB', (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _triptych_27_16_bytes(
    width: int = 1620, height: int = 960, border: int = 8, seam: int = 6
) -> bytes:
    arr = np.full((height, width, 3), 255, dtype=np.uint8)
    third = width // 3
    colors = [(220, 70, 70), (60, 170, 90), (65, 110, 210)]
    for i, col in enumerate(colors):
        x0 = i * third + border + seam
        x1 = (i + 1) * third - border - seam
        arr[border : height - border, x0:x1] = col
    buf = io.BytesIO()
    Image.fromarray(arr, 'RGB').save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
def buyershow_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'

    state = {
        'fail_next_gen': False,
        'fail_filenames': set(),
        'gen_calls': [],
        'rev_calls': [],
    }

    async def _fake_reverse(image_path: Path, *, review_model=None):
        state['rev_calls'].append((image_path.name, review_model))
        return {
            'raw_report': '- 主色调：黑色\n- 中文场景提示词：客厅茶几随手拍',
            'fields': {'主色调': '黑色', '拍摄视角': '斜俯拍'},
            'main_color': '黑色',
            'scene_prompt_cn': '客厅茶几随手拍买家秀',
            'scene_prompt_en': 'Authentic smartphone review photo on coffee table',
            'model_used': review_model or 'auto/gemini-4-hydrogen',
        }

    async def _fake_identify(
        image_path: Path, *, color_hint: str = '', review_model=None
    ):
        return {
            'category': '家居地垫',
            'name': f'吸水地垫({color_hint or image_path.stem})',
            'usage': '门厅地面平铺防滑吸水',
        }

    async def _fake_generate(
        *,
        prompt: str,
        reference_paths: list[Path],
        aspect_ratio: str,
        ai_model=None,
        staging_parent=None,
    ):
        state['gen_calls'].append({
            'prompt': prompt,
            'refs': [p.name for p in reference_paths],
            'aspect_ratio': aspect_ratio,
            'ai_model': ai_model,
        })
        if state['fail_next_gen']:
            raise BuyerShowError(
                'generation_failed', '模拟生图网关 502 错误', status_code=502
            )
        if any(fn in prompt for fn in state['fail_filenames']):
            raise BuyerShowError(
                'generation_failed', '单任务模拟失败', status_code=502
            )
        if aspect_ratio == '27:16':
            return _triptych_27_16_bytes(), ai_model or 'gptfree-pool/gpt-image-2.6'
        return _solid_png_bytes(540, 960, (120, 140, 180)), ai_model or 'gptfree-pool/gpt-image-2.6'

    svc = BuyerShowService(
        root,
        reverse_fn=_fake_reverse,
        identify_fn=_fake_identify,
        generate_fn=_fake_generate,
    )

    app = FastAPI()
    app.include_router(buyershow_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_buyershow_service] = lambda: svc

    with TestClient(app) as client:
        yield client, root, state


def test_color_library_crud_upload_and_round_robin(buyershow_env) -> None:
    client, root, _ = buyershow_env

    # Default color queues exist outside repo inside VIBE_SELLER_DIR/buyershow
    res = client.get('/api/buyershow/colors')
    assert res.status_code == 200
    queues = res.json()['queues']
    assert {q['name'] for q in queues} >= {'黑色', '白色', '灰色'}
    assert (root / 'color_library.json').is_file()

    # Add custom color queue and upload 2 reference images
    add_res = client.post('/api/buyershow/colors', json={'name': '粉色'})
    assert add_res.status_code == 200
    pink = next(q for q in add_res.json()['queues'] if q['name'] == '粉色')

    up_res = client.post(
        f'/api/buyershow/colors/{pink["id"]}/images',
        files=[
            ('files', ('pink_a.png', _solid_png_bytes(100, 100, (240, 180, 190)), 'image/png')),
            ('files', ('pink_b.png', _solid_png_bytes(100, 100, (230, 150, 170)), 'image/png')),
        ],
    )
    assert up_res.status_code == 200
    pink_after = next(q for q in up_res.json()['queues'] if q['id'] == pink['id'])
    assert pink_after['count'] == 2
    assert len(pink_after['images']) == 2

    # Serve color image asset safely
    asset_res = client.get(pink_after['images'][0]['url'])
    assert asset_res.status_code == 200
    assert asset_res.headers['content-type'].startswith('image/')

    # Match preview detects 粉色 without losing reference
    match_res = client.post(
        '/api/buyershow/colors/match-preview',
        json={'detected_text': '这是一款浅粉色商品', 'count': 1},
    )
    assert match_res.status_code == 200
    assert match_res.json()['matched_color_name'] == '粉色'
    assert match_res.json()['is_fallback'] is False

    # Delete single color image & delete queue
    del_img = client.delete(
        f'/api/buyershow/colors/{pink["id"]}/images',
        params={'index': 0},
    )
    assert del_img.status_code == 200
    pink_one = next(q for q in del_img.json()['queues'] if q['id'] == pink['id'])
    assert pink_one['count'] == 1

    del_q = client.delete(f'/api/buyershow/colors/{pink["id"]}')
    assert del_q.status_code == 200
    assert all(q['id'] != pink['id'] for q in del_q.json()['queues'])


def test_first_color_match_preview_does_not_initialize_library(buyershow_env):
    client, root, state = buyershow_env
    result = client.post('/api/buyershow/colors/match-preview', json={
        'detected_text': '黑色', 'count': 1,
    }).raise_for_status().json()
    assert result['ok'] is False
    assert result['preview_images'] == []
    assert not (root / 'color_library.json').exists()
    assert not (root / 'state.json').exists()
    assert state['rev_calls'] == state['gen_calls'] == []


def test_color_match_preview_preserves_cursor_and_gateway_quota(buyershow_env):
    client, root, state = buyershow_env
    base = '/api/buyershow'
    black = client.get(f'{base}/colors').raise_for_status().json()['queues'][0]
    client.post(f'{base}/colors/{black["id"]}/images', files=[
        ('files', ('first.png', _solid_png_bytes(color=(20, 20, 20)))),
        ('files', ('second.png', _solid_png_bytes(color=(50, 50, 50)))),
    ]).raise_for_status()
    config = root / 'color_library.json'
    before = config.read_bytes(), config.stat().st_mtime_ns
    for text, fallback in [('黑色', False), ('未知', True)]:
        result = client.post(f'{base}/colors/match-preview', json={
            'detected_text': text, 'count': 2,
        }).raise_for_status().json()
        assert result['ok'] is True
        assert result['is_fallback'] is fallback
        assert result['matched_color_id'] == black['id']
        assert [img['url'].rsplit('/', 1)[1] for img in result['preview_images']] == ['0', '1']
        assert client.get(result['preview_images'][0]['url']).status_code == 200
    assert (config.read_bytes(), config.stat().st_mtime_ns) == before
    assert client.get(f'{base}/colors').json()['queues'][0]['current_index'] == 0
    assert state['rev_calls'] == state['gen_calls'] == []


def test_triptych_pipeline_human_review_gate_and_export(buyershow_env) -> None:
    client, root, state = buyershow_env

    # Seed black color queue with 2 images for round-robin verification
    colors = client.get('/api/buyershow/colors').json()['queues']
    black_id = next(q['id'] for q in colors if q['name'] == '黑色')
    client.post(
        f'/api/buyershow/colors/{black_id}/images',
        files=[
            ('files', ('blk_1.png', _solid_png_bytes(120, 120, (20, 20, 20)), 'image/png')),
            ('files', ('blk_2.png', _solid_png_bytes(120, 120, (50, 50, 50)), 'image/png')),
        ],
    )

    # Identify product & save profile
    id_res = client.post('/api/buyershow/identify-product', json={'color_id': black_id})
    assert id_res.status_code == 200
    assert id_res.json()['enabled'] is True
    assert '地垫' in id_res.json()['name']

    # Upload buyer-show source image
    up_res = client.post(
        '/api/buyershow/tasks/upload',
        files=[('files', ('buyer_01.png', _solid_png_bytes(180, 320, (90, 90, 90)), 'image/png'))],
        data={'mode': 'triptych', 'draw_count': '1', 'custom_prompt': '自然平铺'},
    )
    assert up_res.status_code == 200
    task = up_res.json()[0]
    task_id = task['task_id']
    assert task['status'] == 'pending'
    assert task['export_allowed'] is False

    # Independent visual reverse step
    rev_res = client.post(f'/api/buyershow/tasks/{task_id}/reverse', json={})
    assert rev_res.status_code == 200
    assert rev_res.json()['detected_color'] == '黑色'
    assert rev_res.json()['matched_color_name'] == '黑色'

    # Generate 27:16 triptych & slice into 3 x 9:16 frames
    gen_res = client.post(
        f'/api/buyershow/tasks/{task_id}/generate',
        json={'mode': 'triptych', 'draw_count': '1', 'custom_prompt': '自然平铺'},
    )
    assert gen_res.status_code == 200
    gen_task = gen_res.json()
    assert gen_task['status'] == 'succeeded'
    assert len(gen_task['splits']) == 3
    assert gen_task['panorama_url'] is not None
    assert gen_task['drawn_images'][0]['name'].endswith('blk_1.png')
    assert gen_task['export_allowed'] is False
    # White border trimming reduced height below original 960 (border=8 -> <=944)
    assert gen_task['splits'][0]['height'] <= 944
    assert gen_task['splits'][0]['width'] < gen_task['splits'][0]['height']

    # Round-robin pointer moved to index 1 for next generation
    colors_after = client.get('/api/buyershow/colors').json()['queues']
    black_after = next(q for q in colors_after if q['id'] == black_id)
    assert black_after['current_index'] == 1

    # Export MUST be blocked before human review approval
    blocked_zip = client.get(f'/api/buyershow/tasks/{task_id}/export.zip')
    assert blocked_zip.status_code == 409
    assert blocked_zip.json()['detail']['code'] == 'export_requires_human_review'

    blocked_dl = client.get(gen_task['splits'][0]['download_url'])
    assert blocked_dl.status_code == 409

    # Inline preview MUST still work for human review
    preview_res = client.get(gen_task['splits'][0]['url'])
    assert preview_res.status_code == 200

    # Reject keeps export locked
    rej_res = client.post(
        f'/api/buyershow/tasks/{task_id}/human-review',
        json={'decision': 'reject', 'note': '光线偏暗'},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()['export_allowed'] is False
    assert client.get(f'/api/buyershow/tasks/{task_id}/export.zip').status_code == 409

    # Approve unlocks export
    app_res = client.post(
        f'/api/buyershow/tasks/{task_id}/human-review',
        json={'decision': 'approve', 'note': '构图自然'},
    )
    assert app_res.status_code == 200
    assert app_res.json()['export_allowed'] is True

    zip_res = client.get(f'/api/buyershow/tasks/{task_id}/export.zip')
    assert zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_res.content), 'r') as zf:
        names = set(zf.namelist())
        assert 'buyershow_summary.txt' in names
        assert len([n for n in names if n.endswith('.png')]) >= 4

    # Regenerate resets human approval & draws 2nd image in round-robin
    regen_res = client.post(
        f'/api/buyershow/tasks/{task_id}/regenerate',
        json={'mode': 'triptych', 'draw_count': '1', 'custom_prompt': '二次重绘'},
    )
    assert regen_res.status_code == 200
    assert regen_res.json()['drawn_images'][0]['name'].endswith('blk_2.png')
    assert regen_res.json()['export_allowed'] is False

    # Task state is readable back from fresh service instance (persisted on disk)
    readback = client.get(f'/api/buyershow/tasks/{task_id}')
    assert readback.status_code == 200
    assert readback.json()['status'] == 'succeeded'
    assert len(state['gen_calls']) == 2
    assert '地垫' in state['gen_calls'][0]['prompt']
    assert (root / 'state.json').is_file()


def test_single_failure_never_fakes_success_and_persists_reason(
    buyershow_env,
) -> None:
    client, _, state = buyershow_env

    colors = client.get('/api/buyershow/colors').json()['queues']
    black_id = next(q['id'] for q in colors if q['name'] == '黑色')
    client.post(
        f'/api/buyershow/colors/{black_id}/images',
        files=[('files', ('blk.png', _solid_png_bytes(), 'image/png'))],
    )

    up_res = client.post(
        '/api/buyershow/tasks/upload',
        files=[
            ('files', ('ok_item.png', _solid_png_bytes(), 'image/png')),
            ('files', ('bad_item.png', _solid_png_bytes(), 'image/png')),
        ],
    )
    assert up_res.status_code == 200
    tasks = up_res.json()
    t_bad = next(t for t in tasks if t['source_filename'] == 'bad_item.png')
    t_ok = next(t for t in tasks if t['source_filename'] == 'ok_item.png')

    # Force single task failure
    state['fail_next_gen'] = True
    fail_res = client.post(
        f'/api/buyershow/tasks/{t_bad["task_id"]}/generate',
        json={'mode': 'triptych'},
    )
    assert fail_res.status_code == 502
    assert fail_res.json()['detail']['code'] == 'generation_failed'

    # Readback MUST show status=failed, error reason, and zero splits
    bad_readback = client.get(f'/api/buyershow/tasks/{t_bad["task_id"]}').json()
    assert bad_readback['status'] == 'failed'
    assert bad_readback['error_code'] == 'generation_failed'
    assert '502' in bad_readback['error_message']
    assert bad_readback['splits'] == []
    assert bad_readback['export_allowed'] is False

    # Batch generate with one failing and one succeeding keeps failure isolated
    state['fail_next_gen'] = False
    state['fail_filenames'] = set()
    assert len(state['gen_calls']) == 1

    # Trigger mixed batch where first succeeds and second raises
    call_counter = {'n': 0}

    async def _flaky_generate(
        *,
        prompt: str,
        reference_paths: list[Path],
        aspect_ratio: str,
        ai_model=None,
        staging_parent=None,
    ):
        call_counter['n'] += 1
        if call_counter['n'] == 2:
            raise BuyerShowError(
                'generation_failed', '批次内第2项失败', status_code=502
            )
        return _solid_png_bytes(540, 960), ai_model or 'gptfree-pool/gpt-image-2.6'

    client.app.dependency_overrides[get_buyershow_service]()._generate_fn = _flaky_generate
    mixed_fail = client.post(
        '/api/buyershow/tasks/batch-generate',
        json={'task_ids': [t_ok['task_id'], t_bad['task_id']], 'mode': 'single'},
    )
    assert mixed_fail.status_code == 200
    body = mixed_fail.json()
    assert body['ok'] is False
    assert body['succeeded_count'] == 1
    assert body['failed_count'] == 1
    by_id = {t['task_id']: t for t in body['tasks']}
    assert by_id[t_ok['task_id']]['status'] == 'succeeded'
    assert by_id[t_bad['task_id']]['status'] == 'failed'
    assert '第2项失败' in by_id[t_bad['task_id']]['error_message']
    assert by_id[t_bad['task_id']]['splits'] == []

    # Invalid upload returns HTTP 400 rather than 500
    bad_upload = client.post(
        '/api/buyershow/tasks/upload',
        files=[('files', ('corrupt.png', b'not-an-image', 'image/png'))],
    )
    assert bad_upload.status_code == 400
    assert bad_upload.json()['detail']['code'] == 'invalid_request'

    # Batch delete cleans up tasks
    del_res = client.post(
        '/api/buyershow/tasks/batch-delete',
        json={'task_ids': [t_ok['task_id'], t_bad['task_id']]},
    )
    assert del_res.status_code == 200
    assert del_res.json()['deleted_count'] == 2
    assert client.get('/api/buyershow/tasks').json() == []


def test_empty_color_library_blocks_generation_with_clear_error(
    buyershow_env,
) -> None:
    client, _, _ = buyershow_env
    up_res = client.post(
        '/api/buyershow/tasks/upload',
        files=[('files', ('item.png', _solid_png_bytes(), 'image/png'))],
    )
    tid = up_res.json()[0]['task_id']

    gen_res = client.post(
        f'/api/buyershow/tasks/{tid}/generate',
        json={'mode': 'triptych'},
    )
    assert gen_res.status_code == 400
    assert gen_res.json()['detail']['code'] == 'color_library_empty'

    rb = client.get(f'/api/buyershow/tasks/{tid}').json()
    assert rb['status'] == 'failed'
    assert rb['error_code'] == 'color_library_empty'


def test_status_ai_models_profile_trim_scan_and_single_delete(
    buyershow_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = buyershow_env

    # Mock refresh_gateway_catalog offline so /ai-models never opens network
    async def _noop_refresh(force: bool = False):
        return None

    monkeypatch.setattr(
        'app.routers.buyershow.refresh_gateway_catalog', _noop_refresh
    )
    models_res = client.get('/api/buyershow/ai-models')
    assert models_res.status_code == 200
    assert 'generation_models' in models_res.json()
    assert 'gateway' in models_res.json()

    status_res = client.get('/api/buyershow/status')
    assert status_res.status_code == 200
    assert status_res.json()['ok'] is True

    put_prof = client.put(
        '/api/buyershow/profile',
        json={
            'product_profile': {
                'enabled': True,
                'category': '桌垫',
                'name': '防水皮革桌垫',
                'usage': '书桌桌面平铺',
            }
        },
    )
    assert put_prof.status_code == 200
    assert client.get('/api/buyershow/profile').json()['name'] == '防水皮革桌垫'

    # Local folder scan into color queue
    scan_dir = tmp_path / 'local_color_scan'
    scan_dir.mkdir()
    (scan_dir / 'mat_1.png').write_bytes(_solid_png_bytes(100, 100, (10, 10, 10)))
    (scan_dir / 'mat_2.png').write_bytes(_solid_png_bytes(100, 100, (20, 20, 20)))

    colors = client.get('/api/buyershow/colors').json()['queues']
    black_id = next(q['id'] for q in colors if q['name'] == '黑色')
    scan_res = client.post(
        f'/api/buyershow/colors/{black_id}/scan',
        json={'folder': str(scan_dir)},
    )
    assert scan_res.status_code == 200
    black_q = next(q for q in scan_res.json()['queues'] if q['id'] == black_id)
    assert black_q['count'] == 2

    # Upload + generate triptych + trim_borders + delete single task
    up_res = client.post(
        '/api/buyershow/tasks/upload',
        files=[('files', ('desk.png', _solid_png_bytes(), 'image/png'))],
    )
    tid = up_res.json()[0]['task_id']
    assert client.post(f'/api/buyershow/tasks/{tid}/generate', json={'mode': 'triptych'}).status_code == 200

    trim_res = client.post(f'/api/buyershow/tasks/{tid}/trim-borders')
    assert trim_res.status_code == 200
    assert trim_res.json()['ok'] is True

    del_res = client.delete(f'/api/buyershow/tasks/{tid}')
    assert del_res.status_code == 200
    assert del_res.json()['deleted_id'] == tid
    assert client.get(f'/api/buyershow/tasks/{tid}').status_code == 404


def test_corrupted_color_config_not_overwritten_and_offline_paths_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    root = tmp_path / 'buyershow'
    root.mkdir(parents=True, exist_ok=True)
    corrupt_file = root / 'color_library.json'
    corrupt_payload = '{corrupted-json-must-not-be-overwritten'
    corrupt_file.write_text(corrupt_payload, encoding='utf-8')

    svc = BuyerShowService(root)
    app = FastAPI()
    app.include_router(buyershow_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_buyershow_service] = lambda: svc

    with TestClient(app) as client:
        # 1. Corrupted config returns 409 and preserves original file contents
        col_res = client.get('/api/buyershow/colors')
        assert col_res.status_code == 409
        assert col_res.json()['detail']['code'] == 'color_config_corrupted'
        assert corrupt_file.read_text(encoding='utf-8') == corrupt_payload

        st_res = client.get('/api/buyershow/status')
        assert st_res.status_code == 200
        assert st_res.json()['color_library_error'] is not None

        # 2. Valid config with an offline NAS path keeps path in images[] while count reflects online files
        online_img = tmp_path / 'online_black.png'
        online_img.write_bytes(_solid_png_bytes(100, 100, (15, 15, 15)))
        offline_img = tmp_path / 'missing_nas_drive' / 'offline.png'
        valid_cfg = {
            'draw_count_default': 1,
            'fallback_strategy': 'first',
            'colors': [
                {
                    'id': 'color_black',
                    'name': '黑色',
                    'folder': '',
                    'images': [str(offline_img), str(online_img)],
                    'current_index': 0,
                }
            ],
        }
        corrupt_file.write_text(
            __import__('json').dumps(valid_cfg), encoding='utf-8'
        )
        svc2 = BuyerShowService(root)
        app.dependency_overrides[get_buyershow_service] = lambda: svc2

        lib = client.get('/api/buyershow/colors').json()
        q = lib['queues'][0]
        assert q['count'] == 1
        assert len(q['images']) == 2
        assert q['images'][0]['exists'] is False
        assert q['images'][1]['exists'] is True

        preview = client.post(
            '/api/buyershow/colors/match-preview',
            json={'detected_text': '黑色', 'count': 1},
        ).json()
        assert preview['ok'] is True
        assert preview['preview_images'][0]['name'] == 'online_black.png'


def test_folder_burst_reuses_content_and_exports_hierarchy(buyershow_env):
    client, _, state = buyershow_env
    root = '/api/buyershow'
    color_id = next(q['id'] for q in client.get(f'{root}/colors').json()['queues'] if q['name'] == '黑色')
    client.post(f'{root}/colors/{color_id}/images', files={'files': ('product.png', _solid_png_bytes())}).raise_for_status()
    source = _solid_png_bytes(90, 160)
    config = {'mode': 'single', 'enable_fission': 'true'}

    def import_folder(path, content=source):
        return client.post(f'{root}/tasks/folder-import', data={**config, 'paths': path}, files={'files': ('source.png', content)})

    imported = import_folder('set/blue/first.png').raise_for_status().json()[0]
    assert not imported['reused']
    task_id = imported['task']['task_id']
    assert client.post(f'{root}/tasks/{task_id}/generate', json={'enable_fission': True}).status_code == 400
    assert state['gen_calls'] == []
    generated = client.post(f'{root}/tasks/{task_id}/generate', json={'mode': 'single', 'enable_fission': True}).raise_for_status().json()
    assert len(generated['splits']) == 5
    assert len(state['rev_calls']) == 1
    assert len(state['gen_calls']) == 5
    assert all(len(call['refs']) == 2 for call in state['gen_calls'][1:])
    assert len({call['prompt'] for call in state['gen_calls']}) == 5
    hit = import_folder('set/red/renamed.png').raise_for_status().json()[0]
    assert hit['reused'] and hit['task']['task_id'] == task_id
    assert not import_folder('set/red/renamed.png', _solid_png_bytes(90, 160, (0, 0, 180))).raise_for_status().json()[0]['reused']
    assert import_folder('../outside.png').status_code == 400
    request = {'directory': '素材集', 'entries': [{'task_id': task_id, 'relative_path': hit['relative_path']}]}
    assert client.post(f'{root}/tasks/folder-export.zip', json=request).status_code == 400
    client.post(f'{root}/tasks/{task_id}/human-review', json={'decision': 'approve'}).raise_for_status()
    request['directory'] = '../outside'
    assert client.post(f'{root}/tasks/folder-export.zip', json=request).status_code == 400
    request['directory'] = '素材集'
    export = client.post(f'{root}/tasks/folder-export.zip', json=request).raise_for_status()
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        names = [name for name in archive.namelist() if name.endswith('.png')]
        assert len(names) == 5
        assert all(name.startswith('素材集/set/red/') for name in names)
        assert all(Image.open(io.BytesIO(archive.read(name))).size == (540, 960) for name in names)


def test_burst_runs_through_project_image_gateway_offline(buyershow_env, monkeypatch):

    client, root, _ = buyershow_env
    monkeypatch.setenv('VISION_FAKE', '1')
    svc = client.app.dependency_overrides[get_buyershow_service]()
    monkeypatch.setattr(svc, '_generate_fn', generate_buyershow_image)
    calls = []
    original = vision.generate_image

    async def observe(**kwargs):
        references = [(kwargs['task_dir'] / name).read_bytes() for name in kwargs['reference_images']]
        result = await original(**kwargs)
        calls.append((references, result))
        return result

    monkeypatch.setattr(vision, 'generate_image', observe)
    prefix = '/api/buyershow'
    color = next(q['id'] for q in client.get(f'{prefix}/colors').json()['queues'] if q['name'] == '黑色')
    product = _solid_png_bytes(100, 100, (20, 40, 60))
    client.post(f'{prefix}/colors/{color}/images', files={'files': ('product.png', product)}).raise_for_status()
    task = client.post(
        f'{prefix}/tasks/upload', files={'files': ('scene.png', _solid_png_bytes(90, 160))},
        data={'mode': 'single', 'enable_fission': 'true'},
    ).raise_for_status().json()[0]
    task_id = task['task_id']
    output = client.post(f'{prefix}/tasks/{task_id}/generate', json={
        'mode': 'single', 'enable_fission': True, 'ai_model': 'gptfree-pool/gpt-image-2.6',
    }).raise_for_status().json()
    assert len(calls) == len(output['splits']) == 5
    assert calls[0][0] == [product]
    primary = Image.open(io.BytesIO(calls[0][1])).convert('RGB').tobytes()
    for refs, _ in calls[1:]:
        assert len(refs) == 2 and refs[1] == product
        assert Image.open(io.BytesIO(refs[0])).convert('RGB').tobytes() == primary
    assert all((root / 'outputs' / task_id / frame['filename']).is_file() for frame in output['splits'])
