"""Offline unit tests for SucaiWritebackTransport and step actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    LEGACY_UPSTREAM_IFRAME_HOST,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.scanner import ALL_SUCAI_SCAN_JS
from app.main_3_4.state import (
    AIOutcome,
    HumanDecision,
    ItemStateSnapshot,
    WorkbenchItemStatus,
)
from app.main_3_4.sucai_readback import ReadbackMismatchReason
from app.main_3_4.sucai_steps import (
    CARD_BODY_SELECTOR,
    CONFIRM_BUTTON_SELECTOR,
    LOCAL_UPLOAD_SELECTOR,
    PROBE_CONFIRM_BUTTON_JS,
    PROBE_FRAME_URL_JS,
    PROBE_PUBLISH_DIALOG_JS,
    PROBE_UPLOADED_CARDS_JS,
    PUBLISH_ACTION_SELECTOR,
    PUBLISH_CONFIRM_SELECTOR,
    PUBLISH_DIALOG_TITLE,
    SELECTOR_IFRAME_SUBSTRING,
    UPLOAD_COMPLETE_SELECTOR,
    UPLOAD_DIALOG_TEXT,
    UPLOAD_MATERIAL_SELECTOR,
    SucaiPageDriver,
)
from app.main_3_4.sucai_transport import (
    SucaiWritebackTransport,
    SucaiWriteOutcome,
    assert_writeback_transport_protocol,
)
from app.main_3_4.writeback import (
    VerifiedSession,
    WritebackContract,
    WritebackGate,
    WritebackGateCode,
    WritebackRequest,
    WriteExecutionResult,
    execute_writeback,
)
from app.taobao_publish.submit_contract import GateResolution

pytestmark = pytest.mark.unit

STORE_ID = 'store-acme-1'
STORE_NAME = 'acme'
ITEM_ID = '100000000001'
CDN_BASE = 'https://img.alicdn.test/bao/uploaded/i1'


def _slot_paths(count: int = 5) -> list[str]:
    return [f'/tmp/acme/1_{ITEM_ID}_{idx}.jpg' for idx in range(1, count + 1)]


def _slot_src(i: int) -> str:
    return f'{CDN_BASE}/O1CN01slot{i}_!!{ITEM_ID}.jpg'


def _card(
    dom_index: int,
    *,
    src: str,
    image_id: str,
    text: str = '',
    alt: str = '',
    title: str = '',
) -> dict[str, Any]:
    return {
        'dom_index': dom_index,
        'src': src,
        'image_id': image_id,
        'card_text': text,
        'leaf_texts': [text] if text else [],
        'img_alt': alt,
        'img_title': title,
    }


def _after_from_cards(
    cards: list[dict[str, Any]], *, empty_count: int = 0
) -> dict[str, Any]:
    imgs = [
        {
            'src': f'{c["src"]}_320x320q80_.webp',
            'naturalWidth': 240,
            'naturalHeight': 320,
            'image_id': c['image_id'],
        }
        for c in cards
    ]
    return _scan_payload(td3_images=imgs, empty_count=empty_count)


def _clicked_card_indices(driver: FakeSucaiDriver) -> list[int]:
    return [
        int(ev.rsplit(':', 1)[-1])
        for ev in driver.events
        if ev.startswith(f'click:frame:{CARD_BODY_SELECTOR}:')
    ]


def _old_cards(
    count: int, *, prefix: str = 'old_library'
) -> list[dict[str, Any]]:
    return [
        _card(
            i,
            src=f'{CDN_BASE}/O1CN01old{i + 1}_!!{ITEM_ID}.jpg',
            image_id=f'img-old-{i + 1}',
            text=f'{prefix}_{i + 1}.jpg',
        )
        for i in range(count)
    ]


def _uploaded_cards(count: int = 5) -> list[dict[str, Any]]:
    return [
        _card(
            idx - 1,
            src=f'{CDN_BASE}/O1CN01slot{idx}_!!{ITEM_ID}.jpg',
            image_id=f'img-acme-{ITEM_ID}-{idx}',
            text=f'1_{ITEM_ID}_{idx}.jpg',
        )
        for idx in range(1, count + 1)
    ]


def _td3_row_imgs(
    count: int = 5, *, prefix: str = 'O1CN01ex'
) -> list[dict[str, Any]]:
    return [
        {
            'src': f'{CDN_BASE}/{prefix}{i}_!!{ITEM_ID}.jpg_320x320q80_.webp',
            'naturalWidth': 240,
            'naturalHeight': 320,
        }
        for i in range(1, count + 1)
    ]


def _scan_payload(
    *,
    item_id: str = ITEM_ID,
    td3_images: list[dict[str, Any]] | None = None,
    empty_count: int = 5,
    td_count: int = 5,
    include_row: bool = True,
    login_wall: bool = False,
    missing_icestark: bool = False,
) -> dict[str, Any]:
    if login_wall:
        return {'error': 'LOGIN_REQUIRED', 'evidence': 'login.taobao.test'}
    if missing_icestark:
        return {
            'error': 'PAGE_SHAPE_UNEXPECTED',
            'evidence': 'Missing #icestarkNode',
        }
    url = ALL_SUCAI_ROUTE_SPEC.page_url
    if not include_row:
        return {'page_url': url, 'pagination_text': '共 0 件商品', 'rows': []}
    row = {
        'td_count': td_count,
        'td1_text': f'Acme Cotton Tee\nID:{item_id}',
        'td2_images': [f'{CDN_BASE}/1_1_main.jpg_320x320q80_.webp'],
        'td3_images': td3_images or [],
        'td3_empty_count': empty_count,
        'td4_text': '发布\n商品装修',
    }
    return {'page_url': url, 'pagination_text': '共 1 件商品', 'rows': [row]}


@dataclass
class FakeSucaiDriver:
    """Offline fake implementing :class:`SucaiPageDriver` with event log."""

    before_payload: dict[str, Any] | None = None
    after_payload: dict[str, Any] | None = None
    cards: list[dict[str, Any]] | None = None
    row_present: bool = True
    empty_slot_clickable: bool = True
    upload_dialog_opens: bool = True
    upload_material_clickable: bool = True
    frame_found: bool = True
    frame_url: str = (
        'https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index'
    )
    file_chooser_ok: bool = True
    upload_result_ok: bool = True
    complete_clickable: bool = True
    card_click_registers_from: int = 1
    fail_confirm_slot: int | None = None
    stuck_confirm_label: str = '确定'
    picker_confirm_clickable: bool = True
    publish_clickable: bool = True
    publish_dialog_opens: bool = True
    publish_confirm_clickable: bool = True
    raise_on_open: Exception | None = None
    raise_on_scan: Exception | None = None
    events: list[str] = field(default_factory=list)
    chosen_files: list[str] = field(default_factory=list)
    reloaded: bool = False
    selected_count: int = 0

    def __post_init__(self) -> None:
        if self.cards is None:
            self.cards = _uploaded_cards(5)
        if self.before_payload is None:
            self.before_payload = _scan_payload(empty_count=5)
        if self.after_payload is None:
            self.after_payload = _after_from_cards(
                self.cards, empty_count=max(0, 5 - len(self.cards))
            )

    def _scope_name(self, scope: Any) -> str:
        if scope is None:
            return 'page'
        return (
            scope.get('kind', 'other') if isinstance(scope, dict) else 'other'
        )

    async def open_page(self, url: str) -> None:
        self.events.append(f'open_page:{url}')
        if self.raise_on_open is not None:
            raise self.raise_on_open

    async def find_row_by_item_id(self, item_id: str) -> Any | None:
        self.events.append(f'find_row_by_item_id:{item_id}')
        return {'kind': 'row', 'item_id': item_id} if self.row_present else None

    async def click(
        self, selector: str, *, scope: Any = None, index: int = 0
    ) -> bool:
        sn = self._scope_name(scope)
        sfx = f':{index}' if selector == CARD_BODY_SELECTOR else ''
        self.events.append(f'click:{sn}:{selector}{sfx}')
        if selector == ALL_SUCAI_ROUTE_SPEC.empty_slot_selector:
            return self.empty_slot_clickable
        if selector == UPLOAD_MATERIAL_SELECTOR:
            return self.upload_material_clickable
        if selector == UPLOAD_COMPLETE_SELECTOR:
            return self.complete_clickable
        if selector == CARD_BODY_SELECTOR:
            slot_num = index + 1
            if (
                self.fail_confirm_slot != slot_num
                and slot_num >= self.card_click_registers_from
            ):
                self.selected_count += 1
            return True
        if sn == 'frame' and selector == CONFIRM_BUTTON_SELECTOR:
            return self.picker_confirm_clickable
        if selector == PUBLISH_ACTION_SELECTOR:
            return self.publish_clickable
        if sn == 'page' and selector == PUBLISH_CONFIRM_SELECTOR:
            return self.publish_confirm_clickable
        return True

    async def frame_by_url_substring(self, url_substring: str) -> Any | None:
        self.events.append(f'frame_by_url_substring:{url_substring}')
        return (
            {'kind': 'frame', 'substring': url_substring}
            if self.frame_found
            else None
        )

    async def set_file_chooser_files(
        self, trigger_selector: str, files: list[str], *, scope: Any = None
    ) -> bool:
        self.events.append(
            f'set_file_chooser_files:{self._scope_name(scope)}:{trigger_selector}'
        )
        if not self.file_chooser_ok:
            return False
        self.chosen_files.extend(files)
        return True

    async def wait_for_text(
        self, text: str, *, scope: Any = None, timeout_ms: int = 15_000
    ) -> bool:
        _ = timeout_ms
        self.events.append(f'wait_for_text:{self._scope_name(scope)}:{text}')
        if text == UPLOAD_DIALOG_TEXT:
            return self.upload_dialog_opens
        if '个文件上传成功' in text:
            return self.upload_result_ok
        if text.startswith('确定（'):
            return f'确定（{self.selected_count}）' == text
        if text == PUBLISH_DIALOG_TITLE:
            return self.publish_dialog_opens
        return True

    async def reload(self) -> None:
        self.events.append('reload')
        self.reloaded = True

    async def evaluate(self, script: str, *, scope: Any = None) -> Any:
        sn = self._scope_name(scope)
        if script == ALL_SUCAI_SCAN_JS:
            self.events.append('evaluate:page:ALL_SUCAI_SCAN_JS')
            if self.raise_on_scan is not None:
                raise self.raise_on_scan
            return self.after_payload if self.reloaded else self.before_payload
        if script == PROBE_FRAME_URL_JS:
            self.events.append(f'evaluate:{sn}:frame_url')
            return self.frame_url
        if script == PROBE_UPLOADED_CARDS_JS:
            self.events.append(f'evaluate:{sn}:uploaded_cards')
            return self.cards
        if script == PROBE_CONFIRM_BUTTON_JS:
            self.events.append(f'evaluate:{sn}:confirm_button')
            return (
                self.stuck_confirm_label
                if self.selected_count == 0
                else f'确定（{self.selected_count}）'
            )
        if script == PROBE_PUBLISH_DIALOG_JS:
            self.events.append(f'evaluate:{sn}:publish_dialog')
            return {
                'open': self.publish_dialog_opens,
                'has_body': self.publish_dialog_opens,
                'text': PUBLISH_DIALOG_TITLE
                if self.publish_dialog_opens
                else '',
            }
        self.events.append(f'evaluate:{sn}:other')
        return ''


def _session(*, logged_in: bool = True) -> VerifiedSession:
    return VerifiedSession(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        is_logged_in=logged_in,
        verified_route=VERIFIED_ALL_SUCAI_ROUTE if logged_in else None,
    )


def test_protocol_conformance_passes() -> None:
    assert_writeback_transport_protocol(SucaiWritebackTransport)
    assert isinstance(FakeSucaiDriver(), SucaiPageDriver)


async def test_full_happy_path_exact_event_order_for_5_slots() -> None:
    driver, paths = FakeSucaiDriver(), _slot_paths(5)
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, paths, _session())

    assert isinstance(outcome, SucaiWriteOutcome)
    assert (
        isinstance(outcome.result, WriteExecutionResult)
        and outcome.result.published
    )
    assert outcome.result.uploaded_url == _slot_src(1)
    assert outcome.result.uploaded_image_id == f'img-acme-{ITEM_ID}-1'
    assert (
        outcome.detail.published and outcome.detail.confirm_label == '确定（5）'
    )
    assert len(outcome.detail.slots) == 5 and all(
        s.staged and s.published and s.readback_verified
        for s in outcome.detail.slots
    )
    assert (
        outcome.detail.readback is not None and outcome.detail.readback.matched
    )
    assert driver.chosen_files == paths and driver.reloaded

    slot_evs = [
        ev
        for i in range(5)
        for ev in (
            f'click:frame:{CARD_BODY_SELECTOR}:{i}',
            f'wait_for_text:frame:确定（{i + 1}）',
            'evaluate:frame:confirm_button',
        )
    ]
    assert driver.events == [
        f'open_page:{ALL_SUCAI_ROUTE_SPEC.page_url}',
        'evaluate:page:ALL_SUCAI_SCAN_JS',
        f'find_row_by_item_id:{ITEM_ID}',
        f'click:row:{ALL_SUCAI_ROUTE_SPEC.empty_slot_selector}',
        f'wait_for_text:page:{UPLOAD_DIALOG_TEXT}',
        f'click:page:{UPLOAD_MATERIAL_SELECTOR}',
        f'frame_by_url_substring:{SELECTOR_IFRAME_SUBSTRING}',
        'evaluate:frame:frame_url',
        f'set_file_chooser_files:frame:{LOCAL_UPLOAD_SELECTOR}',
        'wait_for_text:frame:5 个文件上传成功',
        f'click:frame:{UPLOAD_COMPLETE_SELECTOR}',
        'evaluate:frame:uploaded_cards',
        *slot_evs,
        f'click:frame:{CONFIRM_BUTTON_SELECTOR}',
        f'click:row:{PUBLISH_ACTION_SELECTOR}',
        f'wait_for_text:page:{PUBLISH_DIALOG_TITLE}',
        'evaluate:page:publish_dialog',
        f'click:page:{PUBLISH_CONFIRM_SELECTOR}',
        'reload',
        'evaluate:page:ALL_SUCAI_SCAN_JS',
    ]


async def test_single_slot_m14_execute_writeback_integration() -> None:
    cards = _uploaded_cards(1)
    driver = FakeSucaiDriver(
        cards=cards,
        before_payload=_scan_payload(empty_count=5),
        after_payload=_after_from_cards(cards, empty_count=4),
    )
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)

    async def _sess(_sid: str) -> VerifiedSession:
        return _session()

    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='cand-1',
        candidate_image_path=_slot_paths(1)[0],
        state=ItemStateSnapshot(
            status=WorkbenchItemStatus.PENDING_WRITEBACK,
            ai_outcome=AIOutcome.PASS,
            human_decision=HumanDecision.APPROVE,
        ),
    )
    out = await execute_writeback(
        req,
        WritebackContract(
            channel='cdp',
            transport=transport,
            verified_route=VERIFIED_ALL_SUCAI_ROUTE,
            session_provider=_sess,
        ),
    )
    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    assert out.after_snapshot is not None and out.after_snapshot.reloaded


async def test_confirm_button_plain_determines_slot_failure() -> None:
    driver = FakeSucaiDriver(fail_confirm_slot=1, stuck_confirm_label='确定')
    res = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4(STORE_ID, ITEM_ID, _slot_paths(1)[0], _session())

    assert isinstance(res, WritebackGate)
    assert res.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    assert 'Slot 1' in res.detail and '确定' in res.detail
    assert 'reload' not in driver.events
    assert f'click:row:{PUBLISH_ACTION_SELECTOR}' not in driver.events


async def test_slot_3_of_5_confirm_not_incrementing_fails_that_slot() -> None:
    driver = FakeSucaiDriver(fail_confirm_slot=3)
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(5), _session())

    assert isinstance(outcome.result, WritebackGate)
    assert (
        outcome.result.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    )
    assert (
        'Slot 3' in outcome.result.detail
        and '确定（2）' in outcome.result.detail
    )
    assert 'reload' not in driver.events


async def test_publish_dialog_cancelled_returns_gate_not_success() -> None:
    driver = FakeSucaiDriver(publish_confirm_clickable=False)
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(5), _session())

    assert isinstance(outcome.result, WritebackGate)
    assert (
        outcome.result.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    )
    assert outcome.detail.published is False and len(outcome.detail.slots) == 5
    assert all(s.staged and not s.published for s in outcome.detail.slots)
    assert 'reload' not in driver.events


async def test_publish_action_or_dialog_missing_returns_gate() -> None:
    for kw in ({'publish_clickable': False}, {'publish_dialog_opens': False}):
        driver = FakeSucaiDriver(**kw)
        res = await SucaiWritebackTransport(
            driver, store_name=STORE_NAME
        ).write_main_3_4(STORE_ID, ITEM_ID, _slot_paths(1)[0], _session())
        assert isinstance(res, WritebackGate)
        assert res.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
        assert 'reload' not in driver.events


async def test_login_wall_is_own_gate_code_and_snapshot_sentinel() -> None:
    driver = FakeSucaiDriver(before_payload=_scan_payload(login_wall=True))
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)

    res = await transport.write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(res, WritebackGate)
    assert res.code is WritebackGateCode.SECURITY_CHECK_REQUIRED
    assert 'login wall' in res.detail.lower()

    snap = await transport.read_item_snapshot(STORE_ID, ITEM_ID)
    assert (
        snap.item_id == '<unresolved:login_wall>' and 'LOGIN_WALL' in snap.title
    )


async def test_fail_closed_page_shape_and_driver_errors() -> None:
    shape_cases = (
        (
            {'missing_icestark': True},
            WritebackGateCode.ITEM_MISMATCH,
            '#icestarkNode',
        ),
        ({'td_count': 4}, WritebackGateCode.ITEM_MISMATCH, '4 cells'),
        ({'include_row': False}, WritebackGateCode.ITEM_MISMATCH, ITEM_ID),
    )
    for kw, code, txt in shape_cases:
        drv = FakeSucaiDriver(before_payload=_scan_payload(**kw))
        res = await SucaiWritebackTransport(
            drv, store_name=STORE_NAME
        ).write_main_3_4(STORE_ID, ITEM_ID, _slot_paths(1)[0], _session())
        assert (
            isinstance(res, WritebackGate)
            and res.code is code
            and txt in res.detail
        )

    route_cases = (
        (
            {'frame_found': False},
            True,
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            SELECTOR_IFRAME_SUBSTRING,
        ),
        (
            {'frame_url': f'https://{LEGACY_UPSTREAM_IFRAME_HOST}/s'},
            True,
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            LEGACY_UPSTREAM_IFRAME_HOST,
        ),
        (
            {'file_chooser_ok': False},
            True,
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            LOCAL_UPLOAD_SELECTOR,
        ),
        (
            {'raise_on_open': RuntimeError('cdp dropped')},
            True,
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            'cdp dropped',
        ),
        (
            {},
            False,
            WritebackGateCode.SESSION_UNAVAILABLE,
            'is_logged_in=False',
        ),
    )
    for drv_kw, logged, code, txt in route_cases:
        res = await SucaiWritebackTransport(
            FakeSucaiDriver(**drv_kw), store_name=STORE_NAME
        ).write_main_3_4(
            STORE_ID, ITEM_ID, _slot_paths(1)[0], _session(logged_in=logged)
        )
        assert (
            isinstance(res, WritebackGate)
            and res.code is code
            and txt in res.detail
        )

    snap = await SucaiWritebackTransport(
        FakeSucaiDriver(raise_on_open=RuntimeError('cdp dropped')),
        store_name=STORE_NAME,
    ).read_item_snapshot(STORE_ID, ITEM_ID)
    assert snap.item_id == '<unresolved:open_page_failed>'


async def test_readback_rejection_surfaces_locked_gate_through_transport() -> (
    None
):
    cards = _uploaded_cards(1)
    driver = FakeSucaiDriver(
        cards=cards,
        before_payload=_scan_payload(empty_count=5),
        after_payload=_scan_payload(
            td3_images=[
                {
                    'src': f'{CDN_BASE}/O1CN01unrelated_!!{ITEM_ID}.jpg_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                    'image_id': 'img-unrelated',
                }
            ],
            empty_count=4,
        ),
    )
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)
    outcome = await transport.write_main_3_4_many(
        STORE_ID, ITEM_ID, _slot_paths(1), _session()
    )

    assert isinstance(outcome.result, WritebackGate)
    assert outcome.result.code is WritebackGateCode.READBACK_MISMATCH_LOCKED
    assert outcome.detail.readback is not None
    assert outcome.detail.readback.reason is ReadbackMismatchReason.WRONG_IMAGE


async def test_additional_gates_capacity_timeout_and_execute_writeback_sentinel() -> (
    None
):
    over_max = await SucaiWritebackTransport(
        FakeSucaiDriver()
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(6), _session())
    assert isinstance(over_max.result, WritebackGate)
    assert over_max.result.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE

    full_driver = FakeSucaiDriver(
        before_payload=_scan_payload(td3_images=_td3_row_imgs(5), empty_count=0)
    )
    full_res = await SucaiWritebackTransport(full_driver).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(full_res, WritebackGate)
    assert full_res.code is WritebackGateCode.ALREADY_HAS_3_4

    timeout_res = await SucaiWritebackTransport(
        FakeSucaiDriver(upload_result_ok=False)
    ).write_main_3_4(STORE_ID, ITEM_ID, _slot_paths(1)[0], _session())
    assert isinstance(timeout_res, WritebackGate)
    assert timeout_res.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert '个文件上传成功' in timeout_res.detail

    transport = SucaiWritebackTransport(
        FakeSucaiDriver(before_payload=_scan_payload(login_wall=True)),
        store_name=STORE_NAME,
    )

    async def _sess(_sid: str) -> VerifiedSession:
        return _session()

    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='cand-login',
        candidate_image_path=_slot_paths(1)[0],
        state=ItemStateSnapshot(
            status=WorkbenchItemStatus.PENDING_WRITEBACK,
            ai_outcome=AIOutcome.PASS,
            human_decision=HumanDecision.APPROVE,
        ),
    )
    out = await execute_writeback(
        req,
        WritebackContract(
            channel='cdp',
            transport=transport,
            verified_route=VERIFIED_ALL_SUCAI_ROUTE,
            session_provider=_sess,
        ),
    )
    assert out.resolution is GateResolution.HUMAN_REQUIRED
    assert out.gate is not None
    assert out.gate.code is WritebackGateCode.ITEM_MISMATCH
    assert out.before_snapshot is not None
    assert 'LOGIN_WALL' in out.before_snapshot.title


async def test_selects_new_cards_by_filename_when_old_materials_precede() -> (
    None
):
    new_cards = [
        {**c, 'dom_index': 3 + i} for i, c in enumerate(_uploaded_cards(5))
    ]
    driver = FakeSucaiDriver(
        cards=_old_cards(3) + new_cards,
        before_payload=_scan_payload(empty_count=5),
        after_payload=_after_from_cards(new_cards, empty_count=0),
    )
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(5), _session())

    assert _clicked_card_indices(driver) == [3, 4, 5, 6, 7]
    assert isinstance(outcome.result, WriteExecutionResult)
    assert outcome.result.published is True
    assert outcome.result.uploaded_url == new_cards[0]['src']
    assert outcome.result.uploaded_image_id == new_cards[0]['image_id']
    assert all(
        s.matched_by == 'container_leaf_text' for s in outcome.detail.slots
    )


async def test_old_material_sharing_src_prefix_does_not_steal_match() -> None:
    old_prefix = _card(
        0,
        src=f'{CDN_BASE}/O1CN01slot1_!!{ITEM_ID}_old_copy.jpg',
        image_id='img-old-prefix',
        text='old_prefix_asset.jpg',
    )
    new_card = {**_uploaded_cards(1)[0], 'dom_index': 1}
    driver = FakeSucaiDriver(
        cards=[old_prefix, new_card],
        before_payload=_scan_payload(empty_count=5),
        after_payload=_after_from_cards([new_card], empty_count=4),
    )
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(1), _session())

    assert _clicked_card_indices(driver) == [1]
    assert isinstance(outcome.result, WriteExecutionResult)
    assert outcome.result.published is True


async def test_missing_filename_on_cards_fails_without_publishing() -> None:
    driver = FakeSucaiDriver(
        cards=_old_cards(3, prefix='unrelated_old'),
        before_payload=_scan_payload(empty_count=5),
    )
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(1), _session())

    assert isinstance(outcome.result, WritebackGate)
    assert outcome.result.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert f'1_{ITEM_ID}_1.jpg' in outcome.result.detail
    assert f'click:row:{PUBLISH_ACTION_SELECTOR}' not in driver.events
    assert 'reload' not in driver.events


async def test_card_matches_img_alt_title_normalized_and_order_fallback() -> (
    None
):
    cards = [
        *_old_cards(1, prefix='unrelated'),
        _card(1, src=_slot_src(1), image_id='img-1', alt=f'1_{ITEM_ID}_1.jpg'),
        _card(
            2, src=_slot_src(2), image_id='img-2', title=f'1_{ITEM_ID}_2.jpg'
        ),
        _card(
            3, src=_slot_src(3), image_id='img-3', text=f'  1_{ITEM_ID}_3.JPG  '
        ),
        _card(4, src=_slot_src(4), image_id='img-4', text=f'1_{ITEM_ID}_4...'),
    ]
    driver = FakeSucaiDriver(
        cards=cards,
        before_payload=_scan_payload(empty_count=5),
        after_payload=_after_from_cards(cards[1:], empty_count=1),
    )
    outcome = await SucaiWritebackTransport(
        driver, store_name=STORE_NAME
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(4), _session())

    assert isinstance(outcome.result, WriteExecutionResult)
    slots = outcome.detail.slots
    assert [s.matched_by for s in slots] == [
        'img_alt',
        'img_title',
        'container_leaf_text',
        'container_leaf_text_truncated',
    ]
    assert f"expected='1_{ITEM_ID}_3.jpg'" in slots[2].match_evidence
    assert f"candidate='1_{ITEM_ID}_3.jpg'" in slots[2].match_evidence
    assert f"candidate='1_{ITEM_ID}_4...'" in slots[3].match_evidence

    fb_drv = FakeSucaiDriver(
        cards=[_card(0, src=_slot_src(1), image_id='img-fb')],
        before_payload=_scan_payload(empty_count=5),
    )
    fb_out = await SucaiWritebackTransport(
        fb_drv, store_name=STORE_NAME, allow_order_fallback=True
    ).write_main_3_4_many(STORE_ID, ITEM_ID, _slot_paths(1), _session())
    assert isinstance(fb_out.result, WriteExecutionResult)
    assert fb_out.detail.slots[0].matched_by == 'order'
    assert 'matched_by=order' in fb_out.detail.slots[0].match_evidence
