"""Nine-point heuristic & optional model-review checks for video scripts."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.main_3_4.llm_repair import (
    ValidationErrorCode,
    ValidationIssue,
    parse_timestamp_seconds,
)
from app.video_studio.schemas import ScriptDraftState, VideoProjectOut

AsyncModelFn = Callable[[str], Awaitable[str]]

STAGE2_CHECK_KEYS: tuple[str, ...] = (
    'shotCount',
    'marketingStructure',
    'productMigration',
    'noFabricatedProductInfo',
    'spokenWindowFit',
    'visualCompatibility',
    'naturalSpokenStyle',
    'voiceContinuity',
    'shotContinuity',
)

STAGE2_CHECK_LABELS: dict[str, str] = {
    'shotCount': '镜头数量一致',
    'marketingStructure': '营销结构不变',
    'productMigration': '完成产品迁移',
    'noFabricatedProductInfo': '无虚构产品信息',
    'spokenWindowFit': '口播窗口适配',
    'visualCompatibility': '符合当前画面',
    'naturalSpokenStyle': '真人口播风格',
    'voiceContinuity': '声音连续',
    'shotContinuity': '镜头间连贯',
}

_EMPTY_CELLS = {'', '无', 'none', 'null', 'n/a', '-', '—', 'todo', '待定', '待补充'}
_BANNED_EXTREME_RE = re.compile(
    r'国家级|全网第一|销量第一|全网最低|宇宙第一|史上最|绝对有效|'
    r'100%有效|包治百病|永久有效|顶级配方|极品(?:材质|体验)?'
)
_PROMO_CLAIM_RE = re.compile(
    r'前\s*\d+\s*名(?:免费|免单|半价)|免费送|买一送一|买二赠一|'
    r'限时\s*\d+\s*小时|立减\s*\d+\s*元|仅需\s*\d+\s*元|'
    r'\d+(?:\.\d+)?\s*折|free\s+shipping|\$\s*\d+',
    re.IGNORECASE,
)
_CERT_CLAIM_RE = re.compile(
    r'\b(?:FDA|SGS|ISO\d*)\b|专利号|临床验证|权威质检报告|'
    r'\d+(?:\.\d+)?%\s*(?:有效|抑菌|除菌|提升)',
    re.IGNORECASE,
)
_CLICHE_RE = re.compile(
    r'are\s+you\s+tired\s+of|introducing\s+the\s+ultimate\s+solution|'
    r'say\s+goodbye\s+to|你是不是也觉得|你是否也需要|接下来我将为您介绍|'
    r'本产品采用|综上所述|总而言之|值得注意的是|亲爱的朋友们',
    re.IGNORECASE,
)
_REPLACE_PHRASE_RE = re.compile(
    r'\b(?:replace\s+the\s+original|replace\s+\.\.\.|preserve\s+from\s+original)\b'
    r'|^\s*replace\b',
    re.IGNORECASE,
)
_LEGACY_RESIDUE = ('待替换', '原产品', '[产品名]', '微缩铁路', '万圣节小屋', '蘑菇托盘')
_MOSS_RESIDUE = ('苔藓', '人工苔藓', '草皮', '绿色纹理')
_SPEAKER_PREFIX_RE = re.compile(r'\[[^\]\n]{1,32}\]\s*[:：]?')
_CJK_CHAR_RE = re.compile(r'[\u4e00-\u9fff]')
_EN_WORD_RE = re.compile(r'[A-Za-z0-9]+(?:\'[A-Za-z]+)?')
_PUNCT_SPLIT_RE = re.compile(r'[，。！？、；：,.!?\s/|+·\-—()（）【】\[\]]+')
_NO_PERSON_RE = re.compile(r'无人物|无人出镜|纯静物|no\s+person|product\s+only', re.I)
_ON_CAM_RE = re.compile(r'面对镜头|真人出镜|看我手里|看镜头')
_CJK_MODIFIERS = ('极简', '轻奢', '新款', '升级', '便携', '家用', '多功能', '双层')


def normalize_stage2_checks(
    checks: Mapping[str, Any] | None = None,
) -> dict[str, bool]:
    """Normalize Stage 2 check keys including legacy guCount aliases."""
    src = dict(checks or {})
    merged: dict[str, bool] = {}
    for key in STAGE2_CHECK_KEYS:
        if key == 'shotCount':
            val = src.get('shotCount', src.get('guCount', False))
        elif key == 'shotContinuity':
            val = src.get('shotContinuity', src.get('crossGuContinuity', False))
        else:
            val = src.get(key, False)
        merged[key] = bool(val)
    return merged


@dataclass(frozen=True)
class NineCheckItem:
    """Single item of the 9-point rewrite/storyboard self-check."""

    key: str
    label: str
    passed: bool
    reason: str
    source: str = 'heuristic'
    path: str = '$'
    rule: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'key': self.key,
            'label': self.label,
            'passed': self.passed,
            'reason': self.reason,
            'source': self.source,
            'path': self.path,
            'rule': self.rule or f'nine_check:{self.key}',
        }


def _item(
    key: str,
    passed: bool,
    reason: str,
    *,
    path: str = '$',
    source: str = 'heuristic',
) -> NineCheckItem:
    return NineCheckItem(
        key=key,
        label=STAGE2_CHECK_LABELS[key],
        passed=passed,
        reason=reason,
        source=source,
        path=path,
        rule=f'nine_check:{key}',
    )


@dataclass(frozen=True)
class NineCheckReport:
    """Aggregated report across all 9 canonical Stage 2 check keys."""

    ok: bool
    checks: dict[str, bool]
    items: tuple[NineCheckItem, ...]
    passed_count: int
    total_count: int
    model_review_used: bool = False
    model_review_error: str | None = None
    summary: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'ok': self.ok,
            'checks': dict(self.checks),
            'items': [item.to_dict() for item in self.items],
            'passed_count': self.passed_count,
            'total_count': self.total_count,
            'model_review_used': self.model_review_used,
            'model_review_error': self.model_review_error,
            'summary': self.summary,
        }


class ScriptChecksRequest(BaseModel):
    """Request body for running 9-point checks (+ optional model review/repair)."""

    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    enable_model_review: bool = False
    model: str | None = Field(default=None, max_length=120)
    auto_repair: bool = False
    repair_max_rounds: int | None = Field(default=None, ge=0, le=4)
    expected_shot_count: int | None = Field(default=None, ge=1, le=20)
    summary: str | None = Field(default=None, max_length=1000)
    voiceover_script: str | None = Field(default=None, max_length=4000)
    shots: list[dict[str, Any]] | None = Field(default=None, max_length=20)


@dataclass(frozen=True)
class _ShotSnap:
    index: int
    shot_id: str
    shot_index: int | None
    start_sec: float | None
    end_sec: float | None
    duration_sec: float | None
    camera_move: str
    visual_prompt: str
    spoken_line: str
    subtitle_text: str
    image_asset_id: str | None
    voice_id: str
    shot_continuity: str


@dataclass(frozen=True)
class _ScriptSnap:
    summary: str
    voiceover: str
    has_spoken_line: bool
    prompt_mode: str
    shots: tuple[_ShotSnap, ...]
    visual_rows_count: int | None
    audio_rows_count: int | None


def _clean_str(val: Any) -> str:
    return str(val).strip() if val is not None else ''


def _is_empty_cell(val: str) -> bool:
    return val.strip().lower() in _EMPTY_CELLS


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return parse_timestamp_seconds(val)
    except ValueError:
        return None


def _safe_int(val: Any) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _extract_snapshot(
    source: Any, *, has_spoken_line: bool | None = None
) -> _ScriptSnap:
    if isinstance(source, VideoProjectOut):
        raw = source.script.model_dump(mode='json')
        mode = source.prompt_mode
        default_spoken = source.has_spoken_line and mode != 'stage4_unified'
    elif isinstance(source, ScriptDraftState):
        raw = source.model_dump(mode='json')
        mode = source.prompt_mode
        default_spoken = source.has_spoken_line and mode != 'stage4_unified'
    elif isinstance(source, Mapping):
        raw = dict(source)
        mode = _clean_str(raw.get('prompt_mode') or 'taobao_storyboard')
        rs = raw.get('has_spoken_line')
        default_spoken = bool(rs) if isinstance(rs, bool) else mode != 'stage4_unified'
    else:
        raw, mode, default_spoken = {}, 'taobao_storyboard', True

    eff_spoken = default_spoken if has_spoken_line is None else bool(has_spoken_line)
    if mode == 'stage4_unified' and has_spoken_line is None:
        eff_spoken = False

    vis = raw.get('视轨') if isinstance(raw.get('视轨'), list) else None
    aud = raw.get('听轨') if isinstance(raw.get('听轨'), list) else None
    if vis is not None or aud is not None:
        return _snap_from_dual(raw, vis or [], aud or [], eff_spoken, mode)

    snaps: list[_ShotSnap] = []
    for idx, item in enumerate(raw.get('shots') or ()):
        if not isinstance(item, Mapping):
            continue
        snaps.append(_ShotSnap(
            index=idx,
            shot_id=_clean_str(item.get('shot_id')),
            shot_index=_safe_int(item.get('shot_index')),
            start_sec=_safe_float(item.get('start_sec')),
            end_sec=_safe_float(item.get('end_sec')),
            duration_sec=_safe_float(item.get('duration_sec')),
            camera_move=_clean_str(item.get('camera_move')),
            visual_prompt=_clean_str(item.get('visual_prompt')),
            spoken_line=_clean_str(item.get('spoken_line')),
            subtitle_text=_clean_str(item.get('subtitle_text')),
            image_asset_id=_clean_str(item.get('image_asset_id')) or None,
            voice_id='',
            shot_continuity='',
        ))
    return _ScriptSnap(
        summary=_clean_str(raw.get('summary') or raw.get('迁移策略')),
        voiceover=_clean_str(raw.get('voiceover_script')),
        has_spoken_line=eff_spoken,
        prompt_mode=mode,
        shots=tuple(snaps),
        visual_rows_count=None,
        audio_rows_count=None,
    )


def _snap_from_dual(
    raw: dict[str, Any],
    vis_rows: list[Any],
    aud_rows: list[Any],
    eff_spoken: bool,
    mode: str,
) -> _ScriptSnap:
    snaps: list[_ShotSnap] = []
    vo_parts: list[str] = []
    for idx in range(max(len(vis_rows), len(aud_rows))):
        vr = vis_rows[idx] if idx < len(vis_rows) and isinstance(vis_rows[idx], Mapping) else {}
        ar = aud_rows[idx] if idx < len(aud_rows) and isinstance(aud_rows[idx], Mapping) else {}
        zh, en = _clean_str(ar.get('中文翻译')), _clean_str(ar.get('改写后英文口播'))
        spoken = zh if not _is_empty_cell(zh) else ('' if _is_empty_cell(en) else en)
        if spoken:
            vo_parts.append(spoken)
        snaps.append(_ShotSnap(
            index=idx,
            shot_id=_clean_str(vr.get('镜头编号') or ar.get('镜头编号')),
            shot_index=idx + 1,
            start_sec=_safe_float(vr.get('开始时间')),
            end_sec=_safe_float(vr.get('结束时间')),
            duration_sec=_safe_float(vr.get('持续时间')),
            camera_move=_clean_str(vr.get('运镜') or vr.get('景别与角度')),
            visual_prompt=_clean_str(vr.get('改写后动作') or vr.get('场景与环境')),
            spoken_line=spoken,
            subtitle_text=_clean_str(vr.get('改写后镜头功能') or vr.get('改写说明')),
            image_asset_id=None,
            voice_id=_clean_str(ar.get('声音身份') or ar.get('谁说话')),
            shot_continuity=_clean_str(vr.get('前后衔接')),
        ))
    return _ScriptSnap(
        summary=_clean_str(raw.get('迁移策略') or raw.get('summary')),
        voiceover=_clean_str(raw.get('voiceover_script')) or ' '.join(vo_parts),
        has_spoken_line=eff_spoken,
        prompt_mode=mode,
        shots=tuple(snaps),
        visual_rows_count=len(vis_rows),
        audio_rows_count=len(aud_rows),
    )


def _extract_tokens(text: str) -> list[str]:
    clean = text.strip()
    if not clean:
        return []
    tokens: list[str] = [clean]
    for part in _PUNCT_SPLIT_RE.split(clean):
        part = part.strip()
        if len(part) < 2:
            continue
        tokens.append(part)
        trimmed = part
        for mod in _CJK_MODIFIERS:
            if trimmed.startswith(mod) and len(trimmed) - len(mod) >= 2:
                trimmed = trimmed[len(mod):]
                tokens.append(trimmed)
        if len(trimmed) >= 4:
            tokens.append(trimmed[-3:])
        if len(trimmed) >= 3:
            tokens.append(trimmed[-2:])
    seen: set[str] = set()
    return [t for t in tokens if not (t.lower() in seen or seen.add(t.lower()))]


def _norm_text(text: str) -> str:
    return _PUNCT_SPLIT_RE.sub('', _SPEAKER_PREFIX_RE.sub('', text)).lower()


def _spoken_counts(text: str) -> tuple[int, int]:
    body = _SPEAKER_PREFIX_RE.sub('', text).strip()
    cjk = len(_CJK_CHAR_RE.findall(body))
    en_words = len(_EN_WORD_RE.findall(_CJK_CHAR_RE.sub(' ', body)))
    return cjk, en_words


def _check_shot_count(
    snap: _ScriptSnap, expected: int | None
) -> NineCheckItem:
    cnt = len(snap.shots)
    if (
        snap.visual_rows_count is not None
        and snap.audio_rows_count is not None
        and snap.visual_rows_count != snap.audio_rows_count
    ):
        return _item(
            'shotCount', False,
            f'视轨 ({snap.visual_rows_count} 行) 与听轨 ({snap.audio_rows_count} 行) 行数未 1:1 对齐',
            path='$.听轨',
        )
    if cnt == 0:
        return _item('shotCount', False, '脚本未包含任何分镜镜头，至少需要 1 个镜头', path='$.shots')
    if cnt > 20:
        return _item('shotCount', False, f'镜头数量超过上限 20（当前 {cnt} 镜）', path='$.shots')
    if expected is not None and cnt != expected:
        return _item(
            'shotCount', False,
            f'镜头数量不一致：原片/预期为 {expected} 镜，当前为 {cnt} 镜',
            path='$.shots',
        )
    msg = (
        f'镜头数量与预期一致（共 {cnt} 个镜头）'
        if expected is not None
        else f'共 {cnt} 个分镜镜头，数量处于有效范围 (1~20)'
    )
    return _item('shotCount', True, msg, path='$.shots')


def _check_marketing_structure(
    snap: _ScriptSnap, source_shots: Sequence[Mapping[str, Any]]
) -> NineCheckItem:
    if not snap.summary or _is_empty_cell(snap.summary):
        return _item('marketingStructure', False, '缺少全片创意或营销结构概述 (summary / 迁移策略)', path='$.summary')
    for sh in snap.shots:
        if _is_empty_cell(sh.camera_move) or _is_empty_cell(sh.visual_prompt):
            return _item(
                'marketingStructure', False,
                f'镜头 #{sh.index + 1} 缺少运镜或画面描述，营销结构不完整',
                path=f'$.shots[{sh.index}]',
            )
    if len(snap.shots) >= 2:
        sigs = {(sh.visual_prompt.strip().lower(), sh.spoken_line.strip().lower()) for sh in snap.shots}
        if len(sigs) == 1:
            return _item('marketingStructure', False, '多镜头画面与口播完全重复，未体现营销递进结构', path='$.shots')
    if source_shots and len(source_shots) == len(snap.shots):
        for sh, src in zip(snap.shots, source_shots, strict=True):
            fn = _clean_str(src.get('原镜头功能') or src.get('镜头核心内容'))
            if fn and not (sh.subtitle_text or sh.visual_prompt or sh.spoken_line):
                return _item(
                    'marketingStructure', False,
                    f'镜头 #{sh.index + 1} 未承接原镜头功能「{fn}」',
                    path=f'$.shots[{sh.index}]',
                )
    return _item('marketingStructure', True, '具备全片营销结构概述，且各镜头分镜/运镜递进完整', path='$.summary')


def _check_product_migration(
    snap: _ScriptSnap, *, product_name: str, selling_points: Sequence[str]
) -> NineCheckItem:
    spoken_blob = ' '.join([snap.voiceover, *(s.spoken_line for s in snap.shots)]).strip()
    full_blob = ' '.join([
        snap.summary, spoken_blob,
        *(s.subtitle_text for s in snap.shots),
        *(s.visual_prompt for s in snap.shots),
    ]).strip()
    full_low, prod_low = full_blob.lower(), product_name.lower()
    sp_low = ' '.join(selling_points).lower()

    for tok in _LEGACY_RESIDUE:
        if tok.lower() in full_low and tok.lower() not in prod_low:
            return _item('productMigration', False, f'检测到未替换的占位/模板残留词「{tok}」', path='$.shots')
    for tok in _MOSS_RESIDUE:
        if tok in full_low and tok not in prod_low and tok not in sp_low:
            return _item('productMigration', False, f'检测到非当前商品的禁忌模板残留词「{tok}」', path='$.shots')

    hits: list[str] = []
    pool = spoken_blob.lower() if snap.has_spoken_line else full_blob.lower()
    target_path = '$.voiceover_script' if snap.has_spoken_line else '$.shots'
    if clean_prod := product_name.strip():
        hit = next((t for t in _extract_tokens(clean_prod) if t.lower() in pool), None)
        if hit is None:
            scope = '口播台词' if snap.has_spoken_line else '画面与字幕'
            return _item(
                'productMigration', False,
                f'{scope}未体现目标商品名称「{clean_prod}」',
                path=target_path,
            )
        hits.append(hit)

    clean_pts = [sp.strip() for sp in selling_points if sp and sp.strip()]
    if clean_pts:
        sp_hit = next(
            (sp for sp in clean_pts if any(t.lower() in pool for t in _extract_tokens(sp))),
            None,
        )
        if sp_hit is None:
            scope = '口播台词' if snap.has_spoken_line else '脚本正文'
            return _item(
                'productMigration', False,
                f'{scope}未覆盖任何已配置卖点（待体现：{"、".join(clean_pts[:3])}）',
                path=target_path,
            )
        hits.append(sp_hit)

    msg = (
        f'已完成产品迁移（命中关键词：{"、".join(hits)}）'
        if hits
        else '未发现占位或旧品残留，分镜脚本已完成内容迁移'
    )
    return _item('productMigration', True, msg, path='$.voiceover_script' if hits else '$.shots')


def _check_no_fabricated_info(
    snap: _ScriptSnap,
    *,
    product_name: str,
    selling_points: Sequence[str],
    pain_points: Sequence[str],
    extra_instructions: str,
) -> NineCheckItem:
    allowed = ' '.join([product_name, *selling_points, *pain_points, extra_instructions]).lower()
    fields = [
        ('$.summary', snap.summary),
        ('$.voiceover_script', snap.voiceover),
        *[(f'$.shots[{s.index}]', f'{s.spoken_line} {s.subtitle_text} {s.visual_prompt}') for s in snap.shots],
    ]
    for path, text in fields:
        if not text:
            continue
        if m := _BANNED_EXTREME_RE.search(text):
            return _item('noFabricatedProductInfo', False, f'检测到广告法违禁极限词「{m.group(0)}」', path=path)
        for pat, label in ((_PROMO_CLAIM_RE, '促销/价格/折扣'), (_CERT_CLAIM_RE, '认证/专利/实验数据')):
            for match in pat.finditer(text):
                tok = match.group(0).strip()
                if tok.lower() not in allowed:
                    return _item(
                        'noFabricatedProductInfo', False,
                        f'检测到未在商品信息中声明的虚构{label}：「{tok}」',
                        path=path,
                    )
    return _item('noFabricatedProductInfo', True, '未发现违禁极限词及无依据的价格、促销或认证虚构信息')


def _check_spoken_window_fit(snap: _ScriptSnap) -> NineCheckItem:
    if not snap.has_spoken_line:
        for sh in snap.shots:
            if sh.spoken_line and not _is_empty_cell(sh.spoken_line):
                return _item(
                    'spokenWindowFit', False,
                    f'纯动作无口播模式下镜头 #{sh.index + 1} 仍包含口播台词',
                    path=f'$.shots[{sh.index}].spoken_line',
                )
        if snap.voiceover and not _is_empty_cell(snap.voiceover):
            return _item('spokenWindowFit', False, '纯动作无口播模式下 voiceover_script 应留空', path='$.voiceover_script')
        return _item('spokenWindowFit', True, '纯动作无口播模式，未占用口播时间窗口', path='$.voiceover_script')

    any_spoken = (snap.voiceover and not _is_empty_cell(snap.voiceover)) or any(
        s.spoken_line and not _is_empty_cell(s.spoken_line) for s in snap.shots
    )
    if not any_spoken:
        return _item('spokenWindowFit', False, '有口播模式下全片口播文案为空', path='$.voiceover_script')

    total_dur = 0.0
    for sh in snap.shots:
        dur = sh.duration_sec
        if dur is None and sh.start_sec is not None and sh.end_sec is not None:
            dur = sh.end_sec - sh.start_sec
        if dur is None or dur < 0.5:
            return _item(
                'spokenWindowFit', False,
                f'镜头 #{sh.index + 1} 时长无效或低于 0.5 秒，无法承载口播窗口',
                path=f'$.shots[{sh.index}].duration_sec',
            )
        total_dur += dur
        if not sh.spoken_line or _is_empty_cell(sh.spoken_line):
            continue
        cjk, en_w = _spoken_counts(sh.spoken_line)
        if cjk > max(10, int(dur * 7.5)) or en_w > max(6, int(dur * 4.5)):
            return _item(
                'spokenWindowFit', False,
                f'镜头 #{sh.index + 1} 口播过长（{cjk} 字 / {en_w} 词）超出 {dur:.1f}s 画面窗口上限',
                path=f'$.shots[{sh.index}].spoken_line',
            )

    if total_dur > 0 and snap.voiceover:
        cjk_all, en_all = _spoken_counts(snap.voiceover)
        est_sec = cjk_all / 4.5 + en_all / 2.6
        if est_sec > total_dur * 1.65 + 2.0:
            return _item(
                'spokenWindowFit', False,
                f'总口播预估耗时约 {est_sec:.1f}s，超出全片镜头总时长 {total_dur:.1f}s',
                path='$.voiceover_script',
            )
    return _item('spokenWindowFit', True, f'各镜头口播字数均适配对应画面时长窗口（总时长 {total_dur:.1f}s）', path='$.shots')


def _check_visual_compatibility(
    snap: _ScriptSnap, *, valid_asset_ids: Sequence[str]
) -> NineCheckItem:
    allowed = {aid.strip() for aid in valid_asset_ids if aid and aid.strip()}
    for sh in snap.shots:
        if _is_empty_cell(sh.visual_prompt):
            return _item('visualCompatibility', False, f'镜头 #{sh.index + 1} 画面描述为空或为占位词', path=f'$.shots[{sh.index}].visual_prompt')
        if _REPLACE_PHRASE_RE.search(sh.visual_prompt):
            return _item('visualCompatibility', False, f'镜头 #{sh.index + 1} 包含替换类负向指令，不符合正向画面描述规范', path=f'$.shots[{sh.index}].visual_prompt')
        if allowed and sh.image_asset_id and sh.image_asset_id not in allowed:
            return _item('visualCompatibility', False, f'镜头 #{sh.index + 1} 引用了不存在的商品图片 ID「{sh.image_asset_id}」', path=f'$.shots[{sh.index}].image_asset_id')
        if sh.spoken_line and _ON_CAM_RE.search(sh.spoken_line) and _NO_PERSON_RE.search(sh.visual_prompt):
            return _item('visualCompatibility', False, f'镜头 #{sh.index + 1} 口播要求出镜交互，但画面描述注明无人出镜，视听冲突', path=f'$.shots[{sh.index}]')
    return _item('visualCompatibility', True, '画面描述均为正向具体表达且素材引用与口播场景自洽（启发式通过）', path='$.shots')


def _check_natural_spoken_style(snap: _ScriptSnap) -> NineCheckItem:
    if not snap.has_spoken_line:
        return _item('naturalSpokenStyle', True, '纯动作无口播模式，无需校验真人口播风格', path='$.voiceover_script')
    texts = [
        ('$.voiceover_script', snap.voiceover),
        *[(f'$.shots[{s.index}].spoken_line', s.spoken_line) for s in snap.shots],
    ]
    for path, text in texts:
        if not text or _is_empty_cell(text):
            continue
        if m := _CLICHE_RE.search(text):
            return _item('naturalSpokenStyle', False, f'口播包含生硬 AI 营销腔/说明书句式：「{m.group(0)}」', path=path)
        if '```' in text or '**' in text or '###' in text:
            return _item('naturalSpokenStyle', False, '口播台词中夹杂 Markdown 排版符号，不适合直接真人口播', path=path)
        cjk, _ = _spoken_counts(text)
        if cjk > 65 and not re.search(r'[，。！？,.!?]', text):
            return _item('naturalSpokenStyle', False, '口播缺少自然停顿标点，连续超长句不符真人口播节奏', path=path)
    return _item('naturalSpokenStyle', True, '未检出 AI 套话或说明书腔，口播句式自然（启发式；模型语义复核默认关闭）', path='$.voiceover_script')


def _check_voice_continuity(snap: _ScriptSnap) -> NineCheckItem:
    if not snap.has_spoken_line:
        orphan = [s.index + 1 for s in snap.shots if s.spoken_line and not _is_empty_cell(s.spoken_line)]
        if orphan:
            return _item('voiceContinuity', False, f'无口播模式下镜头 #{orphan[0]} 意外包含口播台词，声音状态不连续', path=f'$.shots[{orphan[0] - 1}].spoken_line')
        return _item('voiceContinuity', True, '全片保持无口播纯画面声轨一致性', path='$.voiceover_script')
    if _is_empty_cell(snap.voiceover):
        return _item('voiceContinuity', False, '缺少全片连贯口播总稿 (voiceover_script)', path='$.voiceover_script')
    lines = [s.spoken_line for s in snap.shots if s.spoken_line and not _is_empty_cell(s.spoken_line)]
    if snap.shots and not lines:
        return _item('voiceContinuity', False, '各镜头 spoken_line 均为空，无法与全片口播形成连续配音', path='$.shots')
    vo_norm = _norm_text(snap.voiceover)
    if vo_norm and lines and sum(1 for ln in lines if _norm_text(ln) and _norm_text(ln) in vo_norm) == 0:
        joined = ''.join(_norm_text(ln) for ln in lines)
        if len(set(vo_norm) & set(joined)) / max(1, len(set(vo_norm))) < 0.45:
            return _item('voiceContinuity', False, '全片口播总稿与分镜逐镜台词脱节，配音无法连续对齐', path='$.voiceover_script')
    for sh in snap.shots:
        if snap.audio_rows_count is not None and sh.spoken_line and _is_empty_cell(sh.voice_id):
            return _item('voiceContinuity', False, f'听轨第 {sh.index + 1} 行缺少声音身份/说话人标注', path=f'$.听轨[{sh.index}]')
    return _item('voiceContinuity', True, '全片口播总稿与分镜台词前后衔接一致，声轨连续', path='$.voiceover_script')


def _check_shot_continuity(snap: _ScriptSnap) -> NineCheckItem:
    if not snap.shots:
        return _item('shotContinuity', False, '缺少分镜列表，无法校验镜头连贯性', path='$.shots')
    seen_ids: set[str] = set()
    prev_end: float | None = None
    for sh in snap.shots:
        if not sh.shot_id or sh.shot_id in seen_ids:
            return _item('shotContinuity', False, f'镜头 #{sh.index + 1} 的 shot_id 为空或与前镜重复', path=f'$.shots[{sh.index}].shot_id')
        seen_ids.add(sh.shot_id)
        if sh.shot_index is not None and sh.shot_index != sh.index + 1:
            return _item('shotContinuity', False, f'镜头序号断档或错位：第 {sh.index + 1} 项应为 {sh.index + 1}，实际为 {sh.shot_index}', path=f'$.shots[{sh.index}].shot_index')
        if sh.start_sec is not None and sh.end_sec is not None:
            if sh.start_sec < -1e-6 or sh.end_sec <= sh.start_sec + 1e-6:
                return _item('shotContinuity', False, f'镜头 #{sh.index + 1} 起止时间无效（{sh.start_sec}s ~ {sh.end_sec}s）', path=f'$.shots[{sh.index}].end_sec')
            if sh.index == 0 and sh.start_sec > 0.5:
                return _item('shotContinuity', False, f'首镜开始时间 ({sh.start_sec:.2f}s) 留白过大，应从 0s 附近起镜', path='$.shots[0].start_sec')
            if prev_end is not None:
                if sh.start_sec < prev_end - 1e-6:
                    return _item('shotContinuity', False, f'镜头 #{sh.index + 1} 开始时间 ({sh.start_sec:.2f}s) 与上一镜结束 ({prev_end:.2f}s) 重叠或倒退', path=f'$.shots[{sh.index}].start_sec')
                if sh.start_sec - prev_end > 0.5:
                    return _item('shotContinuity', False, f'镜头 #{sh.index} 与 #{sh.index + 1} 间存在 {sh.start_sec - prev_end:.2f}s 时间断层', path=f'$.shots[{sh.index}].start_sec')
            prev_end = sh.end_sec
        if snap.visual_rows_count is not None and _is_empty_cell(sh.shot_continuity):
            return _item('shotContinuity', False, f'视轨第 {sh.index + 1} 行缺少前后衔接说明', path=f'$.视轨[{sh.index}].前后衔接')
    return _item('shotContinuity', True, '镜头编号、序号与起止时间轴连续无重叠断层', path='$.shots')


def evaluate_script_nine_checks(
    source: Any,
    *,
    valid_asset_ids: Sequence[str] = (),
    has_spoken_line: bool | None = None,
    product_name: str = '',
    selling_points: Sequence[str] = (),
    pain_points: Sequence[str] = (),
    extra_instructions: str = '',
    expected_shot_count: int | None = None,
    source_shots: Sequence[Mapping[str, Any]] = (),
) -> NineCheckReport:
    """Run all 9 deterministic heuristic checks with Chinese reasons."""
    if isinstance(source, VideoProjectOut):
        product_name = product_name or source.product_name or source.title
        selling_points = tuple(selling_points or source.selling_points)
        pain_points = tuple(pain_points or source.pain_points)
        valid_asset_ids = tuple(valid_asset_ids or [a.asset_id for a in source.assets])

    snap = _extract_snapshot(source, has_spoken_line=has_spoken_line)
    items = (
        _check_shot_count(snap, expected_shot_count),
        _check_marketing_structure(snap, source_shots),
        _check_product_migration(snap, product_name=product_name, selling_points=selling_points),
        _check_no_fabricated_info(
            snap, product_name=product_name, selling_points=selling_points,
            pain_points=pain_points, extra_instructions=extra_instructions,
        ),
        _check_spoken_window_fit(snap),
        _check_visual_compatibility(snap, valid_asset_ids=valid_asset_ids),
        _check_natural_spoken_style(snap),
        _check_voice_continuity(snap),
        _check_shot_continuity(snap),
    )
    checks = {item.key: item.passed for item in items}
    passed = sum(1 for item in items if item.passed)
    total = len(items)
    failed = [item.label for item in items if not item.passed]
    summary = (
        '九项自检全部通过'
        if passed == total
        else f'九项自检通过 {passed}/{total} 项，未通过：{"、".join(failed)}'
    )
    return NineCheckReport(
        ok=passed == total, checks=checks, items=items,
        passed_count=passed, total_count=total, summary=summary,
    )


def nine_checks_to_validation_issues(report: NineCheckReport) -> list[ValidationIssue]:
    """Convert failed 9-check items into ``ValidationIssue`` entries for llm_repair."""
    return [
        ValidationIssue(
            ValidationErrorCode.BUSINESS_RULE_VIOLATION,
            item.path,
            f'{item.label}未通过：{item.reason}',
            expected=f'满足「{item.label}」规范',
            actual=item.reason,
            rule=f'nine_check:{item.key}',
        )
        for item in report.items
        if not item.passed
    ]
