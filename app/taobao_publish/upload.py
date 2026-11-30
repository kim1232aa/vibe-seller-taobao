"""Taobao image prepare/POST/parse, with caller-owned routes and login state."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from random import Random, SystemRandom
from types import MappingProxyType
from typing import Generic, Protocol, TypeVar
from urllib.parse import urlsplit

import aiohttp

PictureResult = TypeVar('PictureResult')
PictureResult_co = TypeVar('PictureResult_co', covariant=True)


class ImageRoute(IntEnum):
    RANDOM = 0
    REGULAR = 1
    BATCH = 2
    MEDIA = 3
    WANGPU_DECORATION = 4


def route_order(
    route: ImageRoute,
    *,
    rng: Random | None = None,
) -> tuple[ImageRoute, ...]:
    """An explicit route pins the attempt; random visits each direct route once.

    The fallback order is local policy: the report does not establish the
    original application's fallback conditions or order.
    """
    if route != ImageRoute.RANDOM:
        return (route,)
    direct = [choice for choice in ImageRoute if choice != ImageRoute.RANDOM]
    (rng if rng is not None else SystemRandom()).shuffle(direct)
    return tuple(direct)


@dataclass(frozen=True)
class ImageEndpoint:
    prepare_url: str | None = field(default=None, repr=False)
    upload_origins: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ImageEndpointConfig:
    routes: Mapping[ImageRoute, ImageEndpoint] = field(default_factory=dict)


# Route endpoints recovered from a shipping publisher build. Only the routes
# with an observed URL are listed; the rest stay unconfigured so callers get a
# CONFIGURE attempt instead of a guessed endpoint.
#
# REGULAR: the stream-upload endpoint and its query are the ones that build
# posts to, and the ones this project already uses for page-context uploads.
# Mapping it to route 1 is inferred from the reference route name.
# WANGPU_DECORATION: one hardcoded storefront endpoint. Its template/form/domain
# ids are constants of the observed build and may differ per shop, and its field
# is an 800x800 scene image, not a 3:4 main image.
# BATCH and MEDIA: the reference build only names these routes; no URL was
# recovered, so none is invented here.
STREAM_UPLOAD_PREPARE_URL = (
    'https://stream-upload.taobao.com/api/upload.api'
    '?_input_charset=utf-8&appkey=tu&folderId=0'
    '&picCompress=false&watermark=false'
)

WANGPU_DECORATION_PREPARE_URL = (
    'https://sale.taobao.com/dpss/yinhe/upload/uploadImgNew.do'
    '?templateId=60883&fieldKey=sc_item_img_800_800_scene'
    '&formDefId=2624410&domainId=777335784595'
    '&domainType=1001&bizId=5&bizType=22'
)

EVIDENCED_ROUTE_ENDPOINTS: Mapping[ImageRoute, ImageEndpoint] = (
    MappingProxyType({
        ImageRoute.REGULAR: ImageEndpoint(
            STREAM_UPLOAD_PREPARE_URL,
            frozenset({'https://stream-upload.taobao.com'}),
        ),
        ImageRoute.WANGPU_DECORATION: ImageEndpoint(
            WANGPU_DECORATION_PREPARE_URL,
            frozenset({'https://sale.taobao.com'}),
        ),
    })
)


def default_endpoints() -> ImageEndpointConfig:
    """An endpoint table holding only routes whose URL was observed."""
    return ImageEndpointConfig(dict(EVIDENCED_ROUTE_ENDPOINTS))


@dataclass(frozen=True)
class ImageFile:
    filename: str
    data: bytes = field(repr=False)
    content_type: str | None = None


@dataclass(frozen=True)
class ImageUploadRequest:
    files: tuple[ImageFile, ...]
    # An M6 PictureType is a StrEnum and can be passed through unchanged.
    picture_type: str | None = None
    pic_upload_path: str | int | None = None
    item_id: str | int | None = None

    def __post_init__(self) -> None:
        if not self.files or any(
            not f.filename or not f.data for f in self.files
        ):
            raise ValueError('Provide at least one named, nonempty image')


@dataclass(frozen=True)
class PreparedImageUpload:
    """Normalized Url, BytesFieldName and scalar fields from BodyModel."""

    url: str = field(repr=False)
    bytes_field_name: str
    fields: Mapping[str, str | int] = field(default_factory=dict, repr=False)


class ImageRouteRejected(Exception):
    """Adapter confirms no images were stored; falling back is safe."""


class ImageWire(Protocol[PictureResult_co]):
    """Use the caller's authorized session and verified route-specific codecs."""

    async def prepare(
        self,
        route: ImageRoute,
        endpoint: str,
        request: ImageUploadRequest,
    ) -> PreparedImageUpload: ...

    async def parse_result(
        self,
        route: ImageRoute,
        response: aiohttp.ClientResponse,
        request: ImageUploadRequest,
    ) -> PictureResult_co:
        """Return verified picture-space references in input order.

        Raise ImageRouteRejected only on a confirmed zero-write rejection.
        For an unknown outcome or partial batch, do not classify as rejected.
        """
        ...


