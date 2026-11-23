"""Publish-domain inputs, not Taobao request or response schemas."""

from enum import StrEnum
import re
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

NonBlankText = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)
]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
PixelDimension = Annotated[int, Field(strict=True, gt=0, le=999_999_999)]
AspectTolerance = Annotated[float, Field(ge=0, lt=0.125)]
# Local tolerance in absolute width/height units, not a marketplace rule.
DEFAULT_ASPECT_TOLERANCE = 0.04
_PIXEL_RE = re.compile(r'([0-9]{1,9})\s*[xX×]\s*([0-9]{1,9})')


class DomainModel(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class PictureType(StrEnum):
    MAIN_1_1 = 'main_1_1'
    MAIN_3_4 = 'main_3_4'
    PC_DESC = 'pc_desc'
    MOBILE_DESC = 'mobile_desc'
    SKU = 'sku'
    COLOR = 'color'
    PROTECTED_FOREIGN_MAIN = 'protected_foreign_main'
    PROTECTED_OCCUPIED_MAIN = 'protected_occupied_main'


class ImageAspect(StrEnum):
    SQUARE = '1:1'
    PORTRAIT = '3:4'
    OTHER = 'other'


def image_aspect(width: int, height: int, tolerance: float) -> ImageAspect:
    """Classify measured dimensions, with a non-overlapping tolerance."""
    ratio = width / height
    for aspect, target in (
        (ImageAspect.SQUARE, 1),
        (ImageAspect.PORTRAIT, 0.75),
    ):
        if target - tolerance <= ratio <= target + tolerance:
            return aspect
    return ImageAspect.OTHER


class TaoSoftPic(DomainModel):
    """A typed picture-space reference, with optional measured dimensions."""

    picture_type: PictureType
    picture_path: NonBlankText
    picture_id: NonBlankText | None = None
    picture_category_id: NonBlankText | None = None
    pixel: NonBlankText | None = Field(
        default=None, description='Picture-space dimensions, e.g. 750x1000.'
    )
    width: PixelDimension | None = None
    height: PixelDimension | None = None
    title: str | None = None
    name: str | None = None
    md5: NonBlankText | None = None
    referenced: StrictBool | None = None

    @model_validator(mode='after')
    def _validate_dimensions(self):
        if (self.width is None) != (self.height is None):
            raise ValueError('Provide width and height together')
        dimensions = self.dimensions
        if dimensions is not None and min(dimensions) <= 0:
            raise ValueError('Picture dimensions must be positive')
        if self.pixel is not None and self.width is not None:
            if dimensions != (self.width, self.height):
                raise ValueError('pixel conflicts with width and height')
        return self

    @property
    def dimensions(self) -> tuple[int, int] | None:
        if self.pixel is not None:
            match = _PIXEL_RE.fullmatch(self.pixel)
            if match is None:
                raise ValueError('pixel must be WIDTHxHEIGHT')
            return int(match[1]), int(match[2])
        if self.width is not None and self.height is not None:
            return self.width, self.height
        return None


class SkuPropValue(DomainModel):
    """A Vid in its parent Pid; an image is bound here, not to a SKU row."""

    vid: NonBlankText
    dst_vid: NonBlankText | None = None
    name: NonBlankText | None = None
    dst_name: NonBlankText | None = None
    is_match: StrictBool = False
    image: TaoSoftPic | None = None


class SkuProp(DomainModel):
    pid: NonBlankText
    dst_pid: NonBlankText | None = None
    name: NonBlankText | None = None
    dst_name: NonBlankText | None = None
    is_match: StrictBool = False
    has_image: StrictBool = False
    values: tuple[SkuPropValue, ...] = Field(min_length=1)


class VideoUploadPolicy(DomainModel):
    """Upload settings supplied by an adapter; never executes a transfer."""

    slice_size: PositiveInt
    slice_num: PositiveInt
    concurrent_slice_num: PositiveInt
    slice_retry_count: Annotated[int, Field(strict=True, ge=0)]
    support_second_transfer: StrictBool = False
    syn_compute_md5: StrictBool = False


class VideoProcessingStatus(StrEnum):
    PENDING = 'pending'
    PROCESSING = 'processing'
    READY = 'ready'
    FAILED = 'failed'
    UNKNOWN = 'unknown'


class VideoSecurityStatus(StrEnum):
    APPROVED = 'approved'
    PENDING = 'pending'
    REJECTED = 'rejected'
    UNKNOWN = 'unknown'


class VideoStatus(DomainModel):
    """An adapter maps provider status to these local enums explicitly."""

    status: VideoProcessingStatus = VideoProcessingStatus.UNKNOWN
    aspect_ratio: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description='Width divided by height; independent of main-image slots.',
    )
    has_music_risk: StrictBool | None = None
    operate_security_status: VideoSecurityStatus = VideoSecurityStatus.UNKNOWN


class MainImageConfig(DomainModel):
    """Separate ordered square and portrait upload slots."""

    main_1_1: tuple[TaoSoftPic, ...] = Field(
        description='Ordered square pictures; the first is the cover.'
    )
    main_3_4: tuple[TaoSoftPic, ...] = ()
    cover_1_1: NonBlankText | None = None
    cover_3_4: NonBlankText | None = None
    is_three_four_image: StrictBool = False
    allow_square_fallback: StrictBool = Field(
        default=False, description='Opt in to a diagnosed 1:1 fallback only.'
    )
    ratio_tolerance: AspectTolerance = DEFAULT_ASPECT_TOLERANCE
    video: VideoStatus | None = None


class PublishDraft(DomainModel):
    main_images: MainImageConfig
    sku_props: tuple[SkuProp, ...] = ()
