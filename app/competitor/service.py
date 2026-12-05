"""Orchestrate one read-only scan of a competitor shop's public item list.

Route: open the shop's public listing page in the user's own browser session,
let it load normally, and read only what a visitor can see — the JSON the page
itself fetched plus the rendered DOM. This module calls **no** internal/mtop
endpoint directly, forges no signature, and clicks nothing. A slider, login or
punish page stops the scan, persists what was already read, and waits for a
human to confirm the browser is clean before any further scan.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.competitor import extract, policy, shop_url
from app.competitor.diff import diff_snapshots
from app.competitor.snapshot import ShopSnapshot, now_iso
from app.competitor.store import ShopRecord, SnapshotStore

PageOpener = Callable[[Any, str], Awaitable[tuple[Any, Any]]]
ChallengeHandoff = Callable[[Any, Any, str], dict[str, Any]]
SETTLE_S = 2.0
XHR_WAIT_S = 4.0


@dataclass
class ScanOutcome:
    """Uniform verdict so the router/UI never parses module internals."""

    ok: bool
    kind: str
    shop_key: str = ''
    snapshot: dict[str, Any] | None = None
    diff: dict[str, Any] | None = None
    error: str | None = None
    challenge: str | None = None
    pages: int = 0
    item_count: int = 0
    notes: list[str] = field(default_factory=list)
    handoff: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Serialize for the API response."""
        return {
            'ok': self.ok,
            'kind': self.kind,
            'shop_key': self.shop_key,
            'snapshot': self.snapshot,
            'diff': self.diff,
            'error': self.error,
            'challenge': self.challenge,
            'pages': self.pages,
            'item_count': self.item_count,
            'notes': self.notes,
            **self.handoff,
        }


async def _call(fn: Any, *args: Any) -> Any:
    if not callable(fn):
        return None
    try:
        res = fn(*args)
        return await res if hasattr(res, '__await__') else res
    except Exception:
        return None


async def open_store_session(store: Any, route_url: str) -> tuple[Any, Any]:
    """Open a browser page for *store*, mirroring the collect route's rules.

    Returns ``(page, cleanup)``; ``(None, None)`` when no session is available.
    Taobao/Tmall stores go through the verified Qianniu session resolver; an
    external browser is never replaced by a managed one.
    """
    from app.browser.manager import browser_manager  # noqa: PLC0415
    from app.main_3_4.cdp_driver import (  # noqa: PLC0415
        DEFAULT_CDP_TIMEOUT_MS,
        CdpSucaiDriver,
    )
    from app.main_3_4.session_provider import (  # noqa: PLC0415
        resolve_session_for_store,
    )

    if store is None:
        return None, None
    await _call(browser_manager.refresh_external_session, store)
    port = browser_manager.get_cdp_port(store.id)
    if port is None:
        opened, cleanup = await resolve_session_for_store(
            store, route_url=route_url
        )
        if opened is None or getattr(opened, 'driver', None) is None:
            return None, None
        page = getattr(opened.driver, 'page', None) or opened.driver
        return page, cleanup
    driver = None
    try:
        driver = await CdpSucaiDriver.connect(
            cdp_port=port, timeout_ms=DEFAULT_CDP_TIMEOUT_MS
        )
        await driver.open_page(route_url)
    except Exception:
        if driver is not None:
            await _call(driver.close)
        return None, None

    async def _cleanup() -> None:
        await _call(driver.close)

    return (getattr(driver, 'page', None) or driver), _cleanup


