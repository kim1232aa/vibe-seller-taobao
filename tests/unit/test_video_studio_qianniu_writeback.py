"""Offline unit tests for Qianniu main-image video validation and writeback."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.wiring import get_browser_manager
from app.routers.video_studio import (
    get_video_writeback_transport_factory,
    router as video_studio_router,
)
from app.video_studio import VideoStudioError, qianniu_video_transport, storage
from app.video_studio.media import resolve_ffmpeg_bin
from app.video_studio.qianniu_video_spec import (
    QianniuVideoItemSnapshot,
    VideoBindReceipt,
    VideoReadbackResult,
    VideoSubmitReceipt,
    classify_item_video_observation,
    fetch_yinhe_item_videos_http,
)
from app.video_studio.qianniu_video_writeback import (
    mark_workbench_video_present,
)
from app.video_studio.schemas import (
    ConfirmOutputRequest,
    CreateProjectRequest,
    MediaMetadataOut,
    ProjectStatus,
    VideoState,
)
from app.video_studio.service import confirm_output_for_project

pytestmark = pytest.mark.unit


def _make_mp4(path: Path, *, width: int, height: int, duration: float) -> Path:
    ffmpeg_bin = resolve_ffmpeg_bin()
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            ffmpeg_bin,
            '-y',
            '-f',
            'lavfi',
            '-i',
            f'color=c=white:s={width}x{height}:d={duration:.2f}:r=15',
            '-c:v',
            'libx264',
            '-preset',
            'ultrafast',
            '-pix_fmt',
            'yuv420p',
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode('utf-8', 'replace')
    return path


class _Rows:
    def __init__(self, row: SimpleNamespace | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> SimpleNamespace | None:
        return self._row


class _FakeDb:
    def __init__(self, store: SimpleNamespace | None) -> None:
        self._store = store
        self.item: SimpleNamespace | None = None
        self.commits = 0

    async def get(self, _model, store_id: str):
        if self._store is not None and self._store.id == store_id:
            return self._store
        return None

    async def execute(self, _statement: object) -> _Rows:
        return _Rows(self.item)

    async def commit(self) -> None:
        self.commits += 1


class _FakeVideoTransport:
    def __init__(
        self,
        *,
        snapshot: QianniuVideoItemSnapshot | None = None,
        bind_receipt: VideoBindReceipt | None = None,
        submit_receipt: VideoSubmitReceipt | None = None,
        readback_result: VideoReadbackResult | None = None,
        raise_on_step: tuple[str, Exception] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self._snapshot = snapshot or QianniuVideoItemSnapshot(
            item_id='100000000001',
            title='测试商品',
            video_ids=(),
            filled_count=0,
            empty_slots=1,
            max_items=5,
        )
        self._bind = bind_receipt or VideoBindReceipt(
            staged_video_id='900000000001',
            before_video_ids=(),
            after_stage_video_ids=('900000000001',),
            matched_card_title='merged-video',
        )
        self._submit = submit_receipt or VideoSubmitReceipt(
            submitted=True,
            success_url='https://item.upload.taobao.com/sell/v2/success.htm',
            primary_id='100000000001',
        )
        self._readback = readback_result or VideoReadbackResult(
            matched=True,
            observed_video_ids=('900000000001',),
            new_video_ids=('900000000001',),
            audit_status='审核中',
            detail='重载编辑页已核验新绑定视频 ID 持久化生效',
        )
        self._raise_on_step = raise_on_step

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def _maybe_raise(self, step: str) -> None:
        if self._raise_on_step and self._raise_on_step[0] == step:
            raise self._raise_on_step[1]

    async def read_item_video_state(
        self, item_id: str
    ) -> QianniuVideoItemSnapshot:
        self.calls.append(f'read:{item_id}')
        self._maybe_raise('read')
        return self._snapshot

    async def upload_and_bind_video(
        self,
        item_id: str,
        video_path: Path,
        *,
        before: QianniuVideoItemSnapshot,
    ) -> VideoBindReceipt:
        self.calls.append(f'bind:{item_id}:{video_path.name}')
        self._maybe_raise('bind')
        return self._bind

    async def submit_item_edit(self, item_id: str) -> VideoSubmitReceipt:
        self.calls.append(f'submit:{item_id}')
        self._maybe_raise('submit')
        return self._submit

    async def readback_verify(
        self,
        item_id: str,
        *,
        before: QianniuVideoItemSnapshot,
        bind_receipt: VideoBindReceipt,
    ) -> VideoReadbackResult:
        self.calls.append(f'readback:{item_id}')
        self._maybe_raise('readback')
        return self._readback


def _build_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: _FakeVideoTransport,
) -> TestClient:
    vibe_home = tmp_path / 'vibe_home'
    vibe_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)

    fake_store = SimpleNamespace(
        id='store-1',
        name='acme-store',
        platforms='["taobao"]',
        platform_countries='{"taobao": ["CN"]}',
    )
    app = FastAPI()
    app.include_router(video_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_db] = lambda: _FakeDb(fake_store)
    app.dependency_overrides[get_browser_manager] = lambda: object()
    app.dependency_overrides[get_video_writeback_transport_factory] = lambda: (
        lambda _store, _mgr: transport
    )
    return TestClient(app)


def _seed_project_with_video(
    *,
    width: int = 480,
    height: int = 640,
    duration: float = 5.5,
    confirmed: bool = True,
    rel_path: str = 'stage7/merged-video.mp4',
) -> str:
    proj = storage.create_project_sync(
        CreateProjectRequest(
            title='测试商品主图视频',
            product_name='测试商品',
            store_id='store-1',
            item_id='100000000001',
        )
    )
    pdir = storage.project_dir(proj.id)
    _make_mp4(pdir / rel_path, width=width, height=height, duration=duration)
    storage.update_project_sync(
        proj.id,
        lambda p: p.model_copy(
            update={
                'status': ProjectStatus.VIDEO_READY,
                'video': VideoState(
                    rel_path=rel_path,
                    aspect_ratio='3:4',
                    resolution='480p',
                    meta=MediaMetadataOut(
                        duration=duration,
                        width=width,
                        height=height,
                        aspect='3:4',
                        vcodec='h264',
                        size_bytes=(pdir / rel_path).stat().st_size,
                    ),
                ),
            }
        ),
    )
    if confirmed:
        asyncio.run(
            confirm_output_for_project(
                proj.id,
                ConfirmOutputRequest(confirm_video=True, confirm_draft=False),
            )
        )
    return proj.id


def test_writeback_succeeds_and_persists_readback_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _FakeVideoTransport()
    with _build_client(tmp_path, monkeypatch, transport) as client:
        pid = _seed_project_with_video(duration=5.5, confirmed=True)

        pre = client.get(f'/api/video-studio/projects/{pid}/writeback')
        assert pre.status_code == 200
        pre_data = pre.json()
        assert pre_data['can_publish'] is True
        assert pre_data['validation']['ok'] is True
        assert pre_data['validation']['resolved_aspect'] == '3:4'

        res = client.post(
            f'/api/video-studio/projects/{pid}/writeback',
            json={'store_id': 'store-1', 'item_id': '100000000001'},
        )
        assert res.status_code == 200
        body = res.json()
        assert body['writeback']['status'] == 'succeeded'
        assert body['writeback']['readback_verified'] is True
        assert body['writeback']['video_id'] == '900000000001'
        assert body['writeback']['audit_status'] == '审核中'
        assert transport.calls == [
            'read:100000000001',
            'bind:100000000001:merged-video.mp4',
            'submit:100000000001',
            'readback:100000000001',
        ]

        # Muse group video path is also accepted cleanly when confirmed
        group_id = 'vgrp_' + 'a' * 32
        pdir = storage.project_dir(pid)
        _make_mp4(
            pdir / f'stage7/muse-groups/{group_id}/merged-video.mp4',
            width=480,
            height=480,
            duration=6.0,
        )
        muse_res = client.post(
            f'/api/video-studio/projects/{pid}/writeback',
            json={
                'store_id': 'store-1',
                'item_id': '100000000001',
                'muse_group_id': group_id,
            },
        )
        assert muse_res.status_code == 200
        assert (
            muse_res.json()['writeback']['video_rel_path']
            == f'stage7/muse-groups/{group_id}/merged-video.mp4'
        )


def test_writeback_rejects_unconfirmed_output_with_400(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _FakeVideoTransport()
    with _build_client(tmp_path, monkeypatch, transport) as client:
        pid = _seed_project_with_video(duration=5.5, confirmed=False)

        status_res = client.get(f'/api/video-studio/projects/{pid}/writeback')
        assert status_res.status_code == 200
        assert status_res.json()['can_publish'] is False
        assert status_res.json()['block_code'] == 'OUTPUT_CONFIRM_REQUIRED'

        res = client.post(
            f'/api/video-studio/projects/{pid}/writeback',
            json={'store_id': 'store-1', 'item_id': '100000000001'},
        )
        assert res.status_code == 400
        assert res.json()['detail']['code'] == 'OUTPUT_CONFIRM_REQUIRED'
        assert transport.calls == []


@pytest.mark.parametrize(
    ('width', 'height', 'duration', 'expected_hint'),
    [
        (480, 640, 2.0, '低于淘宝最低要求 5 秒'),
        (640, 360, 6.0, '1:1、3:4、9:16'),
    ],
)
def test_writeback_rejects_non_compliant_video_with_400(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    height: int,
    duration: float,
    expected_hint: str,
) -> None:
    transport = _FakeVideoTransport()
    with _build_client(tmp_path, monkeypatch, transport) as client:
        pid = _seed_project_with_video(
            width=width, height=height, duration=duration, confirmed=True
        )

        res = client.post(
            f'/api/video-studio/projects/{pid}/writeback',
            json={'store_id': 'store-1', 'item_id': '100000000001'},
        )
        assert res.status_code == 400
        detail = res.json()['detail']
        assert detail['code'] == 'VIDEO_SPEC_INVALID'
        assert expected_hint in detail['message']
        assert transport.calls == []


def test_writeback_returns_human_required_on_risk_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    punish_url = 'https://sale.taobao.com/_____tmd_____/punish?x5secdata=demo'
    err = VideoStudioError(
        'HUMAN_REQUIRED',
        '千牛触发安全验证（滑块/验证码），需要人工完成验证后重试。',
        status_code=409,
        detail={
            'human_required': True,
            'punish_url': punish_url,
            'store_id': 'store-1',
            'challenge_action_url': '/api/stores/store-1/captcha/solve?mode=manual',
        },
    )
    transport = _FakeVideoTransport(raise_on_step=('bind', err))
    with _build_client(tmp_path, monkeypatch, transport) as client:
        pid = _seed_project_with_video(duration=5.5, confirmed=True)
        res = client.post(
            f'/api/video-studio/projects/{pid}/writeback',
            json={'store_id': 'store-1', 'item_id': '100000000001'},
        )
        assert res.status_code == 409
        detail = res.json()['detail']
        assert detail['code'] == 'HUMAN_REQUIRED'
        assert detail['human_required'] is True
        assert detail['punish_url'] == punish_url

        status_res = client.get(f'/api/video-studio/projects/{pid}/writeback')
        assert status_res.status_code == 200
        wb = status_res.json()['writeback']
        assert wb['status'] == 'human_required'
        assert wb['human_required'] is True
        assert wb['error_code'] == 'HUMAN_REQUIRED'
        assert wb['punish_url'] == punish_url
        assert (
            status_res.json()['challenge_action_url']
            == '/api/stores/store-1/captcha/solve?mode=manual'
        )


def test_writeback_fails_explicitly_on_readback_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _FakeVideoTransport(
        readback_result=VideoReadbackResult(
            matched=False,
            observed_video_ids=(),
            new_video_ids=(),
            detail='已提交千牛但重载回读未检测到新绑定视频，请到千牛商品编辑页核对',
        )
    )
    with _build_client(tmp_path, monkeypatch, transport) as client:
        pid = _seed_project_with_video(duration=5.5, confirmed=True)
        res = client.post(
            f'/api/video-studio/projects/{pid}/writeback',
            json={'store_id': 'store-1', 'item_id': '100000000001'},
        )
        assert res.status_code == 502
        detail = res.json()['detail']
        assert detail['code'] == 'READBACK_MISMATCH'
        assert detail['readback_verified'] is False

        wb = client.get(f'/api/video-studio/projects/{pid}/writeback').json()[
            'writeback'
        ]
        assert wb['status'] == 'failed'
        assert wb['readback_verified'] is False
        assert wb['error_code'] == 'READBACK_MISMATCH'


@pytest.mark.asyncio
async def test_yinhe_http_readback_and_challenge_handling() -> None:
    sample_payload = {
        'success': True,
        'data': {
            'list': [
                {
                    'domainInfo': {'domainId': '100000000001'},
                    'material': [
                        {
                            'formVOList': [
                                {
                                    'form': {
                                        'items': [
                                            {
                                                'name': 'itemVideo',
                                                'componentProps': {
                                                    'materialStatusName': '审核通过'
                                                },
                                                'defaultValue': {
                                                    'count': 1,
                                                    'materialGroup': [
                                                        {
                                                            'list': [
                                                                {
                                                                    'bizId': '900000000001',
                                                                    'type': 'video',
                                                                }
                                                            ]
                                                        }
                                                    ],
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ],
                }
            ]
        },
    }

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == '/dpss/yinhe/list/query.do'
        return httpx.Response(200, json=sample_payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_ok_handler)
    ) as client:
        vids, status = await fetch_yinhe_item_videos_http(
            client, '100000000001', tb_token='tok'
        )
    assert vids == ['900000000001']
    assert status == '审核通过'

    def _punish_handler(_request: httpx.Request) -> httpx.Response:
        body = json.dumps({
            'url': 'https://sale.taobao.com/_____tmd_____/punish?x5secdata=abc'
        })
        return httpx.Response(200, text=body)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_punish_handler)
    ) as client:
        with pytest.raises(VideoStudioError) as exc_info:
            await fetch_yinhe_item_videos_http(client, '100000000001')
    assert exc_info.value.code == 'HUMAN_REQUIRED'
    assert exc_info.value.detail_extra['human_required'] is True


@pytest.mark.asyncio
async def test_surface_video_challenge_never_auto_solves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[str, str]] = []
    remembered: list[tuple[str, str]] = []
    tab = SimpleNamespace(url='about:blank')

    monkeypatch.setattr(
        qianniu_video_transport,
        'record_pending_challenge',
        lambda sid, url: recorded.append((sid, url)),
    )
    monkeypatch.setattr(
        qianniu_video_transport,
        'challenge_tab',
        AsyncMock(return_value=tab),
    )
    monkeypatch.setattr(
        qianniu_video_transport,
        'open_challenge',
        AsyncMock(
            return_value={
                'opened': True,
                'url': 'https://sale.taobao.com/_____tmd_____/punish?x5secdata=1',
                'x5sec_before': 'old',
            }
        ),
    )
    monkeypatch.setattr(
        qianniu_video_transport,
        'remember_challenge_opened',
        lambda sid, _tab, url, _before: remembered.append((sid, url)),
    )

    page = SimpleNamespace()
    punish = 'https://sale.taobao.com/_____tmd_____/punish?x5secdata=1'
    await qianniu_video_transport.surface_video_challenge(
        'store-1', punish, page
    )
    assert recorded == [('store-1', punish)]
    assert remembered == [('store-1', punish)]


def _yinhe_row(item_id: str, item_video: object | None) -> dict:
    material = []
    if item_video is not None:
        material.append({'formVOList': [{'form': {'items': [item_video]}}]})
    return {
        'domainInfo': {'domainId': item_id},
        'material': material,
    }


@pytest.mark.asyncio
async def test_verified_readback_marks_only_the_matching_item_present():
    item = SimpleNamespace(
        store_id='store-1',
        item_id='100000000001',
        video_status='missing',
        updated_at='',
    )
    db = _FakeDb(None)
    db.item = item
    await mark_workbench_video_present(db, 'store-1', '100000000001')
    assert item.video_status == 'present'
    assert db.commits == 1
    await mark_workbench_video_present(db, 'store-1', '100000000001')
    assert db.commits == 1
    db.item = None
    await mark_workbench_video_present(db, 'store-1', 'missing-item')
    assert db.commits == 1


def test_item_video_observation_does_not_treat_unread_as_missing():
    present = _yinhe_row(
        '100',
        {
            'name': 'itemVideo',
            'defaultValue': {'materialGroup': [{'list': [{'bizId': '9001'}]}]},
        },
    )
    empty = _yinhe_row(
        '200',
        {
            'name': 'itemVideo',
            'defaultValue': {'materialGroup': [{'list': []}]},
        },
    )
    unread = _yinhe_row('300', None)
    observed = {'data': {'list': [present, empty, unread]}}
    assert classify_item_video_observation(observed, '100') == (
        'present',
        ('9001',),
    )
    assert classify_item_video_observation(observed, '200') == ('missing', ())
    assert classify_item_video_observation(observed, '300') == ('unknown', ())
    assert classify_item_video_observation({'data': {}}, '100') == (
        'unknown',
        (),
    )
