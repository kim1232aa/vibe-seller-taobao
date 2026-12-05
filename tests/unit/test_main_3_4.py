"""Offline unit tests for the 3:4 main-image workbench domain layer."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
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
from app.main_3_4 import (
    qianniu_spec,
    repository as repo,
    review,
    state,
    writeback,
)
from app.main_3_4.review import AIReviewVerdict as AV
from app.main_3_4.state import (
    AIOutcome as AO,
    HumanDecision as HD,
    ItemStateSnapshot as Snap,
    ReadbackOutcome as RO,
    StateTransitionError as STE,
    WorkbenchItemStatus as S,
)
from app.main_3_4.writeback import (
    MeasuredSlotImage as MI,
    ReadbackStatus as RS,
    WritebackGateCode as GC,
)
from app.models import main_3_4 as M
from app.models.store import Store
from app.models.user import User
from app.routers import main_3_4 as r_m34
from app.taobao_publish.models import ImageAspect
from app.taobao_publish.submit_contract import GateResolution

pytestmark = pytest.mark.unit
IMG = 'https://img.example.test'


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', crc)


def _make_png(w: int, h: int, *, blank=False, transparent=False, level=1):
    if transparent:
        ctype, top, bot = 6, b'\xff\xff\xff\x00', b'\x0a\x14\x1e\x00'
    else:
        ctype, top = 2, bytes((36, 92, 168))
        bot = top if blank else bytes((228, 174, 88))
    raw = ((b'\x00' + top * w) * (h // 2)) + (
        (b'\x00' + bot * w) * (h - h // 2)
    )
    ihdr = struct.pack('>IIBBBBB', w, h, 8, ctype, 0, 0, 0)
    return (
        b'\x89PNG\r\n\x1a\n'
        + _chunk(b'IHDR', ihdr)
        + _chunk(b'IDAT', zlib.compress(raw, level=level))
        + _chunk(b'IEND', b'')
    )


def _make_jpeg(w: int, h: int) -> bytes:
    def seg(m: int, b: bytes) -> bytes:
        return bytes((0xFF, m)) + struct.pack('>H', len(b) + 2) + b

    blocks = ((w + 7) // 8) * ((h + 7) // 8)
    tail = b'\x00' * ((max(0, blocks - 2) * 2 + 7) // 8)
    segs = [
        b'\xff\xd8',
        seg(0xDB, b'\x00' + b'\x10' * 64),
        seg(0xC0, struct.pack('>BHHB', 8, h, w, 1) + b'\x01\x11\x00'),
        seg(0xC4, b'\x00' + bytes([1, 1] + [0] * 14) + b'\x00\x04'),
        seg(0xC4, b'\x10' + bytes([1] + [0] * 15) + b'\x00'),
        seg(0xDA, b'\x01\x01\x00\x00\x3f\x00'),
        b'\xbd\x00',
        tail,
        b'\xff\xd9',
    ]
    return b''.join(segs)


def _slot(src=f'{IMG}/widget-006-3x4.png', w=240, h=320):
    return MI(src=src, width=w, height=h)


def _snap(
    *, images=(), store='acme-shop', item='widget-006', empty=None, rel=False
):
    return writeback.QianniuItemSnapshot(
        store_name=store,
        item_id=item,
        title='W6',
        images_3_4=images,
        empty_slot_count=empty,
        reloaded=rel,
    )


def _req(*, status=S.PENDING_WRITEBACK, automatic=False, auto_reupload=True):
    return writeback.WritebackRequest(
        store_id='s1',
        store_name='acme-shop',
        item_id='widget-006',
        candidate_id='c1',
        candidate_image_path='generated_images/w6.png',
        state=Snap(
            status=status, ai_outcome=AO.PASS, human_decision=HD.APPROVE
        ),
        automatic=automatic,
        auto_reupload_allowed=auto_reupload,
    )


class _FakeReviewer:
    def __init__(self, *, supports_image_input=True, result=None, error=None):
        self.supports_image_input, self.model = supports_image_input, 'stub'
        self._result, self._error, self.calls = result, error, 0

    async def inspect(self, _in):
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._result


class _FakeTransport:
    def __init__(self, *, before=None, after=None, write_res=None, rel_ok=True):
        self.before = before or _snap(empty=5)
        self.after = after or _snap(images=(_slot(),), empty=4, rel=rel_ok)
        self.write_res = write_res or writeback.WriteExecutionResult(
            uploaded_url=f'{IMG}/widget-006-3x4.png', published=True
        )
        self.reads = self.reloads = self.writes = 0

    async def read_item_snapshot(self, _sid: str, _iid: str):
        self.reads += 1
        return self.before if self.reads == 1 else self.after

    async def reload_and_read_snapshot(self, _sid: str, _iid: str):
        self.reloads += 1
        return self.after

    async def write_main_3_4(self, _s: str, _i: str, _p: str, _sess):
        self.writes += 1
        return self.write_res


def _vc(tr: _FakeTransport, *, logged_in=True, store='acme-shop'):
    r = writeback.VERIFIED_ALL_SUCAI_ROUTE

    async def _sess(sid: str):
        return (
            writeback.VerifiedSession(sid, store, True, r)
            if logged_in
            else None
        )

    return writeback.WritebackContract(tr, r, _sess, channel='cdp')


@contextmanager
def _wb_override(tr: _FakeTransport, *, store: str):
    app.dependency_overrides[r_m34.get_writeback_contract] = lambda: _vc(
        tr, store=store
    )
    try:
        yield
    finally:
        app.dependency_overrides.pop(r_m34.get_writeback_contract, None)


async def _post(c: AsyncClient, sid: str, path: str, body=None):
    return await c.post(f'/api/stores/{sid}/main-3-4/{path}', json=body or {})


async def _get(c: AsyncClient, sid: str, **params):
    resp = await c.get(f'/api/stores/{sid}/main-3-4/items', params=params)
    return resp.json()


async def _mk_store(db: AsyncSession, name: str, platforms: list[str], pc=None):
    s = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(platforms),
        countries=json.dumps(['CN']),
        platform_countries=json.dumps(pc or {}),
    )
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return s


@pytest.fixture
def ws_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', tmp_path)
    for sub in ('main_3_4', 'tasks', 'data'):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    return tmp_path


class TestStateMachineGuards:
    def test_ai_reject_can_never_transition_to_human_review(self):
        t = state.transition
        rej = state.apply_ai_review(Snap(status=S.AI_REVIEWING), AO.REJECT)
        assert rej.status == S.AI_REJECTED
        with pytest.raises(STE):
            t(rej, S.PENDING_HUMAN_REVIEW)
        with pytest.raises(STE):
            state.apply_human_review(rej, HD.APPROVE)
        with pytest.raises(STE):
            t(
                Snap(status=S.AI_REVIEWING, ai_outcome=AO.REJECT),
                S.PENDING_HUMAN_REVIEW,
            )

    def test_nothing_can_reach_writeback_or_readback_without_human_approval(
        self,
    ):
        t = state.transition
        for st in (
            S.MISSING_3_4,
            S.GENERATING,
            S.AI_REVIEWING,
            S.AI_REJECTED,
            S.PENDING_HUMAN_REVIEW,
            S.HUMAN_REJECTED,
        ):
            snap = Snap(status=st, ai_outcome=AO.PASS)
            for tgt in (S.WRITING, S.PENDING_PUBLISH, S.READBACK_CHECKING):
                if tgt in state.ALLOWED_TRANSITIONS.get(st, frozenset()):
                    with pytest.raises(STE):
                        t(snap, tgt)
            with pytest.raises(STE):
                state.begin_writeback(snap)

        with pytest.raises(STE):
            t(
                Snap(status=S.PENDING_WRITEBACK, ai_outcome=AO.PASS),
                S.READBACK_CHECKING,
            )
        with pytest.raises(STE):
            t(
                Snap(status=S.READBACK_CHECKING, readback_outcome=RO.MATCHED),
                S.DONE,
            )

        approved = state.apply_human_review(
            Snap(status=S.PENDING_HUMAN_REVIEW, ai_outcome=AO.PASS), HD.APPROVE
        )
        assert approved.status == S.PENDING_WRITEBACK
        with pytest.raises(STE):
            t(approved, S.DONE)

    def test_readback_mismatch_and_pending_publish_cannot_become_done(self):
        t = state.transition
        app_snap = Snap(
            status=S.PENDING_WRITEBACK,
            ai_outcome=AO.PASS,
            human_decision=HD.APPROVE,
        )
        pend = state.mark_pending_publish(state.begin_writeback(app_snap))
        assert pend.status == S.PENDING_PUBLISH
        with pytest.raises(STE):
            t(pend, S.DONE)

        chk = state.enter_readback(pend)
        with pytest.raises(STE):
            t(chk, S.DONE)
        failed = state.apply_readback(chk, RO.MISMATCH)
        assert failed.status == S.READBACK_FAILED
        for bad in (S.DONE, S.WRITING):
            with pytest.raises(STE):
                t(failed, bad)
        assert (
            state.apply_readback(
                state.enter_readback(failed), RO.MATCHED
            ).status
            == S.DONE
        )

    def test_retry_count_capped_at_default_two_auto_retries(self):
        snap = state.start_generation(Snap(status=S.MISSING_3_4))
        assert snap.max_auto_retries == state.DEFAULT_MAX_AUTO_RETRIES == 2
        for count in (1, 2):
            rej = state.apply_ai_review(
                state.submit_for_ai_review(snap), AO.REJECT
            )
            dec = state.handle_ai_rejection_retry(rej, automatic=True)
            assert (dec.auto_retried, dec.parked) == (True, False)
            assert dec.snapshot.auto_retry_count == count
            snap = dec.snapshot
        rej3 = state.apply_ai_review(
            state.submit_for_ai_review(snap), AO.REJECT
        )
        dec3 = state.handle_ai_rejection_retry(rej3, automatic=True)
        assert (dec3.auto_retried, dec3.parked) == (False, True)
        assert dec3.snapshot.status == S.AI_REJECTED
        with pytest.raises(state.RetryLimitExceededError):
            state.start_generation(rej3, automatic=True)
        man = state.handle_ai_rejection_retry(rej3, automatic=False)
        assert man.snapshot.status == S.GENERATING


class TestDeterministicAndVisionReview:
    def test_genuine_3_4_png_and_20mb_verified_limit_accepted(self, tmp_path):
        cb = review.check_image_bytes
        big_png = _make_png(1440, 1920, level=0)
        assert len(big_png) > review.CONSERVATIVE_MAX_BYTES
        assert len(big_png) <= qianniu_spec.VERIFIED_MODAL_MAX_BYTES
        assert review.DEFAULT_MAX_BYTES == 20 * 1024 * 1024
        assert cb(big_png, filename='hero.png').ok
        legacy = cb(big_png, max_bytes=review.CONSERVATIVE_MAX_BYTES)
        assert not legacy.ok and 'file_too_large' in legacy.reasons

        over = big_png + b'\x00' * (review.DEFAULT_MAX_BYTES - len(big_png) + 1)
        assert 'file_too_large' in cb(over).reasons

        p = tmp_path / 'valid_750x1000.png'
        p.write_bytes(_make_png(750, 1000))
        r = review.check_image_file(p)
        assert r.ok and r.aspect == ImageAspect.PORTRAIT
        assert (r.width, r.height) == (750, 1000)
        jpg = cb(_make_jpeg(750, 1000), filename='h.jpg')
        assert jpg.ok and jpg.aspect == ImageAspect.PORTRAIT

    def test_square_undersized_blank_corrupt_and_stdlib_fallback(
        self, tmp_path, monkeypatch
    ):
        for name, w, h, bl, tr, exp in (
            ('sq.png', 1000, 1000, False, False, 'square_aspect_for_3_4_slot'),
            ('small.png', 600, 800, False, False, 'undersized_image'),
            ('blank.png', 750, 1000, True, False, 'blank_or_solid_image'),
            ('trans.png', 750, 1000, False, True, 'blank_or_solid_image'),
        ):
            p = tmp_path / name
            p.write_bytes(_make_png(w, h, blank=bl, transparent=tr))
            r = review.check_image_file(p)
            assert not r.ok and exp in r.reasons, name

        cb, valid = review.check_image_bytes, _make_png(750, 1000)
        tail = valid[:-12] + b'broken-tail!'
        assert 'empty_file' in cb(b'').reasons
        assert 'unsupported_format' in cb(b'txt').reasons
        assert 'undecodable_image' in cb(tail).reasons
        assert 'undecodable_image' in cb(valid[:-24]).reasons

        monkeypatch.setitem(sys.modules, 'PIL', None)
        monkeypatch.setitem(sys.modules, 'PIL.Image', None)
        assert cb(_make_png(750, 1000)).ok and cb(_make_jpeg(750, 1000)).ok
        blank_r = cb(_make_png(750, 1000, blank=True)).reasons
        assert 'blank_or_solid_image' in blank_r
        assert 'undecodable_image' in cb(tail).reasons
        assert 'undecodable_image' in cb(_make_jpeg(750, 1000)[:-2]).reasons

    @pytest.mark.parametrize(
        'raw_out',
        [
            'ok',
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
    async def test_vision_review_unparseable_and_blind_yield_needs_human(
        self, tmp_path, raw_out
    ):
        img = tmp_path / 'widget.png'
        img.write_bytes(_make_png(750, 1000))
        blind = _FakeReviewer(
            supports_image_input=False, result={'verdict': 'pass'}
        )
        vin = review.VisionReviewInput(
            item_id='w6', title='W6', candidate_image_path=str(img)
        )
        assert (
            await review.run_vision_review(vin, reviewer=blind)
        ).verdict is AV.NEEDS_HUMAN
        assert blind.calls == 0

        async def _run(path, rev=None):
            return await review.run_ai_review(
                path, item_id='w6', title='W6', reviewer=rev
            )

        r_raw = await _run(img, _FakeReviewer(result=raw_out))
        assert r_raw.verdict is AV.NEEDS_HUMAN
        assert review.parse_vision_response(raw_out).verdict is AV.NEEDS_HUMAN
        assert (await _run(img)).verdict is AV.NEEDS_HUMAN
        r_err = await _run(img, _FakeReviewer(error=RuntimeError('x')))
        assert r_err.verdict is AV.NEEDS_HUMAN

        bad = tmp_path / 'sq.png'
        bad.write_bytes(_make_png(800, 800))
        chk = (review.VisionCheckItem(key='subject_intact', passed=True),)
        ok_out = review.VisionReviewOutcome(verdict=AV.PASS, checks=chk)
        passing = _FakeReviewer(result=ok_out)
        det_bad = await _run(bad, passing)
        assert det_bad.verdict is AV.REJECT and passing.calls == 0
        assert (await _run(img, passing)).verdict is AV.PASS


class TestWritebackGate:
    async def test_no_verified_route_or_session_returns_human_required(self):
        out = await writeback.execute_writeback(_req())
        assert out.resolution is GateResolution.HUMAN_REQUIRED
        assert out.item_status is S.PENDING_WRITEBACK
        assert out.readback_status is RS.NOT_RUN
        assert out.gate.code is GC.UNVERIFIED_WRITEBACK_ROUTE
        tr = _FakeTransport()
        no_sess = await writeback.execute_writeback(
            _req(), _vc(tr, logged_in=False)
        )
        assert no_sess.gate.code is GC.SESSION_UNAVAILABLE and tr.writes == 0

    async def test_injected_transport_re_reads_and_mismatch_locks_reupload(
        self,
    ):
        ew = writeback.execute_writeback
        assert 'text_matches_original' in review.VISION_CHECK_KEYS
        assert review.TEXT_OVERLAY_POLICY == 'ai_full_image_with_auto_brief'
        assert (
            qianniu_spec.candidate_filename('widget-006', 1)
            == '1_widget-006_1.jpg'
        )
        assert (
            writeback.ALL_SUCAI_ROUTE_SPEC.selector_iframe_origin
            == 'https://market.m.taobao.com'
        )

        ok_tr = _FakeTransport()
        ok_out = await ew(_req(), _vc(ok_tr))
        assert (ok_tr.writes, ok_tr.reads, ok_tr.reloads) == (1, 1, 1)
        assert ok_out.resolution is GateResolution.RESOLVED
        assert ok_out.item_status is S.DONE

        nr_out = await ew(_req(), _vc(_FakeTransport(rel_ok=False)))
        assert nr_out.readback_status is RS.MISMATCH
        assert nr_out.item_status is S.READBACK_FAILED

        sq = (_slot(f'{IMG}/sq.jpg', 800, 800),)
        bad_tr = _FakeTransport(after=_snap(images=sq, empty=5, rel=True))
        bad_out = await ew(_req(), _vc(bad_tr))
        assert bad_out.item_status is S.READBACK_FAILED
        assert not bad_out.auto_reupload_allowed
        assert bad_out.gate.code is GC.READBACK_MISMATCH_LOCKED
        with pytest.raises(writeback.AutomaticReuploadForbiddenError):
            await ew(
                _req(
                    status=S.READBACK_FAILED,
                    automatic=True,
                    auto_reupload=False,
                ),
                _vc(bad_tr),
            )
        assert bad_tr.writes == 1

    async def test_prewrite_pending_publish_and_readback_identity_guards(self):
        ew, er = writeback.execute_writeback, writeback.execute_readback
        ex = _FakeTransport(before=_snap(images=(_slot(f'{IMG}/3x4.jpg'),)))
        p5 = tuple(f'g/1_widget-006_{i}.jpg' for i in range(1, 6))
        r5 = replace(_req(), candidate_image_paths=p5)
        assert (await ew(r5, _vc(ex))).gate.code is GC.ALREADY_HAS_3_4
        assert ex.writes == 0

        blind_snap = _snap(images=(_slot(f'{IMG}/unrelated.png'),), rel=True)
        rb_blind = writeback.verify_readback_snapshot(
            blind_snap, expected_item_id='widget-006'
        )
        assert rb_blind[0] is RS.MISMATCH

        unpub_res = writeback.WriteExecutionResult(
            f'{IMG}/uploaded-x.png', published=False
        )
        unpub = _FakeTransport(write_res=unpub_res)
        up = await ew(_req(), _vc(unpub))
        assert (
            up.item_status is S.PENDING_PUBLISH
            and up.expected_url == f'{IMG}/uploaded-x.png'
        )
        assert (
            up.gate.code is GC.PUBLISH_CONFIRMATION_REQUIRED
            and unpub.reloads == 0
        )

        u_slot = (_slot(f'{IMG}/unrelated.png'),)
        rb_wrong = _FakeTransport(after=_snap(images=u_slot, empty=4, rel=True))
        wrong = await er(
            _req(status=S.PENDING_PUBLISH),
            _vc(rb_wrong),
            before_snapshot=up.before_snapshot,
            expected_url=up.expected_url,
        )
        assert (
            wrong.readback_status is RS.MISMATCH
            and wrong.item_status is S.READBACK_FAILED
        )

        sec_g = writeback.WritebackGate(GC.SECURITY_CHECK_REQUIRED, detail='s')
        sec_out = await ew(_req(), _vc(_FakeTransport(write_res=sec_g)))
        assert sec_out.gate.code is GC.SECURITY_CHECK_REQUIRED
        assert (await er(_req())).readback_status is RS.NOT_RUN


class TestModelsAndRouterAPI:
    async def test_models_and_non_taobao_refusal_and_path_confinement(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir,
    ):
        c, db = authenticated_client, async_db_session
        tb = await _mk_store(db, 'acme-tb', ['taobao'])
        item = M.Main34Item(
            store_id=tb.id,
            item_id='widget-006',
            title='W6',
            status=S.MISSING_3_4.value,
        )
        db.add(item)
        await db.flush()
        cand = M.Main34Candidate(
            workbench_item_id=item.id,
            store_id=tb.id,
            item_id='widget-006',
            task_id='task-001',
            image_path='generated_images/w6.png',
            model='m',
        )
        db.add(cand)
        await db.flush()
        wb = M.Main34Writeback(
            workbench_item_id=item.id,
            store_id=tb.id,
            item_id='widget-006',
            candidate_id=cand.candidate_id,
            status='pending_writeback',
            gate_resolution='human_required',
            gate_code='unverified_writeback_route',
            expected_url=f'{IMG}/x.png',
        )
        db.add(wb)
        await db.commit()
        assert cand.candidate_id == cand.id and wb.writeback_id == wb.id

        w6 = 'items/widget-006'
        amz = await _mk_store(db, 'acme-amz', ['amazon'], {'amazon': ['US']})
        muts: list[tuple[str, dict]] = [
            ('scan', {'items': [{'item_id': 'widget-006'}]}),
            ('scan', {}),
            (f'{w6}/candidates', {'image_path': 'x.png'}),
            (f'{w6}/human-review', {'decision': 'approve'}),
        ]
        for ep in (
            'generate',
            'ai-review',
            'retry',
            'skip',
            'writeback',
            'readback',
        ):
            muts.append((f'{w6}/{ep}', {}))
        for p, b in muts:
            r = await _post(c, amz.id, p, b)
            assert r.status_code == 400
            assert 'taobao or tmall' in r.json()['detail']
        left = await db.scalars(
            select(M.Main34Item).where(M.Main34Item.store_id == amz.id)
        )
        assert left.all() == []

        await _post(c, tb.id, 'scan', {'items': [{'item_id': 'widget-006'}]})
        secret_db = ws_dir / 'data' / 'vibe_seller.db'
        outside = ws_dir / 'outside.png'
        secret_db.write_bytes(b'sqlite-secret')
        outside.write_bytes(_make_png(750, 1000))
        symlink_img = ws_dir / 'main_3_4' / 'link.png'
        symlink_img.symlink_to(outside)

        for bad_path, tid in (
            (str(secret_db), None),
            (str(outside), None),
            (str(symlink_img), None),
            ('../data/vibe_seller.db', None),
            ('.env', None),
            (str(ws_dir / 'main_3_4' / 'ok.png'), 'task-1'),
        ):
            payload = {'image_path': bad_path, 'task_id': tid}
            assert (
                await _post(c, tb.id, f'{w6}/candidates', payload)
            ).status_code == 400

        evil = M.Main34Candidate(
            workbench_item_id=item.id,
            store_id=tb.id,
            item_id='widget-006',
            image_path=str(secret_db),
        )
        db.add(evil)
        await db.commit()
        dl_base = f'/api/stores/{tb.id}/main-3-4/candidates'
        dl_r = await c.get(f'{dl_base}/{evil.candidate_id}/download')
        assert dl_r.status_code == 400

        task_png = ws_dir / 'tasks' / 'task-1' / 'generated_images' / 'ok.png'
        task_png.parent.mkdir(parents=True, exist_ok=True)
        task_png.write_bytes(_make_png(750, 1000))
        ok_p = {'image_path': 'generated_images/ok.png', 'task_id': 'task-1'}
        ok_att = await _post(c, tb.id, f'{w6}/candidates', ok_p)
        assert ok_att.status_code == 200
        dl_url = ok_att.json()['latest_candidate']['download_url']
        assert (await c.get(dl_url)).status_code == 200

    async def test_attach_existing_image_persists_the_requested_slot(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir,
    ):
        store = await _mk_store(async_db_session, 'acme-slot', ['taobao'])
        item_id = 'widget-006'
        client = authenticated_client
        scan = await _post(client, store.id, 'scan', {
            'items': [{'item_id': item_id}],
        })
        assert scan.status_code == 200, scan.text
        image = ws_dir / 'tasks' / 'task-1' / 'generated_images' / 'candidate.png'
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(_make_png(750, 1000))

        attached = await _post(client, store.id, f'items/{item_id}/candidates', {
            'task_id': 'task-1',
            'image_path': 'generated_images/candidate.png',
            'slot_index': 5,
        })
        assert attached.status_code == 200, attached.text
        assert attached.json()['latest_candidate']['slot_index'] == 5

        inventory = await client.get(f'/api/stores/{store.id}/main-3-4/items')
        assert inventory.status_code == 200, inventory.text
        item, = inventory.json()['items']
        assert item['latest_candidate']['slot_index'] == 5

    async def test_full_workbench_api_generate_gate_persist_and_readback(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir,
    ):
        c, db = authenticated_client, async_db_session
        sid = (await _mk_store(db, 'acme-tmall', ['tmall'])).id
        w6, w7 = (
            {'item_id': 'widget-006', 'title': 'W6'},
            {
                'item_id': 'widget-007',
                'current_3_4_images': [
                    {'url': f'7-{n}.jpg', 'width': 240, 'height': 320}
                    for n in range(5)
                ],
            },
        )
        scan = await _post(c, sid, 'scan', {'items': [w6, w7]})
        assert (
            scan.status_code == 200
            and scan.json()['counts']['missing_3_4'] == 1
        )
        assert scan.json()['counts']['done'] == 1

        async def ip(ep: str, body=None):
            return await _post(c, sid, f'items/widget-006/{ep}', body)

        # 预期随 M25 接线变更：没源图时不再停在 generating
        gen_empty = (await ip('generate')).json()
        assert gen_empty['status'] == 'missing_3_4'
        assert 'no_source_images' in (gen_empty['last_error'] or '')

        bad = ws_dir / 'main_3_4' / 'bad.png'
        good = ws_dir / 'main_3_4' / 'good.png'
        bad.write_bytes(_make_png(800, 800))
        good.write_bytes(_make_png(750, 1000))

        await ip('candidates', {'image_path': str(bad)})
        assert (await ip('ai-review')).json()['item']['status'] == 'ai_rejected'
        r_hr = await ip('human-review', {'decision': 'approve'})
        assert r_hr.status_code == 409
        for n in (1, 2):
            r = await ip('retry', {'automatic': True})
            assert r.status_code == 200 and r.json()['auto_retry_count'] == n
            await ip('candidates', {'image_path': str(bad)})
            await ip('ai-review')
        assert (await ip('retry', {'automatic': True})).status_code == 409
        assert (await ip('retry', {'automatic': False})).status_code == 200

        await ip('candidates', {'image_path': 'good.png'})
        r_good = (await ip('ai-review')).json()
        assert r_good['item']['status'] == 'pending_human_review'
        assert (await ip('writeback')).status_code == 409

        db.add(
            User(
                id=AI_BOT_USER_ID,
                username='b',
                email='a@e.t',
                password_hash='x',
                role=AI_BOT_ROLE,
            )
        )
        await db.commit()
        c.cookies.set('auth_token', create_token(AI_BOT_USER_ID, AI_BOT_ROLE))
        r_bot = await ip('human-review', {'decision': 'approve'})
        assert r_bot.status_code == 403
        uid = (
            await db.scalars(select(User.id).where(User.role == 'user'))
        ).one()
        c.cookies.set('auth_token', create_token(uid, 'user'))
        r_app = await ip('human-review', {'decision': 'approve', 'note': 'ok'})
        assert r_app.json()['status'] == 'pending_writeback'

        gate = (await ip('writeback')).json()
        assert gate['gate_resolution'] == 'human_required'
        wb = (await _get(c, sid, status='pending_writeback'))['items'][0][
            'latest_writeback'
        ]
        assert wb['gate_resolution'] == 'human_required'
        assert wb['gate_code'] == 'session_unavailable'
        assert wb['download_url'] == gate['download_url']
        assert wb['manual_upload_url'] == qianniu_spec.DEFAULT_MANUAL_UPLOAD_URL
        assert (await c.get(wb['download_url'])).content == good.read_bytes()

        u_url = f'{IMG}/uploaded-x.png'
        tr = _FakeTransport(
            before=_snap(store='acme-tmall', empty=5),
            after=_snap(
                store='acme-tmall',
                images=(_slot(f'{IMG}/unrelated.png'),),
                empty=4,
                rel=True,
            ),
            write_res=writeback.WriteExecutionResult(
                uploaded_url=u_url, published=False
            ),
        )
        with _wb_override(tr, store='acme-tmall'):
            st_pub = (await ip('writeback')).json()
            assert st_pub['item']['status'] == 'pending_publish'
            assert st_pub['writeback']['expected_url'] == u_url
            rb_bad = (await ip('readback')).json()
            assert rb_bad['readback_status'] == 'mismatch'
            assert rb_bad['item']['status'] == 'readback_failed'
            assert (
                await ip('writeback', {'automatic': True})
            ).status_code == 409

            tr.after = _snap(
                store='acme-tmall', images=(_slot(u_url),), empty=4, rel=True
            )
            rb_ok = (await ip('readback')).json()
            assert rb_ok['readback_status'] == 'matched'
            assert rb_ok['item']['status'] == 'done'

    async def test_manual_readback_baseline_blocks_preexisting_3_4(
        self,
        authenticated_client: AsyncClient,
        async_db_session: AsyncSession,
        ws_dir,
    ):
        c, db = authenticated_client, async_db_session
        sid = (
            await _mk_store(db, 'acme-pc', ['amazon'], {'taobao': ['CN']})
        ).id
        assert (await _post(c, sid, 'scan')).json()[
            'gate_resolution'
        ] == 'human_required'

        pre_url = f'{IMG}/pre.png'
        item8 = {
            'item_id': 'widget-008',
            'title': 'W8',
            'current_3_4_images': [
                {'url': pre_url, 'width': 240, 'height': 320}
            ],
        }
        await _post(c, sid, 'scan', {'items': [item8]})
        got = await _get(c, sid, q='widget-008')
        assert [i['item_id'] for i in got['items']] == ['widget-008']
        row = (
            await db.scalars(
                select(M.Main34Item).where(M.Main34Item.store_id == sid)
            )
        ).one()
        row.status = S.MISSING_3_4.value
        await db.commit()

        (ws_dir / 'main_3_4' / 'w8.png').write_bytes(_make_png(750, 1000))
        w8 = 'items/widget-008'
        await _post(c, sid, f'{w8}/candidates', {'image_path': 'w8.png'})
        await _post(c, sid, f'{w8}/ai-review')
        await _post(c, sid, f'{w8}/human-review', {'decision': 'approve'})
        tr = _FakeTransport(
            after=_snap(
                store='acme-pc',
                item='widget-008',
                images=(_slot(pre_url),),
                rel=True,
            )
        )
        with _wb_override(tr, store='acme-pc'):
            rb = (await _post(c, sid, f'{w8}/readback')).json()
            assert rb['readback_status'] == 'mismatch'
            assert rb['item']['status'] == 'readback_failed'
