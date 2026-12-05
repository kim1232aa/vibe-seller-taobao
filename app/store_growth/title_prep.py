"""Title candidate preparation, 60-byte validation, ranking & ledger exports."""

from __future__ import annotations

import csv
from functools import lru_cache
import importlib.util
import io
from pathlib import Path
import re
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.store_growth.errors import StoreGrowthError
from app.store_growth.storage import now_iso

TITLE_CDP_ADAPTER_VERIFIED = False
_NON_PHYSICAL_RE = re.compile(
    r'运费补差|补差价|补运费|差价专拍|定制专拍|定金专拍|邮费链接|赠品专拍|专拍链接|非实物'
)
_ITEM_ID_RE = re.compile(r'^[1-9][0-9]{0,39}$')
_FACT_TOKENS = (
    '304不锈钢',
    '316不锈钢',
    '316L',
    '不锈钢',
    '四氟',
    'PTFE',
    '聚四氟乙烯',
    '高硼硅',
    '防爆',
    '定制',
    '数显',
    '电动升降',
    '无刷',
    'IP65',
)

_SCRIPTS_DIR = (
    Path(__file__).resolve().parents[1]
    / 'skills_v2'
    / 'qianniu-growth'
    / 'scripts'
)


@lru_cache(maxsize=1)
def load_title_validator():
    path = _SCRIPTS_DIR / 'title_validator.py'
    spec = importlib.util.spec_from_file_location(
        'store_growth_title_validator', path
    )
    if spec is None or spec.loader is None:
        raise StoreGrowthError(
            'missing_script', '缺少 title_validator.py 校验脚本', status_code=500
        )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@lru_cache(maxsize=1)
