import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from urllib.parse import parse_qs

from fastapi import FastAPI
import httpx
from PIL import Image
import pytest

from app.auth import get_current_user
from app.merchant_media import quota, video_reuse
from app.models.store import Store
from app.models.user import User
from app.open_platform import video_channel
from app.open_platform.base import Credentials
from app.open_platform.taobao_top import TaobaoClient
from app.routers import merchant_media as routes
from app.video_studio.media import resolve_ffmpeg_bin
from tests.unit.test_open_platform_video_channel import Wire, adapter_for

pytestmark = pytest.mark.unit


@pytest.fixture
def offline_api():
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_current_user] = lambda: User(role='admin')
    app.dependency_overrides[routes.get_store] = lambda: Store(
        id='example-store'
    )
    return app


def fake_top(*, seller=10001, used='800M', total='1G', remaining='224M'):
    seen = []

    def respond(request):
        form = parse_qs(request.content.decode())
        method = form['method'][0]
        seen.append(method)
        if method == 'taobao.user.seller.get':
            assert form['fields'] == ['user_id']
            return httpx.Response(
                200,
                json={
                    'user_seller_get_response': {
                        'user': {'user_id': seller},
                    }
                },
            )
        assert method == 'taobao.picture.userinfo.get'
        return httpx.Response(
            200,
            json={
                'picture_userinfo_get_response': {
                    'user_info': {
                        'used_space': used,
                        'available_space': total,
                        'remaining_space': remaining,
                        'water_mark': 'ignored',
                    },
                }
            },
        )

    return httpx.MockTransport(respond), seen


async def test_quota_route_authorizes_the_store_and_reports_threshold(
    offline_api,
    monkeypatch,
):
    wire, seen = fake_top(used='819.2M', remaining='204.8M')
    monkeypatch.setenv('MERCHANT_MEDIA_TOP_STORE_ID', 'example-store')
    monkeypatch.setenv('MERCHANT_MEDIA_TOP_SELLER_ID', '10001')
    monkeypatch.setattr(
        quota,
        'get_credentials',
        lambda _platform: Credentials(
            'example-app',
            'example-secret',
            session='example-session',
        ),
    )
    async with httpx.AsyncClient(transport=wire) as top:
        offline_api.dependency_overrides[routes.get_top_transport] = lambda: top
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=offline_api),
            base_url='http://test',
        ) as client:
            response = await client.get(
                '/api/stores/example-store/merchant-media/quota?warn_at=80',
            )
    assert response.status_code == 200, response.text
    assert response.json() == {
        'source': 'taobao.picture.userinfo.get',
        'used': '819.2M',
        'total': '1G',
        'remaining': '204.8M',
        'usage_percent': 80.0,
        'warn_at': 80,
        'status': 'warning',
    }
    assert response.headers['cache-control'] == 'no-store'
    assert seen == ['taobao.user.seller.get', 'taobao.picture.userinfo.get']


@pytest.mark.parametrize(
    ('seller', 'used', 'remaining', 'status'),
    [
        (10002, '1G', '0M', 'quota_store_mismatch'),
        (10001, '1G', '0M', 'full'),
        (10001, '2TB', '0M', 'quota_invalid'),
    ],
)
async def test_quota_does_not_guess_identity_or_units(
    seller, used, remaining, status
):
    wire, seen = fake_top(seller=seller, used=used, remaining=remaining)
    async with httpx.AsyncClient(transport=wire) as top:
        client = TaobaoClient(Credentials('app', 'secret', session='test'), top)
        if status == 'full':
            assert (await quota.read_top_quota(client, '10001', 80))[
                'status'
            ] == status
        else:
            with pytest.raises(quota.MediaError) as caught:
                await quota.read_top_quota(client, '10001', 80)
            assert caught.value.code == status
    if seller != 10001:
        assert seen == ['taobao.user.seller.get']


def make_image(*, size=(120, 60)):
    file = BytesIO()
    source = Image.new('RGB', size, 'red')
    source.paste('blue', (40, 0, size[0], size[1])) if size[0] >= 40 else None
    exif = source.getexif()
    exif[274] = 6
    source.save(file, 'PNG', exif=exif)
    return file.getvalue()


async def test_crop_route_rotates_and_center_crops_without_resizing(
    offline_api,
):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=offline_api),
        base_url='http://test',
    ) as client:
        response = await client.post(
            '/api/stores/example-store/merchant-media/crop',
            files={'file': ('local.png', make_image(), 'image/png')},
        )
        oversized = await client.post(
            '/api/stores/example-store/merchant-media/crop',
            files={'file': ('local.png', make_image(), 'image/png')},
            data={'output_width': '63'},
        )
        invalid = await client.post(
            '/api/stores/example-store/merchant-media/crop',
            files={'file': ('bad.png', b'not an image', 'image/png')},
        )
    assert response.status_code == 200, response.text
    assert response.headers['x-image-width'] == '60'
    assert response.headers['x-image-height'] == '80'
    result = Image.open(BytesIO(response.content))
    assert result.size == (60, 80)
    assert result.getpixel((0, 0))[0] > 230
    assert result.getpixel((0, 79))[2] > 230
    assert 274 not in result.getexif()
    assert oversized.status_code == 422
    assert invalid.status_code == 422


