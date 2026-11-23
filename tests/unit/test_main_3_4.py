"""Offline unit tests for the 3:4 main-image workbench domain layer."""

from __future__ import annotations

import json
import struct
import sys
import zlib

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import create_token
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.main import app
from app.main_3_4 import review, state, writeback
from app.models.main_3_4 import (
    Main34Candidate,
    Main34Item,
    Main34Writeback,
)
from app.models.store import Store
from app.models.user import User
from app.routers import main_3_4 as main_3_4_router
from app.taobao_publish.models import ImageAspect
from app.taobao_publish.submit_contract import GateResolution

pytestmark = pytest.mark.unit

S = state.WorkbenchItemStatus
GC = writeback.WritebackGateCode
RS = writeback.ReadbackStatus
MI = writeback.MeasuredSlotImage
AV = review.AIReviewVerdict
STE = state.StateTransitionError
Snap = state.ItemStateSnapshot
AO = state.AIOutcome
HD = state.HumanDecision
RO = state.ReadbackOutcome


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', crc)


def _make_png(w: int, h: int, *, blank=False, transparent=False) -> bytes:
    """Create a valid RGB or RGBA PNG purely with stdlib zlib/struct."""
    if transparent:
        ctype, top, bot = 6, b'\xff\xff\xff\x00', b'\x0a\x14\x1e\x00'
    else:
        ctype, top = 2, bytes((36, 92, 168))
        bot = top if blank else bytes((228, 174, 88))
    half = h // 2
    raw = ((b'\x00' + top * w) * half) + ((b'\x00' + bot * w) * (h - half))
    ihdr = struct.pack('>IIBBBBB', w, h, 8, ctype, 0, 0, 0)
    return (
        b'\x89PNG\r\n\x1a\n'
        + _png_chunk(b'IHDR', ihdr)
        + _png_chunk(b'IDAT', zlib.compress(raw, level=1))
        + _png_chunk(b'IEND', b'')
    )