class ImageStage(StrEnum):
    CONFIGURE = 'configure'
    PREPARE = 'prepare'
    MULTIPART = 'multipart'
    PARSE = 'parse'
    COMPLETE = 'complete'


@dataclass(frozen=True)
class ImageRouteAttempt:
    route: ImageRoute
    stage: ImageStage
    error: str | None = None


@dataclass(frozen=True)
class ImageUploadResult(Generic[PictureResult]):
    value: PictureResult
    attempts: tuple[ImageRouteAttempt, ...]


class ImageUploadError(Exception):
    def __init__(self, attempts: list[ImageRouteAttempt]) -> None:
        self.attempts = tuple(attempts)
        super().__init__(
            '; '.join(
                f'{attempt.route.name}: {attempt.stage}: {attempt.error}'
                for attempt in self.attempts
            )
        )


def http_origin(url: str) -> tuple[str, str, int]:
    """Accept only absolute HTTP(S) transport URLs without credentials."""
    if '\\' in url or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError('Invalid upload URL')
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ('http', 'https')
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or parsed.port == 0
    ):
        raise ValueError('Expected an absolute HTTP(S) upload URL')
    return (
        parsed.scheme,
        parsed.hostname,
        parsed.port or (443 if parsed.scheme == 'https' else 80),
    )


def _multipart(
    request: ImageUploadRequest,
    prepared: PreparedImageUpload,
) -> aiohttp.FormData:
    fields = dict(prepared.fields)
    for key, value in (
        ('folderid', request.pic_upload_path),
        ('item_id', request.item_id),
    ):
        if value is not None:
            if str(fields.setdefault(key, value)) != str(value):
                raise ValueError(f'Prepare changed the requested {key}')
    if (
        not prepared.bytes_field_name.strip()
        or prepared.bytes_field_name in fields
    ):
        raise ValueError('Missing or conflicting BytesFieldName')
    form = aiohttp.FormData()
    for key, value in fields.items():
        form.add_field(key, str(value))
    for image in request.files:
        form.add_field(
            prepared.bytes_field_name,
            image.data,
            filename=image.filename,
            content_type=image.content_type,
        )
    return form


async def upload_images(
    request: ImageUploadRequest,
    *,
    endpoints: ImageEndpointConfig,
    wire: ImageWire[PictureResult],
    session: aiohttp.ClientSession,
    route: ImageRoute = ImageRoute.RANDOM,
    rng: Random | None = None,
) -> ImageUploadResult[PictureResult]:
    attempts = []
    for candidate in route_order(route, rng=rng):
        endpoint = endpoints.routes.get(candidate)
        if (
            endpoint is None
            or not endpoint.prepare_url
            or not endpoint.upload_origins
        ):
            attempts.append(
                ImageRouteAttempt(
                    candidate,
                    ImageStage.CONFIGURE,
                    'configure prepare_url and upload_origins for this route',
                )
            )
            continue
        stage = ImageStage.CONFIGURE
        try:
            http_origin(endpoint.prepare_url)
            origins = {http_origin(url) for url in endpoint.upload_origins}
            stage = ImageStage.PREPARE
            prepared = await wire.prepare(
                candidate, endpoint.prepare_url, request
            )
            if http_origin(prepared.url) not in origins:
                raise ValueError(
                    'Prepared Url is outside the configured origins'
                )
            form = _multipart(request, prepared)
            stage = ImageStage.MULTIPART
            async with session.post(
                prepared.url,
                data=form,
                allow_redirects=False,
            ) as response:
                stage = ImageStage.PARSE
                value = await wire.parse_result(candidate, response, request)
                if not 200 <= response.status < 300:
                    raise ValueError('Image POST did not return success')
        except ImageRouteRejected:
            attempts.append(
                ImageRouteAttempt(candidate, stage, 'route rejected')
            )
        except (aiohttp.ClientError, OSError, ValueError):
            # Never surface signed URLs or wire exception text in the ledger.
            attempts.append(ImageRouteAttempt(candidate, stage, 'stage failed'))
            if stage in (ImageStage.MULTIPART, ImageStage.PARSE):
                # This POST may have written images even though we saw no result.
                break
        else:
            attempts.append(ImageRouteAttempt(candidate, ImageStage.COMPLETE))
            return ImageUploadResult(value, tuple(attempts))
    raise ImageUploadError(attempts)