@pytest.fixture
async def sample_video(tmp_path):
    path = tmp_path / 'local.mp4'
    process = await asyncio.create_subprocess_exec(
        resolve_ffmpeg_bin(),
        '-v',
        'error',
        '-f',
        'lavfi',
        '-i',
        'color=blue:size=32x32:rate=4:duration=1',
        '-an',
        '-c:v',
        'mpeg4',
        str(path),
    )
    assert await process.wait() == 0
    return path


async def test_same_shop_digest_requires_platform_confirmation_before_reuse(
    offline_api,
    sample_video,
    tmp_path,
    monkeypatch,
):
    index = video_reuse.VideoReuseIndex(tmp_path / 'reuse.sqlite3')
    monkeypatch.setattr(video_channel, 'get_video_reuse_index', lambda: index)
    first, second = 'example-store', 'another-store'
    wire = Wire(second_hit=True)
    original = sample_video.read_bytes()
    wire.policy.slice_size = (len(original) + 1) // 2
    received = []
    active_store = first
    confirmed = True

    async def confirm(video_id):
        received.append(video_id)
        return video_reuse.VideoReuseConfirmation(
            active_store,
            video_id,
            confirmed,
        )

    adapter = replace(adapter_for(wire), confirm_reuse=confirm)

    @asynccontextmanager
    async def factory(_store, _manager):
        yield adapter

    monkeypatch.setattr(video_channel, '_adapter_factory', factory)
    receipt = await video_channel.upload_direct_video(
        sample_video,
        adapter,
        store_id=first,
    )
    assert receipt.reused is False
    assert [event[0] for event in wire.events] == [
        'init',
        'put',
        'put',
        'finalize',
        'query',
    ]
    assert b''.join(e[2] for e in wire.events if e[0] == 'put') == original
    first_transfer = wire.events.copy()
    assert (
        await video_channel.upload_direct_video(
            sample_video,
            adapter,
            store_id=first,
        )
    ).reused
    assert wire.events == first_transfer

    renamed = tmp_path / 'renamed.mp4'
    renamed.write_bytes(original)
    digest = video_reuse.hash_file(renamed)
    assert await video_channel.check_direct_video_reuse(
        second, digest, adapter
    ) == {
        'status': 'miss',
        'video_id': None,
    }
    assert await video_channel.check_direct_video_reuse(
        first, '0' * 64, adapter
    ) == {
        'status': 'miss',
        'video_id': None,
    }
    active_store = second
    assert (
        await video_channel.check_direct_video_reuse(first, digest, adapter)
    )['status'] == 'unconfirmed'
    active_store = first
    confirmed = False
    assert (
        await video_channel.check_direct_video_reuse(first, digest, adapter)
    )['status'] == 'unconfirmed'
    with pytest.raises(video_channel.VideoStudioError) as caught:
        await video_channel.upload_direct_video(
            renamed, adapter, store_id=first
        )
    assert caught.value.code == 'DIRECT_VIDEO_REUSE_UNCONFIRMED'
    assert wire.events == first_transfer
    confirmed = True
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=offline_api),
        base_url='http://test',
    ) as client:
        response = await client.post(
            '/api/stores/example-store/merchant-media/video/reuse-check',
            files={'file': ('renamed.mp4', renamed.read_bytes(), 'video/mp4')},
        )
    assert response.status_code == 200, response.text
    assert response.json() == {'status': 'reused', 'video_id': receipt.video_id}
    assert received == [receipt.video_id] * 6


async def test_unbound_quota_does_not_load_any_top_configuration(
    offline_api,
    monkeypatch,
):
    monkeypatch.setenv('MERCHANT_MEDIA_TOP_STORE_ID', 'another-store')
    monkeypatch.setenv('MERCHANT_MEDIA_TOP_SELLER_ID', '10001')

    def unexpected_config(*_args):
        pytest.fail('unbound quota query touched TOP configuration')

    monkeypatch.setattr(quota, 'get_credentials', unexpected_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=offline_api),
        base_url='http://test',
    ) as client:
        result = await client.get(
            '/api/stores/example-store/merchant-media/quota'
        )
    assert result.status_code == 503
    assert result.json()['detail']['code'] == 'quota_unconfigured'


async def test_crop_keeps_transparency_and_scales_down_to_exact_ratio(
    offline_api,
):
    source = BytesIO()
    Image.new('RGBA', (45, 69), (0, 255, 0, 80)).save(source, 'PNG')
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=offline_api),
        base_url='http://test',
    ) as client:
        result = await client.post(
            '/api/stores/example-store/merchant-media/crop',
            data={'output_width': '15'},
            files={'file': ('transparent.png', source.getvalue(), 'image/png')},
        )
    assert result.status_code == 200
    assert result.headers['content-type'] == 'image/png'
    with Image.open(BytesIO(result.content)) as img:
        assert img.size == (15, 20)
        assert img.getpixel((0, 0))[-1] == 80
