"""Same-origin publishing from a caller-owned, signed-in Playwright page.

A wire mapper is required: the five editor DTO sections are not a verified
marketplace form. Challenges return as gates by default, or attempt isolated-tab
x5sec recovery with a single replay when both the global setting
(:func:`app.utils.captcha.is_captcha_auto_solve_enabled`) and
``auto_solve_slider`` allow it.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from app.main_3_4.http_mtop import MtopErrorKind
from app.main_3_4.http_qianniu import QianniuHttpError, parse_upload_response
from app.main_3_4.x5sec import find_punish_url, recover_punish
from app.taobao_publish import submit_endpoints as endpoints
from app.taobao_publish.capture import ProbeKind, ProbeRegistry
from app.taobao_publish.descriptions import (
    DescBackfillRequest,
    plan_desc_backfill,
)
from app.taobao_publish.filters import FilterConfig, FilterOutcome, run_filters
from app.taobao_publish.fixes import (
    FixChainResult,
    FixConfig,
    FixContext,
    apply_fix_chain,
    iter_goods_image_urls,
)
from app.taobao_publish.payload_dto import GoodsState
from app.taobao_publish.submit_contract import (
    ERR_SUBMIT_LIMIT,
    GateCode,
    RecoverableGate,
    SubmitHeaders,
    SubmitPhase,
)
from app.taobao_publish.upload import STREAM_UPLOAD_PREPARE_URL, ImageFile
from app.taobao_publish.upload_gate import UploadGate, upload_gate
from app.taobao_publish.upload_service import (
    UploadFailure,
    UploadPaused,
    UploadService,
)
from app.taobao_publish.upload_transport import (
    PageUploadTransport,
    UploadTransportError,
)
from app.utils.captcha import is_captcha_auto_solve_enabled

_READ_FORM = """
({endpoint}) => {
  const target = new URL(endpoint);
  const forms = Array.from(document.forms).filter(form => {
    const action = new URL(form.action, document.baseURI);
    return form.method === 'post' &&
      form.enctype === 'application/x-www-form-urlencoded' &&
      action.origin === target.origin && action.pathname === target.pathname;
  });
  if (forms.length !== 1) return null;
  const form = forms[0];
  const fields = Array.from(new FormData(form));
  return {
    action: form.action,
    fields: fields.filter(([, value]) => typeof value === 'string'),
    hasFiles: fields.some(([, value]) => typeof value !== 'string'),
  };
}
"""
_POST_FORM = """
async ({url, documentUrl, headers, body, timeoutMs}) => {
  if (location.href !== documentUrl) {
    return {status: 0, body: '', error: 'Publish page changed before submit'};
  }
  try {
    const response = await fetch(url, {
      method: 'POST', mode: 'same-origin', credentials: 'include',
      redirect: 'manual', headers, body, signal: AbortSignal.timeout(timeoutMs),
    });
    return {status: response.status, body: await response.text()};
  } catch (error) {
    return {status: 0, body: '', error: error.name};
  }
}
"""
_PUNISH_MARKERS = (
    '_____tmd_____/punish',
    '/_____tmd_____/slide',
    'bixi.alicdn.com/punish/punish',
    'nc_1_n1z',
    'x5secdata',
    'anti_creep',
    'captcha',
    'fail_sys_user_validate',
    'rgv587',
)


@dataclass(frozen=True)
class PublishExecutionRequest:
    state: GoodsState | Mapping[str, Any] = field(repr=False)
    filter_config: FilterConfig | Mapping[str, Any] | None = None
    fix_config: FixConfig | Mapping[str, Any] | None = None
    target_platform: str = 'taobao'
    endpoint_mode: str = 'v2'
    dry_run: bool = False
    probe_registry: ProbeRegistry | None = None
    auto_solve_slider: bool | None = None


@dataclass(frozen=True)
class PublishExecutionResult:
    status: Literal['filtered', 'draft', 'published', 'gate_required', 'failed']
    item_new_id: str | None = None
    reasons: tuple[str, ...] = ()
    payload: dict[str, Any] | None = field(default=None, repr=False)
    filter_outcome: FilterOutcome | None = field(default=None, repr=False)
    applied_fixes: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()
    response_status: int | None = None
    response_body: str | None = field(default=None, repr=False)
    gate_code: GateCode | None = None


@dataclass(frozen=True)
class PublishForm:
    """Explicit controls and headers from a caller's verified form codec."""

    fields: endpoints.FormFields = field(repr=False)
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class PublishFormContext:
    phase: SubmitPhase
    endpoint: str = field(repr=False)
    state: GoodsState = field(repr=False)
    payload: dict[str, Any] = field(repr=False)
    page_fields: tuple[tuple[str, str], ...] = field(repr=False)
    tokens: Mapping[str, str] = field(repr=False)
    item_new_id: str | None = None
    description_plan: Any = field(default=None, repr=False)


