"""Offline unit tests for post-publish identity readback verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.main_3_4.qianniu_spec import ALL_SUCAI_ROUTE_SPEC
from app.main_3_4.scanner import ALL_SUCAI_SCAN_JS
from app.main_3_4.sucai_readback import (
    ReadbackMismatchReason,
    images_match_identity,
    normalize_image_url,
    reload_and_verify_readback,
    stable_cdn_path,
    verify_sucai_readback,
)
from app.main_3_4.sucai_steps import PROBE_UPLOADED_CARDS_JS
from app.main_3_4.writeback import (
    MeasuredSlotImage,
    QianniuItemSnapshot,
    WritebackGateCode,
)

pytestmark = pytest.mark.unit

STORE_NAME = 'acme'
ITEM_ID = '100000000001'
CDN_I1 = 'https://img.alicdn.test/bao/uploaded/i1'
CDN_GD2 = 'https://gd2.alicdn.test/bao/uploaded/i1'


def _expected(count: int = 1) -> tuple[MeasuredSlotImage, ...]:
    return tuple(
        MeasuredSlotImage(
            url=f'{CDN_I1}/O1CN01up{idx}_!!{ITEM_ID}.jpg',
            image_id=f'img-up-{idx}',
        )
        for idx in range(1, count + 1)
    )


def _observed(
    urls: list[str],
    *,
    width: int | None = 240,
    height: int | None = 320,
    image_ids: list[str | None] | None = None,
) -> tuple[MeasuredSlotImage, ...]:
    ids = image_ids or [None] * len(urls)
    return tuple(
        MeasuredSlotImage(
            url=url,
            width=width,
            height=height,
            image_id=ids[idx] if idx < len(ids) else None,
        )
        for idx, url in enumerate(urls)
    )


def _snap(
    images: tuple[MeasuredSlotImage, ...],
    *,
    item_id: str = ITEM_ID,
    empty_slot_count: int | None = 0,
    reloaded: bool = True,
) -> QianniuItemSnapshot:
    return QianniuItemSnapshot(
        store_name=STORE_NAME,
        item_id=item_id,
        title='Acme Cotton Tee',
        images_3_4=images,
        empty_slot_count=empty_slot_count,
        reloaded=reloaded,
    )


@dataclass
class FakeReadbackDriver:
    """Minimal driver returning canned ALL_SUCAI_SCAN_JS payloads."""

    payload: dict[str, Any]
    reloaded: bool = False
    events: list[str] = field(default_factory=list)

    async def open_page(self, url: str) -> None:
        self.events.append(f'open_page:{url}')

    async def find_row_by_item_id(self, item_id: str) -> Any | None:
        return {'item_id': item_id}

    async def click(
        self, selector: str, *, scope: Any = None, index: int = 0
    ) -> bool:
        _ = (selector, scope, index)
        return True

    async def frame_by_url_substring(self, url_substring: str) -> Any | None:
        _ = url_substring
        return None

    async def set_file_chooser_files(
        self, trigger_selector: str, files: list[str], *, scope: Any = None
    ) -> bool:
        _ = (trigger_selector, files, scope)
        return True

    async def wait_for_text(
        self, text: str, *, scope: Any = None, timeout_ms: int = 15_000
    ) -> bool:
        _ = (text, scope, timeout_ms)
        return True

    async def reload(self) -> None:
        self.events.append('reload')
        self.reloaded = True

    async def evaluate(self, script: str, *, scope: Any = None) -> Any:
        _ = scope
        assert script == ALL_SUCAI_SCAN_JS
        self.events.append('evaluate:ALL_SUCAI_SCAN_JS')
        return self.payload


def test_identity_matching_handles_thumbnail_suffix_and_cdn_shards() -> None:
    raw_thumb = f'//img.alicdn.test/bao/uploaded/i1/O1CN01abc_!!{ITEM_ID}.jpg_320x320q80_.webp'
    clean = f'{CDN_I1}/O1CN01abc_!!{ITEM_ID}.jpg'
    assert normalize_image_url(raw_thumb) == clean
    assert (
        stable_cdn_path(raw_thumb)
        == f'/bao/uploaded/i1/O1CN01abc_!!{ITEM_ID}.jpg'
    )

    exp = MeasuredSlotImage(url=clean)
    obs_shard = MeasuredSlotImage(
        url=f'{CDN_GD2}/O1CN01abc_!!{ITEM_ID}.jpg_320x320q80_.webp'
    )
    assert images_match_identity(exp, obs_shard) is True

    exp_id_only = MeasuredSlotImage(url='', image_id='O1CN01abc')
    assert images_match_identity(exp_id_only, obs_shard) is True


def test_readback_count_mismatch_rejected() -> None:
    expected = _expected(5)
    # Only 3 of 5 persisted after reload (mirrors live partial-publish loss).
    observed = _observed([
        f'{CDN_I1}/O1CN01up1_!!{ITEM_ID}.jpg',
        f'{CDN_I1}/O1CN01up2_!!{ITEM_ID}.jpg',
        f'{CDN_I1}/O1CN01up3_!!{ITEM_ID}.jpg',
    ])
    res = verify_sucai_readback(
        _snap(observed, empty_slot_count=2),
        expected_item_id=ITEM_ID,
        expected_images=expected,
        expected_empty_slot_count=0,
    )

    assert res.matched is False
    assert res.reason is ReadbackMismatchReason.COUNT_MISMATCH
    gate = res.to_writeback_gate()
    assert gate is not None
    assert gate.code is WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert 'count_mismatch' in gate.detail


def test_readback_shows_different_image_than_uploaded_rejected() -> None:
    expected = _expected(1)
    observed = _observed(
        [f'{CDN_I1}/O1CN01other_!!{ITEM_ID}.jpg'],
        image_ids=['img-other-99'],
    )
    res = verify_sucai_readback(
        _snap(observed, empty_slot_count=4),
        expected_item_id=ITEM_ID,
        expected_images=expected,
        expected_empty_slot_count=4,
    )

    assert res.matched is False
    assert res.reason is ReadbackMismatchReason.WRONG_IMAGE
    gate = res.to_writeback_gate()
    assert gate is not None
    assert gate.code is WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert 'wrong_image' in gate.detail


def test_preexisting_unrelated_3_4_image_cannot_satisfy_readback() -> None:
    preexisting = MeasuredSlotImage(
        url=f'{CDN_I1}/O1CN01preexisting_!!{ITEM_ID}.jpg',
        width=240,
        height=320,
        image_id='img-preexisting',
    )
    expected = _expected(1)

    # Case 1: standalone count is 1 == 1, but image is the preexisting unrelated one.
    res_only_pre = verify_sucai_readback(
        _snap((preexisting,), empty_slot_count=4),
        expected_item_id=ITEM_ID,
        expected_images=expected,
        expected_empty_slot_count=4,
    )
    assert res_only_pre.matched is False
    assert res_only_pre.reason is ReadbackMismatchReason.WRONG_IMAGE

    # Case 2: preexisting baseline kept + second slot has an unrelated image.
    wrong_second = MeasuredSlotImage(
        url=f'{CDN_I1}/O1CN01wrong2_!!{ITEM_ID}.jpg',
        width=240,
        height=320,
        image_id='img-wrong2',
    )
    res_with_baseline = verify_sucai_readback(
        _snap((preexisting, wrong_second), empty_slot_count=3),
        expected_item_id=ITEM_ID,
        expected_images=expected,
        before_images=(preexisting,),
        expected_empty_slot_count=3,
    )
    assert res_with_baseline.matched is False
    assert res_with_baseline.reason is ReadbackMismatchReason.WRONG_IMAGE


def test_readback_non_3_4_ratio_rejected() -> None:
    expected = _expected(1)
    observed_square = _observed(
        [f'{CDN_I1}/O1CN01up1_!!{ITEM_ID}.jpg'],
        width=240,
        height=240,
        image_ids=['img-up-1'],
    )
    res = verify_sucai_readback(
        _snap(observed_square, empty_slot_count=4),
        expected_item_id=ITEM_ID,
        expected_images=expected,
    )
    assert res.matched is False
    assert res.reason is ReadbackMismatchReason.NON_3_4_RATIO

    observed_unmeasured = _observed(
        [f'{CDN_I1}/O1CN01up1_!!{ITEM_ID}.jpg'],
        width=None,
        height=None,
        image_ids=['img-up-1'],
    )
    res_unmeasured = verify_sucai_readback(
        _snap(observed_unmeasured, empty_slot_count=4),
        expected_item_id=ITEM_ID,
        expected_images=expected,
    )
    assert res_unmeasured.matched is False
    assert res_unmeasured.reason is ReadbackMismatchReason.NON_3_4_RATIO


def test_readback_missing_row_and_not_reloaded_and_empty_identity() -> None:
    expected = _expected(1)
    res_missing = verify_sucai_readback(
        None, expected_item_id=ITEM_ID, expected_images=expected
    )
    assert res_missing.reason is ReadbackMismatchReason.MISSING_ROW

    res_not_reloaded = verify_sucai_readback(
        _snap(
            _observed(
                [f'{CDN_I1}/O1CN01up1_!!{ITEM_ID}.jpg'],
                image_ids=['img-up-1'],
            ),
            reloaded=False,
        ),
        expected_item_id=ITEM_ID,
        expected_images=expected,
    )
    assert res_not_reloaded.reason is ReadbackMismatchReason.NOT_RELOADED

    res_no_id = verify_sucai_readback(
        _snap(_observed([f'{CDN_I1}/O1CN01up1_!!{ITEM_ID}.jpg'])),
        expected_item_id=ITEM_ID,
        expected_images=(),
    )
    assert res_no_id.reason is ReadbackMismatchReason.IDENTITY_UNKNOWN


async def test_reload_and_verify_readback_uses_scanner_and_matches_5_slots() -> (
    None
):
    payload = {
        'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
        'pagination_text': '共 1 件商品',
        'rows': [
            {
                'td_count': 5,
                'td1_text': f'Acme Cotton Tee\nID:{ITEM_ID}',
                'td2_images': [f'{CDN_I1}/1_1_main.jpg_320x320q80_.webp'],
                'td3_images': [
                    {
                        'src': f'{CDN_GD2}/O1CN01up{idx}_!!{ITEM_ID}.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                    }
                    for idx in range(1, 6)
                ],
                'td3_empty_count': 0,
                'td4_text': '发布',
            }
        ],
    }
    driver = FakeReadbackDriver(payload=payload)
    res = await reload_and_verify_readback(
        driver,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        expected_images=_expected(5),
        expected_empty_slot_count=0,
    )

    assert res.matched is True
    assert res.reason is None
    assert res.to_writeback_gate() is None
    assert driver.events == ['reload', 'evaluate:ALL_SUCAI_SCAN_JS']


async def test_reload_and_verify_readback_missing_row_in_scanner_payload() -> (
    None
):
    payload = {
        'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
        'pagination_text': '共 0 件商品',
        'rows': [],
    }
    driver = FakeReadbackDriver(payload=payload)
    res = await reload_and_verify_readback(
        driver,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        expected_images=_expected(1),
    )

    assert res.matched is False
    assert res.reason is ReadbackMismatchReason.MISSING_ROW
    gate = res.to_writeback_gate()
    assert gate is not None
    assert gate.code is WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert 'missing_row' in gate.detail


async def test_reload_and_verify_readback_login_wall_and_bad_shape() -> None:
    login_driver = FakeReadbackDriver(
        payload={
            'error': 'LOGIN_REQUIRED',
            'evidence': 'Login wall on https://login.taobao.test/',
        }
    )
    login_res = await reload_and_verify_readback(
        login_driver,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        expected_images=_expected(1),
    )
    assert login_res.matched is False
    assert login_res.reason is ReadbackMismatchReason.LOGIN_WALL

    bad_shape_driver = FakeReadbackDriver(
        payload={'error': 'PAGE_SHAPE_UNEXPECTED', 'evidence': '4 tds'}
    )
    shape_res = await reload_and_verify_readback(
        bad_shape_driver,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        expected_images=_expected(1),
    )
    assert shape_res.matched is False
    assert shape_res.reason is ReadbackMismatchReason.PAGE_SHAPE_UNEXPECTED


def test_sucai_modules_have_no_playwright_windows_hardcode_and_probe_cards() -> (
    None
):
    root = Path(__file__).resolve().parents[2] / 'app' / 'main_3_4'
    for name in ('sucai_steps.py', 'sucai_readback.py', 'sucai_transport.py'):
        src = (root / name).read_text(encoding='utf-8')
        assert 'import playwright' not in src
        assert 'from playwright' not in src
        assert '.exe' not in src
        assert 'C:\\' not in src

    assert 'leaf_texts' in PROBE_UPLOADED_CARDS_JS
    assert 'card_text' in PROBE_UPLOADED_CARDS_JS
    assert 'img_alt' in PROBE_UPLOADED_CARDS_JS
    assert 'img_title' in PROBE_UPLOADED_CARDS_JS
