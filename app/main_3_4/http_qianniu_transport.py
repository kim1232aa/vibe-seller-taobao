"""Writeback transport that uploads, publishes, and verifies over Qianniu HTTP."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
import logging
from typing import Any

import httpx

from app.main_3_4.broken_slot_probe import check_portrait_url_broken
from app.main_3_4.http_mtop import MtopErrorKind
from app.main_3_4.http_qianniu_publish import (
    ItemImages,
    _square_readback,
    publish_main_images,
    read_item_images,
    verify_http_readback,
)
from app.main_3_4.http_qianniu_types import (
    MAX_SLOTS,
    READBACK_LOCK_PREFIX,
    READBACK_RETRYABLE_KINDS,
    CookieProvider,
    QianniuHttpError,
    _cdn,
    _gate_code,
    _hint,
)
from app.main_3_4.http_qianniu_upload import upload_image, upload_image_in_page
from app.main_3_4.readback_slots import (
    check_prewrite_slots,
    verify_readback_slots,
)
from app.main_3_4.state import (
    ReadbackOutcome,
    WorkbenchItemStatus,
    WritebackStatus,
    apply_readback,
    begin_writeback,
    enter_readback,
)
from app.main_3_4.writeback import (
    ExpectedSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    SlotReadbackResult,
    WritebackContract,
    WritebackGate,
    WritebackGateCode,
    WritebackOutcome,
    WritebackRequest,
    WritebackSlotTarget,
    WriteMode,
)
from app.main_3_4.writeback_slots import append_manual_fallback
from app.main_3_4.x5sec import (
    bring_page_to_front,
    challenge_tab,
    get_opened_challenge,
    open_challenge,
    record_pending_challenge,
    remember_challenge_opened,
)
from app.taobao_publish.submit_contract import GateResolution

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HttpQianniuWritebackTransport:
    cookies_provider: CookieProvider = field(repr=False)
    client: httpx.AsyncClient | None = field(default=None, repr=False)
    page_provider: Callable[[], Awaitable[Any]] | None = field(
        default=None, repr=False
    )

    async def _surface_challenge(
        self, store_id: str, punish_url: str | None, page: Any = None
    ) -> None:
        opened = get_opened_challenge(store_id)
        if punish_url and (opened is None or opened[1] != punish_url):
            record_pending_challenge(store_id, punish_url)
        if self.page_provider is None:
            return
        try:
            if page is None:
                page = await self.page_provider()
            if page is None:
                return
            if not punish_url:
                await bring_page_to_front(page)
                return
            if (
                opened is not None
                and opened[1] == punish_url
                and getattr(opened[0], 'context', None)
                is getattr(page, 'context', None)
                and not getattr(opened[0], 'is_closed', lambda: False)()
            ):
                await bring_page_to_front(opened[0])
                return
            tab = await challenge_tab(page, punish_url)
            result = await open_challenge(tab, punish_url=punish_url)
            if result.get('opened'):
                remember_challenge_opened(
                    store_id, tab, punish_url, result.get('x5sec_before')
                )
        except Exception:
            if page is not None:
                await bring_page_to_front(page)

    async def _probe_broken_url(self, url: str) -> bool:
        # Probe failures fail CLOSED: an unconfirmed url keeps its occupied
        # protection rather than being blanked and overwritten.
        try:
            if self.client is not None:
                return await check_portrait_url_broken(url, client=self.client)
            async with httpx.AsyncClient(trust_env=False) as http:
                return await check_portrait_url_broken(url, client=http)
        except Exception:
            logger.warning(
                'Broken-slot probe failed for %s', url, exc_info=True
            )
            return False

    async def _prune_broken_portrait(
        self, images: ItemImages, cache: dict[str, bool]
    ) -> ItemImages:
        """Blank 3:4 slots whose CDN image is confirmed dead (404/410/spacer).

        Qianniu leaves a deleted image's url in ``threeToFourImages`` with no
        pix, so a slot that only *references* a dead image would otherwise read
        as occupied and block a legitimate replacement. Only slots lacking
        dimensions are probed; a url that still serves bytes (or that cannot be
        probed safely) keeps its occupied protection.
        """
        suspect = {
            idx: entry['url']
            for idx, entry in enumerate(images.portrait)
            if entry.get('url') and entry.get('pix') is None
        }
        if not suspect:
            return images
        new_portrait = list(images.portrait)
        changed = False
        for idx, url in suspect.items():
            if url not in cache:
                cache[url] = await self._probe_broken_url(url)
            if cache[url]:
                new_portrait[idx] = {'url': ''}
                changed = True
        return replace(images, portrait=new_portrait) if changed else images

    async def execute(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        targets: Sequence[WritebackSlotTarget],
    ) -> WritebackOutcome:
        before = after = expected_url = page = None
        published = False
        expectations: tuple[ExpectedSlotImage, ...] = ()
        evidence: tuple[SlotReadbackResult, ...] = ()
        uploaded: list[str] = []

        def stop(code: WritebackGateCode, detail: str) -> WritebackOutcome:
            locked = code is WritebackGateCode.READBACK_MISMATCH_LOCKED
            unverifiable = code is WritebackGateCode.READBACK_UNAVAILABLE
            state = request.state
            if locked:
                contract._readback_locked_items.add((
                    request.store_id,
                    request.item_id,
                ))
                state = apply_readback(
                    enter_readback(begin_writeback(state)),
                    ReadbackOutcome.MISMATCH,
                )
                detail = f'{READBACK_LOCK_PREFIX} {detail} Inspect Qianniu manually; do not re-upload.'
            elif unverifiable:
                # The publish went through; park in readback_checking so the
                # item cannot be written again and a /readback can finish it.
                state = enter_readback(begin_writeback(state))
                detail = f'{detail} {_hint(code)}'
            else:
                detail = append_manual_fallback(
                    f'{detail} {_hint(code)}', request.item_id, targets
                )
            if uploaded and not published:
                detail = (
                    f'{detail} Orphaned uploads not attached to the item '
                    f'(slot:file_id url): {", ".join(uploaded)}.'
                )
            keep_expectations = locked or unverifiable
            gate = WritebackGate(
                code,
                detail=detail,
                download_path=request.candidate_image_path,
                manual_upload_url=contract.manual_upload_url,
            )
            return WritebackOutcome(
                resolution=GateResolution.HUMAN_REQUIRED,
                item_status=state.status,
                writeback_status=WritebackStatus.READBACK_FAILED
                if locked
                else WritebackStatus.DONE
                if unverifiable
                else WritebackStatus.PENDING_WRITEBACK,
                readback_status=ReadbackStatus.MISMATCH
                if locked
                else ReadbackStatus.NOT_RUN,
                before_snapshot=before,
                after_snapshot=after,
                expected_url=expected_url,
                expected_slots=expectations if keep_expectations else (),
                per_slot=evidence
                or tuple(
                    SlotReadbackResult(
                        slot_index=slot.slot_index,
                        target_aspect=slot.target_aspect,
                        matched=False,
                        reason='http_verification_failed',
                        expected_url=slot.expected_url,
                        detail=detail,
                    )
                    for slot in expectations
                    if locked
                ),
                write_mode='http',
                auto_reupload_allowed=not locked
                and request.auto_reupload_allowed,
                gate=gate,
                error=detail,
                state=state,
            )

        target_keys = [(t.target_aspect, t.slot_index) for t in targets]
        if len(set(target_keys)) != len(target_keys) or any(
            not 1 <= t.slot_index <= MAX_SLOTS for t in targets
        ):
            return stop(
                WritebackGateCode.ITEM_MISMATCH,
                'HTTP preflight: invalid target slots.',
            )
        square_targets = sorted(
            (t for t in targets if t.target_aspect == '1:1'),
            key=lambda t: t.slot_index,
        )
        portrait_targets = [t for t in targets if t.target_aspect != '1:1']
        try:
            cookies = dict(await self.cookies_provider())
            broken_cache: dict[str, bool] = {}

            async def read_clean() -> ItemImages:
                images = await read_item_images(
                    request.item_id, cookies, client=self.client
                )
                return await self._prune_broken_portrait(images, broken_cache)

            baseline = await read_clean()
            before = baseline.snapshot(request)
            if portrait_targets:
                check = check_prewrite_slots(
                    before,
                    portrait_targets,
                    recorded_slot_occupancy=request.recorded_slot_occupancy,
                    recorded_occupancy_missing=request.recorded_occupancy_missing,
                )
                if not check.ok:
                    return stop(
                        check.gate_code or WritebackGateCode.ITEM_MISMATCH,
                        check.detail or 'HTTP slot preflight failed.',
                    )
                portrait_targets = list(
                    check.resolved_targets or portrait_targets
                )
            square_indices = [t.slot_index for t in square_targets]
            if square_indices:
                expected_sq_slots = list(
                    range(
                        len(baseline.square) + 1,
                        len(baseline.square) + len(square_indices) + 1,
                    )
                )
                if square_indices != expected_sq_slots:
                    return stop(
                        WritebackGateCode.ITEM_MISMATCH,
                        'HTTP preflight: 1:1 target slots must append '
                        'contiguously after existing 1:1 images.',
                    )
            for target in portrait_targets:
                idx = target.slot_index
                if (
                    not 1 <= idx <= len(baseline.portrait)
                    or baseline.portrait[idx - 1]['url']
                ):
                    return stop(
                        WritebackGateCode.ITEM_MISMATCH,
                        f'第 {idx} 格 3:4 位置不可写，请重新盘点。',
                    )
            new_square = list(baseline.square)
            new_slots = list(baseline.portrait)
            if self.page_provider is not None:
                try:
                    page = await self.page_provider()
                except Exception:
                    page = None
            ordered_uploads = [*square_targets, *portrait_targets]
            for target in ordered_uploads:
                idx = target.slot_index
                if page is not None:
                    image = await upload_image_in_page(target.image_path, page)
                else:
                    image = await upload_image(
                        target.image_path, cookies, client=self.client
                    )
                uploaded.append(f'{idx}:{image.file_id} {image.url}')
                if target.target_aspect == '1:1':
                    if image.width != image.height:
                        return stop(
                            WritebackGateCode.ITEM_MISMATCH,
                            'HTTP upload: returned image is not 1:1.',
                        )
                    new_square.append(image.as_slot())
                else:
                    if 4 * image.width != 3 * image.height:
                        return stop(
                            WritebackGateCode.ITEM_MISMATCH,
                            'HTTP upload: returned image is not 3:4.',
                        )
                    new_slots[idx - 1] = image.as_slot()
            fresh = await read_clean()
            if baseline != fresh:
                return stop(
                    WritebackGateCode.ITEM_MISMATCH,
                    'HTTP preflight: existing images changed during upload; no publish attempted.',
                )
            square_expectations = tuple(
                ExpectedSlotImage(
                    slot_index=t.slot_index,
                    expected_url=_cdn(new_square[t.slot_index - 1]['url']),
                    expected_pix=new_square[t.slot_index - 1]['pix'],
                    candidate_id=t.candidate_id,
                    local_path=t.image_path,
                    target_aspect='1:1',
                )
                for t in square_targets
            )
            portrait_expectations = tuple(
                ExpectedSlotImage(
                    slot_index=t.slot_index,
                    expected_url=_cdn(new_slots[t.slot_index - 1]['url']),
                    candidate_id=t.candidate_id,
                    local_path=t.image_path,
                )
                for t in portrait_targets
            )
            expectations = (*portrait_expectations, *square_expectations)
            expected_url = expectations[0].expected_url
            result = await publish_main_images(
                request.item_id,
                new_square,
                new_slots,
                cookies,
                client=self.client,
                allow_empty_portrait=bool(
                    square_targets and not portrait_targets
                ),
            )
            if not result.ok:
                if result.error_kind is MtopErrorKind.HUMAN_REQUIRED:
                    await self._surface_challenge(
                        request.store_id, result.punish_url, page
                    )
                code = _gate_code(result.error_kind)
                if result.error_kind in (
                    MtopErrorKind.NETWORK_ERROR,
                    MtopErrorKind.PARSE_ERROR,
                ):
                    code = WritebackGateCode.READBACK_MISMATCH_LOCKED
                return stop(code, f'HTTP publish: {result.message}.')
            published = True
            observed = await read_item_images(
                request.item_id, cookies, client=self.client
            )
            after = observed.snapshot(request, reloaded=True)
            strict_error = verify_http_readback(
                fresh,
                new_slots,
                observed,
                expected_square=new_square if square_targets else None,
            )
            pending_detail: str | None = None
            if portrait_expectations:
                evaluation = verify_readback_slots(
                    after,
                    expected_item_id=request.item_id,
                    expected_store_name=request.store_name,
                    before_snapshot=before,
                    expected_slots=portrait_expectations,
                    tolerance=contract.aspect_tolerance,
                )
                evidence = evaluation.per_slot if strict_error is None else ()
                if evaluation.status is not ReadbackStatus.MATCHED:
                    if evaluation.dimensions_pending:
                        pending_detail = (
                            evaluation.error or 'Dimensions pending.'
                        )
                    else:
                        strict_error = (
                            strict_error
                            or evaluation.error
                            or 'Slot verification failed.'
                        )
            if square_expectations:
                square_evidence, square_error = _square_readback(
                    before, after, square_expectations
                )
                evidence += square_evidence
                strict_error = strict_error or square_error
            if strict_error:
                return stop(
                    WritebackGateCode.READBACK_MISMATCH_LOCKED,
                    strict_error,
                )
            if pending_detail:
                return stop(
                    WritebackGateCode.READBACK_UNAVAILABLE,
                    f'HTTP readback: {pending_detail}.',
                )
        except QianniuHttpError as exc:
            if exc.kind is MtopErrorKind.HUMAN_REQUIRED:
                await self._surface_challenge(
                    request.store_id, exc.punish_url, page
                )
            if published and exc.kind in READBACK_RETRYABLE_KINDS:
                return stop(
                    WritebackGateCode.READBACK_UNAVAILABLE,
                    f'HTTP readback: {exc}.',
                )
            code = (
                WritebackGateCode.READBACK_MISMATCH_LOCKED
                if published
                else _gate_code(exc.kind)
            )
            return stop(
                code,
                f'HTTP {"readback" if published else "preflight/upload"}: {exc}.',
            )
        final = apply_readback(
            enter_readback(begin_writeback(request.state)),
            ReadbackOutcome.MATCHED,
        )
        return WritebackOutcome(
            resolution=GateResolution.RESOLVED,
            item_status=WorkbenchItemStatus.DONE,
            writeback_status=WritebackStatus.DONE,
            readback_status=ReadbackStatus.MATCHED,
            before_snapshot=before,
            after_snapshot=after,
            expected_url=expected_url,
            expected_slots=expectations,
            per_slot=evidence,
            write_mode='http',
            auto_reupload_allowed=False,
            state=final,
        )

    def _unavailable_outcome(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        expectations: tuple[ExpectedSlotImage, ...],
        detail: str,
        *,
        before_snapshot: QianniuItemSnapshot | None = None,
        after_snapshot: QianniuItemSnapshot | None = None,
        per_slot: tuple[SlotReadbackResult, ...] = (),
    ) -> WritebackOutcome:
        gate = WritebackGate(
            WritebackGateCode.READBACK_UNAVAILABLE,
            detail=f'{detail} {_hint(WritebackGateCode.READBACK_UNAVAILABLE)}',
            manual_upload_url=contract.manual_upload_url,
        )
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=request.state.status,
            writeback_status=WritebackStatus.DONE,
            readback_status=ReadbackStatus.NOT_RUN,
            before_snapshot=before_snapshot,
            after_snapshot=after_snapshot,
            expected_url=(
                expectations[0].expected_url
                if after_snapshot is not None and expectations
                else None
            ),
            expected_slots=expectations,
            per_slot=per_slot,
            write_mode=WriteMode.READBACK_ONLY.value,
            auto_reupload_allowed=request.auto_reupload_allowed,
            gate=gate,
            error=gate.detail,
            state=request.state,
        )

    async def readback(
        self,
        request: WritebackRequest,
        contract: WritebackContract,
        expected_slots: tuple[ExpectedSlotImage, ...],
        before_snapshot: QianniuItemSnapshot | None = None,
    ) -> WritebackOutcome:
        """Re-read the item over MTOP and verify; never uploads or publishes."""
        checking = (
            request.state
            if request.state.status is WorkbenchItemStatus.READBACK_CHECKING
            else enter_readback(request.state)
        )
        expectations = tuple(expected_slots)
        try:
            cookies = await self.cookies_provider()
            observed = await read_item_images(
                request.item_id, cookies, client=self.client
            )
        except QianniuHttpError as exc:
            if exc.kind is MtopErrorKind.HUMAN_REQUIRED:
                await self._surface_challenge(request.store_id, exc.punish_url)
            return self._unavailable_outcome(
                request,
                contract,
                expectations,
                f'HTTP readback: {exc}.',
                before_snapshot=before_snapshot,
            )
        after = observed.snapshot(request, reloaded=True)
        square = tuple(
            exp for exp in expectations if exp.target_aspect == '1:1'
        )
        portrait = tuple(
            exp for exp in expectations if exp.target_aspect != '1:1'
        )
        evidence, error = _square_readback(before_snapshot, after, square)
        pending_detail: str | None = None
        if portrait or not square:
            evaluation = verify_readback_slots(
                after,
                expected_item_id=request.item_id,
                expected_store_name=request.store_name,
                before_snapshot=before_snapshot,
                expected_slots=portrait,
                tolerance=contract.aspect_tolerance,
            )
            evidence = (*evaluation.per_slot, *evidence)
            if (
                evaluation.status is not ReadbackStatus.MATCHED
                or evaluation.error
            ):
                if evaluation.dimensions_pending:
                    pending_detail = evaluation.error or 'Dimensions pending.'
                else:
                    error = (
                        error or evaluation.error or 'Slot verification failed.'
                    )
        elif (
            before_snapshot is not None
            and before_snapshot.images_3_4 != after.images_3_4
        ):
            error = error or 'Pre-existing 3:4 main images changed'
        if error is None and pending_detail is not None:
            return self._unavailable_outcome(
                request,
                contract,
                expectations,
                f'HTTP readback: {pending_detail}.',
                before_snapshot=before_snapshot,
                after_snapshot=after,
                per_slot=evidence,
            )
        matched = error is None
        final = apply_readback(
            checking,
            ReadbackOutcome.MATCHED if matched else ReadbackOutcome.MISMATCH,
        )
        key = (request.store_id, request.item_id)
        if matched:
            contract._readback_locked_items.discard(key)
            return WritebackOutcome(
                resolution=GateResolution.RESOLVED,
                item_status=final.status,
                writeback_status=WritebackStatus.DONE,
                readback_status=ReadbackStatus.MATCHED,
                before_snapshot=before_snapshot,
                after_snapshot=after,
                expected_url=expectations[0].expected_url
                if expectations
                else None,
                expected_slots=expectations,
                per_slot=evidence,
                write_mode=WriteMode.READBACK_ONLY.value,
                auto_reupload_allowed=False,
                state=final,
            )
        contract._readback_locked_items.add(key)
        detail = f'{READBACK_LOCK_PREFIX} {error} Inspect Qianniu manually; do not re-upload.'
        return WritebackOutcome(
            resolution=GateResolution.HUMAN_REQUIRED,
            item_status=final.status,
            writeback_status=WritebackStatus.READBACK_FAILED,
            readback_status=ReadbackStatus.MISMATCH,
            before_snapshot=before_snapshot,
            after_snapshot=after,
            expected_url=expectations[0].expected_url if expectations else None,
            expected_slots=expectations,
            per_slot=evidence,
            write_mode=WriteMode.READBACK_ONLY.value,
            auto_reupload_allowed=False,
            gate=WritebackGate(
                WritebackGateCode.READBACK_MISMATCH_LOCKED,
                detail=detail,
                download_path=request.candidate_image_path,
                manual_upload_url=contract.manual_upload_url,
            ),
            error=detail,
            state=final,
        )
