"""Batch extensions: last-task asset reuse & failed-item retry helpers."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Any

from app.video_studio import VideoStudioError
from app.video_studio.batch_models import (
    MAX_BATCH_CHARACTERS_PER_GENDER,
    MAX_BATCH_IMAGES,
    BatchImage,
    BatchItemStatus,
    BatchJob,
)
from app.video_studio.batch_store import BatchStore


def validate_batch_image_paths_sync(
    upload_dir: Path, job: BatchJob
) -> list[bytes]:
    """Validate batch product & character files are non-symlink inside upload_dir."""
    if len(job.images) > MAX_BATCH_IMAGES:
        raise VideoStudioError(
            'PRODUCT_IMAGE_LIMIT',
            f'产品图片数量不能超过 {MAX_BATCH_IMAGES} 张',
            status_code=400,
        )
    if (
        len(job.female_characters) > MAX_BATCH_CHARACTERS_PER_GENDER
        or len(job.male_characters) > MAX_BATCH_CHARACTERS_PER_GENDER
    ):
        raise VideoStudioError(
            'CHARACTER_IMAGE_LIMIT',
            f'女/男角色参考图每类最多 {MAX_BATCH_CHARACTERS_PER_GENDER} 张',
            status_code=400,
        )
    real_upload = os.path.realpath(upload_dir)
    payloads: list[bytes] = []
    for img in (*job.images, *job.female_characters, *job.male_characters):
        raw_file = img.file.strip()
        target = (
            Path(raw_file) if os.path.isabs(raw_file) else upload_dir / raw_file
        )
        try:
            st = os.lstat(target)
        except FileNotFoundError as exc:
            raise VideoStudioError(
                'BATCH_IMAGE_NOT_FOUND',
                f'图片文件不存在：{img.file}',
                status_code=400,
            ) from exc
        except OSError as exc:
            raise VideoStudioError(
                'BATCH_IMAGE_PATH_INVALID',
                f'无法读取图片文件：{img.file}',
                status_code=400,
            ) from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise VideoStudioError(
                'BATCH_IMAGE_PATH_INVALID',
                '图片必须为普通文件且不能为符号链接',
                status_code=400,
            )
        real_target = os.path.realpath(target)
        try:
            rel = os.path.relpath(real_target, real_upload)
        except ValueError as exc:
            raise VideoStudioError(
                'BATCH_IMAGE_PATH_INVALID', '图片路径非法', status_code=400
            ) from exc
        if (
            rel in ('.', '..')
            or rel.startswith(f'..{os.sep}')
            or os.path.isabs(rel)
        ):
            raise VideoStudioError(
                'BATCH_IMAGE_PATH_INVALID', '图片路径非法', status_code=400
            )
        with open(real_target, 'rb') as fh:
            payloads.append(fh.read())
    return payloads


def _filter_existing_batch_images_sync(
    items: list[BatchImage], upload_dir: Path
) -> tuple[list[dict[str, Any]], list[str]]:
    resolved_dir = upload_dir.resolve()
    valid: list[dict[str, Any]] = []
    missing: list[str] = []
    for img in items:
        raw_file = (img.file or '').strip()
        if not raw_file:
            continue
        candidate = (
            Path(raw_file)
            if Path(raw_file).is_absolute()
            else (resolved_dir / raw_file)
        )
        try:
            real_cand = candidate.resolve()
            is_inside = Path(
                raw_file
            ).is_absolute() or real_cand.is_relative_to(resolved_dir)
        except OSError:
            is_inside = False
        if is_inside and candidate.is_file():
            entry = img.model_dump(mode='json')
            if not Path(raw_file).is_absolute():
                entry['preview_url'] = (
                    f'/api/video-studio/batch/images/{img.file}'
                )
            valid.append(entry)
        else:
            missing.append(img.original_name or raw_file)
    return valid, missing


def build_last_assets_snapshot_sync(
    store: BatchStore, upload_dir: Path
) -> dict[str, Any]:
    """Return last batch job's verified assets & settings for one-click reuse."""
    job = store.load()
    if job is None:
        return {
            'available': False,
            'source_job_id': '',
            'images': [],
            'female_characters': [],
            'male_characters': [],
            'missing_files': [],
            'output_dir': '',
            'model': 'taobao-main-video',
            'ratio': '3:4',
            'duration': '10',
            'concurrency': 1,
            'product_name': '',
            'selling_points': [],
            'pain_points': [],
            'style': '现代极简商业风',
            'strategy_id': 'auto',
            'preset_slot_id': 'main_01',
            'prompt_mode': 'taobao_storyboard',
            'has_spoken_line': True,
            'script_model': None,
            'voice': 'zh-CN-XiaoxiaoNeural',
            'rate': '+0%',
            'resolution': '720p',
            'fps': 30,
            'include_audio': True,
            'export_draft': True,
            'stop_after_stage6': False,
            'reference_video_path': '',
        }

    imgs, miss_img = _filter_existing_batch_images_sync(job.images, upload_dir)
    females, miss_f = _filter_existing_batch_images_sync(
        job.female_characters, upload_dir
    )
    males, miss_m = _filter_existing_batch_images_sync(
        job.male_characters, upload_dir
    )
    missing = [*miss_img, *miss_f, *miss_m]
    return {
        'available': bool(imgs or females or males or job.reference_video_path),
        'source_job_id': job.id,
        'images': imgs,
        'female_characters': females,
        'male_characters': males,
        'missing_files': missing,
        'output_dir': job.output_dir,
        'model': job.model,
        'ratio': job.ratio,
        'duration': job.duration,
        'concurrency': job.concurrency,
        'product_name': job.product_name,
        'selling_points': list(job.selling_points),
        'pain_points': list(job.pain_points),
        'style': job.style,
        'strategy_id': job.strategy_id,
        'preset_slot_id': job.preset_slot_id,
        'prompt_mode': job.prompt_mode,
        'has_spoken_line': job.has_spoken_line,
        'script_model': job.script_model,
        'voice': job.voice,
        'rate': job.rate,
        'resolution': job.resolution,
        'fps': job.fps,
        'include_audio': job.include_audio,
        'export_draft': job.export_draft,
        'stop_after_stage6': job.stop_after_stage6,
        'reference_video_path': job.reference_video_path,
        'reverse_reference': job.reverse_reference,
    }


def prepare_retry_failed_mutation(
    job: BatchJob, *, item_index: int | None = None
) -> None:
    """Reset failed item(s) to waiting while preserving completed step ledger."""
    if item_index is not None:
        if item_index < 0 or item_index >= len(job.items):
            raise VideoStudioError(
                'BATCH_ITEM_REQUIRED', '指定的任务项索引不存在', status_code=404
            )
        targets = [job.items[item_index]]
        if targets[0].status != BatchItemStatus.FAILED.value:
            raise VideoStudioError(
                'BATCH_NO_FAILED_ITEMS',
                '指定的任务项当前不是失败状态',
                status_code=400,
            )
    else:
        targets = [
            it for it in job.items if it.status == BatchItemStatus.FAILED.value
        ]
        if not targets:
            raise VideoStudioError(
                'BATCH_NO_FAILED_ITEMS',
                '当前批次没有可重试的失败任务项',
                status_code=400,
            )

    for item in targets:
        item.status = BatchItemStatus.WAITING.value
        item.note = '等待重试'
    job.stop_requested = False
    job.status = 'running'
