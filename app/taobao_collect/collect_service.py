"""Orchestrate collection: list, then detail, under the shared pacing policy.

The page path is the only one that works for ``tadget`` (in-page fetch and
JSONP are both blocked), so listing always goes through navigation. Detail can
come from the page's embedded ``ICE SSR`` / ``apiStack`` or from MTOP directly,
and multi-platform dispatch supports Taobao, Tmall, 1688, and Douyin.

Pacing is the same policy the upload path uses: a minimum gap between calls and
a cooldown after a challenge, so a punished endpoint is left alone instead of
being retried.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from app.taobao_collect import (
    category,
    desc_decrypt,
    detail,
    mtop_client,
    platforms,
    tadget,
    urls,
    window_json,
)
from app.taobao_publish.upload_gate import UploadGate

collect_gate = UploadGate()

DETAIL_VERSION = '1.0'


@dataclass(frozen=True)
class CollectOutcome:
    """A uniform verdict so callers do not parse three modules' errors."""

    ok: bool
    kind: str
    items: tuple[dict[str, Any], ...] = ()
    detail: dict[str, Any] | None = None
    error: str | None = None


def _file_items(payload: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(payload, Mapping):
        return ()
    module = payload.get('module')
    if not isinstance(module, Mapping):
        return ()
    rows = module.get('file_module')
    if not isinstance(rows, list):
        return ()
    return tuple(row for row in rows if isinstance(row, dict))


def _detail_data(stack: Any) -> Mapping[str, Any]:
    if not isinstance(stack, Mapping):
        raise detail.DetailError('apiStack was not an object')
    if 'ret' in stack:
        return detail.unwrap_mtop(stack)
    return stack


async def _maybe_enrich_desc(
    data: dict[str, Any],
    page: Any,
    item_id: str | int,
    *,
    cookies: Mapping[str, str] | None,
    client: Any,
    allow_mtop_without_url: bool,
) -> dict[str, Any]:
    """Merge the richest description source, never replacing a better one.

    Order: description HTML already collected from the page's own payload
    (apiStack/ICE) wins; then ``pcDescUrl``; then ``mtop.taobao.detail.getdesc``
    (6.0 ``pcDescContent`` -> 1.0 -> 7.0 ``components``). Images from every
    source are merged, so a thin DOM fallback is extended rather than kept.
    """
    desc = data.get('desc') if isinstance(data.get('desc'), Mapping) else {}
    have_images = list(desc.get('images') or ())
    have_html = desc.get('html')
    pc_desc_url = data.get('pc_desc_url') or desc.get('pc_url')
    can_try_mtop = bool(cookies) and (
        bool(pc_desc_url) or allow_mtop_without_url
    )
    if not pc_desc_url and not can_try_mtop:
        return data
    fetched = await desc_decrypt.fetch_desc(
        page,
        item_id,
        cookies=cookies if can_try_mtop else None,
        pc_desc_url=pc_desc_url,
        client=client,
    )
    if properties := fetched.get('item_properties'):
        desc = {**desc, 'item_properties': properties}
        data['desc'] = desc
    new_images = list(fetched.get('images') or ())
    new_html = fetched.get('html')
    if not new_images and not new_html:
        return data
    merged: list[str] = []
    for url in (*have_images, *new_images):
        if url and url not in merged:
            merged.append(url)
    data['desc'] = {
        **desc,
        'images': merged,
        'pc_url': fetched.get('pc_url') or pc_desc_url or desc.get('pc_url'),
        'html': have_html or new_html,
        'source': desc.get('source')
        if have_html
        else (fetched.get('source') or desc.get('source')),
    }
    return data


def _resolve_platform(platform: str, source_url: str | None) -> str:
    norm = (platform or 'taobao').strip().lower()
    if norm == 'taobao' and source_url:
        try:
            return urls.parse_item_url(source_url).platform
        except urls.ItemUrlError:
            host = (urlparse(source_url).netloc or '').lower()
            if host == 'tmall.com' or host == 'tmall.hk' or '.tmall.' in host:
                return 'tmall'
            if host == '1688.com' or host.endswith('.1688.com'):
                return '1688'
            if (
                host in ('jinritemai.com', 'douyin.com')
                or host.endswith('.jinritemai.com')
                or host.endswith('.douyin.com')
            ):
                return 'douyin'
    return norm


class CollectService:
    """Run one collection call at a time, paced and cooled down like uploads."""

    def __init__(self, *, gate: UploadGate | None = None) -> None:
        self._gate = gate if gate is not None else collect_gate

    async def _fetch(self, page: Any, url: str) -> str:
        await self._gate.begin()
        try:
            result = await tadget.fetch_via_page(page, url)
        except tadget.TadgetError:
            self._gate.record_failure()
            raise
        return result.text

    async def list_items(
        self,
        page: Any,
        *,
        tb_token: str,
        page_no: int = 1,
        cat_id: int | str | None = None,
        key: str | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """List picture-space files via ``tadget`` ``json_batch_query``.

        Note (``接口总表.md`` §20.2): live testing verified that ``tadget``
        ``cmd=json_batch_query`` returns picture-space ``file_module`` records
        (``pictureId``, ``picturePath``, ``name``, ``pixel``) rather than
        arbitrary category product listings.
        """
        url = tadget.batch_query_url(
            tb_token=tb_token, page=page_no, cat_id=cat_id, key=key
        )
        text = await self._fetch(page, url)
        try:
            payload = tadget.extract_payload(text)
        except ValueError:
            self._gate.record_failure()
            raise
        self._gate.record_success()
        return _file_items(payload)

    async def _finalize(self, page: Any, data: dict[str, Any]) -> Any:
        """Fill images from ``window.Json``/DOM and any missing leaf category."""
        merged = await window_json.enrich(page, data)
        if merged.get('platform') == 'taobao' and not merged.get('category_id'):
            merged = await category.enrich_category(
                page, merged.get('item_id'), merged
            )
        return platforms.sanitize_detail_payload(merged)

    async def detail_from_page(self, page: Any, item_id: str | int) -> dict:
        text = await self._fetch(page, detail.detail_url(item_id))
        try:
            stack = detail.extract_api_stack(text)
        except ValueError as exc:
            self._gate.record_failure()
            raise detail.DetailError(
                'page apiStack was not valid JSON'
            ) from exc
        if stack is None:
            self._gate.record_failure()
            raise detail.DetailError('page carried no apiStack')
        try:
            data = _detail_data(stack)
        except detail.DetailError:
            self._gate.record_failure()
            raise
        self._gate.record_success()
        return detail.normalise_detail(data)

    async def detail_via_mtop(
        self,
        item_id: str | int,
        cookies: Mapping[str, str],
        *,
        client: Any = None,
    ) -> dict:
        await self._gate.begin()
        result = await mtop_client.call(
            detail.DETAIL_API,
            DETAIL_VERSION,
            {'id': str(item_id)},
            cookies,
            client=client,
        )
        if not result.ok:
            if result.kind == mtop_client.HUMAN_REQUIRED:
                self._gate.record_challenge()
            else:
                self._gate.record_failure()
            raise detail.DetailError(f'mtop detail failed: {result.kind}')
        self._gate.record_success()
        raw = result.data if isinstance(result.data, Mapping) else {}
        return detail.normalise_detail(raw)

    async def _detail_other_platform(
        self,
        target_platform: str,
        page: Any,
        item_id: str | int,
        *,
        source_url: str | None,
        cookies: Mapping[str, str] | None,
        client: Any,
        fetch_desc: bool,
    ) -> CollectOutcome:
        await self._gate.begin()
        try:
            if target_platform == 'tmall':
                data = await platforms.analysis_detail_from_tmall(page, item_id)
                if fetch_desc:
                    data = await _maybe_enrich_desc(
                        data,
                        page,
                        item_id,
                        cookies=cookies,
                        client=client,
                        allow_mtop_without_url=True,
                    )
            elif target_platform == '1688':
                data = await platforms.collect_1688_detail(page, item_id)
            elif target_platform == 'douyin':
                data = await platforms.collect_douyin_detail(
                    page, item_id, source_url=source_url
                )
            else:
                self._gate.record_failure()
                return CollectOutcome(
                    ok=False,
                    kind=mtop_client.API_ERROR,
                    error=f'unsupported platform: {target_platform}',
                )
        except (detail.DetailError, tadget.TadgetError, ValueError) as exc:
            self._gate.record_failure()
            return CollectOutcome(
                ok=False, kind=mtop_client.API_ERROR, error=str(exc)
            )
        self._gate.record_success()
        return CollectOutcome(
            ok=True,
            kind=mtop_client.OK,
            detail=await self._finalize(page, data),
        )

    async def detail(
        self,
        page: Any,
        item_id: str | int,
        *,
        platform: str = 'taobao',
        source_url: str | None = None,
        cookies: Mapping[str, str] | None = None,
        client: Any = None,
        fetch_desc: bool = True,
    ) -> CollectOutcome:
        """Dispatch by *platform*; Taobao tries ICE SSR, apiStack, then MTOP."""
        target_platform = _resolve_platform(platform, source_url)
        if target_platform != 'taobao':
            return await self._detail_other_platform(
                target_platform,
                page,
                item_id,
                source_url=source_url,
                cookies=cookies,
                client=client,
                fetch_desc=fetch_desc,
            )

        target_url = detail.detail_url(item_id)
        cur_url = getattr(page, 'url', None)
        nav_error: tadget.TadgetError | None = None
        if (
            isinstance(cur_url, str)
            and cur_url
            and not urls.url_matches_target(cur_url, target_url)
            and callable(getattr(page, 'goto', None))
        ):
            try:
                await self._fetch(page, target_url)
            except tadget.TadgetError as exc:
                if cookies is None:
                    return CollectOutcome(
                        ok=False,
                        kind=mtop_client.API_ERROR,
                        error=str(exc),
                    )
                nav_error = exc

        if nav_error is None:
            ice = None
            evaluate = getattr(page, 'evaluate', None)
            if callable(evaluate):
                try:
                    raw = evaluate(
                        '(() => window.__ICE_APP_CONTEXT__'
                        '?.loaderData?.home?.data?.res) || null'
                    )
                except Exception:
                    raw = None
                if hasattr(raw, '__await__'):
                    raw = await raw
                if isinstance(raw, Mapping):
                    ice = raw
            if ice is None:
                try:
                    text = (
                        page.content()
                        if hasattr(page, 'content')
                        else page
                        if isinstance(page, str)
                        else ''
                    )
                    if hasattr(text, '__await__'):
                        text = await text
                except Exception:
                    text = ''
                ice = await detail.extract_ice_ssr(text) if text else None
            if ice:
                data = detail.normalise_ice_res(ice)
                if data.get('title') or data.get('images') or data.get('skus'):
                    self._gate.record_success()
                    if fetch_desc:
                        data = await _maybe_enrich_desc(
                            data,
                            page,
                            item_id,
                            cookies=cookies,
                            client=client,
                            allow_mtop_without_url=True,
                        )
                    return CollectOutcome(
                        ok=True,
                        kind=mtop_client.OK,
                        detail=await self._finalize(page, data),
                    )
            try:
                data = await self.detail_from_page(page, item_id)
                if fetch_desc:
                    data = await _maybe_enrich_desc(
                        data,
                        page,
                        item_id,
                        cookies=cookies,
                        client=client,
                        allow_mtop_without_url=True,
                    )
                return CollectOutcome(
                    ok=True,
                    kind=mtop_client.OK,
                    detail=await self._finalize(page, data),
                )
            except (detail.DetailError, tadget.TadgetError) as exc:
                page_error = exc
        else:
            page_error = nav_error
        if cookies is None:
            return CollectOutcome(
                ok=False,
                kind=mtop_client.API_ERROR,
                error=str(page_error),
            )
        try:
            data = await self.detail_via_mtop(item_id, cookies, client=client)
            if fetch_desc:
                data = await _maybe_enrich_desc(
                    data,
                    page,
                    item_id,
                    cookies=cookies,
                    client=client,
                    allow_mtop_without_url=False,
                )
            return CollectOutcome(
                ok=True,
                kind=mtop_client.OK,
                detail=await self._finalize(page, data),
            )
        except detail.DetailError as exc:
            return CollectOutcome(
                ok=False, kind=mtop_client.API_ERROR, error=str(exc)
            )
