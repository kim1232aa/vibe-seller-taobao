"""Offline unit tests for Qianniu all_sucai workbench scanner."""

from __future__ import annotations

import json

import pytest

from app.main_3_4.scanner import (
    ALL_SUCAI_SCAN_JS,
    EXPECTED_TD_COUNT,
    LoginRequiredError,
    PageShapeUnexpectedError,
    PaginationInfo,
    QianniuScanTransport,
    ScanErrorCode,
    Scanned34Image,
    ScannedWorkbenchItem,
    WorkbenchItemStatus,
    extract_item_id_and_title,
    map_row_to_workbench_item,
    parse_all_sucai_payload,
    parse_pagination,
    scan_all_sucai_page,
    strip_image_thumbnail_suffix,
)

pytestmark = pytest.mark.unit

PLACEHOLDER_ITEM_ID_1 = '100000000001'
PLACEHOLDER_ITEM_ID_2 = '100000000002'
PLACEHOLDER_ITEM_ID_3 = '100000000003'
PLACEHOLDER_TITLE_1 = 'Acme Cotton Crewneck T-Shirt'
PLACEHOLDER_TITLE_2 = 'Acme Lightweight Summer Shorts'
PLACEHOLDER_TITLE_3 = 'Acme Vintage Denim Jacket'
CDN_IMG_BASE = 'https://img.alicdn.test/bao/uploaded/i1'


class FakeScanTransport:
    """Offline fake transport satisfying QianniuScanTransport protocol."""

    def __init__(self, payload: dict | list | None):
        self.payload = payload
        self.opened_urls: list[str] = []
        self.waited_targets: list[str | int] = []
        self.evaluated_scripts: list[str] = []

    async def open_page(self, url: str) -> None:
        self.opened_urls.append(url)

    async def evaluate(self, script: str) -> dict | list | None:
        self.evaluated_scripts.append(script)
        return self.payload

    async def wait(self, target: str | int = '#icestarkNode') -> None:
        self.waited_targets.append(target)


class TestImageThumbnailDeSuffixing:
    """Verifies thumbnail suffixes are stripped to recover original image URLs."""

    def test_strip_exact_contract_suffix(self):
        url = f'{CDN_IMG_BASE}/O1CN01abc123_!!12345.jpg_320x320q80_.webp'
        expected = f'{CDN_IMG_BASE}/O1CN01abc123_!!12345.jpg'
        assert strip_image_thumbnail_suffix(url) == expected

    def test_strip_protocol_relative_url(self):
        url = '//img.alicdn.test/imgextra/i2/999/O1CN01xyz_!!999.png_320x320q80_.webp'
        expected = 'https://img.alicdn.test/imgextra/i2/999/O1CN01xyz_!!999.png'
        assert strip_image_thumbnail_suffix(url) == expected

    def test_strip_general_alicdn_thumbnail_suffixes(self):
        for raw, exp in [
            (
                f'{CDN_IMG_BASE}/item.jpg_320x320.jpg',
                f'{CDN_IMG_BASE}/item.jpg',
            ),
            (
                f'{CDN_IMG_BASE}/item.jpg_240x320q90.jpg',
                f'{CDN_IMG_BASE}/item.jpg',
            ),
            (f'{CDN_IMG_BASE}/item.png_50x50.png', f'{CDN_IMG_BASE}/item.png'),
            (
                f'{CDN_IMG_BASE}/item.jpg_60x60q90.webp',
                f'{CDN_IMG_BASE}/item.jpg',
            ),
            (f'{CDN_IMG_BASE}/item.jpg_Q75.jpg', f'{CDN_IMG_BASE}/item.jpg'),
        ]:
            assert strip_image_thumbnail_suffix(raw) == exp

    def test_clean_urls_remain_unchanged(self):
        clean = f'{CDN_IMG_BASE}/original_photo.jpg'
        assert strip_image_thumbnail_suffix(clean) == clean
        assert strip_image_thumbnail_suffix('') == ''


