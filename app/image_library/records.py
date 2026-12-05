from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
import json
from typing import Any
from urllib.parse import quote

from app.buyershow.prompts import (
    build_same_conv_single_prompt,
    build_same_conv_triptych_prompt,
    build_single_buyer_prompt,
    build_triptych_prompt,
)
from app.image_library.provenance import (
    public_reference,
    public_review,
    public_text,
    source_options,
)
from app.main_3_4.slot_utils import candidate_reference_slots


@dataclass
class ImageRecord:
    id: str
    source: str
    candidate_id: str
    image_path: str
    created_at: str
    title: str = ''
    store_id: str | None = None
    store_name: str | None = None
    item_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    turn_id: str | None = None
    slot_index: int | None = None
    material_type: str | None = None
    model: str = ''
    prompt: str = ''
    custom_prompt: str = ''
    prompt_origin: str = 'missing'
    time_origin: str = 'candidate'
    generation_method: str = ''
    generation_note: str = ''
    target_aspect: str = ''
    reference_images: list[str] = field(default_factory=list)
    ai_review: dict[str, Any] | None = None
    human_review: dict[str, Any] | None = None
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    tags: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    source_options: dict[str, Any] = field(default_factory=dict)
    favorite: bool = False

    def __post_init__(self) -> None:
        self.title = public_text(self.title)
        self.model = public_text(self.model or '')
        self.prompt = public_text(self.prompt)
        self.custom_prompt = public_text(self.custom_prompt)
        self.reference_images = list(
            dict.fromkeys(
                cleaned
                for ref in self.reference_images
                if (cleaned := public_reference(ref))
            )
        )
        self.ai_review = public_review(self.ai_review)
        self.human_review = public_review(self.human_review)
        self.source_options = source_options(
            self.source_options or json_value(self.generation_note, dict, {})
        )
        self.generation_note = (
            json.dumps(self.source_options, ensure_ascii=False)
            if self.source_options
            else ''
        )

    @property
    def review_status(self) -> str:
        human = (self.human_review or {}).get('decision')
        ai = self.ai_review or {}
        verdict = ai.get('verdict') or ai.get('outcome')
        if human == 'reject':
            return 'human_rejected'
        if verdict in ('reject', 'fail'):
            return 'ai_rejected'
        if human == 'approve':
            return 'approved'
        if verdict in ('pass', 'approve', 'manual_review', 'needs_human'):
            return 'pending_human'
        return 'unreviewed'

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop('image_path')
        base = f'/api/image-library/images/{quote(self.id, safe="")}'
        return {
            **data,
            'name': self.image_path.replace('\\', '/').rsplit('/', 1)[-1],
            'review_status': self.review_status,
            'image_url': f'{base}/file',
            'thumbnail_url': f'{base}/thumbnail',
            'download_url': f'{base}/download',
            'archive_url': (
                '/api/image-library/traces/'
                f'{quote(self.id, safe="")}/archive.zip'
            ),
        }

    def redraw(self) -> dict[str, Any]:
        return {
            'version': 1,
            'target': self.source,
            'image_id': self.id,
            'candidate_id': self.candidate_id,
            'store_id': self.store_id,
            'item_id': self.item_id,
            'task_id': self.task_id,
            'session_id': self.session_id,
            'turn_id': self.turn_id,
            'slot_index': self.slot_index,
            'material_type': self.material_type,
            'prompt': self.prompt,
            'custom_prompt': self.custom_prompt,
            'model': self.model,
            'target_aspect': self.target_aspect,
            'reference_image_url': self.public()['image_url'],
            'reference_images': self.reference_images,
            'source_options': self.source_options,
            'prompt_origin': self.prompt_origin,
        }


def json_value(raw: Any, kind: type, fallback: Any) -> Any:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return fallback
    return raw if isinstance(raw, kind) else fallback


def parse_timestamp(raw: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=UTC)


