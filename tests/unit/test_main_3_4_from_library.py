import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from app.image_library.paths import LibraryPaths, get_library_paths
from app.main import app
from app.models.main_3_4 import Main34Candidate
from tests.unit import test_main_3_4_upload_slot as upload_tests
from tests.unit.test_main_3_4_upload_slot import ws_dir as ws_dir

pytestmark = pytest.mark.unit


@pytest.fixture
async def gallery(async_db_session, ws_dir):
    paths = LibraryPaths(
        home=ws_dir,
        data=ws_dir / 'data',
        downloads=ws_dir / 'downloads',
        materials=ws_dir / 'material_center',
        buyershow=ws_dir / 'buyershow',
    )
    store = await upload_tests._seed_store(async_db_session, name='acme')
    other_store = await upload_tests._seed_store(
        async_db_session, name='example'
    )
    target = await upload_tests._seed_item(async_db_session, store.id)
    other_item = await upload_tests._seed_item(
        async_db_session, store.id, item_id='widget-007'
    )
    foreign = await upload_tests._seed_item(async_db_session, other_store.id)
    payload = upload_tests._make_rich_image_bytes(900, 1200, fmt='PNG')
    for record_id, item, slug, size, date in (
        ('same-product', target, 'acme', (900, 1200), '2025-01-01'),
        ('same-store', other_item, 'acme', (750, 1000), '2025-02-01'),
        ('foreign', foreign, 'example', (900, 1200), '2025-03-01'),
        ('foreign-file', target, 'example', (900, 1200), '2025-04-01'),
        ('square', target, 'acme', (1000, 1000), '2025-05-01'),
        ('missing', target, 'acme', None, '2025-06-01'),
    ):
        folder = ws_dir / 'main_3_4' / slug
        folder.mkdir(exist_ok=True)
        path = folder / f'{record_id}.png'
        if size:
            path.write_bytes(
                upload_tests._make_rich_image_bytes(*size, fmt='PNG')
            )
        async_db_session.add(
            Main34Candidate(
                candidate_id=record_id,
                workbench_item_id=item.id,
                store_id=item.store_id,
                item_id=item.item_id,
                image_path=str(path),
                slot_index=1
                if record_id in ('same-product', 'same-store', 'foreign')
                else 5,
                target_aspect='3:4',
                generation_method='ai',
                human_review='{"decision":"approve"}',
                created_at=date,
            )
        )
    await async_db_session.commit()
    app.dependency_overrides[get_library_paths] = lambda: paths
    try:
        yield (
            f'/api/stores/{store.id}/main-3-4/items/{target.item_id}',
            target,
            payload,
        )
    finally:
        app.dependency_overrides.pop(get_library_paths, None)


async def test_gallery_prioritizes_current_product_and_lists_usable_store_images(
    authenticated_client,
    gallery,
):
    base, _, _ = gallery
    first = await authenticated_client.get(f'{base}/library?limit=1')
    assert first.status_code == 200, first.text
    assert first.json()['total'] == 2
    (image,) = first.json()['items']
    assert image['id'] == 'main34:same-product'
    assert (image['width'], image['height']) == (900, 1200)
    assert 'image_path' not in image
    preview = await authenticated_client.get(image['thumbnail_url'])
    assert preview.status_code == 200
    assert preview.headers['content-type'] == 'image/png'
    for image_id in ('main34:foreign', 'main34:foreign-file'):
        forbidden = await authenticated_client.get(
            f'{base}/library/{image_id}/thumbnail'
        )
        assert forbidden.status_code == 404
    second = await authenticated_client.get(f'{base}/library?limit=1&offset=1')
    assert [row['id'] for row in second.json()['items']] == [
        'main34:same-store'
    ]


async def test_gallery_use_writes_original_bytes_to_the_requested_slot_only(
    authenticated_client,
    async_db_session,
    gallery,
):
    base, target, payload = gallery
    restored = await authenticated_client.post(
        f'{base}/slots/3/from-library',
        json={'image_id': 'main34:same-product'},
    )
    assert restored.status_code == 200, restored.text
    candidate = restored.json()
    assert candidate['slot_index'] == 3
    assert candidate['target_aspect'] == '3:4'
    assert candidate['generation_method'] == 'upload'
    assert candidate['reference_images'] == [
        'https://img.example.test/src_3.jpg'
    ]
    assert candidate['human_review'] is candidate['ai_review'] is None
    assert Path(candidate['image_path']).name == '1_widget-006_3.png'
    assert (
        await asyncio.to_thread(Path(candidate['image_path']).read_bytes)
        == payload
    )
    await async_db_session.refresh(target)
    assert target.status == 'pending_human_review'
    old = await async_db_session.get(Main34Candidate, 'same-product')
    assert old.slot_index == 1
    assert old.human_review == '{"decision":"approve"}'
    items = await authenticated_client.get(f'{base.split("/items/")[0]}/items')
    updated = next(
        row for row in items.json()['items'] if row['id'] == target.id
    )
    assert (
        updated['slot_states'][2]['candidate']['candidate_id']
        == candidate['candidate_id']
    )
    assert (
        updated['slot_states'][0]['candidate']['candidate_id'] == 'same-product'
    )
    assert updated['slot_states'][1]['candidate'] is None


@pytest.mark.parametrize(
    'image_id, status',
    [
        ('main34:foreign', 404),
        ('main34:foreign-file', 404),
        ('main34:square', 400),
        ('main34:missing', 404),
        ('../foreign.png', 404),
    ],
)
async def test_gallery_use_refuses_inaccessible_or_invalid_images(
    authenticated_client,
    async_db_session,
    gallery,
    image_id,
    status,
):
    base, item, _ = gallery
    refused = await authenticated_client.post(
        f'{base}/slots/2/from-library',
        json={'image_id': image_id},
    )
    assert refused.status_code == status, refused.text
    await async_db_session.refresh(item)
    assert item.status == 'missing_3_4'
    assert (
        await async_db_session.scalar(
            select(Main34Candidate).where(
                Main34Candidate.workbench_item_id == item.id,
                Main34Candidate.slot_index == 2,
            )
        )
        is None
    )


async def test_gallery_use_refuses_large_files_and_path_fields(
    authenticated_client,
    gallery,
    ws_dir,
):
    base, _, _ = gallery
    url = f'{base}/slots/2/from-library'
    supplied_path = await authenticated_client.post(
        url,
        json={
            'image_id': 'main34:same-product',
            'image_path': 'example.png',
        },
    )
    assert supplied_path.status_code == 422, supplied_path.text
    with (ws_dir / 'main_3_4' / 'acme' / 'same-product.png').open('ab') as file:
        file.truncate(20 * 1024 * 1024 + 1)
    too_large = await authenticated_client.post(
        url,
        json={'image_id': 'main34:same-product'},
    )
    assert too_large.status_code == 413, too_large.text
