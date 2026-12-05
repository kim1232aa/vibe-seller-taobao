"""Offline tests for Stage 4 grid, character boards, Stage 6 pack & batch v2."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import time
from types import SimpleNamespace
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.auth import get_current_user
from app.routers.video_studio import (
    get_batch_service,
    router as video_studio_router,
    shutdown_batch_services,
)
from app.video_studio import VideoStudioError, storage
from app.video_studio.batch_models import (
    BatchItem,
    BatchItemStatus,
    BatchJob,
    BatchStep,
)
from app.video_studio.batch_service import BatchService
from app.video_studio.batch_store import BatchStore
from app.video_studio.schemas import (
    ScriptDraftState,
    StoryboardShot,
)
from app.video_studio.stage4_stage6_routes import (
    get_character_gateway_client,
    get_character_image_generator,
    get_grid_image_generator,
    get_stage6_gateway_client,
)

pytestmark = pytest.mark.unit


def _png_bytes(
    size: tuple[int, int] = (320, 320), color=(230, 238, 248)
) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.setattr(
        'app.vision.VISION_CONFIG_PATH', vibe_home / 'vision.json'
    )
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('VIDEO_STUDIO_BATCH_MAX_CONCURRENCY', raising=False)
    return vibe_home


def _seed_project_with_script(client: TestClient) -> tuple[str, str]:
    created = client.post(
        '/api/video-studio/projects',
        json={
            'title': 'acme 便携咖啡杯',
            'product_name': 'acme 便携咖啡杯',
            'selling_points': ['陶瓷内胆', '防漏便携'],
            'pain_points': ['串味难洗'],
            'aspect_ratio': '3:4',
        },
    )
    assert created.status_code == 200
    pid = created.json()['id']

    up = client.post(
        f'/api/video-studio/projects/{pid}/assets/upload',
        files={'file': ('widget-006.png', _png_bytes(), 'image/png')},
    )
    assert up.status_code == 200
    aid = up.json()['assets'][0]['asset_id']
    assert (
        client.post(
            f'/api/video-studio/projects/{pid}/confirm-images', json={}
        ).status_code
        == 200
    )

    put_script = client.put(
        f'/api/video-studio/projects/{pid}/script',
        json={
            'summary': '通勤手持便携咖啡杯痛点对比展示',
            'voiceover_script': '普通杯子老串味？看看这款 acme 便携咖啡杯，防漏便携还不串味。',
            'shots': [
                {
                    'shot_id': 'S1',
                    'shot_index': 1,
                    'start_sec': 0.0,
                    'end_sec': 2.5,
                    'duration_sec': 2.5,
                    'camera_move': '近景推近',
                    'visual_prompt': 'Hand holding white travel coffee mug on desk',
                    'spoken_line': '普通杯子老串味？',
                    'subtitle_text': '通勤痛点',
                    'image_asset_id': aid,
                },
                {
                    'shot_id': 'S2',
                    'shot_index': 2,
                    'start_sec': 2.5,
                    'end_sec': 5.5,
                    'duration_sec': 3.0,
                    'camera_move': '特写环绕',
                    'visual_prompt': 'Pouring fresh espresso into ceramic lined mug',
                    'spoken_line': '看看这款 acme 便携咖啡杯，防漏便携还不串味。',
                    'subtitle_text': '陶瓷内胆不串味',
                    'image_asset_id': aid,
                },
            ],
        },
    )
    assert put_script.status_code == 200
    assert (
        client.post(
            f'/api/video-studio/projects/{pid}/confirm-script', json={}
        ).status_code
        == 200
    )
    return pid, aid


def test_historical_project_and_batch_backwards_compatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_env(tmp_path, monkeypatch)
    pid = 'vs_legacy000001'
    pdir = vibe_home / 'video_studio' / 'projects' / pid
    pdir.mkdir(parents=True)
    legacy_project = {
        'id': pid,
        'title': '历史工程兼容测试',
        'product_name': '历史测试商品',
        'status': 'draft',
    }
    (pdir / 'project.json').write_text(
        json.dumps(legacy_project, ensure_ascii=False), encoding='utf-8'
    )
    loaded = storage.get_project_sync(pid)
    assert loaded.id == pid
    assert loaded.grid.generation_mode == 'none'
    assert loaded.characters.characters == []
    assert loaded.stage6_template.target_model == 'seedance-2.5'
    assert len(loaded.stage6_template.constraints) >= 4

    bstore = BatchStore(vibe_home / 'video_studio' / 'batch-job.json')
    bstore.path.parent.mkdir(parents=True, exist_ok=True)
    bstore.path.write_text(
        json.dumps({
            'id': 'batch_12345678',
            'status': 'done',
            'outputDir': str(tmp_path / 'out'),
            'images': [{'file': 'a.png', 'originalName': 'a.png'}],
            'femaleCharacters': [{'file': 'f1.png', 'originalName': 'f1.png'}],
            'items': [],
        }),
        encoding='utf-8',
    )
    job = bstore.load()
    assert job is not None
    assert job.stop_after_stage6 is False
    assert job.female_characters[0].original_name == 'f1.png'


def test_nine_grid_character_board_and_stage6_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_env(tmp_path, monkeypatch)

    async def _fake_img_gen(**kwargs) -> bytes:
        ratio = kwargs.get('aspect_ratio') or '3:4'
        size = (540, 960) if ratio == '9:16' else (720, 960)
        return _png_bytes(size=size, color=(205, 225, 245))

    def _char_gw_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        prompt = body['messages'][0]['content']
        if '角色资产规划师' in prompt:
            return httpx.Response(
                200,
                json={
                    'choices': [
                        {
                            'message': {
                                'content': json.dumps(
                                    {
                                        'discovery_notes': 'AI 归并出 1 名主力虚拟展示达人',
                                        'characters': [
                                            {
                                                'char_id': 'char_1',
                                                'name': '角色1·AI归并女达人',
                                                'gender': 'female',
                                                'ethnicity': 'asian',
                                                'age_range': '25-30岁',
                                                'role_type': '主出镜达人',
                                                'description': '虚构虚拟亚裔女性达人，米白色简约针织开衫，自然持杯展示。',
                                            }
                                        ],
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'shots': [
                                        {
                                            'shot_id': 'S1',
                                            'prompt_en': 'AI enriched shot S1 prompt in natural daylight',
                                            'start_pose': '双手持杯于桌面',
                                            'action_process': '自然抬手展示杯身',
                                            'end_pose': '稳妥停留在胸前位置',
                                        },
                                        {
                                            'shot_id': 'S2',
                                            'prompt_en': 'AI enriched shot S2 close-up pour espresso',
                                            'start_pose': '打开杯盖准备倒咖啡',
                                            'action_process': '缓慢倾倒咖啡展现陶瓷内胆',
                                            'end_pose': '拧紧防漏杯盖特写定格',
                                        },
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    char_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_char_gw_handler)
    )
    stage6_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_char_gw_handler)
    )

    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_grid_image_generator] = lambda: _fake_img_gen
    app.dependency_overrides[get_character_image_generator] = lambda: (
        _fake_img_gen
    )
    app.dependency_overrides[get_character_gateway_client] = lambda: char_client
    app.dependency_overrides[get_stage6_gateway_client] = lambda: stage6_client

    with TestClient(app) as client:
        # Catalog carries 7 fragments, stage6 default constraints & keeps character_asset_sheet out of script modes
        cat = client.get('/api/video-studio/catalog').json()
        assert cat['character_fragments']['total_fragments'] == 7
        assert len(cat['character_fragments']['ethnicities']) == 5
        assert len(cat['character_fragments']['genders']) == 2
        assert 'character_asset_sheet' not in cat['creative_prompts']
        assert len(cat['stage6_default_constraints']) == 4
        assert '图片轮播' in cat['render_mode_note']

        pid, _aid = _seed_project_with_script(client)

        # 1. Character discovery (deterministic offline) & local/upload/synthetic sheet
        disc_local = client.post(
            f'/api/video-studio/projects/{pid}/characters/discover',
            json={'use_ai': False},
        )
        assert disc_local.status_code == 200
        assert len(disc_local.json()['characters']['characters']) == 1

        # AI discovery fails closed without gateway credentials
        assert (
            client.post(
                f'/api/video-studio/projects/{pid}/characters/discover',
                json={'use_ai': True, 'model': 'auto/gemini-4-hydrogen'},
            ).status_code
            == 400
        )

        # With gateway configured, AI discovery + 9:16 synthetic sheet succeed
        monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
        monkeypatch.setenv('MAGPIE_API_KEY', 'sk-offline-test')
        disc_ai = client.post(
            f'/api/video-studio/projects/{pid}/characters/discover',
            json={'use_ai': True, 'model': 'auto/gemini-4-hydrogen'},
        )
        assert disc_ai.status_code == 200
        c1 = disc_ai.json()['characters']['characters'][0]
        assert c1['name'] == '角色1·AI归并女达人'
        assert '双层红色菱形网格' in c1['prompt_preview']
        assert '亚洲裔' in c1['prompt_preview']

        # Auto-complete 9:16 synthetic character sheet
        auto_c = client.post(
            f'/api/video-studio/projects/{pid}/characters/char_1/auto-complete',
            json={'gender': 'female', 'ethnicity': 'asian'},
        )
        assert auto_c.status_code == 200
        c1_done = auto_c.json()['characters']['characters'][0]
        assert c1_done['source_origin'] == 'synthetic_ai'
        assert (c1_done['width'], c1_done['height']) == (540, 960)
        img_resp = client.get(c1_done['sheet_url'])
        assert img_resp.status_code == 200
        assert img_resp.content.startswith(b'\x89PNG')

        # Upload own second character & verify safe-path rejection
        assert (
            client.post(
                f'/api/video-studio/projects/{pid}/characters/char_2/local',
                json={'path': '../secret.png'},
            ).status_code
            == 400
        )
        up_char2 = client.post(
            f'/api/video-studio/projects/{pid}/characters/char_2/upload',
            files={
                'file': ('own_char.png', _png_bytes((360, 640)), 'image/png')
            },
        )
        assert up_char2.status_code == 200
        assert (
            up_char2.json()['characters']['characters'][1]['source_origin']
            == 'own_upload'
        )

        # 2. Stage 4 Nine-Grid Prompt + Edit + Local Collage & AI Generation
        p_res = client.post(
            f'/api/video-studio/projects/{pid}/stage4/grid/prompt',
            json={'aspect_ratio': '3:4'},
        )
        assert p_res.status_code == 200
        assert '第 1 格' in p_res.json()['grid']['prompt']
        assert '第 9 格' in p_res.json()['grid']['prompt']

        put_grid = client.put(
            f'/api/video-studio/projects/{pid}/stage4/grid/prompt',
            json={
                'requirements': '纯白台面+无文字',
                'prompt': '自定义九宫格提示词 3x3',
                'aspect_ratio': '3:4',
            },
        )
        assert put_grid.status_code == 200
        assert put_grid.json()['grid']['prompt'] == '自定义九宫格提示词 3x3'

        local_grid = client.post(
            f'/api/video-studio/projects/{pid}/stage4/grid/generate',
            json={'mode': 'local_collage', 'aspect_ratio': '3:4'},
        )
        assert local_grid.status_code == 200
        g_local = local_grid.json()['grid']
        assert g_local['generation_mode'] == 'local_collage'
        assert g_local['image_rel_path'] == 'stage4/grid/grid-frame.png'
        assert client.get(g_local['image_url']).content.startswith(b'\x89PNG')

        ai_grid = client.post(
            f'/api/video-studio/projects/{pid}/stage4/grid/generate',
            json={'mode': 'ai', 'aspect_ratio': '3:4'},
        )
        assert ai_grid.status_code == 200
        assert ai_grid.json()['grid']['generation_mode'] == 'ai_gateway'

        # 3. Stage 6 Editor Template + 20-Col Checklist + Editable Constraints + ZIP Pack
        s6_local = client.post(
            f'/api/video-studio/projects/{pid}/stage6/template',
            json={'target_model': 'seedance-2.5', 'use_ai': False},
        )
        assert s6_local.status_code == 200
        tpl = s6_local.json()['stage6_template']
        assert len(tpl['checklist_columns']) == 20
        assert len(tpl['checklist_rows']) == 2
        assert '[1. Project & Format Lock]' in tpl['ten_section_prompt']
        assert (
            '[10. Production Constraints & Redlines]'
            in tpl['ten_section_prompt']
        )
        assert any(r['group'] == 'grid' for r in tpl['reference_order'])
        assert any(r['group'] == 'product' for r in tpl['reference_order'])
        assert any(r['group'] == 'character' for r in tpl['reference_order'])

        # AI refine Stage 6
        s6_ai = client.post(
            f'/api/video-studio/projects/{pid}/stage6/template',
            json={
                'target_model': 'seedance-2.5',
                'use_ai': True,
                'model': 'auto/gemini-4-hydrogen',
            },
        )
        assert s6_ai.status_code == 200
        assert (
            'AI enriched shot S1'
            in s6_ai.json()['stage6_template']['shot_prompts'][0]['prompt_en']
        )

        # Edit constraints & save
        s6_put = client.put(
            f'/api/video-studio/projects/{pid}/stage6/template',
            json={
                'target_model': 'seedance-2.0',
                'constraints': ['禁止烧录字幕', '手部交互必须真实自然'],
            },
        )
        assert s6_put.status_code == 200
        assert s6_put.json()['stage6_template']['constraints'] == [
            '禁止烧录字幕',
            '手部交互必须真实自然',
        ]

        # Export Markdown & download ZIP pack
        md_res = client.get(
            f'/api/video-studio/projects/{pid}/stage6/export?format=markdown'
        )
        assert md_res.status_code == 200
        assert '20 列中文执行校对单' in md_res.text
        assert '禁止烧录字幕' in md_res.text

        pack_res = client.get(f'/api/video-studio/projects/{pid}/stage6/pack')
        assert pack_res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(pack_res.content)) as zf:
            names = set(zf.namelist())
            assert 'stage6-editor-template.md' in names
            assert 'manifest.json' in names
            assert 'README.txt' in names
            assert any(n.startswith('01_grid_reference/') for n in names)
            assert any(n.startswith('02_product_assets/') for n in names)
            assert any(n.startswith('03_character_sheets/') for n in names)

    # Confirm real files exist in user dir
    pdir = vibe_home / 'video_studio' / 'projects' / pid
    assert (pdir / 'stage4' / 'grid' / 'grid-frame.png').is_file()
    assert (pdir / 'stage6' / 'stage6-editor-template.md').is_file()
    assert (pdir / 'stage6' / 'stage6-editor-pack.zip').is_file()


def test_batch_retry_failed_reuse_last_assets_stop_after_stage6_and_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = _setup_env(tmp_path, monkeypatch)
    asyncio.run(shutdown_batch_services())

    monkeypatch.setenv('VIDEO_STUDIO_BATCH_MAX_CONCURRENCY', '6')

    async def _fake_gateway(**kwargs) -> ScriptDraftState:
        aid = kwargs['assets'][0].asset_id
        return ScriptDraftState(
            model_used='auto/gemini-4-hydrogen',
            summary='批处理 Stage 6 测试脚本',
            voiceover_script='测试批处理商品文案。',
            shots=[
                StoryboardShot(
                    shot_id='S1',
                    shot_index=1,
                    start_sec=0.0,
                    end_sec=3.0,
                    duration_sec=3.0,
                    camera_move='俯拍',
                    visual_prompt='Product on table',
                    spoken_line='测试批处理商品文案。',
                    subtitle_text='核心卖点',
                    image_asset_id=aid,
                )
            ],
        )

    monkeypatch.setattr(
        'app.video_studio.service.generate_storyboard_via_gateway',
        _fake_gateway,
    )

    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )

    with TestClient(app) as client:
        up_prod = client.post(
            '/api/video-studio/batch/images/upload',
            files=[('files', ('prod.png', _png_bytes(), 'image/png'))],
        ).json()['images'][0]
        up_fem = client.post(
            '/api/video-studio/batch/images/upload',
            files=[('files', ('fem.png', _png_bytes((240, 420)), 'image/png'))],
        ).json()['images'][0]
        up_male = client.post(
            '/api/video-studio/batch/images/upload',
            files=[
                ('files', ('male.png', _png_bytes((240, 420)), 'image/png'))
            ],
        ).json()['images'][0]

        out_dir = tmp_path / 'batch_stage6_out'
        start_res = client.post(
            '/api/video-studio/batch/start',
            json={
                'output_dir': str(out_dir),
                'model': 'seedance-2.5',
                'ratio': '3:4',
                'duration': '5',
                'concurrency': 4,
                'has_spoken_line': False,
                'stop_after_stage6': True,
                'images': [
                    {
                        'file': up_prod['file'],
                        'original_name': up_prod['original_name'],
                        'mime_type': up_prod['mime_type'],
                        'size_bytes': up_prod['size_bytes'],
                    }
                ],
                'female_characters': [
                    {
                        'file': up_fem['file'],
                        'original_name': up_fem['original_name'],
                        'mime_type': up_fem['mime_type'],
                        'size_bytes': up_fem['size_bytes'],
                    }
                ],
                'male_characters': [
                    {
                        'file': up_male['file'],
                        'original_name': up_male['original_name'],
                        'mime_type': up_male['mime_type'],
                        'size_bytes': up_male['size_bytes'],
                    }
                ],
                'urls': ['https://item.taobao.com/item.htm?id=100000000009'],
            },
        )
        assert start_res.status_code == 200, start_res.text
        assert start_res.json()['concurrency'] == 4
        assert start_res.json()['stop_after_stage6'] is True

        deadline = time.monotonic() + 20.0
        cur = None
        while time.monotonic() < deadline:
            cur = client.get('/api/video-studio/batch/current').json()
            if cur and cur['status'] in ('done', 'failed', 'stopped'):
                break
            time.sleep(0.05)

        assert cur is not None and cur['status'] == 'done', cur
        it = cur['items'][0]
        assert it['step'] == 'stage6'
        assert Path(it['file']).is_file()
        assert it['file'].endswith('_stage6_pack.zip')

        proj = storage.get_project_sync(it['project_id'])
        assert len(proj.characters.characters) == 2
        assert proj.grid.image_rel_path == 'stage4/grid/grid-frame.png'
        assert (
            proj.stage6_template.pack_zip_rel_path
            == 'stage6/stage6-editor-pack.zip'
        )
        assert proj.video.rel_path is None  # Stage 7 did NOT run!

        # Last assets snapshot returns product + female + male assets
        last = client.get('/api/video-studio/batch/last-assets').json()
        assert last['available'] is True
        assert len(last['images']) == 1
        assert len(last['female_characters']) == 1
        assert len(last['male_characters']) == 1
        assert last['stop_after_stage6'] is True

        # Retry failed when none failed -> 400
        no_fail = client.post('/api/video-studio/batch/retry-failed')
        assert no_fail.status_code == 400
        assert no_fail.json()['detail']['code'] == 'BATCH_NO_FAILED_ITEMS'

    asyncio.run(shutdown_batch_services())

    # Retry failed resumes from failed step without repeating earlier steps
    bstore = BatchStore(vibe_home / 'video_studio' / 'batch_retry.json')
    executed: list[str] = []
    fail_once = {'active': True}

    async def _retry_runner(
        step: BatchStep, item: BatchItem, _job: BatchJob
    ) -> None:
        executed.append(f'{item.url[-1]}:{step.value}')
        if (
            item.url.endswith('2')
            and step == BatchStep.STAGE3
            and fail_once['active']
        ):
            raise VideoStudioError(
                'TRANSIENT_ERR', '模拟阶段 3 失败', status_code=502
            )

    svc = BatchService(bstore, _retry_runner)
    app2 = FastAPI()
    app2.include_router(video_studio_router)
    app2.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app2.dependency_overrides[get_batch_service] = lambda: svc

    def _poll_until_settled(tc: TestClient) -> dict:
        end_t = time.monotonic() + 15.0
        while time.monotonic() < end_t:
            row = tc.get('/api/video-studio/batch/current').json()
            if row and row['status'] in ('done', 'failed', 'stopped'):
                return row
            time.sleep(0.02)
        raise AssertionError('batch did not settle in time')

    with TestClient(app2) as c2:
        c2.post(
            '/api/video-studio/batch/start',
            json={
                'output_dir': str(tmp_path / 'retry_out'),
                'urls': [
                    'https://www.tiktok.com/@u/video/1',
                    'https://www.tiktok.com/@u/video/2',
                ],
            },
        )
        _poll_until_settled(c2)
        mid = bstore.load()
        assert mid is not None and mid.status == 'failed'
        assert mid.items[0].status == BatchItemStatus.DONE.value
        assert mid.items[1].status == BatchItemStatus.FAILED.value
        assert BatchStep.STAGE2.value in mid.items[1].done

        executed.clear()
        fail_once['active'] = False
        retried = c2.post('/api/video-studio/batch/retry-failed')
        assert retried.status_code == 200
        _poll_until_settled(c2)
        after = bstore.load()
        assert after is not None and after.status == 'done'
        assert '1:create' not in executed
        assert '2:create' not in executed
        assert '2:stage2' not in executed
        assert '2:stage3' in executed
        assert '2:save' in executed