def load_quality_parser():
    path = _SCRIPTS_DIR / 'quality_score_parser.py'
    spec = importlib.util.spec_from_file_location(
        'store_growth_quality_parser', path
    )
    if spec is None or spec.loader is None:
        raise StoreGrowthError(
            'missing_script',
            '缺少 quality_score_parser.py 解析脚本',
            status_code=500,
        )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class TitleCandidateInput(StrictModel):
    item_id: str = Field(pattern=r'^[1-9][0-9]{0,39}$')
    current_title: str = Field(min_length=1, max_length=200)
    guide_title: str = Field(default='', max_length=120)
    total_sales: int | None = Field(default=None, ge=0)
    sales_30d: int | None = Field(default=None, ge=0)
    attributes: str = Field(default='', max_length=1000)
    skus: list[str] = Field(default_factory=list, max_length=100)
    verified_facts: list[str] = Field(default_factory=list, max_length=100)
    core_keyword: str = Field(default='', max_length=60)
    target_keyword: str = Field(default='', max_length=80)
    current_rank: str = Field(default='', max_length=80)
    competitor_titles: list[str] = Field(default_factory=list, max_length=20)
    observation: str = Field(default='', max_length=500)
    segments: dict[str, str] = Field(default_factory=dict)
    candidate_titles: list[str] = Field(default_factory=list, max_length=6)
    candidate_guide_titles: list[str] = Field(default_factory=list, max_length=4)
    is_non_physical: bool = False
    base_score: int | None = Field(default=None, ge=0, le=100)
    fuyou_score: int | None = Field(default=None, ge=0, le=100)

    @field_validator('candidate_titles')
    @classmethod
    def _clean_candidates(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for raw in value:
            text = str(raw or '').strip()
            if text and text not in out:
                out.append(text)
        return out


class TitlePrepareRequest(StrictModel):
    on_sale_text: str = Field(default='', max_length=300_000)
    items: list[TitleCandidateInput] = Field(default_factory=list, max_length=200)
    recently_optimized_ids: list[str] = Field(default_factory=list, max_length=5000)
    batch_limit: int = Field(default=10, ge=1, le=20)


class TitleJudgeRequest(TitlePrepareRequest):
    profile_id: str | None = Field(default=None, max_length=120)
    model_override: str | None = Field(default=None, max_length=120)
    task_label: str = Field(
        default='批量标题补词 | 目标：提升搜索命中与自然排名',
        max_length=200,
    )
    guide_only_if_full: bool = True


class TitleConfirmRequest(StrictModel):
    confirmed: bool = False
    confirmation: str = ''


class TitleEditorSnapshot(StrictModel):
    item_id: str
    title: str
    guide_title: str = ''
    form_errors: int = 0
    success_url: str = ''
    has_success_text: bool = False


class TitleWriteGateway(Protocol):
    supports_write: bool

    async def read_editor(self, item_id: str) -> TitleEditorSnapshot | None: ...

    async def write_and_submit(
        self,
        item_id: str,
        *,
        expected_old_title: str,
        new_title: str,
        new_guide_title: str = '',
    ) -> TitleEditorSnapshot: ...


class UnverifiedTitleGateway:
    """Default store gateway: reads if opened, blocks unverified live writes."""

    supports_write = TITLE_CDP_ADAPTER_VERIFIED

    def __init__(self, store: Any) -> None:
        self.store = store

    async def read_editor(self, item_id: str) -> TitleEditorSnapshot | None:
        from app.item_manage.browser_gateway import open_gateway  # noqa: PLC0415

        async with open_gateway(self.store) as gateway:
            snap = await gateway.read_item(item_id, 'on_sale')
            if snap is None:
                snap = await gateway.read_item(item_id, 'inventory')
            if snap is None:
                return None
            return TitleEditorSnapshot(item_id=snap.item_id, title=snap.title)

    async def write_and_submit(
        self,
        item_id: str,
        *,
        expected_old_title: str,
        new_title: str,
        new_guide_title: str = '',
    ) -> TitleEditorSnapshot:
        del item_id, expected_old_title, new_title, new_guide_title
        raise StoreGrowthError(
            'adapter_unverified',
            '千牛 v2 编辑页标题写入选择器尚未在真实店铺核实，已阻止盲目提交；'
            '请导出台账或使用「Excel 批量修改」官方导入通道完成更新。',
            status_code=409,
        )


def _sales_label(total_sales: int | None, sales_30d: int | None) -> str:
    total_txt = str(total_sales) if total_sales is not None else '未知'
    d30_txt = str(sales_30d) if sales_30d is not None else '未知'
    return f'累计{total_txt}/30日{d30_txt}'


def _authenticity_warnings(
    candidate_title: str, item: TitleCandidateInput
) -> list[str]:
    evidence = ' '.join([
        item.current_title,
        item.attributes,
        ' '.join(item.skus),
        ' '.join(item.verified_facts),
    ]).lower()
    missing = [
        tok
        for tok in _FACT_TOKENS
        if tok.lower() in candidate_title.lower()
        and tok.lower() not in evidence
    ]
    if not missing:
        return []
    return [
        f'保真核对提醒：候选含 {", ".join(missing)}，未在现标题/属性/SKU 中找到依据'
    ]


def _validate_candidate_entry(
    tv: Any,
    key: str,
    title: str,
    item: TitleCandidateInput,
    *,
    is_baseline: bool = False,
) -> dict[str, Any]:
    report = tv.validate_title(
        title,
        core_keyword=item.core_keyword,
        segments=item.segments or None,
    )
    warnings = list(report['warnings'])
    if not is_baseline:
        warnings.extend(_authenticity_warnings(title, item))
    return {
        'key': key,
        'title': title,
        'is_baseline': is_baseline,
        'ok': bool(report['ok']),
        'byte_len': int(report['byte_len']),
        'max_bytes': int(report['max_bytes']),
        'remaining_bytes': int(report['remaining_bytes']),
        'mobile_preview': str(report['mobile_preview']),
        'core_in_mobile': report['core_in_mobile'],
        'segments': report['segments'],
        'errors': list(report['errors']),
        'warnings': warnings,
    }


def _collect_items(req: TitlePrepareRequest) -> list[TitleCandidateInput]:
    items = list(req.items)
    seen_ids = {it.item_id for it in items}
    if req.on_sale_text.strip():
        parser = load_quality_parser()
        parsed = parser.parse_sell_manage_text(req.on_sale_text)
        classified = parser.classify_items(parsed)['items']
        for row in classified:
            iid = str(row.get('item_id') or '').strip()
            if not _ITEM_ID_RE.match(iid) or iid in seen_ids:
                continue
            title = str(row.get('title') or '').strip()
            if not title:
                continue
            seen_ids.add(iid)
            items.append(
                TitleCandidateInput(
                    item_id=iid,
                    current_title=title,
                    total_sales=row.get('total_sales'),
                    sales_30d=row.get('sales_30d'),
                    base_score=row.get('base_score'),
                    fuyou_score=row.get('fuyou_score'),
                )
            )
    return items


def prepare_title_batch(req: TitlePrepareRequest) -> dict[str, Any]:
    """Filter, rank by cumulative sales, and validate title candidates."""
    tv = load_title_validator()
    raw_items = _collect_items(req)
    recent_set = {str(i).strip() for i in req.recently_optimized_ids if i.strip()}

    eligible: list[tuple[tuple[int, int], dict[str, Any]]] = []
    skipped: list[dict[str, str]] = []

    for item in raw_items:
        if item.is_non_physical or _NON_PHYSICAL_RE.search(item.current_title):
            skipped.append({
                'item_id': item.item_id,
                'title': item.current_title,
                'reason': '非实物链接（运费补差/赠品/定制专拍），永久不入队',
            })
            continue
        if item.item_id in recent_set:
            skipped.append({
                'item_id': item.item_id,
                'title': item.current_title,
                'reason': '台账近期已优化，跳过防重复改写扰动权重',
            })
            continue

        cur_bytes = tv.taobao_byte_len(item.current_title)
        options = [
            _validate_candidate_entry(
                tv, 'A', item.current_title, item, is_baseline=True
            )
        ]
        letters = ['B', 'C', 'D', 'E', 'F', 'G']
        for idx, cand in enumerate(item.candidate_titles):
            if cand == item.current_title or idx >= len(letters):
                continue
            options.append(_validate_candidate_entry(tv, letters[idx], cand, item))

        guide_checks = [
            tv.validate_guide_title(g)
            for g in (
                ([item.guide_title] if item.guide_title.strip() else [])
                + [c for c in item.candidate_guide_titles if c.strip()]
            )
        ]

        item_notes: list[str] = []
        if cur_bytes <= 12:
            item_notes.append(
                '极短老标题：请先经「商品主图目检 + 详情页问问AI + 店铺分类与SKU」三重核实实物再改写'
            )
        if cur_bytes >= 58 and options[0]['ok'] and not options[0]['warnings']:
            item_notes.append(
                '现标题已满/近满 60 字节且结构健康：如无高价值缺词，可维持现标题并转补品牌/型号/导购标题'
            )

        sort_key = (
            item.total_sales if item.total_sales is not None else -1,
            item.sales_30d if item.sales_30d is not None else -1,
        )
        eligible.append((
            sort_key,
            {
                'item': item.model_dump(),
                'current_bytes': cur_bytes,
                'sales_label': _sales_label(item.total_sales, item.sales_30d),
                'options': options,
                'guide_checks': guide_checks,
                'notes': item_notes,
            },
        ))

    eligible.sort(key=lambda pair: pair[0], reverse=True)
    ranked = [entry for _, entry in eligible[: req.batch_limit]]
    total_leader = max(
        ranked, key=lambda e: e['item'].get('total_sales') or -1, default=None
    )
    d30_leader = max(
        ranked, key=lambda e: e['item'].get('sales_30d') or -1, default=None
    )
    return {
        'queue': ranked,
        'skipped': skipped,
        'sales_leaders': {
            'total_sales_top': total_leader['item']['item_id']
            if total_leader and total_leader['item'].get('total_sales') is not None
            else None,
            'sales_30d_top': d30_leader['item']['item_id']
            if d30_leader and d30_leader['item'].get('sales_30d') is not None
            else None,
        },
        'total_input': len(raw_items),
        'queued_count': len(ranked),
        'skipped_count': len(skipped),
    }


def build_jev_request_payload(
    entry: dict[str, Any],
    *,
    index: int,
    total: int,
    task_label: str,
) -> dict[str, Any]:
    """Build the 11-batch-title-jev-sop §4 structured Jev decision payload."""
    item = entry['item']
    criteria = {
        opt['key']: (
            f'维持现标题（{opt["byte_len"]}/60B）：{opt["title"]}'
            if opt['key'] == 'A'
            else (
                f'候选{opt["key"]}（{opt["byte_len"]}/60B, '
                f'{"校验通过" if opt["ok"] else "有错误:" + ";".join(opt["errors"])}）：'
                f'{opt["title"]}'
            )
        )
        for opt in entry['options']
    }
    return {
        'state': {
            'task': f'{task_label} · 第{index}/{total}件',
            'item': {
                'id': item['item_id'],
                '现标题': item['current_title'],
                '现字节': entry['current_bytes'],
                '销量': entry['sales_label'],
                '属性': item.get('attributes') or '未提供',
                'SKU': item.get('skus') or [],
                '导购标题': item.get('guide_title') or '',
            },
            'searchReality': {
                '目标词': item.get('target_keyword')
                or item.get('core_keyword')
                or '',
                '现位次': item.get('current_rank') or '未记录',
                '竞品': item.get('competitor_titles') or [],
                '观察': item.get('observation') or '',
            },
            'constraints': '≤60字节（汉字=2，ASCII=1）；仅改标题；描述真实；保留核心规格词',
        },
        'questions': {
            'newTitle': {
                'type': 'choice',
                'instructions': '终选最优新标题',
                'criteria': criteria,
            },
            'execute': {
                'type': 'choice',
                'instructions': '该调整是否值得执行提交（低风险且收益明确）',
                'criteria': {
                    '执行': '字节利用率或高搜词覆盖明显提升，且真实无误，值得修改',
                    '维持': '现标题已满字节且结构完整，或候选存在虚假词/提升不明，保持不动',
                },
            },
        },
    }


def export_title_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Export batch_candidates.json, ledger.md, ledger.csv and Excel edit items."""
    parser = load_quality_parser()
    cols = parser.LEDGER_COLUMNS
    approved = [
        d for d in plan.get('decisions', []) if d['gate'] == 'approve_candidate'
    ]
    candidates_json = [
        {
            'item_id': d['item_id'],
            'title': d['chosen_title'],
            'guide_title': d.get('guide_title') or None,
        }
        for d in approved
    ]
    ledger_rows = [
        {
            'item_id': d['item_id'],
            'old_title': d['old_title'],
            'new_title': d['chosen_title']
            if d['gate'] == 'approve_candidate'
            else '',
            'guide_title': d.get('guide_title') or '',
            'base_score': '',
            'fuyou_score': '',
            'issues': d['gate_reason'],
            'attr_updates': '',
            'video_status': '',
            'status': 'approved_draft'
            if d['gate'] == 'approve_candidate'
            else 'hold',
            'updated_at': plan.get('updated_at', now_iso()),
        }
        for d in plan.get('decisions', [])
    ]
    md_lines = [
        '# 批量标题两轮评审台账',
        '',
        '| ' + ' | '.join(cols) + ' |',
        '| ' + ' | '.join('---' for _ in cols) + ' |',
    ]
    for row in ledger_rows:
        cells = [
            str(row.get(c, '')).replace('\n', ' ').replace('|', r'\|')
            for c in cols
        ]
        md_lines.append('| ' + ' | '.join(cells) + ' |')

    csv_buf = io.StringIO()
    writer = csv.DictWriter(csv_buf, fieldnames=cols, lineterminator='\n')
    writer.writeheader()
    for row in ledger_rows:
        writer.writerow({c: row.get(c, '') for c in cols})

    excel_edits = [
        {'item_id': d['item_id'], 'fields': {'商品标题': d['chosen_title']}}
        for d in approved
    ]
    return {
        'plan_id': plan['id'],
        'approved_count': len(approved),
        'candidates_json': candidates_json,
        'ledger_md': '\n'.join(md_lines) + '\n',
        'ledger_csv': csv_buf.getvalue(),
        'excel_edits': excel_edits,
        'cdp_adapter_verified': TITLE_CDP_ADAPTER_VERIFIED,
    }