class TestPaginationHelper:
    """Verifies reading '共N件商品' and 'current=N' query without guessing."""

    def test_pagination_multipage_detection(self):
        text = '共 25 件商品\n1 / 2 页'
        url = 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20'
        pag = parse_pagination(text, current_url_or_query=url)
        assert isinstance(pag, PaginationInfo)
        assert pag.total_items == 25
        assert pag.current_page == 1
        assert pag.page_size == 20
        assert pag.total_pages == 2
        assert pag.has_next_page is True
        assert pag.next_page == 2

    def test_pagination_last_page_detection(self):
        text = '共25件商品'
        url = 'https://myseller.taobao.test/all_sucai?current=2&pageSize=20'
        pag = parse_pagination(text, current_url_or_query=url)
        assert pag.total_items == 25
        assert pag.current_page == 2
        assert pag.has_next_page is False
        assert pag.next_page is None

    def test_pagination_zero_items(self):
        text = '共 0 件商品'
        url = 'https://myseller.taobao.test/all_sucai?current=1'
        pag = parse_pagination(text, current_url_or_query=url)
        assert pag.total_items == 0
        assert pag.total_pages == 0
        assert pag.has_next_page is False
        assert pag.next_page is None

    def test_pagination_refuses_to_guess_when_total_missing(self):
        with pytest.raises(PageShapeUnexpectedError) as exc_info:
            parse_pagination('下一页 >', current_url_or_query='current=1')
        assert (
            'Missing pagination text' in exc_info.value.message
            or 'Cannot extract' in exc_info.value.message
        )
        assert exc_info.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED

        with pytest.raises(PageShapeUnexpectedError):
            parse_pagination('', current_url_or_query='current=1')

    def test_pagination_invalid_query_params_refuses_to_guess(self):
        # P1-2: Invalid current or pageSize must raise PageShapeUnexpectedError rather than guessing
        with pytest.raises(PageShapeUnexpectedError) as exc_current:
            parse_pagination(
                '共 21 件商品',
                current_url_or_query='current=broken&pageSize=20',
            )
        assert 'Invalid current query parameter' in exc_current.value.message
        assert exc_current.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED

        with pytest.raises(PageShapeUnexpectedError) as exc_current_zero:
            parse_pagination(
                '共 21 件商品',
                current_url_or_query='current=0&pageSize=20',
            )
        assert (
            'Invalid current query parameter' in exc_current_zero.value.message
        )

        with pytest.raises(PageShapeUnexpectedError) as exc_page_size:
            parse_pagination(
                '共 21 件商品',
                current_url_or_query='current=1&pageSize=invalid',
            )
        assert 'Invalid pageSize query parameter' in exc_page_size.value.message
        assert exc_page_size.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED

        with pytest.raises(PageShapeUnexpectedError) as exc_page_size_zero:
            parse_pagination(
                '共 21 件商品',
                current_url_or_query='current=1&pageSize=-5',
            )
        assert (
            'Invalid pageSize query parameter'
            in exc_page_size_zero.value.message
        )


class TestItemIdAndTitleExtraction:
    """Verifies extracting product ID and title from td[1]."""

    def test_extract_valid_id_and_title(self):
        td1 = f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}'
        item_id, title = extract_item_id_and_title(td1)
        assert item_id == PLACEHOLDER_ITEM_ID_1
        assert title == PLACEHOLDER_TITLE_1

    def test_extract_fullwidth_colon_and_spaces(self):
        td1 = f'  {PLACEHOLDER_TITLE_2}   \nID：  {PLACEHOLDER_ITEM_ID_2}  '
        item_id, title = extract_item_id_and_title(td1)
        assert item_id == PLACEHOLDER_ITEM_ID_2
        assert title == PLACEHOLDER_TITLE_2

    def test_missing_id_raises_page_shape_unexpected(self):
        with pytest.raises(PageShapeUnexpectedError) as exc_info:
            extract_item_id_and_title(PLACEHOLDER_TITLE_1)
        assert 'Missing ID:xxx in td[1]' in exc_info.value.message
        assert exc_info.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED


