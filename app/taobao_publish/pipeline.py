"""Pure prechecks and a checkpointable two-phase publish ledger."""

from pydantic import computed_field, model_validator

from app.taobao_publish import descriptions
from app.taobao_publish.descriptions import (
    DescBackfillPlan,
    DescBackfillRequest,
    PublishIssue,
    PublishState,
)
from app.taobao_publish.models import (
    DomainModel,
    ImageAspect,
    MainImageConfig,
    NonBlankText,
    PictureType,
    PublishDraft,
    SkuProp,
    TaoSoftPic,
    VideoProcessingStatus,
    VideoSecurityStatus,
    VideoStatus,
    image_aspect,
)


class PublishValidation(DomainModel):
    errors: tuple[PublishIssue, ...] = ()
    warnings: tuple[PublishIssue, ...] = ()

    @computed_field
    @property
    def ok(self) -> bool:
        return not self.errors


def validate_publish(draft: PublishDraft) -> PublishValidation:
    """Check ordered slots, destination bindings, and any attached video."""
    errors: list[PublishIssue] = []
    warnings: list[PublishIssue] = []
    config = draft.main_images
    if not config.main_1_1:
        errors.append(_issue('main_1_1_missing', 'main_images.main_1_1'))
    if config.is_three_four_image and not config.main_3_4:
        errors.append(_issue('main_3_4_missing', 'main_images.main_3_4'))
    if not config.is_three_four_image and (config.main_3_4 or config.cover_3_4):
        errors.append(_issue('main_3_4_disabled', 'main_images.main_3_4'))
    for kind, images, cover in (
        (PictureType.MAIN_1_1, config.main_1_1, config.cover_1_1),
        (PictureType.MAIN_3_4, config.main_3_4, config.cover_3_4),
    ):
        _check_main_slot(config, kind, images, cover, errors, warnings)
    _check_sku(draft.sku_props, errors)
    if config.video is not None:
        _check_video(config.video, errors)
    return PublishValidation(errors=tuple(errors), warnings=tuple(warnings))


def _issue(code: str, path: str) -> PublishIssue:
    return PublishIssue(code=code, path=path)


def _check_main_slot(
    config: MainImageConfig,
    kind: PictureType,
    images: tuple[TaoSoftPic, ...],
    cover: str | None,
    errors: list[PublishIssue],
    warnings: list[PublishIssue],
) -> None:
    slot = f'main_images.{kind}'
    if cover is not None and (not images or images[0].picture_path != cover):
        errors.append(_issue('cover_out_of_order', slot))

    portrait_slot = kind == PictureType.MAIN_3_4
    seen: set[str] = set()
    square_fallbacks: list[str] = []
    has_portrait = False
    for index, picture in enumerate(images):
        path = f'{slot}[{index}]'
        if picture.picture_path in seen:
            errors.append(_issue('duplicate_main_image', path))
        seen.add(picture.picture_path)
        if picture.picture_type in (
            PictureType.PROTECTED_FOREIGN_MAIN,
            PictureType.PROTECTED_OCCUPIED_MAIN,
        ):
            errors.append(_issue('protected_main_image', path))
            continue
        if picture.picture_type != kind:
            errors.append(_issue('wrong_main_type', path))
            continue
        dimensions = picture.dimensions
        if dimensions is None:
            if portrait_slot:
                errors.append(_issue('main_dimensions_missing', path))
            continue
        aspect = image_aspect(*dimensions, config.ratio_tolerance)
        if portrait_slot and aspect == ImageAspect.SQUARE:
            square_fallbacks.append(path)
        elif aspect == (
            ImageAspect.PORTRAIT if portrait_slot else ImageAspect.SQUARE
        ):
            has_portrait |= portrait_slot
        else:
            errors.append(_issue('wrong_main_ratio', path))

    for path in square_fallbacks:
        if config.allow_square_fallback and not has_portrait:
            warnings.append(_issue('square_fallback_used', path))
        else:
            errors.append(_issue('square_in_main_3_4', path))


