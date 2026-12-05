"""类目核对与合规建议（默认关闭，逐次人工确认）。

规格（用户 2026-12-03 修正）：类目建议以「商品实际属性」与「店铺已获
授权类目」的交集为准；候选不匹配时显示原因，让人纠正或申请授权。
**绝不把商品伪报为不相干类目来绕过授权、资质或额度核验。** 因此本
模块不做原版一刻的「随机错放」（`参考软件/_逆向笔记/接口总表.md:
446-501` 的 is_rand 随机分散正是绕过「一级类目商品数量超过限额」的
手段，已被明确禁止），只保留可核对的合规部分：

- 授权白名单来自 grantcat.list / grantbrand.list（笔记仅确证 GET URL，
  响应结构未验证），也可由界面手工录入；
- 目标类目已授权且与商品属性匹配 → 无需调整；
- 目标类目未授权 → 只在「已授权 ∩ 叶子 ∩ 品牌权限 ∩ 属性匹配」里给
  **建议**，不自动改报；由人工在预览里采纳（selected_cat_id）或纠正；
- 没有合规候选 → 给出原因与「纠正类目 / 申请授权」指引，不改报。

属性匹配是本地启发式（类目名/路径分词与商品标题、属性词的重合），
**不是平台核验**，仅作建议，最终由人工确认。所有建议都进入现有
「预览 → 人工确认 → 提交」流程，不提供直接提交路径。
"""

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.taobao_publish.payload_dto import GoodsState
from app.taobao_publish.private_status import endpoint_status, response_excerpt
from app.taobao_publish.submit_endpoints import submit_data_has_error

RISK_NOTICE = (
    '本功能只做类目核对与合规建议：建议仅来自店铺已授权且与商品实际'
    '属性匹配的类目，不会把商品改报为不相干类目来绕过授权、资质或'
    '额度核验。一级类目商品数有上限（平台错误码：一级类目商品数量'
    '超过限额），遇到限额请调整经营或向平台申请，不要错放规避。'
    '默认关闭，开启后每次调整都必须在发布预览里人工确认。'
)

SHAPE_UNVERIFIED_NOTE = (
    'grantcat.list/grantbrand.list 响应结构未验证'
    '（笔记仅确证 GET URL），解析按常见键名兼容'
)
MATCH_HEURISTIC_NOTE = (
    '属性匹配为本地启发式（类目名/路径分词与商品标题、属性词重合），'
    '非平台核验，仅作建议，请人工确认'
)
NO_MATCH_GUIDANCE = (
    '请人工纠正商品类目，或向平台申请相应类目/品牌授权；'
    '不要改报不相干类目规避核验'
)

# 平台错误码（接口总表.md:489-499 确证原文），仅作原因展示参考。
GRANT_ERROR_MESSAGES = {
    '40001': '没有可以错放的类目',
    '40002': '没有可以错放的类目',
    '40004': '没有可以错放的类目',
    '40006': '没有可以错放的类目',
    '140004': '没有可以错放的类目',
    '40007': '传入指定类目错误',
    '40003': '未找到类目信息',
    '40008': '未找到类目信息1',
}
NO_PERMISSION_MESSAGE = '错放无权限'
ROOT_LIMIT_MESSAGE = '一级类目商品数量超过限额'
PUBLISH_LIMITED_MESSAGE = '您的商品发布、上架权限被限制，请到淘宝网电脑端'


