"""Select release images and rewrite the confirmed PC and mobile formats."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
import json
from typing import Any
from urllib.parse import urlsplit

from app.taobao_collect.detail import strip_cdn_suffix
from app.taobao_publish.descriptions import (
    DescBackfillRequest,
    pc_image_sources,
    plan_desc_backfill,
)
from app.taobao_publish.fixes import ReleaseImages
from app.taobao_publish.local_images import (
    PictureTransfer,
    PictureUpload,
    picture_url,
    recorded_picture,
)
from app.taobao_publish.models import PictureType
from app.taobao_publish.payload_dto import GoodsState


@dataclass(frozen=True)
class DescriptionInput:
    pc: str | None = None
    mobile: list[Any] | None = None
    pc_pictures: tuple[PictureUpload, ...] = ()


class _ImageTags(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.positions: list[tuple[int, int]] = []
        self.sources: list[str] = []
        self._starts = [0]
        self._starts.extend(i + 1 for i, c in enumerate(text) if c == '\n')
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == 'img':
            line, column = self.getpos()
            start = self._starts[line - 1] + column
            self.positions.append((
                start,
                start + len(self.get_starttag_text()),
            ))
            self.sources.append(
                next(
                    (value or '' for name, value in attrs if name == 'src'), ''
                )
            )


def _detail_image_key(url: str) -> str:
    host = urlsplit(url).hostname or ''
    if host == 'alicdn.com' or host.endswith('.alicdn.com'):
        url = strip_cdn_suffix(url)
    return url.removeprefix('https:').removeprefix('http:')


def _complete_pc_images(
    html: str, editor_html: str, *, same_collection: bool
) -> str:
    existing = _ImageTags(html)
    collected = _ImageTags(editor_html)
    if not same_collection and not (
        {_detail_image_key(url) for url in existing.sources if url}
        & {_detail_image_key(url) for url in collected.sources if url}
    ):
        return html
    anchors: dict[str, list[int]] = {}
    for (start, _), url in zip(
        existing.positions, existing.sources, strict=True
    ):
        anchors.setdefault(_detail_image_key(url), []).append(start)
    insertions: dict[int, list[str]] = {}
    position = existing.positions[-1][1] if existing.positions else len(html)
    for i in range(len(collected.positions) - 1, -1, -1):
        url = collected.sources[i]
        if not url:
            continue
        matches = anchors.get(_detail_image_key(url))
        if matches:
            position = matches.pop()
        else:
            start, end = collected.positions[i]
            insertions.setdefault(position, []).append(editor_html[start:end])
    pieces = []
    start = 0
    for position, tags in sorted(insertions.items()):
        pieces.append(html[start:position])
        pieces.extend(reversed(tags))
        start = position
    return ''.join((*pieces, html[start:]))


def _align_saved_html(html: str, urls: list[str]) -> str:
    """Keep the saved text and matching image markup in the new gallery order."""
    tags = _ImageTags(html)
    markup = {
        _detail_image_key(url): html[start:end]
        for (start, end), url in zip(tags.positions, tags.sources, strict=True)
        if url
    }
    ordered = [
        markup.get(_detail_image_key(url), f'<img src="{escape(url)}">')
        for url in urls
    ]
    parts = []
    offset = 0
    for index, (start, end) in enumerate(tags.positions):
        parts.append(html[offset:start])
        if index < len(ordered):
            parts.append(ordered[index])
        offset = end
    if not tags.positions:
        return html + ''.join(ordered)
    return ''.join([*parts, *ordered[len(tags.positions):], html[offset:]])


def _keep_indices(count: int, config: ReleaseImages) -> range:
    stop = max(0, count - config.footer_remove)
    if config.download_count:
        stop = min(stop, config.header_remove + config.download_count)
    return range(config.header_remove, stop)


def _trim_pc(html: str, config: ReleaseImages) -> str:
    if not (
        config.header_remove or config.footer_remove or config.download_count
    ):
        return html
    positions = _ImageTags(html).positions
    keep = _keep_indices(len(positions), config)
    removed = [span for i, span in enumerate(positions) if i not in keep]
    result = []
    last = 0
    for start, end in removed:
        result.append(html[last:start])
        last = end
    return ''.join((*result, html[last:]))


def _array(value: Any) -> list[Any] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def _editor_html(value: Any) -> str | None:
    if isinstance(value, str) and value.lstrip().startswith('<'):
        return value
    rows = _array(value)
    if not rows:
        return None
    pieces = []
    for row in rows:
        if isinstance(row, str):
            pieces.append(f'<img src="{escape(row)}">')
        elif isinstance(row, Mapping) and row.get('type', 'image') == 'image':
            url = (
                row.get('url')
                or row.get('image')
                or row.get('src')
                or row.get('value')
            )
            if isinstance(url, str) and url:
                pieces.append(f'<img src="{escape(url)}">')
        elif isinstance(row, Mapping):
            text = row.get('text')
            if text is None and row.get('type') == 'text':
                text = row.get('value')
            if isinstance(text, str):
                pieces.append(f'<p>{escape(text)}</p>')
    return ''.join(pieces) if pieces else None


def _mobile_image_paths(rows: list[Any]) -> tuple[str, ...]:
    paths = []
    for i, row in enumerate(rows):
        if isinstance(row, Mapping) and row.get('type') == 'image':
            paths.append(f'[{i}].value')
    return tuple(paths)


def _trim_mobile(rows: list[Any], config: ReleaseImages) -> list[Any]:
    images = [
        i
        for i, row in enumerate(rows)
        if isinstance(row, Mapping) and row.get('type') == 'image'
    ]
    keep = _keep_indices(len(images), config)
    drop = {idx for i, idx in enumerate(images) if i not in keep}
    return [row for i, row in enumerate(rows) if i not in drop]


def description_input(
    state: GoodsState, config: ReleaseImages
) -> DescriptionInput:
    if config.auto_clear_description:
        return DescriptionInput(
            '' if not config.no_pc_pic else None,
            [] if not config.no_app_pic else None,
        )
    seller = state.source_detail.get('seller_listing')
    if not isinstance(seller, Mapping):
        seller = {}
    desc = state.source_detail.get('desc')
    if not isinstance(desc, Mapping):
        desc = {}
    editor_html = _editor_html(state.description)
    pc = (
        getattr(state, 'pcDescription', None)
        or seller.get('desc_html')
        or desc.get('html')
    )
    if (
        desc.get('html_image_list_changed')
        and isinstance(pc, str)
        and pc in (desc.get('html'), seller.get('desc_html'))
    ):
        pc = _align_saved_html(
            pc, [url for url in desc.get('images', []) if isinstance(url, str)]
        )
    if isinstance(pc, str) and editor_html:
        pc = _complete_pc_images(
            pc,
            editor_html,
            same_collection=bool(desc.get('images'))
            or pc in (seller.get('desc_html'), desc.get('html')),
        )
    else:
        pc = pc or editor_html
    raw_mobile = getattr(state, 'wirelessDesc', None)
    if raw_mobile is None:
        raw_mobile = seller.get('wireless_desc') or getattr(
            state,
            'jarAppDescription',
            None,
        )
    mobile = _array(raw_mobile)
    return DescriptionInput(
        _trim_pc(pc, config)
        if isinstance(pc, str) and not config.no_pc_pic
        else None,
        _trim_mobile(mobile, config)
        if mobile is not None and not config.no_app_pic
        else None,
    )


async def rewrite_descriptions(
    description: DescriptionInput,
    item_id: str,
    upload: Callable[[str, PictureType, str], Awaitable[PictureUpload | None]],
    *,
    previous: Sequence[Mapping[str, Any]] = (),
) -> tuple[DescriptionInput | None, tuple[PictureTransfer, ...], tuple[str, ...]]:
    request = DescBackfillRequest(
        item_new_id=item_id,
        pc_description=description.pc,
        jar_app_description=description.mobile,
        mobile_image_paths=_mobile_image_paths(description.mobile)
        if description.mobile is not None
        else None,
    )
    plan = plan_desc_backfill(request)
    if plan.errors:
        return None, (), tuple(f'详情图无效：{issue.path}' for issue in plan.errors)
    pc = pc_image_sources(description.pc) if description.pc is not None else ()
    mobile = [
        (index, row['value'].strip())
        for index, row in enumerate(description.mobile or ())
        if isinstance(row, Mapping) and row.get('type') == 'image'
    ]
    saved = {
        (row['picture_type'], row['source_url']): receipt
        for row in previous if isinstance(row, Mapping)
        and isinstance(row.get('picture_type'), str)
        and isinstance(row.get('source_url'), str)
        and (receipt := recorded_picture(row.get('uploaded'))) is not None
    }
    transfers: list[PictureTransfer] = []
    failures = []
    maps = {}
    for field, picture_type, sources in (
        ('pc_image_urls', PictureType.PC_DESC, [
            (f'pc.img[{index}]', url) for index, url in enumerate(pc)
        ]),
        ('mobile_image_urls', PictureType.MOBILE_DESC, [
            (f'mobile[{index}].value', url) for index, url in mobile
        ]),
    ):
        hosted = {}
        for position, (path, url) in enumerate(sources, 1):
            key = (picture_type.value, url)
            if key not in saved:
                saved[key] = await upload(url, picture_type, item_id)
                if saved[key] is None:
                    failures.append(
                        f'详情图转存失败：{picture_type} {url.split("?", 1)[0]}'
                    )
            target = saved[key]
            transfers.append(PictureTransfer(picture_type, position, path, url, target))
            if target is not None:
                hosted[url] = picture_url(target)
        maps[field] = hosted
    if failures:
        return None, tuple(transfers), tuple(failures)
    plan = plan_desc_backfill(request.model_copy(update=maps))
    ordered = tuple(
        entry.uploaded for entry in transfers
        if entry.picture_type == PictureType.PC_DESC and entry.uploaded is not None
    )
    return DescriptionInput(
        plan.pc_description, deepcopy(plan.jar_app_description), ordered
    ), tuple(transfers), ()
