"""TDD tests for missing-slot 1:1/3:4 multi-reference generation, review, and writeback."""

from __future__ import annotations

import base64
from dataclasses import replace
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
from PIL import Image
import pytest

from app import mcp_server, vision
from app.auth import create_token
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.main_3_4 import http_qianniu as qn, orchestrator
from app.main_3_4.ai_generator import (
    AIGenerationError,
    AIGenerationFailureReason,
    generate_ai_3_4_image,
)
from app.main_3_4.review import (
    VisionCheckItem,
    VisionReviewInput,
    VisionReviewOutcome,
    check_image_bytes,
)
from app.main_3_4.schemas import SlotReadbackOut
from app.main_3_4.slot_state import (
    SlotOccupancy,
    plan_generation_slots,
)
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.main_3_4.writeback import (
    ReadbackStatus,
    WritebackContract,
    WritebackRequest,
    WritebackSlotTarget,
)
from app.models.task import Task
from app.models.user import User
from app.taobao_publish.models import ImageAspect
from app.taobao_publish.submit_contract import GateResolution
from app.taobao_publish.upload_gate import UploadGate
from app.task_states import TaskStatus
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    FakeFetcher,
    FakeReviewer,
    dep_overrides,
    mk_item,
    mk_store,
)

pytestmark = pytest.mark.unit


def _jpeg_bytes(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    img = Image.new('RGB', (width, height), color)
    # Add mild variation so blank-image detector does not trip.
    for x in range(0, min(width, 200), 4):
        for y in range(0, min(height, 200), 4):
            img.putpixel(
                (x, y), ((color[0] + x) % 255, (color[1] + y) % 255, color[2])
            )
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=92)
    return buf.getvalue()


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.mark.asyncio
async def test_generate_ai_square_and_portrait_passes_all_references_and_aspect_ratio(
    tmp_path: Path,
):
    refs = [
        _jpeg_bytes(1000, 1000, (180, 90, 60)),
        _jpeg_bytes(1000, 1000, (60, 180, 90)),
        _jpeg_bytes(1000, 1000, (90, 60, 180)),
        _jpeg_bytes(1000, 1000, (180, 180, 60)),
    ]
    calls: list[dict] = []

    async def fake_gen(**kwargs):
        calls.append({
            'reference_images': list(kwargs.get('reference_images') or []),
            'aspect_ratio': kwargs.get('aspect_ratio'),
            'prompt': kwargs.get('prompt'),
        })
        if kwargs.get('aspect_ratio') == '1:1':
            return _jpeg_bytes(1024, 1024, (120, 150, 200))
        return _jpeg_bytes(1086, 1448, (120, 200, 150))

    async def fake_brief(*_args, **_kwargs):
        return 'Recompose the product into the requested aspect ratio.'

    sq = await generate_ai_3_4_image(
        refs[0],
        '100000000123',
        5,
        title='测试产品',
        output_dir=tmp_path / 'out',
        staging_dir=tmp_path / 'stage',
        extra_reference_bytes=refs[1:],
        target_aspect='1:1',
        generate_image_fn=fake_gen,
        brief_fn=fake_brief,
    )
    assert len(calls[0]['reference_images']) == 4
    assert calls[0]['aspect_ratio'] == '1:1'
    assert (sq.width, sq.height, sq.aspect_ratio) == (1024, 1024, '1:1')
    assert sq.filename == '1_100000000123_5_1x1_ai.jpg'
    assert sq.output_path.is_file()

    pt = await generate_ai_3_4_image(
        refs[0],
        '100000000123',
        5,
        title='测试产品',
        output_dir=tmp_path / 'out',
        staging_dir=tmp_path / 'stage',
        extra_reference_bytes=refs[1:],
        target_aspect='3:4',
        generate_image_fn=fake_gen,
        brief_fn=fake_brief,
    )
    assert len(calls[1]['reference_images']) == 4
    assert calls[1]['aspect_ratio'] == '3:4'
    assert (pt.width, pt.height, pt.aspect_ratio) == (1086, 1448, '3:4')
    assert pt.filename == '1_100000000123_5_ai.jpg'

    async def wrong_ratio_gen(**_kwargs):
        return _jpeg_bytes(1086, 1448, (120, 200, 150))

    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            refs[0],
            '100000000123',
            5,
            output_dir=tmp_path / 'out',
            staging_dir=tmp_path / 'stage',
            extra_reference_bytes=refs[1:],
            target_aspect='1:1',
            generate_image_fn=wrong_ratio_gen,
            brief_fn=fake_brief,
        )
    assert (
        exc.value.reason is AIGenerationFailureReason.AI_ASPECT_RATIO_MISMATCH
    )