def _check_sku(props: tuple[SkuProp, ...], errors: list[PublishIssue]) -> None:
    source_pids: set[str] = set()
    destination_pids: dict[str, str] = {}
    for p_index, prop in enumerate(props):
        path = f'sku_props[{p_index}]'
        if prop.pid in source_pids:
            errors.append(_issue('duplicate_source_pid', path))
        source_pids.add(prop.pid)
        if not prop.is_match or prop.dst_pid is None:
            errors.append(_issue('unmatched_sku_prop', path))
        elif destination_pids.setdefault(prop.dst_pid, prop.pid) != prop.pid:
            errors.append(_issue('destination_pid_conflict', path))

        source_vids: set[str] = set()
        destination_vids: dict[str, str] = {}
        for v_index, value in enumerate(prop.values):
            value_path = f'{path}.values[{v_index}]'
            if value.vid in source_vids:
                errors.append(_issue('source_vid_conflict', value_path))
            source_vids.add(value.vid)
            if not value.is_match or value.dst_vid is None:
                errors.append(_issue('unmatched_sku_value', value_path))
            elif (
                destination_vids.setdefault(value.dst_vid, value.vid)
                != value.vid
            ):
                errors.append(_issue('destination_vid_conflict', value_path))
            if value.image is not None:
                if not prop.has_image:
                    errors.append(_issue('sku_image_not_allowed', value_path))
                if value.image.picture_type not in (
                    PictureType.SKU,
                    PictureType.COLOR,
                ):
                    errors.append(_issue('sku_image_wrong_type', value_path))


def _check_video(video: VideoStatus, errors: list[PublishIssue]) -> None:
    if video.status != VideoProcessingStatus.READY:
        errors.append(_issue('video_not_ready', 'main_images.video.status'))
    if video.has_music_risk is not False:
        code = (
            'video_music_risk'
            if video.has_music_risk
            else 'video_music_risk_unknown'
        )
        errors.append(_issue(code, 'main_images.video.has_music_risk'))
    if video.operate_security_status != VideoSecurityStatus.APPROVED:
        errors.append(
            _issue(
                'video_security_not_approved',
                'main_images.video.operate_security_status',
            )
        )


def plan_desc_backfill(request: DescBackfillRequest) -> DescBackfillPlan:
    """Plan both channels for an already-created item, without submitting."""
    return descriptions.plan_desc_backfill(request)


class PublishCheckpoint(DomainModel):
    """Store this locally to resume backfill without creating another item."""

    state: PublishState = PublishState.DRAFT
    item_new_id: NonBlankText | None = None

    @model_validator(mode='after')
    def _check_item_id(self):
        needs_id = self.state not in (
            PublishState.DRAFT,
            PublishState.PRECHECK_OK,
        )
        if needs_id != (self.item_new_id is not None):
            raise ValueError(
                'item_new_id must be present only after item creation'
            )
        return self


class PublishLedger:
    """The caller records outcomes from its own authorized adapter."""

    def __init__(self, checkpoint: PublishCheckpoint | None = None) -> None:
        self._checkpoint = checkpoint or PublishCheckpoint()

    @property
    def checkpoint(self) -> PublishCheckpoint:
        return self._checkpoint

    @property
    def state(self) -> PublishState:
        return self.checkpoint.state

    @property
    def item_new_id(self) -> str | None:
        return self.checkpoint.item_new_id

    def precheck(self, draft: PublishDraft) -> PublishValidation:
        self._require(PublishState.DRAFT)
        result = validate_publish(draft)
        if result.ok:
            self._checkpoint = PublishCheckpoint(state=PublishState.PRECHECK_OK)
        return result

    def record_item_created(self, item_new_id: str) -> None:
        """Record the ID returned by a successful GoodsAdd."""
        self._require(PublishState.PRECHECK_OK)
        self._checkpoint = PublishCheckpoint(
            state=PublishState.ITEM_CREATED,
            item_new_id=item_new_id,
        )

    def plan_descriptions(
        self, request: DescBackfillRequest
    ) -> DescBackfillPlan:
        self._require(
            PublishState.ITEM_CREATED, PublishState.NEEDS_DESC_BACKFILL
        )
        if request.item_new_id != self.item_new_id:
            raise ValueError('item_new_id must match the created item')
        plan = plan_desc_backfill(request)
        self._set_created_state(plan.state)
        return plan

    def mark_desc_backfill_needed(self) -> None:
        """Record a description upload or GoodsEdit failure; keep the ID."""
        self._require(
            PublishState.ITEM_CREATED,
            PublishState.DESC_REWRITTEN,
            PublishState.NEEDS_DESC_BACKFILL,
        )
        self._set_created_state(PublishState.NEEDS_DESC_BACKFILL)

    def mark_published(self) -> None:
        """Record confirmed GoodsEdit success, not just plan completion."""
        self._require(PublishState.DESC_REWRITTEN)
        self._set_created_state(PublishState.PUBLISHED)

    def _set_created_state(self, state: PublishState) -> None:
        self._checkpoint = PublishCheckpoint(
            state=state, item_new_id=self.item_new_id
        )

    def _require(self, *states: PublishState) -> None:
        if self.state not in states:
            expected = ' or '.join(states)
            raise ValueError(
                f'Requires {expected}; current state is {self.state}'
            )
