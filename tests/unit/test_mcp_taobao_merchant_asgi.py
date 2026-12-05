"""Real ASGI end-to-end tests for Taobao merchant MCP tools.

Covers the image library, detail-studio seven-slot flow, and the video
reverse pipeline against a live FastAPI app served over ASGI transport,
including cross-store refusal of every foreign resource.
"""

from __future__ import annotations

from unittest.mock import AsyncMock
import zipfile

import pytest

from app.detail_studio import planner as detail_planner
from app.detail_studio.schemas import DetailAIReviewOut
from app.video_studio import storage as vs_storage
from app.video_studio.schemas import CreateProjectRequest
from tests.unit.merchant_asgi_support import (
    DETAIL,
    LIBRARY,
    VIDEO,
    img_bytes,
    invoke,
    merchant_env,
)
from tests.unit.test_video_reverse import make_video

pytestmark = pytest.mark.unit


@pytest.fixture(name='merchant_asgi')
async def _merchant_asgi(tmp_path, monkeypatch):
    async with merchant_env(tmp_path, monkeypatch) as env:
        yield env


async def test_image_library_and_detail_studio_e2e_with_cross_store_guards(
    merchant_asgi, monkeypatch
):
    env = merchant_asgi

    listed = await invoke(LIBRARY, 'list')
    assert [row['id'] for row in listed['items']] == [
        'material:mat_acme',
        'main34:cand_acme',
    ]
    assert [s['id'] for s in listed['stores']] == ['acme']

    # Cross-store & unassigned global resources refused
    for forbidden_id in ('main34:cand_other', env.bs_img_id, env.fs_img_id):
        assert 'error' in await invoke(LIBRARY, 'get', image_id=forbidden_id)
        assert 'error' in await invoke(
            LIBRARY, 'download', image_id=forbidden_id
        )
        assert 'error' in await invoke(
            LIBRARY,
            'batch_download',
            options={'image_ids': ['main34:cand_acme', forbidden_id]},
        )

    # Same-store tag, download, batch_download
    tagged = await invoke(
        LIBRARY,
        'set_tags',
        image_id='main34:cand_acme',
        options={'tags': ['爆款主图']},
    )
    assert tagged['tags'] == ['爆款主图']
    downloaded = await invoke(LIBRARY, 'download', image_id='main34:cand_acme')
    assert (env.task_root / downloaded['file']).is_file()
    batch_zip = await invoke(
        LIBRARY,
        'batch_download',
        options={'image_ids': ['main34:cand_acme', 'material:mat_acme']},
    )
    with zipfile.ZipFile(env.task_root / batch_zip['file']) as zf:
        assert len(zf.namelist()) == 2

    # Detail studio: store items + project lifecycle + cross-store isolation
    store_items = await invoke(DETAIL, 'store_items')
    assert [i['item_id'] for i in store_items] == ['100000000001']

    other_proj = (
        await env.human_ui.post(
            '/api/detail-studio/projects',
            json={'store_id': 'other', 'product_name': 'Other 隐私项目'},
        )
    ).json()['id']
    assert 'error' in await invoke(DETAIL, 'get', project_id=other_proj)
    assert 'error' in await invoke(DETAIL, 'export', project_id=other_proj)

    created = await invoke(
        DETAIL,
        'create',
        options={
            'item_id': '100000000001',
            'product_name': 'Acme 陶瓷杯',
            'target_width_px': 750,
        },
    )
    assert created['store_id'] == 'acme'
    pid = created['id']

    uploaded = await invoke(
        DETAIL,
        'upload_references',
        project_id=pid,
        source_paths=[downloaded['file']],
    )
    assert len(uploaded['references']) == 1

    class _FakeFetcher:
        async def fetch(self, url: str) -> bytes:
            assert url == 'https://example.com/acme-cup.jpg'
            return img_bytes((800, 800), (150, 90, 40))

    monkeypatch.setattr(
        'app.detail_studio.service.HttpSourceImageFetcher',
        lambda: _FakeFetcher(),
    )
    refused_url = await invoke(
        DETAIL,
        'import_store_references',
        project_id=pid,
        options={'urls': ['https://evil.example/arbitrary.jpg']},
    )
    assert 'error' in refused_url
    imported = await invoke(
        DETAIL,
        'import_store_references',
        project_id=pid,
        options={'urls': ['https://example.com/acme-cup.jpg']},
    )
    assert len(imported['references']) == 2

    updated_proj = await invoke(
        DETAIL,
        'update',
        project_id=pid,
        options={'title': 'Acme 陶瓷杯 7图方案'},
    )
    assert updated_proj['title'] == 'Acme 陶瓷杯 7图方案'

    async def fake_gen(**kwargs):
        return {
            'image_bytes': img_bytes((750, 1000), (60, 100, 180)),
            'width': 750,
            'height': 1000,
            'raw_width': 1500,
            'raw_height': 2000,
            'size_bytes': 4321,
            'model_used': 'fake/detail',
            'prompt_used': kwargs['prompt'],
        }

    async def fake_rev(**_kwargs):
        return DetailAIReviewOut(
            verdict='pass',
            checks={'same_product': True},
            observed_subject='Acme 陶瓷杯',
            model='fake/rev',
        )

    monkeypatch.setattr(
        detail_planner, 'extract_detail_product_info', AsyncMock()
    )
    monkeypatch.setattr(
        'app.detail_studio.generator.generate_detail_slot_image', fake_gen
    )
    monkeypatch.setattr(
        'app.detail_studio.reviewer.review_detail_candidate', fake_rev
    )

    await invoke(
        DETAIL,
        'plan',
        project_id=pid,
        options={'use_ai_extract': False, 'selling_points': ['双层防烫']},
    )
    edited_slot = await invoke(
        DETAIL,
        'update_slot',
        project_id=pid,
        slot_id='detail_01',
        options={'prompt': '定制首屏陶瓷杯商业大片'},
    )
    assert edited_slot['slots'][0]['prompt'] == '定制首屏陶瓷杯商业大片'
    batch = await invoke(
        DETAIL, 'batch_generate', project_id=pid, options={'wait': True}
    )
    assert batch['batch_state']['succeeded'] == 7

    exported = await invoke(DETAIL, 'export', project_id=pid)
    with zipfile.ZipFile(env.task_root / exported['file']) as zf:
        assert 'detail_manifest.txt' in zf.namelist()
        assert len([n for n in zf.namelist() if n.endswith('.jpg')]) == 7


