from __future__ import annotations

import base64
import io
import json
import zipfile

import httpx
from PIL import Image
import pytest

from app.video_studio import (
    VideoStudioError,
    stage6_template,
    stage7_remote,
    storage,
)
from app.video_studio.schemas import CreateProjectRequest, StoryboardShot
from app.video_studio.workflow_schemas import (
    CharacterProfile,
    Stage6ReferenceOrderItem,
    Stage6ShotPromptItem,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def reference_project(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    project = storage.create_project_sync(
        CreateProjectRequest(title='acme 收纳盒', aspect_ratio='9:16')
    )
    assets = []
    for name, color in (
        ('front.png', (200, 20, 20)),
        ('back.png', (20, 20, 200)),
    ):
        image = io.BytesIO()
        Image.new('RGB', (30, 40), color).save(image, format='PNG')
        _, asset = storage.store_project_asset_sync(
            project.id,
            raw_bytes=image.getvalue(),
            width=30,
            height=40,
            ext='png',
            source_type='upload',
            source_name=name,
        )
        assets.append(asset)
    for rel_path, color in (
        ('stage4/grid/grid-frame.png', (210, 200, 20)),
        ('characters/presenter.png', (20, 200, 30)),
    ):
        image = io.BytesIO()
        Image.new('RGB', (30, 40), color).save(image, format='PNG')
        storage.write_bytes_atomic_sync(
            storage.project_dir(project.id) / rel_path, image.getvalue()
        )
    return storage.update_project_sync(
        project.id,
        lambda current: current.model_copy(
            update={
                'grid': current.grid.model_copy(
                    update={'image_rel_path': 'stage4/grid/grid-frame.png'}
                ),
                'characters': current.characters.model_copy(
                    update={
                        'characters': [
                            CharacterProfile(
                                char_id='presenter',
                                name='演示角色',
                                sheet_rel_path='characters/presenter.png',
                                source_origin='synthetic_ai',
                            )
                        ]
                    }
                ),
                'script': current.script.model_copy(
                    update={
                        'shots': [
                            StoryboardShot(
                                shot_id='S1',
                                shot_index=1,
                                image_asset_id=assets[1].asset_id,
                                visual_prompt='Presenter opens the box',
                            )
                        ]
                    }
                ),
            }
        ),
    )


def test_template_numbers_and_archive_follow_original_reference_order(
    reference_project,
):
    project = stage6_template.build_and_save_stage6_template_sync(
        reference_project
    )
    template = project.stage6_template
    assert [item.group for item in template.reference_order] == [
        'character', 'grid', 'product', 'product'
    ]
    assert [item.order for item in template.reference_order] == [1, 2, 3, 4]
    assert template.shot_prompts[0].ref_order == (
        '#02(九宫格) + #04(商品图) + #01(角色板)'
    )
    with zipfile.ZipFile(
        storage.project_dir(project.id) / template.pack_zip_rel_path
    ) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert [item['group'] for item in manifest['reference_order']] == [
            'character', 'grid', 'product', 'product'
        ]
        assert manifest['shot_prompts'][0]['ref_order'] == (
            '#02(九宫格) + #04(商品图) + #01(角色板)'
        )
        first_image = archive.read(
            manifest['reference_order'][0]['archive_path']
        )
        with Image.open(io.BytesIO(first_image)) as image:
            assert image.getpixel((0, 0)) == (20, 200, 30)


def _legacy_template(project):
    product = project.assets[0]
    references = [
        Stage6ReferenceOrderItem(
            order=2,
            group='product',
            group_label='商品',
            label='front',
            rel_path=product.rel_path,
            archive_path='products/front.png',
        ),
        Stage6ReferenceOrderItem(
            order=3,
            group='character',
            group_label='角色',
            label='presenter',
            rel_path='characters/presenter.png',
            archive_path='characters/presenter.png',
        ),
        Stage6ReferenceOrderItem(
            order=1,
            group='grid',
            group_label='九宫格',
            label='grid',
            rel_path='stage4/grid/grid-frame.png',
            archive_path='grid/grid-frame.png',
        ),
    ]
    return project.model_copy(
        update={
            'stage6_template': project.stage6_template.model_copy(
                update={
                    'reference_order': references,
                    'constraints': [],
                    'shot_prompts': [
                        Stage6ShotPromptItem(
                            shot_id='S1',
                            prompt_en='Use #01 grid, #02 product, #03 role',
                            ref_order='#01(九宫格) + #02(商品图) + #03(角色板)',
                        )
                    ],
                }
            )
        }
    )


async def test_remote_payload_keeps_saved_reference_numbers(reference_project):
    project = _legacy_template(reference_project)
    sent = []

    def handler(request):
        if request.method == 'POST':
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={'task_id': 'binding-test'})
        if request.url.host == 'video.example.com':
            return httpx.Response(
                200,
                json={
                    'status': 'done',
                    'file_urls': ['https://cdn.example.com/out.mp4'],
                },
            )
        return httpx.Response(200, content=b'test-video-response')

    paths = stage7_remote.stage7_reference_paths(project)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        await stage7_remote.run_remote_video(
            project.id,
            config=stage7_remote.RemoteVideoConfig(
                base_url='https://video.example.com', api_key='k-test'
            ),
            model='seedance-2.5',
            prompt=stage7_remote.compose_stage7_prompt(project),
            ratio='9:16',
            duration='5',
            reference_paths=paths,
            client=client,
        )
    assert sent[0]['prompt'] == 'Use #01 grid, #02 product, #03 role'
    colors = []
    for data_url in sent[0]['images']:
        raw = base64.b64decode(data_url.split(',', 1)[1])
        with Image.open(io.BytesIO(raw)) as image:
            colors.append(image.getpixel((0, 0)))
    assert len(colors) == 3
    for actual, expected in zip(
        colors, [(210, 200, 20), (200, 20, 20), (20, 200, 30)], strict=True
    ):
        assert actual == pytest.approx(expected, abs=3)
    assert [item.order for item in project.stage6_template.reference_order] == [
        2, 3, 1
    ]


@pytest.mark.parametrize('mark_missing', [False, True])
def test_missing_reference_does_not_silently_shift_image_numbers(
    reference_project, mark_missing
):
    project = _legacy_template(reference_project)
    references = project.stage6_template.reference_order
    references[2] = references[2].model_copy(
        update=(
            {'exists': False}
            if mark_missing
            else {'rel_path': 'stage4/grid/missing.png'}
        )
    )
    with pytest.raises(VideoStudioError) as error:
        stage7_remote.stage7_reference_paths(project)
    assert error.value.code == 'STAGE7_INVALID'
    assert '#01' in error.value.message


def test_reference_overflow_does_not_silently_drop_numbered_images(
    reference_project,
):
    project = _legacy_template(reference_project)
    references = project.stage6_template.reference_order
    for order in range(4, 11):
        references.append(
            references[0].model_copy(update={'order': order})
        )
    with pytest.raises(VideoStudioError) as error:
        stage7_remote.stage7_reference_paths(project)
    assert error.value.code == 'STAGE7_INVALID'
    assert '10' in error.value.message and '9' in error.value.message
