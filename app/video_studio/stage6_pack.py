"""Markdown rendering and ZIP archive packaging for Stage 6 handoffs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import zipfile

from app.video_studio import script_export, storage
from app.video_studio.schemas import VideoProjectOut
from app.video_studio.workflow_schemas import Stage6TemplateState


def render_stage6_markdown(
    project: VideoProjectOut,
    template: Stage6TemplateState,
) -> str:
    """Render full Stage 6 editor / external-I2V handoff Markdown document."""
    prod_name = project.product_name or project.title
    lines = [
        f'# Stage 6 剪辑师与外部 I2V 出片模板（{prod_name} / {project.id}）',
        '',
        f'> **能力边界声明**：{template.render_mode_note}',
        f'> **目标模板通道**：`{template.target_model}` | **画幅**：`{project.aspect_ratio}` | **清晰度**：`{project.resolution}`',
        '',
        '## 一、生产限制词（可编辑）',
        '',
        *[f'- {c}' for c in template.constraints],
        '',
        '## 二、10 段式工业级短剧 / 出片总提示词',
        '',
        '```text',
        template.ten_section_prompt,
        '```',
        '',
        '## 三、逐镜英文视频生成提示词（Stage 5 I2V / 剪辑执行）',
        '',
    ]
    for sp in template.shot_prompts:
        lines.extend([
            f'### {sp.shot_id} ({sp.start_sec:.2f}s – {sp.end_sec:.2f}s / {sp.duration_sec:.2f}s)',
            f'- **参考图绑定顺序**：{sp.ref_order}',
            f'- **口型与配音要求**：{sp.lip_sync}',
            f'- **English Video Prompt**：`{sp.prompt_en}`',
            '',
        ])
    lines.extend([
        '## 四、20 列中文执行校对单',
        '',
        template.checklist_markdown.strip(),
        '',
        '## 五、参考图顺序打包清单',
        '',
        '| 顺序 | 分组 | 说明 | 包内路径 | 状态 |',
        '| --- | --- | --- | --- | --- |',
    ])
    for ref in template.reference_order:
        status = '✓ 已随包打包' if ref.exists else '⚠ 文件缺失'
        lines.append(
            f'| #{ref.order:02d} | {script_export.markdown_cell(ref.group_label)} '
            f'| {script_export.markdown_cell(ref.label)} '
            f'| `{ref.archive_path}` | {status} |'
        )
    return '\n'.join(lines) + '\n'


def write_stage6_artifacts_sync(
    project: VideoProjectOut,
    template: Stage6TemplateState,
) -> Stage6TemplateState:
    """Write markdown file and ZIP archive to project storage atomicly."""
    pdir = storage.project_dir(project.id)
    stage6_dir = pdir / 'stage6'
    stage6_dir.mkdir(parents=True, exist_ok=True)
    md_rel = 'stage6/stage6-editor-template.md'
    zip_rel = 'stage6/stage6-editor-pack.zip'
    md_text = render_stage6_markdown(project, template)
    storage.write_bytes_atomic_sync(pdir / md_rel, md_text.encode('utf-8'))

    zip_path = pdir / zip_rel
    fd, tmp_name = tempfile.mkstemp(
        prefix='.stage6_pack_', suffix='.tmp.zip', dir=stage6_dir
    )
    os.close(fd)
    tmp_zip = Path(tmp_name)
    try:
        manifest = {
            'project_id': project.id,
            'product_name': project.product_name or project.title,
            'target_model': template.target_model,
            'render_mode_note': template.render_mode_note,
            'constraints': template.constraints,
            'reference_order': [
                r.model_dump(mode='json') for r in template.reference_order
            ],
            'shot_prompts': [
                s.model_dump(mode='json') for s in template.shot_prompts
            ],
        }
        readme = (
            f'淘宝主图视频工作台 Stage 6 出片交接包 ({project.id})\n'
            f'注意：{template.render_mode_note}\n'
            '请先阅读 stage6-editor-template.md 中的 10 段式提示词与 20 列中文执行校对单，\n'
            '并按 01_grid_reference / 02_product_assets / 03_character_sheets 顺序取用参考图。\n'
        )
        with zipfile.ZipFile(
            tmp_zip, 'w', compression=zipfile.ZIP_DEFLATED
        ) as zf:
            zf.writestr('stage6-editor-template.md', md_text.encode('utf-8'))
            zf.writestr(
                'manifest.json',
                json.dumps(manifest, ensure_ascii=False, indent=2).encode(
                    'utf-8'
                ),
            )
            zf.writestr('README.txt', readme.encode('utf-8'))
            for ref in template.reference_order:
                src = pdir / ref.rel_path
                if src.is_file():
                    zf.write(src, arcname=ref.archive_path)
            if (
                project.tts.mp3_rel_path
                and (pdir / project.tts.mp3_rel_path).is_file()
            ):
                zf.write(
                    pdir / project.tts.mp3_rel_path,
                    arcname='05_audio/voiceover.mp3',
                )
            if (
                project.tts.srt_rel_path
                and (pdir / project.tts.srt_rel_path).is_file()
            ):
                zf.write(
                    pdir / project.tts.srt_rel_path,
                    arcname='05_audio/voiceover.srt',
                )
        os.replace(tmp_zip, zip_path)
    finally:
        tmp_zip.unlink(missing_ok=True)

    return template.model_copy(
        update={
            'markdown_rel_path': md_rel,
            'pack_zip_rel_path': zip_rel,
            'pack_zip_size_bytes': zip_path.stat().st_size
            if zip_path.is_file()
            else 0,
        }
    )
