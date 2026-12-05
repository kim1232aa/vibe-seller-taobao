"""Dual-track (19 visual + 15 audio columns) Markdown exporter for scripts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any

from app.main_3_4.llm_repair import parse_timestamp_seconds
from app.video_studio import VideoStudioError
from app.video_studio.schemas import (
    ScriptDraftState,
    StoryboardShot,
    VideoProjectOut,
)

VISUAL_COLUMNS: tuple[str, ...] = (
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
)

AUDIO_COLUMNS: tuple[str, ...] = (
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
)

_TIME_RE = re.compile(r'^\d{2,}:[0-5]\d\.\d{3}$')
_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_EMPTY_CELLS = {'', '无', 'none', 'null', 'n/a', '-', '—'}


def cell_value(value: Any) -> str:
    """Normalize arbitrary cell value to non-empty string or ``无``."""
    if value is None:
        return '无'
    text = str(value).strip()
    return text or '无'


def markdown_cell(value: Any) -> str:
    """Escape cell text for GFM Markdown table cells (matches app.js:1568)."""
    return (
        cell_value(value)
        .replace('\\', '\\\\')
        .replace('|', '\\|')
        .replace('\r\n', '<br>')
        .replace('\n', '<br>')
        .replace('\r', '<br>')
    )


def format_mm_ss_ms(value: float | int | str | None) -> str:
    """Format seconds or timestamp string strictly as ``MM:SS.mmm``."""
    if isinstance(value, str):
        stripped = value.strip()
        if _TIME_RE.fullmatch(stripped):
            return stripped
    if value is None:
        return '00:00.000'
    try:
        secs = parse_timestamp_seconds(value)
    except ValueError:
        return '00:00.000'
    if not math.isfinite(secs) or secs < 0:
        secs = 0.0
    total_ms = round(secs * 1000.0)
    minutes, rem_ms = divmod(total_ms, 60000)
    sec_int, ms_int = divmod(rem_ms, 1000)
    return f'{minutes:02d}:{sec_int:02d}.{ms_int:03d}'


def _is_empty_audio(value: Any) -> bool:
    return cell_value(value).lower() in _EMPTY_CELLS


def _first_non_empty(*values: Any, default: str = '无') -> str:
    for val in values:
        text = cell_value(val)
        if text != '无':
            return text
    return default


def _normalize_row(
    row: Mapping[str, Any], columns: Sequence[str]
) -> dict[str, str]:
    return {col: cell_value(row.get(col)) for col in columns}


def _derive_from_merged_rows(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    shot_rows: list[dict[str, str]] = []
    audio_rows: list[dict[str, str]] = []
    for idx, row in enumerate(rows, start=1):
        shot_id = _first_non_empty(row.get('镜头编号'), default=f'镜头{idx}')
        vo_en = cell_value(row.get('改写后英文口播'))
        has_voice = not _is_empty_audio(vo_en)
        zh_trans = cell_value(row.get('中文翻译'))
        if zh_trans != '无':
            zh_trans = zh_trans.replace('[角色A]', '[成年女性A]').replace(
                '[角色B]', '[成年男性B]'
            )
        shot_rows.append({
            '镜头编号': shot_id,
            '开始时间': format_mm_ss_ms(row.get('开始时间')),
            '结束时间': format_mm_ss_ms(row.get('结束时间')),
            '持续时间': format_mm_ss_ms(row.get('持续时间')),
            '来源镜头': _first_non_empty(row.get('来源镜头'), shot_id),
            '原镜头功能': cell_value(row.get('原镜头功能')),
            '改写后镜头功能': cell_value(row.get('改写后镜头功能')),
            '场景与环境': cell_value(row.get('场景与环境')),
            '人物': cell_value(row.get('人物')),
            '改写后动作': cell_value(row.get('改写后动作')),
            '产品状态': cell_value(row.get('产品状态')),
            '情绪变化': cell_value(row.get('情绪变化')),
            '景别与角度': cell_value(row.get('景别与角度')),
            '运镜': cell_value(row.get('运镜')),
            '画面构图': cell_value(row.get('画面构图')),
            '光线与色彩': cell_value(row.get('光线与色彩')),
            '转场方式': cell_value(row.get('转场方式')),
            '前后衔接': cell_value(row.get('前后衔接')),
            '改写说明': cell_value(row.get('改写说明')),
        })
        audio_rows.append({
            '镜头编号': shot_id,
            '改写后英文口播': vo_en,
            '中文翻译': zh_trans,
            '声音类型': _first_non_empty(
                row.get('声音类型'),
                default='配音口播' if has_voice else '无台词仅环境声',
            ),
            '谁说话': (
                _first_non_empty(row.get('谁说话'), default='旁白')
                if has_voice
                else '无'
            ),
            '声音身份': (
                _first_non_empty(row.get('声音身份'), default='Voice_A')
                if has_voice
                else '无'
            ),
            '画内画外': _first_non_empty(
                row.get('画内画外'), default='画外' if has_voice else '无'
            ),
            '是否需要口型': _first_non_empty(row.get('是否需要口型'), default='否'),
            '是否口型同步': _first_non_empty(row.get('是否口型同步'), default='否'),
            '声音营销功能': _first_non_empty(
                row.get('声音营销功能'), row.get('改写后镜头功能')
            ),
            '情绪': _first_non_empty(
                row.get('情绪'), row.get('情绪变化'), default='平静'
            ),
            '强度': _first_non_empty(row.get('强度'), default='6'),
            '语速': _first_non_empty(row.get('语速'), default='中'),
            '停顿和重音': cell_value(row.get('停顿和重音')),
            '声音连续关系': _first_non_empty(
                row.get('声音连续关系'),
                default='延续说明' if has_voice else '无',
            ),
        })
    return shot_rows, audio_rows


def _acoustic_sentences(project: VideoProjectOut | None) -> list[Mapping[str, Any]]:
    if project is None or not isinstance(project.acoustic_analysis, Mapping):
        return []
    raw = project.acoustic_analysis.get('sentences')
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _split_line_by_language(line: str) -> tuple[str, str]:
    clean = line.strip()
    if not clean or clean in _EMPTY_CELLS:
        return '无', '无'
    if _CJK_RE.search(clean):
        return '无', clean
    return clean, '无'


def _resolved_shot_times(
    shots: Sequence[StoryboardShot],
) -> list[tuple[float, float, float]]:
    times: list[tuple[float, float, float]] = []
    cursor = 0.0
    for idx, sh in enumerate(shots):
        dur = max(0.5, float(sh.duration_sec or 3.0))
        start = float(sh.start_sec)
        end = float(sh.end_sec)
        if end <= start or (idx > 0 and start < cursor - 1e-6):
            start = cursor
            end = start + dur
        else:
            dur = max(0.5, end - start)
        cursor = end
        times.append((start, end, dur))
    return times


def _derive_from_storyboard(
    script: ScriptDraftState,
    *,
    project: VideoProjectOut | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    shots = list(script.shots)
    effective_spoken = (
        script.has_spoken_line
        if project is None
        else (script.has_spoken_line and project.has_spoken_line)
    )
    if not shots and (script.voiceover_script.strip() or script.summary.strip()):
        shots = [
            StoryboardShot(
                shot_id='S1',
                shot_index=1,
                start_sec=0.0,
                end_sec=3.0,
                duration_sec=3.0,
                camera_move='固定机位',
                visual_prompt=script.summary.strip() or '商品展示画面',
                spoken_line=script.voiceover_script.strip(),
                subtitle_text=script.summary.strip(),
                image_asset_id=(
                    project.assets[0].asset_id
                    if project is not None and project.assets
                    else None
                ),
            )
        ]

    resolved_times = _resolved_shot_times(shots)
    ac_sents = _acoustic_sentences(project)
    scene_env = _first_non_empty(
        script.preset.style if script.preset else None,
        project.style if project else None,
        default='商品展示场景',
    )
    voice_lock = (
        script.muse_result.voice_lock.strip()
        if script.muse_result and script.muse_result.voice_lock
        else ''
    )
    stage4_rev = (
        script.stage4_result.reverse_analysis if script.stage4_result else {}
    )
    stage4_struct = (
        stage4_rev.get('structure')
        if isinstance(stage4_rev.get('structure'), Mapping)
        else {}
    )
    stage4_content = (
        stage4_rev.get('content')
        if isinstance(stage4_rev.get('content'), Mapping)
        else {}
    )

    shot_rows: list[dict[str, str]] = []
    audio_rows: list[dict[str, str]] = []
    total = len(shots)
    for idx, sh in enumerate(shots):
        start_s, end_s, dur_s = resolved_times[idx]
        shot_id = sh.shot_id.strip() or f'S{sh.shot_index}'
        next_id = (
            shots[idx + 1].shot_id.strip() or f'S{shots[idx + 1].shot_index}'
            if idx + 1 < total
            else ''
        )
        default_func = (
            '开场吸引'
            if idx == 0
            else ('收尾促单' if idx == total - 1 else '卖点演示')
        )
        shot_func = _first_non_empty(sh.subtitle_text, default=default_func)
        if idx == 0 and script.strategy and script.strategy.hook:
            orig_func = script.strategy.hook
        else:
            orig_func = default_func

        emotion_hint = (
            script.strategy.pain
            if idx == 0 and script.strategy and script.strategy.pain
            else '自然推进'
        )
        product_state = (
            f'关联素材 {sh.image_asset_id}'
            if sh.image_asset_id
            else '目标商品主图展示'
        )
        shot_rows.append({
            '镜头编号': shot_id,
            '开始时间': format_mm_ss_ms(start_s),
            '结束时间': format_mm_ss_ms(end_s),
            '持续时间': format_mm_ss_ms(dur_s),
            '来源镜头': shot_id,
            '原镜头功能': orig_func,
            '改写后镜头功能': shot_func,
            '场景与环境': _first_non_empty(
                stage4_content.get('environment'), scene_env
            ),
            '人物': _first_non_empty(
                stage4_rev.get('subject'),
                default='出镜手部/人物' if effective_spoken else '无',
            ),
            '改写后动作': cell_value(sh.visual_prompt),
            '产品状态': product_state,
            '情绪变化': emotion_hint,
            '景别与角度': _first_non_empty(
                stage4_struct.get('shot_type'), sh.camera_move
            ),
            '运镜': _first_non_empty(sh.camera_move, default='固定机位'),
            '画面构图': _first_non_empty(stage4_struct.get('composition')),
            '光线与色彩': _first_non_empty(stage4_content.get('lighting_color')),
            '转场方式': '硬切' if idx + 1 < total else '结束',
            '前后衔接': f'衔接 {next_id}' if next_id else '全片收尾',
            '改写说明': _first_non_empty(
                sh.subtitle_text, script.summary, default='无'
            ),
        })

        line = (
            sh.spoken_line.strip()
            if effective_spoken and sh.spoken_line.strip()
            else (
                script.voiceover_script.strip()
                if effective_spoken and total == 1
                else ''
            )
        )
        vo_en, vo_zh = _split_line_by_language(line)
        has_voice = vo_en != '无' or vo_zh != '无'
        ac = ac_sents[idx] if idx < len(ac_sents) else {}
        audio_rows.append({
            '镜头编号': shot_id,
            '改写后英文口播': vo_en,
            '中文翻译': vo_zh,
            '声音类型': (
                _first_non_empty(ac.get('speaking_style'), default='配音口播')
                if has_voice
                else '无台词仅环境声'
            ),
            '谁说话': (
                _first_non_empty(ac.get('speaker_source'), default='旁白')
                if has_voice
                else '无'
            ),
            '声音身份': (
                _first_non_empty(
                    ac.get('voice_id'), voice_lock, default='Voice_A'
                )
                if has_voice
                else '无'
            ),
            '画内画外': '画外' if has_voice else '无',
            '是否需要口型': '否',
            '是否口型同步': '否',
            '声音营销功能': shot_func if has_voice else '无',
            '情绪': (
                _first_non_empty(ac.get('audio_emotion'), default='自然')
                if has_voice
                else '无'
            ),
            '强度': (
                _first_non_empty(ac.get('emotion_intensity'), default='6')
                if has_voice
                else '无'
            ),
            '语速': (
                _first_non_empty(ac.get('speech_pace'), default='中')
                if has_voice
                else '无'
            ),
            '停顿和重音': '无',
            '声音连续关系': (
                _first_non_empty(
                    ac.get('continuity'),
                    default='起句引入' if idx == 0 else '承接上句',
                )
                if has_voice
                else '无'
            ),
        })

    return shot_rows, audio_rows


def derive_dual_track_rows(
    script_source: Any,
    *,
    project: VideoProjectOut | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Convert a project, draft, or Stage 2 dict into aligned dual-track rows."""
    if isinstance(script_source, VideoProjectOut):
        project = script_source
        script_source = script_source.script

    if isinstance(script_source, ScriptDraftState):
        return _derive_from_storyboard(script_source, project=project)

    if isinstance(script_source, Mapping):
        raw_shot = script_source.get('shotRows') or script_source.get('视轨')
        raw_audio = script_source.get('audioRows') or script_source.get('听轨')
        if isinstance(raw_shot, list) or isinstance(raw_audio, list):
            shots_list = raw_shot if isinstance(raw_shot, list) else []
            audio_list = raw_audio if isinstance(raw_audio, list) else []
            total = max(len(shots_list), len(audio_list))
            norm_shots: list[dict[str, str]] = []
            norm_audio: list[dict[str, str]] = []
            for idx in range(total):
                vr = (
                    shots_list[idx]
                    if idx < len(shots_list) and isinstance(shots_list[idx], Mapping)
                    else {}
                )
                ar = (
                    audio_list[idx]
                    if idx < len(audio_list) and isinstance(audio_list[idx], Mapping)
                    else {}
                )
                shot_row = _normalize_row(vr, VISUAL_COLUMNS)
                for tc in ('开始时间', '结束时间', '持续时间'):
                    if shot_row[tc] != '无':
                        shot_row[tc] = format_mm_ss_ms(shot_row[tc])
                audio_row = _normalize_row(ar, AUDIO_COLUMNS)
                if shot_row['镜头编号'] == '无':
                    shot_row['镜头编号'] = (
                        audio_row['镜头编号']
                        if audio_row['镜头编号'] != '无'
                        else f'镜头{idx + 1}'
                    )
                if audio_row['镜头编号'] == '无':
                    audio_row['镜头编号'] = shot_row['镜头编号']
                norm_shots.append(shot_row)
                norm_audio.append(audio_row)
            return norm_shots, norm_audio

        if isinstance(script_source.get('rows'), list):
            return _derive_from_merged_rows([
                r for r in script_source['rows'] if isinstance(r, Mapping)
            ])

        draft = ScriptDraftState.model_validate(script_source)
        return _derive_from_storyboard(draft, project=project)

    raise TypeError(f'Unsupported script source type: {type(script_source).__name__}')