def _cat_id(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        raise ValueError('类目 ID 不能为空')
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError(f'类目 ID 必须是数字：{value!r}')
    return text


class GrantCategory(BaseModel):
    """授权白名单一行（品牌×类目授权，对应 qz_tb_brand_category_v2）。

    ``keywords`` 是商家自定义的「该类目对应的商品属性词」，用于属性
    匹配；留空时退化为按类目名/路径分词的启发式匹配。
    """

    model_config = ConfigDict(extra='forbid')

    cat_id: str
    cat_name: str = ''
    cat_name_path: str = ''
    leaf: bool | None = None
    level: int | None = None
    status: str | int | None = None
    cat_grant_type: str | int | None = None
    brand_id: str = ''
    brand_name: str = ''
    keywords: list[str] = Field(default_factory=list)

    @field_validator('cat_id', mode='before')
    @classmethod
    def _normalize_cat_id(cls, value: Any) -> str:
        return _cat_id(value)


class GrantBrand(BaseModel):
    """grantbrand.list 一行（品牌授权）。"""

    model_config = ConfigDict(extra='forbid')

    brand_id: str
    brand_name: str = ''
    brand_status: str | int | None = None
    brand_type: str | int | None = None
    grant_type: str | int | None = None

    @field_validator('brand_id', mode='before')
    @classmethod
    def _normalize_brand_id(cls, value: Any) -> str:
        return _cat_id(value)


class CategoryPreset(BaseModel):
    """人工预设映射：目标类目 → 合规替换类目（仍须授权且属性匹配）。"""

    model_config = ConfigDict(extra='forbid')

    target_cat_id: str
    r_cat_id: str
    cat_id: str = ''
    brand_id: str = ''

    @field_validator('target_cat_id', 'r_cat_id', mode='before')
    @classmethod
    def _normalize_ids(cls, value: Any) -> str:
        return _cat_id(value)


class CategoryFallbackConfig(BaseModel):
    """发布配置里的显式开关；``enabled`` 默认 False。

    名字沿用 categoryFallback 以保持发布配置键稳定，语义已是「核对与
    合规建议」，不再是错放。
    """

    model_config = ConfigDict(extra='forbid', populate_by_name=True)

    enabled: bool = False
    whitelist: list[GrantCategory] = Field(default_factory=list)
    brands: list[GrantBrand] = Field(default_factory=list)
    presets: list[CategoryPreset] = Field(default_factory=list)
    brand_id: str = ''
    # 预览里人工采纳/确认的合规类目；执行时回传，避免启发式两次不一致。
    selected_cat_id: str | None = None


class CategoryFallbackDecision(BaseModel):
    """一次核对结论：原类目是否授权、合规建议、原因与指引。"""

    applied: bool = False
    suggested: bool = False
    authorized: bool = False
    rule: str = 'disabled'
    original_cat_id: str = ''
    original_cat_name: str = ''
    replacement_cat_id: str | None = None
    replacement_cat_name: str = ''
    replacement_cat_name_path: str = ''
    reason: str = ''
    guidance: str = ''
    error_code: str | None = None
    candidate_count: int = 0
    matched_keywords: list[str] = Field(default_factory=list)
    unverified: list[str] = Field(default_factory=list)


_CAT_ID_KEYS = ('catId', 'cat_id', 'categoryId', 'category_id', 'cid', 'id')
_CAT_NAME_KEYS = ('catName', 'cat_name', 'categoryName', 'name')
_CAT_PATH_KEYS = (
    'catNamePath', 'cat_name_path', 'categoryNamePath', 'namePath', 'path'
)
_LEAF_KEYS = ('leaf', 'isLeaf', 'is_leaf')
_LEVEL_KEYS = ('level', 'catLevel', 'cat_level')
_STATUS_KEYS = ('status',)
_GRANT_TYPE_KEYS = ('catGrantType', 'cat_grant_type', 'grantType')
_BRAND_ID_KEYS = ('brandId', 'brand_id')
_BRAND_NAME_KEYS = ('brandName', 'brand_name')
_BRAND_STATUS_KEYS = ('brandStatus', 'brand_status')
_BRAND_TYPE_KEYS = ('brandType', 'brand_type')
_BRAND_GRANT_KEYS = ('grantType', 'grant_type')
_KEYWORD_KEYS = ('keywords', 'matchKeywords', 'attrs')
_CONTAINER_KEYS = (
    'data', 'result', 'model', 'models', 'list', 'rows', 'items',
    'grantCats', 'grantCategories', 'categories', 'catList',
    'grantBrands', 'brands', 'brandList',
)
_SPLIT_RE = re.compile(r'[/>,，、;；\s]+')


def _pick(row: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if row.get(key) is not None:
            return row[key]
    return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ('1', 'true', 'yes'):
            return True
        if low in ('0', 'false', 'no'):
            return False
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _as_status(value: Any) -> str | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (str, int)):
        return value
    return str(value)


def _as_keywords(value: Any) -> list[str]:
    if isinstance(value, str):
        return [t for t in _SPLIT_RE.split(value) if len(t) >= 2]
    if isinstance(value, (list, tuple)):
        return [str(t).strip() for t in value if str(t).strip()]
    return []


def _find_rows(
    data: Any, id_keys: Sequence[str], *, path: str = '$', depth: int = 0,
) -> tuple[list[Any], str | None, bool]:
    if depth > 6:
        return [], None, False
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (ValueError, RecursionError):
            return [], None, False
    if isinstance(data, Mapping):
        if submit_data_has_error(data):
            return [], path, True
        for key in _CONTAINER_KEYS:
            if key not in data:
                continue
            if id_keys == _CAT_ID_KEYS and key in (
                'grantBrands', 'brands', 'brandList',
            ):
                continue
            if id_keys == _BRAND_ID_KEYS and key in (
                'grantCats', 'grantCategories', 'categories', 'catList',
            ):
                continue
            found = _find_rows(
                data[key], id_keys, path=f'{path}.{key}', depth=depth + 1,
            )
            if found[1] is not None:
                return found
    if isinstance(data, list) and (
        not data or any(
            isinstance(row, Mapping) and _pick(row, id_keys) is not None
            for row in data
        )
    ):
        return data, path, False
    return [], None, False


def _parse_category_rows(rows: Sequence[Any]) -> list[GrantCategory]:
    result: dict[tuple[str, str], GrantCategory] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw_id = _pick(row, _CAT_ID_KEYS)
        try:
            cat_id = _cat_id(raw_id)
        except ValueError:
            continue
        brand_id = _pick(row, _BRAND_ID_KEYS)
        entry = GrantCategory(
            cat_id=cat_id,
            cat_name=str(_pick(row, _CAT_NAME_KEYS) or ''),
            cat_name_path=str(_pick(row, _CAT_PATH_KEYS) or ''),
            leaf=_as_bool(_pick(row, _LEAF_KEYS)),
            level=_as_int(_pick(row, _LEVEL_KEYS)),
            status=_as_status(_pick(row, _STATUS_KEYS)),
            cat_grant_type=_as_status(_pick(row, _GRANT_TYPE_KEYS)),
            brand_id=str(brand_id) if brand_id is not None else '',
            brand_name=str(_pick(row, _BRAND_NAME_KEYS) or ''),
            keywords=_as_keywords(_pick(row, _KEYWORD_KEYS)),
        )
        result.setdefault((entry.brand_id, entry.cat_id), entry)
    return list(result.values())


def _parse_brand_rows(rows: Sequence[Any]) -> list[GrantBrand]:
    result: dict[str, GrantBrand] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw_id = _pick(row, _BRAND_ID_KEYS)
        try:
            brand_id = _cat_id(raw_id)
        except ValueError:
            continue
        entry = GrantBrand(
            brand_id=brand_id,
            brand_name=str(_pick(row, _BRAND_NAME_KEYS) or ''),
            brand_status=_as_status(_pick(row, _BRAND_STATUS_KEYS)),
            brand_type=_as_status(_pick(row, _BRAND_TYPE_KEYS)),
            grant_type=_as_status(_pick(row, _BRAND_GRANT_KEYS)),
        )
        result.setdefault(entry.brand_id, entry)
    return list(result.values())


def _parse_grant_result(
    data: Any, *, brands: bool, called: bool,
    redactions: Mapping[str, str] | None,
) -> dict[str, Any]:
    id_keys = _BRAND_ID_KEYS if brands else _CAT_ID_KEYS
    endpoint = 'grantbrand.list' if brands else 'grantcat.list'
    rows, shape, rejected = _find_rows(data, id_keys)
    values = _parse_brand_rows(rows) if brands else _parse_category_rows(rows)
    invalid_rows = 0
    for row in rows:
        try:
            _cat_id(_pick(row, id_keys) if isinstance(row, Mapping) else None)
        except ValueError:
            invalid_rows += 1
    status = (
        'api_rejected' if rejected
        else 'unverified_shape' if shape is None
        else 'invalid_rows' if invalid_rows
        else 'parsed' if values
        else 'empty'
    )
    return endpoint_status(
        endpoint, status, called=called,
        fallback_reason=status if status not in ('parsed', 'empty') else None,
        rows=[] if rejected else [entry.model_dump() for entry in values],
        shape=shape,
        invalid_rows=invalid_rows,
        response_excerpt=(
            response_excerpt(data, redactions)
            if status not in ('parsed', 'empty') else None
        ),
    )


def parse_grant_categories_result(
    data: Any, *, called: bool = False,
    redactions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """归一授权类目并区分空列表、未知结构与无效行。"""
    return _parse_grant_result(
        data, brands=False, called=called, redactions=redactions,
    )


def parse_grant_brands_result(
    data: Any, *, called: bool = False,
    redactions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """归一品牌授权，并返回解析路径和脱敏诊断。"""
    return _parse_grant_result(
        data, brands=True, called=called, redactions=redactions,
    )


def parse_grant_categories(data: Any) -> list[GrantCategory]:
    result = parse_grant_categories_result(data)
    return [GrantCategory.model_validate(row) for row in result['rows']]


def parse_grant_brands(data: Any) -> list[GrantBrand]:
    result = parse_grant_brands_result(data)
    return [GrantBrand.model_validate(row) for row in result['rows']]


def _brand_ok(entry: GrantCategory | CategoryPreset, brand_id: str) -> bool:
    return not brand_id or not entry.brand_id or entry.brand_id == brand_id


def _find_entry(
    whitelist: Sequence[GrantCategory], cat_id: str, brand_id: str = ''
) -> GrantCategory | None:
    for entry in whitelist:
        if entry.cat_id == cat_id and _brand_ok(entry, brand_id):
            return entry
    return None


def _entry_keywords(entry: GrantCategory) -> list[str]:
    if entry.keywords:
        return entry.keywords
    tokens = _SPLIT_RE.split(f'{entry.cat_name} {entry.cat_name_path}')
    return list(dict.fromkeys(t for t in tokens if len(t) >= 2))


def matched_keywords(entry: GrantCategory, product_text: str) -> list[str]:
    """类目属性词与商品文本的重合（本地启发式，非平台核验）。"""
    if not product_text:
        return []
    return [k for k in _entry_keywords(entry) if k and k in product_text]


def product_text_from_state(state: GoodsState) -> str:
    """从商品标题、属性、店铺类目名与采集类目名拼出属性文本。"""
    parts: list[str] = [state.title or '', state.shopCateName or '']
    for entry in state.paramsArr:
        value = entry.get('val')
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (list, tuple)):
            parts.extend(str(item) for item in value)
    detail = state.source_detail or {}
    for key in ('category_name', 'cat_name', 'root_category_name'):
        if isinstance(detail.get(key), str):
            parts.append(detail[key])
    return ' '.join(part for part in parts if part)


def _decision(
    rule: str,
    reason: str,
    *,
    target: str = '',
    original: GrantCategory | None = None,
    replacement: GrantCategory | None = None,
    applied: bool = False,
    suggested: bool = False,
    authorized: bool = False,
    guidance: str = '',
    error_code: str | None = None,
    candidate_count: int = 0,
    matched: Sequence[str] = (),
    unverified: Sequence[str] = (),
) -> CategoryFallbackDecision:
    return CategoryFallbackDecision(
        applied=applied,
        suggested=suggested,
        authorized=authorized,
        rule=rule,
        original_cat_id=target,
        original_cat_name=original.cat_name if original else '',
        replacement_cat_id=replacement.cat_id if replacement else None,
        replacement_cat_name=replacement.cat_name if replacement else '',
        replacement_cat_name_path=(
            replacement.cat_name_path if replacement else ''
        ),
        reason=reason,
        guidance=guidance,
        error_code=error_code,
        candidate_count=candidate_count,
        matched_keywords=list(matched),
        unverified=list(unverified),
    )


def check_category(
    target_cat_id: str | int | None,
    config: CategoryFallbackConfig,
    *,
    product_text: str = '',
) -> CategoryFallbackDecision:
    """核对目标类目并给合规建议；绝不改报不相干类目。

    建议候选 = 已授权 ∩ 叶子 ∩ 品牌权限 ∩ 属性匹配。命中多个时按重合
    属性词数取最匹配（确定性，非随机）；无候选给原因与纠正/申请授权
    指引。人工采纳（selected_cat_id）或预设映射仍须通过授权+属性核对。
    """
    if not config.enabled:
        return _decision('disabled', '类目核对开关未开启（默认关闭）')
    try:
        target = _cat_id(target_cat_id)
    except ValueError:
        return _decision(
            'invalid_target',
            GRANT_ERROR_MESSAGES['40007'],
            error_code='40007',
            guidance='请填写正确的数字类目 ID',
        )
    whitelist = config.whitelist
    unverified = [SHAPE_UNVERIFIED_NOTE, MATCH_HEURISTIC_NOTE]
    original = _find_entry(whitelist, target)
    if not whitelist:
        return _decision(
            'no_whitelist',
            '授权白名单为空，无法核对；请先取数 grantcat.list 或手工录入',
            target=target,
            guidance='录入店铺已授权类目后再核对',
            unverified=unverified,
        )
    if original is not None:
        matched = matched_keywords(original, product_text)
        if matched or not product_text:
            return _decision(
                'ok',
                '目标类目已获授权，且与商品实际属性匹配，无需调整',
                target=target,
                original=original,
                authorized=True,
                matched=matched,
                unverified=unverified,
            )
        return _decision(
            'authorized_mismatch',
            '目标类目已获授权，但与商品实际属性不匹配；'
            '请人工核对类目是否准确（不自动改报不相干类目）',
            target=target,
            original=original,
            authorized=True,
            guidance='人工确认商品真实类目；如确属该类目可忽略此启发式提示',
            unverified=unverified,
        )
    if (
        config.brand_id
        and config.brands
        and all(b.brand_id != config.brand_id for b in config.brands)
    ):
        return _decision(
            'not_granted',
            f'{NO_PERMISSION_MESSAGE}：品牌 {config.brand_id} 不在授权品牌列表',
            target=target,
            error_code='40007',
            guidance=NO_MATCH_GUIDANCE,
            unverified=unverified,
        )
    if config.selected_cat_id is not None:
        entry = _find_entry(whitelist, config.selected_cat_id, config.brand_id)
        if entry is None or entry.leaf is False:
            return _decision(
                'not_granted',
                f'确认的类目 {config.selected_cat_id} 不在授权白名单',
                target=target,
                error_code='40007',
                guidance=NO_MATCH_GUIDANCE,
                unverified=unverified,
            )
        matched = matched_keywords(entry, product_text)
        if product_text and not matched:
            return _decision(
                'mismatch',
                f'确认的类目 {config.selected_cat_id} 与商品实际属性不匹配',
                target=target,
                guidance='请纠正为与商品属性相符的已授权类目',
                unverified=unverified,
            )
        return _decision(
            'confirmed',
            '使用预览中人工确认的合规类目',
            target=target,
            replacement=entry,
            applied=True,
            matched=matched,
            unverified=unverified,
        )
    for preset in config.presets:
        if preset.target_cat_id != target:
            continue
        if not _brand_ok(preset, config.brand_id):
            continue
        entry = _find_entry(whitelist, preset.r_cat_id, config.brand_id)
        if entry is None:
            return _decision(
                'not_granted',
                f'预设替换类目 {preset.r_cat_id} 不在授权白名单',
                target=target,
                error_code='40007',
                guidance=NO_MATCH_GUIDANCE,
                unverified=unverified,
            )
        matched = matched_keywords(entry, product_text)
        if product_text and not matched:
            return _decision(
                'mismatch',
                f'预设替换类目 {preset.r_cat_id} 与商品实际属性不匹配',
                target=target,
                guidance='预设映射也须属性相符；请纠正预设或商品类目',
                unverified=unverified,
            )
        return _decision(
            'preset',
            f'命中人工预设映射：{target} → {preset.r_cat_id}（已授权且属性匹配）',
            target=target,
            replacement=entry,
            applied=True,
            matched=matched,
            unverified=unverified,
        )
    candidates = [
        (entry, matched_keywords(entry, product_text))
        for entry in whitelist
        if entry.leaf is True and _brand_ok(entry, config.brand_id)
    ]
    candidates = [(entry, m) for entry, m in candidates if m]
    if not candidates:
        return _decision(
            'no_match',
            '目标类目未获授权，且没有既获授权又匹配商品属性的类目',
            target=target,
            guidance=NO_MATCH_GUIDANCE,
            unverified=unverified,
        )
    candidates.sort(key=lambda pair: (-len(pair[1]), pair[0].cat_id))
    best, matched = candidates[0]
    return _decision(
        'suggest',
        '目标类目未获授权；在已授权且匹配商品属性的类目中建议 '
        f'{best.cat_name or best.cat_id}，请人工确认后采纳或纠正',
        target=target,
        replacement=best,
        suggested=True,
        candidate_count=len(candidates),
        matched=matched,
        guidance='采纳建议前请确认商品确实属于该类目；不符请纠正或申请授权',
        unverified=unverified,
    )


def apply_category_fallback(
    state: GoodsState,
    config: CategoryFallbackConfig | None,
) -> GoodsState:
    """发布修补链钩子：把核对结论挂到 state.categoryFallback 供预览。

    只有人工确认（confirmed）或属性相符的人工预设（preset）才真正改写
    cateId；启发式建议（suggest）只展示不改报，等人工采纳。GoodsState
    允许 extra 字段，结论随 model_dump 进入现有 /api/publish/preview 的
    goods_state；提交 payload 只序列化已知字段，结论不混进提交表单。
    """
    if config is None or not config.enabled:
        return state
    decision = check_category(
        state.cateId, config, product_text=product_text_from_state(state)
    )
    fields: dict[str, Any] = {'categoryFallback': decision.model_dump()}
    if decision.applied and decision.replacement_cat_id is not None:
        fields['cateId'] = decision.replacement_cat_id
    return GoodsState.model_validate({**state.model_dump(), **fields})