def _make_jpeg(w: int, h: int) -> bytes:
    """Create a minimal structurally valid baseline grayscale JPEG."""

    def seg(marker: int, body: bytes) -> bytes:
        return bytes((0xFF, marker)) + struct.pack('>H', len(body) + 2) + body

    dqt = seg(0xDB, b'\x00' + (b'\x10' * 64))
    sof0 = seg(0xC0, struct.pack('>BHHB', 8, h, w, 1) + b'\x01\x11\x00')
    dht_dc = seg(0xC4, b'\x00' + bytes([1, 1] + [0] * 14) + bytes([0, 4]))
    dht_ac = seg(0xC4, b'\x10' + bytes([1] + [0] * 15) + b'\x00')
    sos = seg(0xDA, b'\x01\x01\x00\x00\x3f\x00')
    blocks = ((w + 7) // 8) * ((h + 7) // 8)
    tail = b'\x00' * ((max(0, blocks - 2) * 2 + 7) // 8)
    return (
        b'\xff\xd8'
        + dqt
        + sof0
        + dht_dc
        + dht_ac
        + sos
        + b'\xbd\x00'
        + tail
        + b'\xff\xd9'
    )


class _FakeReviewer:
    def __init__(self, *, supports_image_input=True, result=None, error=None):
        self.supports_image_input = supports_image_input
        self.model = 'stub-vision'
        self._result = result
        self._error = error
        self.calls = 0

    async def inspect(self, _review_input):
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._result


class _FakeTransport:
    def __init__(self, *, before=None, after=None, write_result=None) -> None:
        self.before = before or _item_snap()
        self.after = after or _item_snap(
            images=(
                writeback.MeasuredSlotImage(
                    url='https://img.example.test/widget-006-3x4.png',
                    width=750,
                    height=1000,
                ),
            )
        )
        self.write_result = write_result or writeback.WriteExecutionResult(
            uploaded_url='https://img.example.test/widget-006-3x4.png'
        )
        self.reads = 0
        self.writes = 0

    async def read_item_snapshot(self, _sid: str, _iid: str):
        self.reads += 1
        return self.before if self.reads == 1 else self.after

    async def write_main_3_4(self, _s: str, _i: str, _p: str, _sess):
        self.writes += 1
        return self.write_result


def _item_snap(
    *, images=(), store='acme-shop', item='widget-006'
) -> writeback.QianniuItemSnapshot:
    return writeback.QianniuItemSnapshot(
        store_name=store, item_id=item, title='Widget 006', images_3_4=images
    )


def _approved_req(
    *,
    status: state.WorkbenchItemStatus = (
        state.WorkbenchItemStatus.PENDING_WRITEBACK
    ),
    automatic: bool = False,
    auto_reupload_allowed: bool = True,
) -> writeback.WritebackRequest:
    return writeback.WritebackRequest(
        store_id='store-1',
        store_name='acme-shop',
        item_id='widget-006',
        candidate_id='cand-1',
        candidate_image_path='generated_images/widget-006-3x4.png',
        state=state.ItemStateSnapshot(
            status=status,
            ai_outcome=state.AIOutcome.PASS,
            human_decision=state.HumanDecision.APPROVE,
        ),
        automatic=automatic,
        auto_reupload_allowed=auto_reupload_allowed,
    )


def _verified_contract(
    transport: _FakeTransport, *, logged_in=True, store_name='acme-shop'
) -> writeback.WritebackContract:
    async def _session(sid: str):
        if not logged_in:
            return None
        return writeback.VerifiedSession(
            store_id=sid,
            store_name=store_name,
            is_logged_in=True,
            verified_route='qianniu_decoration_v1',
        )

    return writeback.WritebackContract(
        transport=transport,
        verified_route='qianniu_decoration_v1',
        session_provider=_session,
    )


async def _post(client: AsyncClient, store_id: str, path: str, body=None):
    return await client.post(
        f'/api/stores/{store_id}/main-3-4/{path}', json=body or {}
    )


async def _make_store(
    db: AsyncSession,
    *,
    name: str,
    platforms: list[str],
    platform_countries=None,
) -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(platforms),
        countries=json.dumps(['CN']),
        platform_countries=json.dumps(platform_countries or {}),
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


class TestStateMachineGuards:
    def test_ai_reject_can_never_transition_to_human_review(self):
        rejected = state.apply_ai_review(Snap(status=S.AI_REVIEWING), AO.REJECT)
        assert rejected.status == S.AI_REJECTED
        with pytest.raises(STE):
            state.transition(rejected, S.PENDING_HUMAN_REVIEW)
        with pytest.raises(STE):
            state.apply_human_review(rejected, HD.APPROVE)
        with pytest.raises(STE):
            state.transition(
                Snap(status=S.AI_REVIEWING, ai_outcome=AO.REJECT),
                S.PENDING_HUMAN_REVIEW,
            )

    def test_nothing_can_reach_writeback_before_human_approval(self):
        for status in (
            S.MISSING_3_4,
            S.GENERATING,
            S.AI_REVIEWING,
            S.AI_REJECTED,
            S.PENDING_HUMAN_REVIEW,
            S.HUMAN_REJECTED,
        ):
            snap = Snap(status=status, ai_outcome=AO.PASS)
            with pytest.raises(STE):
                state.begin_writeback(snap)
            with pytest.raises(STE):
                state.transition(snap, S.WRITING)

        pending = Snap(status=S.PENDING_HUMAN_REVIEW, ai_outcome=AO.PASS)
        with pytest.raises(STE):
            state.transition(pending, S.PENDING_WRITEBACK)
        approved = state.apply_human_review(pending, HD.APPROVE)
        assert approved.status == S.PENDING_WRITEBACK
        with pytest.raises(STE):
            state.transition(approved, S.DONE)

    def test_readback_mismatch_can_never_become_done(self):
        approved = Snap(
            status=S.PENDING_WRITEBACK,
            ai_outcome=AO.PASS,
            human_decision=HD.APPROVE,
        )
        checking = state.enter_readback(state.begin_writeback(approved))
        with pytest.raises(STE):
            state.transition(checking, S.DONE)

        failed = state.apply_readback(checking, RO.MISMATCH)
        assert failed.status == S.READBACK_FAILED
        for bad_target in (S.DONE, S.WRITING):
            with pytest.raises(STE):
                state.transition(failed, bad_target)
        with pytest.raises(STE):
            state.begin_writeback(failed)
        done = state.apply_readback(state.enter_readback(failed), RO.MATCHED)
        assert done.status == S.DONE

    def test_retry_count_capped_at_default_two_auto_retries(self):
        snap = state.submit_for_ai_review(
            state.start_generation(Snap(status=S.MISSING_3_4))
        )
        assert snap.max_auto_retries == state.DEFAULT_MAX_AUTO_RETRIES == 2

        rej1 = state.apply_ai_review(snap, AO.REJECT)
        dec1 = state.handle_ai_rejection_retry(rej1, automatic=True)
        assert (dec1.auto_retried, dec1.parked) == (True, False)
        assert dec1.snapshot.auto_retry_count == 1

        rej2 = state.apply_ai_review(
            state.submit_for_ai_review(dec1.snapshot), AO.REJECT
        )
        dec2 = state.handle_ai_rejection_retry(rej2, automatic=True)
        assert (dec2.auto_retried, dec2.parked) == (True, False)
        assert dec2.snapshot.auto_retry_count == 2

        rej3 = state.apply_ai_review(
            state.submit_for_ai_review(dec2.snapshot), AO.REJECT
        )
        dec3 = state.handle_ai_rejection_retry(rej3, automatic=True)
        assert (dec3.auto_retried, dec3.parked) == (False, True)
        assert dec3.snapshot.status == S.AI_REJECTED
        with pytest.raises(state.RetryLimitExceededError):
            state.start_generation(rej3, automatic=True)
        assert (
            state.handle_ai_rejection_retry(
                rej3, automatic=False
            ).snapshot.status
            == S.GENERATING
        )


class TestDeterministicAndVisionReview:
    def test_genuine_3_4_png_and_jpeg_accepted(self, tmp_path):
        p = tmp_path / 'valid_750x1000.png'
        p.write_bytes(_make_png(750, 1000))
        res = review.check_image_file(p)
        assert res.ok and res.aspect == ImageAspect.PORTRAIT
        assert (res.width, res.height) == (750, 1000)
        assert review.check_image_bytes(
            _make_png(1440, 1920), filename='hero.png'
        ).ok
        jpg = review.check_image_bytes(_make_jpeg(750, 1000), filename='h.jpg')
        assert jpg.ok and jpg.aspect == ImageAspect.PORTRAIT

    def test_square_undersized_and_blank_images_rejected(self, tmp_path):
        for name, w, h, kw, expected in (
            ('sq.png', 1000, 1000, {}, 'square_aspect_for_3_4_slot'),
            ('small.png', 600, 800, {}, 'undersized_image'),
            ('blank.png', 750, 1000, {'blank': True}, 'blank_or_solid_image'),
            (
                'trans.png',
                750,
                1000,
                {'transparent': True},
                'blank_or_solid_image',
            ),
        ):
            path = tmp_path / name
            path.write_bytes(_make_png(w, h, **kw))
            res = review.check_image_file(path)
            assert not res.ok and expected in res.reasons, name

    def test_corrupt_oversized_and_stdlib_fallback(self, monkeypatch):
        cb, valid = review.check_image_bytes, _make_png(750, 1000)
        assert 'empty_file' in cb(b'').reasons
        assert 'unsupported_format' in cb(b'txt').reasons
        corrupt_tail = valid[:-12] + b'broken-tail!'
        assert 'undecodable_image' in cb(corrupt_tail).reasons
        assert 'undecodable_image' in cb(valid[:-24]).reasons
        over = cb(valid, max_bytes=len(valid) - 1)
        assert not over.ok and 'file_too_large' in over.reasons
        assert review.CONSERVATIVE_MAX_BYTES == 3 * 1024 * 1024

        monkeypatch.setitem(sys.modules, 'PIL', None)
        monkeypatch.setitem(sys.modules, 'PIL.Image', None)
        assert cb(_make_png(750, 1000)).ok and cb(_make_jpeg(750, 1000)).ok
        bad_png = _make_png(750, 1000, blank=True)
        assert 'blank_or_solid_image' in cb(bad_png).reasons
        assert 'undecodable_image' in cb(corrupt_tail).reasons
        assert 'undecodable_image' in cb(_make_jpeg(750, 1000)[:-2]).reasons

    async def test_vision_review_needs_human_when_cannot_see_images(
        self, tmp_path
    ):
        img = tmp_path / 'widget.png'
        img.write_bytes(_make_png(750, 1000))
        blind = _FakeReviewer(
            supports_image_input=False, result={'verdict': 'pass'}
        )
        outcome = await review.run_vision_review(
            review.VisionReviewInput(
                item_id='widget-006',
                title='Widget 006',
                candidate_image_path=str(img),
            ),
            reviewer=blind,
        )
        assert outcome.verdict is AV.NEEDS_HUMAN
        assert 'model_cannot_take_image_input' in outcome.reasons
        assert blind.calls == 0

        no_rev = await review.run_ai_review(
            img, item_id='widget-006', title='Widget 006', reviewer=None
        )
        assert no_rev.deterministic.ok and no_rev.verdict is AV.NEEDS_HUMAN

    @pytest.mark.parametrize(
        'raw_output',
        [
            'looks great to me',
            '',
            None,
            {'status': 'pass'},
            {'verdict': 'maybe'},
            {
                'verdict': 'pass',
                'checks': [{'key': 'subject_intact', 'passed': False}],
            },
        ],
    )
    async def test_vision_review_unparseable_output_yields_needs_human(
        self, tmp_path, raw_output
    ):
        img = tmp_path / 'widget.png'
        img.write_bytes(_make_png(750, 1000))
        res = await review.run_ai_review(
            img,
            item_id='widget-006',
            title='Widget 006',
            reviewer=_FakeReviewer(result=raw_output),
        )
        assert res.verdict is AV.NEEDS_HUMAN
        assert (
            review.parse_vision_response(raw_output).verdict is AV.NEEDS_HUMAN
        )

    async def test_vision_error_and_pass_and_short_circuit(self, tmp_path):
        good = tmp_path / 'good.png'
        good.write_bytes(_make_png(750, 1000))
        err_res = await review.run_ai_review(
            good,
            item_id='widget-006',
            title='Widget 006',
            reviewer=_FakeReviewer(error=RuntimeError('boom')),
        )
        assert err_res.verdict is AV.NEEDS_HUMAN

        bad = tmp_path / 'square.png'
        bad.write_bytes(_make_png(800, 800))
        passing = _FakeReviewer(
            result=review.VisionReviewOutcome(
                verdict=AV.PASS,
                checks=(
                    review.VisionCheckItem(key='subject_intact', passed=True),
                ),
            )
        )
        det_fail = await review.run_ai_review(
            bad, item_id='widget-006', title='Widget 006', reviewer=passing
        )
        assert det_fail.verdict is AV.REJECT and passing.calls == 0
        ok_res = await review.run_ai_review(
            good, item_id='widget-006', title='Widget 006', reviewer=passing
        )
        assert ok_res.verdict is AV.PASS and passing.calls == 1


class TestWritebackGate:
    async def test_no_verified_route_or_session_returns_human_required(self):
        out = await writeback.execute_writeback(_approved_req())
        assert out.resolution is GateResolution.HUMAN_REQUIRED
        assert out.item_status is S.PENDING_WRITEBACK
        assert out.writeback_status is state.WritebackStatus.PENDING_WRITEBACK
        assert out.readback_status is RS.NOT_RUN
        assert out.gate and out.gate.code is GC.UNVERIFIED_WRITEBACK_ROUTE
        assert out.gate.download_path == 'generated_images/widget-006-3x4.png'

        tr = _FakeTransport()
        no_sess = await writeback.execute_writeback(
            _approved_req(), _verified_contract(tr, logged_in=False)
        )
        assert no_sess.resolution is GateResolution.HUMAN_REQUIRED
        assert no_sess.gate.code is GC.SESSION_UNAVAILABLE and tr.writes == 0

    async def test_injected_transport_re_reads_and_mismatch_locks_reupload(
        self,
    ):
        ok_tr = _FakeTransport()
        ok_out = await writeback.execute_writeback(
            _approved_req(), _verified_contract(ok_tr)
        )
        assert (ok_tr.writes, ok_tr.reads) == (1, 2)
        assert ok_out.resolution is GateResolution.RESOLVED
        assert ok_out.item_status is S.DONE
        assert ok_out.readback_status is RS.MATCHED

        sq = (MI(url='https://img.example.test/sq.jpg', width=800, height=800),)
        bad_tr = _FakeTransport(after=_item_snap(images=sq))
        bad_out = await writeback.execute_writeback(
            _approved_req(), _verified_contract(bad_tr)
        )
        assert (bad_tr.writes, bad_tr.reads) == (1, 2)
        assert bad_out.resolution is GateResolution.HUMAN_REQUIRED
        assert bad_out.item_status is S.READBACK_FAILED
        assert bad_out.readback_status is RS.MISMATCH
        assert bad_out.auto_reupload_allowed is False
        assert bad_out.gate.code is GC.READBACK_MISMATCH_LOCKED

        with pytest.raises(writeback.AutomaticReuploadForbiddenError):
            await writeback.execute_writeback(
                _approved_req(
                    status=S.READBACK_FAILED,
                    automatic=True,
                    auto_reupload_allowed=False,
                ),
                _verified_contract(bad_tr),
            )
        assert bad_tr.writes == 1

    async def test_prewrite_security_gate_and_execute_readback(self):
        has_img = (
            MI(url='https://img.example.test/3x4.jpg', width=750, height=1000),
        )
        existing = _FakeTransport(before=_item_snap(images=has_img))
        pre_out = await writeback.execute_writeback(
            _approved_req(), _verified_contract(existing)
        )
        assert pre_out.gate.code is GC.ALREADY_HAS_3_4 and existing.writes == 0

        sec_tr = _FakeTransport(
            write_result=writeback.WritebackGate(
                code=GC.SECURITY_CHECK_REQUIRED, detail='slider'
            )
        )
        sec_out = await writeback.execute_writeback(
            _approved_req(), _verified_contract(sec_tr)
        )
        assert sec_out.resolution is GateResolution.HUMAN_REQUIRED
        assert sec_out.item_status is S.PENDING_WRITEBACK
        assert sec_out.gate.code is GC.SECURITY_CHECK_REQUIRED

        assert (
            await writeback.execute_readback(_approved_req())
        ).readback_status is RS.NOT_RUN
        rb_tr = _FakeTransport(before=_item_snap())
        rb_fail = await writeback.execute_readback(
            _approved_req(), _verified_contract(rb_tr)
        )
        assert rb_fail.readback_status is RS.MISMATCH
        assert rb_fail.item_status is S.READBACK_FAILED
        rb_ok = await writeback.execute_readback(
            _approved_req(status=S.READBACK_FAILED), _verified_contract(rb_tr)
        )
        assert rb_ok.readback_status is RS.MATCHED
        assert rb_ok.item_status is S.DONE and rb_tr.writes == 0


class TestModelsAndRouterAPI:
    async def test_models_persist_all_three_records(
        self, async_db_session: AsyncSession
    ):
        store = await _make_store(
            async_db_session, name='acme-tb', platforms=['taobao']
        )
        item = Main34Item(
            store_id=store.id,
            item_id='widget-006',
            title='Widget 006',
            source_images=json.dumps(['https://img.example.test/1.jpg']),
            status=state.WorkbenchItemStatus.MISSING_3_4.value,
        )
        async_db_session.add(item)
        await async_db_session.flush()
        cand = Main34Candidate(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=item.item_id,
            task_id='task-001',
            image_path='generated_images/widget-006.png',
            model='nano-banana-pro-2k',
        )
        async_db_session.add(cand)
        await async_db_session.flush()
        wb = Main34Writeback(
            workbench_item_id=item.id,
            store_id=store.id,
            item_id=item.item_id,
            candidate_id=cand.candidate_id,
            status=state.WritebackStatus.PENDING_WRITEBACK.value,
        )
        async_db_session.add(wb)
        await async_db_session.commit()
        assert cand.candidate_id == cand.id and wb.writeback_id == wb.id

    async def test_mutating_routes_refuse_non_taobao_or_tmall_store(
        self, authenticated_client: AsyncClient, async_db_session: AsyncSession
    ):
        amz = await _make_store(
            async_db_session,
            name='acme-amz',
            platforms=['amazon'],
            platform_countries={'amazon': ['US']},
        )
        for path, payload in (
            ('scan', {'items': [{'item_id': 'widget-006'}]}),
            ('scan', {}),
            ('items/widget-006/candidates', {'image_path': 'x.png'}),
            ('items/widget-006/ai-review', {}),
            ('items/widget-006/retry', {}),
            ('items/widget-006/skip', {}),
            ('items/widget-006/human-review', {'decision': 'approve'}),
            ('items/widget-006/writeback', {}),
            ('items/widget-006/readback', {}),
        ):
            r = await _post(authenticated_client, amz.id, path, payload)
            assert (
                r.status_code == 400 and 'taobao or tmall' in r.json()['detail']
            )
        items = await async_db_session.scalars(
            select(Main34Item).where(Main34Item.store_id == amz.id)
        )
        assert items.all() == []

    async def test_full_workbench_api_flow_and_gates(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        tmp_path,
    ):
        c, db = authenticated_client, async_db_session
        store = await _make_store(db, name='acme-tmall', platforms=['tmall'])
        sid = store.id
        scan = await _post(
            c,
            sid,
            'scan',
            {
                'items': [
                    {
                        'item_id': 'widget-006',
                        'title': 'Widget 006',
                        'source_images': ['1x1.jpg'],
                    },
                    {
                        'item_id': 'widget-007',
                        'title': 'Widget 007',
                        'current_3_4_images': [
                            {'url': '7.jpg', 'width': 750, 'height': 1000}
                        ],
                    },
                ]
            },
        )
        assert scan.status_code == 200
        assert scan.json()['counts']['missing_3_4'] == 1
        assert scan.json()['counts']['done'] == 1

        listed = (
            await c.get(
                f'/api/stores/{sid}/main-3-4/items',
                params={'status': 'missing_3_4'},
            )
        ).json()
        assert listed['supported'] and listed['counts']['done'] == 1
        assert [i['item_id'] for i in listed['items']] == ['widget-006']

        bad, good = tmp_path / 'bad.png', tmp_path / 'good.png'
        bad.write_bytes(_make_png(800, 800))
        good.write_bytes(_make_png(750, 1000))

        w6 = 'items/widget-006'

        async def ip(ep: str, body=None):
            return await _post(c, sid, f'{w6}/{ep}', body)

        await ip('candidates', {'image_path': str(bad)})
        rev_bad = (await ip('ai-review')).json()
        assert rev_bad['review']['verdict'] == 'reject'
        assert rev_bad['item']['status'] == 'ai_rejected'
        assert (
            await ip('human-review', {'decision': 'approve'})
        ).status_code == 409

        for n in (1, 2):
            r = await ip('retry', {'automatic': True})
            assert r.status_code == 200 and r.json()['auto_retry_count'] == n
            await ip('candidates', {'image_path': str(bad)})
            await ip('ai-review')
        assert (await ip('retry', {'automatic': True})).status_code == 409
        assert (await ip('retry', {'automatic': False})).status_code == 200

        await ip('candidates', {'image_path': str(good)})
        rev_good = (await ip('ai-review')).json()
        assert rev_good['review']['verdict'] == 'needs_human'
        assert rev_good['item']['status'] == 'pending_human_review'
        assert (await ip('writeback')).status_code == 409

        db.add(
            User(
                id=AI_BOT_USER_ID,
                username='ai_bot',
                email='ai@example.test',
                password_hash='x',
                role=AI_BOT_ROLE,
                is_active=True,
            )
        )
        await db.commit()
        c.cookies.set('auth_token', create_token(AI_BOT_USER_ID, AI_BOT_ROLE))
        assert (
            await ip('human-review', {'decision': 'approve'})
        ).status_code == 403

        uid = (
            await db.execute(select(User.id).where(User.role == 'user'))
        ).scalar_one()
        c.cookies.set('auth_token', create_token(uid, 'user'))
        app_resp = await ip(
            'human-review', {'decision': 'approve', 'note': 'Approved'}
        )
        assert (
            app_resp.status_code == 200
            and app_resp.json()['status'] == 'pending_writeback'
        )

        gate = (await ip('writeback')).json()
        assert gate['gate_resolution'] == 'human_required'
        assert gate['item']['status'] == 'pending_writeback'
        assert (await c.get(gate['download_url'])).content == good.read_bytes()

        tr = _FakeTransport(
            before=_item_snap(store='acme-tmall'),
            after=_item_snap(store='acme-tmall'),
        )
        app.dependency_overrides[main_3_4_router.get_writeback_contract] = (
            lambda: _verified_contract(tr, store_name='acme-tmall')
        )
        try:
            wm = (await ip('writeback')).json()
            assert wm['readback_status'] == 'mismatch'
            assert wm['item']['status'] == 'readback_failed'
            assert wm['auto_reupload_allowed'] is False
            assert (
                await ip('writeback', {'automatic': True})
            ).status_code == 409

            tr.after = _item_snap(
                store='acme-tmall',
                images=(
                    MI(
                        url='https://img.example.test/ok.png',
                        width=750,
                        height=1000,
                    ),
                ),
            )
            rb = (await ip('readback')).json()
            assert (
                rb['readback_status'] == 'matched'
                and rb['item']['status'] == 'done'
            )
        finally:
            app.dependency_overrides.pop(
                main_3_4_router.get_writeback_contract, None
            )

    async def test_scan_empty_search_human_reject_and_readback_gate(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        tmp_path,
    ):
        c = authenticated_client
        store = await _make_store(
            async_db_session,
            name='acme-pc',
            platforms=['amazon'],
            platform_countries={'taobao': ['CN']},
        )
        sid = store.id

        async def ip(ep: str, body=None):
            return await _post(c, sid, f'items/widget-008/{ep}', body)

        empty = (await _post(c, sid, 'scan')).json()
        assert (
            empty['gate_resolution'] == 'human_required'
            and empty['scanned_count'] == 0
        )

        await _post(
            c,
            sid,
            'scan',
            {'items': [{'item_id': 'widget-008', 'title': 'Widget 008'}]},
        )
        q_items = (
            await c.get(
                f'/api/stores/{sid}/main-3-4/items', params={'q': 'widget-008'}
            )
        ).json()['items']
        assert [i['item_id'] for i in q_items] == ['widget-008']

        good = tmp_path / 'w8.png'
        good.write_bytes(_make_png(750, 1000))
        await ip('candidates', {'image_path': str(good)})
        await ip('ai-review')
        rej = (
            await ip(
                'human-review', {'decision': 'reject', 'note': 'Color shifted'}
            )
        ).json()
        assert (
            rej['status'] == 'human_rejected'
            and rej['last_error'] == 'Color shifted'
        )
        assert (await ip('retry', {'automatic': False})).json()[
            'status'
        ] == 'generating'

        await ip('candidates', {'image_path': str(good)})
        await ip('ai-review')
        await ip('human-review', {'decision': 'approve'})
        rb_gate = (await ip('readback')).json()
        assert rb_gate['gate_resolution'] == 'human_required'
        assert rb_gate['item']['status'] == 'pending_writeback'
