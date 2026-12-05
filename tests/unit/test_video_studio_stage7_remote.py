"""Stage 7 remote video: submit, persist task id, poll, download, resume."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import httpx
from PIL import Image
import pytest

from app.video_studio import (
    VideoStudioError,
    production,
    stage7_remote,
    storage,
    video_versions,
)
from app.video_studio.batch_pipeline import BatchPipelineAdapter
from app.video_studio.batch_store import BatchStore
from app.video_studio.schemas import CreateProjectRequest, RemoteTaskRecord
from app.video_studio.workflow_schemas import (
    Stage6ReferenceOrderItem,
    Stage6ShotPromptItem,
)

pytestmark = pytest.mark.unit

MP4_BYTES = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 2048


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    proj = storage.create_project_sync(
        CreateProjectRequest(title='acme 收纳盒')
    )
    img = io.BytesIO()
    Image.new('RGB', (30, 40), 'teal').save(img, format='PNG')
    _, asset = storage.store_project_asset_sync(
        proj.id,
        raw_bytes=img.getvalue(),
        width=30,
        height=40,
        ext='png',
        source_type='upload',
        source_name='front.png',
    )
    return proj.id, asset


def _config():
    return stage7_remote.RemoteVideoConfig(
        base_url='https://video.example.com', api_key='k-test'
    )


def test_normalize_status_matches_original_mapping():
    for raw in ('succeeded', ' SUCCEEDED ', 'Success', 'completed', 'done'):
        assert stage7_remote.normalize_status(raw) == 'done'
    for raw in ('failed', ' FAILED ', 'error', 'cancelled'):
        assert stage7_remote.normalize_status(raw) == 'failed'
    for raw in ('queued', ' PENDING ', 'not_start', ' SUBMITTED '):
        assert stage7_remote.normalize_status(raw) == 'queue'
    for raw in ('processing', ' RUNNING ', 'weird', ''):
        assert stage7_remote.normalize_status(raw) == 'run'


@pytest.mark.parametrize('host', ['mock.345s.club', 'jiasu.example.com'])
def test_legacy_config_uses_original_paths(host):
    config = stage7_remote.RemoteVideoConfig(f'https://{host}', 'k-test')
    assert config.video_path() == '/v1/video/generations'
    assert config.task_path('T/100') == '/v1/videos/tasks/T%2F100'


@pytest.mark.parametrize(
    'payload, expected',
    [
        (
            {
                'video_url': ' https://cdn.example.com/video.mp4 ',
                'data': [{'url': 'https://cdn.example.com/data.mp4'}],
                'content': {'video_url': 'https://cdn.example.com/content.mp4'},
                'outputs': ['https://cdn.example.com/output.mp4'],
            },
            'https://cdn.example.com/video.mp4',
        ),
        (
            {
                'video_url': 'invalid',
                'data': [{'url': 'https://cdn.example.com/data.mp4'}],
                'content': {'video_url': 'https://cdn.example.com/content.mp4'},
                'outputs': ['https://cdn.example.com/output.mp4'],
            },
            'https://cdn.example.com/data.mp4',
        ),
        (
            {
                'data': [{}, {'url': 'https://cdn.example.com/data.mp4'}],
                'content': {'video_url': 'https://cdn.example.com/content.mp4'},
                'outputs': ['https://cdn.example.com/output.mp4'],
            },
            'https://cdn.example.com/content.mp4',
        ),
        (
            {
                'data': [],
                'content': None,
                'outputs': ['https://cdn.example.com/output.mp4'],
                'result_urls': ['https://cdn.example.com/legacy.mp4'],
            },
            'https://cdn.example.com/output.mp4',
        ),
        (
            {'data': {'outputs': [{'url': 'https://cdn.example.com/out.mp4'}]}},
            'https://cdn.example.com/out.mp4',
        ),
        (
            {
                'outputs': ['', 'https://cdn.example.com/ignored.mp4'],
                'result_urls': ['https://cdn.example.com/legacy.mp4'],
            },
            'https://cdn.example.com/legacy.mp4',
        ),
    ],
)
def test_extract_url_uses_gateway_field_priority(payload, expected):
    assert stage7_remote.extract_url(payload) == expected


def test_config_rejects_credentials_query_and_missing_key():
    for url in (
        'https://u:p@video.example.com',
        'https://video.example.com?x=1',
        'ftp://video.example.com',
    ):
        with pytest.raises(VideoStudioError) as err:
            stage7_remote.RemoteVideoConfig(
                base_url=url, api_key='k'
            ).validate()
        assert err.value.code == 'STAGE7_NOT_CONFIGURED'
    with pytest.raises(VideoStudioError):
        stage7_remote.RemoteVideoConfig(
            base_url='https://video.example.com', api_key=''
        ).validate()


async def test_submit_persists_task_id_before_polling_and_downloads(project):
    project_id, asset = project
    seen = {'submit': [], 'poll': 0, 'download': 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == 'video.example.com':
            assert request.headers['authorization'] == 'Bearer k-test'
            assert request.headers['accept'] == 'application/json'
        if request.method == 'POST' and path == '/v1/videos/generations':
            seen['submit'].append(json.loads(request.content))
            assert request.headers['content-type'] == 'application/json'
            return httpx.Response(
                200,
                json={
                    'id': 'submission-100',
                    'task_id': 'T-100',
                    'object': 'video.generation.task',
                    'status': 'submitted',
                },
            )
        if request.method == 'GET' and path == '/v1/videos/generations/T-100':
            assert request.headers['content-type'] == 'application/json'
            seen['poll'] += 1
            stored = storage.get_project_sync(project_id).remote_tasks['stage7']
            assert stored.task_id == 'T-100'
            if seen['poll'] == 1:
                return httpx.Response(
                    200, json={'status': 'running', 'progress': 40}
                )
            return httpx.Response(
                200,
                json={
                    'status': 'succeeded',
                    'video_url': 'https://cdn.example.com/out.mp4',
                },
            )
        if request.url.host == 'cdn.example.com' and path == '/out.mp4':
            seen['download'] += 1
            return httpx.Response(200, content=MP4_BYTES)
        pytest.fail(f'Unexpected request: {request.method} {path}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await stage7_remote.run_remote_video(
            project_id,
            config=_config(),
            model='seedance-2.5',
            prompt='手部打开收纳盒',
            ratio='9:16',
            duration='10',
            asset_ids=[asset.asset_id],
            client=client,
            poll_interval_s=0,
        )

    assert result.task_id == 'T-100'
    body = seen['submit'][0]
    assert body['model'] == 'seedance-2.5'
    assert body['duration'] == 10
    assert body['aspect_ratio'] == '9:16'
    assert body['size'] == '720x1280'
    assert body['resolution'] == '720p'
    assert body['images'][0].startswith('data:image/jpeg;base64,')
    assert seen['poll'] == 2 and seen['download'] == 1
    video = storage.resolve_project_file_sync(project_id, result.rel_path)
    assert video.read_bytes() == MP4_BYTES
    saved = storage.get_project_sync(project_id)
    assert saved.video.rel_path == 'stage7/T-100.mp4'
    assert saved.video.download_url
    assert not saved.confirmations.output.confirmed
    record = saved.remote_tasks['stage7']
    assert (
        record.status == 'completed' and record.output_path == result.rel_path
    )


@pytest.mark.parametrize('first_status', [404, 403, 429, 500])
async def test_submit_uses_singular_fallback_only_after_404(
    project, first_status
):
    project_id, asset = project
    submitted = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == 'POST':
            submitted.append((path, request.content))
            if path == '/v1/videos/generations':
                return httpx.Response(first_status)
            assert path == '/v1/video/generations'
            return httpx.Response(
                200, json={'task_id': 'T-101', 'status': 'submitted'}
            )
        if request.method == 'GET' and path == '/v1/videos/generations/T-101':
            return httpx.Response(
                200,
                json={
                    'status': 'succeeded',
                    'video_url': 'https://cdn.example.com/out.mp4',
                },
            )
        if request.url.host == 'cdn.example.com' and path == '/out.mp4':
            return httpx.Response(200, content=MP4_BYTES)
        pytest.fail(f'Unexpected request: {request.method} {path}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        run = stage7_remote.run_remote_video(
            project_id,
            config=_config(),
            model='seedance-2.5',
            prompt='p',
            ratio='9:16',
            duration='5',
            asset_ids=[asset.asset_id],
            client=client,
        )
        if first_status == 404:
            result = await run
            assert result.task_id == 'T-101'
            video = storage.resolve_project_file_sync(
                project_id, result.rel_path
            )
            assert video.read_bytes() == MP4_BYTES
            assert [path for path, _ in submitted] == [
                '/v1/videos/generations',
                '/v1/video/generations',
            ]
            assert submitted[0][1] == submitted[1][1]
        else:
            with pytest.raises(VideoStudioError) as err:
                await run
            assert err.value.upstream_message == f'HTTP {first_status}'
            assert err.value.retryable == (first_status in (429, 500))
            assert [path for path, _ in submitted] == ['/v1/videos/generations']
            assert (
                'stage7'
                not in storage.get_project_sync(project_id).remote_tasks
            )


@pytest.mark.parametrize(
    'poll_codes',
    [(404, 200), (404, 404, 200), (404, 404, 404), (403,), (404, 403)],
)
async def test_poll_uses_fallback_paths_only_after_404(project, poll_codes):
    project_id, asset = project
    paths = [
        b'/v1/videos/generations/T%2F400',
        b'/v1/video/generations/T%2F400',
        b'/api/tasks/T%2F400',
    ]
    polled = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            return httpx.Response(200, json={'task_id': 'T/400'})
        if request.url.host == 'cdn.example.com':
            return httpx.Response(200, content=MP4_BYTES)
        index = len(polled)
        polled.append(request.url.raw_path)
        assert index < len(poll_codes), polled
        code = poll_codes[index]
        if code == 200:
            return httpx.Response(
                200,
                json={
                    'status': 'succeeded',
                    'video_url': 'https://cdn.example.com/out.mp4',
                },
            )
        return httpx.Response(code, json={'message': 'route unavailable'})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        run = stage7_remote.run_remote_video(
            project_id,
            config=_config(),
            model='seedance-2.5',
            prompt='p',
            ratio='9:16',
            duration='5',
            asset_ids=[asset.asset_id],
            client=client,
        )
        if poll_codes[-1] == 200:
            result = await run
            assert result.url == 'https://cdn.example.com/out.mp4'
        else:
            with pytest.raises(VideoStudioError) as err:
                await run
            assert err.value.upstream_message == 'route unavailable'
            assert not err.value.retryable
    assert polled == paths[: len(poll_codes)]


async def test_resume_does_not_resubmit_when_task_id_is_recorded(project):
    project_id, asset = project
    calls = {'submit': 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            calls['submit'] += 1
            return httpx.Response(200, json={'id': 'T-200'})
        if request.url.path == '/api/tasks/T-200':
            return httpx.Response(
                200,
                json={
                    'status': 'done',
                    'file_urls': ['https://cdn.example.com/a.mp4'],
                },
            )
        if request.url.host == 'cdn.example.com':
            return httpx.Response(200, content=MP4_BYTES)
        return httpx.Response(404)

    async def run(client, fail_download: bool):
        return await stage7_remote.run_remote_video(
            project_id,
            config=_config(),
            model='seedance-2.0',
            prompt='p',
            ratio='1:1',
            duration='5',
            asset_ids=[asset.asset_id],
            client=client,
            poll_interval_s=0,
        )

    def boom(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'cdn.example.com':
            return httpx.Response(500)
        return handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as client:
        with pytest.raises(VideoStudioError):
            await run(client, True)
    assert calls['submit'] == 1
    assert (
        storage.get_project_sync(project_id).remote_tasks['stage7'].task_id
        == 'T-200'
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await run(client, False)
    assert calls['submit'] == 2 - 1
    assert result.task_id == 'T-200'


@pytest.mark.parametrize(
    'details, expected',
    [
        (
            {
                'error': {
                    'message': ' 内容审核未通过 ',
                    'code': 'content_policy',
                },
                'fail_reason': 'lower-priority reason',
                'message': 'task fetched',
            },
            '内容审核未通过',
        ),
        (
            {
                'error': {'message': ' ', 'code': 'content_policy'},
                'fail_reason': 'x',
            },
            'content_policy',
        ),
        ({'error': {'code': 123}}, '123'),
        ({'error': None, 'fail_reason': '资源不足'}, '资源不足'),
        ({'message': 'legacy failure'}, 'legacy failure'),
        ({}, '视频生成失败'),
    ],
)
async def test_failed_status_surfaces_upstream_message_and_records_failure(
    project,
    details,
    expected,
):
    project_id, asset = project

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            return httpx.Response(200, json={'task_id': 'T-300'})
        return httpx.Response(200, json={'status': ' FAILED ', **details})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(VideoStudioError) as err:
            await stage7_remote.run_remote_video(
                project_id,
                config=_config(),
                model='seedance-2.5',
                prompt='p',
                ratio='9:16',
                duration='5',
                asset_ids=[asset.asset_id],
                client=client,
                poll_interval_s=0,
            )
    assert err.value.code == 'STAGE7_UPSTREAM'
    assert err.value.message == expected
    record = storage.get_project_sync(project_id).remote_tasks['stage7']
    assert record.status == 'failed'
    assert record.message == expected


async def test_missing_task_id_in_submit_response_is_an_error(project):
    project_id, asset = project

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={'message': 'ok but no id'})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(VideoStudioError) as err:
            await stage7_remote.run_remote_video(
                project_id,
                config=_config(),
                model='seedance-2.5',
                prompt='p',
                ratio='9:16',
                duration='5',
                asset_ids=[asset.asset_id],
                client=client,
                poll_interval_s=0,
            )
    assert err.value.code == 'STAGE7_UPSTREAM'
    assert 'stage7' not in storage.get_project_sync(project_id).remote_tasks


async def test_batch_stage7_uses_remote_for_seedance_and_keeps_local_ffmpeg(
    project, tmp_path, monkeypatch
):
    project_id, asset = project
    monkeypatch.setenv('VIDEO_API_BASE_URL', 'https://video.example.com')
    monkeypatch.setenv('VIDEO_API_KEY', 'k-test')
    storage.update_project_sync(
        project_id,
        lambda p: p.model_copy(
            update={
                'script': p.script.model_copy(
                    update={'voiceover_script': '整段剧本'}
                ),
                'stage6_template': p.stage6_template.model_copy(
                    update={
                        'constraints': ['禁止字幕', '禁止水印'],
                        'shot_prompts': [
                            Stage6ShotPromptItem(
                                shot_id='S1', prompt_en='shot one'
                            ),
                            Stage6ShotPromptItem(
                                shot_id='S2', prompt_en='shot two'
                            ),
                        ],
                        'reference_order': [
                            Stage6ReferenceOrderItem(
                                order=1,
                                group='product',
                                group_label='商品',
                                label='front',
                                rel_path=asset.rel_path,
                                archive_path='a/front.png',
                            ),
                            Stage6ReferenceOrderItem(
                                order=2,
                                group='reverse_frame',
                                group_label='原片帧',
                                label='frame',
                                rel_path=asset.rel_path,
                                archive_path='a/frame.jpg',
                            ),
                        ],
                    }
                ),
            }
        ),
    )
    submitted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            submitted.append(json.loads(request.content))
            return httpx.Response(200, json={'id': 'T-900'})
        if request.url.path == '/v1/videos/generations/T-900':
            return httpx.Response(
                200,
                json={
                    'status': 'done',
                    'file_urls': ['https://cdn.example.com/x.mp4'],
                },
            )
        if request.url.host == 'cdn.example.com':
            return httpx.Response(200, content=MP4_BYTES)
        return httpx.Response(404)

    async def no_local_compose(*_args, **_kwargs):
        raise AssertionError('seedance must not use local compose')

    monkeypatch.setattr(
        production, 'compose_video_for_project', no_local_compose
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = BatchPipelineAdapter(
            upload_dir=tmp_path,
            store=BatchStore(tmp_path / 'batch.json'),
            gateway_client=client,
        )
        task_id = await adapter.stage7_submit(
            project_id,
            {'model': 'seedance-2.5', 'ratio': '9:16', 'duration': '10'},
        )
        view = {'status': 'run'}
        for _ in range(100):
            view = await adapter.stage7_get_job(project_id, task_id)
            if view['status'] != 'run':
                break
            await asyncio.sleep(0.02)
    assert view['status'] == 'done', view
    body = submitted[0]
    assert body['prompt'] == (
        '整段剧本\n\nshot one\n\nshot two\n\n禁止字幕；禁止水印'
    )
    assert len(body['images']) == 1
    saved = await adapter.stage7_save(
        project_id, task_id, str(tmp_path / 'out')
    )
    assert await asyncio.to_thread(Path(saved).read_bytes) == MP4_BYTES


async def test_batch_stage7_keeps_local_ffmpeg_for_main_video_model(
    project, tmp_path, monkeypatch
):
    project_id, _asset = project
    monkeypatch.delenv('VIDEO_API_KEY', raising=False)
    called: list[str] = []

    async def fake_compose(pid, _req):
        called.append(pid)
        raise RuntimeError('stop after proving the local branch ran')

    monkeypatch.setattr(production, 'compose_video_for_project', fake_compose)
    adapter = BatchPipelineAdapter(
        upload_dir=tmp_path, store=BatchStore(tmp_path / 'batch.json')
    )
    task_id = await adapter.stage7_submit(
        project_id,
        {'model': 'taobao-main-video', 'ratio': '9:16', 'duration': '10'},
    )
    for _ in range(100):
        view = await adapter.stage7_get_job(project_id, task_id)
        if view['status'] != 'run':
            break
        await asyncio.sleep(0.02)
    assert called == [project_id]
    assert view['status'] == 'failed'


async def test_batch_stage7_rejects_unsupported_ratio_instead_of_silently_changing_it(
    project, tmp_path, monkeypatch
):
    project_id, _asset = project
    monkeypatch.setenv('VIDEO_API_BASE_URL', 'https://video.example.com')
    monkeypatch.setenv('VIDEO_API_KEY', 'k-test')
    storage.update_project_sync(
        project_id,
        lambda p: p.model_copy(
            update={
                'stage6_template': p.stage6_template.model_copy(
                    update={
                        'shot_prompts': [
                            Stage6ShotPromptItem(shot_id='S1', prompt_en='x')
                        ]
                    }
                )
            }
        ),
    )
    adapter = BatchPipelineAdapter(
        upload_dir=tmp_path, store=BatchStore(tmp_path / 'batch.json')
    )
    with pytest.raises(VideoStudioError) as err:
        await adapter.stage7_submit(
            project_id,
            {'model': 'seedance-2.5', 'ratio': '3:4', 'duration': '10'},
        )
    assert err.value.code == 'STAGE7_INVALID'
    assert '3:4' in err.value.message


def test_protocol_selection_and_model_id_validation():
    assert stage7_remote.resolve_protocol('seedance-2.5') == 'seedance'
    assert stage7_remote.resolve_protocol('seedance-2.0') == 'seedance'
    assert (
        stage7_remote.resolve_protocol('gemini-omni-1.2-flash')
        == 'openai_videos'
    )
    assert (
        stage7_remote.resolve_protocol('veo-3.1-generate-preview')
        == 'openai_videos'
    )
    assert (
        stage7_remote.resolve_protocol('seedance-2.5', 'openai_videos')
        == 'openai_videos'
    )
    assert (
        stage7_remote.resolve_protocol('gemini-omni-1.2-flash', 'seedance')
        == 'seedance'
    )

    for bad_model in ('', '../evil', 'bad model', 'vendor/model', 'x' * 81):
        with pytest.raises(VideoStudioError) as err:
            stage7_remote.validate_model_id(bad_model)
        assert err.value.code == 'STAGE7_INVALID'
        assert err.value.status_code == 400


async def test_openai_videos_submit_poll_and_redirect_download(project):
    project_id, asset = project
    seen = {'submit': [], 'poll': 0, 'content_auth': [], 'cdn_auth': []}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == 'video.example.com':
            if request.method == 'POST' and path == '/v1/videos':
                assert request.headers['authorization'] == 'Bearer k-test'
                assert request.headers['content-type'] == 'application/json'
                seen['submit'].append(json.loads(request.content))
                return httpx.Response(
                    200,
                    json={
                        'id': 'omni-100',
                        'object': 'video',
                        'model': 'gemini-omni-1.2-flash',
                        'status': 'queued',
                        'progress': 0,
                        'size': '720x1280',
                        'seconds': '8',
                        'completed_at': None,
                        'error': None,
                    },
                )
            if request.method == 'GET' and path == '/v1/videos/omni-100':
                assert request.headers['authorization'] == 'Bearer k-test'
                stored = storage.get_project_sync(project_id).remote_tasks[
                    'stage7'
                ]
                assert stored.task_id == 'omni-100'
                seen['poll'] += 1
                if seen['poll'] == 1:
                    return httpx.Response(
                        200,
                        json={
                            'id': 'omni-100',
                            'object': 'video',
                            'status': 'in_progress',
                            'progress': 55,
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        'id': 'omni-100',
                        'object': 'video',
                        'status': 'completed',
                        'progress': 100,
                        'completed_at': 1764835200,
                        'error': None,
                    },
                )
            if request.method == 'GET' and path == '/v1/videos/omni-100/content':
                seen['content_auth'].append(
                    request.headers.get('authorization')
                )
                return httpx.Response(
                    302,
                    headers={'Location': 'https://cdn.example.com/omni-100.mp4'},
                )
        if request.url.host == 'cdn.example.com' and path == '/omni-100.mp4':
            seen['cdn_auth'].append(request.headers.get('authorization'))
            return httpx.Response(200, content=MP4_BYTES)
        pytest.fail(f'Unexpected request: {request.method} {request.url}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await stage7_remote.run_remote_video(
            project_id,
            config=stage7_remote.RemoteVideoConfig(
                base_url='https://video.example.com/v1', api_key='k-test'
            ),
            model='gemini-omni-1.2-flash',
            prompt='桌面收纳盒展示',
            ratio='9:16',
            duration='8',
            asset_ids=[asset.asset_id],
            model_capabilities={
                'id': 'gemini-omni-1.2-flash',
                'duration_range': {
                    'min': 3,
                    'max': 15,
                    'step': 1,
                    'default': 10,
                },
                'aspect_ratios': ['16:9', '9:16'],
            },
            client=client,
            poll_interval_s=0,
        )

    assert result.task_id == 'omni-100'
    body = seen['submit'][0]
    assert body['model'] == 'gemini-omni-1.2-flash'
    assert body['prompt'] == '桌面收纳盒展示'
    assert body['seconds'] == '8'
    assert body['size'] == '720x1280'
    assert isinstance(body['input_reference'], str)
    assert body['input_reference'].startswith('data:image/jpeg;base64,')
    assert seen['poll'] == 2
    assert seen['content_auth'] == ['Bearer k-test']
    assert seen['cdn_auth'] == [None]
    video = storage.resolve_project_file_sync(project_id, result.rel_path)
    assert video.read_bytes() == MP4_BYTES
    record = storage.get_project_sync(project_id).remote_tasks['stage7']
    assert record.status == 'completed'
    assert record.output_path == result.rel_path


async def test_openai_videos_failed_surfaces_error_code_and_message(project):
    project_id, asset = project

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path == '/v1/videos':
            return httpx.Response(
                200, json={'id': 'omni-fail-1', 'status': 'queued'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-fail-1'
        ):
            return httpx.Response(
                200,
                json={
                    'id': 'omni-fail-1',
                    'status': 'failed',
                    'error': {
                        'code': 'video_generation_failed',
                        'message': 'content blocked by safety filter',
                    },
                },
            )
        pytest.fail(f'Unexpected request: {request.method} {request.url}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(VideoStudioError) as err:
            await stage7_remote.run_remote_video(
                project_id,
                config=_config(),
                model='gemini-omni-1.2-flash',
                prompt='p',
                ratio='16:9',
                duration='10',
                asset_ids=[asset.asset_id],
                client=client,
                poll_interval_s=0,
            )
    assert err.value.code == 'STAGE7_UPSTREAM'
    assert 'video_generation_failed' in err.value.message
    assert 'content blocked by safety filter' in err.value.message
    record = storage.get_project_sync(project_id).remote_tasks['stage7']
    assert record.status == 'failed'
    assert 'video_generation_failed' in (record.message or '')


async def test_openai_videos_rejects_unsupported_ratio_and_duration_bounds(
    project,
):
    project_id, asset = project
    called = {'count': 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        called['count'] += 1
        return httpx.Response(500)

    caps = {
        'id': 'gemini-omni-1.2-flash',
        'duration_range': {'min': 3, 'max': 15, 'step': 1, 'default': 10},
        'aspect_ratios': ['16:9', '9:16'],
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(VideoStudioError) as ratio_err:
            await stage7_remote.run_remote_video(
                project_id,
                config=_config(),
                model='gemini-omni-1.2-flash',
                prompt='p',
                ratio='1:1',
                duration='8',
                asset_ids=[asset.asset_id],
                model_capabilities=caps,
                client=client,
            )
        assert ratio_err.value.code == 'STAGE7_INVALID'
        assert ratio_err.value.status_code == 400
        assert '1:1' in ratio_err.value.message

        with pytest.raises(VideoStudioError) as dur_err:
            await stage7_remote.run_remote_video(
                project_id,
                config=_config(),
                model='gemini-omni-1.2-flash',
                prompt='p',
                ratio='16:9',
                duration='30',
                asset_ids=[asset.asset_id],
                model_capabilities=caps,
                client=client,
            )
        assert dur_err.value.code == 'STAGE7_INVALID'
        assert dur_err.value.status_code == 400
        assert '3–15' in dur_err.value.message
    assert called['count'] == 0


async def test_openai_videos_input_reference_rejection_surfaces_clear_error(
    project,
):
    project_id, asset = project

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path == '/v1/videos':
            return httpx.Response(
                400,
                json={
                    'error': {
                        'code': 'invalid_request_error',
                        'message': 'unknown parameter input_reference',
                    }
                },
            )
        pytest.fail(f'Unexpected request: {request.method} {request.url}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(VideoStudioError) as err:
            await stage7_remote.run_remote_video(
                project_id,
                config=_config(),
                model='gemini-omni-1.2-flash',
                prompt='p',
                ratio='16:9',
                duration='8',
                asset_ids=[asset.asset_id],
                client=client,
            )
    assert err.value.code == 'STAGE7_UPSTREAM'
    assert 'input_reference' in err.value.message
    assert 'unknown parameter input_reference' in err.value.upstream_message


async def test_batch_stage7_uses_openai_videos_for_non_seedance_models(
    project, tmp_path, monkeypatch
):
    project_id, asset = project
    monkeypatch.setenv('VIDEO_API_BASE_URL', 'https://video.example.com/v1')
    monkeypatch.setenv('VIDEO_API_KEY', 'k-test')
    storage.update_project_sync(
        project_id,
        lambda p: p.model_copy(
            update={
                'script': p.script.model_copy(
                    update={'voiceover_script': '核心展示'}
                ),
                'stage6_template': p.stage6_template.model_copy(
                    update={
                        'shot_prompts': [
                            Stage6ShotPromptItem(
                                shot_id='S1', prompt_en='hero shot'
                            )
                        ],
                        'reference_order': [
                            Stage6ReferenceOrderItem(
                                order=1,
                                group='product',
                                group_label='商品',
                                label='front',
                                rel_path=asset.rel_path,
                                archive_path='a/front.png',
                            ),
                            Stage6ReferenceOrderItem(
                                order=2,
                                group='product',
                                group_label='商品',
                                label='side',
                                rel_path=asset.rel_path,
                                archive_path='a/side.png',
                            ),
                        ],
                    }
                ),
            }
        ),
    )
    submitted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path == '/v1/videos':
            submitted.append(json.loads(request.content))
            return httpx.Response(
                200, json={'id': 'omni-batch-1', 'status': 'queued'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-batch-1'
        ):
            return httpx.Response(
                200, json={'id': 'omni-batch-1', 'status': 'completed'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-batch-1/content'
        ):
            return httpx.Response(200, content=MP4_BYTES)
        pytest.fail(f'Unexpected request: {request.method} {request.url}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = BatchPipelineAdapter(
            upload_dir=tmp_path,
            store=BatchStore(tmp_path / 'batch.json'),
            gateway_client=client,
        )
        task_id = await adapter.stage7_submit(
            project_id,
            {
                'model': 'gemini-omni-1.2-flash',
                'ratio': '16:9',
                'duration': '8',
            },
        )
        view = {'status': 'run'}
        for _ in range(100):
            view = await adapter.stage7_get_job(project_id, task_id)
            if view['status'] != 'run':
                break
            await asyncio.sleep(0.02)

    assert view['status'] == 'done', view
    body = submitted[0]
    assert body['model'] == 'gemini-omni-1.2-flash'
    assert body['seconds'] == '8'
    assert body['size'] == '1280x720'
    assert isinstance(body['input_reference'], str)
    assert body['input_reference'].startswith('data:image/jpeg;base64,')
    saved = await adapter.stage7_save(
        project_id, task_id, str(tmp_path / 'out')
    )
    assert await asyncio.to_thread(Path(saved).read_bytes) == MP4_BYTES


async def test_openai_videos_omits_input_reference_without_images(project):
    project_id, _asset = project
    submitted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path == '/v1/videos':
            submitted.append(json.loads(request.content))
            return httpx.Response(
                200, json={'id': 'omni-t2v-1', 'status': 'queued'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-t2v-1'
        ):
            return httpx.Response(
                200, json={'id': 'omni-t2v-1', 'status': 'completed'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-t2v-1/content'
        ):
            return httpx.Response(200, content=MP4_BYTES)
        pytest.fail(f'Unexpected request: {request.method} {request.url}')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        result = await stage7_remote.run_remote_video(
            project_id,
            config=_config(),
            model='gemini-omni-1.2-flash',
            prompt='纯文生视频测试',
            ratio='16:9',
            duration='8',
            reference_paths=[],
            client=client,
            poll_interval_s=0,
        )

    assert result.task_id == 'omni-t2v-1'
    assert 'input_reference' not in submitted[0]


def _seed_record(project_id, **fields):
    record = RemoteTaskRecord(
        step='stage7', provider=stage7_remote.PROVIDER, **fields
    )
    storage.update_project_sync(
        project_id,
        lambda p: p.model_copy(update={'remote_tasks': {'stage7': record}}),
    )


async def _run_openai(project_id, handler, **options):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        return await stage7_remote.run_remote_video(
            project_id,
            config=_config(),
            model='gemini-omni-1.2-flash',
            prompt='新的提示词',
            ratio='16:9',
            duration='8',
            reference_paths=[],
            client=client,
            poll_interval_s=0,
            **options,
        )


def _openai_gateway(seen, *, new_id):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(f'{request.method} {path}')
        if request.method == 'POST' and path == '/v1/videos':
            return httpx.Response(200, json={'id': new_id, 'status': 'queued'})
        if path == f'/v1/videos/{new_id}':
            return httpx.Response(
                200, json={'id': new_id, 'status': 'completed'}
            )
        if path.endswith('/content'):
            return httpx.Response(200, content=MP4_BYTES)
        if path == '/v1/videos/old-task':
            return httpx.Response(
                200, json={'id': 'old-task', 'status': 'completed'}
            )
        pytest.fail(f'Unexpected request: {request.method} {path}')

    return handler


@pytest.mark.parametrize('status', ['submitted', 'running', 'pending_claim'])
async def test_unfinished_record_without_fingerprint_is_not_reused(
    project, status
):
    project_id, _ = project
    _seed_record(project_id, task_id='old-task', status=status)
    seen = []

    result = await _run_openai(
        project_id, _openai_gateway(seen, new_id='new-task')
    )

    assert result.task_id == 'new-task'
    assert 'GET /v1/videos/old-task' not in seen
    assert seen[0] == 'POST /v1/videos'
    record = storage.get_project_sync(project_id).remote_tasks['stage7']
    assert record.task_id == 'new-task'
    assert record.input_hash
    kept = [
        row
        for row in video_versions.list_versions(project_id)
        if row.get('upstream_task_id') == 'old-task'
    ]
    assert len(kept) == 1
    assert kept[0]['status'] == 'failed'
    assert 'old-task' in kept[0]['message']


async def test_explicit_resume_still_follows_record_without_fingerprint(
    project,
):
    project_id, _ = project
    _seed_record(project_id, task_id='old-task', status='running')
    seen = []

    result = await _run_openai(
        project_id,
        _openai_gateway(seen, new_id='new-task'),
        expected_upstream='old-task',
    )

    assert result.task_id == 'old-task'
    assert not any(line.startswith('POST') for line in seen)


async def test_resumed_task_missing_upstream_stops_blocking_new_submissions(
    project,
):
    project_id, _ = project
    seen = []
    gone = {'old': False}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(f'{request.method} {path}')
        if request.method == 'POST':
            new_id = 'second' if gone['old'] else 'first'
            return httpx.Response(200, json={'id': new_id, 'status': 'queued'})
        if path == '/v1/videos/first':
            if gone['old']:
                return httpx.Response(404, json={'error': 'task not found'})
            return httpx.Response(
                200, json={'id': 'first', 'status': 'in_progress'}
            )
        if path == '/v1/videos/second':
            return httpx.Response(
                200, json={'id': 'second', 'status': 'completed'}
            )
        if path == '/v1/videos/second/content':
            return httpx.Response(200, content=MP4_BYTES)
        pytest.fail(f'Unexpected request: {request.method} {path}')

    with pytest.raises(VideoStudioError) as waiting:
        await _run_openai(project_id, handler, max_wait_s=-1)
    assert waiting.value.code == 'STAGE7_POLL_TIMEOUT'
    gone['old'] = True

    with pytest.raises(VideoStudioError) as missing:
        await _run_openai(project_id, handler)
    assert missing.value.code == 'STAGE7_TASK_MISSING'
    record = storage.get_project_sync(project_id).remote_tasks['stage7']
    assert (record.task_id, record.status) == ('first', 'failed')

    result = await _run_openai(project_id, handler)
    assert result.task_id == 'second'
    assert seen.count('POST /v1/videos') == 2


async def test_not_found_right_after_submit_keeps_the_task_resumable(project):
    project_id, _ = project

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'fresh', 'status': 'queued'})
        return httpx.Response(404, json={'error': 'task not found'})

    with pytest.raises(VideoStudioError) as error:
        await _run_openai(project_id, handler)

    assert error.value.code == 'STAGE7_UPSTREAM'
    record = storage.get_project_sync(project_id).remote_tasks['stage7']
    assert (record.task_id, record.status) == ('fresh', 'submitted')
