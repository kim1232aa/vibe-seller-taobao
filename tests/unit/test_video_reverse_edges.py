"""Negative controls for malformed model payloads, stale drafts and ASR gaps."""

from __future__ import annotations

import importlib
import io
import json
from pathlib import Path

from PIL import Image
import pytest

from app.main_3_4.llm_repair import validate_parsed_payload
from app.video_studio import (
    VideoStudioError,
    reverse_service,
    storage,
    transcribe,
)
from app.video_studio.reverse_contracts import stage1_schema, stage2_schema
from app.video_studio.reverse_models import MigrateRequest, ReverseResult
from app.video_studio.reverse_store import update_state_sync
from app.video_studio.schemas import CreateProjectRequest
from tests.unit.video_reverse_fixtures import stage1_payload, stage2_payload

pytestmark = pytest.mark.unit


@pytest.mark.parametrize('case', ['sentence_id', 'shot_id', 'segments'])
def test_wrong_field_types_are_validation_errors_not_crashes(case):
    if case == 'sentence_id':
        payload = stage1_payload()
        payload['逐句脚本'][0]['句子编号'] = {'wrong': 'shape'}
        schema = stage1_schema(6)
    elif case == 'shot_id':
        payload = stage2_payload()
        payload['听轨'][0]['镜头编号'] = {'wrong': 'shape'}
        schema = stage2_schema(stage1_payload())
    else:
        payload = {'text': 'test', 'segments': 123}
        schema = transcribe._transcript_schema(6)
    result = validate_parsed_payload(payload, schema)
    assert not result.ok
    assert any(issue.code.value == 'type_error' for issue in result.issues)


def test_shots_cover_entire_reference_and_sentence_links_match_time():
    payload = stage1_payload()
    payload['真实镜头'][0]['开始时间'] = '00:01.000'
    payload['真实镜头'][0]['持续时间'] = '00:02.000'
    payload['逐句脚本'][1]['对应镜头编号'] = '镜头1'
    result = validate_parsed_payload(payload, stage1_schema(6))
    assert not result.ok
    assert {'whole_video_coverage', 'sentence_shot_time'} <= {
        issue.rule for issue in result.issues
    }


@pytest.mark.asyncio
async def test_local_library_import_failure_reports_failure(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        transcribe,
        'local_whisper_capability',
        lambda _: {
            'available': True,
            'weights': str(tmp_path / 'base.pt'),
            'message': '',
        },
    )

    def import_error(_name):
        raise ImportError('missing runtime dependency')

    monkeypatch.setattr(importlib, 'import_module', import_error)
    result = await transcribe.transcribe_audio(
        Path('audio.wav'),
        duration=6,
        mode='local',
    )
    assert result.status == 'failed'
    assert 'ImportError' in result.message


@pytest.mark.asyncio
async def test_retry_failure_invalidates_old_stage2_and_saves_issues(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    project = storage.create_project_sync(CreateProjectRequest(title='acme'))
    update_state_sync(
        project.id,
        lambda state: state.model_copy(
            update={
                'stage1': ReverseResult(tables=stage1_payload()),
                'stage2': ReverseResult(tables=stage2_payload()),
            }
        ),
    )

    async def failing_migration(*_args, **_kwargs):
        raise VideoStudioError(
            'INVALID_MODEL_OUTPUT',
            '迁移表不合格',
            detail={
                'issues': [{'path': '$.听轨', 'message': '双表错位'}],
            },
        )

    monkeypatch.setattr(reverse_service, 'migrate_product', failing_migration)
    with pytest.raises(VideoStudioError):
        await reverse_service.run_migration(project.id, MigrateRequest())
    state = await reverse_service.get_state(project.id)
    assert state.stage2 is None
    assert state.last_error == '迁移表不合格'
    assert state.last_issues[0]['path'] == '$.听轨'


@pytest.mark.asyncio
async def test_changed_product_blocks_stale_migration_import(
    tmp_path, monkeypatch
):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    project = storage.create_project_sync(CreateProjectRequest(title='acme'))
    state = update_state_sync(
        project.id,
        lambda state: state.model_copy(
            update={
                'stage1': ReverseResult(tables=stage1_payload()),
            }
        ),
    )
    signature = reverse_service._migration_signature(project, state)
    update_state_sync(
        project.id,
        lambda current: current.model_copy(
            update={
                'stage2': ReverseResult(
                    tables=stage2_payload(), input_hash=signature
                ),
            }
        ),
    )
    storage.update_project_sync(
        project.id,
        lambda current: current.model_copy(
            update={'product_name': 'another widget'},
        ),
    )
    with pytest.raises(VideoStudioError) as error:
        await reverse_service.apply_migration(project.id, [])
    assert error.value.code == 'MIGRATION_STALE'
    assert storage.get_project_sync(project.id).script.shots == []


@pytest.mark.asyncio
async def test_migration_apply_preserves_previous_project_script(
    tmp_path, monkeypatch
):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    project = storage.create_project_sync(CreateProjectRequest(title='acme'))
    image = io.BytesIO()
    Image.new('RGB', (20, 20), 'white').save(image, format='PNG')
    project, asset = storage.store_project_asset_sync(
        project.id,
        raw_bytes=image.getvalue(),
        width=20,
        height=20,
        ext='png',
        source_type='upload',
        source_name='widget-006.png',
    )
    storage.update_project_sync(
        project.id,
        lambda current: current.model_copy(
            update={
                'script': current.script.model_copy(
                    update={
                        'voiceover_script': 'existing handwritten script',
                    }
                )
            },
        ),
    )
    update_state_sync(
        project.id,
        lambda state: state.model_copy(
            update={
                'stage1': ReverseResult(tables=stage1_payload()),
                'stage2': ReverseResult(tables=stage2_payload()),
            }
        ),
    )
    await reverse_service.apply_migration(project.id, [asset.asset_id])
    history = storage.project_dir(project.id) / 'reverse' / 'history'
    backups = list(history.glob('project_before_apply_*.json'))
    assert len(backups) == 1
    assert (
        json.loads(backups[0].read_text(encoding='utf-8'))['script'][
            'voiceover_script'
        ]
        == 'existing handwritten script'
    )
