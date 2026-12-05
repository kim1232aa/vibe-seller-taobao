"""Offline contracts, genuine FFmpeg frames, and project script handoff."""

from __future__ import annotations

from copy import deepcopy
import importlib
import io
import json
from pathlib import Path
import subprocess

import httpx
from PIL import Image
import pytest

from app.main_3_4.llm_repair import validate_parsed_payload
from app.video_studio import VideoStudioError, media, storage
from app.video_studio.schemas import CreateProjectRequest
from tests.unit.video_reverse_fixtures import stage1_payload, stage2_payload

pytestmark = pytest.mark.unit


def _module(name: str):
    spec = importlib.util.find_spec(f'app.video_studio.{name}')
    assert spec is not None, f'缺少第6组功能模块 {name}'
    return importlib.import_module(f'app.video_studio.{name}')


@pytest.fixture
def project_env(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    project = storage.create_project_sync(
        CreateProjectRequest(
            title='acme 收纳盒',
            selling_points=['分格收纳'],
            pain_points=['桌面零碎物品多'],
        )
    )
    return project


def make_video(path: Path, *, audio: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    args = [
        media.resolve_ffmpeg_bin(),
        '-y',
        '-f',
        'lavfi',
        '-i',
        'color=c=blue:s=160x120:r=10:d=6',
    ]
    if audio:
        args += ['-f', 'lavfi', '-i', 'sine=frequency=210:duration=6']
    args += ['-c:v', 'libx264', '-preset', 'ultrafast']
    if audio:
        args += ['-c:a', 'aac', '-shortest']
    result = subprocess.run(
        [*args, str(path)],
        capture_output=True,
        check=False,
        **media.subprocess_no_window_kwargs(),
    )
    assert result.returncode == 0, result.stderr.decode('utf-8', 'replace')
    return path


def test_stage1_schema_preserves_all_columns_and_rejects_bad_references():
    contracts = _module('reverse_contracts')
    schema = contracts.stage1_schema(6.0, has_speech=True)
    good = stage1_payload()
    assert validate_parsed_payload(good, schema).ok
    assert len(good['逐句脚本'][0]) == 23
    assert len(good['真实镜头'][0]) == 15
    assert len(good['镜头整理'][0]) == 28
    bad = deepcopy(good)
    bad['镜头整理'][0]['参考帧时间戳秒数'] = '00:04.000'
    bad['逐句脚本'][0]['对应镜头编号'] = '镜头9'
    result = validate_parsed_payload(bad, schema)
    assert not result.ok
    paths = {issue.path for issue in result.issues}
    assert '$.镜头整理[0].参考帧时间戳秒数' in paths
    assert '$.逐句脚本[0].对应镜头编号' in paths


def test_stage1_rejects_ten_shots_dropped_voice_and_wrong_duration():
    contracts = _module('reverse_contracts')
    schema = contracts.stage1_schema(6.0, has_speech=True)
    bad = stage1_payload()
    bad['真实镜头'] = bad['真实镜头'] * 5
    bad['逐句脚本'][0]['原始台词'] = '无'
    bad['逐句脚本'][1]['原始台词'] = '无'
    bad['真实镜头'][0]['持续时间'] = '00:01.000'
    result = validate_parsed_payload(bad, schema)
    assert not result.ok
    assert {'shot_count', 'voiceover_required', 'duration_matches'} <= {
        issue.rule for issue in result.issues
    }


@pytest.mark.parametrize('mutation', ['row', 'time', 'voice', 'source'])
def test_stage2_rejects_misalignment_and_lost_speech(mutation):
    contracts = _module('reverse_contracts')
    schema = contracts.stage2_schema(stage1_payload())
    good = stage2_payload()
    assert validate_parsed_payload(good, schema).ok
    bad = deepcopy(good)
    if mutation == 'row':
        bad['听轨'].pop()
    elif mutation == 'time':
        bad['视轨'][1]['开始时间'] = '00:02.000'
    elif mutation == 'voice':
        bad['听轨'][1]['改写后英文口播'] = '无'
        bad['听轨'][1]['中文翻译'] = '无'
    else:
        bad['视轨'][1]['来源镜头'] = '镜头1'
    assert not validate_parsed_payload(bad, schema).ok


def test_ffmpeg_extracts_the_requested_in_shot_timestamp(tmp_path):
    frames = _module('reverse_media')
    src = make_video(tmp_path / 'ref.mp4')
    output = frames.extract_frames_sync(
        src,
        tmp_path / 'frames',
        [1.0, 4.0],
        duration=6.0,
    )
    assert [frame.timestamp_sec for frame in output] == [1.0, 4.0]
    assert all(
        frame.path.read_bytes().startswith(b'\xff\xd8') for frame in output
    )
    with pytest.raises(VideoStudioError) as err:
        frames.extract_frames_sync(
            src,
            tmp_path / 'bad',
            [6.0],
            duration=6.0,
        )
    assert err.value.code == 'INVALID_REFERENCE_TIMESTAMP'


@pytest.mark.asyncio
async def test_reverse_gateway_repairs_and_keeps_media_on_repair(
    project_env,
    tmp_path,
    monkeypatch,
):
    reverse = _module('reverse_stage1')
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )
    source = make_video(tmp_path / 'ref.mp4', audio=False)
    requests = []
    bad = stage1_payload()
    bad['镜头整理'][0]['参考帧时间戳秒数'] = '00:05.000'
    replies = iter([bad, stage1_payload()])

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                next(replies),
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await reverse.analyze_reference(
            source,
            tmp_path / 'result',
            requested_model='acme/vision',
            client=client,
        )
    assert result.tables['真实镜头'][1]['镜头编号'] == '镜头2'
    assert result.repair_rounds_used == 1
    assert len(result.frames) == 2
    assert [frame.timestamp_sec for frame in result.frames] == [1.0, 4.0]
    assert result.transcription.status == 'skipped'
    assert (
        '画外音与口播提取铁律'
        in requests[0]['messages'][0]['content'][0]['text']
    )
    assert (
        '参考帧时间戳秒数' in requests[1]['messages'][-1]['content'][0]['text']
    )
    assert any(
        part['type'] == 'image_url'
        for part in requests[1]['messages'][0]['content']
    )


@pytest.mark.asyncio
async def test_migration_uses_product_assets_and_imports_native_script(
    project_env,
    tmp_path,
    monkeypatch,
):
    migrate = _module('migrate_stage2')
    svc = _module('reverse_service')
    models = _module('reverse_models')
    state_store = _module('reverse_store')
    buf = io.BytesIO()
    Image.new('RGB', (20, 20), 'white').save(buf, format='PNG')
    project, asset = storage.store_project_asset_sync(
        project_env.id,
        raw_bytes=buf.getvalue(),
        width=20,
        height=20,
        ext='png',
        source_type='upload',
        source_name='widget-006.png',
    )
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )
    captured = []

    def handler(request):
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                stage2_payload(),
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await migrate.migrate_product(
            stage1_payload(),
            project,
            product_facts='使用方式：打开盒盖放入物品',
            asset_ids=[asset.asset_id],
            client=client,
        )
    assert len(result.tables['视轨'][0]) == 19
    assert len(result.tables['听轨'][0]) == 15
    prompt = captured[0]['messages'][0]['content'][0]['text']
    assert '目标语言为中文淘宝口播' in captured[0]['messages'][0].get(
        'content',
        [{}],
    )[0].get('text', '') or '目标语言为中文淘宝口播' in json.dumps(
        captured[0]['messages'],
        ensure_ascii=False,
    )
    assert 'Reference Voiceover Library' in prompt
    assert 'acme 收纳盒' in prompt and '分格收纳' in prompt
    state_store.update_state_sync(
        project.id,
        lambda state: state.model_copy(
            update={
                'stage1': models.ReverseResult(tables=stage1_payload()),
                'stage2': result,
            },
        ),
    )
    updated = await svc.apply_migration(project.id, [asset.asset_id])
    assert len(updated.script.shots) == 2
    assert updated.script.shots[1].start_sec == 3.0
    assert updated.script.shots[0].spoken_line == '看看这个收纳盒。'
    assert updated.script.shots[0].image_asset_id == asset.asset_id
    assert updated.confirmations.script.confirmed is False
    assert updated.confirmations.output.confirmed is False
    assert '改写后动作：手部拿起收纳盒' in updated.script.shots[0].visual_prompt
    assert storage.get_project_sync(project.id).script.shots[1].end_sec == 6.0
