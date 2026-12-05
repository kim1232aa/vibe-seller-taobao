"""Canvas orchestration, history lookup, and optional Ask service."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from app import vision
from app.free_studio import FreeStudioError
from app.free_studio.assistant import run_authorized_assistant_chat
from app.free_studio.canvas_prompt import resolve_canvas_node_inputs
from app.free_studio.canvas_store import FreeStudioCanvasStore
from app.free_studio.capabilities import (
    get_free_studio_capabilities,
    resolve_chat_gateway,
)
from app.free_studio.edit_service import FreeStudioEditService
from app.free_studio.gateway import (
    check_generation_credentials,
    gateway_readiness,
    resolve_effective_aspect_ratio,
)
from app.free_studio.reference_control import inject_reference_instruction
from app.free_studio.schemas import (
    AssistantAskRequest,
    AssistantAskResponse,
    AssistantDraftOut,
    CanvasEdgeModel,
    CanvasNodeGenerateRequest,
    CanvasNodeGenerateResponse,
    CanvasNodeModel,
    CanvasNodePreviewOut,
    CanvasProjectCreate,
    CanvasProjectOut,
    CanvasProjectSave,
    CanvasSummaryOut,
    CanvasViewportModel,
    CreateTurnRequest,
    HistoryImageItemOut,
    ReferenceAssetOut,
    ReferenceImageIn,
    ReferenceStrengthsModel,
)
from app.free_studio.serializers import serialize_reference, serialize_turn
from app.free_studio.sizes import validate_model_size_selection
from app.vision_magpie import MAX_CARD_REFERENCES

if TYPE_CHECKING:
    from app.free_studio.service import FreeStudioService


def _ref_url(ref_id: str | None) -> str | None:
    if not ref_id:
        return None
    return f'/api/free-studio/references/{quote(ref_id, safe="")}/file'


def _serialize_canvas(
    canvas: dict[str, Any], *, session: Any = None
) -> CanvasProjectOut:
    turn_map = {t.id: t for t in session.turns} if session is not None else {}
    nodes_out: list[CanvasNodeModel] = []
    for raw in canvas.get('nodes') or []:
        node = dict(raw)
        ref_id = node.get('ref_id')
        src_ref_id = node.get('source_ref_id')
        img_url = _ref_url(ref_id)
        if not img_url and node.get('turn_id') and node['turn_id'] in turn_map:
            turn = turn_map[node['turn_id']]
            picked = next(
                (
                    im
                    for im in turn.images
                    if im.id == node.get('image_id') and im.image_url
                ),
                None,
            )
            if picked is None:
                picked = next(
                    (
                        im
                        for im in turn.images
                        if im.status == 'success' and im.image_url
                    ),
                    None,
                )
            if picked is not None:
                img_url = picked.image_url
        node['image_url'] = img_url
        node['source_image_url'] = _ref_url(src_ref_id)
        nodes_out.append(CanvasNodeModel(**node))

    return CanvasProjectOut(
        id=str(canvas['id']),
        title=str(canvas.get('title') or ''),
        session_id=canvas.get('session_id'),
        viewport=CanvasViewportModel(**(canvas.get('viewport') or {})),
        nodes=nodes_out,
        edges=[CanvasEdgeModel(**e) for e in (canvas.get('edges') or [])],
        session=session,
        created_at=str(canvas.get('created_at') or ''),
        updated_at=str(canvas.get('updated_at') or ''),
    )


def _serialize_canvas_summary(canvas: dict[str, Any]) -> CanvasSummaryOut:
    return CanvasSummaryOut(
        id=str(canvas['id']),
        title=str(canvas.get('title') or ''),
        session_id=canvas.get('session_id'),
        node_count=len(canvas.get('nodes') or []),
        edge_count=len(canvas.get('edges') or []),
        created_at=str(canvas.get('created_at') or ''),
        updated_at=str(canvas.get('updated_at') or ''),
    )


class FreeStudioCanvasService(FreeStudioEditService):
    """Coordinates canvas graphs, local Pillow edits, PSD, and Ask."""

    def __init__(self, core: FreeStudioService) -> None:
        super().__init__(core.storage)
        self.core = core
        self.store = FreeStudioCanvasStore(core.storage)

    async def get_capabilities(self) -> dict[str, Any]:
        return await asyncio.to_thread(get_free_studio_capabilities)

    async def list_references(self) -> list[ReferenceAssetOut]:
        rows = await asyncio.to_thread(self.storage.list_references_sync)
        return [serialize_reference(r) for r in rows]

    async def list_history_images(
        self, *, session_id: str | None = None, limit: int = 80
    ) -> list[HistoryImageItemOut]:
        def _collect() -> list[HistoryImageItemOut]:
            if session_id:
                sessions = [
                    self.storage.get_session_sync(
                        session_id, self.core._active_turn_keys()
                    )
                ]
            else:
                sessions = self.storage.list_sessions_sync(
                    self.core._active_turn_keys()
                )
            rows: list[HistoryImageItemOut] = []
            for sess in sessions:
                sid = str(sess.get('id') or '')
                stitle = str(sess.get('title') or '')
                for raw_turn in reversed(sess.get('turns') or []):
                    if raw_turn.get('results_deleted'):
                        continue
                    turn = serialize_turn(sid, raw_turn)
                    for img in turn.images:
                        if img.status != 'success' or not img.image_url:
                            continue
                        rows.append(
                            HistoryImageItemOut(
                                session_id=sid,
                                session_title=stitle,
                                turn_id=turn.id,
                                image_id=img.id,
                                prompt=turn.prompt,
                                model=turn.model,
                                mode=turn.mode,
                                output_size=turn.output_size,
                                aspect_ratio=(
                                    turn.resolved_aspect_ratio
                                    or turn.aspect_ratio
                                    or ''
                                ),
                                width=img.width,
                                height=img.height,
                                size_bytes=img.size_bytes,
                                references=[
                                    serialize_reference(r.model_dump())
                                    for r in turn.references
                                ],
                                reference_strengths=turn.reference_strengths,
                                image_url=img.image_url,
                                download_url=img.download_url or img.image_url,
                                created_at=turn.created_at,
                            )
                        )
                        if len(rows) >= limit:
                            return rows
            return rows

        return await asyncio.to_thread(_collect)

    async def list_canvases(self) -> list[CanvasSummaryOut]:
        rows = await asyncio.to_thread(self.store.list_canvases_sync)
        return [_serialize_canvas_summary(r) for r in rows]

    async def create_canvas(self, req: CanvasProjectCreate) -> CanvasProjectOut:
        row = await asyncio.to_thread(
            self.store.create_canvas_sync,
            title=req.title,
            session_id=req.session_id,
            nodes=[n.model_dump() for n in req.nodes],
            edges=[e.model_dump() for e in req.edges],
            viewport=req.viewport.model_dump(),
        )
        sess = await self._load_linked_session(row.get('session_id'))
        return _serialize_canvas(row, session=sess)

    async def get_canvas(self, canvas_id: str) -> CanvasProjectOut:
        row = await asyncio.to_thread(self.store.get_canvas_sync, canvas_id)
        sess = await self._load_linked_session(row.get('session_id'))
        return _serialize_canvas(row, session=sess)

    async def save_canvas(
        self, canvas_id: str, req: CanvasProjectSave
    ) -> CanvasProjectOut:
        row = await asyncio.to_thread(
            self.store.save_canvas_sync,
            canvas_id,
            title=req.title,
            session_id=req.session_id,
            nodes=[n.model_dump() for n in req.nodes],
            edges=[e.model_dump() for e in req.edges],
            viewport=req.viewport.model_dump() if req.viewport else None,
        )
        sess = await self._load_linked_session(row.get('session_id'))
        return _serialize_canvas(row, session=sess)

    async def delete_canvas(self, canvas_id: str) -> None:
        await asyncio.to_thread(self.store.delete_canvas_sync, canvas_id)

    async def export_canvas_zip(self, canvas_id: str) -> tuple[str, bytes]:
        return await asyncio.to_thread(
            self.store.export_canvas_zip_sync, canvas_id
        )

    async def import_canvas_zip(self, raw_bytes: bytes) -> CanvasProjectOut:
        row = await asyncio.to_thread(
            self.store.import_canvas_zip_sync, raw_bytes
        )
        sess = await self._load_linked_session(row.get('session_id'))
        return _serialize_canvas(row, session=sess)

    async def _load_linked_session(self, session_id: str | None) -> Any:
        if not session_id:
            return None
        try:
            return await self.core.get_session(session_id)
        except FreeStudioError:
            return None

    def _resolve_node_ref_sync(
        self,
        *,
        session_id: str | None,
        node: dict[str, Any],
        allow_turn_output: bool,
        clone_cache: dict[tuple[str, str], str],
    ) -> str | None:
        ref_id = str(node.get('ref_id') or '').strip()
        if ref_id:
            return ref_id
        if not allow_turn_output or not session_id:
            return None
        turn_id = str(node.get('turn_id') or '').strip()
        if not turn_id:
            return None
        image_id = str(node.get('image_id') or '').strip()
        if not image_id:
            try:
                sess = self.storage.get_session_sync(
                    session_id, self.core._active_turn_keys()
                )
                turn = next(
                    (
                        t
                        for t in sess.get('turns') or []
                        if t.get('id') == turn_id
                    ),
                    None,
                )
                if turn and not turn.get('results_deleted'):
                    ok_img = next(
                        (
                            im
                            for im in turn.get('images') or []
                            if im.get('status') == 'success'
                            and im.get('filename')
                        ),
                        None,
                    )
                    if ok_img:
                        image_id = str(ok_img['id'])
            except FreeStudioError:
                return None
        if not image_id:
            return None
        cache_key = (turn_id, image_id)
        if cache_key in clone_cache:
            return clone_cache[cache_key]
        try:
            rec = self.storage.copy_output_as_reference_sync(
                session_id=session_id,
                turn_id=turn_id,
                image_id=image_id,
                usage=str(node.get('usage') or 'general'),
            )
            cloned_id = str(rec['ref_id'])
            clone_cache[cache_key] = cloned_id
            return cloned_id
        except FreeStudioError:
            return None

    async def _prepare_node_execution(
        self,
        canvas_id: str,
        node_id: str,
        req: CanvasNodeGenerateRequest | None = None,
        *,
        materialize_outputs: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if req and req.nodes is not None:
            canvas = await asyncio.to_thread(
                self.store.save_canvas_sync,
                canvas_id,
                nodes=[n.model_dump() for n in req.nodes],
                edges=[e.model_dump() for e in (req.edges or [])],
                viewport=req.viewport.model_dump() if req.viewport else None,
            )
        else:
            canvas = await asyncio.to_thread(
                self.store.get_canvas_sync, canvas_id
            )

        target = next(
            (n for n in canvas.get('nodes') or [] if n.get('id') == node_id),
            None,
        )
        if not isinstance(target, dict):
            raise FreeStudioError(
                'not_found', '目标画布节点不存在', status_code=404
            )
        if target.get('kind') != 'image':
            raise FreeStudioError(
                'invalid_node_kind',
                '仅「图片/生图节点」可触发出图',
                status_code=400,
            )

        session_id = str(canvas.get('session_id') or '').strip() or None
        clone_cache: dict[tuple[str, str], str] = {}

        def _resolve_inputs() -> dict[str, Any]:
            return resolve_canvas_node_inputs(
                canvas=canvas,
                target_node_id=node_id,
                resolve_node_ref_id=lambda n, allow_turn_output=True: (
                    self._resolve_node_ref_sync(
                        session_id=session_id,
                        node=n,
                        allow_turn_output=allow_turn_output
                        and materialize_outputs,
                        clone_cache=clone_cache,
                    )
                ),
            )

        resolved = await asyncio.to_thread(_resolve_inputs)
        if not resolved['composed_prompt']:
            raise FreeStudioError(
                'invalid_prompt',
                '请先在节点内输入提示词或连接上游描述节点',
                status_code=400,
            )
        if len(resolved['references']) > MAX_CARD_REFERENCES:
            raise FreeStudioError(
                'too_many_references',
                f'上游关联参考图超过 {MAX_CARD_REFERENCES} 张上限',
                status_code=400,
            )
        return canvas, resolved

    async def preview_node_generation(
        self,
        canvas_id: str,
        node_id: str,
        req: CanvasNodeGenerateRequest | None = None,
    ) -> CanvasNodePreviewOut:
        canvas, resolved = await self._prepare_node_execution(
            canvas_id, node_id, req, materialize_outputs=False
        )
        target = next(n for n in canvas['nodes'] if n['id'] == node_id)
        ready, reason = gateway_readiness(target.get('model') or None)
        if ready:
            chosen_model, _res, provider = check_generation_credentials(
                target.get('model') or None
            )
        else:
            chosen_model = str(target.get('model') or '')
            provider = ''

        norm_size = str(target.get('output_size') or '2k')
        norm_aspect = str(target.get('aspect_ratio') or '')
        if chosen_model and ready:
            norm_size, norm_aspect, _ = validate_model_size_selection(
                chosen_model, norm_size, norm_aspect
            )

        ref_items = resolved['references']
        ref_assets: list[ReferenceAssetOut] = []
        if ref_items:
            meta_list, ref_paths = await asyncio.to_thread(
                self.storage.resolve_references_for_turn_sync, ref_items
            )
            ref_assets = [serialize_reference(m) for m in meta_list]
            if chosen_model and ready:
                norm_aspect = await resolve_effective_aspect_ratio(
                    model_id=chosen_model,
                    output_size=norm_size,
                    aspect_ratio=norm_aspect,
                    reference_paths=ref_paths,
                )

        eff_prompt = inject_reference_instruction(
            resolved['composed_prompt'],
            ref_items,
            resolved['reference_strengths'],
        )
        return CanvasNodePreviewOut(
            node_id=node_id,
            mode=resolved['mode'],
            prompt=resolved['composed_prompt'],
            effective_prompt=eff_prompt,
            model=chosen_model,
            provider=provider,
            output_size=norm_size,
            aspect_ratio=norm_aspect,
            count=int(target.get('count') or 1),
            references=ref_assets,
            reference_strengths=ReferenceStrengthsModel(
                **resolved['reference_strengths']
            ),
            gateway_ready=ready,
            gateway_reason=reason,
        )

    async def generate_node(
        self,
        canvas_id: str,
        node_id: str,
        req: CanvasNodeGenerateRequest,
    ) -> CanvasNodeGenerateResponse:
        if not req.confirmed:
            raise FreeStudioError(
                'confirmation_required',
                '请先在出图确认窗确认参数后再生成图片',
                status_code=400,
            )
        canvas, resolved = await self._prepare_node_execution(
            canvas_id, node_id, req, materialize_outputs=True
        )
        target = next(n for n in canvas['nodes'] if n['id'] == node_id)
        turn_res = await self.core.create_turn(
            CreateTurnRequest(
                session_id=canvas.get('session_id') or None,
                title=f'画布 · {canvas.get("title") or "自由生图"}',
                prompt=resolved['composed_prompt'],
                model=target.get('model') or None,
                mode=resolved['mode'],
                output_size=target.get('output_size') or '2k',
                aspect_ratio=target.get('aspect_ratio') or '',
                count=int(target.get('count') or 1),
                references=[
                    ReferenceImageIn(**r) for r in resolved['references']
                ],
                reference_strengths=ReferenceStrengthsModel(
                    **resolved['reference_strengths']
                ),
                wait=req.wait,
            )
        )
        first_ok = next(
            (im.id for im in turn_res.turn.images if im.status == 'success'),
            turn_res.turn.images[0].id if turn_res.turn.images else None,
        )
        updated_nodes: list[dict[str, Any]] = []
        for node in canvas['nodes']:
            if node['id'] == node_id:
                updated_nodes.append({
                    **node,
                    'turn_id': turn_res.turn.id,
                    'image_id': first_ok,
                    'model': turn_res.turn.model,
                    'output_size': turn_res.turn.output_size,
                    'aspect_ratio': turn_res.turn.aspect_ratio,
                })
            else:
                updated_nodes.append(node)

        saved_canvas = await asyncio.to_thread(
            self.store.save_canvas_sync,
            canvas_id,
            session_id=turn_res.session.id,
            nodes=updated_nodes,
            edges=canvas.get('edges') or [],
            viewport=canvas.get('viewport'),
        )
        return CanvasNodeGenerateResponse(
            canvas=_serialize_canvas(saved_canvas, session=turn_res.session),
            session=turn_res.session,
            turn=turn_res.turn,
        )

    async def assistant_ask(
        self, req: AssistantAskRequest
    ) -> AssistantAskResponse:
        ready, model_id, reason = resolve_chat_gateway()
        if not ready:
            raise FreeStudioError(
                'assistant_unavailable', reason, status_code=400
            )
        if vision.is_fake():
            base_prompt = req.message.strip()
            if req.mode == 'image':
                draft_prompt = (
                    f'{base_prompt}，商业级高质感摄影构图，柔和自然主光，'
                    '保持参考主体细节与材质不变（VISION_FAKE 离线草案）。'
                )
                return AssistantAskResponse(
                    mode='image',
                    reply=(
                        '[VISION_FAKE 离线示例] 已整理好节点生图草案，'
                        '请点击「应用到节点」后再通过确认出图弹窗提交生成。'
                    ),
                    model=model_id,
                    fake=True,
                    draft=AssistantDraftOut(
                        prompt=draft_prompt,
                        aspect_ratio='3:4',
                        output_size='2k',
                    ),
                )
            return AssistantAskResponse(
                mode='ask',
                reply=(
                    '[VISION_FAKE 离线示例] 建议在画布中补充「道具」与「场景」节点'
                    '并通过连线关联，在提示词中用 @节点名 明确光线方向与构图比例。'
                ),
                model=model_id,
                fake=True,
                draft=None,
            )

        reply_text, draft_payload = await run_authorized_assistant_chat(
            model_id=model_id,
            mode=req.mode,
            message=req.message,
            node_context=req.node_context,
        )
        return AssistantAskResponse(
            mode=req.mode,
            reply=reply_text,
            model=model_id,
            fake=False,
            draft=(
                AssistantDraftOut(**draft_payload) if draft_payload else None
            ),
        )
