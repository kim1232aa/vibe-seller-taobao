"""Structured SchemaSpecs, domain rules, and repair diagnostics."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import os
import re
from typing import Any

from app.main_3_4.llm_repair import (
    ArrayLengthRule,
    CustomRule,
    FieldSpec,
    MonotonicTimestampRule,
    RepairAttempt,
    SchemaSpec,
    UniqueFieldRule,
    ValidationErrorCode,
    ValidationIssue,
    parse_timestamp_seconds,
)
from app.video_studio import VideoStudioError
from app.video_studio.schemas import (
    ScriptRepairAttemptOut,
    ScriptValidationIssueOut,
)
from app.video_studio.script_checks import (
    STAGE2_CHECK_KEYS,
    STAGE2_CHECK_LABELS,
    NineCheckItem,
    NineCheckReport,
    ScriptChecksRequest,
    evaluate_script_nine_checks,
    nine_checks_to_validation_issues,
    normalize_stage2_checks,
)

__all__ = [
    'DEFAULT_SCRIPT_REPAIR_ROUNDS',
    'MAX_SCRIPT_REPAIR_ROUNDS',
    'NineCheckItem',
    'NineCheckReport',
    'STAGE2_CHECK_KEYS',
    'STAGE2_CHECK_LABELS',
    'ScriptChecksRequest',
    'build_muse_prompt_schema',
    'build_stage4_unified_schema',
    'build_taobao_storyboard_schema',
    'evaluate_script_nine_checks',
    'nine_checks_to_validation_issues',
    'normalize_stage2_checks',
    'repair_attempt_to_out',
    'resolve_repair_max_rounds',
]

DEFAULT_SCRIPT_REPAIR_ROUNDS = 2
MAX_SCRIPT_REPAIR_ROUNDS = 4

_REPLACEMENT_PHRASE_RE = re.compile(
    r'\b(?:replace\s+the\s+original|replace\s+\.\.\.|preserve\s+from\s+original)\b'
    r'|^\s*replace\b',
    re.IGNORECASE,
)


def resolve_repair_max_rounds(raw: int | None = None) -> int:
    """Resolve bounded repair rounds (default 2, hard ceiling 4)."""
    if raw is None:
        env_val = os.environ.get('VIDEO_STUDIO_SCRIPT_REPAIR_ROUNDS', '').strip()
        if not env_val:
            return DEFAULT_SCRIPT_REPAIR_ROUNDS
        try:
            raw = int(env_val)
        except ValueError as exc:
            raise VideoStudioError(
                'INVALID_REPAIR_ROUNDS',
                f'环境变量 VIDEO_STUDIO_SCRIPT_REPAIR_ROUNDS 非法：{env_val!r}',
                status_code=400,
            ) from exc
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise VideoStudioError(
            'INVALID_REPAIR_ROUNDS',
            'repair_max_rounds 必须为整数',
            status_code=400,
        )
    if raw < 0 or raw > MAX_SCRIPT_REPAIR_ROUNDS:
        raise VideoStudioError(
            'INVALID_REPAIR_ROUNDS',
            f'repair_max_rounds 必须在 0 到 {MAX_SCRIPT_REPAIR_ROUNDS} 之间',
            status_code=400,
        )
    return raw


def build_taobao_storyboard_schema(
    valid_asset_ids: Sequence[str],
    *,
    has_spoken_line: bool = True,
    product_name: str = '',
    selling_points: Sequence[str] = (),
    pain_points: Sequence[str] = (),
    expected_shot_count: int | None = None,
    extra_instructions: str = '',
    enable_nine_checks: bool = True,
) -> SchemaSpec:
    """Build declarative SchemaSpec + rules for Taobao storyboard & voiceover."""
    allowed_assets = set(valid_asset_ids)
    shot_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec(
                'shot_id',
                'str',
                required=True,
                non_empty=True,
                pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,23}$',
                description='唯一镜头 ID，例如 S1、S2',
            ),
            FieldSpec(
                'shot_index',
                'int',
                required=True,
                min_value=1,
                max_value=20,
                description='从 1 开始连续递增的整数序号',
            ),
            FieldSpec(
                'start_sec',
                ('number', 'str'),
                required=True,
                description='镜头开始时间（非负秒数或 MM:SS），必须 >= 上一镜头 end_sec',
            ),
            FieldSpec(
                'end_sec',
                ('number', 'str'),
                required=True,
                description='镜头结束时间（秒数或 MM:SS），必须严格大于 start_sec',
            ),
            FieldSpec(
                'duration_sec',
                'number',
                required=True,
                min_value=0.5,
                max_value=30.0,
                description='镜头时长（0.5~30.0 秒，须与 end_sec - start_sec 一致）',
            ),
            FieldSpec('camera_move', 'str', required=True, non_empty=True),
            FieldSpec('visual_prompt', 'str', required=True, non_empty=True),
            FieldSpec('spoken_line', 'str', required=True, non_empty=False),
            FieldSpec('subtitle_text', 'str', required=True, non_empty=False),
            FieldSpec(
                'image_asset_id',
                'str',
                required=False,
                nullable=True,
                description=f'可选，非空时必须属于 {list(valid_asset_ids)}',
            ),
        ),
    )

    def _check_storyboard_invariants(payload: Any) -> list[ValidationIssue]:
        if not isinstance(payload, dict):
            return []
        shots = payload.get('shots')
        if not isinstance(shots, list):
            return []
        issues: list[ValidationIssue] = []
        for idx, shot in enumerate(shots):
            if not isinstance(shot, dict):
                continue
            sidx = shot.get('shot_index')
            if isinstance(sidx, int) and not isinstance(sidx, bool) and sidx != idx + 1:
                issues.append(
                    ValidationIssue(
                        ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                        f'$.shots[{idx}].shot_index',
                        f'镜头序号必须从 1 连续递增，第 {idx} 项应为 {idx + 1}',
                        expected=str(idx + 1),
                        actual=str(sidx),
                        rule='sequential_shot_index',
                    )
                )
            try:
                start_val = parse_timestamp_seconds(shot.get('start_sec'))
                end_val = parse_timestamp_seconds(shot.get('end_sec'))
            except ValueError:
                start_val, end_val = None, None
            dur_raw = shot.get('duration_sec')
            if (
                start_val is not None
                and end_val is not None
                and end_val > start_val
                and isinstance(dur_raw, int | float)
                and not isinstance(dur_raw, bool)
            ):
                diff = end_val - start_val
                if abs(diff - float(dur_raw)) > 0.5:
                    issues.append(
                        ValidationIssue(
                            ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                            f'$.shots[{idx}].duration_sec',
                            'duration_sec 与 end_sec - start_sec 偏差过大',
                            expected=f'{diff:.2f}',
                            actual=str(dur_raw),
                            rule='duration_matches_timestamps',
                        )
                    )
            aid = shot.get('image_asset_id')
            if isinstance(aid, str) and aid.strip() and aid.strip() not in allowed_assets:
                issues.append(
                    ValidationIssue(
                        ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                        f'$.shots[{idx}].image_asset_id',
                        '引用的图片素材 ID 不在当前项目可用素材列表中',
                        expected=f'one of {list(valid_asset_ids)} or null',
                        actual=repr(aid),
                        rule='valid_image_asset_id',
                    )
                )
        return issues

    def _check_nine_rules(payload: Any) -> list[ValidationIssue]:
        if not enable_nine_checks or not isinstance(payload, dict):
            return []
        report = evaluate_script_nine_checks(
            payload,
            valid_asset_ids=valid_asset_ids,
            has_spoken_line=has_spoken_line,
            product_name=product_name,
            selling_points=selling_points,
            pain_points=pain_points,
            extra_instructions=extra_instructions,
            expected_shot_count=expected_shot_count,
        )
        return nine_checks_to_validation_issues(report)

    rules = [
        UniqueFieldRule('shots', id_field='shot_id', name='unique_shot_id'),
        UniqueFieldRule('shots', id_field='shot_index', name='unique_shot_index'),
        MonotonicTimestampRule(
            'shots',
            start_field='start_sec',
            end_field='end_sec',
            allow_overlap=False,
            require_end_after_start=True,
            min_duration=0.5,
            name='monotonic_shot_timestamps',
        ),
        ArrayLengthRule('shots', min_length=1, max_length=20, name='shots_bounds'),
        CustomRule(
            'storyboard_invariants',
            'shot_index 从 1 连续递增、duration_sec 与时间差一致、image_asset_id 合法',
            _check_storyboard_invariants,
        ),
    ]
    if enable_nine_checks:
        rules.append(
            CustomRule(
                'nine_checks',
                '改写九项自检（镜头数、营销结构、产品迁移、无虚构信息、口播窗口、画面适配、真人口播、声音连续、镜头连贯）',
                _check_nine_rules,
            )
        )

    return SchemaSpec(
        description='淘宝主图短视频分镜与口播适配输出 Schema',
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec('summary', 'str', required=True, non_empty=True, max_length=1000),
            FieldSpec(
                'voiceover_script',
                'str',
                required=True,
                non_empty=has_spoken_line,
                max_length=4000,
            ),
            FieldSpec(
                'shots',
                'list',
                required=True,
                min_length=1,
                max_length=20,
                item_schema=shot_schema,
            ),
        ),
        rules=tuple(rules),
    )


def build_stage4_unified_schema() -> SchemaSpec:
    """Build strict SchemaSpec matching ``ecommerce_stage4_prompt_unified.md``."""
    structure_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec('shot_type', 'str', required=True, non_empty=True),
            FieldSpec('camera_angle', 'str', required=True, non_empty=True),
            FieldSpec('camera_move', 'str', required=True, non_empty=True),
            FieldSpec('composition', 'str', required=True, non_empty=True),
            FieldSpec('subject_position', 'str', required=True, non_empty=True),
            FieldSpec('depth_layers', 'str', required=True, non_empty=True),
            FieldSpec('gaze_direction', 'str', required=True, non_empty=True),
            FieldSpec('negative_space', 'str', required=True, non_empty=True),
        ),
    )
    content_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec('subject', 'str', required=True, non_empty=True),
            FieldSpec(
                'visible_objects',
                'list',
                required=True,
                item_schema=FieldSpec('object', 'str', non_empty=True),
            ),
            FieldSpec('visible_product', 'str', required=True, non_empty=True),
            FieldSpec('environment', 'str', required=True, non_empty=True),
            FieldSpec('lighting_color', 'str', required=True, non_empty=True),
        ),
    )
    reverse_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec(
                'structure',
                'dict',
                required=True,
                nested_schema=structure_schema,
            ),
            FieldSpec(
                'content',
                'dict',
                required=True,
                nested_schema=content_schema,
            ),
            FieldSpec('shot_type', 'str', required=True, non_empty=True),
            FieldSpec('camera_angle', 'str', required=True, non_empty=True),
            FieldSpec('camera_move', 'str', required=True, non_empty=True),
            FieldSpec('composition', 'str', required=True, non_empty=True),
            FieldSpec('pose', 'str', required=True, non_empty=True),
            FieldSpec('action', 'str', required=True, non_empty=True),
            FieldSpec('subject', 'str', required=True, non_empty=True),
            FieldSpec(
                'visible_characters_count',
                'int',
                required=True,
                min_value=0,
                max_value=20,
            ),
            FieldSpec('has_secondary_character', 'bool', required=True),
        ),
    )
    rewritten_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec('final_prompt_en', 'str', required=True, non_empty=True),
            FieldSpec('final_prompt_zh', 'str', required=True, non_empty=True),
            FieldSpec(
                'negative_constraints',
                'list',
                required=True,
                min_length=1,
                item_schema=FieldSpec('constraint', 'str', non_empty=True),
            ),
        ),
    )

    def _check_stage4_rules(payload: Any) -> list[ValidationIssue]:
        if not isinstance(payload, dict):
            return []
        issues: list[ValidationIssue] = []
        rew = payload.get('rewritten_prompt')
        if isinstance(rew, dict):
            final_en = rew.get('final_prompt_en')
            if isinstance(final_en, str) and _REPLACEMENT_PHRASE_RE.search(final_en):
                issues.append(
                    ValidationIssue(
                        ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                        '$.rewritten_prompt.final_prompt_en',
                        '违反 stage4_unified 正向描述规范：禁止出现 Replace... 或 Preserve from original 替换类句式',
                        expected='纯正向肯定句描述画面主体与动作',
                        actual=final_en[:120],
                        rule='no_replacement_phrasing',
                    )
                )
        rev = payload.get('reverse_analysis')
        if isinstance(rev, dict):
            cnt = rev.get('visible_characters_count')
            has_sec = rev.get('has_secondary_character')
            if (
                isinstance(cnt, int)
                and not isinstance(cnt, bool)
                and isinstance(has_sec, bool)
                and (cnt >= 2) != has_sec
            ):
                issues.append(
                    ValidationIssue(
                        ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                        '$.reverse_analysis.has_secondary_character',
                        'has_secondary_character 须与 visible_characters_count >= 2 保持一致',
                        expected=str(cnt >= 2),
                        actual=str(has_sec),
                        rule='secondary_character_consistency',
                    )
                )
        return issues

    return SchemaSpec(
        description='Stage4 参考帧视觉反推与提示词迁移标准输出 Schema',
        root_type='object',
        allow_additional_fields=False,
        fields=(
            FieldSpec(
                'reverse_analysis',
                'dict',
                required=True,
                nested_schema=reverse_schema,
            ),
            FieldSpec(
                'rewritten_prompt',
                'dict',
                required=True,
                nested_schema=rewritten_schema,
            ),
        ),
        rules=(
            CustomRule(
                'stage4_unified_rules',
                'final_prompt_en 禁止替换类负向句式，且角色数量字段自洽',
                _check_stage4_rules,
            ),
        ),
    )


def build_muse_prompt_schema(
    valid_asset_ids: Sequence[str],
    *,
    has_spoken_line: bool = True,
) -> SchemaSpec:
    """Build SchemaSpec for ``muse_9image_reverse`` & ``muse_shot_locked_dialogue``."""
    del valid_asset_ids
    shot_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec('shot_id', 'str', required=True, non_empty=True),
            FieldSpec('shot_index', 'int', required=True, min_value=1, max_value=20),
            FieldSpec('start_sec', ('number', 'str'), required=True),
            FieldSpec('end_sec', ('number', 'str'), required=True),
            FieldSpec('duration_sec', 'number', required=True, min_value=0.5, max_value=30.0),
            FieldSpec('camera_move', 'str', required=True, non_empty=True),
            FieldSpec('visual_prompt', 'str', required=True, non_empty=True),
            FieldSpec('spoken_line', 'str', required=True, non_empty=False),
            FieldSpec('subtitle_text', 'str', required=True, non_empty=False),
        ),
    )
    segment_schema = SchemaSpec(
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec('segment_index', 'int', required=True, min_value=1, max_value=3),
            FieldSpec('visualAnchors', 'str', required=True, non_empty=True),
            FieldSpec('spokenTextZh', 'str', required=False, nullable=True),
            FieldSpec('spokenTextEn', 'str', required=False, nullable=True),
            FieldSpec(
                'shots',
                'list',
                required=True,
                min_length=1,
                max_length=10,
                item_schema=shot_schema,
            ),
        ),
    )

    def _check_muse_rules(payload: Any) -> list[ValidationIssue]:
        if not isinstance(payload, dict):
            return []
        issues: list[ValidationIssue] = []
        segs = payload.get('segments')
        if not isinstance(segs, list):
            return []
        if has_spoken_line:
            any_spoken = False
            for seg in segs:
                if not isinstance(seg, dict):
                    continue
                if str(seg.get('spokenTextZh') or '').strip():
                    any_spoken = True
                    break
                for sh in seg.get('shots') or ():
                    if isinstance(sh, dict) and str(sh.get('spoken_line') or '').strip():
                        any_spoken = True
                        break
            if not any_spoken:
                issues.append(
                    ValidationIssue(
                        ValidationErrorCode.BUSINESS_RULE_VIOLATION,
                        '$.segments',
                        '有口播模式下至少应包含一段 spokenTextZh 或镜头 spoken_line',
                        expected='至少一句非空口播台词',
                        actual='全部口播为空',
                        rule='muse_spoken_required',
                    )
                )
        return issues

    return SchemaSpec(
        description='Muse 三段式视觉反推与锁定对白执行 Schema',
        root_type='object',
        allow_additional_fields=True,
        fields=(
            FieldSpec('storyline', 'str', required=True, non_empty=True, max_length=2000),
            FieldSpec('voiceLock', 'str', required=True, non_empty=True, max_length=1200),
            FieldSpec('imageAnalyses', 'list', required=True, min_length=1, max_length=12),
            FieldSpec(
                'segments',
                'list',
                required=True,
                min_length=1,
                max_length=3,
                item_schema=segment_schema,
            ),
        ),
        rules=(
            CustomRule(
                'muse_spoken_consistency',
                '有口播模式须包含有效口播台词',
                _check_muse_rules,
            ),
        ),
    )


def repair_attempt_to_out(attempt: RepairAttempt) -> ScriptRepairAttemptOut:
    """Convert ``llm_repair.RepairAttempt`` into persisted schema model."""
    val = attempt.validation
    issues = (
        [
            ScriptValidationIssueOut(
                code=i.code.value,
                path=i.path,
                message=i.message,
                expected=i.expected,
                actual=i.actual,
                rule=i.rule,
            )
            for i in val.issues
        ]
        if val is not None
        else []
    )
    return ScriptRepairAttemptOut(
        attempt=attempt.attempt,
        round_index=attempt.round_index,
        kind=attempt.kind,
        ok=bool(val.ok) if val is not None else False,
        is_refusal=bool(val.is_refusal) if val is not None else False,
        issues=issues,
        model_error=attempt.model_error,
        duration_ms=round(attempt.duration_ms, 2),
        prompt=attempt.prompt,
        raw_output=attempt.raw_output,
        recorded_at=datetime.now(UTC).isoformat(),
    )
