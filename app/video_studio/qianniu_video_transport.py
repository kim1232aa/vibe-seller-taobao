"""Browser transport driving Qianniu ``publish.htm`` and ``videoSelector``."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import inspect
from pathlib import Path
import re
import time
from typing import Any, Protocol
from urllib.parse import parse_qs, urlsplit

from app.browser.external_cdp import assert_external_action_allowed
from app.main_3_4.session_provider import (
    is_login_redirect,
    resolve_session_for_store,
)
from app.main_3_4.x5sec import (
    bring_page_to_front,
    challenge_tab,
    find_punish_url,
    open_challenge,
    record_pending_challenge,
    remember_challenge_opened,
)
from app.models.store import Store
from app.video_studio import VideoStudioError
from app.video_studio.qianniu_video_spec import (
    CHECK_FRAME_STATE_JS,
    CONFIRM_UPLOAD_BTN_SELECTOR,
    EMPTY_VIDEO_SLOT_SELECTOR,
    FILE_INPUT_SELECTOR,
    LOCAL_UPLOAD_BTN_SELECTOR,
    PICKER_DIALOG_SELECTOR,
    PICKER_IFRAME_SUBSTRING,
    PREP_SUBMIT_JS,
    READ_AUCTION_VIDEOS_JS,
    READ_VIDEO_CARDS_JS,
    SMART_CUT_SKIP_TEXT,
    SUBMIT_ITEM_BTN_SELECTOR,
    VIDEO_CARD_SELECTOR,
    VIDEO_FIELD_SELECTOR,
    VIDEO_SEARCH_INPUT_SELECTOR,
    QianniuVideoItemSnapshot,
    VideoBindReceipt,
    VideoReadbackResult,
    VideoSubmitReceipt,
    build_edit_item_url,
)

STEP_TIMEOUT_MS = 20_000
UPLOAD_TIMEOUT_S = 120.0
POLL_INTERVAL_S = 0.5
RELOAD_INTERVAL_S = 6.0
_CONFIRM_COUNT_RE = re.compile(r'确认上传\s*[（(]\s*(\d+)\s*[)）]')
_RISK_TEXT_RE = re.compile(
    r'安全验证|滑动验证|验证码|captcha|访问过于频繁|请稍后再试'
)
_UPLOAD_ERROR_RE = re.compile(
    r'上传失败|转码失败|格式不支持|超出限制|视频时长不符合|审核不通过'
)


READ_FORM_ERRORS_JS = r"""() => {
  const seen = new Set();
  const out = [];
  const push = (t) => {
    const s = (t || '').replace(/\s+/g, ' ').trim();
    if (s && s.length <= 120 && !seen.has(s)) { seen.add(s); out.push(s); }
  };
  document.querySelectorAll(
    '.next-form-item-help, .next-message-error, .sell-component-error, ' +
    '[class*="error-tip"], [class*="errorTip"], [class*="ErrorMessage"]'
  ).forEach((el) => {
    if (el.getClientRects().length > 0) push(el.innerText);
  });
  const banner = [...document.querySelectorAll('div,span,p')].find(
    (el) => el.children.length === 0 && /^错误\s*[(（]\s*\d+\s*[)）]/.test((el.innerText || '').trim())
  );
  if (banner) push(banner.innerText);
  return out;
}"""


class QianniuVideoWritebackTransport(Protocol):
    """Abstract pluggable transport for Qianniu main-image video writeback."""

    async def read_item_video_state(
        self, item_id: str
    ) -> QianniuVideoItemSnapshot: ...

    async def upload_and_bind_video(
        self,
        item_id: str,
        video_path: Path,
        *,
        before: QianniuVideoItemSnapshot,
    ) -> VideoBindReceipt: ...

    async def submit_item_edit(self, item_id: str) -> VideoSubmitReceipt: ...

    async def readback_verify(
        self,
        item_id: str,
        *,
        before: QianniuVideoItemSnapshot,
        bind_receipt: VideoBindReceipt,
    ) -> VideoReadbackResult: ...


async def surface_video_challenge(
    store_id: str, punish_url: str | None, page: Any
) -> None:
    """Bring the punish challenge tab to front for human verification only."""
    if punish_url:
        record_pending_challenge(store_id, punish_url)
    if page is None:
        return
    try:
        if punish_url:
            tab = await challenge_tab(page, punish_url)
            res = await open_challenge(tab, punish_url=punish_url)
            if res.get('opened'):
                remember_challenge_opened(
                    store_id, tab, punish_url, res.get('x5sec_before')
                )
        else:
            await bring_page_to_front(page)
    except Exception:
        pass


def _human_required_error(
    store_id: str, punish_url: str | None = None
) -> VideoStudioError:
    return VideoStudioError(
        'HUMAN_REQUIRED',
        '千牛触发安全验证（滑块/验证码），需要人工完成验证后重试。',
        status_code=409,
        detail={
            'human_required': True,
            'punish_url': punish_url,
            'store_id': store_id,
            'challenge_action_url': (
                f'/api/stores/{store_id}/captcha/solve?mode=manual'
            ),
        },
    )


async def _safe_cleanup(cleanup: Any) -> None:
    if cleanup is None:
        return
    try:
        res = cleanup()
        if inspect.isawaitable(res):
            await res
    except Exception:
        pass


async def _click_element(
    locator: Any, *, timeout_ms: int = STEP_TIMEOUT_MS
) -> None:
    try:
        await locator.click(timeout=timeout_ms)
    except Exception:
        await locator.evaluate('e => e.click()')


class BrowserQianniuVideoTransport:
    """Browser-page implementation driving ``publish.htm`` + ``videoSelector``."""

    def __init__(self, store: Store, manager: Any) -> None:
        self._store = store
        self._manager = manager
        self._opened: Any = None
        self._cleanup: Any = None

    async def __aenter__(self) -> BrowserQianniuVideoTransport:
        return self

    async def __aexit__(self, *_args: object) -> None:
        await _safe_cleanup(self._cleanup)
        self._cleanup = None
        self._opened = None

    async def _ensure_driver(self, item_id: str) -> tuple[Any, Any]:
        if self._opened is not None:
            driver = self._opened.driver
            return driver, getattr(driver, 'page', None)
        edit_url = build_edit_item_url(item_id)
        opened, cleanup = await resolve_session_for_store(
            self._store,
            manager=self._manager,
            route_url=edit_url,
        )
        if opened is None:
            raise VideoStudioError(
                'SESSION_UNAVAILABLE',
                '请先打开已绑定的店铺浏览器并确认千牛已登录。',
                status_code=409,
            )
        assert_external_action_allowed(opened.session, 'open_tab')
        if getattr(opened.session, 'external', False):
            await _safe_cleanup(cleanup)
            raise VideoStudioError(
                'STORE_MISMATCH',
                (
                    '外部接入浏览器的千牛账号身份未校验，已拒绝自动回写，'
                    '请在托管店铺浏览器中发布或手动上传。'
                ),
                status_code=409,
            )
        self._opened = opened
        self._cleanup = cleanup
        driver = opened.driver
        return driver, getattr(driver, 'page', None)

    async def _guard_frame_state(self, page: Any, scope: Any = None) -> None:
        target = scope or page
        if target is None:
            return
        try:
            state = await target.evaluate(CHECK_FRAME_STATE_JS)
        except Exception:
            return
        if not isinstance(state, Mapping):
            return
        href = str(state.get('href') or '')
        punish_url = (
            find_punish_url(href)
            or find_punish_url(str(state.get('punishSrc') or ''), origin=href)
            or find_punish_url(str(state.get('bodySample') or ''), origin=href)
        )
        if (
            state.get('hasChallenge')
            or punish_url
            or _RISK_TEXT_RE.search(str(state.get('bodySample') or ''))
        ):
            await surface_video_challenge(self._store.id, punish_url, page)
            raise _human_required_error(self._store.id, punish_url)
        if state.get('hasLogin') or is_login_redirect(href, 'taobao'):
            raise VideoStudioError(
                'SESSION_UNAVAILABLE',
                '千牛登录已失效，请先在店铺浏览器完成登录后重试。',
                status_code=409,
            )

    async def _open_edit_page(self, item_id: str) -> Any:
        driver, page = await self._ensure_driver(item_id)
        edit_url = build_edit_item_url(item_id)
        await driver.open_page(edit_url)
        if page is not None:
            await self._guard_frame_state(page)
            try:
                await page.wait_for_selector(
                    VIDEO_FIELD_SELECTOR,
                    state='attached',
                    timeout=STEP_TIMEOUT_MS,
                )
            except Exception as exc:
                await self._guard_frame_state(page)
                raise VideoStudioError(
                    'EDIT_PAGE_UNAVAILABLE',
                    f'未能打开商品编辑页视频区域（{VIDEO_FIELD_SELECTOR}）',
                    status_code=502,
                    upstream_message=str(exc),
                ) from exc
            try:
                await page.keyboard.press('Escape')
            except Exception:
                pass
        return page

    async def read_item_video_state(
        self, item_id: str
    ) -> QianniuVideoItemSnapshot:
        page = await self._open_edit_page(item_id)
        raw = await page.evaluate(READ_AUCTION_VIDEOS_JS)
        if not isinstance(raw, Mapping) or not raw.get('foundField'):
            raise VideoStudioError(
                'VIDEO_FIELD_MISSING',
                f'商品 {item_id} 编辑页未找到商品视频模块（{VIDEO_FIELD_SELECTOR}）',
                status_code=502,
            )
        videos = raw.get('videos') or []
        vids = tuple(
            str(v.get('videoId')).strip()
            for v in videos
            if isinstance(v, Mapping) and v.get('videoId')
        )
        statuses = tuple(
            str(v.get('auditStatus') or '').strip()
            for v in videos
            if isinstance(v, Mapping)
        )
        return QianniuVideoItemSnapshot(
            item_id=item_id,
            title=str(raw.get('title') or ''),
            video_ids=vids,
            filled_count=max(len(vids), int(raw.get('filledSlots') or 0)),
            empty_slots=int(raw.get('emptySlots') or 0),
            max_items=int(raw.get('maxItems') or 5),
            audit_statuses=statuses,
        )

    async def _find_video_selector_frame(self, page: Any) -> Any:
        deadline = time.monotonic() + STEP_TIMEOUT_MS / 1000.0
        while time.monotonic() < deadline:
            await self._guard_frame_state(page)
            frame = next(
                (
                    f
                    for f in getattr(page, 'frames', ())
                    if PICKER_IFRAME_SUBSTRING in (getattr(f, 'url', '') or '')
                ),
                None,
            )
            if frame is not None:
                await frame.wait_for_load_state(
                    'domcontentloaded', timeout=STEP_TIMEOUT_MS
                )
                return frame
            await asyncio.sleep(0.25)
        raise VideoStudioError(
            'VIDEO_PICKER_MISSING',
            '未检测到千牛视频选择器 iframe（videoSelector.htm）',
            status_code=502,
        )

    async def _attach_video_file(
        self, page: Any, vframe: Any, video_path: Path
    ) -> None:
        up_btn = vframe.locator(LOCAL_UPLOAD_BTN_SELECTOR).first
        await up_btn.wait_for(state='visible', timeout=STEP_TIMEOUT_MS)
        try:
            async with page.expect_file_chooser(timeout=4000) as fc_info:
                await _click_element(up_btn, timeout_ms=STEP_TIMEOUT_MS)
            chooser = await fc_info.value
            await chooser.set_files([str(video_path)])
            return
        except Exception:
            pass
        file_inp = vframe.locator(FILE_INPUT_SELECTOR).first
        if not await file_inp.count():
            raise VideoStudioError(
                'UPLOAD_CONTROL_MISSING',
                '视频选择器内未找到文件上传控件（input[type="file"]）',
                status_code=502,
            )
        await file_inp.set_input_files(str(video_path))

    async def _reload_picker_frame(self, page: Any, vframe: Any) -> Any:
        """The uploaded card does not appear until the picker iframe reloads."""
        try:
            await vframe.reload(
                wait_until='domcontentloaded', timeout=STEP_TIMEOUT_MS
            )
        except Exception:
            try:
                await vframe.evaluate('location.reload()')
            except Exception:
                return vframe
        try:
            return await self._find_video_selector_frame(page)
        except VideoStudioError:
            return vframe

    async def _wait_for_uploaded_card(
        self,
        page: Any,
        vframe: Any,
        *,
        stem: str,
        before_titles: set[str],
    ) -> dict[str, Any]:
        deadline = time.monotonic() + UPLOAD_TIMEOUT_S
        searched = False
        stem_low = stem.lower()
        next_reload = time.monotonic() + RELOAD_INTERVAL_S
        while time.monotonic() < deadline:
            await self._guard_frame_state(page)
            await self._guard_frame_state(page, vframe)
            if time.monotonic() >= next_reload:
                vframe = await self._reload_picker_frame(page, vframe)
                next_reload = time.monotonic() + RELOAD_INTERVAL_S
            body_text = ''
            try:
                body_text = str(
                    await vframe.evaluate('document.body?.innerText || ""')
                )
            except Exception:
                body_text = ''
            if err_match := _UPLOAD_ERROR_RE.search(body_text):
                raise VideoStudioError(
                    'UPLOAD_FAILED',
                    f'千牛视频上传或转码失败：{err_match.group(0)}',
                    status_code=502,
                )
            cards = await vframe.evaluate(READ_VIDEO_CARDS_JS)
            if isinstance(cards, list):
                by_stem = next(
                    (
                        c
                        for c in cards
                        if isinstance(c, Mapping)
                        and stem_low in str(c.get('title') or '').lower()
                    ),
                    None,
                )
                if by_stem is not None:
                    return dict(by_stem)
                new_card = next(
                    (
                        c
                        for c in cards
                        if isinstance(c, Mapping)
                        and str(c.get('title') or '').strip()
                        and str(c.get('title') or '').strip()
                        not in before_titles
                    ),
                    None,
                )
                if new_card is not None:
                    return dict(new_card)
            if (
                not searched
                and time.monotonic() + (UPLOAD_TIMEOUT_S * 0.5) < deadline
            ):
                search_inp = vframe.locator(VIDEO_SEARCH_INPUT_SELECTOR).first
                if await search_inp.count():
                    await search_inp.fill(stem)
                    await search_inp.press('Enter')
                    searched = True
            await asyncio.sleep(POLL_INTERVAL_S)
        raise VideoStudioError(
            'UPLOAD_TIMEOUT',
            '等待视频上传及卡片出现超时，请到千牛视频空间确认状态',
            status_code=504,
        )

    async def _skip_smart_cut_prompt(self, page: Any, vframe: Any) -> None:
        """Click 「无需优化，直接上传」 wherever it renders (picker iframe or page)."""
        scopes = [vframe, *getattr(page, 'frames', ()), page]
        seen: list[Any] = []
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            for scope in scopes:
                if any(scope is s for s in seen):
                    continue
                try:
                    button = scope.get_by_text(SMART_CUT_SKIP_TEXT).first
                    if await button.count():
                        await _click_element(button, timeout_ms=3000)
                        return
                except Exception:
                    continue
            await asyncio.sleep(0.25)

    async def upload_and_bind_video(
        self,
        item_id: str,
        video_path: Path,
        *,
        before: QianniuVideoItemSnapshot,
    ) -> VideoBindReceipt:
        _, page = await self._ensure_driver(item_id)
        if before.filled_count >= before.max_items or before.empty_slots <= 0:
            raise VideoStudioError(
                'VIDEO_SLOTS_FULL',
                (
                    f'商品已有 {before.filled_count} 个主图视频'
                    f'（上限 {before.max_items}），请先在千牛删减后再试'
                ),
                status_code=409,
            )

        empty_slot = page.locator(EMPTY_VIDEO_SLOT_SELECTOR).first
        await empty_slot.wait_for(state='attached', timeout=STEP_TIMEOUT_MS)
        await _click_element(empty_slot)

        dialog = page.locator(PICKER_DIALOG_SELECTOR).first
        await dialog.wait_for(state='visible', timeout=STEP_TIMEOUT_MS)
        vframe = await self._find_video_selector_frame(page)

        initial_cards = await vframe.evaluate(READ_VIDEO_CARDS_JS)
        before_titles = {
            str(c.get('title') or '').strip()
            for c in (initial_cards if isinstance(initial_cards, list) else ())
            if isinstance(c, Mapping) and str(c.get('title') or '').strip()
        }

        await self._attach_video_file(page, vframe, video_path)
        matched = await self._wait_for_uploaded_card(
            page, vframe, stem=video_path.stem, before_titles=before_titles
        )

        card_loc = vframe.locator(VIDEO_CARD_SELECTOR).nth(
            int(matched['index'])
        )
        await card_loc.scroll_into_view_if_needed(timeout=STEP_TIMEOUT_MS)
        await _click_element(card_loc)
        await asyncio.sleep(0.5)

        confirm_btn = vframe.locator(CONFIRM_UPLOAD_BTN_SELECTOR).last
        btn_text = (await confirm_btn.inner_text()).strip()
        m = _CONFIRM_COUNT_RE.search(btn_text)
        if not m or int(m.group(1)) < 1 or await confirm_btn.is_disabled():
            raise VideoStudioError(
                'BIND_SELECT_FAILED',
                f'选中视频卡片后确认按钮状态异常：{btn_text!r}',
                status_code=502,
            )
        await _click_element(confirm_btn)

        await self._skip_smart_cut_prompt(page, vframe)

        await dialog.wait_for(state='hidden', timeout=STEP_TIMEOUT_MS)
        await asyncio.sleep(0.8)
        staged = await page.evaluate(READ_AUCTION_VIDEOS_JS)
        staged_ids = tuple(
            str(v.get('videoId')).strip()
            for v in ((staged or {}).get('videos') or ())
            if isinstance(v, Mapping) and v.get('videoId')
        )
        new_ids = [
            vid for vid in staged_ids if vid not in set(before.video_ids)
        ]
        if len(staged_ids) <= len(before.video_ids) and not new_ids:
            raise VideoStudioError(
                'BIND_STAGE_FAILED',
                '已点击确认上传，但表单 auctionVideos 未出现新绑定的视频',
                status_code=502,
            )
        return VideoBindReceipt(
            staged_video_id=new_ids[-1] if new_ids else staged_ids[-1],
            before_video_ids=before.video_ids,
            after_stage_video_ids=staged_ids,
            matched_card_title=str(matched.get('title') or ''),
        )

    async def _read_form_errors(self, page: Any) -> list[str]:
        try:
            raw = await page.evaluate(READ_FORM_ERRORS_JS)
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        return [str(item).strip() for item in raw if str(item).strip()][:8]

    async def submit_item_edit(self, item_id: str) -> VideoSubmitReceipt:
        _, page = await self._ensure_driver(item_id)
        await self._guard_frame_state(page)
        prep = await page.evaluate(PREP_SUBMIT_JS)
        if not isinstance(prep, Mapping) or not prep.get('found'):
            raise VideoStudioError(
                'SUBMIT_BUTTON_MISSING',
                '商品编辑页未找到「提交宝贝信息」按钮',
                status_code=502,
            )
        submit_btn = page.locator(SUBMIT_ITEM_BTN_SELECTOR).first
        await _click_element(submit_btn)

        deadline = time.monotonic() + STEP_TIMEOUT_MS / 1000.0
        while time.monotonic() < deadline:
            await self._guard_frame_state(page)
            cur_url = str(getattr(page, 'url', '') or '')
            if 'success.htm' in cur_url:
                qs = parse_qs(urlsplit(cur_url).query)
                primary = (qs.get('primaryId') or [None])[0]
                return VideoSubmitReceipt(
                    submitted=True,
                    success_url=cur_url.split('?', 1)[0],
                    primary_id=primary,
                )
            errors = await self._read_form_errors(page)
            if errors:
                raise VideoStudioError(
                    'SUBMIT_FORM_INVALID',
                    '千牛商品表单校验未通过：' + '；'.join(errors),
                    status_code=422,
                    detail={'form_errors': errors},
                )
            await asyncio.sleep(0.4)
        raise VideoStudioError(
            'SUBMIT_NOT_CONFIRMED',
            '点击提交宝贝信息后未跳转到提交成功页，请到千牛检查表单校验提示',
            status_code=502,
        )

    async def readback_verify(
        self,
        item_id: str,
        *,
        before: QianniuVideoItemSnapshot,
        bind_receipt: VideoBindReceipt,
    ) -> VideoReadbackResult:
        after = await self.read_item_video_state(item_id)
        before_set = set(before.video_ids)
        new_ids = tuple(vid for vid in after.video_ids if vid not in before_set)
        staged = bind_receipt.staged_video_id
        if staged and staged in after.video_ids:
            idx = after.video_ids.index(staged)
            status = (
                after.audit_statuses[idx]
                if idx < len(after.audit_statuses)
                else None
            )
            return VideoReadbackResult(
                matched=True,
                observed_video_ids=after.video_ids,
                new_video_ids=new_ids or (staged,),
                audit_status=status or None,
                detail='重载编辑页已核验新绑定视频 ID 持久化生效',
            )
        if new_ids and len(after.video_ids) > len(before.video_ids):
            return VideoReadbackResult(
                matched=True,
                observed_video_ids=after.video_ids,
                new_video_ids=new_ids,
                audit_status=after.audit_statuses[-1]
                if after.audit_statuses
                else None,
                detail='重载编辑页已核验主图视频数量与新视频 ID 落库生效',
            )
        return VideoReadbackResult(
            matched=False,
            observed_video_ids=after.video_ids,
            new_video_ids=new_ids,
            detail=(
                '已提交千牛但重载回读未检测到新绑定视频，请到千牛商品编辑页核对'
            ),
        )
