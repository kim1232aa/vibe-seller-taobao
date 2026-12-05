"""Muse workflows exercised against an offline gateway and temporary projects."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
import subprocess

from fastapi import HTTPException
import httpx
from PIL import Image
import pytest

from app.auth import get_current_user
from app.main import app
from app.muse import MuseError, storyboard
from app.muse.client import MuseClient, MuseProtocol
from app.muse.models import MuseSegmentRequest
from app.muse.reference_store import configured_uploader
from app.muse.workflow import MuseWorkflow
from app.routers import muse as muse_routes
from app.video_studio import VideoStudioError, storage, video_api_settings
from app.video_studio.batch_models import BatchItem, BatchJob, BatchStep
from app.video_studio.batch_pipeline import build_default_batch_runner
from app.video_studio.batch_store import BatchStore
from app.video_studio.media import (
    probe_media_sync,
    resolve_ffmpeg_bin,
    resolve_ffprobe_bin,
)
from app.video_studio.schemas import CreateProjectRequest, MuseScriptResult

pytestmark = pytest.mark.unit

BASE = 'https://video.example.com'
SUBMIT = '/v1/videos/generations'
GROUPS = '/v1/videos/groups/'
CREATE_GROUP = GROUPS.rstrip('/')
GID = 'vgrp_0123456789ABCDEF0123456789ABCDEF'
MP4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 64


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv('VIDEO_STUDIO_DIR', str(tmp_path / 'studio'))
    for key in (
        'WORKBENCH_MUSE_IMAGE_TRANSPORT',
        'MUSE_REFERENCE_LIMIT',
    ):
        monkeypatch.delenv(key, raising=False)
    project_id = storage.create_project_sync(
        CreateProjectRequest(title='acme', aspect_ratio='9:16')
    ).id
    script = MuseScriptResult(
        segments=[
            {
                'segment_index': index,
                'spokenTextZh': f'第 {index} 段口播',
                'spokenTextEn': f'English line {index}',
                'videoPrompt': ' '.join(
                    f'acme shot {shot}'
                    for shot in range(index * 3 - 2, index * 3 + 1)
                )
                + f' English line {index}',
                'shots': [
                    {'visual_prompt': f'acme shot {shot}'}
                    for shot in range(index * 3 - 2, index * 3 + 1)
                ],
            }
            for index in range(1, 4)
        ]
    )
    storage.update_project_sync(
        project_id,
        lambda item: item.model_copy(
            update={
                'script': item.script.model_copy(update={'muse_result': script})
            }
        ),
    )
    refs = storage.project_dir(project_id) / 'stage7' / 'refs'
    refs.mkdir(parents=True)
    for index in range(1, 11):
        Image.new('RGB', (4, 4), (index, 0, 0)).save(refs / f'ref-{index}.png')
    return project_id


def gateway(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def client(http):
    return MuseClient(BASE, 'mock-key', client=http, poll_interval=0)


def state_file(project_id, gid):
    return (
        storage.project_dir(project_id)
        / 'stage7'
        / 'muse-groups'
        / gid
        / 'state.json'
    )


def group_response(status='completed', *, gid=GID, code=200):
    return httpx.Response(
        code,
        json={
            'id': gid,
            'object': 'video.group',
            'status': status,
            'segments': [
                {
                    'index': index,
                    'status': 'completed'
                    if status == 'completed'
                    else 'pending',
                    'url': f'{CREATE_GROUP}/{gid}/segments/{index}/content'
                    if status == 'completed'
                    else '',
                }
                for index in (1, 2, 3)
            ],
        },
    )


def group_client(http):
    return MuseClient(
        BASE,
        'mock-key',
        client=http,
        poll_interval=0,
        protocol=MuseProtocol(reference_transport='url'),
        reference_uploader=lambda path: f'https://cdn.example.com/{path.name}',
    )


def segment():
    return MuseSegmentRequest(
        prompt='test',
        images=['https://cdn.example.com/image.jpg'],
        ratio='9:16',
        resolution='1080p',
    )


async def test_group_wire_contract():
    key = 'a' * 32
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        assert request.headers['authorization'] == 'Bearer mock-key'
        assert 'Chrome/128.0.0.0' in request.headers['user-agent']
        if request.url.path == CREATE_GROUP + '/abandon':
            assert request.headers['Idempotency-Key'] == key
            assert not request.content
            return httpx.Response(204)
        if request.url.path == CREATE_GROUP:
            assert request.headers['Idempotency-Key'] == key
            if request.method == 'GET':
                return group_response()
            assert json.loads(request.content) == {
                'model': 'muse-video',
                'segments': [
                    {
                        'prompt': 'test',
                        'images': ['https://cdn.example.com/image.jpg'],
                        'duration': 10,
                        'aspect_ratio': '9:16',
                        'resolution': '1080p',
                    }
                ]
                * 3,
            }
            return group_response('queued', code=202)
        assert 'Idempotency-Key' not in request.headers
        return group_response()

    async with gateway(handler) as http:
        muse = group_client(http)
        assert (
            await muse.submit_group('muse-video', [segment()] * 3, key)
        ).status == 'queued'
        assert (await muse.recover_group(key)).id == GID
        assert (await muse.poll_group(GID)).segments[1].status == 'done'
        await muse.abandon_group(key)
    assert requests == [
        ('POST', CREATE_GROUP),
        ('GET', CREATE_GROUP),
        ('GET', f'{CREATE_GROUP}/{GID}'),
        ('POST', CREATE_GROUP + '/abandon'),
    ]


@pytest.mark.parametrize(
    'status, url', [('active', ''), ('completed', '/elsewhere')]
)
async def test_group_rejects_invalid_snapshot(status, url):
    def handler(request):
        body = group_response(status).json()
        body['segments'][0]['url'] = url
        return httpx.Response(200, json=body)

    async with gateway(handler) as http:
        with pytest.raises(MuseError) as error:
            await group_client(http).poll_group(GID)
    assert error.value.code == 'MUSE_GROUP_INVALID_RESPONSE'


async def test_generate_group_resumes_ambiguous_post(project):
    requests = []

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            requests.append((
                request.method,
                request.headers['Idempotency-Key'],
            ))
            if request.method == 'POST':
                assert request.headers['content-type'] == 'application/json'
                for i, row in enumerate(
                    json.loads(request.content)['segments'], 1
                ):
                    first = 3 * i - 2
                    wanted = [first, first + 1, first + 2, 10]
                    if i > 1:
                        wanted.append(first - 1)
                    assert row['images'] == [
                        f'https://cdn.example.com/ref-{n}.png' for n in wanted
                    ]
                return httpx.Response(503)
            return group_response()
        assert path.startswith(f'{CREATE_GROUP}/{GID}/segments/')
        return httpx.Response(200, content=MP4)

    async with gateway(handler) as http:
        workflow = MuseWorkflow(group_client(http))
        state = await workflow.generate_all(project)
        assert await workflow.generate_all(project) == state
    assert state.group.id == GID
    assert [method for method, _ in requests] == ['POST', 'GET']
    assert requests[0][1] == requests[1][1]
    for i, segment in state.segments.items():
        assert segment.video_file == f'stage7/muse-groups/{GID}/seg{i}.mp4'
        assert (
            storage.project_dir(project) / segment.video_file
        ).read_bytes() == MP4


async def test_invalid_group_id_is_rejected_before_network(tmp_path):
    def handler(request):
        raise AssertionError('An invalid group ID must never reach the gateway')

    async with gateway(handler) as http:
        muse = client(http)
        for operation in (
            muse.poll_group('../elsewhere'),
            muse.download_segment('vgrp_0000', 1, tmp_path / 'out.mp4'),
            muse.abandon_group('a' * 32 + '\n'),
        ):
            with pytest.raises(MuseError) as error:
                await operation
            assert error.value.code in (
                'INVALID_MUSE_GROUP_ID',
                'INVALID_MUSE_IDEMPOTENCY_KEY',
            )


async def test_partial_group_is_resumed_without_resubmission(project):
    posts = 0
    downloads = []

    def handler(request):
        nonlocal posts
        path = request.url.path
        if path == CREATE_GROUP:
            posts += 1
            return group_response('queued', code=202)
        if path == GROUPS + GID:
            return group_response(gid=path.rsplit('/', 1)[-1])
        index = int(path.split('/')[-2])
        downloads.append(index)
        if downloads == [1, 2]:
            return httpx.Response(503)
        return httpx.Response(200, content=MP4)

    async with gateway(handler) as http:
        with pytest.raises(MuseError):
            await MuseWorkflow(group_client(http)).generate_all(
                project, fresh=False
            )
        persisted = await MuseWorkflow().get_state(project)
        assert persisted.segments[1].status == 'done'
        recovered = await MuseWorkflow(group_client(http)).generate_all(
            project, fresh=False
        )
    assert recovered.status == 'done'
    assert posts == 1
    assert downloads == [1, 2, 2, 3]


async def test_generate_all_recovers_a_missing_single_file_with_its_task_id(
    project,
):
    submitted = []
    polled = []

    def handler(request):
        path = request.url.path
        if path == SUBMIT:
            submitted.append(json.loads(request.content))
            return httpx.Response(200, json={'task_id': f't-{len(submitted)}'})
        if path.startswith('/v1/videos/tasks/'):
            polled.append(path.rsplit('/', 1)[1])
            return httpx.Response(
                200,
                json={
                    'status': 'done',
                    'file_urls': ['https://cdn.example.com/v.mp4'],
                },
            )
        assert request.url.host == 'cdn.example.com'
        return httpx.Response(200, content=MP4)

    async with gateway(handler) as http:
        workflow = MuseWorkflow(client(http))
        state = await workflow.generate_all(project)
        missing = storage.project_dir(project) / state.segments[2].video_file
        missing.unlink()
        restored = await workflow.generate_all(project)

    assert missing.read_bytes() == MP4
    assert restored.segments[2].task_id == 't-2'
    assert polled == ['t-1', 't-2', 't-3', 't-2']
    assert len(submitted) == 3


async def test_each_batch_keeps_the_references_it_actually_sent(project):
    fresh_gid = 'vgrp_' + '1' * 32
    submitted = []
    uploaded = []

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            gid = fresh_gid if submitted else GID
            submitted.append(gid)
            return group_response('queued', gid=gid, code=202)
        if path in (GROUPS + GID, GROUPS + fresh_gid):
            return group_response(gid=path.rsplit('/', 1)[-1])
        return httpx.Response(200, content=MP4)

    def upload(path):
        uploaded.append((path, path.read_bytes()))
        return f'https://cdn.example.com/{path.name}'

    root = storage.project_dir(project)
    frame = root / 'stage7' / 'refs' / 'ref-1.png'
    original = frame.read_bytes()
    async with gateway(handler) as http:
        workflow = MuseWorkflow(
            MuseClient(
                BASE,
                'mock-key',
                client=http,
                poll_interval=0,
                protocol=MuseProtocol(reference_transport='url'),
                reference_uploader=upload,
            )
        )
        first = await workflow.generate_all(project)
        sent = first.segments[1].sent_reference_files
        Image.new('RGB', (4, 4), (0, 200, 0)).save(frame)
        changed = frame.read_bytes()
        second = await workflow.generate_all(project, fresh=True)

    resent = second.segments[1].sent_reference_files
    assert len(sent) == len(resent) > 0
    assert (root / sent[0]).read_bytes() == original
    assert (root / resent[0]).read_bytes() == changed
    assert Path(sent[0]).parent != Path(resent[0]).parent
    assert all('muse-groups' in path.parts for path, _ in uploaded)


async def test_replaced_legacy_frame_is_not_resent_as_an_extra_reference(
    project,
):
    root = storage.project_dir(project)
    replacement = root / 'stage4' / 'muse' / '07.png'
    replacement.parent.mkdir(parents=True)
    Image.new('RGB', (4, 4), 'blue').save(replacement)

    state = await MuseWorkflow().get_state(project)

    assert state.segments[3].storyboard_files == [
        'stage4/muse/07.png',
        'stage7/refs/ref-8.png',
        'stage7/refs/ref-9.png',
    ]
    for segment in state.segments.values():
        assert segment.custom_image_files == ['stage7/refs/ref-10.png']


async def test_fresh_generation_retains_previous_group_files(project):
    fresh_gid = 'vgrp_' + '1' * 32
    submitted = []

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            gid = fresh_gid if submitted else GID
            submitted.append(gid)
            return group_response('queued', gid=gid, code=202)
        if path in (GROUPS + GID, GROUPS + fresh_gid):
            return group_response(gid=path.rsplit('/', 1)[-1])
        assert '/segments/' in path
        return httpx.Response(200, content=MP4)

    async with gateway(handler) as http:
        workflow = MuseWorkflow(group_client(http))
        first = await workflow.generate_all(project)
        second = await workflow.generate_all(project, fresh=True)

    assert first.group.id == GID
    assert second.group.id == fresh_gid
    assert (await MuseWorkflow().get_state(project)).group.id == fresh_gid
    assert state_file(project, GID).is_file()
    assert (
        storage.project_dir(project) / first.segments[1].video_file
    ).read_bytes() == MP4


async def test_authenticated_routes_can_request_single_base64_and_serve_video(
    project, monkeypatch
):
    prefix = f'/api/projects/{project}/stage7/muse'

    def handler(request):
        if request.url.path == SUBMIT:
            assert request.headers['authorization'] == 'Bearer mock-key'
            assert request.headers['accept'] == 'application/json'
            body = json.loads(request.content)
            assert body['ratio'] == '16:9'
            assert 'acme shot 4' in body['prompt']
            assert 'acme shot 3' not in body['prompt']
            assert 'English line 2' in body['prompt']
            assert body['size'] == '1920x1080'
            header, ref = body['images'][0].split(',', 1)
            assert header == 'data:image/jpeg;base64'
            assert base64.b64decode(ref, validate=True).startswith(
                bytes.fromhex('ffd8ff')
            )
            return httpx.Response(200, json={'task_id': 't-2'})
        if request.url.path == '/v1/videos/tasks/t-2':
            return httpx.Response(
                200,
                json={
                    'status': 'done',
                    'file_urls': ['https://cdn.example.com/part.mp4'],
                },
            )
        if request.url.host == 'cdn.example.com':
            assert 'authorization' not in request.headers
            return httpx.Response(200, content=MP4)
        raise AssertionError(
            f'Unexpected request {request.method} {request.url.path}'
        )

    async def deny_auth():
        raise HTTPException(401)

    async with (
        gateway(handler) as http,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url='http://testserver'
        ) as api,
    ):
        monkeypatch.setitem(
            app.dependency_overrides, get_current_user, deny_auth
        )
        assert (await api.get(prefix)).status_code == 401
        monkeypatch.setitem(
            app.dependency_overrides, get_current_user, lambda: None
        )
        workflow = MuseWorkflow(client(http))
        monkeypatch.setattr(muse_routes, 'workflow', workflow)
        assert (
            await api.put(prefix + '/config', json={'ratio': '3:4'})
        ).status_code == 422
        configured = await api.put(prefix + '/config', json={'ratio': '16:9'})
        assert configured.json()['ratio'] == '16:9'
        generated = await api.post(prefix + '/segments/2/generate')
        assert generated.status_code == 202, generated.text
        await workflow.wait_for_generation(project)
        assert (await api.get(prefix)).json()['segments']['2'][
            'taskId'
        ] == 't-2'
        assert (await api.get(prefix + '/segments/1/video')).status_code == 404
        video = await api.get(prefix + '/segments/2/video')
        assert video.status_code == 200
        assert video.headers['content-type'] == 'video/mp4'
        assert video.content == MP4
        status = await api.get(prefix)
        assert status.json()['segments']['2']['status'] == 'done'
        assert (await api.get(prefix + '/merged-video')).status_code == 404
        assert (
            await api.post(prefix + '/segments/4/generate')
        ).status_code == 422


async def test_default_workflow_uses_shared_video_gateway_settings(
    project, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        video_api_settings, 'CONFIG_PATH', tmp_path / 'video-api.json'
    )
    monkeypatch.setenv('VIDEO_API_BASE_URL', BASE + '/shared')
    monkeypatch.setenv('VIDEO_API_KEY', 'mock-shared-key')

    def handler(request):
        path = request.url.path
        if request.url.host == 'cdn.example.com':
            return httpx.Response(200, content=MP4)
        assert request.headers['authorization'] == 'Bearer mock-shared-key'
        if path == '/shared' + SUBMIT:
            return httpx.Response(200, json={'task_id': 't-shared'})
        assert path == '/shared/v1/videos/tasks/t-shared'
        return httpx.Response(
            200,
            json={
                'status': 'done',
                'file_urls': ['https://cdn.example.com/test.mp4'],
            },
        )

    http = gateway(handler)
    monkeypatch.setattr('app.muse.workflow.httpx.AsyncClient', lambda: http)
    state = await MuseWorkflow().generate_segment(project, 3)
    assert state.segments[3].status == 'done'
    assert state.segments[3].task_id == 't-shared'
    assert http.is_closed


async def test_reference_limit_assumption_is_explicit_and_configurable(
    project, monkeypatch
):
    def handler(request):
        raise AssertionError('The configured reference cap must fail locally')

    monkeypatch.setenv('MUSE_REFERENCE_LIMIT', '3')
    async with gateway(handler) as http:
        with pytest.raises(MuseError) as error:
            await MuseWorkflow(client(http)).generate_segment(project, 1)
    assert error.value.code == 'MUSE_REFERENCE_LIMIT'
    assert '1 至 3' in str(error.value)


@pytest.fixture
def tiny_videos(tmp_path):
    try:
        ffmpeg = resolve_ffmpeg_bin()
        resolve_ffprobe_bin()
    except VideoStudioError as exc:
        pytest.skip(exc.message)
    clips = []
    for size, audio in [
        ('36x64', []),
        (
            '48x48',
            [
                '-f',
                'lavfi',
                '-i',
                'sine=frequency=440:duration=0.25',
                '-c:a',
                'aac',
                '-shortest',
            ],
        ),
    ]:
        source = tmp_path / f'in-{size}.mp4'
        subprocess.run(
            [
                ffmpeg,
                '-hide_banner',
                '-loglevel',
                'error',
                '-y',
                '-f',
                'lavfi',
                '-i',
                f'color=blue:s={size}:r=24:d=0.25',
                *audio,
                '-c:v',
                'libx264',
                str(source),
            ],
            check=True,
            capture_output=True,
            timeout=20,
        )
        clips.append(source.read_bytes())
    return clips


@pytest.mark.parametrize('corrupt_last_segment', [False, True])
async def test_synthesis_keeps_inputs_and_writes_quality_report(
    project,
    tiny_videos,
    corrupt_last_segment,
    monkeypatch,
):
    silent, with_audio = tiny_videos

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            return group_response('queued', code=202)
        if path == GROUPS + GID:
            return group_response(gid=path.rsplit('/', 1)[-1])
        index = int(path.split('/')[-2])
        parts = [silent, with_audio, MP4 if corrupt_last_segment else silent]
        return httpx.Response(200, content=parts[index - 1])

    monkeypatch.setitem(
        app.dependency_overrides, get_current_user, lambda: None
    )
    prefix = f'/api/projects/{project}/stage7/muse'
    async with (
        gateway(handler) as http,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url='http://testserver',
        ) as api,
    ):
        workflow = MuseWorkflow(group_client(http))
        monkeypatch.setattr(muse_routes, 'workflow', workflow)
        generated = await api.post(
            prefix + '/generate-all', json={'fresh': False}
        )
        assert generated.status_code == 202, generated.text
        await workflow.wait_for_generation(project)
        synthesis = await api.post(prefix + '/synthesize')
        result = await workflow.get_state(project)
        merged_video = await api.get(prefix + '/merged-video')
        if not corrupt_last_segment:
            draft = await api.post(f'/api/video-studio/projects/{project}/draft', json={'draft_name': 'AcmeMuse', 'mode': 'muse', 'export_zip': True})
            assert draft.status_code == 200, draft.text
            draft_zip = await api.get(draft.json()['draft']['zip_download_url'])
            assert draft_zip.content.startswith(b'PK')
            download = await api.get(f'/api/video-studio/projects/{project}/video/download')
            assert download.content == merged_video.content

    pdir = storage.project_dir(project)
    assert all(
        (pdir / seg.video_file).is_file() for seg in result.segments.values()
    )
    if corrupt_last_segment:
        assert synthesis.json()['detail']['code'] == 'MUSE_SYNTHESIS_FAILED'
        assert result.merge.status == 'error'
        assert merged_video.status_code == 404
        assert not list(
            state_file(project, GID).parent.glob('merged-video.mp4')
        )
        return
    assert synthesis.status_code == 200, synthesis.text
    assert result.merge.status == 'done'
    saved = storage.get_project_sync(project)
    assert saved.muse and saved.muse['group']['id'] == GID
    assert saved.muse['merge']['srtFile'] == result.merge.srt_file
    assert saved.video.rel_path == result.merge.video_file
    assert saved.writeback.muse_group_id == GID
    assert not saved.writeback.readback_verified
    assert (
        result.merge.video_file == f'stage7/muse-groups/{GID}/merged-video.mp4'
    )
    assert (
        result.merge.srt_file
        == f'stage7/muse-groups/{GID}/merged-subtitles.srt'
    )
    assert merged_video.status_code == 200
    assert merged_video.content == (pdir / result.merge.video_file).read_bytes()
    assert 'English line 3' in (pdir / result.merge.srt_file).read_text(
        encoding='utf-8'
    )
    report = json.loads(
        (pdir / result.merge.quality_report_file).read_text(encoding='utf-8')
    )
    probed = probe_media_sync(pdir / result.merge.video_file)
    assert (probed.fps, probed.vcodec, probed.acodec) == (30.0, 'h264', 'aac')
    assert 0.7 <= probed.duration <= 0.9
    assert (report['width'], report['height']) == (36, 64)
    assert report['duration'] == probed.duration
    assert [segment['has_audio'] for segment in report['segments']] == [
        False,
        True,
        False,
    ]
    assert report['warnings']


async def test_explicit_fresh_only_replaces_unaccepted_group_after_abandon(
    project,
):
    events = []
    abandon_status = 409

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            events.append((request.method, request.headers['Idempotency-Key']))
            if len([op for op, _ in events if op == 'POST']) == 1:
                return httpx.Response(503 if request.method == 'POST' else 404)
            return group_response('queued', code=202)
        if path == CREATE_GROUP + '/abandon':
            events.append(('abandon', request.headers['Idempotency-Key']))
            return httpx.Response(abandon_status)
        if path == GROUPS + GID:
            return group_response()
        return httpx.Response(200, content=MP4)

    async with gateway(handler) as http:
        workflow = MuseWorkflow(group_client(http))
        with pytest.raises(MuseError):
            await workflow.generate_all(project)
        first = await workflow.get_state(project)
        assert first.group.status == 'submitting'
        assert first.group.id is None
        assert 'idempotencyKey' not in first.model_dump(by_alias=True)['group']
        with pytest.raises(MuseError):
            await workflow.generate_all(project, fresh=True)
        assert (await workflow.get_state(project)).run_id == first.run_id
        abandon_status = 204
        result = await workflow.generate_all(project, fresh=True)
    assert result.group.id == GID
    old_key = events[0][1]
    assert events[:4] == [
        (op, old_key) for op in ('POST', 'GET', 'abandon', 'abandon')
    ]
    assert events[4][0] == 'POST' and events[4][1] != old_key


async def test_manual_video_does_not_replace_group_clip(project, tiny_videos):
    clip, manual = tiny_videos

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            return group_response('queued', code=202)
        if path == GROUPS + GID:
            return group_response()
        if '/segments/' in path:
            return httpx.Response(200, content=clip)
        if path == SUBMIT:
            return httpx.Response(200, json={'task_id': 'manual-1'})
        if path == '/v1/videos/tasks/manual-1':
            return httpx.Response(
                200, json={'status': 'complete', 'object': 'video'}
            )
        assert path == '/v1/videos/manual-1/content'
        assert request.headers['authorization'] == 'Bearer mock-key'
        return httpx.Response(200, content=manual)

    async with gateway(handler) as http:
        workflow = MuseWorkflow(group_client(http))
        await workflow.generate_all(project)
        merged = await workflow.synthesize(project)
        after = await workflow.generate_segment(project, 1)
        assert (await workflow.video_path(project, 1)).read_bytes() == clip
        assert (
            await workflow.video_path(project, 1, manual=True)
        ).read_bytes() == manual
        assert after.merge == merged.merge
        synthesized = await workflow.synthesize(project)
    assert synthesized.segments[1].has_audio is False
    assert synthesized.manual_segments[1].has_audio is True


async def test_generate_story_frames_resumes_missing_slots_and_preserves_other_choices(
    project,
):
    clean = storage.create_project_sync(
        CreateProjectRequest(title='acme frames')
    ).id
    buff = io.BytesIO()
    Image.new('RGB', (32, 32), 'navy').save(buff, 'PNG')
    raw = buff.getvalue()
    storage.store_project_asset_sync(
        clean,
        raw_bytes=raw,
        width=32,
        height=32,
        ext='png',
        source_type='upload',
        source_name='widget.png',
    )
    calls = []

    async def generate(**kw):
        calls.append(kw['prompt'])
        return raw

    await storyboard.generate_frames(clean, index=5, generate_fn=generate)
    partial = storyboard.storyboard_paths(storage.project_dir(clean))
    assert set(partial) == {5}
    with pytest.raises(MuseError, match='九张'):
        storyboard.script_frames(clean)
    await storyboard.generate_frames(clean, generate_fn=generate)
    options = await storyboard.generate_frames(clean, generate_fn=generate)
    assert len(calls) == 9
    assert [
        v['slot'] for v in options if v['kind'] == 'storyboardFiles'
    ] == list(range(1, 10))
    await storyboard.generate_frames(
        clean, index=7, replace=True, generate_fn=generate
    )
    assert len(calls) == 10 and '分镜 7' in calls[-1]
    paths, digests = storyboard.script_frames(clean)
    assert len(paths) == len(digests) == 9


async def test_batch_muse_resumes_group_and_exports_its_merged_file(
    project, tiny_videos, tmp_path
):
    group_posts = []

    def handler(request):
        path = request.url.path
        if path == CREATE_GROUP:
            group_posts.append(path)
            return group_response('queued', code=202)
        if path == GROUPS + GID:
            return group_response(gid=GID)
        return httpx.Response(200, content=tiny_videos[0])

    job = BatchJob(
        id='demo',
        model='muse-video',
        ratio='9:16',
        output_dir=str(tmp_path / 'export'),
    )
    item = BatchItem(url='https://example.com/item', project_id=project)
    runner, adapter = build_default_batch_runner(
        tmp_path, BatchStore(tmp_path / 'batch.json')
    )
    async with gateway(handler) as http:
        adapter.muse_workflow = MuseWorkflow(group_client(http))
        await runner.run_step(BatchStep.STAGE7, item, job)
        await runner.run_step(BatchStep.STAGE7, item, job)
        await runner.run_step(BatchStep.SAVE, item, job)
    assert group_posts == [CREATE_GROUP]
    expected = (
        storage.project_dir(project)
        / 'stage7'
        / 'muse-groups'
        / GID
        / 'merged-video.mp4'
    )
    assert await asyncio.to_thread(
        Path(item.file).read_bytes
    ) == await asyncio.to_thread(expected.read_bytes)


async def test_reference_edit_and_upload_contract(project, monkeypatch):
    monkeypatch.setitem(
        app.dependency_overrides, get_current_user, lambda: None
    )
    workflow = MuseWorkflow()
    monkeypatch.setattr(muse_routes, 'workflow', workflow)
    prefix = f'/api/projects/{project}/stage7/muse'
    root = storage.project_dir(project)
    storyboard = root / 'stage4' / 'muse' / '01.png'
    storyboard.parent.mkdir(parents=True)
    Image.new('RGB', (16, 16), 'blue').save(storyboard)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url='http://testserver'
    ) as api:
        choices = await api.get(prefix + '/references')
        assert choices.status_code == 200
        board = next(row for row in choices.json() if row['value'] == 'stage4/muse/01.png')
        assert (await api.get(board['url'])).content == storyboard.read_bytes()
        edit_url = prefix + '/segments/1/images'
        selected = {
            'storyboardFiles': ['stage4/muse/01.png'],
            'characterImageIds': [],
            'productImageIds': [],
            'customImageFiles': [],
        }
        assert (await api.put(edit_url, json=selected)).status_code == 200
        response = await api.post(
            edit_url + '/upload',
            files={'image': ('test.png', storyboard.read_bytes(), 'image/png')},
        )
        assert response.status_code == 200, response.text
        segment = response.json()['segments']['1']
        assert segment['storyboardFiles'] == selected['storyboardFiles']
        (uploaded,) = segment['customImageFiles']
        assert (root / uploaded).read_bytes() == storyboard.read_bytes()
        assert (await api.get(prefix)).json()['segments']['1'][
            'customImageFiles'
        ] == [uploaded]
        selected['storyboardFiles'] = ['../acme.png']
        assert (await api.put(edit_url, json=selected)).status_code == 400


def test_url_reference_store_uploads_jpeg_and_presigns_for_two_hours(
    project, monkeypatch
):
    monkeypatch.setenv('WORKBENCH_MUSE_IMAGE_TRANSPORT', 'url')
    for key, value in {
        'ENDPOINT': 'https://objects.example.com',
        'REGION': 'us-east-1',
        'BUCKET': 'acme',
        'ACCESS_KEY_ID': 'mock-access',
        'SECRET_ACCESS_KEY': 'mock-secret',
    }.items():
        monkeypatch.setenv('WORKBENCH_MUSE_S3_' + key, value)
    uploaded = []

    def put(url, **kwargs):
        assert kwargs['content'].startswith(bytes.fromhex('ffd8ff'))
        assert kwargs['headers']['Authorization'].startswith(
            'AWS4-HMAC-SHA256 '
        )
        assert url.path.startswith('/acme/workbench-stage7/muse/')
        uploaded.append(url)
        return httpx.Response(200, request=httpx.Request('PUT', url))

    monkeypatch.setattr('app.muse.reference_store.httpx.put', put)
    upload = configured_uploader(project)
    source = storage.project_dir(project) / 'stage7' / 'refs' / 'ref-1.png'
    url = httpx.URL(upload(source))
    assert url.path == uploaded[0].path
    assert url.params['X-Amz-Expires'] == '7200'
    assert len(url.params['X-Amz-Signature']) == 64


async def test_group_video_converts_webm_to_mp4(project, tiny_videos, tmp_path):
    original = tmp_path / 'original.mp4'
    original.write_bytes(tiny_videos[0])
    webm = tmp_path / 'input.webm'
    await asyncio.to_thread(
        subprocess.run,
        [
            resolve_ffmpeg_bin(),
            '-nostdin',
            '-loglevel',
            'error',
            '-i',
            str(original),
            '-c:v',
            'libvpx-vp9',
            str(webm),
        ],
        check=True,
        capture_output=True,
        timeout=25,
    )

    def handler(request):
        assert request.url.path == f'{CREATE_GROUP}/{GID}/segments/1/content'
        return httpx.Response(
            200,
            content=webm.read_bytes(),
            headers={'Content-Type': 'video/webm'},
        )

    target = (
        storage.project_dir(project)
        / 'stage7'
        / 'muse-groups'
        / GID
        / 'seg1.mp4'
    )
    async with gateway(handler) as http:
        await group_client(http).download_segment(GID, 1, target)
    assert target.read_bytes()[4:8] == b'ftyp'
    assert probe_media_sync(target).vcodec == 'h264'


async def test_interrupted_group_is_recoverable_from_persisted_id(project):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == 'POST':
            return group_response('queued', code=202)
        if request.url.path == GROUPS + GID:
            if len(calls) == 2:
                raise asyncio.CancelledError
            return group_response()
        return httpx.Response(200, content=MP4)

    async with gateway(handler) as http:
        with pytest.raises(asyncio.CancelledError):
            await MuseWorkflow(group_client(http)).generate_all(project)
        restarted = MuseWorkflow(group_client(http))
        state = await restarted.get_state(project)
        assert state.status == 'error'
        assert state.group.id == GID
        assert all(
            segment.status != 'running' for segment in state.segments.values()
        )
        recovered = await restarted.generate_all(project)
    assert recovered.status == 'done'
    assert calls.count(('POST', CREATE_GROUP)) == 1
