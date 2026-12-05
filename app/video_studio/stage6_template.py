"""Stage 6 editor / external-I2V production template & reference-pack builder."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any

import httpx

from app.main_3_4.llm_repair import FieldSpec, SchemaSpec, run_with_repair
from app.video_studio import (
    VideoStudioError,
    reverse_store,
    script_export,
    script_gateway,
    script_review,
    stage6_pack,
    storage,
)
from app.video_studio.schemas import StoryboardShot, VideoProjectOut
from app.video_studio.workflow_schemas import (
    DEFAULT_STAGE6_CONSTRAINTS,
    GenerateStage6TemplateRequest,
    SaveStage6TemplateRequest,
    Stage6ReferenceOrderItem,
    Stage6ShotPromptItem,
    Stage6TemplateState,
)

_STAGE5_I2V_PROMPT_PATH = (
    Path(__file__).resolve().parents[1] / 'prompts' / 'ecommerce_stage5_i2v.md'
)

STAGE6_CHECKLIST_COLUMNS: tuple[str, ...] = (
    '镜头编号',
    '开始时间',
    '结束时间',
    '时长(秒)',
    '镜头功能',
    '景别与角度',
    '运镜方式',
    '画面主体与角色',
    '起始姿态',
    '核心动作过程',
    '结束状态',
    '产品状态与展示重点',
    '场景与光线',
    '参考图绑定顺序',
    '口播台词(中文)',
    '口播类型/画内画外',
    '口型同步要求',
    '屏幕花字/SRT字幕',
    '转场与下镜衔接',
    '禁止项与品控校对',
)


def _normalize_constraints(raw: Sequence[str] | None) -> list[str]:
    if raw is None:
        return list(DEFAULT_STAGE6_CONSTRAINTS)
    cleaned = [str(item).strip() for item in raw if str(item).strip()]
    return cleaned or list(DEFAULT_STAGE6_CONSTRAINTS)


def _collect_reference_order_sync(
    project: VideoProjectOut,
) -> tuple[list[Stage6ReferenceOrderItem], dict[str, int]]:
    items: list[Stage6ReferenceOrderItem] = []
    asset_order_map: dict[str, int] = {}
    pdir = storage.project_dir(project.id)
    order = 0

    for char in project.characters.characters:
        if not char.enabled or not char.sheet_rel_path:
            continue
        cpath = pdir / char.sheet_rel_path
        order += 1
        ext = Path(char.sheet_rel_path).suffix or '.png'
        origin_tag = (
            'AI合成角色板'
            if char.source_origin == 'synthetic_ai'
            else '自有授权参考'
        )
        items.append(
            Stage6ReferenceOrderItem(
                order=order,
                group='character',
                group_label='角色资料板',
                label=f'{char.name} ({origin_tag})',
                rel_path=char.sheet_rel_path,
                archive_path=f'03_character_sheets/{order:02d}_{char.char_id}{ext}',
                exists=cpath.is_file(),
            )
        )

    if project.grid.image_rel_path:
        grid_file = pdir / project.grid.image_rel_path
        if grid_file.is_file():
            order += 1
            items.append(
                Stage6ReferenceOrderItem(
                    order=order,
                    group='grid',
                    group_label='九宫格综合参考帧',
                    label='3×3 全局一致性参考帧 (grid-frame.png)',
                    rel_path=project.grid.image_rel_path,
                    archive_path=f'01_grid_reference/{order:02d}_grid-frame.png',
                    exists=True,
                )
            )

    for idx, asset in enumerate(project.assets, start=1):
        fpath = pdir / asset.rel_path
        order += 1
        asset_order_map[asset.asset_id] = order
        ext = Path(asset.rel_path).suffix or '.png'
        items.append(
            Stage6ReferenceOrderItem(
                order=order,
                group='product',
                group_label='授权商品参考图',
                label=f'商品图 #{idx} · {asset.source_name or asset.filename}',
                rel_path=asset.rel_path,
                archive_path=f'02_product_assets/{order:02d}_{asset.asset_id}{ext}',
                exists=fpath.is_file(),
            )
        )

    try:
        rev = reverse_store.get_state_sync(project.id)
    except VideoStudioError:
        rev = None
    if rev and rev.stage1 and rev.stage1.frames:
        for frame in rev.stage1.frames[:9]:
            fpath = pdir / frame.rel_path
            if not fpath.is_file():
                continue
            order += 1
            items.append(
                Stage6ReferenceOrderItem(
                    order=order,
                    group='reverse_frame',
                    group_label='原片构图参考帧（仅作景别节奏参照，禁止复刻人脸/竞品）',
                    label=f'{frame.shot_id} @ {frame.timestamp_sec}s',
                    rel_path=frame.rel_path,
                    archive_path=(
                        f'04_reverse_frames/{order:02d}_{frame.shot_id}.jpg'
                    ),
                    exists=True,
                )
            )
    return items, asset_order_map


def _effective_shots(project: VideoProjectOut) -> list[StoryboardShot]:
    if project.script.shots:
        return list(project.script.shots)
    if (
        project.script.voiceover_script.strip()
        or project.script.summary.strip()
    ):
        return [
            StoryboardShot(
                shot_id='S1',
                shot_index=1,
                start_sec=0.0,
                end_sec=5.0,
                duration_sec=5.0,
                camera_move='中近景固定机位',
                visual_prompt=(
                    project.script.summary.strip()
                    or f'{project.product_name or project.title} 主图核心展示'
                ),
                spoken_line=project.script.voiceover_script.strip(),
                subtitle_text=project.script.summary.strip()[:40],
                image_asset_id=(
                    project.assets[0].asset_id if project.assets else None
                ),
            )
        ]
    raise VideoStudioError(
        'SCRIPT_REQUIRED',
        '请先生成或填写分镜脚本与文案，再导出 Stage 6 出片模板',
        status_code=400,
    )


def _render_ten_section_prompt(
    project: VideoProjectOut,
    *,
    target_model: str,
    constraints: Sequence[str],
    shots: Sequence[StoryboardShot],
    ref_items: Sequence[Stage6ReferenceOrderItem],
) -> str:
    prod_name = project.product_name or project.title
    sp_text = (
        '、'.join(project.selling_points)
        if project.selling_points
        else '核心卖点'
    )
    total_dur = round(sum(float(s.duration_sec or 3.0) for s in shots), 2)
    active_chars = [c for c in project.characters.characters if c.enabled]
    char_desc = (
        '; '.join(
            f'{c.name} ({c.gender}/{c.ethnicity}, {c.age_range}, origin={c.source_origin})'
            for c in active_chars
        )
        or 'Hands-only / pure commercial product tabletop shots (no real human likeness)'
    )
    ref_lines = (
        '\n'.join(
            f'  - Ref #{r.order:02d} [{r.group_label}]: {r.label} -> {r.archive_path}'
            for r in ref_items
        )
        or '  - (Attach authorized product assets)'
    )
    shot_lines = '\n'.join(
        f'  - {s.shot_id or f"S{s.shot_index}"} ({s.start_sec:.2f}s–{s.end_sec:.2f}s, {s.duration_sec:.2f}s) '
        f'| Camera: {s.camera_move} | Action: {s.visual_prompt}'
        for s in shots
    )
    constraint_lines = '\n'.join(f'  - {c}' for c in constraints)
    vo_mode = (
        f'Spoken Chinese voiceover ({len(shots)} shots, voice={project.tts.voice})'
        if project.has_spoken_line
        else 'Silent pure-action / ambient SFX only (no talking mouth movement)'
    )
    sections = [
        f'[1. Project & Format Lock]\nTarget Handoff Template: {target_model} | Aspect Ratio: {project.aspect_ratio} | Target Resolution: {project.resolution} | Total Duration: {total_dur}s\nNote: Local studio renders a slideshow MP4 via FFmpeg; this 10-section specification is for human video editors or external I2V generation.',
        f'[2. Reference Asset Ordering & Binding]\n{ref_lines}',
        f'[3. Core Creative & Marketing Structure]\nProduct: {prod_name}\nSelling Points: {sp_text}\nStrategy: {project.script.strategy.hook + " -> " + project.script.strategy.solution if project.script.strategy else "Taobao main-image conversion flow"}\nSummary: {project.script.summary or prod_name}',
        f'[4. Character & Casting Consistency Lock]\nAuthorized / Synthetic Roles: {char_desc}\nDo NOT copy unauthorized real-person faces; match supplied character asset sheet(s) strictly.',
        f'[5. Product Appearance & State Continuity]\nTarget product "{prod_name}" must keep exact geometry, color, material texture, and packaging details from Ref product image(s) across all {len(shots)} shots.',
        f'[6. Environment, Lighting & Camera Authenticity]\nVisual Style: {project.style}\nPrefer authentic natural smartphone/commercial product lighting, natural physical textures, zero plastic skin or heavy CGI sheen.',
        f'[7. Shot-by-Shot Action & Camera Blocking]\n{shot_lines}',
        f'[8. Audio, Voiceover & Lip-Sync Direction]\nMode: {vo_mode}\nVoiceover Script: {project.script.voiceover_script or "(No voiceover)"}',
        '[9. Subtitle & Overlay Separation Spec]\nKeep all rendered video frames 100% clean of burned-in subtitles, stickers, or watermarks. Deliver SRT/on-screen text on an independent edit track.',
        f'[10. Production Constraints & Redlines]\n{constraint_lines}',
    ]
    return '\n\n'.join(sections)


def _render_checklist_markdown(rows: Sequence[dict[str, str]]) -> str:
    header = (
        '| '
        + ' | '.join(
            script_export.markdown_cell(col) for col in STAGE6_CHECKLIST_COLUMNS
        )
        + ' |'
    )
    sep = '| ' + ' | '.join('---' for _ in STAGE6_CHECKLIST_COLUMNS) + ' |'
    lines = [header, sep]
    for row in rows:
        lines.append(
            '| '
            + ' | '.join(
                script_export.markdown_cell(row.get(col, '无'))
                for col in STAGE6_CHECKLIST_COLUMNS
            )
            + ' |'
        )
    return '\n'.join(lines) + '\n'


def _build_deterministic_stage6_data(
    project: VideoProjectOut,
    *,
    target_model: str,
    constraints: list[str],
    ref_items: list[Stage6ReferenceOrderItem],
    asset_order_map: dict[str, int],
) -> Stage6TemplateState:
    shots = _effective_shots(project)
    prod_name = project.product_name or project.title
    grid_ref = next((r for r in ref_items if r.group == 'grid'), None)
    char_refs = [r for r in ref_items if r.group == 'character']
    active_chars = [c for c in project.characters.characters if c.enabled]
    char_names = '、'.join(c.name for c in active_chars) or (
        '出镜手部/局部演示' if project.has_spoken_line else '无人物纯商品静物'
    )
    has_spoken = (
        project.has_spoken_line and project.prompt_mode != 'stage4_unified'
    )
    constraint_summary = '；'.join(constraints[:3])

    shot_prompts: list[Stage6ShotPromptItem] = []
    checklist_rows: list[dict[str, str]] = []
    cursor = 0.0
    total = len(shots)

    for idx, shot in enumerate(shots, start=1):
        sid = shot.shot_id.strip() or f'S{idx}'
        dur = max(0.5, float(shot.duration_sec or 3.0))
        start_s = float(shot.start_sec)
        end_s = float(shot.end_sec)
        if end_s <= start_s or (idx > 1 and start_s < cursor - 1e-6):
            start_s = cursor
            end_s = start_s + dur
        cursor = end_s

        bound_orders: list[str] = []
        if grid_ref:
            bound_orders.append(f'#{grid_ref.order:02d}(九宫格)')
        if shot.image_asset_id and shot.image_asset_id in asset_order_map:
            bound_orders.append(
                f'#{asset_order_map[shot.image_asset_id]:02d}(商品图)'
            )
        elif any(r.group == 'product' for r in ref_items):
            first_prod = next(r for r in ref_items if r.group == 'product')
            bound_orders.append(f'#{first_prod.order:02d}(商品图)')
        for cr in char_refs:
            bound_orders.append(f'#{cr.order:02d}(角色板)')
        ref_order_str = ' + '.join(bound_orders) or '授权商品主图'

        spoken = shot.spoken_line.strip() if has_spoken else ''
        lip_sync = (
            '口型同步配音'
            if spoken and active_chars
            else ('画外配音解说' if spoken else '无口播（禁止张嘴说话）')
        )
        en_prompt = (
            f'[{target_model}] {project.aspect_ratio} {shot.camera_move or "medium shot"}, '
            f'({start_s:.1f}s-{end_s:.1f}s, {dur:.1f}s): '
            f'{shot.visual_prompt.strip() or f"Natural product demonstration of {prod_name}"}. '
            f'Strictly match target product reference ({ref_order_str}) and keep lighting in {project.style}. '
            f'No burned-in subtitles, text, or watermarks.'
        )
        shot_prompts.append(
            Stage6ShotPromptItem(
                shot_id=sid,
                shot_index=idx,
                start_sec=round(start_s, 3),
                end_sec=round(end_s, 3),
                duration_sec=round(dur, 3),
                prompt_en=en_prompt,
                ref_order=ref_order_str,
                lip_sync=lip_sync,
            )
        )

        func = (
            '开场钩子'
            if idx == 1
            else ('收尾转化' if idx == total else '卖点演示')
        )
        next_sid = (
            shots[idx].shot_id.strip() or f'S{idx + 1}'
            if idx < total
            else '全片结束'
        )
        checklist_rows.append({
            '镜头编号': sid,
            '开始时间': script_export.format_mm_ss_ms(start_s),
            '结束时间': script_export.format_mm_ss_ms(end_s),
            '时长(秒)': f'{dur:.2f}',
            '镜头功能': shot.subtitle_text.strip() or func,
            '景别与角度': shot.camera_move.strip() or '中近景平视',
            '运镜方式': shot.camera_move.strip() or '固定机位',
            '画面主体与角色': f'{prod_name} / {char_names}',
            '起始姿态': f'承接前一状态，主体自然入画 ({sid} 起镜)',
            '核心动作过程': shot.visual_prompt.strip()
            or f'展示 {prod_name} 核心卖点',
            '结束状态': '产品结构清晰定格，画面干净收尾',
            '产品状态与展示重点': (
                f'绑定素材 {shot.image_asset_id}'
                if shot.image_asset_id
                else '展示目标商品核心外观与细节'
            ),
            '场景与光线': f'{project.style}，自然商业光线无硬阴影',
            '参考图绑定顺序': ref_order_str,
            '口播台词(中文)': spoken or '无',
            '口播类型/画内画外': '画外/配音口播'
            if spoken
            else '无台词仅环境声',
            '口型同步要求': lip_sync,
            '屏幕花字/SRT字幕': shot.subtitle_text.strip() or '独立 SRT 轨道',
            '转场与下镜衔接': f'硬切衔接 {next_sid}'
            if idx < total
            else '自然淡出收尾',
            '禁止项与品控校对': constraint_summary,
        })

    ten_section = _render_ten_section_prompt(
        project,
        target_model=target_model,
        constraints=constraints,
        shots=shots,
        ref_items=ref_items,
    )
    checklist_md = _render_checklist_markdown(checklist_rows)
    now = storage.now_iso()
    return Stage6TemplateState(
        target_model=target_model,
        constraints=constraints,
        ten_section_prompt=ten_section,
        shot_prompts=shot_prompts,
        checklist_columns=list(STAGE6_CHECKLIST_COLUMNS),
        checklist_rows=checklist_rows,
        checklist_markdown=checklist_md,
        reference_order=ref_items,
        generated_at=now,
        updated_at=now,
    )


def build_and_save_stage6_template_sync(
    project: VideoProjectOut,
    *,
    target_model: str = 'seedance-2.5',
    constraints: Sequence[str] | None = None,
) -> VideoProjectOut:
    """Build deterministic Stage 6 template + ZIP package and persist on project."""
    eff_constraints = _normalize_constraints(
        constraints
        if constraints is not None
        else (project.stage6_template.constraints or None)
    )
    ref_items, asset_order_map = _collect_reference_order_sync(project)
    base_state = _build_deterministic_stage6_data(
        project,
        target_model=target_model or 'seedance-2.5',
        constraints=eff_constraints,
        ref_items=ref_items,
        asset_order_map=asset_order_map,
    )
    written = stage6_pack.write_stage6_artifacts_sync(project, base_state)

    def _save(curr: VideoProjectOut) -> VideoProjectOut:
        completed = list(
            dict.fromkeys([*curr.completed_steps, 'stage6_template'])
        )
        return curr.model_copy(
            update={
                'stage6_template': written,
                'completed_steps': completed,
                'last_error': None,
            }
        )

    return storage.update_project_sync(project.id, _save)


def _stage6_ai_schema(shot_ids: Sequence[str]) -> SchemaSpec:
    shot_item = SchemaSpec(
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec('shot_id', 'str', required=True, enum=tuple(shot_ids)),
            FieldSpec('prompt_en', 'str', required=True, non_empty=True),
            FieldSpec('start_pose', 'str', required=True, non_empty=True),
            FieldSpec('action_process', 'str', required=True, non_empty=True),
            FieldSpec('end_pose', 'str', required=True, non_empty=True),
        ),
    )
    return SchemaSpec(
        description='Stage 6 每镜英文视频提示词增强合同',
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec(
                'shots',
                'list',
                required=True,
                min_length=1,
                item_schema=shot_item,
            ),
        ),
    )


async def generate_stage6_template(
    project_id: str,
    req: GenerateStage6TemplateRequest,
    *,
    client: httpx.AsyncClient | None = None,
) -> VideoProjectOut:
    """Generate Stage 6 editor template & ZIP (deterministic or optional AI)."""
    project = await asyncio.to_thread(storage.get_project_sync, project_id)
    if not req.use_ai:
        return await asyncio.to_thread(
            build_and_save_stage6_template_sync,
            project,
            target_model=req.target_model,
            constraints=req.constraints,
        )

    chosen, base_url, keys, gw_model = await asyncio.to_thread(
        script_gateway.resolve_script_gateway_bundle, req.model
    )
    eff_constraints = _normalize_constraints(
        req.constraints
        if req.constraints is not None
        else project.stage6_template.constraints
    )
    ref_items, asset_order_map = await asyncio.to_thread(
        _collect_reference_order_sync, project
    )
    base_state = await asyncio.to_thread(
        _build_deterministic_stage6_data,
        project,
        target_model=req.target_model,
        constraints=eff_constraints,
        ref_items=ref_items,
        asset_order_map=asset_order_map,
    )
    guide = (
        await asyncio.to_thread(
            _STAGE5_I2V_PROMPT_PATH.read_text, encoding='utf-8'
        )
        if _STAGE5_I2V_PROMPT_PATH.is_file()
        else ''
    )
    shot_ids = [s.shot_id for s in base_state.shot_prompts]
    prompt = (
        f'{guide}\n\n'
        f'【工程信息】商品：{project.product_name or project.title}；画幅：{project.aspect_ratio}\n'
        f'限制词：{json.dumps(eff_constraints, ensure_ascii=False)}\n'
        f'分镜基础信息：{json.dumps([s.model_dump(mode="json") for s in base_state.shot_prompts], ensure_ascii=False)}\n'
        '请为每个 shot_id 优化英文 prompt_en 与中文起止动作字段，仅返回 JSON：'
        '{"shots": [{"shot_id": "S1", "prompt_en": "...", "start_pose": "...", "action_process": "...", "end_pose": "..."}]}'
    )

    async def _call(next_prompt: str) -> str:
        return await script_review.invoke_gateway_text(
            base_url=base_url,
            keys=keys,
            gateway_model=gw_model,
            prompt_str=next_prompt,
            client=client,
        )

    outcome = await run_with_repair(
        prompt, _stage6_ai_schema(shot_ids), _call, max_rounds=2
    )
    if not outcome.ok or not isinstance(outcome.data, dict):
        raise VideoStudioError(
            'INVALID_MODEL_OUTPUT',
            f'Stage 6 AI 模板生成失败：{outcome.error_summary}',
            status_code=502,
        )
    by_sid = {
        str(item['shot_id']): item
        for item in (outcome.data.get('shots') or [])
        if isinstance(item, dict)
    }
    next_prompts = [
        sp.model_copy(
            update={
                'prompt_en': str(
                    by_sid.get(sp.shot_id, {}).get('prompt_en') or sp.prompt_en
                ).strip()
            }
        )
        for sp in base_state.shot_prompts
    ]
    next_rows = []
    for row in base_state.checklist_rows:
        ai_row = by_sid.get(row.get('镜头编号', ''), {})
        if ai_row:
            row = {
                **row,
                '起始姿态': str(
                    ai_row.get('start_pose') or row['起始姿态']
                ).strip(),
                '核心动作过程': str(
                    ai_row.get('action_process') or row['核心动作过程']
                ).strip(),
                '结束状态': str(
                    ai_row.get('end_pose') or row['结束状态']
                ).strip(),
            }
        next_rows.append(row)

    enriched = base_state.model_copy(
        update={
            'shot_prompts': next_prompts,
            'checklist_rows': next_rows,
            'checklist_markdown': _render_checklist_markdown(next_rows),
            'model_used': chosen,
        }
    )

    def _finish_sync() -> VideoProjectOut:
        written = stage6_pack.write_stage6_artifacts_sync(project, enriched)
        return storage.update_project_sync(
            project.id,
            lambda curr: curr.model_copy(
                update={
                    'stage6_template': written,
                    'completed_steps': list(
                        dict.fromkeys([
                            *curr.completed_steps,
                            'stage6_template',
                        ])
                    ),
                    'last_error': None,
                }
            ),
        )

    return await asyncio.to_thread(_finish_sync)


async def save_stage6_template(
    project_id: str, req: SaveStage6TemplateRequest
) -> VideoProjectOut:
    """Save edited constraints / 10-section prompt and rebuild Stage 6 ZIP."""

    def _work() -> VideoProjectOut:
        proj = storage.get_project_sync(project_id)
        eff_constraints = _normalize_constraints(req.constraints)
        target_model = (
            req.target_model
            or proj.stage6_template.target_model
            or 'seedance-2.5'
        )
        if not proj.stage6_template.shot_prompts:
            updated = build_and_save_stage6_template_sync(
                proj, target_model=target_model, constraints=eff_constraints
            )
            if req.ten_section_prompt is None:
                return updated
            proj = updated

        next_rows = [
            {**row, '禁止项与品控校对': '；'.join(eff_constraints[:3])}
            for row in proj.stage6_template.checklist_rows
        ]
        next_ten = (
            req.ten_section_prompt.strip()
            if req.ten_section_prompt is not None
            and req.ten_section_prompt.strip()
            else _render_ten_section_prompt(
                proj,
                target_model=target_model,
                constraints=eff_constraints,
                shots=_effective_shots(proj),
                ref_items=proj.stage6_template.reference_order,
            )
        )
        edited = proj.stage6_template.model_copy(
            update={
                'target_model': target_model,
                'constraints': eff_constraints,
                'ten_section_prompt': next_ten,
                'checklist_rows': next_rows,
                'checklist_markdown': _render_checklist_markdown(next_rows),
                'updated_at': storage.now_iso(),
            }
        )
        written = stage6_pack.write_stage6_artifacts_sync(proj, edited)
        return storage.update_project_sync(
            project_id,
            lambda curr: curr.model_copy(
                update={'stage6_template': written, 'last_error': None}
            ),
        )

    return await asyncio.to_thread(_work)


def export_stage6_markdown_sync(project: VideoProjectOut) -> dict[str, Any]:
    """Return Stage 6 template markdown payload (or 404 if not generated yet)."""
    st = project.stage6_template
    if not st.ten_section_prompt and not st.shot_prompts:
        raise VideoStudioError(
            'STAGE6_TEMPLATE_NOT_FOUND',
            '该项目尚未生成 Stage 6 出片模板，请先点击生成模板',
            status_code=404,
        )
    md = stage6_pack.render_stage6_markdown(project, st)
    return {
        'project_id': project.id,
        'filename': f'{project.id}-stage6-editor-template.md',
        'markdown': md,
        'template': st.model_dump(mode='json'),
    }
