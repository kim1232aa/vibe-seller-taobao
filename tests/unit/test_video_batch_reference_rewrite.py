"""A reference-driven batch carries the source shots into the product script."""

import io
import json

import httpx
from PIL import Image
import pytest

from app.video_studio import VideoStudioError, reverse_service, service, storage
from app.video_studio.batch_models import BatchItem, BatchJob, BatchStep
from app.video_studio.batch_pipeline import BatchPipelineAdapter
from app.video_studio.batch_store import BatchStore
from app.video_studio.schemas import (
    CreateProjectRequest,
    StoryboardShot,
    UpdateScriptRequest,
)
from tests.unit.test_video_reverse import make_video
from tests.unit.video_reverse_fixtures import stage1_payload, stage2_payload

pytestmark = pytest.mark.unit


@pytest.fixture
def setup_batch(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setenv('VIBE_HOME', str(home))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('VIDEO_STUDIO_REVERSE_STAGE1', raising=False)
    project = storage.create_project_sync(
        CreateProjectRequest(title='acme 收纳盒')
    )
    src = make_video(home / 'stores' / 'acme' / 'reference.mp4', audio=False)
    img = io.BytesIO()
    Image.new('RGB', (30, 40), 'teal').save(img, format='PNG')
    _, asset = storage.store_project_asset_sync(
        project.id,
        raw_bytes=img.getvalue(),
        width=30,
        height=40,
        ext='png',
        source_type='upload',
        source_name='widget.png',
    )
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )
    item = BatchItem(
        url='https://item.taobao.com/item.htm?id=100000000001',
        project_id=project.id,
    )
    job = BatchJob(
        id='batch_11223344',
        items=[item],
        reference_video_path=str(src),
        reverse_reference=True,
    )
    return item, job, asset, tmp_path


async def test_batch_reads_reference_rewrites_and_resumes_without_resubmission(
    setup_batch,
):
    item, job, asset, tmp = setup_batch
    calls = []
    replies = iter([stage1_payload(), stage2_payload()])

    def gateway(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                next(replies), ensure_ascii=False
                            ),
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(gateway)
    ) as client:
        adapter = BatchPipelineAdapter(
            upload_dir=tmp,
            store=BatchStore(tmp / 'batch.json'),
            gateway_client=client,
        )
        await adapter.step_stage1(BatchStep.STAGE1, item, job)
        state = await reverse_service.get_state(item.project_id)
        assert state.stage1 is not None
        assert [f.timestamp_sec for f in state.stage1.frames] == [1.0, 4.0]
        await adapter.step_stage2(BatchStep.STAGE2, item, job)
        await adapter.step_stage3(BatchStep.STAGE3, item, job)
        confirmed = storage.get_project_sync(
            item.project_id
        ).confirmations.script
        await adapter.step_stage3(BatchStep.STAGE3, item, job)
        assert (
            storage.get_project_sync(item.project_id).confirmations.script
            == confirmed
        )

    assert len(calls) == 2
    rewrite_input = calls[1]['messages'][0]['content']
    assert 'Mira esto.' in rewrite_input[0]['text']
    assert 'acme 收纳盒' in rewrite_input[0]['text']
    assert any(p['type'] == 'image_url' for p in rewrite_input)
    project = storage.get_project_sync(item.project_id)
    assert [(s.start_sec, s.end_sec) for s in project.script.shots] == [
        (0, 3),
        (3, 6),
    ]
    assert project.script.shots[1].image_asset_id == asset.asset_id
    assert '手部拿起收纳盒' in project.script.shots[0].visual_prompt
    assert project.script.shots[0].spoken_line == '看看这个收纳盒。'
    assert project.confirmations.output.confirmed is False


async def test_missing_reference_analysis_does_not_become_generic_script(
    setup_batch,
):
    item, job, _, tmp = setup_batch

    def no_gateway_request(_request):
        pytest.fail('A missing reference must stop before model dispatch')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(no_gateway_request)
    ) as client:
        adapter = BatchPipelineAdapter(
            upload_dir=tmp,
            store=BatchStore(tmp / 'batch.json'),
            gateway_client=client,
        )
        await adapter.step_stage2(BatchStep.STAGE2, item, job)
        with pytest.raises(VideoStudioError) as err:
            await adapter.step_stage3(BatchStep.STAGE3, item, job)
    assert err.value.code == 'REVERSE_REQUIRED'
    assert storage.get_project_sync(item.project_id).script.shots == []


async def test_reference_batch_generates_new_grid_from_all_selected_product_views(
    setup_batch, monkeypatch
):
    item, job, front, tmp = setup_batch
    side = io.BytesIO()
    Image.new('RGB', (30, 40), 'orange').save(side, format='PNG')
    _, side_asset = storage.store_project_asset_sync(
        item.project_id,
        raw_bytes=side.getvalue(),
        width=30,
        height=40,
        ext='png',
        source_type='upload',
        source_name='side.png',
    )
    await service.update_script_for_project(
        item.project_id,
        UpdateScriptRequest(
            shots=[
                StoryboardShot(
                    shot_id='S1',
                    shot_index=1,
                    duration_sec=3,
                    image_asset_id=front.asset_id,
                    visual_prompt='Open the lid',
                ),
                StoryboardShot(
                    shot_id='S2',
                    shot_index=2,
                    duration_sec=3,
                    image_asset_id=front.asset_id,
                    visual_prompt='Show the compartments',
                ),
            ]
        ),
    )
    grid = io.BytesIO()
    Image.new('RGB', (90, 120), 'green').save(grid, format='PNG')
    requests = []

    async def image_gateway(**kwargs):
        requests.append(kwargs)
        return grid.getvalue(), 90, 120, 'png', 'acme/image'

    monkeypatch.setattr(
        'app.video_studio.grid_service.generate_studio_image', image_gateway
    )
    adapter = BatchPipelineAdapter(
        upload_dir=tmp, store=BatchStore(tmp / 'batch.json')
    )
    await adapter.step_stage2(BatchStep.STAGE2, item, job)
    await adapter.step_stage4(BatchStep.STAGE4, item, job)
    await adapter.step_stage4(BatchStep.STAGE4, item, job)
    result = storage.get_project_sync(item.project_id)
    assert result.grid.generation_mode == 'ai_gateway'
    assert len(requests) == 1
    request = requests[0]
    assert [path.name for path in request['reference_paths']] == [
        front.filename,
        side_asset.filename,
    ]
    assert (
        'Open the lid' in request['prompt']
        and 'Show the compartments' in request['prompt']
    )
    assert (
        storage.resolve_project_file_sync(
            result.id, result.grid.image_rel_path
        ).read_bytes()
        == grid.getvalue()
    )