FormMapper = Callable[[PublishFormContext], PublishForm | endpoints.FormFields]
FormReader = Callable[[Any, str], Awaitable[Mapping[str, Any] | None]]
ExternalImageLoader = Callable[[str], Awaitable[ImageFile | None]]


def _resolve_auto_solve(requested: bool | None) -> bool:
    """Global setting is the single source of truth; off means never drag."""
    if not is_captcha_auto_solve_enabled():
        return False
    return True if requested is None else bool(requested)


@dataclass(frozen=True)
class _SubmitTarget:
    platform: str
    mode: str
    registry: ProbeRegistry | None = None
    item_id: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    plan: Any = field(default=None, repr=False)
    auto_solve_slider: bool = False


@dataclass(frozen=True)
class _Response:
    status: int = 0
    body: str = field(default='', repr=False)
    data: Any = field(default=None, repr=False)
    gate: GateCode | None = None
    error: str = ''
    punish_url: str | None = field(default=None, repr=False)


def _gate(text: str, status: int = 0) -> GateCode | None:
    if ERR_SUBMIT_LIMIT in text or status == 429:
        return GateCode.RATE_LIMITED
    if any(
        marker in text.lower().replace('\\/', '/') for marker in _PUNISH_MARKERS
    ):
        return GateCode.SLIDER_REQUIRED
    if status in (401, 403, 419, 420):
        return GateCode.HEADER_UNAVAILABLE
    return None


def _response_success(response: _Response) -> bool:
    return (
        200 <= response.status < 300
        and not response.gate
        and not response.error
        and isinstance(response.data, Mapping)
        and not endpoints.submit_data_has_error(response.data)
    )


def _created_id(response: _Response, source_id: str) -> str | None:
    if not _response_success(response):
        return None
    return endpoints.extract_created_item_id(response.data, source_id=source_id)


