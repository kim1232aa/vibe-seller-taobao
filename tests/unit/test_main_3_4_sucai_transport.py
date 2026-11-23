"""Offline unit tests for SucaiWritebackTransport and step actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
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


def _uploaded_cards(count: int = 5) -> list[dict[str, Any]]:
    return [
        {
            'src': f'{CDN_BASE}/O1CN01slot{idx}_!!{ITEM_ID}.jpg',
            'image_id': f'img-acme-{ITEM_ID}-{idx}',
        }
        for idx in range(1, count + 1)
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
        return {
            'error': 'LOGIN_REQUIRED',
            'evidence': 'Login wall detected on https://login.taobao.test/',
        }
    if missing_icestark:
        return {
            'error': 'PAGE_SHAPE_UNEXPECTED',
            'evidence': 'Missing #icestarkNode container',
        }
    if not include_row:
        return {
            'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
            'pagination_text': '共 0 件商品',
            'rows': [],
        }
    row: dict[str, Any] = {
        'td_count': td_count,
        'td1_text': f'Acme Cotton Tee\nID:{item_id}',
        'td2_images': [f'{CDN_BASE}/1_1_main.jpg_320x320q80_.webp'],
        'td3_images': td3_images or [],
        'td3_empty_count': empty_count,
        'td4_text': '发布\n商品装修',
    }
    return {
        'page_url': ALL_SUCAI_ROUTE_SPEC.page_url,
        'pagination_text': '共 1 件商品',
        'rows': [row],
    }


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
            after_imgs = [
                {
                    'src': f'{c["src"]}_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                    'image_id': c['image_id'],
                }
                for c in self.cards
            ]
            self.after_payload = _scan_payload(
                td3_images=after_imgs,
                empty_count=max(0, 5 - len(after_imgs)),
            )

    def _scope_name(self, scope: Any) -> str:
        if scope is None:
            return 'page'
        if isinstance(scope, dict) and scope.get('kind') == 'row':
            return 'row'
        if isinstance(scope, dict) and scope.get('kind') == 'frame':
            return 'frame'
        return 'other'

    async def open_page(self, url: str) -> None:
        self.events.append(f'open_page:{url}')
        if self.raise_on_open is not None:
            raise self.raise_on_open

    async def find_row_by_item_id(self, item_id: str) -> Any | None:
        self.events.append(f'find_row_by_item_id:{item_id}')
        if not self.row_present:
            return None
        return {'kind': 'row', 'item_id': item_id}

    async def click(
        self,
        selector: str,
        *,
        scope: Any = None,
        index: int = 0,
    ) -> bool:
        scope_name = self._scope_name(scope)
        suffix = f':{index}' if selector == CARD_BODY_SELECTOR else ''
        self.events.append(f'click:{scope_name}:{selector}{suffix}')
        if selector == ALL_SUCAI_ROUTE_SPEC.empty_slot_selector:
            return self.empty_slot_clickable
        if selector == UPLOAD_MATERIAL_SELECTOR:
            return self.upload_material_clickable
        if selector == UPLOAD_COMPLETE_SELECTOR:
            return self.complete_clickable
        if selector == CARD_BODY_SELECTOR:
            slot_num = index + 1
            if self.fail_confirm_slot == slot_num:
                return True
            if slot_num >= self.card_click_registers_from:
                self.selected_count += 1
            return True
        if scope_name == 'frame' and selector == CONFIRM_BUTTON_SELECTOR:
            return self.picker_confirm_clickable
        if selector == PUBLISH_ACTION_SELECTOR:
            return self.publish_clickable
        if scope_name == 'page' and selector == PUBLISH_CONFIRM_SELECTOR:
            return self.publish_confirm_clickable
        return True

    async def frame_by_url_substring(self, url_substring: str) -> Any | None:
        self.events.append(f'frame_by_url_substring:{url_substring}')
        if not self.frame_found:
            return None
        return {'kind': 'frame', 'substring': url_substring}

    async def set_file_chooser_files(
        self,
        trigger_selector: str,
        files: list[str],
        *,
        scope: Any = None,
    ) -> bool:
        self.events.append(
            f'set_file_chooser_files:{self._scope_name(scope)}:{trigger_selector}'
        )
        if not self.file_chooser_ok:
            return False
        self.chosen_files.extend(files)
        return True

    async def wait_for_text(
        self,
        text: str,
        *,
        scope: Any = None,
        timeout_ms: int = 15_000,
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
        scope_name = self._scope_name(scope)
        if script == ALL_SUCAI_SCAN_JS:
            self.events.append('evaluate:page:ALL_SUCAI_SCAN_JS')
            if self.raise_on_scan is not None:
                raise self.raise_on_scan
            return self.after_payload if self.reloaded else self.before_payload
        if script == PROBE_FRAME_URL_JS:
            self.events.append(f'evaluate:{scope_name}:frame_url')
            return self.frame_url
        if script == PROBE_UPLOADED_CARDS_JS:
            self.events.append(f'evaluate:{scope_name}:uploaded_cards')
            return self.cards
        if script == PROBE_CONFIRM_BUTTON_JS:
            self.events.append(f'evaluate:{scope_name}:confirm_button')
            if self.selected_count == 0:
                return self.stuck_confirm_label
            return f'确定（{self.selected_count}）'
        if script == PROBE_PUBLISH_DIALOG_JS:
            self.events.append(f'evaluate:{scope_name}:publish_dialog')
            return {
                'open': self.publish_dialog_opens,
                'has_body': self.publish_dialog_opens,
                'text': PUBLISH_DIALOG_TITLE
                if self.publish_dialog_opens
                else '',
            }
        self.events.append(f'evaluate:{scope_name}:other')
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
    driver = FakeSucaiDriver()
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)
    paths = _slot_paths(5)

    outcome = await transport.write_main_3_4_many(
        STORE_ID, ITEM_ID, paths, _session()
    )

    assert isinstance(outcome, SucaiWriteOutcome)
    assert isinstance(outcome.result, WriteExecutionResult)
    assert outcome.result.published is True
    assert (
        outcome.result.uploaded_url == f'{CDN_BASE}/O1CN01slot1_!!{ITEM_ID}.jpg'
    )
    assert outcome.result.uploaded_image_id == f'img-acme-{ITEM_ID}-1'
    assert outcome.detail.published is True
    assert outcome.detail.confirm_label == '确定（5）'
    assert len(outcome.detail.slots) == 5
    assert all(
        s.staged and s.published and s.readback_verified
        for s in outcome.detail.slots
    )
    assert outcome.detail.readback is not None
    assert outcome.detail.readback.matched is True
    assert driver.chosen_files == paths
    assert driver.reloaded is True

    expected_events = [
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
    ]
    for idx in range(5):
        expected_events.extend([
            f'click:frame:{CARD_BODY_SELECTOR}:{idx}',
            f'wait_for_text:frame:确定（{idx + 1}）',
            'evaluate:frame:confirm_button',
        ])
    expected_events.extend([
        f'click:frame:{CONFIRM_BUTTON_SELECTOR}',
        f'click:row:{PUBLISH_ACTION_SELECTOR}',
        f'wait_for_text:page:{PUBLISH_DIALOG_TITLE}',
        'evaluate:page:publish_dialog',
        f'click:page:{PUBLISH_CONFIRM_SELECTOR}',
        'reload',
        'evaluate:page:ALL_SUCAI_SCAN_JS',
    ])
    assert driver.events == expected_events


async def test_single_slot_m14_execute_writeback_integration() -> None:
    cards = _uploaded_cards(1)
    driver = FakeSucaiDriver(
        cards=cards,
        before_payload=_scan_payload(empty_count=5),
        after_payload=_scan_payload(
            td3_images=[
                {
                    'src': f'{cards[0]["src"]}_320x320q80_.webp',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                    'image_id': cards[0]['image_id'],
                }
            ],
            empty_count=4,
        ),
    )
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)

    async def _sess(_sid: str) -> VerifiedSession:
        return _session()

    req_state = ItemStateSnapshot(
        status=WorkbenchItemStatus.PENDING_WRITEBACK,
        ai_outcome=AIOutcome.PASS,
        human_decision=HumanDecision.APPROVE,
    )
    req = WritebackRequest(
        store_id=STORE_ID,
        store_name=STORE_NAME,
        item_id=ITEM_ID,
        candidate_id='cand-1',
        candidate_image_path=_slot_paths(1)[0],
        state=req_state,
    )
    contract = WritebackContract(
        transport=transport,
        verified_route=VERIFIED_ALL_SUCAI_ROUTE,
        session_provider=_sess,
    )
    out = await execute_writeback(req, contract)

    assert out.resolution is GateResolution.RESOLVED
    assert out.item_status is WorkbenchItemStatus.DONE
    assert out.after_snapshot is not None
    assert out.after_snapshot.reloaded is True


async def test_confirm_button_plain_determines_slot_failure() -> None:
    driver = FakeSucaiDriver(fail_confirm_slot=1, stuck_confirm_label='确定')
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)

    res = await transport.write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )

    assert isinstance(res, WritebackGate)
    assert res.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    assert 'Slot 1' in res.detail
    assert '确定' in res.detail
    assert 'reload' not in driver.events
    assert f'click:row:{PUBLISH_ACTION_SELECTOR}' not in driver.events


async def test_slot_3_of_5_confirm_not_incrementing_fails_that_slot() -> None:
    driver = FakeSucaiDriver(fail_confirm_slot=3)
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)

    outcome = await transport.write_main_3_4_many(
        STORE_ID, ITEM_ID, _slot_paths(5), _session()
    )

    assert isinstance(outcome.result, WritebackGate)
    assert (
        outcome.result.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    )
    assert 'Slot 3' in outcome.result.detail
    assert '确定（2）' in outcome.result.detail
    assert 'reload' not in driver.events


async def test_publish_dialog_cancelled_returns_gate_not_success() -> None:
    driver = FakeSucaiDriver(publish_confirm_clickable=False)
    transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)

    outcome = await transport.write_main_3_4_many(
        STORE_ID, ITEM_ID, _slot_paths(5), _session()
    )

    assert isinstance(outcome.result, WritebackGate)
    assert (
        outcome.result.code is WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
    )
    assert outcome.detail.published is False
    assert len(outcome.detail.slots) == 5
    assert all(s.staged and not s.published for s in outcome.detail.slots)
    assert 'reload' not in driver.events


async def test_publish_action_or_dialog_missing_returns_gate() -> None:
    for overrides in (
        {'publish_clickable': False},
        {'publish_dialog_opens': False},
    ):
        driver = FakeSucaiDriver(**overrides)
        transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)
        res = await transport.write_main_3_4(
            STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
        )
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
    assert snap.item_id == '<unresolved:login_wall>'
    assert 'LOGIN_WALL' in snap.title


async def test_fail_closed_page_shape_and_driver_errors() -> None:
    cases = (
        (
            {'missing_icestark': True},
            WritebackGateCode.ITEM_MISMATCH,
            '#icestarkNode',
        ),
        ({'td_count': 4}, WritebackGateCode.ITEM_MISMATCH, '4 cells'),
        ({'include_row': False}, WritebackGateCode.ITEM_MISMATCH, ITEM_ID),
    )
    for payload_kw, expected_code, expected_text in cases:
        driver = FakeSucaiDriver(before_payload=_scan_payload(**payload_kw))
        transport = SucaiWritebackTransport(driver, store_name=STORE_NAME)
        res = await transport.write_main_3_4(
            STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
        )
        assert isinstance(res, WritebackGate)
        assert res.code is expected_code
        assert expected_text in res.detail

    no_frame = FakeSucaiDriver(frame_found=False)
    gate_frame = await SucaiWritebackTransport(no_frame).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(gate_frame, WritebackGate)
    assert gate_frame.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert SELECTOR_IFRAME_SUBSTRING in gate_frame.detail

    legacy_frame = FakeSucaiDriver(
        frame_url=f'https://{LEGACY_UPSTREAM_IFRAME_HOST}/selector'
    )
    gate_legacy = await SucaiWritebackTransport(legacy_frame).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(gate_legacy, WritebackGate)
    assert gate_legacy.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert LEGACY_UPSTREAM_IFRAME_HOST in gate_legacy.detail

    no_upload = FakeSucaiDriver(file_chooser_ok=False)
    gate_upload = await SucaiWritebackTransport(no_upload).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(gate_upload, WritebackGate)
    assert gate_upload.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert LOCAL_UPLOAD_SELECTOR in gate_upload.detail

    boom = FakeSucaiDriver(raise_on_open=RuntimeError('cdp dropped'))
    boom_transport = SucaiWritebackTransport(boom, store_name=STORE_NAME)
    snap = await boom_transport.read_item_snapshot(STORE_ID, ITEM_ID)
    assert snap.item_id == '<unresolved:open_page_failed>'
    gate_boom = await boom_transport.write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(gate_boom, WritebackGate)
    assert gate_boom.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE

    no_sess = await SucaiWritebackTransport(FakeSucaiDriver()).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session(logged_in=False)
    )
    assert isinstance(no_sess, WritebackGate)
    assert no_sess.code is WritebackGateCode.SESSION_UNAVAILABLE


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
        before_payload=_scan_payload(
            td3_images=[
                {
                    'src': f'{CDN_BASE}/O1CN01ex{i}_!!{ITEM_ID}.jpg',
                    'naturalWidth': 240,
                    'naturalHeight': 320,
                }
                for i in range(1, 6)
            ],
            empty_count=0,
        )
    )
    full_res = await SucaiWritebackTransport(full_driver).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(full_res, WritebackGate)
    assert full_res.code is WritebackGateCode.ALREADY_HAS_3_4

    timeout_driver = FakeSucaiDriver(upload_result_ok=False)
    timeout_res = await SucaiWritebackTransport(timeout_driver).write_main_3_4(
        STORE_ID, ITEM_ID, _slot_paths(1)[0], _session()
    )
    assert isinstance(timeout_res, WritebackGate)
    assert timeout_res.code is WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
    assert '个文件上传成功' in timeout_res.detail

    login_driver = FakeSucaiDriver(
        before_payload=_scan_payload(login_wall=True)
    )
    transport = SucaiWritebackTransport(login_driver, store_name=STORE_NAME)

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


def test_source_modules_contain_no_playwright_or_windows_hardcoding() -> None:
    root = Path(__file__).resolve().parents[2] / 'app' / 'main_3_4'
    for name in ('sucai_steps.py', 'sucai_readback.py', 'sucai_transport.py'):
        src = (root / name).read_text(encoding='utf-8')
        assert 'import playwright' not in src
        assert 'from playwright' not in src
        assert '.exe' not in src
        assert 'C:\\' not in src
