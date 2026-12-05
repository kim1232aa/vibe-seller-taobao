"""Qianniu MTOP publish, item read-back, and HTTP-side verification helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from typing import Any

import httpx

from app.main_3_4.http_mtop import (
    MtopErrorKind,
    MtopResponse,
    call_mtop,
    serialize_mtop_data,
)
from app.main_3_4.http_qianniu_types import (
    API,
    MAX_SLOTS,
    PUBLISH_PATH,
    TABLE_PATH,
    Image,
    PublishResult,
    QianniuHttpError,
    _cdn,
    _pix,
)
from app.main_3_4.writeback import (
    ExpectedSlotImage,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    SlotReadbackResult,
    WritebackRequest,
)


def _envelope(path: str, data: Mapping[str, Any]) -> dict[str, str]:
    return {'url': path, 'jsonBody': serialize_mtop_data(data)}


def _square(images: Sequence[Image] | None) -> list[dict[str, Any]]:
    if not images or len(images) > MAX_SLOTS:
        raise ValueError('Existing 1:1 images.value missing or invalid')
    for image in images:
        if not isinstance(image, Mapping):
            raise ValueError(
                'Existing 1:1 images.value contains malformed data'
            )
        _cdn(image.get('url'))
    return [dict(image) for image in images]


def _optional_pix(entry: Mapping[str, Any]) -> tuple[int | None, int | None]:
    try:
        return _pix(entry.get('pix'))
    except ValueError:
        return None, None


def _pix_mismatch(want: Image, actual: Image) -> bool:
    want_pix, actual_pix = want.get('pix'), actual.get('pix')
    return (
        want_pix is not None
        and actual_pix is not None
        and want_pix != actual_pix
    )


def _portrait(images: Sequence[Image | None]) -> list[dict[str, Any]]:
    if not isinstance(images, (list, tuple)) or len(images) > MAX_SLOTS:
        raise ValueError('Invalid 3:4 slot list')
    slots = []
    for image in images:
        if image is None or image == {'url': ''}:
            slots.append({'url': ''})
            continue
        if not isinstance(image, Mapping):
            raise ValueError('Invalid 3:4 slot data')
        _cdn(image.get('url'))
        w, h = _optional_pix(image)
        if w is None or h is None:
            slots.append({**image, 'pix': None})
            continue
        if 4 * w != 3 * h:
            raise ValueError('Image pix is not 3:4')
        slots.append(dict(image))
    return slots + [{'url': ''} for _ in range(MAX_SLOTS - len(slots))]


def _result(response: MtopResponse) -> dict[str, Any]:
    if response.error_kind is not None:
        raise QianniuHttpError(
            response.error, response.error_kind, punish_url=response.punish_url
        )
    try:
        raw = response.data['result']
        result = json.loads(raw) if isinstance(raw, str) else raw
    except (KeyError, ValueError) as exc:
        raise QianniuHttpError(
            'Missing or invalid MTOP business result', MtopErrorKind.PARSE_ERROR
        ) from exc
    if not isinstance(result, dict) or result.get('success') is not True:
        raise QianniuHttpError(
            'MTOP business result did not confirm success',
            MtopErrorKind.PARSE_ERROR,
        )
    return result


async def publish_main_images(
    item_id: str,
    images_1x1: Sequence[Image] | None,
    images_3x4: Sequence[Image | None],
    cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
    allow_empty_portrait: bool = False,
) -> PublishResult:
    try:
        square = _square(images_1x1)
    except ValueError:
        return PublishResult(
            False,
            'MISSING_1X1_IMAGES',
            'Cannot verify all current 1:1 images; re-scan in Qianniu before publishing',
        )
    try:
        portrait = _portrait(images_3x4)
        if not item_id or (
            not allow_empty_portrait
            and not any(slot['url'] for slot in portrait)
        ):
            raise ValueError('Missing product or 3:4 image')
    except ValueError as exc:
        return PublishResult(False, 'INVALID_PAYLOAD', str(exc))
    columns = {
        'images': {'value': square},
        'threeToFourImages': {'value': portrait, 'isAsyncCrop': False},
        'itemId': item_id,
    }
    data = _envelope(
        PUBLISH_PATH, {'itemId': item_id, 'columnsData': [columns]}
    )
    try:
        result = _result(
            await call_mtop(API, '1.0', data, cookies, client=client)
        )
    except QianniuHttpError as exc:
        return PublishResult(
            False, exc.kind.value, str(exc), exc.kind, exc.punish_url
        )
    msg = result.get('msg')
    text = msg.get('text') if isinstance(msg, dict) else None
    return PublishResult(
        True,
        message='商品主图修改成功！' if text == '商品主图修改成功！' else '',
    )


async def read_sucai_tab_num(
    cookies: Mapping[str, str], *, client: httpx.AsyncClient | None = None
) -> MtopResponse:
    data = _envelope(
        '/taobao/manager/async.htm?optType=queryTabNum', {'tab': 'all_sucai'}
    )
    return await call_mtop(API, '1.0', data, cookies, client=client)


@dataclass(frozen=True)
class ItemImages:
    square: list[dict[str, Any]]
    portrait: list[dict[str, Any]]

    def snapshot(
        self, request: WritebackRequest, *, reloaded: bool = False
    ) -> QianniuItemSnapshot:
        square = []
        for slot, entry in enumerate(self.square, 1):
            width, height = _optional_pix(entry)
            square.append(
                MeasuredSlotImage(
                    url=_cdn(entry['url']),
                    width=width,
                    height=height,
                    slot_index=slot,
                )
            )
        images = []
        for slot, entry in enumerate(self.portrait, 1):
            if entry['url']:
                w, h = _optional_pix(entry)
                images.append(
                    MeasuredSlotImage(
                        url=_cdn(entry['url']),
                        width=w,
                        height=h,
                        slot_index=slot,
                    )
                )
        return QianniuItemSnapshot(
            store_name=request.store_name,
            item_id=request.item_id,
            images_3_4=tuple(images),
            images_1_1=tuple(square),
            empty_slot_count=MAX_SLOTS - len(images),
            reloaded=reloaded,
        )


async def read_item_images(
    item_id: str,
    cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
) -> ItemImages:
    data = _envelope(
        TABLE_PATH,
        {
            'tab': 'all_sucai',
            'pagination': {'current': 1, 'pageSize': 20},
            'filtertab': '',
            'filter': {'queryItemId': item_id},
            'table': {},
        },
    )
    result = _result(await call_mtop(API, '1.0', data, cookies, client=client))
    try:
        rows = result['data']['table']['dataSource']
        if not isinstance(rows, list):
            raise TypeError('dataSource is not a list')
        matches = [
            row
            for row in rows
            if isinstance(row, dict) and str(row.get('itemId')) == item_id
        ]
        if len(matches) != 1:
            raise ValueError('Item not found uniquely')
        row = matches[0]
        square = _square(row['images']['value'])
        portrait = row.get('threeToFourImages')
        portrait_values = (
            portrait.get('value') or [] if isinstance(portrait, Mapping) else []
        )
        return ItemImages(square, _portrait(portrait_values))
    except (KeyError, TypeError, ValueError) as exc:
        raise QianniuHttpError(
            'Cannot verify current product and its complete 1:1/3:4 images; check the bound store and re-scan',
            MtopErrorKind.PARSE_ERROR,
        ) from exc


def verify_http_readback(
    before: ItemImages,
    expected: Sequence[Image],
    after: ItemImages,
    *,
    expected_square: Sequence[Image] | None = None,
) -> str | None:
    if expected_square is None:
        if before.square != after.square:
            return '1:1 main images changed'
    else:
        if len(expected_square) != len(after.square):
            return (
                f'1:1 main image count mismatch: expected '
                f'{len(expected_square)}, got {len(after.square)}'
            )
        for slot, (want, actual) in enumerate(
            zip(expected_square, after.square, strict=True), 1
        ):
            a, b = want.get('url', ''), actual.get('url', '')
            if (bool(a) != bool(b)) or (a and _cdn(a) != _cdn(b)):
                return f'1:1 slot {slot} URL mismatch'
            if a and _pix_mismatch(want, actual):
                return f'1:1 slot {slot} pix mismatch'
    for slot, (want, actual) in enumerate(
        zip(expected, after.portrait, strict=True), 1
    ):
        a, b = want['url'], actual['url']
        if (bool(a) != bool(b)) or (a and _cdn(a) != _cdn(b)):
            return f'3:4 slot {slot} URL mismatch'
        if a and _pix_mismatch(want, actual):
            return f'3:4 slot {slot} pix mismatch'
    return None


def _square_readback(
    before: QianniuItemSnapshot | None,
    after: QianniuItemSnapshot,
    expected: Sequence[ExpectedSlotImage],
) -> tuple[tuple[SlotReadbackResult, ...], str | None]:
    observed = after.images_1_1 or ()
    results = []
    for exp in expected:
        idx = exp.slot_index - 1
        img = observed[idx] if 0 <= idx < len(observed) else None
        reason = None
        if not exp.expected_url:
            reason = 'identity_unknown'
        elif img is None:
            reason = 'missing_slot'
        elif img.url != (
            'https:' + exp.expected_url
            if exp.expected_url.startswith('//')
            else exp.expected_url
        ):
            reason = 'wrong_image'
        elif not img.width or img.width != img.height:
            reason = 'non_1_1_ratio'
        elif (
            exp.expected_pix and exp.expected_pix != f'{img.width}x{img.height}'
        ):
            reason = 'pix_mismatch'
        results.append(
            SlotReadbackResult(
                slot_index=exp.slot_index,
                target_aspect='1:1',
                matched=reason is None,
                reason=reason,
                expected_url=exp.expected_url,
                observed_url=img.url if img else None,
                observed_width=img.width if img else None,
                observed_height=img.height if img else None,
                detail=f'1:1 slot {exp.slot_index}: {reason or "matched"}',
            )
        )
    error = next((row.detail for row in results if not row.matched), None)
    if error is None and before is not None and before.images_1_1 is not None:
        baseline = before.images_1_1
        if observed[: len(baseline)] != baseline:
            error = 'Pre-existing 1:1 main images changed'
        elif len(observed) != len(baseline) + len(expected):
            error = '1:1 main image count mismatch'
    return tuple(results), error