class TestRowParsingAndStatusMapping:
    """Verifies mapping 5-td row to workbench item fields."""

    def test_5_td_row_parse_with_missing_3_4(self):
        assert EXPECTED_TD_COUNT == 5
        # 0 filled 3:4 slots -> status='missing_3_4', empty_slot_count=5
        raw_row = {
            'td_count': 5,
            'td1_text': f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}',
            'td2_images': [
                f'{CDN_IMG_BASE}/1_1_main.jpg_320x320q80_.webp',
                f'{CDN_IMG_BASE}/1_1_sub1.jpg_320x320q80_.webp',
            ],
            'td3_images': [],
            'td3_empty_count': 5,
            'td4_text': '发布\n商品装修',
        }
        item, anomalies = map_row_to_workbench_item(raw_row, row_index=0)
        assert item.item_id == PLACEHOLDER_ITEM_ID_1
        assert item.title == PLACEHOLDER_TITLE_1
        assert item.status == WorkbenchItemStatus.MISSING_3_4.value
        assert item.empty_slot_count == 5
        assert len(item.current_3_4_images) == 0
        assert len(item.source_images) == 2
        assert item.source_images[0] == f'{CDN_IMG_BASE}/1_1_main.jpg'
        assert item.source_images[1] == f'{CDN_IMG_BASE}/1_1_sub1.jpg'
        assert anomalies == []

    def test_5_td_row_parse_with_done_candidate(self):
        # 5 filled 3:4 slots -> status='done' candidate, empty_slot_count=0
        raw_row = {
            'td_count': 5,
            'td1_text': f'{PLACEHOLDER_TITLE_2}\nID:{PLACEHOLDER_ITEM_ID_2}',
            'td2_images': [f'{CDN_IMG_BASE}/1_1_main.jpg_320x320q80_.webp'],
            'td3_images': [
                {
                    'src': f'{CDN_IMG_BASE}/3_4_slot_{idx}.jpg_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                }
                for idx in range(1, 6)
            ],
            'td3_empty_count': 0,
            'td4_text': '发布',
        }
        item, anomalies = map_row_to_workbench_item(raw_row, row_index=0)
        assert item.item_id == PLACEHOLDER_ITEM_ID_2
        assert item.status == WorkbenchItemStatus.DONE.value
        assert len(item.current_3_4_images) == 5
        assert item.empty_slot_count == 0
        assert (
            item.current_3_4_images[0].url == f'{CDN_IMG_BASE}/3_4_slot_1.jpg'
        )
        assert item.current_3_4_images[0].width == 240
        assert item.current_3_4_images[0].height == 320
        assert anomalies == []

    def test_5_td_row_parse_with_partial_3_4(self):
        # 2 filled 3:4 slots, 3 empty slots -> status='missing_3_4'
        raw_row = {
            'td_count': 5,
            'td1_text': f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}',
            'td2_images': [f'{CDN_IMG_BASE}/1_1_main.jpg_320x320q80_.webp'],
            'td3_images': [
                {
                    'src': f'{CDN_IMG_BASE}/3_4_slot_1.jpg_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                },
                {
                    'src': f'{CDN_IMG_BASE}/3_4_slot_2.jpg_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                },
            ],
            'td3_empty_count': 3,
            'td4_text': '发布',
        }
        item, anomalies = map_row_to_workbench_item(raw_row, row_index=0)
        assert item.item_id == PLACEHOLDER_ITEM_ID_1
        assert item.status == WorkbenchItemStatus.MISSING_3_4.value
        assert len(item.current_3_4_images) == 2
        assert item.empty_slot_count == 3
        assert anomalies == []

    def test_row_with_zero_1_1_images_reported_as_anomaly(self):
        # 1:1 image count is 0 -> reported as anomaly, not silently skipped!
        raw_row = {
            'td_count': 5,
            'td1_text': f'{PLACEHOLDER_TITLE_3}\nID:{PLACEHOLDER_ITEM_ID_3}',
            'td2_images': [],  # 0 1:1 images
            'td3_images': [],
            'td3_empty_count': 5,
            'td4_text': '发布',
        }
        item, anomalies = map_row_to_workbench_item(raw_row, row_index=0)
        assert item.item_id == PLACEHOLDER_ITEM_ID_3
        assert len(item.source_images) == 0
        assert 'ZERO_1_1_IMAGES' in item.anomalies
        assert len(anomalies) == 1
        assert anomalies[0].anomaly_type == 'ZERO_1_1_IMAGES'
        assert anomalies[0].item_id == PLACEHOLDER_ITEM_ID_3

    def test_row_cells_list_format(self):
        # Supports row as list of 5 cells
        raw_cells = [
            {'checkbox': True},  # td[0]
            {
                'text': f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}'
            },  # td[1]
            {'images': [f'{CDN_IMG_BASE}/1_1.jpg_320x320q80_.webp']},  # td[2]
            {  # td[3]
                'images': [
                    {
                        'src': f'{CDN_IMG_BASE}/3_4.jpg_320x320q80_.webp',
                        'naturalWidth': 240,
                        'naturalHeight': 320,
                    }
                ],
                'empty_count': 4,
            },
            {'text': '发布'},  # td[4]
        ]
        item, anomalies = map_row_to_workbench_item(raw_cells, row_index=0)
        assert item.item_id == PLACEHOLDER_ITEM_ID_1
        assert item.status == WorkbenchItemStatus.MISSING_3_4.value
        assert len(item.current_3_4_images) == 1
        assert item.empty_slot_count == 4

    def test_row_shape_cell_count_mismatch_raises_error(self):
        # Row with 4 tds (not 5) must raise PageShapeUnexpectedError
        bad_4_tds = {
            'td_count': 4,
            'td1_text': f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}',
        }
        with pytest.raises(PageShapeUnexpectedError) as exc_info:
            map_row_to_workbench_item(bad_4_tds, row_index=1)
        assert 'Row 1 has 4 cells, expected 5' in exc_info.value.message
        assert exc_info.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED

        # Row with 6 tds (e.g. fabricated td[5]) must also raise PageShapeUnexpectedError
        bad_6_tds = [{}, {}, {}, {}, {}, {}]
        with pytest.raises(PageShapeUnexpectedError) as exc_info6:
            map_row_to_workbench_item(bad_6_tds, row_index=2)
        assert 'Row 2 has 6 cells, expected 5' in exc_info6.value.message


