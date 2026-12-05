"""Fixed Chinese table schemas and cross-table time/reference invariants."""

from __future__ import annotations

import re
from typing import Any

from app.main_3_4.llm_repair import (
    CustomRule,
    FieldSpec,
    SchemaSpec,
    ValidationErrorCode,
    ValidationIssue,
    parse_timestamp_seconds,
)

BASE_FIELDS = tuple([
    '主要语言',
    '视频比例',
    '视频类型',
    '内容类型',
    '视频风格',
    '使用环境',
    '视频总时长',
    '人物构成',
    '角色1特征',
    '其他角色特征',
    '整体基调',
    '讲话方式',
    '语速',
    '情绪变化',
    '画面色调',
    '光线风格',
    '拍摄质感',
    '背景音乐',
    '人声方式',
    '环境声',
    '音效',
])
SENTENCE_COLUMNS = tuple([
    '句子编号',
    '开始时间',
    '结束时间',
    '持续时间',
    '对应镜头编号',
    '声音事件编号',
    '声音类型',
    '说话人/声音来源',
    '声音ID',
    '语言识别',
    '原始台词',
    '中文翻译',
    '台词功能',
    '营销结构标签',
    '说话方式',
    '声音情绪',
    '情绪强度',
    '语速节奏',
    '停顿与重音',
    '对应画面主体',
    '对应动作状态',
    '口播关键词',
    '声音连续性备注',
])
SHOT_COLUMNS = tuple([
    '镜头编号',
    '开始时间',
    '结束时间',
    '持续时间',
    '场景编号',
    '场景标题',
    '镜头标题',
    '画面详细描述',
    '地点与环境',
    '人物描述',
    '情绪状态',
    '动作与走位',
    '产品描述',
    '屏幕文字与图形',
    '对应句子编号',
])
SCRIPT_COLUMNS = tuple([
    '镜头编号',
    '来源镜头',
    '来源句子',
    '镜头核心内容',
    '起始状态',
    '动作过程',
    '结束状态',
    '场景与环境',
    '人物',
    '情绪变化',
    '产品状态',
    '口型是否可见提示',
    '讲话模式提示',
    '景别与角度',
    '运镜',
    '画面构图',
    '光线与色彩',
    '背景音乐',
    '音效',
    '环境声',
    '转场方式',
    '前后衔接',
    '参考帧时间戳秒数',
    '产品画面位置',
    '参考帧角色分类',
    '参考帧生图指导要求',
    '参考帧重绘风险备注',
    '是否必须换脸换商品',
])
VISUAL_COLUMNS = tuple([
    '镜头编号',
    '开始时间',
    '结束时间',
    '持续时间',
    '来源镜头',
    '原镜头功能',
    '改写后镜头功能',
    '场景与环境',
    '人物',
    '改写后动作',
    '产品状态',
    '情绪变化',
    '景别与角度',
    '运镜',
    '画面构图',
    '光线与色彩',
    '转场方式',
    '前后衔接',
    '改写说明',
])
AUDIO_COLUMNS = tuple([
    '镜头编号',
    '改写后英文口播',
    '中文翻译',
    '声音类型',
    '谁说话',
    '声音身份',
    '画内画外',
    '是否需要口型',
    '是否口型同步',
    '声音营销功能',
    '情绪',
    '强度',
    '语速',
    '停顿和重音',
    '声音连续关系',
])
STAGE1_TABLES = {
    '基础设定': ('分类', '字段', '内容'),
    '逐句脚本': SENTENCE_COLUMNS,
    '真实镜头': SHOT_COLUMNS,
    '镜头整理': SCRIPT_COLUMNS,
}
STAGE2_TABLES = {'视轨': VISUAL_COLUMNS, '听轨': AUDIO_COLUMNS}
_TIME_RE = r'^\d{2,}:[0-5]\d\.\d{3}$'
_EMPTY = {'', '无', '无台词', '无口播'}
_NON_SPEECH = {'BGM音乐', '产品音效', '操作音效', '环境声音', '静音'}


def issue(path: str, message: str, rule: str) -> ValidationIssue:
    return ValidationIssue(
        ValidationErrorCode.BUSINESS_RULE_VIOLATION,
        path,
        message,
        rule=rule,
    )


def rows(payload: Any, key: str) -> list[dict[str, Any]]:
    value = payload.get(key) if isinstance(payload, dict) else None
    return (
        [row for row in value if isinstance(row, dict)]
        if isinstance(
            value,
            list,
        )
        else []
    )


