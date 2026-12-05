from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta, timezone
import json
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.image_library.assets import import_record
from app.image_library.free_studio import free_studio_records
from app.image_library.media import fill_file_meta
from app.image_library.models import ImageLibraryImport
from app.image_library.paths import (
    LibraryPaths,
    buyer_image_id,
    contained_path,
    resolve_image_path,
)
from app.image_library.records import (
    ImageRecord,
    buyer_prompt,
    candidate_record,
    json_value,
    parse_timestamp,
    set_limitations,
)
from app.image_library.schemas import ImageFilters
from app.image_library.tags import image_tags
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store
from app.models.task import Task

_WORKBENCH_SOURCES = {
    'main34': (Main34Candidate, Main34Item, Main34Candidate.workbench_item_id),
    'material': (
        MaterialCenterCandidate,
        MaterialCenterItem,
        MaterialCenterCandidate.center_item_id,
    ),
}


async def store_workbench_records(
    db: AsyncSession, store: Store, *, image_id: str | None = None
) -> list[ImageRecord]:
    records = []
    for source, (candidate, item, item_fk) in _WORKBENCH_SOURCES.items():
        query = (
            select(candidate, item)
            .join(item, item_fk == item.id)
            .where(
                candidate.store_id == store.id,
                item.store_id == store.id,
                candidate.item_id == item.item_id,
            )
        )
        if image_id is not None:
            prefix, _, candidate_id = image_id.partition(':')
            if prefix != source or not candidate_id:
                continue
            query = query.where(candidate.candidate_id == candidate_id)
        if source == 'main34':
            query = query.where(
                Main34Candidate.task_id.is_(None)
                | (Main34Candidate.task_id == '')
                | Main34Candidate.task_id.in_(
                    select(Task.id).where(Task.store_id == store.id)
                )
            )
        records.extend(
            candidate_record(row, product, store, source)
            for row, product in await db.execute(query)
        )
    return records


def buyer_records(paths: LibraryPaths) -> list[ImageRecord]:
    state_file = paths.buyershow / 'state.json'
    if not state_file.exists():
        return []
    state_file = contained_path(str(state_file), (paths.buyershow,))
    try:
        state = json.loads(state_file.read_text(encoding='utf-8'))
        tasks = state['tasks']
        if not isinstance(tasks, dict):
            raise ValueError('tasks must be an object')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(
            503, '买家秀索引无法读取，请检查 state.json'
        ) from exc
    records: list[ImageRecord] = []
    for task_id, raw in tasks.items():
        if not isinstance(raw, dict):
            continue
        task = {**raw, 'task_id': task_id}
        prompt, origin = buyer_prompt(task)
        refs = [
            str(r['url'])
            for r in json_value(task.get('drawn_images'), list, [])
            if isinstance(r, dict) and isinstance(r.get('url'), str)
        ]
        source_id = task.get('source_image_id')
        if source_id:
            refs.insert(
                0,
                '/api/buyershow/assets/source/'
                + quote(str(source_id), safe=''),
            )
        images: dict[str, dict[str, Any]] = {}
        for split in json_value(task.get('splits'), list, []):
            if isinstance(split, dict) and isinstance(
                split.get('filename'), str
            ):
                images.setdefault(split['filename'], split)
        panorama = task.get('panorama_filename')
        if isinstance(panorama, str) and panorama:
            images.setdefault(
                panorama,
                {
                    'width': task.get('panorama_width'),
                    'height': task.get('panorama_height'),
                },
            )
        for filename, image in images.items():
            if not filename:
                continue
            record = ImageRecord(
                id=buyer_image_id(task_id, filename),
                source='buyershow',
                candidate_id=filename,
                task_id=task_id,
                image_path=str(
                    paths.buyershow / 'outputs' / task_id / filename
                ),
                created_at=str(task.get('created_at') or ''),
                title=str(task.get('title') or filename),
                model=str(task.get('generation_model') or ''),
                prompt=prompt,
                custom_prompt=str(task.get('custom_prompt') or ''),
                prompt_origin=origin,
                generation_method=str(task.get('engine_mode') or ''),
                source_options=task,
                target_aspect=(
                    '27:16'
                    if filename == panorama and task.get('mode') == 'triptych'
                    else str(task.get('aspect_ratio') or '')
                ),
                reference_images=refs,
                human_review=json_value(task.get('human_review'), dict, None),
                time_origin='task_created_at',
                width=int(image.get('width') or 0),
                height=int(image.get('height') or 0),
            )
            try:
                asset = resolve_image_path(record, paths)
                stat = asset.stat()
                record.created_at = datetime.fromtimestamp(
                    stat.st_mtime, tz=UTC
                ).isoformat()
                record.time_origin = 'file_mtime'
                record.size_bytes = stat.st_size
            except (HTTPException, OSError):
                record.limitations.append('asset_unavailable')
            record.limitations.append('generation_time_not_recorded')
            set_limitations(record)
            records.append(record)
    return records