class BrowserSubmitAdapter:
    """Use an authorized page and a verified mapper; load no images by default.

    An optional form reader supplies ``action``, ordered ``fields`` pairs and
    ``hasFiles`` for a verified SPA form. An optional image loader decides which
    URLs belong in the destination picture space and supplies their bytes.
    """

    def __init__(
        self,
        page: Any = None,
        *,
        form_mapper: FormMapper | None = None,
        form_reader: FormReader | None = None,
        draft_to_state: Callable[[Any], GoodsState] | None = None,
        external_image_loader: ExternalImageLoader | None = None,
        target_platform: str = 'taobao',
        endpoint_mode: str = 'v2',
        fix_context: FixContext | None = None,
        timeout_s: float = 30,
        gate: UploadGate | None = None,
    ) -> None:
        self._page = page
        self._mapper = form_mapper
        self._reader = form_reader
        self._state_from_draft = draft_to_state
        self._load_image = external_image_loader
        self._target, self._mode = target_platform, endpoint_mode
        self._fix_context = fix_context or FixContext()
        self._timeout = timeout_s
        self._gate = gate
        self._lock = asyncio.Lock()

    async def execute_publish(
        self,
        page: Any,
        state: GoodsState | Mapping[str, Any],
        *,
        filter_config: FilterConfig | Mapping[str, Any] | None = None,
        fix_config: FixConfig | Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        endpoint_mode: str = 'v2',
        dry_run: bool = False,
        probe_registry: ProbeRegistry | None = None,
        auto_solve_slider: bool | None = None,
    ) -> PublishExecutionResult:
        return await self.execute(
            page,
            PublishExecutionRequest(
                state,
                filter_config,
                fix_config,
                target_platform,
                endpoint_mode,
                dry_run,
                probe_registry,
                auto_solve_slider,
            ),
        )

    def dry_run_publish(
        self,
        state: GoodsState | Mapping[str, Any],
        *,
        filter_config: FilterConfig | Mapping[str, Any] | None = None,
        fix_config: FixConfig | Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        **_ignored: Any,
    ) -> PublishExecutionResult:
        """Build draft payload without requiring or touching a browser page."""
        outcome = run_filters(state, filter_config)
        if not outcome.passed:
            return PublishExecutionResult(
                'filtered', reasons=outcome.reasons, filter_outcome=outcome
            )
        config = fix_config
        if not isinstance(config, FixConfig):
            config = FixConfig.model_validate(config or {})
        context = replace(self._fix_context, target_platform=target_platform)
        fixed = apply_fix_chain(outcome.filtered_state, config, context=context)
        return PublishExecutionResult(
            'draft',
            reasons=outcome.reasons,
            payload=fixed.payload,
            filter_outcome=outcome,
            applied_fixes=fixed.applied,
            unverified=fixed.unverified,
        )

    async def execute(
        self, page: Any, req: PublishExecutionRequest
    ) -> PublishExecutionResult:
        if req.dry_run:
            return self.dry_run_publish(
                req.state,
                filter_config=req.filter_config,
                fix_config=req.fix_config,
                target_platform=req.target_platform,
            )
        outcome = run_filters(req.state, req.filter_config)
        if not outcome.passed:
            return PublishExecutionResult(
                'filtered', reasons=outcome.reasons, filter_outcome=outcome
            )
        config = req.fix_config
        if not isinstance(config, FixConfig):
            config = FixConfig.model_validate(config or {})
        context = replace(
            self._fix_context, target_platform=req.target_platform
        )
        fixed = apply_fix_chain(outcome.filtered_state, config, context=context)
        ready = PublishExecutionResult(
            'draft',
            reasons=outcome.reasons,
            payload=fixed.payload,
            filter_outcome=outcome,
            applied_fixes=fixed.applied,
            unverified=fixed.unverified,
        )
        auto_solve = _resolve_auto_solve(req.auto_solve_slider)
        target = _SubmitTarget(
            req.target_platform,
            req.endpoint_mode,
            req.probe_registry,
            auto_solve_slider=auto_solve,
        )
        response, payload = await self._submit(page, fixed, config, target)
        if (
            response.gate == GateCode.SLIDER_REQUIRED
            and auto_solve
            and await self._try_solve_slider(
                page,
                response.punish_url or response.body,
                origin=endpoints.submit_url(
                    req.target_platform, req.endpoint_mode
                ),
                punish_url=response.punish_url,
            )
        ):
            response, payload = await self._submit(page, fixed, config, target)
        item_id = _created_id(response, str(fixed.state.sourceId))
        reasons = list(ready.reasons)
        if response.error:
            reasons.append(response.error)
        if response.gate == GateCode.SLIDER_REQUIRED and auto_solve:
            reasons.append(
                'Auto-solve slider did not clear challenge; complete verification in the seller UI'
            )
        if not item_id and not response.gate and not response.error:
            reasons.append(
                'Submit did not confirm a new item ID; do not retry blindly'
            )
        status = (
            'published'
            if item_id
            else ('gate_required' if response.gate else 'failed')
        )
        return replace(
            ready,
            status=status,
            item_new_id=item_id,
            reasons=tuple(reasons),
            payload=payload,
            response_status=response.status or None,
            response_body=response.body or None,
            gate_code=response.gate,
        )

    async def _try_solve_slider(
        self,
        page: Any,
        text: str,
        *,
        origin: str | None = None,
        punish_url: str | None = None,
    ) -> bool:
        """Attempt x5sec recovery in an isolated tab without leaving documentUrl."""
        if not is_captcha_auto_solve_enabled():
            return False
        target_punish = punish_url or find_punish_url(text or '', origin=origin)
        ctx = getattr(page, 'context', None)
        new_page = getattr(ctx, 'new_page', None)
        if not callable(new_page):
            return False
        punish_page = None
        try:
            punish_page = await new_page()
            res = await recover_punish(punish_page, punish_url=target_punish)
            return bool((res or {}).get('cleared'))
        except Exception:
            return False
        finally:
            if punish_page is not None:
                close_fn = getattr(punish_page, 'close', None)
                if callable(close_fn):
                    try:
                        await close_fn()
                    except Exception:
                        pass

    async def _submit(
        self,
        page: Any,
        fixed: FixChainResult,
        config: FixConfig,
        target: _SubmitTarget,
    ) -> tuple[_Response, dict[str, Any]]:
        image_count = (
            len(
                dict.fromkeys(
                    url
                    for url in iter_goods_image_urls(fixed.state)
                    if endpoints.is_image_url(url)
                )
            )
            if self._load_image is not None
            else 0
        )
        total_timeout = max(self._timeout, self._timeout * (1 + image_count))
        async with self._lock:
            try:
                async with asyncio.timeout(total_timeout):
                    return await self._prepare_and_post(
                        page, fixed, config, target
                    )
            except (
                QianniuHttpError,
                UploadPaused,
                UploadFailure,
                UploadTransportError,
            ) as exc:
                gate = await self._upload_gate(page, exc)
                return _Response(
                    gate=gate,
                    body=str(getattr(exc, 'publish_body', '') or ''),
                    error=str(exc),
                    punish_url=getattr(exc, 'publish_punish_url', None),
                ), fixed.payload
            except TimeoutError:
                error = 'Publish timed out; request outcome may be unknown'
            except Exception as exc:
                error = f'Publish transport failed ({type(exc).__name__})'
            return _Response(error=error), fixed.payload

    async def _upload_gate(self, page, error: Exception) -> GateCode | None:
        if gate := getattr(error, 'publish_gate', None):
            return gate
        if isinstance(error, UploadPaused):
            return GateCode.X5_REQUIRED
        if gate := await self._current_page_gate(page):
            return gate
        kind = getattr(error, 'kind', None)
        if kind == MtopErrorKind.HUMAN_REQUIRED:
            return GateCode.SLIDER_REQUIRED
        if kind in (MtopErrorKind.SESSION_EXPIRED, MtopErrorKind.TOKEN_EXPIRED):
            return GateCode.HEADER_UNAVAILABLE
        return None

    async def _prepare_and_post(
        self,
        page: Any,
        fixed: FixChainResult,
        config: FixConfig,
        target: _SubmitTarget,
    ) -> tuple[_Response, dict[str, Any]]:
        state, payload = fixed.state, fixed.payload
        item_id, registry = target.item_id, target.registry
        if self._mapper is None:
            return _Response(
                error='FormatSubmitData is unverified; supply a form mapper'
            ), payload
        endpoint = endpoints.submit_url(target.platform, target.mode)
        part_edit = target.platform == 'taobao' and item_id is not None
        url = endpoints.publish_page_url(
            target.platform,
            item_id=item_id,
            part_edit=part_edit,
            category_id=None if part_edit else state.cateId,
        )
        nav = await page.goto(url, wait_until='domcontentloaded')
        html = await page.content()
        gate = self._page_gate(page, html, getattr(nav, 'status', 0))
        if gate is not None:
            return _Response(
                gate=gate,
                body=endpoints.diagnostic_body(html, {}),
                error='Publish page is gated',
                punish_url=find_punish_url(html, origin=url)
                or find_punish_url(getattr(page, 'url', ''), origin=url),
            ), payload
        document_url = page.url
        if not endpoints.same_origin(document_url.split('#', 1)[0], endpoint):
            return _Response(
                gate=GateCode.HEADER_UNAVAILABLE,
                error='Publish page left the expected origin',
            ), payload
        form = await (
            self._reader(page, endpoint)
            if self._reader
            else page.evaluate(_READ_FORM, {'endpoint': endpoint})
        )
        if not isinstance(form, Mapping) or form.get('hasFiles'):
            return _Response(
                error='No unambiguous, URL-encoded publish form'
            ), payload
        action = form.get('action')
        if not isinstance(action, str) or not endpoints.valid_submit_action(
            action, endpoint
        ):
            return _Response(
                error='Publish form action does not match the endpoint'
            ), payload
        if item_id is None:
            replacements = await self._rehost_urls(
                page,
                iter_goods_image_urls(fixed.state),
                target.registry,
                auto_solve_slider=target.auto_solve_slider,
            )
            if replacements:
                upload_config = FixConfig(
                    image_replacements=replacements,
                    dual_3_4_keys=config.dual_3_4_keys,
                )
                hosted = apply_fix_chain(fixed.state, upload_config)
                state, payload = hosted.state, hosted.payload
        cookies = await page.context.cookies([action])
        tokens = endpoints.extract_publish_page_tokens(html, cookies)
        fields = endpoints.live_text_controls(form, tokens)
        phase = (
            SubmitPhase.GOODS_ADD if item_id is None else SubmitPhase.GOODS_EDIT
        )
        mapped = self._mapper(
            PublishFormContext(
                phase,
                action,
                state,
                payload,
                fields,
                tokens,
                item_id,
                target.plan,
            )
        )
        if not isinstance(mapped, PublishForm):
            mapped = PublishForm(mapped)
        if not mapped.fields:
            return _Response(
                error='Verified form mapper returned no product fields'
            ), payload
        body = endpoints.build_submit_form_body(
            mapped.fields, page_fields=fields
        )
        response = await page.evaluate(
            _POST_FORM,
            {
                'url': action,
                'documentUrl': document_url,
                'body': body,
                'timeoutMs': int(self._timeout * 1_000),
                'headers': endpoints.submit_request_headers(
                    target.headers, mapped.headers
                ),
            },
        )
        if not isinstance(response, Mapping):
            return _Response(
                error='No readable submit response; outcome unknown'
            ), payload
        status, raw_body = (
            int(response.get('status') or 0),
            str(response.get('body') or ''),
        )
        data = endpoints.parse_submit_response(raw_body)
        gate = _gate(raw_body, status)
        if not gate and status == 0:
            gate = await self._current_page_gate(page)
        if registry is not None:
            kind = (
                ProbeKind.ITEM_CREATE
                if item_id is None
                else ProbeKind.ITEM_EDIT
            )
            pairs = (
                mapped.fields.items()
                if isinstance(mapped.fields, Mapping)
                else mapped.fields
            )
            registry.record(
                kind,
                url=action,
                request=dict((*fields, *pairs)),
                response=data if data is not None else raw_body,
            )
        error = (
            ''
            if status or gate
            else 'Submit fetch returned no response; outcome unknown'
        )
        if gate:
            error = f'Submit requires seller action: {gate.value}'
        punish_url = (
            find_punish_url(raw_body, origin=action)
            if gate == GateCode.SLIDER_REQUIRED
            else None
        )
        return _Response(
            status,
            endpoints.diagnostic_body(raw_body, tokens),
            data,
            gate,
            error,
            punish_url=punish_url,
        ), payload

    @staticmethod
    def _page_gate(page: Any, html: str, status: int = 0) -> GateCode | None:
        gate = _gate(html, status) or _gate(getattr(page, 'url', ''))
        if gate:
            return gate
        for frame in getattr(page, 'frames', ()):
            if gate := _gate(frame.url):
                return gate
        return None

    async def _current_page_gate(self, page: Any) -> GateCode | None:
        try:
            async with asyncio.timeout(min(self._timeout, 2)):
                return self._page_gate(page, await page.content())
        except Exception:
            return None

    async def _rehost_urls(
        self,
        page,
        urls,
        registry=None,
        *,
        auto_solve_slider: bool | None = None,
    ):
        replacements = {}
        for url in dict.fromkeys(
            url for url in urls if endpoints.is_image_url(url)
        ):
            if hosted := await self._rehost(
                page, url, registry, auto_solve_slider=auto_solve_slider
            ):
                replacements[url] = hosted
        return replacements

    async def _rehost(
        self,
        page,
        url,
        registry=None,
        *,
        auto_solve_slider: bool | None = None,
    ) -> str | None:
        effective_auto_solve = _resolve_auto_solve(auto_solve_slider)
        image = await self._load_image(url) if self._load_image else None
        if image is None:
            return None
        if not image.data or not (image.content_type or '').startswith(
            'image/'
        ):
            raise ValueError('Image loader must return named image bytes')
        endpoint = STREAM_UPLOAD_PREPARE_URL
        inner = PageUploadTransport(
            page,
            image.data,
            image.filename,
            image.content_type,
            endpoint,
            timeout_s=self._timeout,
        )
        last_raw: dict[str, Any] = {}

        class _CapturingTransport:
            async def post(self) -> Mapping[str, Any]:
                res = await inner.post()
                last_raw.clear()
                last_raw.update(res)
                return res

        def parse(raw):
            status, body = (
                int(raw.get('status') or 0),
                str(raw.get('body') or ''),
            )
            if registry is not None:
                registry.record(
                    ProbeKind.PICTURE_UPLOAD,
                    url=endpoint,
                    request={'name': image.filename, 'file': None},
                    response=endpoints.parse_submit_response(body),
                )
            if gate := _gate(body, status):
                if gate == GateCode.RATE_LIMITED:
                    error = QianniuHttpError(
                        'Image upload is rate limited', 'rate_limited'
                    )
                elif gate == GateCode.HEADER_UNAVAILABLE:
                    error = QianniuHttpError(
                        'Image upload session expired',
                        MtopErrorKind.SESSION_EXPIRED,
                    )
                else:
                    error = QianniuHttpError(
                        'Image upload is gated', MtopErrorKind.HUMAN_REQUIRED
                    )
                error.publish_gate = gate
                error.publish_body = endpoints.diagnostic_body(body, {})
                error.publish_punish_url = (
                    find_punish_url(body, origin=endpoint)
                    if gate == GateCode.SLIDER_REQUIRED
                    else None
                )
                raise error
            return parse_upload_response(body, status=status)

        async def _solve_challenge():
            if not effective_auto_solve:
                return {'cleared': False}
            raw_status = int(last_raw.get('status') or 0)
            raw_body = str(last_raw.get('body') or '')
            if _gate(raw_body, raw_status) != GateCode.SLIDER_REQUIRED:
                return {'cleared': False}
            cleared = await self._try_solve_slider(
                page, raw_body, origin=endpoint
            )
            return {'cleared': cleared}

        result = await UploadService(
            transport=_CapturingTransport(),
            parse=parse,
            gate=self._gate if self._gate is not None else upload_gate,
            challenger=_solve_challenge if effective_auto_solve else None,
        ).upload()
        return result.url

    async def _ledger_submit(self, draft, headers, *, item_id=None, plan=None):
        state = (
            self._state_from_draft(draft) if self._state_from_draft else draft
        )
        if self._page is None or not isinstance(state, GoodsState):
            raise TypeError(
                'Bind a page and supply GoodsState or a draft_to_state mapping'
            )
        target = _SubmitTarget(
            self._target,
            self._mode,
            item_id=item_id,
            headers=headers.values,
            plan=plan,
        )
        config = FixConfig()
        context = replace(self._fix_context, target_platform=target.platform)
        fixed = apply_fix_chain(state, config, context=context)
        response, _ = await self._submit(self._page, fixed, config, target)
        return state, response

    @staticmethod
    def _ledger_gate(response, phase, draft):
        if response.gate is not None:
            return RecoverableGate(
                response.gate, response.error, response.body, phase, draft
            )
        return None

    async def goods_add(
        self, draft: Any, headers: SubmitHeaders
    ) -> str | RecoverableGate:
        state, response = await self._ledger_submit(draft, headers)
        if gate := self._ledger_gate(response, SubmitPhase.GOODS_ADD, draft):
            return gate
        if item_id := _created_id(response, str(state.sourceId)):
            return item_id
        raise RuntimeError(
            response.error or 'GoodsAdd did not confirm a new item ID'
        )

    async def upload_descriptions(
        self, item_new_id: str, desc_request: DescBackfillRequest
    ) -> DescBackfillRequest | RecoverableGate:
        request = desc_request.model_copy(
            update={'item_new_id': item_new_id}, deep=True
        )
        if self._load_image is None:
            return request
        if self._page is None:
            raise ValueError(
                'Bind the seller page before uploading descriptions'
            )
        plan = plan_desc_backfill(request)
        if plan.errors:
            return request
        missing = (
            *plan.unresolved_pc_image_urls,
            *plan.unresolved_mobile_image_urls,
        )
        desc_timeout = max(self._timeout, self._timeout * max(1, len(missing)))
        try:
            async with self._lock, asyncio.timeout(desc_timeout):
                uploaded = await self._rehost_urls(self._page, missing)
        except Exception as exc:
            gate = await self._upload_gate(self._page, exc)
            return RecoverableGate(
                gate or GateCode.HEADER_UNAVAILABLE,
                'Description image transfer unavailable',
                phase=SubmitPhase.DESC_BACKFILL,
            )
        for urls, unresolved in (
            (request.pc_image_urls, plan.unresolved_pc_image_urls),
            (request.mobile_image_urls, plan.unresolved_mobile_image_urls),
        ):
            urls.update({
                url: uploaded[url] for url in unresolved if url in uploaded
            })
        return request

    async def goods_edit(
        self, draft: Any, item_new_id: str, headers: SubmitHeaders, plan: Any
    ) -> None | RecoverableGate:
        _, response = await self._ledger_submit(
            draft, headers, item_id=item_new_id, plan=plan
        )
        if gate := self._ledger_gate(response, SubmitPhase.GOODS_EDIT, draft):
            return gate
        confirmed = _response_success(response) and any(
            obj.get('success') is True or 'ret' in obj
            for obj in endpoints.submit_response_objects(response.data)
        )
        if not confirmed:
            raise RuntimeError(response.error or 'GoodsEdit was not confirmed')
        return None
