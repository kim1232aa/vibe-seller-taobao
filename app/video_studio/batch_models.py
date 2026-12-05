"""Batch state-machine models, strict 10-step ledger & validation."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from enum import StrEnum
import ipaddress
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from app.video_studio import VideoStudioError
from app.video_studio.stage7_remote import (
    LOCAL_VIDEO_MODEL,
    is_valid_model_id,
)


class BatchStep(StrEnum):
    """Canonical 10-step pipeline matching internal/batch/model.go."""

    CREATE = 'create'
    RESOLVE = 'resolve'
    STAGE1 = 'stage1'
    PRODUCTS = 'products'
    STAGE2 = 'stage2'
    STAGE3 = 'stage3'
    STAGE4 = 'stage4'
    STAGE6 = 'stage6'
    STAGE7 = 'stage7'
    SAVE = 'save'

    @property
    def label(self) -> str:
        return STEP_LABELS.get(self, '')


PIPELINE_STEPS: tuple[BatchStep, ...] = (
    BatchStep.CREATE,
    BatchStep.RESOLVE,
    BatchStep.STAGE1,
    BatchStep.PRODUCTS,
    BatchStep.STAGE2,
    BatchStep.STAGE3,
    BatchStep.STAGE4,
    BatchStep.STAGE6,
    BatchStep.STAGE7,
    BatchStep.SAVE,
)

STEP_LABELS: dict[BatchStep, str] = {
    BatchStep.CREATE: '创建项目',
    BatchStep.RESOLVE: '解析链接',
    BatchStep.STAGE1: '阶段 1 · 拆解',
    BatchStep.PRODUCTS: '上传产品图',
    BatchStep.STAGE2: '阶段 2 · 产品',
    BatchStep.STAGE3: '阶段 3 · 改写',
    BatchStep.STAGE4: '阶段 4 · 参考帧',
    BatchStep.STAGE6: '阶段 6 · Seedance',
    BatchStep.STAGE7: '阶段 7 · 出片',
    BatchStep.SAVE: '保存成片',
}

STEP_ORDER: dict[BatchStep, int] = {
    step: idx for idx, step in enumerate(PIPELINE_STEPS)
}


class BatchItemStatus(StrEnum):
    WAITING = 'waiting'
    RUNNING = 'running'
    DONE = 'done'
    FAILED = 'failed'
    STOPPED = 'stopped'


VALID_JOB_STATUSES = frozenset({'waiting', 'running', 'done', 'failed', 'stopped'})
LOCAL_BATCH_MODEL = LOCAL_VIDEO_MODEL
VALID_BATCH_RATIOS = frozenset({'', '9:16', '16:9', '1:1', '3:4'})
MAX_BATCH_CONCURRENCY = 3
MAX_BATCH_CONCURRENCY_CEILING = 10
MAX_BATCH_IMAGES = 9
MAX_BATCH_CHARACTERS_PER_GENDER = 2


def resolve_max_batch_concurrency() -> int:
    """Return default 3, or bounded 1..10 when explicitly configured via env."""
    raw = os.environ.get('VIDEO_STUDIO_BATCH_MAX_CONCURRENCY', '').strip()
    if not raw:
        return MAX_BATCH_CONCURRENCY
    try:
        parsed = int(raw)
    except ValueError:
        return MAX_BATCH_CONCURRENCY
    return max(1, min(MAX_BATCH_CONCURRENCY_CEILING, parsed))


BATCH_ID_RE = re.compile(r'^batch_[0-9a-f]{8}$')
PROJECT_ID_RE = re.compile(r'^(?:p_\d{8}_[0-9a-f]{8}|vs_[0-9a-f]{12})$')

_ALLOWED_HOST_SUFFIXES = (
    'tiktok.com',
    'douyin.com',
    'iesdouyin.com',
    'taobao.com',
    'tmall.com',
    '1688.com',
)


def err_batch_conflict(msg: str = '已有一批任务正在运行') -> VideoStudioError:
    return VideoStudioError('BATCH_CONFLICT', msg, status_code=409)


def err_step_unavailable(
    step: str, msg: str | None = None
) -> VideoStudioError:
    try:
        label = BatchStep(step).label
    except ValueError:
        label = step
    return VideoStudioError(
        'BATCH_STEP_UNAVAILABLE',
        msg or f'步骤 {label} 暂不可用',
        status_code=501,
    )


def err_service_stopped(msg: str = '服务已停止') -> VideoStudioError:
    return VideoStudioError('SERVICE_STOPPED', msg, status_code=503)


def valid_batch_id(batch_id: str) -> bool:
    return bool(BATCH_ID_RE.fullmatch((batch_id or '').strip()))


def new_batch_id() -> str:
    return f'batch_{secrets.token_hex(4)}'


def valid_batch_project_id(project_id: str) -> bool:
    return bool(PROJECT_ID_RE.fullmatch((project_id or '').strip()))


def validate_batch_url(raw_url: str) -> str:
    """Validate supported TikTok / Douyin / Taobao URLs (reject localhost/IP)."""
    cleaned = (raw_url or '').strip()
    if not cleaned:
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '任务链接不能为空', status_code=400
        )
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '任务链接格式无效', status_code=400
        ) from exc

    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https') or parsed.username or parsed.password:
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '任务链接格式无效', status_code=400
        )
    if parsed.port is not None:
        if not (
            (scheme == 'http' and parsed.port == 80)
            or (scheme == 'https' and parsed.port == 443)
        ):
            raise VideoStudioError(
                'BATCH_JOB_INVALID', '任务链接格式无效', status_code=400
            )
    host = (parsed.hostname or '').strip('.').lower()
    if not host or host == 'localhost':
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '任务链接格式无效', status_code=400
        )
    try:
        ipaddress.ip_address(host)
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '任务链接不支持 IP 地址', status_code=400
        )
    except ValueError:
        pass
    if not any(
        host == suffix or host.endswith(f'.{suffix}')
        for suffix in _ALLOWED_HOST_SUFFIXES
    ):
        raise VideoStudioError(
            'BATCH_JOB_INVALID',
            '仅支持 TikTok、抖音或淘宝/天猫链接',
            status_code=400,
        )
    return cleaned


def normalize_links(text: str) -> list[str]:
    """Extract, validate and deduplicate links (queryless key dedup)."""
    seen: set[str] = set()
    result: list[str] = []
    for raw_line in (text or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            validate_batch_url(line)
        except VideoStudioError:
            continue
        parsed = urlparse(line)
        path = parsed.path.rstrip('/') if parsed.path not in ('', '/') else parsed.path
        canonical = parsed._replace(path=path, query='', fragment='').geturl()
        canonical_key = canonical.rstrip('/')
        if not canonical_key or canonical_key in seen:
            continue
        seen.add(canonical_key)
        normalized = parsed._replace(path=path, fragment='').geturl()
        if not parsed.query:
            normalized = normalized.rstrip('/')
        result.append(normalized)
    return result


class BatchImage(BaseModel):
    model_config = ConfigDict(extra='ignore')

    file: str = ''
    original_name: str = ''
    mime_type: str = ''
    size_bytes: int = 0


class BatchItem(BaseModel):
    model_config = ConfigDict(extra='ignore')

    url: str
    project_id: str = ''
    status: str = BatchItemStatus.WAITING.value
    step: str = ''
    note: str = ''
    file: str = ''
    done: list[str] = Field(default_factory=list)
    task_id: str = ''


class BatchJob(BaseModel):
    model_config = ConfigDict(extra='ignore')

    id: str
    status: str = 'waiting'
    output_dir: str = ''
    model: str = 'seedance-2.5'
    stop_requested: bool = False
    created_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat()
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat()
    )
    images: list[BatchImage] = Field(default_factory=list)
    female_characters: list[BatchImage] = Field(default_factory=list)
    male_characters: list[BatchImage] = Field(default_factory=list)
    items: list[BatchItem] = Field(default_factory=list)
    ratio: str = '9:16'
    duration: str = '30'
    concurrency: int = 1
    store_id: str | None = None
    product_name: str = ''
    selling_points: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    style: str = '现代极简商业风'
    strategy_id: str = 'auto'
    preset_slot_id: str = 'main_01'
    prompt_mode: str = 'taobao_storyboard'
    has_spoken_line: bool = True
    script_model: str | None = None
    voice: str = 'zh-CN-XiaoxiaoNeural'
    rate: str = '+0%'
    resolution: str = '1080p'
    fps: int = 30
    include_audio: bool = True
    export_draft: bool = True
    stop_after_stage6: bool = False
    reference_video_path: str = ''
    reverse_reference: bool | None = None
    local_asset_paths: list[str] = Field(default_factory=list)

    def clone(self) -> BatchJob:
        return BatchJob.model_validate(deepcopy(self.model_dump(mode='python')))


class BatchPublicItem(BaseModel):
    model_config = ConfigDict(extra='forbid')

    url: str
    project_id: str
    status: str
    step: str
    label: str
    note: str
    file: str


class BatchPublicJob(BaseModel):
    """Public view omitting internal images, done ledger, and task_id."""

    model_config = ConfigDict(extra='forbid')

    id: str
    status: str
    output_dir: str
    model: str
    stop_requested: bool
    ratio: str = ''
    duration: str = ''
    concurrency: int = 1
    stop_after_stage6: bool = False
    created_at: str
    updated_at: str
    current: int
    items: list[BatchPublicItem]


class BatchStartOptions(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    output_dir: str = ''
    model: str = 'seedance-2.5'
    ratio: str = '9:16'
    duration: str = '30'
    concurrency: int = 1
    images: list[BatchImage] = Field(default_factory=list)
    female_characters: list[BatchImage] = Field(default_factory=list)
    male_characters: list[BatchImage] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    raw_links: str = ''
    store_id: str | None = None
    product_name: str = ''
    selling_points: list[str] = Field(default_factory=list)
    pain_points: list[str] = Field(default_factory=list)
    style: str = '现代极简商业风'
    strategy_id: str = 'auto'
    preset_slot_id: str = 'main_01'
    prompt_mode: str = 'taobao_storyboard'
    has_spoken_line: bool = True
    script_model: str | None = None
    voice: str = 'zh-CN-XiaoxiaoNeural'
    rate: str = '+0%'
    resolution: str = '1080p'
    fps: int = 30
    include_audio: bool = True
    export_draft: bool = True
    stop_after_stage6: bool = False
    reference_video_path: str = ''
    reverse_reference: bool | None = None
    local_asset_paths: list[str] = Field(default_factory=list)


def to_public_job(job: BatchJob | None) -> BatchPublicJob | None:
    if job is None:
        return None
    current = -1
    pub_items: list[BatchPublicItem] = []
    for idx, item in enumerate(job.items):
        if current == -1 and item.status == BatchItemStatus.RUNNING.value:
            current = idx
        try:
            label = BatchStep(item.step).label if item.step else ''
            if job.model == 'muse-video':
                label = {'stage4': '阶段 4 · 九张故事帧', 'stage6': '阶段 6 · Muse 三段脚本', 'stage7': '阶段 7 · 三段出片、合成与字幕'}.get(item.step, label)
        except ValueError:
            label = ''
        pub_items.append(
            BatchPublicItem(
                url=item.url,
                project_id=item.project_id,
                status=item.status,
                step=item.step,
                label=label,
                note=item.note,
                file=item.file,
            )
        )
    return BatchPublicJob(
        id=job.id,
        status=job.status,
        output_dir=job.output_dir,
        model=job.model,
        stop_requested=job.stop_requested,
        ratio=job.ratio,
        duration=job.duration,
        concurrency=job.concurrency,
        stop_after_stage6=job.stop_after_stage6,
        created_at=job.created_at,
        updated_at=job.updated_at,
        current=current,
        items=pub_items,
    )


def validate_batch_job(job: BatchJob | None) -> None:
    """Enforce batch status, concurrency, 9-image limit, & monotonic 10-step done."""
    if job is None:
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '批量任务不能为空', status_code=400
        )
    if not valid_batch_id(job.id):
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '批处理任务 ID 格式无效', status_code=400
        )
    if job.status not in VALID_JOB_STATUSES:
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '批处理任务状态无效', status_code=400
        )
    if not is_valid_model_id(job.model):
        raise VideoStudioError(
            'BATCH_MODEL_INVALID', '出片模型无效', status_code=400
        )
    max_conc = resolve_max_batch_concurrency()
    if job.concurrency < 1 or job.concurrency > max_conc:
        raise VideoStudioError(
            'BATCH_JOB_INVALID',
            f'并发数必须在 1 到 {max_conc} 之间',
            status_code=400,
        )
    if job.status == 'running':
        out_clean = (job.output_dir or '').strip()
        if not out_clean or not os.path.isabs(out_clean):
            raise VideoStudioError(
                'BATCH_DIR_REQUIRED',
                '成片保存文件夹必须为绝对路径',
                status_code=400,
            )
    if job.ratio not in VALID_BATCH_RATIOS:
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '比例无效', status_code=400
        )
    dur_clean = (job.duration or '').strip()
    if dur_clean and (
        not dur_clean.isdigit() or int(dur_clean) <= 0 or int(dur_clean) > 600
    ):
        raise VideoStudioError(
            'BATCH_JOB_INVALID', '时长无效', status_code=400
        )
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
    for img in (*job.images, *job.female_characters, *job.male_characters):
        if img.size_bytes < 0:
            raise VideoStudioError(
                'BATCH_JOB_INVALID', '图片大小不能为负数', status_code=400
            )

    valid_item_statuses = {s.value for s in BatchItemStatus}
    for item in job.items:
        validate_batch_url(item.url)
        if item.project_id and not valid_batch_project_id(item.project_id):
            raise VideoStudioError(
                'PROJECT_ID_INVALID', '项目 ID 格式无效', status_code=400
            )
        if item.status not in valid_item_statuses:
            raise VideoStudioError(
                'BATCH_JOB_INVALID', '任务项状态无效', status_code=400
            )
        if item.step:
            try:
                BatchStep(item.step)
            except ValueError as exc:
                raise VideoStudioError(
                    'BATCH_JOB_INVALID', '任务项步骤无效', status_code=400
                ) from exc

        last_idx = -1
        for raw_step in item.done:
            try:
                step = BatchStep(raw_step)
            except ValueError as exc:
                raise VideoStudioError(
                    'BATCH_JOB_INVALID',
                    '已完成步骤包含未知步骤',
                    status_code=400,
                ) from exc
            idx = STEP_ORDER[step]
            if idx <= last_idx:
                raise VideoStudioError(
                    'BATCH_JOB_INVALID',
                    '已完成步骤顺序无效或存在重复',
                    status_code=400,
                )
            last_idx = idx


def is_root_dir(path: str) -> bool:
    clean = os.path.normpath(path.strip())
    if not os.path.isabs(clean):
        return True
    p = Path(clean)
    return str(p) == p.anchor