def render_dual_table_markdown(
    script_source: Any,
    *,
    project: VideoProjectOut | None = None,
) -> str:
    """Serialize script data into 19-col visual + 15-col audio Markdown."""
    shot_rows, audio_rows = derive_dual_track_rows(
        script_source, project=project
    )
    lines: list[str] = [
        '# 产品迁移后镜头画面表',
        '',
        '| ' + ' | '.join(markdown_cell(c) for c in VISUAL_COLUMNS) + ' |',
        '| ' + ' | '.join('---' for _ in VISUAL_COLUMNS) + ' |',
    ]
    for row in shot_rows:
        lines.append(
            '| ' + ' | '.join(markdown_cell(row.get(c)) for c in VISUAL_COLUMNS) + ' |'
        )
    lines.extend([
        '',
        '---',
        '',
        '# 产品迁移后语音对白表',
        '',
        '| ' + ' | '.join(markdown_cell(c) for c in AUDIO_COLUMNS) + ' |',
        '| ' + ' | '.join('---' for _ in AUDIO_COLUMNS) + ' |',
    ])
    for row in audio_rows:
        lines.append(
            '| ' + ' | '.join(markdown_cell(row.get(c)) for c in AUDIO_COLUMNS) + ' |'
        )
    return '\n'.join(lines) + '\n'


def export_project_script_markdown(project: VideoProjectOut) -> dict[str, Any]:
    """Export project script as dual-table Markdown payload or raise 404."""
    sc = project.script
    has_content = bool(
        sc.shots
        or sc.voiceover_script.strip()
        or sc.summary.strip()
        or sc.stage4_result is not None
        or sc.muse_result is not None
    )
    if not has_content:
        raise VideoStudioError(
            'SCRIPT_NOT_FOUND',
            '该项目尚未生成或填写分镜脚本，无法导出 Markdown',
            status_code=404,
        )
    shot_rows, audio_rows = derive_dual_track_rows(project)
    markdown = render_dual_table_markdown(project)
    return {
        'project_id': project.id,
        'filename': f'{project.id}-storyboard-script.md',
        'markdown': markdown,
        'shot_columns': list(VISUAL_COLUMNS),
        'audio_columns': list(AUDIO_COLUMNS),
        'shot_rows': shot_rows,
        'audio_rows': audio_rows,
    }