@pytest.mark.parametrize(('aspect', 'raw_size', 'final_size'), [
    ('1:1', (1024, 1024), (1024, 1024)),
    ('3:4', (1086, 1448), (1086, 1448)),
])
async def test_workbench_sends_ordered_references_to_magpie_image_edits(
    tmp_path, monkeypatch, aspect, raw_size, final_size
):
    monkeypatch.setenv('VISION_FAKE', '0')
    monkeypatch.setenv('MAGPIE_API_KEY', 'fixture-key')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://example.test')
    colors = [(180, 70, 60), (60, 180, 90), (80, 60, 180)]
    refs = [_jpeg_bytes(900, 900, color) for color in colors]
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == '/v1/chat/completions':
            return httpx.Response(200, json={
                'choices': [{'message': {'content': (
                    'Recompose the product into the requested aspect ratio.'
                )}}],
                'usage': {'prompt_tokens': 1200},
            })
        return httpx.Response(200, json={'data': [{
            'b64_json': base64.b64encode(_jpeg_bytes(*raw_size, colors[0])).decode(),
        }]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await generate_ai_3_4_image(
            refs[0], ITEM_1, 5, output_dir=tmp_path / 'out',
            extra_reference_bytes=refs[1:], target_aspect=aspect,
            ai_mode='full_image', client=client,
        )

    request = next(r for r in requests if r.url.path == '/v1/images/edits')
    body = json.loads(request.content)
    assert body['size'] == aspect
    assert body['resolution'] == '2K'
    assert body['prompt'].startswith(
        'Generate at 1440x1440 resolution. Use a 1:1 canvas.'
        if aspect == '1:1'
        else 'Generate at 1440x1920 resolution. Use a 3:4 canvas.'
    )
    assert len(body['images']) == len(colors)
    for entry, color in zip(body['images'], colors, strict=True):
        header, _, encoded = entry['image_url'].partition(',')
        assert header == 'data:image/jpeg;base64'
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
            assert image.size == (900, 900)
            assert image.getpixel((450, 450)) == pytest.approx(color, abs=5)
    with Image.open(result.output_path) as image:
        assert image.size == final_size


async def test_regenerating_preserves_the_previous_candidate_file(tmp_path):
    out = tmp_path / 'out'
    primary = _jpeg_bytes(900, 900, (180, 70, 60))
    replacement = _jpeg_bytes(900, 900, (60, 180, 90))

    async def generate(source, color):
        async def from_model(**_kwargs):
            return _jpeg_bytes(1086, 1448, color)

        async def fake_brief(*_args, **_kwargs):
            return 'Recompose the product into a 3:4 frame.'

        return await generate_ai_3_4_image(
            source, ITEM_1, output_dir=out, ai_mode='full_image',
            generate_image_fn=from_model, brief_fn=fake_brief,
        )

    old = await generate(primary, (180, 70, 60))
    approved_bytes = old.output_path.read_bytes()
    new = await generate(replacement, (60, 180, 90))

    assert old.filename == new.filename
    assert old.output_path != new.output_path
    assert old.output_path.read_bytes() == approved_bytes
    assert new.output_path.read_bytes() != approved_bytes


def test_plan_generation_slots_supports_reference_slots_and_square_target():
    sources = [f'https://example.com/s{i}.jpg' for i in range(1, 5)]
    occ = [
        SlotOccupancy(
            slot_index=i,
            occupied=i <= 4,
            url=f'https://example.com/p{i}.jpg' if i <= 4 else None,
        )
        for i in range(1, 6)
    ]
    assert plan_generation_slots(
        sources,
        occ,
        max_candidates=5,
        target_slots=[5],
        reference_slots=[1, 2, 3, 4],
        target_aspect='1:1',
    ) == [5]
    assert plan_generation_slots(
        sources,
        occ,
        max_candidates=5,
        target_slots=[5],
        reference_slots=[1, 2, 3, 4],
        target_aspect='3:4',
    ) == [5]
    with pytest.raises(ValueError, match='1:1'):
        plan_generation_slots(
            sources,
            occ,
            max_candidates=5,
            target_slots=[2],
            reference_slots=[1, 3],
            target_aspect='1:1',
        )


def test_square_generation_with_missing_source_requires_a_valid_reference():
    sources = [f'{CDN_BASE}/source-{index}.jpg' for index in range(1, 5)]
    for borrowed in (None, {5: 9}):
        with pytest.raises(ValueError, match='1:1 reference image'):
            plan_generation_slots(
                sources,
                None,
                max_candidates=5,
                target_slots=[5],
                inherited_borrow_sources=borrowed,
                target_aspect='1:1',
            )


def test_check_image_bytes_validates_square_aspect():
    sq_ok = check_image_bytes(
        _jpeg_bytes(800, 800, (100, 150, 200)),
        filename='1_100000000123_5_1x1_ai.jpg',
        expected_aspect=ImageAspect.SQUARE,
    )
    assert sq_ok.ok, sq_ok.reasons
    assert sq_ok.aspect is ImageAspect.SQUARE

    pt_rejected = check_image_bytes(
        _jpeg_bytes(750, 1000, (100, 150, 200)),
        filename='1_100000000123_5_1x1_ai.jpg',
        expected_aspect=ImageAspect.SQUARE,
    )
    assert not pt_rejected.ok
    assert 'wrong_aspect_ratio' in pt_rejected.reasons


@pytest.mark.asyncio
async def test_vision_reviewer_sends_all_reference_images(tmp_path: Path):
    ref_paths = []
    for i in range(4):
        p = tmp_path / f'ref_{i}.jpg'
        p.write_bytes(_jpeg_bytes(800, 800, (50 * i + 20, 100, 150)))
        ref_paths.append(str(p))
    cand_path = tmp_path / 'cand.jpg'
    cand_path.write_bytes(_jpeg_bytes(800, 800, (110, 130, 170)))

    seen_bodies: list[dict] = []

    class FakeClient:
        async def post(self, _url, *, headers, json):
            seen_bodies.append(json)
            return httpx.Response(
                200,
                json={
                    'usage': {'prompt_tokens': 4200},
                    'choices': [
                        {
                            'message': {
                                'content': (
                                    '{"verdict":"pass",'
                                    '"original_subject":"测试商品",'
                                    '"candidate_subject":"测试商品",'
                                    '"subject_same":true,'
                                    '"original_text":[],'
                                    '"candidate_text":[],'
                                    '"text_same":true,'
                                    '"added_elements":[],'
                                    '"corrupted_original_text":[],'
                                    '"reasons":[],'
                                    '"checks":{"subject_intact":true,"same_product":true,'
                                    '"appearance_consistent":true,"text_matches_original":true,'
                                    '"no_extra_items":true,"no_prohibited_overlay":true,'
                                    '"no_artifacts":true}}'
                                )
                            }
                        }
                    ],
                },
            )

    reviewer = MagpieVisionReviewer(
        api_key='sk-test',
        base_url='https://magpie.example.com',
        client=FakeClient(),
    )
    outcome = await reviewer.inspect(
        VisionReviewInput(
            item_id='100000000123',
            title='测试商品',
            candidate_image_path=str(cand_path),
            reference_images=tuple(ref_paths),
            slot_index=5,
            generation_method='ai',
            target_aspect='1:1',
        )
    )
    assert outcome.verdict.value == 'pass', outcome.reasons
    content = seen_bodies[0]['messages'][0]['content']
    image_parts = [p for p in content if p.get('type') == 'image_url']
    assert len(image_parts) == 5


@pytest.mark.asyncio
async def test_http_writeback_writes_slot5_square_and_portrait_with_readback(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        qn,
        'upload_gate',
        UploadGate(
            min_interval_s=0,
            challenge_cooldown_s=0,
            failure_cooldown_s=0,
            sleep=_no_sleep,
        ),
    )
    sq_file = tmp_path / '1_100000000001_5_1x1_ai.jpg'
    sq_file.write_bytes(_jpeg_bytes(1440, 1440, (120, 160, 190)))
    pt_file = tmp_path / '1_100000000001_5_ai.jpg'
    pt_file.write_bytes(_jpeg_bytes(1440, 1920, (120, 190, 160)))

    item_id = '100000000001'
    cookies = {
        '_m_h5_tk': 'demo_9999999999999',
        '_m_h5_tk_enc': 'fixture',
        'cookie2': 'fixture',
    }
    base_square = [
        {'url': f'//img.alicdn.com/imgextra/sq{i}.jpg', 'pix': '1000x1000'}
        for i in range(1, 5)
    ]
    base_portrait = [
        {'url': f'//img.alicdn.com/imgextra/pt{i}.jpg', 'pix': '750x1000'}
        for i in range(1, 5)
    ]
    state = {'square': list(base_square), 'portrait': list(base_portrait)}
    published_columns: list[dict] = []

    def envelope(result: dict) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                'api': 'mtop.taobao.sell.pc.manage.async',
                'v': '1.0',
                'ret': ['SUCCESS::调用成功'],
                'data': {'result': json.dumps(result)},
            },
        )

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if 'stream-upload.taobao.com' in url:
            body_text = request.content.decode('latin-1', errors='ignore')
            is_sq = '1x1' in body_text
            return httpx.Response(
                200,
                json={
                    'success': True,
                    'status': 0,
                    'object': {
                        'fileId': '200000000005' if is_sq else '200000000006',
                        'folderId': '0',
                        'url': (
                            'https://img.alicdn.com/imgextra/new_sq5.jpg'
                            if is_sq
                            else 'https://img.alicdn.com/imgextra/new_pt5.jpg'
                        ),
                        'fileName': 'sq5.jpg' if is_sq else 'pt5.jpg',
                        'size': '120000',
                        'pix': '800x800' if is_sq else '750x1000',
                    },
                },
            )
        form = parse_qs(request.content.decode())
        outer = json.loads(form['data'][0])
        if (
            'publish' in outer['url']
            or 'batchSubmit' in outer['url']
            or outer['url'] == qn.PUBLISH_PATH
        ):
            jb = json.loads(outer['jsonBody'])
            col = jb['columnsData'][0]
            published_columns.append(col)
            state['square'] = list(col['images']['value'])
            state['portrait'] = [
                slot
                for slot in col['threeToFourImages']['value']
                if slot.get('url')
            ]
            return envelope({
                'success': True,
                'msg': {'text': '商品主图修改成功！'},
            })
        return envelope({
            'success': True,
            'data': {
                'table': {
                    'dataSource': [
                        {
                            'itemId': item_id,
                            'images': {'value': state['square']},
                            'threeToFourImages': {'value': state['portrait']},
                        }
                    ]
                }
            },
        })

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    ) as client:
        transport = qn.HttpQianniuWritebackTransport(
            cookies_provider=AsyncMock(return_value=cookies),
            client=client,
        )
        targets = (
            WritebackSlotTarget(
                slot_index=5,
                candidate_id='cand-sq-5',
                image_path=str(sq_file),
                filename=sq_file.name,
                source_index=0,
                target_aspect='1:1',
            ),
            WritebackSlotTarget(
                slot_index=5,
                candidate_id='cand-pt-5',
                image_path=str(pt_file),
                filename=pt_file.name,
                source_index=0,
                target_aspect='3:4',
            ),
        )
        req = WritebackRequest(
            store_id='store-1',
            store_name='demo-store',
            item_id=item_id,
            candidate_id='cand-pt-5',
            candidate_image_path=str(pt_file),
            state=ItemStateSnapshot(
                status=WorkbenchItemStatus.PENDING_WRITEBACK,
                human_decision=HumanDecision.APPROVE,
            ),
            slot_targets=targets,
        )
        contract = WritebackContract(http_transport=transport)
        outcome = await transport.execute(req, contract, targets)
        state['square'] = list(base_square)
        rechecked = await transport.readback(
            replace(req, state=outcome.state),
            contract,
            outcome.expected_slots,
            outcome.before_snapshot,
        )

    assert outcome.resolution is GateResolution.RESOLVED, outcome.error
    assert rechecked.readback_status is ReadbackStatus.MISMATCH
    assert [
        (row.target_aspect, row.slot_index, row.matched)
        for row in rechecked.per_slot
    ] == [
        ('3:4', 5, True),
        ('1:1', 5, False),
    ]
    assert outcome.readback_status is ReadbackStatus.MATCHED
    assert [
        (row['target_aspect'], row['slot_index'], row['matched'])
        for row in (
            SlotReadbackOut.model_validate(evidence.model_dump()).model_dump()
            for evidence in rechecked.per_slot
        )
    ] == [('3:4', 5, True), ('1:1', 5, False)]
    assert len(published_columns) == 1
    assert len(published_columns[0]['images']['value']) == 5
    assert published_columns[0]['images']['value'][4]['url'] == (
        'https://img.alicdn.com/imgextra/new_sq5.jpg'
    )
    assert published_columns[0]['images']['value'][4]['pix'] == '800x800'
    assert published_columns[0]['threeToFourImages']['value'][4]['url'] == (
        'https://img.alicdn.com/imgextra/new_pt5.jpg'
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('auto_retry_square', 'via_task_mcp'),
    [(False, False), (True, False), (False, True)],
)
async def test_routes_slot5_square_and_portrait_multiref_coexist_in_db_and_plan(
    authenticated_client,
    async_db_session,
    tmp_path: Path,
    monkeypatch,
    auto_retry_square,
    via_task_mcp,
):
    monkeypatch.setattr(orchestrator, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setattr('app.main_3_4.repository.VIBE_SELLER_DIR', tmp_path)

    store = await mk_store(async_db_session, name='acme-multiref')
    urls = [f'{CDN_BASE}/src_{i}.jpg' for i in range(1, 5)]
    occ = [
        {
            'slot_index': i,
            'occupied': i <= 4,
            'url': f'{CDN_BASE}/pt_{i}.jpg' if i <= 4 else None,
        }
        for i in range(1, 6)
    ]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    item.slot_occupancy = json.dumps(occ)
    await async_db_session.commit()
    fetcher = FakeFetcher({
        u: _jpeg_bytes(900, 900, (40 * i + 20, 120, 180))
        for i, u in enumerate(urls, start=1)
    })
    gen_calls: list[dict] = []

    async def fake_vision_generate(**kwargs):
        gen_calls.append({
            'aspect_ratio': kwargs.get('aspect_ratio'),
            'ref_count': len(kwargs.get('reference_images') or []),
        })
        if kwargs.get('aspect_ratio') == '1:1':
            return _jpeg_bytes(1024, 1024, (120, 150, 210))
        return _jpeg_bytes(1086, 1448, (120, 210, 150))

    monkeypatch.setattr(vision, 'generate_image', fake_vision_generate)
    monkeypatch.setattr(
        vision, 'resolve_request_model', lambda _p, m: m or 'mock/model'
    )

    async def _stub_brief(*_args, **_kwargs):
        return 'Recompose the product into the requested aspect ratio.'

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', _stub_brief
    )

    pass_out = VisionReviewOutcome(
        verdict=AIOutcome.PASS,
        checks=(VisionCheckItem(key='subject_intact', passed=True),),
    )

    class RecordingReviewer(FakeReviewer):
        def __init__(self, outcomes):
            super().__init__(outcomes)
            self.inputs = []

        async def inspect(self, review_input):
            self.inputs.append(review_input)
            return await super().inspect(review_input)

    outcomes = [pass_out, pass_out]
    if auto_retry_square:
        outcomes.insert(
            0,
            VisionReviewOutcome(
                verdict=AIOutcome.REJECT,
                reasons=('fixture rejects first square',),
            ),
        )
    reviewer = RecordingReviewer(outcomes)
    base = f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}'
    if via_task_mcp:
        assistant = User(id=AI_BOT_USER_ID, username='ai_bot',
                         password_hash='', role=AI_BOT_ROLE, is_active=True)
        task = Task(id='square-task', title='方图候选', store_id=store.id,
                    created_by=assistant.id, status=TaskStatus.RUNNING)
        async_db_session.add_all([assistant, task])
        await async_db_session.commit()
        monkeypatch.setitem(mcp_server._config, 'task_id', task.id)
        headers = {'Cookie': 'auth_token=' + create_token(assistant.id, assistant.role)}

        async def call_api(method, path, body=None, **_kwargs):
            response = await authenticated_client.request(
                method, path, headers=headers, json=body,
            )
            return response.json()

        monkeypatch.setattr(mcp_server, 'call_api', call_api)

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        options = {
            'slot_indices': [5],
            'reference_slots': [1, 2, 3, 4],
            'target_aspect': '1:1',
            'generation_method': 'ai',
        }
        if via_task_mcp:
            result = json.loads(await mcp_server.handle_tool_call(
                'vibe_seller_taobao_workbench',
                {'action': 'generate', 'item_id': ITEM_1, 'options': options},
            ))
            assert result.get('status') == 'ai_reviewing', result
            listed = await authenticated_client.get(
                f'/api/stores/{store.id}/main-3-4/items'
            )
            assert listed.status_code == 200, listed.text
            generated = listed.json()['items'][0]
            assert generated['item_id'] == ITEM_1
        else:
            g_sq = await authenticated_client.post(f'{base}/generate', json=options)
            assert g_sq.status_code == 200, g_sq.text
            generated = g_sq.json()
        sq_slot = generated['slot_states'][4]
        assert sq_slot['square_candidate'] is not None
        assert sq_slot['square_candidate']['target_aspect'] == '1:1'
        assert sq_slot['square_candidate']['reference_images'] == urls
        sq_cid = sq_slot['square_candidate']['candidate_id']

        ar_sq = await authenticated_client.post(
            f'{base}/ai-review',
            json={'candidate_id': sq_cid, 'auto_retry': auto_retry_square},
        )
        assert ar_sq.status_code == 200, ar_sq.text
        if auto_retry_square:
            rejected = ar_sq.json()
            assert rejected['review']['verdict'] == 'reject'
            assert rejected['auto_retried'] is True
            retried_slots = rejected['item']['slot_states'][4]
            assert retried_slots['candidate'] is None
            retried_square = retried_slots['square_candidate']
            assert retried_square['candidate_id'] != sq_cid
            assert retried_square['target_aspect'] == '1:1'
            assert retried_square['reference_images'] == urls
            sq_cid = retried_square['candidate_id']
            ar_sq = await authenticated_client.post(
                f'{base}/ai-review',
                json={'candidate_id': sq_cid, 'auto_retry': False},
            )
            assert ar_sq.status_code == 200, ar_sq.text
        assert ar_sq.json()['review']['verdict'] == 'pass'
        assert ar_sq.json()['review']['deterministic']['aspect'] == '1:1'

        g_pt = await authenticated_client.post(
            f'{base}/generate',
            json={
                'slot_indices': [5],
                'reference_slots': [1, 2, 3, 4],
                'target_aspect': '3:4',
                'generation_method': 'ai',
                'ai_mode': 'full_image',
            },
        )
        assert g_pt.status_code == 200, g_pt.text
        pt_slot = g_pt.json()['slot_states'][4]
        assert pt_slot['candidate'] is not None
        assert pt_slot['candidate']['target_aspect'] == '3:4'
        assert pt_slot['square_candidate']['candidate_id'] == sq_cid
        pt_cid = pt_slot['candidate']['candidate_id']

        # A mixed item can already be in human review while a new candidate
        # has not received its own verdict yet.
        await async_db_session.refresh(item)
        before_review = item.status
        item.status = WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        await async_db_session.commit()
        premature = await authenticated_client.post(f'{base}/human-review', json={'decision': 'approve', 'candidate_id': pt_cid})
        assert premature.status_code == 409
        item.status = before_review
        await async_db_session.commit()
        ar_pt = await authenticated_client.post(
            f'{base}/ai-review', json={'candidate_id': pt_cid}
        )
        assert ar_pt.status_code == 200, ar_pt.text
        assert ar_pt.json()['review']['verdict'] == 'pass'
        # Refresh can find a square uploaded elsewhere while the dialog is open.
        original_sources = item.source_images
        item.source_images = json.dumps([*urls, f'{CDN_BASE}/now-filled.jpg'])
        await async_db_session.commit()
        stale = await authenticated_client.post(f'{base}/human-review', json={'decision': 'approve', 'candidate_ids': [sq_cid, pt_cid]})
        assert stale.status_code == 409
        item.source_images = original_sources
        await async_db_session.commit()

        hr = await authenticated_client.post(
            f'{base}/human-review',
            json={
                'decision': 'approve',
                'candidate_ids': [sq_cid, pt_cid],
            },
        )
        assert hr.status_code == 200, hr.text
        assert (
            hr.json()['status'] == WorkbenchItemStatus.PENDING_WRITEBACK.value
        )

        plan = await authenticated_client.get(f'{base}/writeback-plan')
        assert plan.status_code == 200, plan.text
        assert plan.json()['ready'] is True
        assert [
            (s['slot_index'], s['target_aspect'], s['candidate_id'])
            for s in plan.json()['slots']
        ] == [
            (5, '3:4', pt_cid),
            (5, '1:1', sq_cid),
        ]
    square_attempts = 2 if auto_retry_square else 1
    assert gen_calls == [
        *([{'aspect_ratio': '1:1', 'ref_count': 4}] * square_attempts),
        {'aspect_ratio': '3:4', 'ref_count': 4},
    ]
    assert len(reviewer.inputs) == square_attempts + 1
    assert len(reviewer.inputs[0].reference_images) == 4
    assert reviewer.inputs[0].target_aspect == '1:1'
    assert reviewer.inputs[-1].target_aspect == '3:4'
