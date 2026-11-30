"""Image rehosting for the local Qianniu publish channel.

Every picture the collected item references is re-uploaded into the
destination store's picture space before the native body is built, so the
submitted URLs belong to the target store rather than the source listing.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

from app.main_3_4.http_qianniu import UploadedImage
from app.taobao_publish import submit_endpoints
from app.taobao_publish.models import PictureType
from app.taobao_publish.payload_dto import GoodsState

PictureUpload = UploadedImage | str
PictureUploader = Callable[..., Awaitable[PictureUpload | None]]


@dataclass(frozen=True)
class PictureTransfer:
    picture_type: PictureType
    position: int
    source_path: str
    source_url: str
    uploaded: PictureUpload | None

    def to_record(self) -> dict[str, Any]:
        uploaded = self.uploaded
        if isinstance(uploaded, UploadedImage):
            receipt = {key: value for key, value in asdict(uploaded).items() if value is not None}
        else:
            receipt = {'url': uploaded} if uploaded else None
        return {
            'picture_type': self.picture_type.value,
            'position': self.position,
            'source_path': self.source_path,
            'source_url': self.source_url,
            'uploaded': receipt,
        }


def recorded_picture(receipt: Any) -> PictureUpload | None:
    if not isinstance(receipt, Mapping):
        return None
    url = receipt.get('url')
    if not isinstance(url, str) or not submit_endpoints.is_image_url(url):
        return None
    if receipt.keys() == {'url'}:
        return url
    try:
        return UploadedImage(**receipt)
    except TypeError:
        return None


@dataclass(frozen=True)
class RehostedState:
    state: GoodsState
    square: tuple[PictureUpload, ...] = ()
    portrait: tuple[PictureUpload, ...] = ()
    failures: tuple[str, ...] = ()
    transfers: tuple[PictureTransfer, ...] = ()


def picture_url(picture: PictureUpload) -> str:
    return picture.url if isinstance(picture, UploadedImage) else picture


def image_location(url: str) -> str:
    """A loggable location for a picture URL, without query or fragment."""
    if not submit_endpoints.is_image_url(url):
        return '（无效图片地址）'
    parsed = urlsplit('https:' + url if url.startswith('//') else url)
    return parsed._replace(query='', fragment='').geturl()


async def upload_picture(
    uploader: PictureUploader | None,
    url: str,
    picture_type: PictureType,
    item_id: str | None = None,
) -> PictureUpload | None:
    """Rehost a picture and keep its receipt when the uploader supplies one."""
    if uploader is None or not submit_endpoints.is_image_url(url):
        return None
    normalized = 'https:' + url if url.startswith('//') else url
    try:
        hosted = await uploader(
            normalized, picture_type=picture_type, item_id=item_id
        )
    except Exception:
        return None
    if isinstance(
        hosted, (UploadedImage, str)
    ) and submit_endpoints.is_image_url(picture_url(hosted)):
        return hosted
    return None


async def rehost_state(
    state: GoodsState, uploader: PictureUploader
) -> RehostedState:
    failures: list[str] = []
    transfers: list[PictureTransfer] = []
    positions: Counter[PictureType] = Counter()
    cache: dict[tuple[str, PictureType], PictureUpload | None] = {}

    async def one(url: str, kind: PictureType, path: str) -> PictureUpload | None:
        key = (url, kind)
        if key not in cache:
            hosted = await upload_picture(uploader, url, kind)
            if hosted is None:
                failures.append(f'图片转存失败：{kind} {image_location(url)}')
            cache[key] = hosted
        positions[kind] += 1
        transfers.append(PictureTransfer(kind, positions[kind], path, url, cache[key]))
        return cache[key]

    square = [
        await one(url, PictureType.MAIN_1_1, f'mainImage[{index}]')
        for index, url in enumerate(state.mainImage)
    ]
    portrait = [
        await one(url, PictureType.MAIN_3_4, f'threeToFourImage[{index}]')
        for index, url in enumerate(state.threeToFourImage)
    ]
    props, sku = deepcopy((state.saleProp, state.sku))
    for prop_index, prop in enumerate(props):
        for value_index, value in enumerate(prop.get('value') or ()):
            if isinstance(value, dict) and isinstance(value.get('image'), str) and value['image']:
                path = f'saleProp[{prop_index}].value[{value_index}].image'
                hosted = await one(value['image'], PictureType.COLOR, path)
                if hosted is not None:
                    value['image'] = picture_url(hosted)
    for index, row in enumerate(sku):
        if isinstance(row.get('image'), str) and row['image']:
            hosted = await one(row['image'], PictureType.SKU, f'sku[{index}].image')
            if hosted is not None:
                row['image'] = picture_url(hosted)
    if failures:
        return RehostedState(state, failures=tuple(failures), transfers=tuple(transfers))
    square_receipts = tuple(pic for pic in square if pic is not None)
    portrait_receipts = tuple(pic for pic in portrait if pic is not None)
    return RehostedState(
        state.model_copy(
            update={
                'mainImage': [picture_url(pic) for pic in square_receipts],
                'threeToFourImage': [
                    picture_url(pic) for pic in portrait_receipts
                ],
                'saleProp': props,
                'sku': sku,
            }
        ),
        square_receipts,
        portrait_receipts,
        transfers=tuple(transfers),
    )