async def load_records(
    db: AsyncSession,
    paths: LibraryPaths,
) -> list[ImageRecord]:
    records: list[ImageRecord] = []
    for source, (
        candidate_type,
        item_type,
        item_fk,
    ) in _WORKBENCH_SOURCES.items():
        query = (
            select(candidate_type, item_type, Store)
            .join(item_type, item_fk == item_type.id)
            .outerjoin(Store, candidate_type.store_id == Store.id)
        )
        rows = await db.execute(query)
        records.extend(
            candidate_record(candidate, item, store, source)
            for candidate, item, store in rows
        )
    records.extend(await asyncio.to_thread(buyer_records, paths))
    records.extend(await asyncio.to_thread(free_studio_records, paths))
    imports = await db.execute(
        select(ImageLibraryImport, Store).outerjoin(
            Store, ImageLibraryImport.store_id == Store.id
        )
    )
    records.extend(import_record(row, store, paths) for row, store in imports)
    tags = await image_tags(db)
    for record in records:
        record.tags = tags.get(record.id, [])
    records.sort(
        key=lambda r: (parse_timestamp(r.created_at), r.id), reverse=True
    )
    return records


async def find_record(
    db: AsyncSession,
    paths: LibraryPaths,
    image_id: str,
) -> ImageRecord:
    if image_id.startswith(('main34:', 'material:')):
        source, candidate_id = image_id.split(':', 1)
        cls = Main34Candidate if source == 'main34' else MaterialCenterCandidate
        candidate = await db.get(cls, candidate_id)
        if candidate is not None:
            item_cls = Main34Item if source == 'main34' else MaterialCenterItem
            item_key = (
                candidate.workbench_item_id
                if source == 'main34'
                else candidate.center_item_id
            )
            item = await db.get(item_cls, item_key)
            if item is not None:
                store = await db.get(Store, candidate.store_id)
                record = candidate_record(candidate, item, store, source)
                tags = await image_tags(db, image_id)
                record.tags = tags.get(image_id, [])
                return record
    elif image_id.startswith('imported:'):
        row = await db.get(ImageLibraryImport, image_id.split(':', 1)[1])
        if row is not None:
            store = await db.get(Store, row.store_id) if row.store_id else None
            record = import_record(row, store, paths)
            record.tags = (await image_tags(db, image_id)).get(image_id, [])
            return record
    elif image_id.startswith(('buyershow:', 'free_studio:')):
        reader = (
            free_studio_records
            if image_id.startswith('free_studio:')
            else buyer_records
        )
        for record in await asyncio.to_thread(reader, paths):
            if record.id == image_id:
                tags = await image_tags(db, image_id)
                record.tags = tags.get(image_id, [])
                return record
    raise HTTPException(404, '图片记录不存在')


def filter_records(
    records: list[ImageRecord],
    filters: ImageFilters,
) -> list[ImageRecord]:
    local_tz = timezone(timedelta(minutes=filters.timezone_offset))
    start = (
        datetime.combine(filters.start_date, time.min, local_tz)
        if filters.start_date
        else None
    )
    end = (
        datetime.combine(filters.end_date, time.max, local_tz)
        if filters.end_date
        else None
    )
    needle = filters.q.strip().casefold()
    filtered = []
    for record in records:
        store_id = record.store_id or '__unassigned__'
        if filters.store_id and store_id != filters.store_id:
            continue
        if filters.source and record.source != filters.source:
            continue
        if (
            filters.review_status
            and record.review_status != filters.review_status
        ):
            continue
        created = parse_timestamp(record.created_at)
        if (start and created < start) or (end and created > end):
            continue
        if not set(filters.tag).issubset(record.tags):
            continue
        if filters.prompt_only and not record.prompt.strip():
            continue
        if filters.favorites_only and not record.favorite:
            continue
        fields = [record.prompt, record.custom_prompt]
        if not filters.prompt_only:
            fields.extend((record.title, record.item_id or '', record.model))
        if needle and needle not in '\n'.join(fields).casefold():
            continue
        filtered.append(record)
    return filtered


def catalog_page(
    records: list[ImageRecord],
    filters: ImageFilters,
    paths: LibraryPaths,
):
    rows = filter_records(records, filters)
    page = rows[filters.offset : filters.offset + filters.limit]
    for record in page:
        fill_file_meta(record, paths)
    stores: dict[str, dict[str, Any]] = {}
    for record in records:
        sid = record.store_id or '__unassigned__'
        item = stores.setdefault(
            sid,
            {
                'id': sid,
                'name': record.store_name,
                'count': 0,
            },
        )
        item['count'] += 1
    return {
        'items': [r.public() for r in page],
        'total': len(rows),
        'limit': filters.limit,
        'offset': filters.offset,
        'stores': sorted(stores.values(), key=lambda s: s['id']),
    }
