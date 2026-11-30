"""Plan description rewrites without assuming a private mobile wire schema."""

from copy import deepcopy
from enum import StrEnum
from html import escape
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

from pydantic import Field, JsonValue, model_validator

from app.taobao_publish.models import DomainModel, NonBlankText


class PublishState(StrEnum):
    DRAFT = 'DRAFT'
    PRECHECK_OK = 'PRECHECK_OK'
    ITEM_CREATED = 'ITEM_CREATED'
    DESC_REWRITTEN = 'DESC_REWRITTEN'
    PUBLISHED = 'PUBLISHED'
    NEEDS_DESC_BACKFILL = 'NEEDS_DESC_BACKFILL'


class PublishIssue(DomainModel):
    code: str
    path: str


_INDEX = r'\[(?:\*|0|[1-9][0-9]{0,8})\]'
_KEY = r'\.[a-zA-Z_][a-zA-Z0-9_-]*'
_PATH = re.compile(rf'{_INDEX}(?:{_INDEX}|{_KEY})*')
_SEGMENT = re.compile(rf'{_INDEX}|{_KEY}')
_OPEN_IMG = re.compile(r'<img(?=[\t\n\f\r />]|$)', re.IGNORECASE)
_PC_ATTRIBUTE = re.compile(
    r"""\s+([^\s=/>]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?"""
)


class DescBackfillRequest(DomainModel):
    item_new_id: NonBlankText = Field(description='ID returned by GoodsAdd.')
    pc_description: str | None = Field(
        default=None, description='PC HTML, or omit if this channel is unused.'
    )
    jar_app_description: list[JsonValue] | None = Field(
        default=None, description='Original ordered mobile description array.'
    )
    mobile_image_paths: tuple[NonBlankText, ...] | None = Field(
        default=None,
        description=(
            'Confirmed mobile image URL paths, e.g. [*].content.url or [0].src. '
            'Required (empty if image-free) when supplying jar_app_description.'
        ),
    )
    pc_image_urls: dict[NonBlankText, NonBlankText] = Field(
        default_factory=dict,
        description='Exact decoded PC img src -> uploaded URL for this item.',
    )
    mobile_image_urls: dict[NonBlankText, NonBlankText] = Field(
        default_factory=dict,
        description='Exact mobile image URL -> uploaded URL for this item.',
    )

    @model_validator(mode='after')
    def _check_rewrite_inputs(self):
        if self.pc_description is None and self.jar_app_description is None:
            raise ValueError('Provide at least one description channel')
        if (
            self.jar_app_description is not None
            and self.mobile_image_paths is None
        ):
            raise ValueError(
                'Confirm mobile_image_paths for jar_app_description'
            )
        if self.jar_app_description is None and (
            self.mobile_image_paths or self.mobile_image_urls
        ):
            raise ValueError('Mobile rewrites require jar_app_description')
        if self.pc_description is None and self.pc_image_urls:
            raise ValueError('PC rewrites require pc_description')
        if self.mobile_image_urls and not self.mobile_image_paths:
            raise ValueError('Mobile URLs require explicit image paths')
        if any(
            len(path) > 256 or not _PATH.fullmatch(path)
            for path in self.mobile_image_paths or ()
        ):
            raise ValueError(
                'Invalid mobile image path; use e.g. [*].content.url'
            )
        for url in (
            *self.pc_image_urls.values(),
            *self.mobile_image_urls.values(),
        ):
            if not _is_image_url(url):
                raise ValueError(
                    'Uploaded URL must be HTTP(S) and have no user info'
                )
        return self


class DescBackfillPlan(DomainModel):
    state: PublishState
    item_new_id: str
    pc_description: str | None = None
    jar_app_description: list[JsonValue] | None = None
    pc_replacements: int = 0
    mobile_replacements: int = 0
    unresolved_pc_image_urls: tuple[str, ...] = ()
    unresolved_mobile_image_urls: tuple[str, ...] = ()
    errors: tuple[PublishIssue, ...] = ()


def _is_image_url(url: str) -> bool:
    if '\\' in url or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url
    ):
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
        return bool(
            parsed.scheme in ('http', 'https', '')
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and port != 0
        )
    except ValueError:
        return False