def has_line(value: Any) -> bool:
    return isinstance(value, str) and value.strip() not in _EMPTY


def _time(row: dict, key: str) -> float | None:
    value = row.get(key)
    if not isinstance(value, str) or re.fullmatch(_TIME_RE, value) is None:
        return None
    return parse_timestamp_seconds(value)


def shot_references(value: Any) -> set[str]:
    if not isinstance(value, str) or value in _EMPTY:
        return set()
    normalized = value.replace('～', '-').replace('~', '-').replace('至', '-')
    found: set[str] = set()
    for match in re.finditer(r'镜头(\d+)(?:-镜头?(\d+)|-(\d+))?', normalized):
        first = int(match[1])
        last = int(match[2] or match[3] or match[1])
        if 1 <= first <= last <= 9:
            found.update(f'镜头{i}' for i in range(first, last + 1))
        else:
            found.add('invalid')
    return found


def sentence_references(value: Any) -> set[str]:
    if not isinstance(value, str) or value in _EMPTY:
        return set()
    found: set[str] = set()
    for match in re.finditer(r'S(\d+)(?:\s*[-~～至]\s*S?(\d+))?', value):
        first, last = int(match[1]), int(match[2] or match[1])
        if 1 <= first <= last <= 500:
            found.update(f'S{i:02d}' for i in range(first, last + 1))
        else:
            found.add('invalid')
    return found


def speech_for_shot(payload: dict, shot_id: str) -> bool:
    if not isinstance(shot_id, str):
        return False
    return any(
        shot_id in shot_references(row.get('对应镜头编号'))
        and has_line(row.get('原始台词'))
        and str(row.get('声音类型')) not in _NON_SPEECH
        for row in rows(payload, '逐句脚本')
    )


def _row_schema(columns: tuple[str, ...]) -> SchemaSpec:
    timed = {'开始时间', '结束时间', '持续时间', '参考帧时间戳秒数'}
    return SchemaSpec(
        fields=tuple(
            FieldSpec(
                col,
                'str',
                non_empty=True,
                pattern=_TIME_RE if col in timed else None,
            )
            for col in columns
        ),
        allow_additional_fields=False,
    )


def _table(key: str, columns: tuple[str, ...], limit: int) -> FieldSpec:
    return FieldSpec(
        key,
        'list',
        min_length=1,
        max_length=limit,
        item_schema=_row_schema(columns),
    )


