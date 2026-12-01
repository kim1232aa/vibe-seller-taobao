"""Unit tests for per-slot local image upload in the 3:4 workbench (M39)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import io
import json
from pathlib import Path

from httpx import AsyncClient
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import create_token
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.main import app
from app.main_3_4 import repository as repo, upload_intake
from app.main_3_4.state import WorkbenchItemStatus
from app.models.app_settings import AppSettings
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.models.user import User
from app.routers import main_3_4_upload as r_upload

pytestmark = pytest.mark.unit
IMG_BASE = 'https://img.example.test'


def _read_saved_bytes(path: Path) -> bytes:
    assert path.is_file()
    return path.read_bytes()


def _make_rich_image_bytes(
    width: int,
    height: int,
    *,
    fmt: str = 'JPEG',
    top_rgb: tuple[int, int, int] = (32, 96, 180),
    bottom_rgb: tuple[int, int, int] = (232, 168, 72),
) -> bytes:
    """Create a non-blank two-tone image with clear contrast."""
    img = Image.new('RGB', (width, height), top_rgb)
    band = Image.new('RGB', (width, height - height // 2), bottom_rgb)
    img.paste(band, (0, height // 2))
    buf = io.BytesIO()
    if fmt.upper() == 'JPEG':
        img.save(buf, format='JPEG', quality=92)
    else:
        img.save(buf, format='PNG')
    return buf.getvalue()


def _make_solid_image_bytes(
    width: int,
    height: int,
    *,
    rgba: tuple[int, int, int, int],
    fmt: str = 'PNG',
) -> bytes:
    mode = 'RGBA' if fmt.upper() == 'PNG' else 'RGB'
    color = rgba if mode == 'RGBA' else rgba[:3]
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format=fmt.upper())
    return buf.getvalue()


class _FakeDualImageReviewer:
    def __init__(self, result: dict | str | None = None) -> None:
        self.supports_image_input = True
        self.model = 'fake-dual-vision'
        self._result = result or {
            'verdict': 'pass',
            'reasons': [],
            'checks': {
                'subject_intact': True,
                'same_product': True,
                'text_matches_original': True,
            },
        }
        self.calls: list[object] = []

    async def inspect(self, review_input):
        self.calls.append(review_input)
        return self._result


@contextmanager
def _reviewer_override(reviewer):
    app.dependency_overrides[r_upload.get_vision_reviewer] = lambda: reviewer
    try:
        yield
    finally:
        app.dependency_overrides.pop(r_upload.get_vision_reviewer, None)


@pytest.fixture
def ws_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', tmp_path)
    for sub in ('main_3_4', 'tasks', 'stores', 'data'):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    return tmp_path


async def _seed_store(
    db: AsyncSession,
    *,
    name: str = 'acme-shop',
    platforms: list[str] | None = None,
) -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(platforms or ['taobao']),
        countries=json.dumps(['CN']),
        platform_countries=json.dumps({}),
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


async def _seed_item(
    db: AsyncSession,
    store_id: str,
    *,
    item_id: str = 'widget-006',
    title: str = 'Widget 006 Sample',
    status: str = WorkbenchItemStatus.MISSING_3_4.value,
    sources: list[str] | None = None,
) -> Main34Item:
    src_list = (
        sources
        if sources is not None
        else [
            f'{IMG_BASE}/src_1.jpg',
            f'{IMG_BASE}/src_2.jpg',
            f'{IMG_BASE}/src_3.jpg',
        ]
    )
    item = Main34Item(
        store_id=store_id,
        item_id=item_id,
        title=title,
        source_images=json.dumps(src_list),
        current_3_4_images='[]',
        status=status,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


async def _ensure_ai_bot_headers(db: AsyncSession) -> dict[str, str]:
    bot = await db.get(User, AI_BOT_USER_ID)
    if bot is None:
        bot = User(
            id=AI_BOT_USER_ID,
            username='ai_bot',
            password_hash='',
            role=AI_BOT_ROLE,
            is_active=True,
        )
        db.add(bot)
        await db.commit()
    token = create_token(AI_BOT_USER_ID, AI_BOT_ROLE)
    return {'Authorization': f'Bearer {token}'}


class TestSlotUploadSuccessAndStorage:
    async def test_upload_valid_jpeg_saves_atomically_and_moves_to_human_review(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session, name='Acme Store')
        item = await _seed_item(
            async_db_session, store.id, item_id='widget-006'
        )
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        reviewer = _FakeDualImageReviewer()
        with _reviewer_override(reviewer):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/2/upload',
                files={'file': ('photo.jpg', raw, 'image/jpeg')},
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body['slot_index'] == 2
        assert body['generation_method'] == 'upload'
        assert body['model'] == ''
        assert '用户上传' in (body['generation_note'] or '')
        assert body['risk'] == 'none'
        assert body['width'] == 900
        assert body['height'] == 1200
        assert body['size_bytes'] == len(raw)
        assert body['ai_review'] is None
        assert body['human_review'] is None
        assert reviewer.calls == []  # default auto_review=False

        saved = Path(body['image_path'])
        assert saved.parent == ws_dir / 'main_3_4' / 'acme-store'
        assert saved.name == '1_widget-006_2.jpg'
        # Exact bytes preserved (no silent re-encode/compression/crop).
        assert _read_saved_bytes(saved) == raw

        # Download endpoint accepts the saved path (inside whitelist).
        dl = await authenticated_client.get(
            f'{body["download_url"]}?attachment=false'
        )
        assert dl.status_code == 200
        assert dl.content == raw
        assert dl.headers['content-type'].startswith('image/jpeg')

        # Item state is pending_human_review (never auto-approved or done).
        list_resp = await authenticated_client.get(
            f'/api/stores/{store.id}/main-3-4/items'
        )
        assert list_resp.status_code == 200
        listed = list_resp.json()['items'][0]
        assert (
            listed['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        slot2 = next(s for s in listed['slot_states'] if s['slot_index'] == 2)
        assert slot2['state'] == 'candidate'
        assert slot2['candidate']['candidate_id'] == body['candidate_id']
        assert slot2['candidate']['width'] == 900
        assert slot2['candidate']['height'] == 1200

        # Only slot 2 was requested; the other empty slots have no candidates.
        hr_partial = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/human-review',
            json={
                'decision': 'approve',
                'candidate_id': body['candidate_id'],
            },
        )
        assert hr_partial.status_code == 200
        partial_body = hr_partial.json()
        assert partial_body['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
        plan = await authenticated_client.get(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/writeback-plan'
        )
        assert plan.json()['ready']
        assert [(s['slot_index'], s['candidate_id']) for s in plan.json()['slots']] == [
            (2, body['candidate_id'])
        ]

        # Uploading and approving remaining slots #1 & #3 reaches pending_writeback.
        r_s1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('s1.jpg', raw, 'image/jpeg')},
        )
        r_s3 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/3/upload',
            files={'file': ('s3.jpg', raw, 'image/jpeg')},
        )
        assert r_s1.status_code == 200 and r_s3.status_code == 200
        hr_all = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/human-review',
            json={
                'decision': 'approve',
                'candidate_ids': [
                    r_s1.json()['candidate_id'],
                    r_s3.json()['candidate_id'],
                ],
            },
        )
        assert hr_all.status_code == 200
        assert (
            hr_all.json()['status']
            == WorkbenchItemStatus.PENDING_WRITEBACK.value
        )

    async def test_upload_valid_png_preserves_png_bytes_without_reencoding(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session, name='Acme Store')
        item = await _seed_item(
            async_db_session, store.id, item_id='widget-007'
        )
        raw = _make_rich_image_bytes(750, 1000, fmt='PNG')

        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('front.png', raw, 'image/png')},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        saved = Path(body['image_path'])
        assert saved.name == '1_widget-007_1.png'
        assert _read_saved_bytes(saved) == raw
        assert body['width'] == 750
        assert body['height'] == 1000

    async def test_duplicate_filename_uses_timestamp_suffix_without_overwrite(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session, name='Acme Store')
        item = await _seed_item(
            async_db_session, store.id, item_id='widget-008'
        )
        raw_first = _make_rich_image_bytes(
            900, 1200, fmt='JPEG', top_rgb=(20, 40, 200)
        )
        raw_second = _make_rich_image_bytes(
            900, 1200, fmt='JPEG', top_rgb=(200, 40, 20)
        )

        r1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/3/upload',
            files={'file': ('a.jpg', raw_first, 'image/jpeg')},
        )
        r2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/3/upload',
            files={'file': ('b.jpg', raw_second, 'image/jpeg')},
        )
        assert r1.status_code == 200
        assert r2.status_code == 200
        p1 = Path(r1.json()['image_path'])
        p2 = Path(r2.json()['image_path'])
        assert p1 != p2
        assert p1.name == '1_widget-008_3.jpg'
        assert p2.name.startswith('1_widget-008_3_')
        assert p2.suffix == '.jpg'
        # Both files coexist intact without overwriting.
        assert _read_saved_bytes(p1) == raw_first
        assert _read_saved_bytes(p2) == raw_second
        # M34 slot regex still parses slot_index=3 from timestamped name.
        assert upload_intake.parse_slot_index_from_path(p2, 'widget-008') == 3


class TestSixDeterministicRejections:
    async def test_rejects_wrong_aspect_ratio_square_and_landscape(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)

        square = _make_rich_image_bytes(1000, 1000, fmt='JPEG')
        resp_sq = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('sq.jpg', square, 'image/jpeg')},
        )
        assert resp_sq.status_code == 400
        detail_sq = resp_sq.json()['detail']
        assert 'wrong_aspect_ratio' in detail_sq
        assert '1000×1000' in detail_sq

        landscape = _make_rich_image_bytes(1200, 900, fmt='JPEG')
        resp_ls = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('wide.jpg', landscape, 'image/jpeg')},
        )
        assert resp_ls.status_code == 400
        detail_ls = resp_ls.json()['detail']
        assert 'wrong_aspect_ratio' in detail_ls
        assert '1200×900' in detail_ls

    async def test_rejects_undersized_3_4_image(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        small = _make_rich_image_bytes(600, 800, fmt='JPEG')

        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('small.jpg', small, 'image/jpeg')},
        )
        assert resp.status_code == 400
        detail = resp.json()['detail']
        assert 'undersized_image' in detail
        assert '600×800' in detail
        assert '750×1000' in detail

    async def test_rejects_oversized_file_over_20mb(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        # Verify production cap constant equals Qianniu's 20MB rule.
        assert upload_intake.MAX_UPLOAD_BYTES == 20 * 1024 * 1024
        # Test streaming cap enforcement with a real >cap payload without
        # allocating 21MB every unit test run, plus direct unit test at 20MB+1.
        monkeypatch.setattr(r_upload, 'MAX_UPLOAD_BYTES', 64 * 1024)
        oversized = _make_rich_image_bytes(900, 1200, fmt='PNG') + (
            b'\x00' * (70 * 1024)
        )
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('huge.png', oversized, 'image/png')},
        )
        assert resp.status_code == 400
        assert 'file_too_large' in resp.json()['detail']

        # Also verify exact 20MB + 1B boundary in deterministic validator.
        with pytest.raises(upload_intake.UploadValidationError) as exc_info:
            upload_intake.validate_uploaded_image_bytes(
                b'\x89PNG\r\n\x1a\n' + (b'\x00' * (20 * 1024 * 1024)),
                filename='over20mb.png',
            )
        assert 'file_too_large' in exc_info.value.reasons

    async def test_rejects_corrupt_undecodable_bytes(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        corrupt_png = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRbroken_payload'

        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('broken.png', corrupt_png, 'image/png')},
        )
        assert resp.status_code == 400
        assert 'undecodable_image' in resp.json()['detail']

    async def test_rejects_blank_transparent_and_pure_white_image(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        transparent = _make_solid_image_bytes(
            750, 1000, rgba=(0, 0, 0, 0), fmt='PNG'
        )
        resp_t = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('blank.png', transparent, 'image/png')},
        )
        assert resp_t.status_code == 400
        assert 'blank_image' in resp_t.json()['detail']

        pure_white = _make_solid_image_bytes(
            750, 1000, rgba=(255, 255, 255, 255), fmt='PNG'
        )
        resp_w = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('white.png', pure_white, 'image/png')},
        )
        assert resp_w.status_code == 400
        assert 'blank_or_solid_image' in resp_w.json()['detail']

    async def test_rejects_solid_color_image(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        solid_blue = _make_solid_image_bytes(
            900, 1200, rgba=(30, 120, 210, 255), fmt='JPEG'
        )
        resp = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('solid.jpg', solid_blue, 'image/jpeg')},
        )
        assert resp.status_code == 400
        detail = resp.json()['detail']
        assert 'solid_color_image' in detail
        assert '900×1200' in detail

        # Verify no candidate row was persisted on rejection.
        rows = list(
            (
                await async_db_session.execute(
                    select(Main34Candidate).where(
                        Main34Candidate.workbench_item_id == item.id
                    )
                )
            ).scalars()
        )
        assert rows == []


class TestSecurityAndGuards:
    async def test_rejects_path_traversal_in_filename_and_item_id(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        for evil_name in (
            '../../etc/passwd.jpg',
            '..\\evil.jpg',
            'nested/file.jpg',
            '.hidden.jpg',
        ):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
                files={'file': (evil_name, raw, 'image/jpeg')},
            )
            assert resp.status_code == 400, f'Expected 400 for {evil_name}'
            assert 'path_traversal' in resp.json()['detail']

        # Traversal inside stored item_id is also rejected.
        evil_item = await _seed_item(
            async_db_session, store.id, item_id='../escape'
        )
        resp_item = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{evil_item.id}/slots/1/upload',
            files={'file': ('ok.jpg', raw, 'image/jpeg')},
        )
        assert resp_item.status_code == 400
        assert 'path_traversal' in resp_item.json()['detail']

    async def test_rejects_non_taobao_store_with_400(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        amazon = await _seed_store(
            async_db_session, name='Amazon US', platforms=['amazon']
        )
        item = await _seed_item(async_db_session, amazon.id)
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        resp = await authenticated_client.post(
            f'/api/stores/{amazon.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('ok.jpg', raw, 'image/jpeg')},
        )
        assert resp.status_code == 400

    async def test_rejects_ai_bot_with_403_and_unauthenticated_with_401(
        self,
        async_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')
        bot_headers = await _ensure_ai_bot_headers(async_db_session)

        resp_bot = await async_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('ok.jpg', raw, 'image/jpeg')},
            headers=bot_headers,
        )
        assert resp_bot.status_code == 403

        # Unauthenticated caller gets 401 when auth is required.
        async_db_session.add(AppSettings(key='auth_required', value='true'))
        await async_db_session.commit()
        resp_anon = await async_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
            files={'file': ('ok.jpg', raw, 'image/jpeg')},
        )
        assert resp_anon.status_code == 401

    async def test_rejects_out_of_range_slot_index(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        for bad_slot in (0, 6):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/{bad_slot}/upload',
                files={'file': ('ok.jpg', raw, 'image/jpeg')},
            )
            assert resp.status_code == 400


class TestOptionalAutoReviewAndWithdraw:
    async def test_auto_review_true_runs_dual_image_review_for_target_slot(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(
            async_db_session,
            store.id,
            item_id='widget-rev',
            sources=[
                f'{IMG_BASE}/orig_slot_1.jpg',
                f'{IMG_BASE}/orig_slot_2.jpg',
            ],
        )
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')
        reviewer = _FakeDualImageReviewer()

        with _reviewer_override(reviewer):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/2/upload?auto_review=true',
                files={'file': ('slot2.jpg', raw, 'image/jpeg')},
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(reviewer.calls) == 1
        review_in = reviewer.calls[0]
        # Dual-image comparison receives slot #2's original 1:1 + new 3:4 file.
        assert review_in.reference_images == (f'{IMG_BASE}/orig_slot_2.jpg',)
        assert Path(review_in.candidate_image_path) == Path(body['image_path'])
        assert body['ai_review']['verdict'] == 'pass'

        # Item still awaits human confirmation (never auto-confirmed).
        await async_db_session.refresh(item)
        assert item.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value

    async def test_auto_review_reject_moves_item_to_ai_rejected(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(
            async_db_session, store.id, item_id='widget-rej'
        )
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')
        reviewer = _FakeDualImageReviewer(
            result={
                'verdict': 'reject',
                'reasons': ['product mismatch'],
                'checks': {'same_product': False},
            }
        )

        with _reviewer_override(reviewer):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload',
                files={'file': ('slot1.jpg', raw, 'image/jpeg')},
                data={'auto_review': 'true'},
            )

        assert resp.status_code == 200
        assert resp.json()['ai_review']['verdict'] == 'reject'
        await async_db_session.refresh(item)
        assert item.status == WorkbenchItemStatus.AI_REJECTED.value
        assert 'product mismatch' in (item.last_error or '')

    async def test_clear_item_candidates_empties_all_slots_and_is_idempotent(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(
            async_db_session, store.id, item_id='widget-clear'
        )
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')
        for slot in (1, 2):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/{slot}/upload',
                files={'file': (f's{slot}.jpg', raw, 'image/jpeg')},
            )
            assert resp.status_code == 200

        clear = await authenticated_client.delete(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/candidates'
        )
        assert clear.status_code == 200, clear.text
        body = clear.json()
        assert body['status'] == WorkbenchItemStatus.MISSING_3_4.value
        assert all(
            s['candidate'] is None and s['state'] in ('empty', 'no_source')
            for s in body['slot_states']
        )
        assert await repo.list_candidates(async_db_session, item.id) == []

        again = await authenticated_client.delete(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/candidates'
        )
        assert again.status_code == 200

        bot_headers = await _ensure_ai_bot_headers(async_db_session)
        authenticated_client.cookies.clear()
        bot = await authenticated_client.delete(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/candidates',
            headers=bot_headers,
        )
        assert bot.status_code == 403

    async def test_withdraw_slot_candidate_restores_empty_slot_state(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(
            async_db_session, store.id, item_id='widget-del'
        )
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        up = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/2/upload',
            files={'file': ('slot2.jpg', raw, 'image/jpeg')},
        )
        assert up.status_code == 200

        del_resp = await authenticated_client.delete(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/2/candidate'
        )
        assert del_resp.status_code == 200, del_resp.text
        updated = del_resp.json()
        assert updated['status'] == WorkbenchItemStatus.MISSING_3_4.value
        slot2 = next(s for s in updated['slot_states'] if s['slot_index'] == 2)
        assert slot2['state'] == 'empty'
        assert slot2['candidate'] is None

        bot_headers = await _ensure_ai_bot_headers(async_db_session)
        authenticated_client.cookies.clear()
        bot_del = await authenticated_client.delete(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/2/candidate',
            headers=bot_headers,
        )
        assert bot_del.status_code == 403

    async def test_square_upload_preserves_aspect_and_uses_original_references(
        self,
        authenticated_client,
        async_db_session,
        ws_dir,
    ):
        store = await _seed_store(async_db_session)
        sources = [f'{IMG_BASE}/src_{n}.jpg' for n in range(1, 5)]
        item = await _seed_item(
            async_db_session,
            store.id,
            item_id='widget-square-upload',
            sources=sources,
        )
        raw = _make_rich_image_bytes(1440, 1440)
        reviewer = _FakeDualImageReviewer()

        with _reviewer_override(reviewer):
            response = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/5/upload',
                params={
                    'target_aspect': '1:1',
                    'auto_review': 'true',
                    'reference_slots': '1,2,3,4',
                },
                files={'file': ('square.jpg', raw, 'image/jpeg')},
            )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body['target_aspect'] == '1:1'
        assert body['reference_images'] == sources
        assert '_1x1' in Path(body['image_path']).name
        assert (body['width'], body['height']) == (1440, 1440)
        assert reviewer.calls[0].target_aspect == '1:1'
        assert reviewer.calls[0].reference_images == tuple(sources)

    async def test_invalid_references_do_not_leave_an_orphaned_upload(
        self, authenticated_client, async_db_session, ws_dir
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(async_db_session, store.id)
        raw = _make_rich_image_bytes(900, 1200)

        response = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/2/upload',
            params={'reference_slots': '1,4'},
            files={'file': ('ok.jpg', raw, 'image/jpeg')},
        )

        assert response.status_code == 400
        assert 'invalid_reference_slots' in response.json()['detail']
        assert not list(ws_dir.glob('main_3_4/**/*.jpg'))

    async def test_upload_rechecks_state_after_review_and_refuses_rewind(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(
            async_db_session,
            store.id,
            item_id='widget-race',
            status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        )
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        class _WritebackFinishesMidReview(_FakeDualImageReviewer):
            async def inspect(self, review_input):
                # A background writeback moves the item while this upload's
                # AI review is still running.
                row = await async_db_session.get(Main34Item, item.id)
                row.status = WorkbenchItemStatus.WRITING.value
                await async_db_session.commit()
                return await super().inspect(review_input)

        with _reviewer_override(_WritebackFinishesMidReview()):
            resp = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/1/upload?auto_review=true',
                files={'file': ('race.jpg', raw, 'image/jpeg')},
            )

        assert resp.status_code == 409
        await async_db_session.refresh(item)
        assert item.status == WorkbenchItemStatus.WRITING.value
        leftover = await asyncio.to_thread(
            lambda: list(ws_dir.glob('main_3_4/**/*.jpg'))
        )
        assert leftover == []

    @pytest.mark.parametrize('aspect', ['1:1', '3:4'])
    async def test_withdraw_leaves_candidate_in_other_aspect(
        self, authenticated_client, async_db_session, ws_dir, aspect
    ):
        store = await _seed_store(async_db_session)
        item = await _seed_item(
            async_db_session,
            store.id,
            item_id='widget-both',
            status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        )
        for ratio in ('1:1', '3:4'):
            async_db_session.add(
                Main34Candidate(
                    store_id=store.id,
                    workbench_item_id=item.id,
                    item_id=item.item_id,
                    slot_index=5,
                    target_aspect=ratio,
                    image_path=f'candidate-{ratio.replace(":", "x")}.jpg',
                    human_review=None
                    if aspect == ratio
                    else '{"decision":"approve"}',
                )
            )
        await async_db_session.commit()

        response = await authenticated_client.delete(
            f'/api/stores/{store.id}/main-3-4/items/{item.item_id}/slots/5/candidate',
            params={'target_aspect': aspect},
        )

        assert response.status_code == 200, response.text
        rows = await repo.list_candidates(async_db_session, item.id)
        assert [
            (row.target_aspect, json.loads(row.human_review)) for row in rows
        ] == [
            ('3:4' if aspect == '1:1' else '1:1', {'decision': 'approve'}),
        ]

    async def test_upload_and_withdraw_enforce_state_machine_guards(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir: Path,
    ):
        store = await _seed_store(async_db_session)
        raw = _make_rich_image_bytes(900, 1200, fmt='JPEG')

        # Active in-flight statuses must return 409 via state.transition().
        for locked in (
            WorkbenchItemStatus.GENERATING.value,
            WorkbenchItemStatus.WRITING.value,
            WorkbenchItemStatus.PENDING_PUBLISH.value,
            WorkbenchItemStatus.READBACK_CHECKING.value,
        ):
            locked_item = await _seed_item(
                async_db_session,
                store.id,
                item_id=f'locked-{locked}',
                status=locked,
            )
            r_locked = await authenticated_client.post(
                f'/api/stores/{store.id}/main-3-4/items/{locked_item.item_id}/slots/1/upload',
                files={'file': ('ok.jpg', raw, 'image/jpeg')},
            )
            assert r_locked.status_code == 409

        # Replacing an ai_rejected item with a fresh user upload advances
        # through state.apply_user_upload to pending_human_review.
        rej_item = await _seed_item(
            async_db_session,
            store.id,
            item_id='widget-ai-rej',
            status=WorkbenchItemStatus.AI_REJECTED.value,
        )
        r_replace = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{rej_item.item_id}/slots/1/upload',
            files={'file': ('fresh.jpg', raw, 'image/jpeg')},
        )
        assert r_replace.status_code == 200
        await async_db_session.refresh(rej_item)
        assert rej_item.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