class TestRefuseToInventDataAndErrors:
    """Verifies typed errors on login wall, missing container, or unexpected shape."""

    def test_login_wall_returns_login_required_error(self):
        login_payload = {
            'error': 'LOGIN_REQUIRED',
            'evidence': 'Login wall detected on https://login.taobao.test/member/login.jhtml',
        }
        res = parse_all_sucai_payload(login_payload)
        assert res.ok is False
        assert res.error is not None
        assert res.error.code == ScanErrorCode.LOGIN_REQUIRED
        assert 'Login wall detected' in res.error.message
        assert res.items == []

        with pytest.raises(LoginRequiredError) as exc_info:
            parse_all_sucai_payload(login_payload, raise_on_error=True)
        assert exc_info.value.code == ScanErrorCode.LOGIN_REQUIRED

    def test_missing_container_returns_page_shape_unexpected(self):
        no_container_payload = {
            'has_icestark': False,
            'evidence': 'Missing #icestarkNode container',
        }
        res = parse_all_sucai_payload(no_container_payload)
        assert res.ok is False
        assert res.error is not None
        assert res.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED
        assert res.items == []

        with pytest.raises(PageShapeUnexpectedError):
            parse_all_sucai_payload(no_container_payload, raise_on_error=True)

    def test_loading_page_without_pagination_returns_unexpected_shape(self):
        # P1-1 reproduction scenario 1: loading page has pagination_text='' and rows=[]
        # Must return PAGE_SHAPE_UNEXPECTED and raise when raise_on_error=True
        loading_payload = {'pagination_text': '', 'rows': []}
        res = parse_all_sucai_payload(loading_payload)
        assert res.ok is False
        assert res.error is not None
        assert res.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED
        assert 'Missing pagination evidence' in res.error.message

        with pytest.raises(PageShapeUnexpectedError) as exc_info:
            parse_all_sucai_payload(loading_payload, raise_on_error=True)
        assert exc_info.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED

    def test_login_on_existing_container_returns_login_required(self):
        # P1-1 reproduction scenario 2: login wall overlay on existing container with '共 0 件商品'
        # Must return LOGIN_REQUIRED and raise LoginRequiredError when raise_on_error=True
        login_on_container_payload = {
            'login_detected': True,
            'evidence': 'Login wall overlay found on page',
            'pagination_text': '共 0 件商品',
            'rows': [],
        }
        res = parse_all_sucai_payload(login_on_container_payload)
        assert res.ok is False
        assert res.error is not None
        assert res.error.code == ScanErrorCode.LOGIN_REQUIRED

        with pytest.raises(LoginRequiredError) as exc_info:
            parse_all_sucai_payload(
                login_on_container_payload, raise_on_error=True
            )
        assert exc_info.value.code == ScanErrorCode.LOGIN_REQUIRED

    def test_empty_row_container_with_total_returns_unexpected_shape(self):
        # P1-1 reproduction scenario 3: empty row container with non-zero total '共 1 件商品'
        # Must return PAGE_SHAPE_UNEXPECTED and raise PageShapeUnexpectedError
        inconsistent_payload = {
            'pagination_text': '共 1 件商品',
            'rows': [],
        }
        res = parse_all_sucai_payload(inconsistent_payload)
        assert res.ok is False
        assert res.error is not None
        assert res.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED
        assert (
            'total items is 1 but parsed rows count is 0' in res.error.message
        )

        with pytest.raises(PageShapeUnexpectedError) as exc_info:
            parse_all_sucai_payload(inconsistent_payload, raise_on_error=True)
        assert exc_info.value.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED

    def test_legitimate_empty_store_with_zero_total_succeeds(self):
        # Only when total_items is legitimately 0 and rows are [] does it return ok=True
        empty_store_payload = {
            'pagination_text': '共 0 件商品',
            'rows': [],
        }
        res = parse_all_sucai_payload(empty_store_payload)
        assert res.ok is True
        assert res.error is None
        assert res.items == []
        assert res.pagination is not None
        assert res.pagination.total_items == 0

    def test_none_payload_returns_page_shape_unexpected(self):
        res = parse_all_sucai_payload(None)
        assert res.ok is False
        assert res.error.code == ScanErrorCode.PAGE_SHAPE_UNEXPECTED