async def test_video_reverse_nine_checks_and_export_e2e(merchant_asgi):
    env = merchant_asgi

    other_vs = vs_storage.create_project_sync(
        CreateProjectRequest(title='Other 视频', store_id='other')
    )
    created = await invoke(
        VIDEO,
        'create',
        options={
            'title': 'Acme 收纳盒',
            'selling_points': ['分格收纳'],
        },
    )
    pid = created['id']
    assert created['store_id'] == 'acme'

    # Add asset to Acme project
    (env.task_root / 'widget-006.png').write_bytes(
        img_bytes((120, 160), (200, 200, 200), fmt='PNG')
    )
    added = await invoke(
        VIDEO,
        'add_local_asset',
        project_id=pid,
        options={'path': str(env.task_root / 'widget-006.png')},
    )
    asset_id = added['assets'][0]['asset_id']

    # Build tiny reference video inside task workspace
    make_video(env.task_root / 'reference.mp4', audio=False)
    probed = await invoke(
        VIDEO, 'media_probe', options={'path': 'reference.mp4'}
    )
    assert probed['width'] == 160

    caps = await invoke(VIDEO, 'reverse_capabilities')
    assert 'modes' in caps

    uploaded = await invoke(
        VIDEO,
        'reverse_upload',
        project_id=pid,
        source_path='reference.mp4',
    )
    assert uploaded['reference']['filename'] == 'reference.mp4'

    analyzed = await invoke(VIDEO, 'reverse_analyze', project_id=pid)
    assert len(analyzed['stage1']['frames']) == 2

    frame = await invoke(VIDEO, 'reverse_frame', project_id=pid, frame_index=0)
    assert (env.task_root / frame['file']).is_file()

    migrated = await invoke(
        VIDEO,
        'reverse_migrate',
        project_id=pid,
        options={'asset_ids': [asset_id], 'product_facts': '用途：桌面收纳'},
    )
    assert migrated['stage2']['tables']['视轨']

    applied = await invoke(
        VIDEO,
        'reverse_apply',
        project_id=pid,
        options={'asset_ids': [asset_id]},
    )
    assert len(applied['script']['shots']) >= 1

    checked = await invoke(VIDEO, 'script_checks', project_id=pid)
    assert 'report' in checked
    assert checked['report']['total_count'] == 9

    exported_json = await invoke(
        VIDEO, 'script_export', project_id=pid, options={'format': 'json'}
    )
    assert len(exported_json['shot_columns']) == 19
    assert len(exported_json['audio_columns']) == 15

    exported_md = await invoke(
        VIDEO, 'script_export', project_id=pid, options={'format': 'markdown'}
    )
    md_path = env.task_root / exported_md['file']
    assert md_path.is_file()
    assert '产品迁移后镜头画面表' in md_path.read_text(encoding='utf-8')

    # Cross-store isolation on other store's video project
    assert 'error' in await invoke(VIDEO, 'reverse_get', project_id=other_vs.id)
    assert 'error' in await invoke(
        VIDEO, 'script_checks', project_id=other_vs.id
    )
    assert 'error' in await invoke(
        VIDEO, 'script_export', project_id=other_vs.id
    )
    assert 'error' in await invoke(
        VIDEO,
        'reverse_upload',
        project_id=other_vs.id,
        source_path='reference.mp4',
    )
