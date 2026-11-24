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
from pathlib import Path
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
from app.main_3_4.writeback_slots import (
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
_ROUTE_ERR = WritebackGateCode.UNVERIFIED_WRITEBACK_ROUTE
_PUB_ERR = WritebackGateCode.PUBLISH_CONFIRMATION_REQUIRED
_ITEM_ERR = WritebackGateCode.ITEM_MISMATCH

PROBE_FRAME_URL_JS = '(() => window.location.href || "")()'

PROBE_PAGE_TEXT_JS = (
    '(() => (document.body ? (document.body.innerText || "").slice(0, 400)'
    ' : ""))()'
)

PROBE_UPLOADED_CARDS_JS = """(() => {
  const cards = Array.from(document.querySelectorAll('.image-card'));
  const nodes = cards.length ? cards : Array.from(document.querySelectorAll('img.image-item'));
  const leavesOf = (root) => {
    const out = [], seen = new Set();
    for (const el of root.querySelectorAll('*')) {
      const txt = el.children.length === 0 ? (el.textContent || '').trim() : '';
      if (txt && !seen.has(txt)) { seen.add(txt); out.push(txt); }
    }
    return out;
  };
  const boxOf = (node) => {
    if (node.tagName !== 'IMG') return node;
    let cur = node.parentElement;
    for (let i = 0; i < 6 && cur; i++) {
      const imgs = cur.querySelectorAll('img');
      if (imgs.length === 1 && (cur.innerText || cur.textContent || '').trim()) return cur;
      if (imgs.length > 1) break;
      cur = cur.parentElement;
    }
    return node.parentElement || node;
  };
  const out = [];
  for (let idx = 0; idx < nodes.length; idx++) {
    const node = nodes[idx];
    const img = node.tagName === 'IMG' ? node : node.querySelector('img.image-item, img');
    if (!img) continue;
    const box = boxOf(node);
    const src = img.getAttribute('src') || img.src || '';
    const imageId = img.getAttribute('data-image-id') || img.getAttribute('data-id')
      || node.getAttribute('data-image-id') || node.getAttribute('data-id') || img.id || null;
    if (!src && !imageId) continue;
    out.push({
      dom_index: idx, src, image_id: imageId,
      card_text: (box.innerText || box.textContent || '').trim(),
      leaf_texts: leavesOf(box),
      img_alt: (img.getAttribute('alt') || '').trim(),
      img_title: (img.getAttribute('title') || '').trim()
    });
  }
  return out;
})()"""

PROBE_CONFIRM_BUTTON_JS = (
    '(() => { const bs = Array.from(document.querySelectorAll("button"))'
    '.map(e => (e.innerText || "").trim()).filter(t => t.startsWith("确定"));'
    ' return bs.length ? bs[bs.length - 1] : ""; })()'
)

PROBE_PUBLISH_DIALOG_JS = (
    '(() => { const t = document.body ? (document.body.innerText || "") : "";'
    ' return { open: t.includes("提交主图修改"),'
    ' has_body: t.includes("提交后，前台商详页"), text: t.slice(0, 400) }; })()'
)


@runtime_checkable
class SucaiPageDriver(Protocol):
    """Small browser-driver protocol for Qianniu ``all_sucai`` operations."""

    async def open_page(self, url: str) -> None: ...
    async def find_row_by_item_id(self, item_id: str) -> Any | None: ...
    async def click(
        self, selector: str, *, scope: Any = None, index: int = 0
    ) -> bool: ...
    async def frame_by_url_substring(
        self, url_substring: str
    ) -> Any | None: ...
    async def set_file_chooser_files(
        self, trigger_selector: str, files: Sequence[str], *, scope: Any = None
    ) -> bool: ...
    async def wait_for_text(
        self,
        text: str,
        *,
        scope: Any = None,
        timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
    ) -> bool: ...
    async def reload(self) -> None: ...
    async def evaluate(self, script: str, *, scope: Any = None) -> Any: ...


@dataclass(frozen=True)
class PickerCardCandidate:
    """One candidate material card inside the selector iframe."""

    dom_index: int
    image: MeasuredSlotImage
    card_text: str = ''
    leaf_texts: tuple[str, ...] = ()
    img_alt: str = ''
    img_title: str = ''


@dataclass(frozen=True)
class CardMatchEvidence:
    """How an uploaded slot matched a material card in the picker."""

    slot_index: int
    expected_filename: str
    matched_dom_index: int
    matched_by: str
    compared_expected: str
    compared_candidate: str


@dataclass(frozen=True)
class StagedPickerResult:
    """Outputs of staging 1..5 images inside the picker iframe."""

    uploaded_images: tuple[MeasuredSlotImage, ...]
    confirm_label: str
    matches: tuple[CardMatchEvidence, ...] = ()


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
    return WritebackGate(
        code=code,
        resolution=GateResolution.HUMAN_REQUIRED,
        detail=f'[step={step} selector={selector} page_said={page_said!r}] {detail}',
        download_path=download_path,
        manual_upload_url=manual_upload_url,
    )


def parse_confirm_count(label: Any) -> int | None:
    """Parse ``N`` from ``确定（N）``; returns ``None`` for plain ``确定``."""
    match = (
        _CONFIRM_COUNT_RE.fullmatch(label.strip())
        if isinstance(label, str)
        else None
    )
    return int(match.group(1)) if match is not None else None


def extract_td3_image_ids(payload: Any) -> dict[str, tuple[str | None, ...]]:
    """Read optional ``image_id`` metadata per ``item_id`` from scan payload."""
    rows = (
        payload.get('rows') or payload.get('items') or []
        if isinstance(payload, dict)
        else []
    )
    if not isinstance(rows, list):
        return {}
    out: dict[str, tuple[str | None, ...]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        m = re.search(
            r'ID[:：]\s*([A-Za-z0-9_-]+)', str(row.get('td1_text') or '')
        )
        imgs = row.get('td3_images') or row.get('images') or []
        if m and isinstance(imgs, list):
            out[m.group(1).strip()] = tuple(
                str(rid).strip()
                if isinstance(e, dict)
                and (rid := e.get('image_id') or e.get('data_image_id'))
                else None
                for e in imgs
            )
    return out


async def _read_page_evidence(
    driver: SucaiPageDriver, scope: Any = None
) -> str:
    try:
        res = driver.evaluate(PROBE_PAGE_TEXT_JS, scope=scope)
        text = await res if inspect.isawaitable(res) else res
        return text.strip() if isinstance(text, str) else ''
    except Exception:
        return ''


@dataclass(frozen=True)
class _StepCtx:
    driver: SucaiPageDriver
    page_url: str
    download_path: str | None

    def gate(
        self,
        step: str,
        selector: str,
        said: str,
        detail: str,
        code: WritebackGateCode = _ROUTE_ERR,
    ) -> WritebackGate:
        return make_gate(
            code,
            step=step,
            selector=selector,
            page_said=said,
            detail=detail,
            download_path=self.download_path,
            manual_upload_url=self.page_url,
        )

    async def click(
        self,
        sel: str,
        scope: Any,
        step: str,
        detail: str,
        idx: int = 0,
        code: WritebackGateCode = _ROUTE_ERR,
        fallback: str = 'element missing',
    ) -> WritebackGate | None:
        if await self.driver.click(sel, scope=scope, index=idx):
            return None
        said = await _read_page_evidence(self.driver, scope)
        return self.gate(step, sel, said or fallback, detail, code)

    async def wait(
        self,
        text: str,
        scope: Any,
        timeout_ms: int,
        step: str,
        detail: str,
        fallback: str = 'expected text missing',
    ) -> WritebackGate | None:
        if await self.driver.wait_for_text(
            text, scope=scope, timeout_ms=timeout_ms
        ):
            return None
        said = await _read_page_evidence(self.driver, scope)
        return self.gate(step, f'text={text}', said or fallback, detail)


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
    ctx = _StepCtx(driver, page_url, download_path)
    cont = ALL_SUCAI_ROUTE_SPEC.container_selector
    try:
        raw = driver.evaluate(ALL_SUCAI_SCAN_JS, scope=None)
        payload = await raw if inspect.isawaitable(raw) else raw
    except Exception as exc:
        g = ctx.gate(
            'scan_page',
            cont,
            f'{type(exc).__name__}: {exc}',
            'Failed scan JS',
            _ITEM_ERR,
        )
        return None, {}, g

    res = parse_all_sucai_payload(
        payload, current_url_or_query=page_url, raise_on_error=False
    )
    if not res.ok and res.error is not None:
        err = res.error
        is_login = err.code == ScanErrorCode.LOGIN_REQUIRED
        sel = '#login, #login-box, .login-box' if is_login else cont
        msg = f'login wall detected: {err.message}' if is_login else err.message
        code = (
            WritebackGateCode.SECURITY_CHECK_REQUIRED if is_login else _ITEM_ERR
        )
        return (
            res,
            {},
            ctx.gate('scan_page', sel, err.evidence or err.message, msg, code),
        )

    return res, extract_td3_image_ids(payload), None


async def locate_target_row(
    driver: SucaiPageDriver,
    item_id: str,
    scan_result: ScannedPageResult,
    *,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
    download_path: str | None = None,
) -> tuple[ScannedWorkbenchItem | None, Any | None, WritebackGate | None]:
    """Locate the target item in scanned rows and obtain its driver row handle."""
    ctx = _StepCtx(driver, spec.page_url, download_path)
    matched = next((e for e in scan_result.items if e.item_id == item_id), None)
    if matched is None:
        avail = [e.item_id for e in scan_result.items[:10]]
        msg = f'Item ID:{item_id} not found on all_sucai page'
        g = ctx.gate(
            'locate_row', spec.row_selector, f'item_ids={avail}', msg, _ITEM_ERR
        )
        return None, None, g

    try:
        row = await driver.find_row_by_item_id(item_id)
    except Exception as exc:
        g = ctx.gate(
            'locate_row',
            spec.row_selector,
            f'{type(exc).__name__}: {exc}',
            f'Driver failed locating row for ID:{item_id}',
            _ITEM_ERR,
        )
        return matched, None, g
    if row is None:
        said = f'find_row_by_item_id({item_id!r}) returned None'
        g = ctx.gate(
            'locate_row',
            spec.row_selector,
            said,
            f'Row handle missing for ID:{item_id}',
            _ITEM_ERR,
        )
        return matched, None, g
    return matched, row, None


async def _open_selector_iframe(
    ctx: _StepCtx, row: Any, *, spec: AllSucaiRouteSpec, dialog_timeout_ms: int
) -> tuple[Any | None, WritebackGate | None]:
    g = await ctx.click(
        spec.empty_slot_selector,
        row,
        'click_empty_slot',
        'No clickable td[3] .image-empty slot found in row',
        code=_ITEM_ERR,
        fallback='empty slot missing or not clickable',
    )
    if g is None:
        g = await ctx.wait(
            UPLOAD_DIALOG_TEXT,
            None,
            dialog_timeout_ms,
            'open_upload_dialog',
            f'Upload dialog "{UPLOAD_DIALOG_TEXT}" did not open',
            'dialog text missing',
        )
    if g is None:
        g = await ctx.click(
            UPLOAD_MATERIAL_SELECTOR,
            None,
            'open_upload_material_tab',
            'Upload dialog did not expose 上传素材 control',
            fallback='上传素材 button missing',
        )
    if g is not None:
        return None, g

    iframe_sel = f'iframe[src*="{SELECTOR_IFRAME_SUBSTRING}"]'
    frame = await ctx.driver.frame_by_url_substring(SELECTOR_IFRAME_SUBSTRING)
    if frame is None:
        said = await _read_page_evidence(ctx.driver)
        msg = f'Iframe matching {SELECTOR_IFRAME_SUBSTRING} not found'
        return None, ctx.gate(
            'find_selector_iframe', iframe_sel, said or 'iframe missing', msg
        )

    url = await ctx.driver.evaluate(PROBE_FRAME_URL_JS, scope=frame)
    if isinstance(url, str) and LEGACY_UPSTREAM_IFRAME_HOST in url:
        msg = f'Rejected legacy iframe host {LEGACY_UPSTREAM_IFRAME_HOST}'
        return None, ctx.gate('verify_selector_iframe', iframe_sel, url, msg)
    return frame, None


def _parse_uploaded_cards(raw_cards: Any) -> tuple[PickerCardCandidate, ...]:
    if not isinstance(raw_cards, (list, tuple)):
        return ()
    cards: list[PickerCardCandidate] = []
    for idx, entry in enumerate(raw_cards):
        if not isinstance(entry, dict):
            continue
        raw_url = str(entry.get('src') or entry.get('url') or '').strip()
        clean_url = strip_image_thumbnail_suffix(raw_url) if raw_url else ''
        raw_id = entry.get('image_id') or entry.get('data_image_id')
        clean_id = str(raw_id).strip() if raw_id else None
        if not (clean_url or clean_id):
            continue
        dom_idx = (
            int(entry['dom_index'])
            if isinstance(entry.get('dom_index'), int)
            else idx
        )
        leaves = [
            str(t).strip()
            for t in (entry.get('leaf_texts') or ())
            if str(t or '').strip()
        ]
        hint = str(entry.get('filename') or '').strip()
        if hint and hint not in leaves:
            leaves.append(hint)
        img = MeasuredSlotImage(url=clean_url or raw_url, image_id=clean_id)
        txt = str(entry.get('card_text') or '').strip()
        alt = str(entry.get('img_alt') or entry.get('alt') or '').strip()
        ttl = str(entry.get('img_title') or entry.get('title') or '').strip()
        cards.append(
            PickerCardCandidate(dom_idx, img, txt, tuple(leaves), alt, ttl)
        )
    return tuple(cards)


def _normalized_match_kind(
    cand_norm: str,
    exp_norm: str,
    exp_stem: str,
    exp_ext: str,
    remaining_expected: Sequence[str],
) -> str | None:
    if cand_norm == exp_norm:
        return 'exact'
    for ellipsis in ('...', '…'):
        if cand_norm.endswith(ellipsis):
            prefix = cand_norm[: -len(ellipsis)].strip()
            if (
                len(prefix) >= 6
                and exp_norm.startswith(prefix)
                and not any(
                    r != exp_norm and r.startswith(prefix)
                    for r in remaining_expected
                )
            ):
                return 'truncated'
    if '.' not in cand_norm and cand_norm == exp_stem:
        return 'stem'
    cp = Path(cand_norm)
    jpgs = {'.jpg', '.jpeg'}
    if cp.stem == exp_stem and cp.suffix in jpgs and exp_ext in jpgs:
        return 'ext_alias'
    return None


def _card_label(card: PickerCardCandidate) -> str:
    return (
        card.leaf_texts[0]
        if card.leaf_texts
        else card.card_text or card.img_alt or card.img_title or '<no_filename>'
    )


def _card_text_probes(card: PickerCardCandidate) -> list[tuple[str, str]]:
    probes = [(leaf, 'container_leaf_text') for leaf in card.leaf_texts]
    probes.extend(
        (ln.strip(), 'container_text')
        for ln in card.card_text.splitlines()
        if ln.strip()
    )
    if card.img_alt:
        probes.append((card.img_alt, 'img_alt'))
    if card.img_title:
        probes.append((card.img_title, 'img_title'))
    return probes


def _match_card_for_slot(
    cards: Sequence[PickerCardCandidate],
    used_indices: set[int],
    *,
    slot_idx: int,
    image_path: str,
    remaining_expected_norms: Sequence[str],
    allow_order_fallback: bool,
) -> tuple[PickerCardCandidate | None, CardMatchEvidence | None]:
    exp_name = Path(image_path).name
    exp_norm = exp_name.strip().lower()
    exp_stem = Path(exp_name).stem.strip().lower()
    exp_ext = Path(exp_name).suffix.strip().lower()
    unused = [c for c in cards if c.dom_index not in used_indices]

    norm_hit: tuple[PickerCardCandidate, CardMatchEvidence] | None = None
    for card in unused:
        for raw_cand, source in _card_text_probes(card):
            cn = raw_cand.strip().lower()
            if cn == exp_norm:
                ev = CardMatchEvidence(
                    slot_idx + 1, exp_name, card.dom_index, source, exp_norm, cn
                )
                return card, ev
            if norm_hit is None:
                kind = _normalized_match_kind(
                    cn, exp_norm, exp_stem, exp_ext, remaining_expected_norms
                )
                if kind is not None:
                    ev = CardMatchEvidence(
                        slot_idx + 1,
                        exp_name,
                        card.dom_index,
                        f'{source}_{kind}',
                        exp_norm,
                        cn,
                    )
                    norm_hit = (card, ev)
    if norm_hit is not None:
        return norm_hit
    if allow_order_fallback and unused:
        fb = unused[0]
        return fb, CardMatchEvidence(
            slot_idx + 1,
            exp_name,
            fb.dom_index,
            'order',
            exp_norm,
            _card_label(fb).strip().lower(),
        )
    return None, None


async def _select_cards_by_filename(
    ctx: _StepCtx,
    frame: Any,
    cards: Sequence[PickerCardCandidate],
    image_paths: Sequence[str],
    *,
    dialog_timeout_ms: int,
    allow_order_fallback: bool,
) -> tuple[
    tuple[MeasuredSlotImage, ...],
    tuple[CardMatchEvidence, ...],
    str,
    WritebackGate | None,
]:
    exp_norms = [Path(p).name.strip().lower() for p in image_paths]
    used: set[int] = set()
    selected: list[MeasuredSlotImage] = []
    matches: list[CardMatchEvidence] = []
    confirm_label = ''

    for slot_idx, image_path in enumerate(image_paths):
        card, match_ev = _match_card_for_slot(
            cards,
            used,
            slot_idx=slot_idx,
            image_path=image_path,
            remaining_expected_norms=exp_norms[slot_idx:],
            allow_order_fallback=allow_order_fallback,
        )
        if card is None or match_ev is None:
            observed = [_card_label(c) for c in cards]
            missing = Path(image_path).name
            detail = f'Uploaded filename {missing!r} (norm={missing.strip().lower()!r}) not found on cards'
            g = ctx.gate(
                f'match_card_slot_{slot_idx + 1}',
                CARD_BODY_SELECTOR,
                f'observed_filenames={observed}',
                detail,
            )
            return (), (), '', g

        used.add(card.dom_index)
        g = await ctx.click(
            CARD_BODY_SELECTOR,
            frame,
            f'select_card_slot_{slot_idx + 1}',
            f'Could not click card body slot {slot_idx + 1} (idx={card.dom_index})',
            idx=card.dom_index,
            fallback='card body missing',
        )
        if g is not None:
            return (), (), '', g

        expected_count = slot_idx + 1
        await ctx.driver.wait_for_text(
            f'确定（{expected_count}）',
            scope=frame,
            timeout_ms=dialog_timeout_ms,
        )
        raw_lbl = await ctx.driver.evaluate(
            PROBE_CONFIRM_BUTTON_JS, scope=frame
        )
        confirm_label = str(raw_lbl or '').strip()
        parsed_count = parse_confirm_count(confirm_label)
        if parsed_count is None or parsed_count < expected_count:
            msg = f'Slot {expected_count}: confirm reads {confirm_label!r} instead of 确定（{expected_count}）'
            g = ctx.gate(
                f'assert_confirm_count_slot_{expected_count}',
                CONFIRM_BUTTON_SELECTOR,
                confirm_label or 'missing confirm label',
                msg,
                _PUB_ERR,
            )
            return (), (), '', g
        selected.append(card.image)
        matches.append(match_ev)

    return tuple(selected), tuple(matches), confirm_label, None


async def stage_images_in_picker(
    driver: SucaiPageDriver,
    row: Any,
    image_paths: Sequence[str],
    *,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
    upload_timeout_ms: int = DEFAULT_UPLOAD_TIMEOUT_MS,
    dialog_timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
    download_path: str | None = None,
    allow_order_fallback: bool = False,
) -> tuple[StagedPickerResult | None, WritebackGate | None]:
    """Open picker, upload 1..5 images, match cards by filename, and click 确定."""
    ctx = _StepCtx(driver, spec.page_url, download_path)
    frame, gate = await _open_selector_iframe(
        ctx, row, spec=spec, dialog_timeout_ms=dialog_timeout_ms
    )
    if gate is not None or frame is None:
        return None, gate

    if not await driver.set_file_chooser_files(
        LOCAL_UPLOAD_SELECTOR, list(image_paths), scope=frame
    ):
        said = await _read_page_evidence(driver, scope=frame)
        msg = 'Local upload trigger missing or file chooser did not open'
        return None, ctx.gate(
            'local_upload', LOCAL_UPLOAD_SELECTOR, said or 'failed', msg
        )

    gate = await ctx.wait(
        f'{len(image_paths)} {UPLOAD_SUCCESS_SUFFIX}',
        frame,
        upload_timeout_ms,
        'wait_upload_result',
        'Timed out waiting for upload success text in iframe',
        'upload result text never appeared',
    )
    if gate is None:
        gate = await ctx.click(
            UPLOAD_COMPLETE_SELECTOR,
            frame,
            'click_upload_complete',
            'Upload completion button 完成 not found in selector iframe',
            fallback='完成 button missing',
        )
    if gate is not None:
        return None, gate

    cards = _parse_uploaded_cards(
        await driver.evaluate(PROBE_UPLOADED_CARDS_JS, scope=frame)
    )
    if len(cards) < len(image_paths):
        said = await _read_page_evidence(driver, frame)
        msg = (
            f'Expected {len(image_paths)} uploaded card(s), found {len(cards)}'
        )
        return None, ctx.gate(
            'read_uploaded_cards',
            CARD_BODY_SELECTOR,
            said or f'n={len(cards)}',
            msg,
        )

    imgs, matches, lbl, gate = await _select_cards_by_filename(
        ctx,
        frame,
        cards,
        image_paths,
        dialog_timeout_ms=dialog_timeout_ms,
        allow_order_fallback=allow_order_fallback,
    )
    if gate is None:
        gate = await ctx.click(
            CONFIRM_BUTTON_SELECTOR,
            frame,
            'click_picker_confirm',
            'Failed clicking picker confirm button after card selection',
            code=_PUB_ERR,
            fallback=lbl or 'confirm button missing',
        )
    if gate is not None:
        return None, gate
    return StagedPickerResult(imgs, lbl, matches), None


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
    ctx = _StepCtx(driver, spec.page_url, download_path)
    gate = await ctx.click(
        PUBLISH_ACTION_SELECTOR,
        row,
        'click_row_publish',
        f'Images for ID:{item_id} staged only; row action 发布 unavailable',
        code=_PUB_ERR,
        fallback='发布 button missing',
    )
    if gate is not None:
        return gate

    dw = await driver.wait_for_text(
        PUBLISH_DIALOG_TITLE, scope=None, timeout_ms=dialog_timeout_ms
    )
    info = await driver.evaluate(PROBE_PUBLISH_DIALOG_JS, scope=None)
    if not (dw and isinstance(info, dict) and info.get('open')):
        said = (
            str(info.get('text') or '') if isinstance(info, dict) else ''
        ) or await _read_page_evidence(driver)
        msg = f'Publish dialog "{PUBLISH_DIALOG_TITLE}" did not appear'
        return ctx.gate(
            'wait_publish_dialog',
            f'text={PUBLISH_DIALOG_TITLE}',
            said or 'dialog missing',
            msg,
            _PUB_ERR,
        )

    return await ctx.click(
        PUBLISH_CONFIRM_SELECTOR,
        None,
        'confirm_publish_dialog',
        f'Publish dialog "{PUBLISH_DIALOG_TITLE}" was cancelled',
        code=_PUB_ERR,
        fallback='publish dialog confirm cancelled',
    )
