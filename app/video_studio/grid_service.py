"""Stage 4 3x3 nine-grid reference prompt builder & image generation."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageOps

from app.video_studio import VideoStudioError, media, reverse_store, storage
from app.video_studio.image_gateway_helper import (
    GenerateImageFn,
    generate_studio_image,
)
from app.video_studio.safe_paths import validate_and_decode_image_bytes
from app.video_studio.schemas import VideoProjectOut
from app.video_studio.state_helpers import claim_active, release_active
from app.video_studio.workflow_schemas import (
    DEFAULT_GRID_REQUIREMENTS,
    AspectRatioValue,
    BuildGridPromptRequest,
    GenerateGridImageRequest,
    GridReferenceState,
    SaveGridPromptRequest,
)

_GRID_GUIDE_PATH = (
    Path(__file__).resolve().parents[1] / 'prompts' / 'ecommerce_stage4_grid.md'
)


def storyboard_cells(
    project: VideoProjectOut,
    reverse_state: Any,
) -> list[dict[str, str]]:
    cells: list[dict[str, str]] = []
    for shot in project.script.shots[:9]:
        desc = shot.visual_prompt.strip() or shot.subtitle_text.strip()
        cells.append({
            'shot_id': shot.shot_id or f'S{shot.shot_index}',
            'camera': shot.camera_move or '固定机位',
            'desc': desc
            or f'展示 {project.product_name or project.title} 核心卖点',
            'asset_id': shot.image_asset_id or '',
        })
    if not cells and reverse_state and reverse_state.stage2:
        vis = reverse_state.stage2.tables.get('视轨') or []
        for idx, row in enumerate(vis[:9], start=1):
            if not isinstance(row, dict):
                continue
            cells.append({
                'shot_id': str(row.get('镜头编号') or f'S{idx}'),
                'camera': str(row.get('运镜') or '固定机位'),
                'desc': str(
                    row.get('改写后动作') or row.get('场景与环境') or '商品展示'
                ),
                'asset_id': '',
            })
    if not cells:
        for idx, asset in enumerate(project.assets[:9], start=1):
            cells.append({
                'shot_id': f'S{idx}',
                'camera': '商业静物景别',
                'desc': f'围绕授权素材 {asset.source_name or asset.filename} 展示 {project.product_name or project.title}',
                'asset_id': asset.asset_id,
            })
    if not cells:
        cells.append({
            'shot_id': 'S1',
            'camera': '中近景主图',
            'desc': f'展示 {project.product_name or project.title}',
            'asset_id': '',
        })
    base_count = len(cells)
    while len(cells) < 9:
        idx = len(cells) + 1
        template = cells[(idx - 1) % base_count]
        cells.append({
            'shot_id': f'S{idx}',
            'camera': template['camera'],
            'desc': f'延展细节视角：{template["desc"]}',
            'asset_id': template['asset_id'],
        })
    return cells[:9]


def assemble_grid_prompt_sync(
    project: VideoProjectOut,
    *,
    requirements: str | None = None,
    aspect_ratio: AspectRatioValue | None = None,
    asset_ids: list[str] | None = None,
    include_characters: bool = True,
) -> tuple[str, str, int, list[str]]:
    """Build deterministic 3x3 consistency prompt from shots & authorized refs."""
    req_text = (
        requirements
        if requirements is not None
        else (project.grid.requirements or DEFAULT_GRID_REQUIREMENTS)
    ).strip() or DEFAULT_GRID_REQUIREMENTS
    ratio = aspect_ratio or project.grid.aspect_ratio or project.aspect_ratio
    try:
        reverse_state = reverse_store.get_state_sync(project.id)
    except VideoStudioError:
        reverse_state = None

    cells = storyboard_cells(project, reverse_state)
    valid_ids = {a.asset_id for a in project.assets}
    chosen_ids = (
        [aid for aid in (asset_ids or []) if aid in valid_ids]
        or (
            [
                aid
                for aid in project.confirmations.images.asset_ids
                if aid in valid_ids
            ]
            if project.confirmations.images.confirmed
            else []
        )
        or [a.asset_id for a in project.assets[:9]]
    )

    guide = (
        _GRID_GUIDE_PATH.read_text(encoding='utf-8').strip()
        if _GRID_GUIDE_PATH.is_file()
        else ''
    )
    active_chars = [
        c
        for c in project.characters.characters
        if c.enabled and include_characters
    ]
    char_lines = [
        f'- {c.name}（{c.role_type}，{c.gender}/{c.ethnicity}，{c.age_range}）：'
        f'{c.description or "保持与授权/合成角色资料板完全一致"}'
        for c in active_chars
    ]
    prod_name = project.product_name or project.title
    sp_text = (
        '、'.join(project.selling_points)
        if project.selling_points
        else '以授权商品图为准'
    )
    cell_lines = '\n'.join(
        f'- 第 {idx} 格 ({c["shot_id"]} | {c["camera"]}): {c["desc"]}'
        for idx, c in enumerate(cells, start=1)
    )
    ref_lines = '\n'.join(
        f'- 商品参考图 #{idx}: {a.source_name or a.filename} ({a.asset_id})'
        for idx, a in enumerate(
            [a for a in project.assets if a.asset_id in chosen_ids][:9], start=1
        )
    )
    prompt = (
        f'{guide}\n\n'
        f'【九宫格目标画幅与项目设定】\n'
        f'- 总体画幅：{ratio} 商业电商 3×3 九宫格综合参考帧\n'
        f'- 目标商品：{prod_name}（核心卖点：{sp_text}）\n'
        f'- 拍摄风格：{project.style}\n'
        + (f'- 授权商品参考：\n{ref_lines}\n' if ref_lines else '')
        + (
            '- 绑定角色一致性（仅使用自有/合成角色参考）：\n'
            + '\n'.join(char_lines)
            + '\n'
            if char_lines
            else '- 出镜角色：无绑定真人角色或仅手部/静物展示\n'
        )
        + f'\n【3×3 九宫格逐格内容（Cell 1–9，从左到右、从上到下）】\n{cell_lines}\n\n'
        + f'【生图要求与限制词】\n{req_text}'
    )
    shot_cnt = len(project.script.shots) or len(chosen_ids)
    return prompt.strip(), req_text, min(9, max(1, shot_cnt)), chosen_ids


async def build_grid_prompt(
    project_id: str, req: BuildGridPromptRequest
) -> VideoProjectOut:
    """Generate and persist editable 3x3 nine-grid prompt on the project."""

    def _mutate(proj: VideoProjectOut) -> VideoProjectOut:
        prompt, req_text, shot_cnt, chosen_ids = assemble_grid_prompt_sync(
            proj,
            requirements=req.requirements,
            aspect_ratio=req.aspect_ratio,
            asset_ids=req.asset_ids,
            include_characters=req.include_characters,
        )
        now = storage.now_iso()
        next_grid = proj.grid.model_copy(
            update={
                'requirements': req_text,
                'prompt': prompt,
                'aspect_ratio': req.aspect_ratio
                or proj.grid.aspect_ratio
                or proj.aspect_ratio,
                'shot_count': shot_cnt,
                'source_asset_ids': chosen_ids,
                'include_characters': req.include_characters,
                'updated_at': now,
            }
        )
        return proj.model_copy(update={'grid': next_grid, 'last_error': None})

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mutate
    )


async def save_grid_prompt(
    project_id: str, req: SaveGridPromptRequest
) -> VideoProjectOut:
    """Save user-edited grid requirements & prompt without generating an image."""

    def _mutate(proj: VideoProjectOut) -> VideoProjectOut:
        next_grid = proj.grid.model_copy(
            update={
                'requirements': req.requirements.strip()
                or DEFAULT_GRID_REQUIREMENTS,
                'prompt': req.prompt.strip(),
                'aspect_ratio': req.aspect_ratio
                or proj.grid.aspect_ratio
                or proj.aspect_ratio,
                'include_characters': req.include_characters,
                'updated_at': storage.now_iso(),
            }
        )
        return proj.model_copy(update={'grid': next_grid, 'last_error': None})

    return await asyncio.to_thread(
        storage.update_project_sync, project_id, _mutate
    )


def _compose_local_grid_sync(
    image_paths: list[Path],
    aspect_ratio: str,
) -> tuple[bytes, int, int]:
    """Build a crisp 3x3 contact-sheet PNG offline from authorized images."""
    canvas_w, canvas_h = media.resolve_canvas_dimensions(aspect_ratio, '720p')
    pad = 12
    cell_w = max(64, (canvas_w - pad * 4) // 3)
    cell_h = max(64, (canvas_h - pad * 4) // 3)
    sheet = Image.new('RGB', (canvas_w, canvas_h), (246, 247, 249))
    draw = ImageDraw.Draw(sheet)

    opened_imgs: list[Image.Image] = []
    try:
        for p in image_paths[:9]:
            with Image.open(p) as im:
                opened_imgs.append(ImageOps.exif_transpose(im).convert('RGB'))
        for idx in range(9):
            row, col = divmod(idx, 3)
            x0 = pad + col * (cell_w + pad)
            y0 = pad + row * (cell_h + pad)
            src = opened_imgs[idx % len(opened_imgs)]
            fitted = ImageOps.fit(
                src, (cell_w, cell_h), method=Image.Resampling.LANCZOS
            )
            sheet.paste(fitted, (x0, y0))
            draw.rectangle(
                [x0, y0, x0 + cell_w - 1, y0 + cell_h - 1],
                outline=(220, 224, 232),
                width=2,
            )
    finally:
        for im in opened_imgs:
            im.close()

    buf = io.BytesIO()
    sheet.save(buf, format='PNG')
    return buf.getvalue(), canvas_w, canvas_h


def _collect_authorized_ref_paths_sync(
    proj: VideoProjectOut,
    chosen_ids: list[str],
    include_characters: bool,
    *,
    product_views: bool = False,
) -> list[Path]:
    by_id = {a.asset_id: a for a in proj.assets}
    ordered_assets = [by_id[aid] for aid in chosen_ids if aid in by_id]
    if not ordered_assets:
        ordered_assets = list(proj.assets)
    shot_mapped: list[Path] = []
    if product_views or not proj.script.shots:
        seen: set[str] = set()
        for asset in ordered_assets:
            if asset.asset_id in seen:
                continue
            seen.add(asset.asset_id)
            shot_mapped.append(
                storage.resolve_project_file_sync(proj.id, asset.rel_path)
            )
            if len(shot_mapped) == 9:
                break
    else:
        for shot in proj.script.shots[:9]:
            aid = shot.image_asset_id
            if aid and aid in by_id:
                shot_mapped.append(
                    storage.resolve_project_file_sync(
                        proj.id, by_id[aid].rel_path
                    )
                )
    if include_characters:
        for char in proj.characters.characters:
            if char.enabled and char.sheet_rel_path:
                try:
                    shot_mapped.append(
                        storage.resolve_project_file_sync(
                            proj.id, char.sheet_rel_path
                        )
                    )
                except VideoStudioError:
                    continue
    return shot_mapped


def _write_grid_bytes_sync(
    project_id: str, rel_path: str, raw_bytes: bytes
) -> bool:
    dest = storage.write_bytes_atomic_sync(
        storage.project_dir(project_id) / rel_path, raw_bytes
    )
    return dest.is_file()


async def generate_grid_frame(
    project_id: str,
    req: GenerateGridImageRequest,
    *,
    client: httpx.AsyncClient | None = None,
    generate_fn: GenerateImageFn | None = None,
) -> VideoProjectOut:
    """Generate ``stage4/grid/grid-frame.png`` via AI gateway or local collage."""
    proj = await asyncio.to_thread(storage.get_project_sync, project_id)
    if not proj.assets:
        raise VideoStudioError(
            'ASSETS_REQUIRED',
            '请先上传或导入至少 1 张授权商品图片后再生成九宫格参考帧',
            status_code=400,
        )

    prompt_text, req_text, shot_cnt, chosen_ids = await asyncio.to_thread(
        assemble_grid_prompt_sync,
        proj,
        requirements=req.requirements,
        aspect_ratio=req.aspect_ratio,
        asset_ids=req.asset_ids,
        include_characters=req.include_characters,
    )
    if req.prompt and req.prompt.strip():
        prompt_text = req.prompt.strip()
    elif proj.grid.prompt.strip() and req.requirements is None:
        prompt_text = proj.grid.prompt.strip()

    ratio = req.aspect_ratio or proj.grid.aspect_ratio or proj.aspect_ratio
    ref_paths = await asyncio.to_thread(
        _collect_authorized_ref_paths_sync,
        proj,
        chosen_ids,
        req.include_characters,
        product_views=req.mode != 'local_collage',
    )

    claim_active(project_id)
    try:
        if req.mode == 'local_collage':
            raw_bytes, w, h = await asyncio.to_thread(
                _compose_local_grid_sync, ref_paths, ratio
            )
            gen_mode = 'local_collage'
            model_used = 'local_pillow_3x3'
        elif generate_fn is not None:
            try:
                generated = await generate_fn(
                    prompt=prompt_text,
                    aspect_ratio=ratio,
                    reference_paths=ref_paths,
                    model=req.model,
                )
            except TypeError:
                try:
                    generated = await generate_fn(
                        prompt=prompt_text,
                        model=req.model,
                        reference_images=[p.name for p in ref_paths],
                        aspect_ratio=ratio,
                        provider='injected',
                    )
                except VideoStudioError:
                    raise
                except Exception as exc:
                    raise VideoStudioError(
                        'IMAGE_GENERATION_FAILED',
                        f'生图失败：{exc}',
                        status_code=502,
                    ) from exc
            except VideoStudioError:
                raise
            except Exception as exc:
                raise VideoStudioError(
                    'IMAGE_GENERATION_FAILED',
                    f'生图失败：{exc}',
                    status_code=502,
                ) from exc
            model_used = (req.model or '').strip() or 'injected_image'
            if isinstance(generated, tuple):
                if len(generated) < 5 or not isinstance(generated[0], bytes):
                    raise VideoStudioError(
                        'IMAGE_GENERATION_FAILED',
                        '生图结果缺少图片数据',
                        status_code=502,
                    )
                raw_bytes = generated[0]
                model_used = str(generated[4] or '').strip() or model_used
            elif isinstance(generated, bytes):
                raw_bytes = generated
            else:
                raise VideoStudioError(
                    'IMAGE_GENERATION_FAILED',
                    '生图结果不是有效图片',
                    status_code=502,
                )
            if not raw_bytes:
                raise VideoStudioError(
                    'IMAGE_GENERATION_FAILED',
                    '生图结果不是有效图片',
                    status_code=502,
                )
            w, h, _ext = await asyncio.to_thread(
                validate_and_decode_image_bytes,
                raw_bytes,
                filename='generated.png',
            )
            gen_mode = 'ai_gateway'
        else:
            pdir = await asyncio.to_thread(storage.project_dir, project_id)
            raw_bytes, w, h, _ext, model_used = await generate_studio_image(
                prompt=prompt_text,
                aspect_ratio=ratio,
                reference_paths=ref_paths,
                staging_parent=pdir / 'stage4' / 'grid',
                requested_model=req.model,
                client=client,
                generate_fn=None,
            )
            gen_mode = 'ai_gateway'

        rel_path = 'stage4/grid/grid-frame.png'
        file_ok = await asyncio.to_thread(
            _write_grid_bytes_sync, project_id, rel_path, raw_bytes
        )
        size_bytes = len(raw_bytes)
        now = storage.now_iso()

        def _save(curr: VideoProjectOut) -> VideoProjectOut:
            next_grid = GridReferenceState(
                requirements=req_text,
                prompt=prompt_text,
                aspect_ratio=ratio,
                model_used=model_used,
                generation_mode=gen_mode,  # type: ignore[arg-type]
                image_rel_path=rel_path if file_ok else None,
                width=w,
                height=h,
                size_bytes=size_bytes,
                shot_count=shot_cnt,
                source_asset_ids=chosen_ids,
                include_characters=req.include_characters,
                updated_at=now,
                generated_at=now,
            )
            completed = list(
                dict.fromkeys([*curr.completed_steps, 'stage4_grid'])
            )
            return curr.model_copy(
                update={
                    'grid': next_grid,
                    'completed_steps': completed,
                    'last_error': None,
                }
            )

        return await asyncio.to_thread(
            storage.update_project_sync, project_id, _save
        )
    finally:
        release_active(project_id)