class TestEndToEndScanningWithFakeTransport:
    """Verifies full scan_all_sucai_page workflow using fake transport and evaluate."""

    @pytest.mark.asyncio
    async def test_full_scan_successful_page(self):
        page_payload = {
            'page_url': 'https://myseller.taobao.test/all_sucai?current=1&pageSize=20',
            'pagination_text': '共 2 件商品',
            'rows': [
                {
                    'td_count': 5,
                    'td1_text': f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}',
                    'td2_images': [
                        f'{CDN_IMG_BASE}/item1_1_1.jpg_320x320q80_.webp'
                    ],
                    'td3_images': [],
                    'td3_empty_count': 5,
                    'td4_text': '发布',
                },
                {
                    'td_count': 5,
                    'td1_text': f'{PLACEHOLDER_TITLE_2}\nID:{PLACEHOLDER_ITEM_ID_2}',
                    'td2_images': [
                        f'{CDN_IMG_BASE}/item2_1_1.jpg_320x320q80_.webp'
                    ],
                    'td3_images': [
                        {
                            'src': f'{CDN_IMG_BASE}/item2_3_4_{i}.jpg_320x320q80_.webp',
                            'naturalWidth': 240,
                            'naturalHeight': 320,
                        }
                        for i in range(1, 6)
                    ],
                    'td3_empty_count': 0,
                    'td4_text': '发布',
                },
            ],
        }

        transport = FakeScanTransport(page_payload)
        assert isinstance(transport, QianniuScanTransport)
        res = await scan_all_sucai_page(transport)

        assert res.ok is True
        assert res.error is None
        assert len(res.items) == 2
        assert res.pagination is not None
        assert res.pagination.total_items == 2
        assert res.pagination.has_next_page is False

        # First item: missing_3_4
        item1 = res.items[0]
        assert item1.item_id == PLACEHOLDER_ITEM_ID_1
        assert item1.status == WorkbenchItemStatus.MISSING_3_4.value
        assert item1.empty_slot_count == 5

        # Second item: done
        item2 = res.items[1]
        assert item2.item_id == PLACEHOLDER_ITEM_ID_2
        assert item2.status == WorkbenchItemStatus.DONE.value
        assert item2.empty_slot_count == 0

        # Verifies transport protocol methods called
        assert len(transport.opened_urls) == 1
        assert len(transport.waited_targets) == 1
        assert len(transport.evaluated_scripts) == 1
        assert transport.evaluated_scripts[0] == ALL_SUCAI_SCAN_JS

    @pytest.mark.asyncio
    async def test_scan_with_callable_evaluator(self):
        # Tests that a raw evaluate(js) -> Any callable can be directly injected
        fake_payload = {
            'page_url': 'https://myseller.taobao.test/all_sucai?current=1',
            'pagination_text': '共 1 件商品',
            'rows': [
                {
                    'td_count': 5,
                    'td1_text': f'{PLACEHOLDER_TITLE_1}\nID:{PLACEHOLDER_ITEM_ID_1}',
                    'td2_images': [f'{CDN_IMG_BASE}/img.jpg'],
                    'td3_images': [],
                    'td3_empty_count': 5,
                    'td4_text': '发布',
                }
            ],
        }

        def fake_eval(script: str) -> dict:
            assert script == ALL_SUCAI_SCAN_JS
            return fake_payload

        res = await scan_all_sucai_page(fake_eval)
        assert res.ok is True
        assert len(res.items) == 1
        assert res.items[0].item_id == PLACEHOLDER_ITEM_ID_1

    def test_workbench_item_fields_mapping_contract(self):
        item = ScannedWorkbenchItem(
            item_id=PLACEHOLDER_ITEM_ID_1,
            title=PLACEHOLDER_TITLE_1,
            source_images=[f'{CDN_IMG_BASE}/original_1_1.jpg'],
            current_3_4_images=[
                Scanned34Image(
                    url=f'{CDN_IMG_BASE}/slot_1.jpg', width=240, height=320
                )
            ],
            empty_slot_count=4,
            status=WorkbenchItemStatus.MISSING_3_4.value,
        )
        fields = item.to_workbench_item_fields(store_id='store-acme-1')
        assert fields['store_id'] == 'store-acme-1'
        assert fields['item_id'] == PLACEHOLDER_ITEM_ID_1
        assert fields['title'] == PLACEHOLDER_TITLE_1
        assert fields['status'] == 'missing_3_4'

        # Verify source_images and current_3_4_images are valid JSON strings matching Main34Item
        source_list = json.loads(fields['source_images'])
        assert source_list == [f'{CDN_IMG_BASE}/original_1_1.jpg']

        current_list = json.loads(fields['current_3_4_images'])
        assert len(current_list) == 1
        assert current_list[0]['url'] == f'{CDN_IMG_BASE}/slot_1.jpg'
        assert current_list[0]['width'] == 240
        assert current_list[0]['height'] == 320