def _timing_issues(
    table: list[dict],
    key: str,
    duration: float,
    *,
    allow_overlap: bool = False,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    previous_start, previous_end = -1.0, 0.0
    for idx, row in enumerate(table):
        path = f'$.{key}[{idx}]'
        start, end, dur = (
            _time(row, col)
            for col in (
                '开始时间',
                '结束时间',
                '持续时间',
            )
        )
        if start is None or end is None or dur is None:
            continue
        if start < 0 or end <= start or end > duration + 0.001:
            issues.append(
                issue(
                    path, '时间必须位于媒体时长内且结束大于开始', 'time_bounds'
                )
            )
        if abs(end - start - dur) > 0.002:
            issues.append(
                issue(
                    f'{path}.持续时间',
                    '持续时间必须等于结束减开始',
                    'duration_matches',
                )
            )
        if start < previous_start or (
            not allow_overlap and start < previous_end - 0.001
        ):
            issues.append(
                issue(
                    f'{path}.开始时间',
                    '时间顺序倒退或镜头重叠',
                    'monotonic_time',
                )
            )
        previous_start, previous_end = start, max(previous_end, end)
    return issues


def _coverage_issues(
    shots: list[dict], duration: float
) -> list[ValidationIssue]:
    previous = 0.0
    for shot in shots:
        start, end = _time(shot, '开始时间'), _time(shot, '结束时间')
        if start is None or end is None:
            return []
        if abs(start - previous) > 0.05:
            return [
                issue(
                    '$.真实镜头',
                    '镜头时间必须从片头连续覆盖全片',
                    'whole_video_coverage',
                )
            ]
        previous = end
    if abs(previous - duration) > 0.05:
        return [
            issue(
                '$.真实镜头',
                '镜头时间必须完整覆盖到片尾',
                'whole_video_coverage',
            )
        ]
    return []


def _sentence_time_issues(
    sentences: list[dict],
    shots: list[dict],
) -> list[ValidationIssue]:
    errors = []
    for idx, sentence in enumerate(sentences):
        start, end = _time(sentence, '开始时间'), _time(sentence, '结束时间')
        if start is None or end is None:
            continue
        refs = shot_references(sentence.get('对应镜头编号'))
        overlapping = set()
        for shot in shots:
            shot_start, shot_end = (
                _time(shot, '开始时间'),
                _time(shot, '结束时间'),
            )
            if shot_start is None or shot_end is None:
                continue
            shot_id = shot.get('镜头编号')
            if isinstance(shot_id, str) and max(start, shot_start) < min(
                end, shot_end
            ):
                overlapping.add(shot_id)
        if refs and refs != overlapping:
            errors.append(
                issue(
                    f'$.逐句脚本[{idx}].对应镜头编号',
                    '绑定镜头必须与声音实际时间重叠',
                    'sentence_shot_time',
                )
            )
    return errors


def _stage1_rules(
    payload: Any,
    duration: float,
    has_speech: bool,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    shots, scripts = rows(payload, '真实镜头'), rows(payload, '镜头整理')
    sentences = rows(payload, '逐句脚本')
    if not 1 <= len(shots) <= 9:
        issues.append(issue('$.真实镜头', '全片镜头数必须为 1~9', 'shot_count'))
    ids = [f'镜头{i + 1}' for i in range(len(shots))]
    for key, table in (('真实镜头', shots), ('镜头整理', scripts)):
        if [row.get('镜头编号') for row in table] != ids:
            issues.append(
                issue(
                    f'$.{key}', '两张镜头表必须按镜头1~9对齐', 'shot_alignment'
                )
            )
    issues += _timing_issues(shots, '真实镜头', duration)
    issues += _coverage_issues(shots, duration)
    issues += _sentence_time_issues(sentences, shots)
    issues += _timing_issues(
        sentences,
        '逐句脚本',
        duration,
        allow_overlap=True,
    )
    sentence_ids = [row.get('句子编号') for row in sentences]
    if sentence_ids != [f'S{i + 1:02d}' for i in range(len(sentences))]:
        issues.append(
            issue('$.逐句脚本', '句子编号须从S01连续递增且唯一', 'sentence_ids')
        )
    for idx, row in enumerate(sentences):
        refs = shot_references(row.get('对应镜头编号'))
        if not refs.issubset(set(ids)) or (
            row.get('对应镜头编号') != '无' and not refs
        ):
            issues.append(
                issue(
                    f'$.逐句脚本[{idx}].对应镜头编号',
                    '引用了不存在的镜头',
                    'shot_reference',
                )
            )
        if (
            has_line(row.get('原始台词'))
            and str(row.get('声音类型')) not in _NON_SPEECH
        ):
            if not has_line(row.get('中文翻译')) or not refs:
                issues.append(
                    issue(
                        f'$.逐句脚本[{idx}]',
                        '人声必须翻译并绑定镜头',
                        'voiceover_required',
                    )
                )
    if has_speech and not any(speech_for_shot(payload, sid) for sid in ids):
        issues.append(
            issue(
                '$.逐句脚本',
                '转写存在人声，不得填成无台词',
                'voiceover_required',
            )
        )
    for idx, row in enumerate(scripts):
        path = f'$.镜头整理[{idx}]'
        if idx >= len(shots):
            continue
        shot = shots[idx]
        ts = _time(row, '参考帧时间戳秒数')
        start, end = _time(shot, '开始时间'), _time(shot, '结束时间')
        if ts is not None and start is not None and end is not None:
            if not start <= ts < end or ts >= duration:
                issues.append(
                    issue(
                        f'{path}.参考帧时间戳秒数',
                        '参考帧必须在本镜头内且小于片尾',
                        'frame_bounds',
                    )
                )
        if row.get('来源镜头') != shot.get('镜头编号'):
            issues.append(
                issue(f'{path}.来源镜头', '来源镜头必须对齐', 'shot_reference')
            )
        for field, source in (
            ('来源句子', row),
            ('对应句子编号', shot),
        ):
            refs = sentence_references(source.get(field))
            if not refs.issubset({
                sid for sid in sentence_ids if isinstance(sid, str)
            }) or (source.get(field) != '无' and not refs):
                issues.append(
                    issue(
                        path, f'{field}引用了不存在的句子', 'sentence_reference'
                    )
                )
    base = rows(payload, '基础设定')
    fields = [row.get('字段') for row in base]
    if fields != list(BASE_FIELDS):
        issues.append(
            issue(
                '$.基础设定',
                '基础设定21个字段须完整且按原文排序',
                'base_fields',
            )
        )
    for idx, row in enumerate(base):
        if row.get('字段') in ('角色1特征', '其他角色特征'):
            content = row.get('内容', '')
            if (
                isinstance(content, str)
                and has_line(content)
                and len(content) < 50
            ):
                issues.append(
                    issue(
                        f'$.基础设定[{idx}].内容',
                        '人物特征须不少于50字或如实填无',
                        'character_detail',
                    )
                )
    return issues


def stage1_schema(duration: float, *, has_speech: bool = False) -> SchemaSpec:
    return SchemaSpec(
        fields=tuple(
            _table(
                key,
                cols,
                500 if key == '逐句脚本' else (21 if key == '基础设定' else 9),
            )
            for key, cols in STAGE1_TABLES.items()
        ),
        allow_additional_fields=False,
        rules=(
            CustomRule(
                'stage1_contract',
                '全片1~9镜、声音轴、时间与参考帧交叉校验',
                lambda data: _stage1_rules(data, duration, has_speech),
            ),
        ),
    )


def _stage2_rules(payload: Any, original: dict) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    visuals, audio = rows(payload, '视轨'), rows(payload, '听轨')
    original_shots = rows(original, '真实镜头')
    ids = [row.get('镜头编号') for row in original_shots]
    for key, table in (('视轨', visuals), ('听轨', audio)):
        if [row.get('镜头编号') for row in table] != ids:
            issues.append(
                issue(
                    f'$.{key}',
                    '双表必须与输入A逐镜1:1行对齐',
                    'track_alignment',
                )
            )
    for idx, (shot, source) in enumerate(
        zip(visuals, original_shots, strict=False)
    ):
        for key in ('开始时间', '结束时间', '持续时间'):
            if shot.get(key) != source.get(key):
                issues.append(
                    issue(
                        f'$.视轨[{idx}].{key}',
                        '时间须沿用输入A原镜头',
                        'source_time',
                    )
                )
        if shot.get('来源镜头') != source.get('镜头编号'):
            issues.append(
                issue(
                    f'$.视轨[{idx}].来源镜头',
                    '必须关联本行原镜头',
                    'source_shot',
                )
            )
    for idx, row in enumerate(audio):
        line = row.get('改写后英文口播')
        if speech_for_shot(original, row.get('镜头编号', '')) and (
            not has_line(line) or not has_line(row.get('中文翻译'))
        ):
            issues.append(
                issue(
                    f'$.听轨[{idx}].改写后英文口播',
                    '原镜头有人声，迁移后不得清空',
                    'voiceover_required',
                )
            )
        if has_line(line) and isinstance(line, str):
            if (
                re.search(r'[\u4e00-\u9fff]', re.sub(r'\[[^]]*\]:?', '', line))
                is None
            ):
                issues.append(
                    issue(
                        f'$.听轨[{idx}].改写后英文口播',
                        '目标语言为中文淘宝口播',
                        'target_language',
                    )
                )
            for sentence in re.split(r'<br\s*/?>|\n', line):
                if sentence.strip() and not re.match(
                    r'^\[[^]]+\]\s*[:：]', sentence
                ):
                    issues.append(
                        issue(
                            f'$.听轨[{idx}].改写后英文口播',
                            '每句必须标明说话人前缀',
                            'speaker_prefix',
                        )
                    )
    return issues


def stage2_schema(original: dict) -> SchemaSpec:
    return SchemaSpec(
        fields=(
            FieldSpec('迁移策略', 'str', non_empty=True),
            *(
                _table(key, columns, 9)
                for key, columns in STAGE2_TABLES.items()
            ),
        ),
        allow_additional_fields=False,
        rules=(
            CustomRule(
                'stage2_contract',
                '19列视轨与15列听轨同序、同数、沿用原时间且保留口播',
                lambda data: _stage2_rules(data, original),
            ),
        ),
    )


def tables_markdown(payload: dict, *, stage: int) -> str:
    definitions = STAGE1_TABLES if stage == 1 else STAGE2_TABLES
    parts = [str(payload['迁移策略'])] if stage == 2 else []
    for title, columns in definitions.items():
        parts.extend([
            f'### {title}',
            '|' + '|'.join(columns) + '|',
            '|' + '|'.join('---' for _ in columns) + '|',
        ])
        for row in rows(payload, title):
            cells = [
                str(row[col]).replace('|', '\\|').replace('\n', '<br>')
                for col in columns
            ]
            parts.append('|' + '|'.join(cells) + '|')
    return '\n'.join(parts)
