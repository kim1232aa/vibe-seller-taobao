"""Driver protocol and verified step actions for Qianniu ``all_sucai``.

No Playwright import, no browser launch, and no network calls live here.
Every browser interaction goes through the injected :class:`SucaiPageDriver`,
and all page-level DOM/login/table parsing delegates to
``app.main_3_4.scanner`` (``ALL_SUCAI_SCAN_JS`` and
``parse_all_sucai_payload``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import inspect
import re
from typing import Any, Protocol, runtime_checkable

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    DEFAULT_MANUAL_UPLOAD_URL,
    LEGACY_UPSTREAM_IFRAME_HOST,
    VERIFIED_SELECTOR_IFRAME_PATH,
    AllSucaiRouteSpec,
)
from app.main_3_4.scanner import (
    ALL_SUCAI_SCAN_JS,
    ScanErrorCode,
    ScannedPageResult,
    ScannedWorkbenchItem,
    parse_all_sucai_payload,
    strip_image_thumbnail_suffix,
)
from app.main_3_4.writeback import (
    MeasuredSlotImage,
    WritebackGate,
    WritebackGateCode,
)
from app.taobao_publish.submit_contract import GateResolution

SELECTOR_IFRAME_SUBSTRING = 'crs-qn/sucai-selector-ng'
assert SELECTOR_IFRAME_SUBSTRING in VERIFIED_SELECTOR_IFRAME_PATH

UPLOAD_DIALOG_TEXT = '选择图片'
UPLOAD_MATERIAL_SELECTOR = 'text=上传素材'
LOCAL_UPLOAD_SELECTOR = 'text=本地上传'
UPLOAD_SUCCESS_SUFFIX = '个文件上传成功'
UPLOAD_COMPLETE_SELECTOR = 'text=完成'
CARD_BODY_SELECTOR = '.image-card'
CONFIRM_BUTTON_SELECTOR = 'button:has-text("确定")'
PUBLISH_ACTION_SELECTOR = f'text={ALL_SUCAI_ROUTE_SPEC.publish_action_text}'
PUBLISH_DIALOG_TITLE = '提交主图修改'
PUBLISH_DIALOG_BODY_TEXT = '提交后，前台商详页及商品发布页主图信息将同步修改'
PUBLISH_CONFIRM_SELECTOR = 'button:has-text("确定")'

DEFAULT_UPLOAD_TIMEOUT_MS = 60_000
DEFAULT_DIALOG_TIMEOUT_MS = 15_000

_CONFIRM_COUNT_RE = re.compile(r'^确定\s*[（(]\s*([0-9]+)\s*[)）]$')

PROBE_FRAME_URL_JS = '(() => window.location.href || "")()'

PROBE_PAGE_TEXT_JS = (
    '(() => (document.body ? (document.body.innerText || "").slice(0, 400)'
    ' : ""))()'
)

PROBE_UPLOADED_CARDS_JS = """(() => {
  const cards = Array.from(
    document.querySelectorAll('.image-card, img.image-item')
  );
  const out = [];
  for (const node of cards) {
    const img = node.tagName === 'IMG'
      ? node
      : node.querySelector('img.image-item, img');
    if (!img) continue;
    const src = img.getAttribute('src') || img.src || '';
    const imageId = img.getAttribute('data-image-id')
      || img.getAttribute('data-id')
      || node.getAttribute('data-image-id')
      || node.getAttribute('data-id')
      || img.id
      || null;
    if (src || imageId) {
      out.push({src: src, image_id: imageId});
    }
  }
  return out;
})()"""

PROBE_CONFIRM_BUTTON_JS = """(() => {
  const buttons = Array.from(document.querySelectorAll('button'))
    .map((el) => (el.innerText || '').trim())
    .filter((text) => text.startsWith('确定'));
  return buttons.length ? buttons[buttons.length - 1] : '';
})()"""

PROBE_PUBLISH_DIALOG_JS = """(() => {
  const text = document.body ? (document.body.innerText || '') : '';
  return {
    open: text.includes('提交主图修改'),
    has_body: text.includes('提交后，前台商详页'),
    text: text.slice(0, 400)
  };
})()"""


@runtime_checkable
class SucaiPageDriver(Protocol):
    """Small browser-driver protocol for Qianniu ``all_sucai`` operations.

    ``scope`` is a driver-owned token: ``None`` targets the top-level page,
    a row token comes from :meth:`find_row_by_item_id`, and a frame token
    comes from :meth:`frame_by_url_substring`.
    """

    async def open_page(self, url: str) -> None: ...

    async def find_row_by_item_id(self, item_id: str) -> Any | None: ...

    async def click(
        self,
        selector: str,
        *,
        scope: Any = None,
        index: int = 0,
    ) -> bool: ...

    async def frame_by_url_substring(
        self, url_substring: str
    ) -> Any | None: ...

    async def set_file_chooser_files(
        self,
        trigger_selector: str,
        files: Sequence[str],
        *,
        scope: Any = None,
    ) -> bool: ...

    async def wait_for_text(
        self,
        text: str,
        *,
        scope: Any = None,
        timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
    ) -> bool: ...

    async def reload(self) -> None: ...

    async def evaluate(
        self,
        script: str,
        *,
        scope: Any = None,
    ) -> Any: ...


@dataclass(frozen=True)
class StagedPickerResult:
    """Outputs of staging 1..5 images inside the picker iframe."""

    uploaded_images: tuple[MeasuredSlotImage, ...]
    confirm_label: str


def make_gate(
    code: WritebackGateCode,
    *,
    step: str,
    selector: str,
    page_said: str,
    detail: str,
    download_path: str | None = None,
    manual_upload_url: str | None = DEFAULT_MANUAL_UPLOAD_URL,
) -> WritebackGate:
    """Build M14 ``WritebackGate`` with structured step/selector evidence."""
    evidence = (
        f'[step={step} selector={selector} page_said={page_said!r}] {detail}'
    )
    return WritebackGate(
        code=code,
        resolution=GateResolution.HUMAN_REQUIRED,
        detail=evidence,
        download_path=download_path,
        manual_upload_url=manual_upload_url,
    )


def parse_confirm_count(label: Any) -> int | None:
    """Parse ``N`` from ``确定（N）``; returns ``None`` for plain ``确定``."""
    if not isinstance(label, str):
        return None
    match = _CONFIRM_COUNT_RE.fullmatch(label.strip())
    if match is None:
        return None
    return int(match.group(1))


def extract_td3_image_ids(
    payload: Any,
) -> dict[str, tuple[str | None, ...]]:
    """Read optional ``image_id`` metadata per ``item_id`` from scan payload."""
    if not isinstance(payload, dict):
        return {}
    rows = payload.get('rows') or payload.get('items') or []
    if not isinstance(rows, list):
        return {}
    by_item: dict[str, tuple[str | None, ...]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        td1 = str(row.get('td1_text') or '')
        match = re.search(r'ID[:：]\s*([A-Za-z0-9_-]+)', td1)
        if not match:
            continue
        item_id = match.group(1).strip()
        raw_imgs = row.get('td3_images') or row.get('images') or []
        if not isinstance(raw_imgs, list):
            continue
        ids: list[str | None] = []
        for entry in raw_imgs:
            if isinstance(entry, dict):
                raw_id = entry.get('image_id') or entry.get('data_image_id')
                clean_id = str(raw_id).strip() if raw_id else None
                ids.append(clean_id)
            else:
                ids.append(None)
        by_item[item_id] = tuple(ids)
    return by_item


async def _read_page_evidence(
    driver: SucaiPageDriver, *, scope: Any = None
) -> str:
    try:
        res = driver.evaluate(PROBE_PAGE_TEXT_JS, scope=scope)
        text = await res if inspect.isawaitable(res) else res
        if isinstance(text, str) and text.strip():
            return text.strip()
    except Exception:
        pass
    return ''


async def scan_page_with_scanner(
    driver: SucaiPageDriver,
    *,
    page_url: str = ALL_SUCAI_ROUTE_SPEC.page_url,
    download_path: str | None = None,
) -> tuple[
    ScannedPageResult | None,
    dict[str, tuple[str | None, ...]],
    WritebackGate | None,
]:
    """Evaluate M17 ``ALL_SUCAI_SCAN_JS`` and parse via ``parse_all_sucai_payload``."""
    try:
        raw_res = driver.evaluate(ALL_SUCAI_SCAN_JS, scope=None)
        payload = await raw_res if inspect.isawaitable(raw_res) else raw_res
    except Exception as exc:
        return (
            None,
            {},
            make_gate(
                WritebackGateCode.ITEM_MISMATCH,
                step='scan_page',
                selector=ALL_SUCAI_ROUTE_SPEC.container_selector,
                page_said=f'{type(exc).__name__}: {exc}',
                detail='Failed to evaluate all_sucai DOM scan script',
                download_path=download_path,
                manual_upload_url=page_url,
            ),
        )

    scan_result = parse_all_sucai_payload(
        payload,
        current_url_or_query=page_url,
        raise_on_error=False,
    )
    if not scan_result.ok and scan_result.error is not None:
        err = scan_result.error
        if err.code == ScanErrorCode.LOGIN_REQUIRED:
            return (
                scan_result,
                {},
                make_gate(
                    WritebackGateCode.SECURITY_CHECK_REQUIRED,
                    step='scan_page',
                    selector='#login, #login-box, .login-box',
                    page_said=err.evidence or err.message,
                    detail=f'login wall detected: {err.message}',
                    download_path=download_path,
                    manual_upload_url=page_url,
                ),
            )
        return (
            scan_result,
            {},
            make_gate(
                WritebackGateCode.ITEM_MISMATCH,
                step='scan_page',
                selector=ALL_SUCAI_ROUTE_SPEC.container_selector,
                page_said=err.evidence or err.message,
                detail=err.message,
                download_path=download_path,
                manual_upload_url=page_url,
            ),
        )

    return scan_result, extract_td3_image_ids(payload), None


async def locate_target_row(
    driver: SucaiPageDriver,
    item_id: str,
    scan_result: ScannedPageResult,
    *,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
    download_path: str | None = None,
) -> tuple[ScannedWorkbenchItem | None, Any | None, WritebackGate | None]:
    """Locate the target item in scanned rows and obtain its driver row handle."""
    matched_item = next(
        (entry for entry in scan_result.items if entry.item_id == item_id),
        None,
    )
    if matched_item is None:
        available = [entry.item_id for entry in scan_result.items[:10]]
        return (
            None,
            None,
            make_gate(
                WritebackGateCode.ITEM_MISMATCH,
                step='locate_row',
                selector=spec.row_selector,
                page_said=f'observed item_ids={available}',
                detail=f'Item ID:{item_id} not found on all_sucai page',
                download_path=download_path,
                manual_upload_url=spec.page_url,
            ),
        )

    try:
        row = await driver.find_row_by_item_id(item_id)
    except Exception as exc:
        return (
            matched_item,
            None,
            make_gate(
                WritebackGateCode.ITEM_MISMATCH,
                step='locate_row',
                selector=spec.row_selector,
                page_said=f'{type(exc).__name__}: {exc}',
                detail=f'Driver failed locating row for ID:{item_id}',
                download_path=download_path,
                manual_upload_url=spec.page_url,
            ),
        )
    if row is None:
        return (
            matched_item,
            None,
            make_gate(
                WritebackGateCode.ITEM_MISMATCH,
                step='locate_row',
                selector=spec.row_selector,
                page_said=f'find_row_by_item_id({item_id!r}) returned None',
                detail=f'Row handle missing for ID:{item_id}',
                download_path=download_path,
                manual_upload_url=spec.page_url,
            ),
        )
    return matched_item, row, None


async def _open_selector_iframe(
    driver: SucaiPageDriver,
    row: Any,
    *,
    spec: AllSucaiRouteSpec,
    dialog_timeout_ms: int,
    download_path: str | None,
) -> tuple[Any | None, WritebackGate | None]:
    if not await driver.click(spec.empty_slot_selector, scope=row, index=0):
        page_said = await _read_page_evidence(driver, scope=row)
        return None, make_gate(
            WritebackGateCode.ITEM_MISMATCH,
            step='click_empty_slot',
            selector=spec.empty_slot_selector,
            page_said=page_said or 'empty slot missing or not clickable',
            detail='No clickable td[3] .image-empty slot found in row',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    if not await driver.wait_for_text(
        UPLOAD_DIALOG_TEXT, scope=None, timeout_ms=dialog_timeout_ms
    ):
        page_said = await _read_page_evidence(driver)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='open_upload_dialog',
            selector=f'text={UPLOAD_DIALOG_TEXT}',
            page_said=page_said or 'dialog text missing',
            detail=f'Upload dialog "{UPLOAD_DIALOG_TEXT}" did not open',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    if not await driver.click(UPLOAD_MATERIAL_SELECTOR, scope=None, index=0):
        page_said = await _read_page_evidence(driver)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='open_upload_material_tab',
            selector=UPLOAD_MATERIAL_SELECTOR,
            page_said=page_said or '上传素材 button missing',
            detail='Upload dialog did not expose 上传素材 control',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    frame = await driver.frame_by_url_substring(SELECTOR_IFRAME_SUBSTRING)
    if frame is None:
        page_said = await _read_page_evidence(driver)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='find_selector_iframe',
            selector=f'iframe[src*="{SELECTOR_IFRAME_SUBSTRING}"]',
            page_said=page_said or 'selector iframe missing',
            detail=(
                f'Iframe matching {SELECTOR_IFRAME_SUBSTRING} not found '
                f'(legacy {LEGACY_UPSTREAM_IFRAME_HOST} is unsupported)'
            ),
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    frame_url = await driver.evaluate(PROBE_FRAME_URL_JS, scope=frame)
    if isinstance(frame_url, str) and LEGACY_UPSTREAM_IFRAME_HOST in frame_url:
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='verify_selector_iframe',
            selector=f'iframe[src*="{SELECTOR_IFRAME_SUBSTRING}"]',
            page_said=frame_url,
            detail=(
                f'Rejected legacy iframe host {LEGACY_UPSTREAM_IFRAME_HOST}; '
                f'expected {SELECTOR_IFRAME_SUBSTRING}'
            ),
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )
    return frame, None


def _parse_uploaded_cards(raw_cards: Any) -> tuple[MeasuredSlotImage, ...]:
    if not isinstance(raw_cards, (list, tuple)):
        return ()
    cards: list[MeasuredSlotImage] = []
    for entry in raw_cards:
        if not isinstance(entry, dict):
            continue
        raw_url = str(entry.get('src') or entry.get('url') or '').strip()
        clean_url = strip_image_thumbnail_suffix(raw_url) if raw_url else ''
        raw_id = entry.get('image_id') or entry.get('data_image_id')
        clean_id = str(raw_id).strip() if raw_id else None
        if clean_url or clean_id:
            cards.append(
                MeasuredSlotImage(
                    url=clean_url or raw_url,
                    image_id=clean_id,
                )
            )
    return tuple(cards)


async def stage_images_in_picker(
    driver: SucaiPageDriver,
    row: Any,
    image_paths: Sequence[str],
    *,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
    upload_timeout_ms: int = DEFAULT_UPLOAD_TIMEOUT_MS,
    dialog_timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
    download_path: str | None = None,
) -> tuple[StagedPickerResult | None, WritebackGate | None]:
    """Open picker, upload 1..5 images, click card bodies, and click 确定.

    Clicking 确定 stages slots in ``td[3]`` form state only (落位 ≠ 生效);
    callers must run :func:`confirm_row_publish` before treating slots as
    persisted.
    """
    frame, gate = await _open_selector_iframe(
        driver,
        row,
        spec=spec,
        dialog_timeout_ms=dialog_timeout_ms,
        download_path=download_path,
    )
    if gate is not None or frame is None:
        return None, gate

    if not await driver.set_file_chooser_files(
        LOCAL_UPLOAD_SELECTOR, list(image_paths), scope=frame
    ):
        page_said = await _read_page_evidence(driver, scope=frame)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='local_upload',
            selector=LOCAL_UPLOAD_SELECTOR,
            page_said=page_said or 'local upload button or file chooser failed',
            detail='Local upload trigger missing or file chooser did not open',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    expected_upload_msg = f'{len(image_paths)} {UPLOAD_SUCCESS_SUFFIX}'
    if not await driver.wait_for_text(
        expected_upload_msg, scope=frame, timeout_ms=upload_timeout_ms
    ):
        page_said = await _read_page_evidence(driver, scope=frame)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='wait_upload_result',
            selector=f'text={expected_upload_msg}',
            page_said=page_said or 'upload result text never appeared',
            detail=f'Timed out waiting for "{expected_upload_msg}" in iframe',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    if not await driver.click(UPLOAD_COMPLETE_SELECTOR, scope=frame, index=0):
        page_said = await _read_page_evidence(driver, scope=frame)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='click_upload_complete',
            selector=UPLOAD_COMPLETE_SELECTOR,
            page_said=page_said or '完成 button missing',
            detail='Upload completion button 完成 not found in selector iframe',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    raw_cards = await driver.evaluate(PROBE_UPLOADED_CARDS_JS, scope=frame)
    cards = _parse_uploaded_cards(raw_cards)
    if len(cards) < len(image_paths):
        page_said = await _read_page_evidence(driver, scope=frame)
        return None, make_gate(
            WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
            step='read_uploaded_cards',
            selector=CARD_BODY_SELECTOR,
            page_said=page_said or f'cards_found={len(cards)}',
            detail=(
                f'Expected {len(image_paths)} uploaded card(s) in picker, '
                f'found {len(cards)}'
            ),
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    confirm_label = ''
    for slot_idx in range(len(image_paths)):
        if not await driver.click(
            CARD_BODY_SELECTOR, scope=frame, index=slot_idx
        ):
            page_said = await _read_page_evidence(driver, scope=frame)
            return None, make_gate(
                WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE,
                step=f'select_card_slot_{slot_idx + 1}',
                selector=CARD_BODY_SELECTOR,
                page_said=page_said or 'card body missing',
                detail=(
                    f'Could not click image card body for slot {slot_idx + 1}'
                ),
                download_path=download_path,
                manual_upload_url=spec.page_url,
            )

        expected_count = slot_idx + 1
        await driver.wait_for_text(
            f'确定（{expected_count}）',
            scope=frame,
            timeout_ms=dialog_timeout_ms,
        )
        raw_label = await driver.evaluate(PROBE_CONFIRM_BUTTON_JS, scope=frame)
        confirm_label = str(raw_label or '').strip()
        parsed_count = parse_confirm_count(confirm_label)
        if parsed_count is None or parsed_count < expected_count:
            return None, make_gate(
                WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
                step=f'assert_confirm_count_slot_{expected_count}',
                selector=CONFIRM_BUTTON_SELECTOR,
                page_said=confirm_label or 'missing confirm label',
                detail=(
                    f'Slot {expected_count}: card body click did not register '
                    f'selection; confirm button reads {confirm_label!r} '
                    f'instead of 确定（{expected_count}）'
                ),
                download_path=download_path,
                manual_upload_url=spec.page_url,
            )

    if not await driver.click(CONFIRM_BUTTON_SELECTOR, scope=frame, index=0):
        page_said = await _read_page_evidence(driver, scope=frame)
        return None, make_gate(
            WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
            step='click_picker_confirm',
            selector=CONFIRM_BUTTON_SELECTOR,
            page_said=page_said or confirm_label,
            detail='Failed clicking picker confirm button after card selection',
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    return (
        StagedPickerResult(
            uploaded_images=cards[: len(image_paths)],
            confirm_label=confirm_label,
        ),
        None,
    )


async def confirm_row_publish(
    driver: SucaiPageDriver,
    row: Any,
    item_id: str,
    *,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
    dialog_timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
    download_path: str | None = None,
) -> WritebackGate | None:
    """Click inline ``发布`` and confirm ``提交主图修改`` (落位 ≠ 生效)."""
    if not await driver.click(PUBLISH_ACTION_SELECTOR, scope=row, index=0):
        page_said = await _read_page_evidence(driver, scope=row)
        return make_gate(
            WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
            step='click_row_publish',
            selector=PUBLISH_ACTION_SELECTOR,
            page_said=page_said or '发布 button missing',
            detail=(
                f'Images for ID:{item_id} are staged in td[3] only; row '
                'action 发布 is unavailable, so refresh would discard them'
            ),
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    dialog_wait = await driver.wait_for_text(
        PUBLISH_DIALOG_TITLE, scope=None, timeout_ms=dialog_timeout_ms
    )
    dialog_info = await driver.evaluate(PROBE_PUBLISH_DIALOG_JS, scope=None)
    dialog_open = bool(
        dialog_wait
        and isinstance(dialog_info, dict)
        and dialog_info.get('open')
    )
    if not dialog_open:
        page_said = (
            str(dialog_info.get('text') or '')
            if isinstance(dialog_info, dict)
            else ''
        ) or await _read_page_evidence(driver)
        return make_gate(
            WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
            step='wait_publish_dialog',
            selector=f'text={PUBLISH_DIALOG_TITLE}',
            page_said=page_said or 'publish confirmation dialog did not appear',
            detail=(
                f'Publish dialog "{PUBLISH_DIALOG_TITLE}" did not appear; '
                'staged slots are NOT persisted'
            ),
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    if not await driver.click(PUBLISH_CONFIRM_SELECTOR, scope=None, index=0):
        page_said = await _read_page_evidence(driver)
        return make_gate(
            WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED,
            step='confirm_publish_dialog',
            selector=PUBLISH_CONFIRM_SELECTOR,
            page_said=page_said or 'publish dialog confirm cancelled',
            detail=(
                f'Publish dialog "{PUBLISH_DIALOG_TITLE}" was cancelled or '
                'confirm button unavailable; staged slots are NOT persisted'
            ),
            download_path=download_path,
            manual_upload_url=spec.page_url,
        )

    return None
