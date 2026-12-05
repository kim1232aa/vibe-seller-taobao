"""Offline unit tests for Material Center Qianniu writeback & readback."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.state import AIOutcome
from app.material_center import qianniu_sync, qianniu_writeback
from app.material_center.image_ops import cutout_white_bg_to_transparent_png
from app.material_center.qianniu_sync import (
    QianniuMaterialCenterPage,
    QianniuMaterialCenterRow,
)
from app.material_center.qianniu_writeback import MaterialWritebackError
from app.material_center.reviewer import MaterialReviewOutcome
import app.models  # noqa: F401
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers.material_center import router as material_center_router

pytestmark = pytest.mark.unit

STORE_ID = 'store-mc-wb'
ITEM_ID = '100000000001'


def _rgb_bytes(bg: tuple[int, int, int], *, size: int = 800) -> bytes:
    img = Image.new('RGB', (size, size), bg)
    draw = ImageDraw.Draw(img)
    m = size // 4
    draw.rectangle((m, m, size - m, size - m), fill=(190, 75, 110))
    buf = io.BytesIO()
    img.save(buf, format='JPEG')
    return buf.getvalue()


def _sample_meta() -> dict[str, dict[str, Any]]:
    return {
        'white_bg': {
            'material_key': 'itemWhiteImg',
            'biz_id': 3,
            'biz_type': 22,
            'domain_id': ITEM_ID,
            'domain_type': 1001,
            'template_id': 60880,
            'version_info': {'v': 1},
            'making_context': None,
            'upload_action': '/dpss/yinhe/upload/uploadImgNew.do?templateId=60880&fieldKey=itemWhiteImg',
        },
        'transparent': {
            'material_key': 'sc_item_img_800_800_transparent',
            'biz_id': 4,
            'biz_type': 22,
            'domain_id': ITEM_ID,
            'domain_type': 1001,
            'template_id': 60882,
            'version_info': {'v': 1},
            'making_context': None,
            'upload_action': '/dpss/yinhe/upload/uploadImgNew.do?templateId=60882',
        },
        'scene': {
            'material_key': 'sc_item_img_800_800_scene',
            'biz_id': 5,
            'biz_type': 22,
            'domain_id': ITEM_ID,
            'domain_type': 1001,
            'template_id': 60883,
            'version_info': {'v': 1},
            'making_context': None,
            'upload_action': '/dpss/yinhe/upload/uploadImgNew.do?templateId=60883',
        },
        'sell_point_1': {
            'material_key': 'sellPoint1',
            'biz_id': 1,
            'biz_type': 22,
            'domain_id': ITEM_ID,
            'domain_type': 1001,
            'template_id': 60878,
            'version_info': None,
            'making_context': None,
            'upload_action': None,
        },
        'short_title': {
            'material_key': 'sc_item_title_10',
            'biz_id': 12,
            'biz_type': 22,
            'domain_id': ITEM_ID,
            'domain_type': 1001,
            'template_id': 61426,
            'version_info': None,
            'making_context': None,
            'upload_action': None,
        },
    }


def _make_remote_row(
    *,
    white_url: str | None = None,
    trans_url: str | None = None,
    scene_url: str | None = 'https://img.alicdn.com/example/existing_scene.jpg',
    sell_point_1: str = '',
    short_title: str = '',
    white_status: str | None = None,
) -> QianniuMaterialCenterRow:
    return QianniuMaterialCenterRow(
        item_id=ITEM_ID,
        title='Sample Widget Stand',
        price='29.9',
        shelf_status='in_stock',
        cover_url='https://img.alicdn.com/example/ref1.jpg',
        qianniu_assets={
            'main_count': 5,
            'white_bg': {
                'url': white_url,
                'status': white_status or ('审核中' if white_url else '待补充'),
                'issue': None,
            },
            'transparent': {
                'url': trans_url,
                'status': '审核中' if trans_url else None,
                'issue': None,
            },
            'scene': {
                'url': scene_url,
                'status': '审核通过' if scene_url else None,
                'issue': None,
            },
            'video': {'count': 0, 'status': None},
            'activity': {'count': 0, 'status': None},
            'copy_fields': {
                'sell_point_1': sell_point_1,
                'sell_point_2': '',
                'short_title': short_title,
                'item_title_8': '',
                'recommend_reason': '',
            },
            'quality_issues': [],
        },
    )


@pytest.fixture
async def wb_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / 'mc_wb.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async with session_maker() as db:
        db.add(
            User(
                id='u-1',
                username='tester',
                email='tester@example.com',
                password_hash='x',
                role='admin',
            )
        )
        db.add(
            Store(
                id=STORE_ID,
                name='Sample Store',
                browser_backend='chrome',
                platforms='["taobao"]',
            )
        )
        await db.commit()

    mc_dir = tmp_path / 'mc_assets'
    mc_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        'app.material_center.service_helpers._CONFIG_MATERIAL_CENTER_DIR',
        mc_dir,
    )

    async def _override_db():
        db = session_maker()
        try:
            yield db
        finally:
            await db.close()

    def _override_user():
        return SimpleNamespace(id='u-1', username='tester', role='admin')

    app = FastAPI()
    app.include_router(material_center_router)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    with TestClient(app) as client:
        yield client
    await engine.dispose()


def _seed_synced_item(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fake_page(_store, _mgr, *, query='', page=1, page_size=10):
        return QianniuMaterialCenterPage(
            current_page=1,
            page_size=10,
            total=1,
            items=[_make_remote_row()],
        )

    async def _fake_refs(_store, _mgr, _item_id):
        return [{'slot': 1, 'url': 'https://img.alicdn.com/example/ref1.jpg'}]

    monkeypatch.setattr(
        'app.material_center.service.fetch_material_center_page', _fake_page
    )
    monkeypatch.setattr(
        'app.material_center.service.fetch_item_square_references', _fake_refs
    )
    resp = client.post(
        f'/api/stores/{STORE_ID}/material-center/sync',
        json={'query': ITEM_ID},
    )
    assert resp.status_code == 200


def test_extract_material_form_meta_reads_template_and_biz_fields() -> None:
    raw_row = {
        'domainInfo': {
            'domainId': ITEM_ID,
            'domainType': 1001,
            'info': {'itemId': ITEM_ID},
        },
        'material': [
            {
                'formVOList': [
                    {
                        'bizId': 3,
                        'bizType': 22,
                        'domainId': ITEM_ID,
                        'domainType': 1001,
                        'templateId': 60880,
                        'versionInfo': {'v': 9},
                        'form': {
                            'items': [
                                {
                                    'name': 'itemWhiteImg',
                                    'componentProps': {
                                        'action': '/dpss/yinhe/upload/uploadImgNew.do?templateId=60880',
                                    },
                                }
                            ]
                        },
                    },
                    {
                        'bizId': 1,
                        'bizType': 22,
                        'domainId': ITEM_ID,
                        'domainType': 1001,
                        'templateId': 60878,
                        'form': {
                            'items': [
                                {
                                    'name': 'sellPoint1',
                                    'componentProps': {},
                                }
                            ]
                        },
                    },
                ]
            }
        ],
    }
    meta = qianniu_sync.extract_material_form_meta(raw_row)
    assert meta['white_bg']['template_id'] == 60880
    assert meta['white_bg']['biz_id'] == 3
    assert meta['white_bg']['material_key'] == 'itemWhiteImg'
    assert meta['white_bg']['version_info'] == {'v': 9}
    assert 'uploadImgNew.do' in meta['white_bg']['upload_action']
    assert meta['sell_point_1']['template_id'] == 60878
    assert meta['sell_point_1']['material_key'] == 'sellPoint1'


def test_writeback_uploads_saves_and_verifies_readback_to_done(
    wb_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_synced_item(wb_client, monkeypatch)

    async def _pass_review(*_args, **_kwargs):
        return MaterialReviewOutcome(
            verdict=AIOutcome.PASS, reasons=[], checks={'same_product': True}
        )

    monkeypatch.setattr(
        'app.material_center.service.review_material_candidate', _pass_review
    )

    wb_resp = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/upload',
        data={'material_type': 'white_bg', 'target_aspect': '1:1'},
        files={'file': ('white.jpg', _rgb_bytes((255, 255, 255)), 'image/jpeg')},
    )
    assert wb_resp.status_code == 200
    wb_cid = wb_resp.json()['candidate']['candidate_id']

    tr_bytes, _w, _h = cutout_white_bg_to_transparent_png(
        _rgb_bytes((255, 255, 255))
    )
    tr_resp = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/upload',
        data={'material_type': 'transparent', 'target_aspect': '1:1'},
        files={'file': ('trans.png', tr_bytes, 'image/png')},
    )
    assert tr_resp.status_code == 200
    tr_cid = tr_resp.json()['candidate']['candidate_id']

    # Unapproved writeback must fail closed with 409.
    r_unapproved = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/writeback',
        json={'material_types': ['white_bg']},
    )
    assert r_unapproved.status_code == 409

    for cid in (wb_cid, tr_cid):
        hr = wb_client.post(
            f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/candidates/{cid}/human-review',
            json={'decision': 'approve', 'checklist': {'ok': True}},
        )
        assert hr.status_code == 200

    cp = wb_client.put(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/copy',
        json={
            'sell_point_1': '防滑加厚稳固支架',
            'short_title': '桌面折叠支架',
        },
    )
    assert cp.status_code == 200

    saved_calls: list[tuple[str, Any]] = []
    remote_state = {'white': None, 'trans': None, 'sp1': '', 'st': ''}

    class _FakeTransport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def fetch_item_and_meta(self, _item_id: str):
            return (
                _make_remote_row(
                    white_url=remote_state['white'],
                    trans_url=remote_state['trans'],
                    sell_point_1=remote_state['sp1'],
                    short_title=remote_state['st'],
                ),
                _sample_meta(),
            )

        async def upload_image(
            self, file_path: Path, *, upload_action: str | None = None
        ) -> str:
            if 'white' in file_path.name:
                return 'https://img.alicdn.com/imgextra/i1/white_uploaded.jpg'
            return 'https://img.alicdn.com/imgextra/i2/trans_uploaded.png'

        async def save_field(self, meta, value) -> None:
            key = meta['material_key']
            saved_calls.append((key, value))
            if key == 'itemWhiteImg':
                remote_state['white'] = value
            elif key == 'sc_item_img_800_800_transparent':
                remote_state['trans'] = value
            elif key == 'sellPoint1':
                remote_state['sp1'] = value
            elif key == 'sc_item_title_10':
                remote_state['st'] = value

    monkeypatch.setattr(
        qianniu_writeback,
        'BrowserYinheWritebackTransport',
        lambda _s, _m: _FakeTransport(),
    )
    monkeypatch.setattr('app.material_center.qianniu_writeback.asyncio.sleep', _noop_sleep)

    wb_res = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/writeback',
        json={'include_copy': True},
    )
    assert wb_res.status_code == 200
    data = wb_res.json()
    assert data['ok'] is True
    assert data['readback_verified'] is True
    assert set(data['written_images']) == {'white_bg', 'transparent'}
    assert set(data['written_copy_fields']) == {'sell_point_1', 'short_title'}
    assert set(data['platform_auditing']) == {'white_bg', 'transparent'}
    # Scene was already on Qianniu + white & transparent now verified -> done!
    assert data['item']['status'] == 'done'
    assert len(saved_calls) == 4


def test_writeback_detects_readback_mismatch_and_security_check(
    wb_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_synced_item(wb_client, monkeypatch)
    monkeypatch.setattr('app.material_center.qianniu_writeback.asyncio.sleep', _noop_sleep)

    wb_resp = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/upload',
        data={'material_type': 'white_bg', 'target_aspect': '1:1', 'auto_review': 'false'},
        files={'file': ('white.jpg', _rgb_bytes((255, 255, 255)), 'image/jpeg')},
    )
    cid = wb_resp.json()['candidate']['candidate_id']
    wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/candidates/{cid}/human-review',
        json={'decision': 'approve'},
    )

    class _MismatchTransport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def fetch_item_and_meta(self, _item_id: str):
            # Qianniu never reflects the saved URL
            return _make_remote_row(white_url=None), _sample_meta()

        async def upload_image(self, _path: Path, *, upload_action=None) -> str:
            return 'https://img.alicdn.com/imgextra/i1/new_white.jpg'

        async def save_field(self, _meta, _value) -> None:
            return None

    monkeypatch.setattr(
        qianniu_writeback,
        'BrowserYinheWritebackTransport',
        lambda _s, _m: _MismatchTransport(),
    )
    res_mismatch = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/writeback',
        json={'include_copy': False},
    )
    assert res_mismatch.status_code == 200
    body = res_mismatch.json()
    assert body['ok'] is False
    assert body['readback_verified'] is False
    assert body['item']['status'] == 'ready'
    assert '回读不一致' in body['message']

    class _ChallengeTransport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def fetch_item_and_meta(self, _item_id: str):
            raise MaterialWritebackError(
                'human_required',
                '千牛触发安全验证，请先点右上角「过验证」人工完成后重试。',
            )

    monkeypatch.setattr(
        qianniu_writeback,
        'BrowserYinheWritebackTransport',
        lambda _s, _m: _ChallengeTransport(),
    )
    res_chal = wb_client.post(
        f'/api/stores/{STORE_ID}/material-center/items/{ITEM_ID}/writeback',
        json={'include_copy': False},
    )
    assert res_chal.status_code == 409
    assert res_chal.json()['detail']['code'] == 'human_required'


def test_response_inspector_detects_punish_and_extracts_cdn_url() -> None:
    with pytest.raises(MaterialWritebackError) as exc_info:
        qianniu_writeback._inspect_raw_response(
            {
                'status': 200,
                'body': '<script>var u="https://sale.taobao.com/_____tmd_____/punish?x5secdata=abc";</script>',
            },
            action_label='上传素材图',
        )
    assert exc_info.value.code == 'human_required'

    url1 = qianniu_writeback._extract_uploaded_url_from_body(
        {'success': True, 'data': '//img.alicdn.com/imgextra/i1/test.jpg'}
    )
    assert url1 == 'https://img.alicdn.com/imgextra/i1/test.jpg'
    url2 = qianniu_writeback._extract_uploaded_url_from_body(
        {'success': True, 'imgUrl': 'https://img.alicdn.com/bao/uploaded/t.png'}
    )
    assert url2 == 'https://img.alicdn.com/bao/uploaded/t.png'


async def _noop_sleep(_sec: float) -> None:
    return None