class _PCImages(HTMLParser):
    """Locate src value spans without reserializing the surrounding HTML."""

    CDATA_CONTENT_ELEMENTS = (
        'script',
        'style',
        'textarea',
        'title',
        'xmp',
        'iframe',
        'noembed',
        'noframes',
    )

    def __init__(self, html: str, urls: dict[str, str]) -> None:
        super().__init__()
        self._html = html
        self._urls = urls
        self._line_starts = [0, *(m.end() for m in re.finditer('\n', html))]
        self._edits: list[tuple[int, int, str]] = []
        self.sources: list[str] = []
        self.missing: dict[str, None] = {}
        self.errors: list[PublishIssue] = []
        self.feed(html)
        if self.cdata_elem is None and _OPEN_IMG.match(self.rawdata):
            self._invalid_src()
        self.close()

    def _invalid_src(self) -> None:
        line, col = self.getpos()
        self.errors.append(
            PublishIssue(
                code='pc_image_src_invalid',
                path=f'pc_description:{line}:{col + 1}',
            )
        )

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag != 'img':
            return
        sources = [
            value.strip() if value else ''
            for name, value in attrs
            if name == 'src'
        ]
        raw_tag = self.get_starttag_text() or ''
        spans = [
            match.span(2)
            for match in _PC_ATTRIBUTE.finditer(raw_tag, pos=4)
            if match[1].lower() == 'src' and match[2] is not None
        ]
        if len(sources) != 1 or not sources[0] or len(spans) != 1:
            self._invalid_src()
            return
        source = sources[0]
        self.sources.append(source)
        replacement = self._urls.get(source)
        if replacement is None:
            self.missing[source] = None
        elif replacement != source:
            start, end = spans[0]
            delimiter = "'" if raw_tag[start] == "'" else '"'
            line, col = self.getpos()
            base = self._line_starts[line - 1] + col
            self._edits.append((
                base + start,
                base + end,
                f'{delimiter}{escape(replacement)}{delimiter}',
            ))

    @property
    def replacements(self) -> int:
        return len(self._edits)

    def rewritten(self) -> str:
        chunks = []
        pos = 0
        for start, end, replacement in self._edits:
            chunks.extend((self._html[pos:start], replacement))
            pos = end
        chunks.append(self._html[pos:])
        return ''.join(chunks)


def pc_image_sources(html: str) -> tuple[str, ...]:
    images = _PCImages(html, {})
    if images.errors:
        raise ValueError(f'无效详情图：{images.errors[0].path}')
    return tuple(images.sources)


def _mobile_matches(
    root: list[JsonValue],
    path: str,
) -> list[tuple[tuple[str | int, ...], JsonValue]]:
    matches: list[tuple[tuple[str | int, ...], JsonValue]] = [((), root)]
    for segment in _SEGMENT.findall(path):
        next_matches = []
        for address, node in matches:
            if segment.startswith('.'):
                key = segment[1:]
                if isinstance(node, dict) and key in node:
                    next_matches.append(((*address, key), node[key]))
            elif isinstance(node, list):
                if segment == '[*]':
                    next_matches.extend(
                        ((*address, i), value) for i, value in enumerate(node)
                    )
                else:
                    index = int(segment[1:-1])
                    if index < len(node):
                        next_matches.append(((*address, index), node[index]))
        matches = next_matches
    return matches


def _replace_mobile(
    root: list[JsonValue], address: tuple[str | int, ...], url: str
) -> None:
    node = root
    for part in address[:-1]:
        node = node[part]
    node[address[-1]] = url


def plan_desc_backfill(request: DescBackfillRequest) -> DescBackfillPlan:
    """Rewrite supplied image references only. This is not an HTML sanitizer."""
    pc = (
        _PCImages(request.pc_description, request.pc_image_urls)
        if request.pc_description is not None
        else None
    )
    errors = list(pc.errors) if pc is not None else []
    mobile = request.jar_app_description
    missing_mobile: dict[str, None] = {}
    mobile_edits: dict[tuple[str | int, ...], str] = {}
    if mobile is not None:
        for index, path in enumerate(request.mobile_image_paths or ()):
            matches = _mobile_matches(mobile, path)
            error_path = f'mobile_image_paths[{index}]'
            if not matches:
                errors.append(
                    PublishIssue(
                        code='mobile_image_path_unresolved', path=error_path
                    )
                )
            for address, value in matches:
                if not isinstance(value, str) or not value.strip():
                    errors.append(
                        PublishIssue(
                            code='mobile_image_url_invalid', path=error_path
                        )
                    )
                    continue
                old_url = value.strip()
                new_url = request.mobile_image_urls.get(old_url)
                if new_url is None:
                    missing_mobile[old_url] = None
                elif new_url != value:
                    mobile_edits[address] = new_url

    if errors or (pc is not None and pc.missing) or missing_mobile:
        return DescBackfillPlan(
            state=PublishState.NEEDS_DESC_BACKFILL,
            item_new_id=request.item_new_id,
            unresolved_pc_image_urls=tuple(pc.missing)
            if pc is not None
            else (),
            unresolved_mobile_image_urls=tuple(missing_mobile),
            errors=tuple(errors),
        )
    if mobile is not None:
        mobile = deepcopy(mobile)
        for address, url in mobile_edits.items():
            _replace_mobile(mobile, address, url)
    return DescBackfillPlan(
        state=PublishState.DESC_REWRITTEN,
        item_new_id=request.item_new_id,
        pc_description=pc.rewritten() if pc is not None else None,
        jar_app_description=mobile,
        pc_replacements=pc.replacements if pc is not None else 0,
        mobile_replacements=len(mobile_edits),
    )