class CompetitorService:
    """Add shops, scan them slowly, store snapshots, and diff two scans."""

    def __init__(
        self,
        *,
        store: SnapshotStore | None = None,
        scan_policy: policy.ScanPolicy | None = None,
        pacer: policy.ShopPacer | None = None,
        opener: PageOpener | None = None,
        settle_s: float = SETTLE_S,
        xhr_wait_s: float = XHR_WAIT_S,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.store = store if store is not None else SnapshotStore()
        self.pacer = pacer or policy.ShopPacer(scan_policy)
        self._opener = opener or open_store_session
        self._settle_s = settle_s
        self._xhr_wait_s = xhr_wait_s
        self._sleep = sleep

    @property
    def policy(self) -> policy.ScanPolicy:
        """The active (clamped) scan policy."""
        return self.pacer.policy

    async def add_shop(self, text: str, *, label: str = '') -> ShopRecord:
        """Parse a shop link/id and register it for read-only watching."""
        ref = shop_url.parse_shop_input(text)
        record = ShopRecord.from_ref(ref, label=label)
        return await self.store.save_shop(record)

    async def resume(self, shop_key: str) -> ShopRecord | None:
        """Human confirmed the challenge was handled: lift the pause."""
        record = await self.store.clear_pause(shop_key)
        self.pacer.resume(shop_key)
        return record

    async def _pause(self, record: ShopRecord, reason: str) -> None:
        self.pacer.record_challenge(record.key, reason)
        await self.store.set_pause(record.key, reason)

    async def scan(
        self,
        shop_key: str,
        *,
        store: Any = None,
        max_pages: int | None = None,
        on_challenge: ChallengeHandoff | None = None,
    ) -> ScanOutcome:
        """Read up to ``max_pages`` public listing pages of one shop."""
        record = await self.store.get_shop(shop_key)
        if record is None:
            return ScanOutcome(
                ok=False, kind='not_found', shop_key=shop_key,
                error=f'未登记的同行店铺：{shop_key}',
            )
        if record.paused:
            return ScanOutcome(
                ok=False, kind='paused', shop_key=shop_key,
                challenge=record.pause_reason,
                error=(
                    '该店铺扫描已暂停，需要人工在浏览器里处理验证/登录后'
                    '再点"恢复扫描"'
                ),
            )
        elapsed = policy.seconds_since_iso(record.last_scan_at)
        if elapsed < self.policy.min_interval_s:
            return ScanOutcome(
                ok=False, kind='cooldown', shop_key=shop_key,
                error=(
                    f'两次扫描间隔不足 {self.policy.min_interval_s:.0f}s，'
                    f'还需等待 {self.policy.min_interval_s - elapsed:.0f}s'
                ),
            )
        try:
            await self.pacer.begin(shop_key)
        except policy.ScanPaused as exc:
            return ScanOutcome(
                ok=False, kind='paused', shop_key=shop_key,
                challenge=exc.reason, error=str(exc),
            )
        except policy.ScanCooldown as exc:
            return ScanOutcome(
                ok=False, kind='cooldown', shop_key=shop_key, error=str(exc),
            )

        ref = shop_url.ShopRef(
            key=record.key, shop_id=record.shop_id, host=record.host,
            entry_url=record.entry_url, platform=record.platform,
            raw_input=record.raw_input, template_used=record.template_used,
        )
        pages = min(
            max(1, int(max_pages or self.policy.max_pages)),
            self.policy.max_pages,
        )
        first_url = shop_url.page_url(ref, 1)
        page, cleanup = await self._opener(store, first_url)
        if page is None:
            self.pacer.record_failure(shop_key)
            return ScanOutcome(
                ok=False, kind='no_session', shop_key=shop_key,
                error='没有可用的浏览器会话，无法打开同行店铺页面',
            )
        capture = extract.ShopListCapture().attach(page)
        snapshot = ShopSnapshot(
            shop_key=shop_key, snapshot_id='', scanned_at=now_iso(),
            entry_url=first_url, shop_id=record.shop_id,
        )
        notes: list[str] = []
        if record.template_used:
            notes.append(
                '店铺页 URL 由未验证模板拼出（只给了店铺 ID）；'
                '建议改粘贴店铺"所有宝贝"页完整链接'
            )
        try:
            collected: list[extract.ShopItem] = []
            for page_no in range(1, pages + 1):
                url = shop_url.page_url(ref, page_no)
                if page_no > 1:
                    await self._sleep(self.policy.page_gap_s)
                current = str(getattr(page, 'url', '') or '')
                goto = getattr(page, 'goto', None)
                if current != url and callable(goto):
                    await _call(goto, url)
                elif current != url and not callable(goto):
                    notes.append('页面不支持导航，只读了当前页')
                    snapshot.truncated = True
                    break
                await self._sleep(self._settle_s)
                await capture.wait(timeout_s=self._xhr_wait_s)
                html = await _call(getattr(page, 'content', None)) or ''
                current_url = getattr(page, 'url', '') or url
                reason = extract.detect_challenge(
                    url=str(current_url), html=str(html)
                ) or capture.challenge()
                snapshot.pages = page_no
                if reason:
                    snapshot.challenge = {
                        'reason': reason, 'page': page_no, 'url': str(current_url),
                    }
                    snapshot.items = extract.merge_items(
                        collected, capture.items(),
                        extract.items_from_dom(
                            await _call(
                                getattr(page, 'evaluate', None),
                                extract.SHOP_ITEMS_DOM_JS,
                            )
                        ),
                    )
                    snapshot.notes = notes + [f'第 {page_no} 页遇到拦截，已暂停']
                    snapshot.truncated = True
                    await self.store.save_snapshot(snapshot)
                    await self._pause(record, reason)
                    handoff = (
                        on_challenge(page, cleanup, reason)
                        if on_challenge is not None
                        else {}
                    )
                    if handoff.get('takeover_id'):
                        cleanup = None
                    return ScanOutcome(
                        ok=False, kind='paused', shop_key=shop_key,
                        snapshot=snapshot.as_dict(), challenge=reason,
                        pages=page_no, item_count=len(snapshot.items),
                        error=(
                            '遇到滑块/验证/登录拦截，已暂停并保留已读到的部分；'
                            '请人工在浏览器里处理后点"恢复扫描"（不自动绕过）'
                        ),
                        notes=snapshot.notes,
                        handoff=handoff,
                    )
                dom_rows = await _call(
                    getattr(page, 'evaluate', None), extract.SHOP_ITEMS_DOM_JS
                )
                before = {it.item_id for it in collected}
                collected = extract.merge_items(
                    collected, capture.items(), extract.items_from_dom(dom_rows)
                )
                gained = {it.item_id for it in collected} - before
                if not gained:
                    notes.append(f'第 {page_no} 页没有新商品，停止翻页')
                    break
                if page_no == pages:
                    snapshot.truncated = True
                    notes.append(
                        f'达到单次页数上限 {pages} 页，可能还有更多商品未读'
                    )
            snapshot.items = collected
            snapshot.source = (
                'page_xhr+dom' if capture.payloads else 'dom'
            )
            snapshot.notes = notes
            await self.store.save_snapshot(snapshot)
            await self.store.touch_scan(shop_key, snapshot.scanned_at)
            self.pacer.record_success(shop_key)
        except Exception as exc:
            self.pacer.record_failure(shop_key)
            return ScanOutcome(
                ok=False, kind='error', shop_key=shop_key,
                error=f'{type(exc).__name__}: {exc}',
                pages=snapshot.pages, item_count=len(snapshot.items),
            )
        finally:
            capture.detach()
            if cleanup is not None:
                await _call(cleanup)

        previous = await self.store.latest_snapshot(
            shop_key, exclude=snapshot.snapshot_id
        )
        comparison = diff_snapshots(previous, snapshot)
        return ScanOutcome(
            ok=True, kind='ok', shop_key=shop_key,
            snapshot=snapshot.as_dict(), diff=comparison.as_dict(),
            pages=snapshot.pages, item_count=len(snapshot.items), notes=notes,
        )

    async def diff(
        self, shop_key: str, *, base_id: str | None, target_id: str | None
    ) -> dict[str, Any] | None:
        """Diff two stored snapshots; defaults to the two most recent."""
        rows = await self.store.list_snapshots(shop_key)
        if not rows:
            return None
        target_id = target_id or rows[0]['snapshot_id']
        target = await self.store.get_snapshot(shop_key, target_id)
        if target is None:
            return None
        base = None
        if base_id:
            base = await self.store.get_snapshot(shop_key, base_id)
        else:
            base = await self.store.latest_snapshot(
                shop_key, exclude=target_id
            )
        return diff_snapshots(base, target).as_dict()