def candidate_record(candidate: Any, item: Any, store: Any, source: str):
    note = candidate.generation_note or ''
    snapshot = json_value(note, dict, {})
    prompt = str(snapshot.get('prompt') or snapshot.get('brief') or '')
    custom = str(
        getattr(candidate, 'custom_prompt', '')
        or snapshot.get('revision_feedback')
        or snapshot.get('feedback')
        or ''
    )
    refs = [
        r
        for r in json_value(candidate.reference_images, list, [])
        if isinstance(r, str)
    ]
    if 'reference_slots' not in snapshot:
        if source == 'main34':
            slots = candidate_reference_slots(
                candidate,
                json_value(getattr(item, 'source_images', None), list, []),
            )
        else:
            entries = item.reference_images or [
                {'slot': 1, 'url': item.cover_url}
            ]
            by_url = {
                entry.get('url'): entry.get('slot', idx)
                for idx, entry in enumerate(entries, 1)
                if isinstance(entry, dict) and isinstance(entry.get('url'), str)
            }
            slots = [by_url[ref] for ref in refs if ref in by_url]
        if slots and len(slots) == len(refs):
            snapshot['reference_slots'] = slots
    if (
        source == 'material'
        and not snapshot
        and note
        and (candidate.generation_method in ('ai', 'ai_cutout'))
    ):
        prompt = note
    origin = 'recorded' if prompt else 'partial' if custom else 'missing'
    record = ImageRecord(
        id=f'{source}:{candidate.candidate_id}',
        source=source,
        candidate_id=candidate.candidate_id,
        image_path=candidate.image_path,
        created_at=candidate.created_at,
        title=item.title,
        store_id=candidate.store_id,
        store_name=store.name if store else None,
        item_id=candidate.item_id,
        task_id=getattr(candidate, 'task_id', None),
        slot_index=getattr(candidate, 'slot_index', None),
        material_type=getattr(candidate, 'material_type', None),
        model=candidate.model,
        prompt=prompt or custom,
        custom_prompt=custom,
        prompt_origin=origin,
        generation_method=candidate.generation_method or '',
        source_options=snapshot,
        target_aspect=candidate.target_aspect or '',
        reference_images=refs,
        ai_review=json_value(candidate.ai_review, dict, None),
        human_review=json_value(candidate.human_review, dict, None),
        width=getattr(candidate, 'width', 0),
        height=getattr(candidate, 'height', 0),
        size_bytes=getattr(candidate, 'size_bytes', 0),
    )
    set_limitations(record)
    return record


def buyer_prompt(task: dict[str, Any]) -> tuple[str, str]:
    reverse = json_value(task.get('reverse_info'), dict, {})
    custom = str(task.get('custom_prompt') or '')
    if not reverse:
        return custom, 'partial' if custom else 'missing'
    profile = json_value(task.get('product_profile'), dict, {})
    common = {'custom_extra': custom, 'product_profile': profile}
    same_conv = task.get('engine_mode') == 'chatgpt_same_conv'
    triptych = task.get('mode') != 'single'
    if triptych:
        build = (
            build_same_conv_triptych_prompt
            if same_conv
            else build_triptych_prompt
        )
        return build(reverse, **common), 'reconstructed'
    aspect = str(task.get('aspect_ratio') or '9:16')
    if same_conv:
        return build_same_conv_single_prompt(
            aspect_ratio=aspect, **common
        ), 'reconstructed'
    return build_single_buyer_prompt(
        reverse, aspect_ratio=aspect, **common
    ), 'reconstructed'


def set_limitations(record: ImageRecord) -> None:
    if not record.model:
        record.limitations.append('model_missing')
    if record.prompt_origin == 'missing':
        record.limitations.append('prompt_missing')
    elif record.prompt_origin == 'partial':
        record.limitations.append('prompt_partial')
    elif record.prompt_origin == 'reconstructed':
        record.limitations.append('prompt_reconstructed')
    if record.ai_review is None:
        record.limitations.append('ai_review_missing')
    if record.human_review is None:
        record.limitations.append('human_review_missing')
    if not record.reference_images:
        record.limitations.append('references_missing')
