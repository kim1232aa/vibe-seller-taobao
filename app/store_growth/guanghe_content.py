"""Guanghe content drafts, redline linting, human review & own-store page readback.

Implements ``04-content-traffic.md`` §1, ``09-guanghe-review-lessons.md``, and
``templates.md`` §4:
  - 4:3:2:1 topic rotation & 30-day template calendar.
  - Strict machine-reject redline linter (zero brand-spec stacking, zero
    fulfillment promises, zero CS/DM/WeChat/phone/URL steering, zero ad-law
    extreme claims, three-element pre-publish check).
  - Re-edit budget protection and account-abnormal hard stop.
  - Human-only review confirmation before interacting with store browser.
  - Store Guanghe page readback via ``resolve_session_for_store`` while
    honestly marking ``GUANGHE_PUBLISH_ADAPTER_VERIFIED = False`` so no
    unverified PC Guanghe form selectors are ever fabricated or clicked blindly.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.store_growth.errors import StoreGrowthError
from app.store_growth.guanghe_media import (
    build_publish_bundle_zip,
    render_knowledge_card,
    safe_card_path,
)
from app.store_growth.storage import GrowthStore, get_growth_root, now_iso

GUANGHE_HOME_URL = 'https://guanghe.taobao.com/'
GUANGHE_PUBLISH_ADAPTER_VERIFIED = False
_NAMESPACE = 'guanghe_drafts'

TopicType = Literal['selection', 'science', 'pitfall', 'daily']
TOPIC_META: dict[str, dict[str, Any]] = {
    'selection': {'label': '选型指南', 'target_ratio': 0.40},
    'science': {'label': '参数科普', 'target_ratio': 0.30},
    'pitfall': {'label': '场景/避坑', 'target_ratio': 0.20},
    'daily': {'label': '日常/实拍', 'target_ratio': 0.10},
}

CALENDAR_TEMPLATES: tuple[dict[str, str], ...] = (
    {
        'week': 'W1',
        'day': '周一',
        'topic_type': 'pitfall',
        'title': '新手选购主机避坑 3 个要点对照',
        'outline': '列举选型前必须核对的口径、材质与量程 3 个关键问题（纯知识，无导流）',
    },
    {
        'week': 'W1',
        'day': '周三',
        'topic_type': 'science',
        'title': 'PT100 与 TP100 温度传感器有什么区别',
        'outline': '解释标准分度号与常见误写差异，以及线制/插入深度的确认方法',
    },
    {
        'week': 'W1',
        'day': '周五',
        'topic_type': 'daily',
        'title': '实验室玻璃件打包加固细节实拍记录',
        'outline': '展示缓冲封装结构与发货前外观复核要点（不写履约时效承诺）',
    },
    {
        'week': 'W2',
        'day': '周一',
        'topic_type': 'selection',
        'title': '常规款 vs 数显恒速款选型对照表',
        'outline': '按转速稳定性、扭矩需求与连续运行时长给出场景分支',
    },
    {
        'week': 'W2',
        'day': '周三',
        'topic_type': 'pitfall',
        'title': '真空度上不去常见的 5 个原因逐一排查',
        'outline': '从密封垫、接口卡箍、管路老化与泵油状态给出编号排查顺序',
    },
    {
        'week': 'W3',
        'day': '周一',
        'topic_type': 'selection',
        'title': '1L / 2L / 5L 容量反应釜怎么选不浪费',
        'outline': '说明有效装液系数与留空比，按单批投料量对照选型',
    },
    {
        'week': 'W3',
        'day': '周三',
        'topic_type': 'science',
        'title': '四氟与 304 不锈钢配件耐腐蚀性对比',
        'outline': '用适用/谨慎/禁用三态列举酸碱溶剂、温度上限与机械强度差异',
    },
    {
        'week': 'W4',
        'day': '周一',
        'topic_type': 'selection',
        'title': '常见法兰与卡箍口径测量速查 3 步法',
        'outline': '教读者自行量取外径与中心距，避免买错密封圈或夹具',
    },
)

_REDLINE_RULES: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        'contact_leak',
        'error',
        '正文严禁出现手机号、微信号、QQ 号或站外链接/域名',
        re.compile(
            r'(?<!\d)1[3-9]\d[-]?\d{4}[-]?\d{4}(?!\d)'
            r'|0\d{2,3}-\d{7,8}'
            r'|微信|V信|wx|QQ|加我|\+v|同号|公众号|二维码'
            r'|https?://|www\.|[a-z0-9-]+\.(?:com|cn|net|org|top)\b',
            re.I,
        ),
    ),
    (
        'supply_promise',
        'error',
        '正文严禁包含供应、发货时效或促销承诺（应留给商品详情页和服务标）',
        re.compile(
            r'现货|速发|48\s*[hH小时]+(?:内)?发|全规格(?:成套)?|包邮|免费开票'
            r'|工厂直销|厂家直销|品质保证|优惠价|秒杀|下单立减',
            re.I,
        ),
    ),
    (
        'cs_redirect',
        'error',
        '正文严禁客服导流或弱引导留资（改为客观测量或自查步骤）',
        re.compile(
            r'联系客服|发给客服|找客服|问客服|客服核对|留言聊聊|评论区扣|私聊|私信领',
            re.I,
        ),
    ),
    (
        'ops_jargon',
        'error',
        '正文严禁出现运营黑话或营销自述',
        re.compile(r'双写词|接搜索流量|全口径|牛皮癣'),
    ),
    (
        'extreme_claim',
        'error',
        '正文不得包含广告法绝对化极限用语',
        re.compile(r'全网第一|绝对|最牛|顶级|极品|国家级|唯一|100%有效|包治'),
    ),
)

_GUANGHE_READBACK_JS = r"""() => {
  const visible = el => !!el && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden';
  const body = document.body ? (document.body.innerText || '') : '';
  const challenge = [...document.querySelectorAll(
    '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="punish"], iframe[src*="captcha"]'
  )].some(visible);
  if (challenge || /punish|captcha|__x5sec/i.test(location.href)) {
    return { error: 'human_required', href: location.href };
  }
  if (/login(?:myseller)?\.taobao\.com/.test(location.hostname) ||
      [...document.querySelectorAll('#login, #login-box, .login-box')].some(visible)) {
    return { error: 'session_unavailable', href: location.href };
  }
  const accountAbnormal = /账号处于异常状态|账号异常|禁言|限流处罚/.test(body);
  const statuses = ['公域审核不通过', '公域审核中', '含过多营销及商业信息', '基础美观不达标', '已发布', '审核通过']
    .filter(token => body.includes(token));
  return {
    href: location.href,
    title: document.title || '',
    account_abnormal: accountAbnormal,
    observed_statuses: statuses,
    body_excerpt: body.slice(0, 20000),
  };
}"""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CardPoint(StrictModel):
    label: str = Field(min_length=1, max_length=60)
    detail: str = Field(min_length=1, max_length=240)
    tone: Literal['good', 'caution', 'avoid', 'neutral'] = 'neutral'


class GuangheDraftInput(StrictModel):
    draft_id: str | None = Field(default=None, max_length=80)
    topic_type: TopicType = 'selection'
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=1500)
    item_ids: list[str] = Field(default_factory=list, max_length=20)
    topics: list[str] = Field(default_factory=list, max_length=10)
    creator_declaration: str = Field(
        default='个人观点，仅供参考', max_length=80
    )
    card_points: list[CardPoint] = Field(default_factory=list, max_length=8)
    rejection_reason: Literal['none', 'marketing', 'aesthetics', 'account_abnormal'] = 'none'
    reedit_count: int = Field(default=0, ge=0, le=20)
    render_card: bool = True

    @field_validator('item_ids')
    @classmethod
    def _validate_item_ids(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value:
            text = str(raw).strip()
            if not re.fullmatch(r'[1-9][0-9]{0,39}', text):
                raise ValueError(f'关联商品 ID 必须是数字：{raw!r}')
            if text not in cleaned:
                cleaned.append(text)
        return cleaned


class GuangheApproveRequest(StrictModel):
    confirmed: bool = False
    confirmation: str = ''
    checked_title: bool = False
    checked_body: bool = False
    checked_items_and_declaration: bool = False


class GuangheReadbackSnapshot(StrictModel):
    url: str
    found: bool
    status_text: str = ''
    account_abnormal: bool = False
    excerpt: str = ''


class GuanghePageGateway(Protocol):
    supports_submit: bool

    async def readback_post(self, title: str) -> GuangheReadbackSnapshot: ...

    async def submit_post(self, draft: dict[str, Any]) -> GuangheReadbackSnapshot: ...


def _is_trusted_guanghe_url(url: str) -> bool:
    parts = urlsplit(str(url))
    host = (parts.hostname or '').lower()
    return parts.scheme == 'https' and (
        host == 'guanghe.taobao.com' or host.endswith('.guanghe.taobao.com')
    )


class StoreGuangheBrowserGateway:
    """Read-back adapter on the store's own logged-in Guanghe page."""

    supports_submit = GUANGHE_PUBLISH_ADAPTER_VERIFIED

    def __init__(self, store: Any) -> None:
        self.store = store

    async def readback_post(self, title: str) -> GuangheReadbackSnapshot:
        from app.main_3_4.session_provider import (  # noqa: PLC0415
            resolve_session_for_store,
        )

        opened, cleanup = await resolve_session_for_store(
            self.store,
            route_url=GUANGHE_HOME_URL,
            verified_route='guanghe_store_page',
        )
        if opened is None:
            raise StoreGrowthError(
                'session_unavailable',
                '请先打开已绑定的店铺浏览器并登录千牛/光合平台（SSO 共享登录态）。',
                status_code=409,
            )
        try:
            page = getattr(opened.driver, 'page', None) or opened.driver
            if not _is_trusted_guanghe_url(getattr(page, 'url', '')):
                raise StoreGrowthError(
                    'session_unavailable',
                    '当前页面未停留在店铺光合后台，请人工打开 guanghe.taobao.com 核对。',
                    status_code=409,
                )
            data = await page.evaluate(_GUANGHE_READBACK_JS)
            if isinstance(data, dict) and data.get('error'):
                code = str(data['error'])
                msg = (
                    '光合页面出现验证码或风控，请在店铺浏览器人工处理。'
                    if code == 'human_required'
                    else '光合页面未登录，请先在店铺浏览器完成登录。'
                )
                raise StoreGrowthError(code, msg, status_code=409)
            excerpt = str((data or {}).get('body_excerpt') or '')
            statuses = (data or {}).get('observed_statuses') or []
            return GuangheReadbackSnapshot(
                url=str((data or {}).get('href') or GUANGHE_HOME_URL),
                found=bool(title.strip() and title.strip() in excerpt),
                status_text='、'.join(str(s) for s in statuses) or '页面已读取',
                account_abnormal=bool((data or {}).get('account_abnormal')),
                excerpt=excerpt[:400],
            )
        finally:
            if cleanup is not None:
                await cleanup()

    async def submit_post(self, draft: dict[str, Any]) -> GuangheReadbackSnapshot:
        del draft
        raise StoreGrowthError(
            'adapter_unverified',
            'PC 端光合发布页编辑器控件与素材上传流程尚未在真实店铺核实，'
            '为避免浪费有限编辑重提机会，已阻止盲目提交；'
            '请下载草稿与 1440×1440 知识卡片后在本店光合页面人工发布，'
            '提交后再点「从本店页面回读核验」。',
            status_code=409,
        )


def lint_guanghe_content(draft: GuangheDraftInput) -> dict[str, Any]:
    """Validate Guanghe draft against 04 & 09 redlines without external calls."""
    errors: list[str] = []
    warnings: list[str] = []
    combined_chunks = [draft.title, draft.body]
    for pt in draft.card_points:
        combined_chunks.extend([pt.label, pt.detail])
    combined = '\n'.join(combined_chunks)

    for code, severity, message, pattern in _REDLINE_RULES:
        hits = sorted(set(pattern.findall(combined)))
        if hits:
            detail = f'{message}（命中: {", ".join(hits[:4])}）'
            if severity == 'error':
                errors.append(f'[{code}] {detail}')
            else:
                warnings.append(f'[{code}] {detail}')

    body_len = len(draft.body.strip())
    if body_len > 1000:
        errors.append(f'正文长度 {body_len} 超过光合编辑器上限 1000 字')
    elif body_len < 120:
        warnings.append(f'正文偏短（{body_len} 字），建议约 300 字纯知识科普')

    if not draft.item_ids:
        warnings.append(
            '未填写关联商品 ID：PC 端光合 2.0 发布后无编辑入口，发布前务必挂对关联商品'
        )
    if not draft.creator_declaration.strip():
        errors.append('缺少必填「创作者声明」（如：个人观点，仅供参考）')

    blocked_by_account = draft.rejection_reason == 'account_abnormal'
    if blocked_by_account:
        errors.append(
            '已标记账号异常状态：请立即停止消耗编辑重提次数，回到千牛卖家中心排查体检与违规记录'
        )
    if draft.reedit_count >= 2:
        warnings.append(
            f'本篇已编辑重提 {draft.reedit_count} 次，剩余机会极少，请先全部清干净再操作'
        )
    if draft.rejection_reason == 'aesthetics':
        warnings.append(
            '上次因「基础美观不达标」被拒：切勿使用带水印/促销条的商品主图，请使用纯白底 PIL 知识图表'
        )

    return {
        'passed': not errors,
        'body_chars': body_len,
        'max_body_chars': 1000,
        'errors': errors,
        'warnings': warnings,
        'blocked_by_account': blocked_by_account,
        'three_elements': {
            'has_title': bool(draft.title.strip()),
            'has_clean_body': not errors and body_len > 0,
            'has_associated_items': bool(draft.item_ids),
            'has_declaration': bool(draft.creator_declaration.strip()),
        },
    }


def topic_balance_summary(drafts: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare stored draft distribution against the 4:3:2:1 rotation target."""
    counts = {key: 0 for key in TOPIC_META}
    for row in drafts:
        t = str(row.get('topic_type') or '')
        if t in counts:
            counts[t] += 1
    total = sum(counts.values())
    return {
        'total': total,
        'breakdown': [
            {
                'topic_type': key,
                'label': meta['label'],
                'count': counts[key],
                'actual_ratio': round(counts[key] / total, 2) if total else 0.0,
                'target_ratio': meta['target_ratio'],
            }
            for key, meta in TOPIC_META.items()
        ],
    }


def _short_id(draft_id: str) -> str:
    return draft_id.split('-')[0][:8]


def _save_draft_sync(
    store_id: str,
    owner_id: str,
    body: GuangheDraftInput,
    growth_store: GrowthStore,
    growth_root: Path,
) -> dict[str, Any]:
    lint = lint_guanghe_content(body)
    draft_id = (body.draft_id or '').strip() or str(uuid4())
    existing = (
        growth_store.get(_NAMESPACE, store_id, draft_id, owner_id=owner_id)
        if body.draft_id
        else None
    )
    if existing is not None and existing.get('state') in ('submitting', 'published'):
        raise StoreGrowthError(
            'draft_locked', '已提交或已发布的草稿不可直接覆写，请新建草稿'
        )
    created_at = (
        str(existing.get('created_at'))
        if existing and existing.get('created_at')
        else now_iso()
    )

    card_meta: dict[str, Any] | None = (
        existing.get('card') if existing else None
    )
    if body.render_card and not lint['errors']:
        card_path = safe_card_path(growth_root, draft_id)
        card_meta = render_knowledge_card(
            title=body.title,
            topic_label=TOPIC_META[body.topic_type]['label'],
            points=[pt.model_dump() for pt in body.card_points],
            output_path=card_path,
        )

    state = 'reviewed' if lint['passed'] else 'draft'
    if lint['blocked_by_account']:
        state = 'blocked_account'

    record = {
        'id': draft_id,
        'store_id': store_id,
        'owner_id': owner_id,
        'topic_type': body.topic_type,
        'topic_label': TOPIC_META[body.topic_type]['label'],
        'title': body.title.strip(),
        'body': body.body.strip(),
        'item_ids': list(body.item_ids),
        'topics': [t.strip() for t in body.topics if t.strip()],
        'creator_declaration': body.creator_declaration.strip(),
        'card_points': [pt.model_dump() for pt in body.card_points],
        'rejection_reason': body.rejection_reason,
        'reedit_count': body.reedit_count,
        'lint': lint,
        'card': card_meta,
        'state': state,
        'confirmation': f'确认光合草稿 {_short_id(draft_id)}',
        'readback': existing.get('readback') if existing else None,
        'publish_adapter_verified': GUANGHE_PUBLISH_ADAPTER_VERIFIED,
        'created_at': created_at,
        'updated_at': now_iso(),
    }
    growth_store.save(_NAMESPACE, record, owner_id=owner_id)
    return public_guanghe_draft(record)


def public_guanghe_draft(draft: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in draft.items() if k != 'owner_id'}
    if isinstance(out.get('card'), dict):
        out['card'] = {
            k: v for k, v in out['card'].items() if k != 'path'
        }
        out['has_card'] = True
    else:
        out['has_card'] = False
    return out


async def save_guanghe_draft(
    store_id: str,
    owner_id: str,
    body: GuangheDraftInput,
    growth_store: GrowthStore,
    *,
    growth_root: Path | None = None,
) -> dict[str, Any]:
    root = growth_root or get_growth_root()
    return await asyncio.to_thread(
        _save_draft_sync, store_id, owner_id, body, growth_store, root
    )


async def list_guanghe_drafts(
    store_id: str, owner_id: str, growth_store: GrowthStore
) -> dict[str, Any]:
    rows = await asyncio.to_thread(
        growth_store.list_records, _NAMESPACE, store_id, owner_id=owner_id
    )
    public_rows = [public_guanghe_draft(r) for r in rows]
    return {
        'drafts': public_rows,
        'balance': topic_balance_summary(public_rows),
        'publish_adapter_verified': GUANGHE_PUBLISH_ADAPTER_VERIFIED,
    }


async def get_guanghe_draft(
    store_id: str, owner_id: str, draft_id: str, growth_store: GrowthStore
) -> dict[str, Any]:
    row = await asyncio.to_thread(
        growth_store.get, _NAMESPACE, store_id, draft_id, owner_id=owner_id
    )
    if row is None:
        raise StoreGrowthError(
            'draft_not_found', '找不到此店铺的光合内容草稿', status_code=404
        )
    return row


async def render_draft_card(
    store_id: str,
    owner_id: str,
    draft_id: str,
    growth_store: GrowthStore,
    *,
    growth_root: Path | None = None,
) -> dict[str, Any]:
    row = await get_guanghe_draft(store_id, owner_id, draft_id, growth_store)
    draft_in = GuangheDraftInput(
        draft_id=row['id'],
        topic_type=row['topic_type'],
        title=row['title'],
        body=row['body'],
        item_ids=row.get('item_ids', []),
        topics=row.get('topics', []),
        creator_declaration=row.get('creator_declaration', '个人观点，仅供参考'),
        card_points=[CardPoint.model_validate(p) for p in row.get('card_points', [])],
        rejection_reason=row.get('rejection_reason', 'none'),
        reedit_count=row.get('reedit_count', 0),
        render_card=True,
    )
    lint = lint_guanghe_content(draft_in)
    if not lint['passed']:
        raise StoreGrowthError(
            'redline_blocked',
            '草稿存在红线问题，清理后才能渲染知识图卡：' + '；'.join(lint['errors']),
            status_code=400,
        )
    root = growth_root or get_growth_root()
    card_path = safe_card_path(root, draft_id)
    meta = await asyncio.to_thread(
        render_knowledge_card,
        title=draft_in.title,
        topic_label=TOPIC_META[draft_in.topic_type]['label'],
        points=[pt.model_dump() for pt in draft_in.card_points],
        output_path=card_path,
    )
    row['card'] = meta
    row['lint'] = lint
    row['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_guanghe_draft(row)


async def export_guanghe_bundle(
    store_id: str,
    owner_id: str,
    draft_id: str,
    growth_store: GrowthStore,
    *,
    growth_root: Path | None = None,
) -> bytes:
    row = await get_guanghe_draft(store_id, owner_id, draft_id, growth_store)
    root = growth_root or get_growth_root()
    card_path = safe_card_path(root, draft_id)
    return await asyncio.to_thread(
        build_publish_bundle_zip,
        row,
        card_path=card_path if await asyncio.to_thread(card_path.is_file) else None,
    )


async def approve_guanghe_draft(
    store_id: str,
    owner_id: str,
    draft_id: str,
    body: GuangheApproveRequest,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    row = await get_guanghe_draft(store_id, owner_id, draft_id, growth_store)
    if row['state'] in ('approved', 'submitting', 'published'):
        return public_guanghe_draft(row)
    lint = row.get('lint') or {}
    if not lint.get('passed'):
        raise StoreGrowthError(
            'redline_blocked', '草稿尚未通过红线检查或账号异常锁死，不可批准发布'
        )
    if not (
        body.checked_title
        and body.checked_body
        and body.checked_items_and_declaration
    ):
        raise StoreGrowthError(
            'checklist_incomplete',
            'PC 光合 2.0 发布后无编辑入口：请逐项勾选核对标题、纯知识正文、关联商品与声明',
        )
    if not body.confirmed or body.confirmation != row['confirmation']:
        raise StoreGrowthError(
            'confirmation_required', '请输入准确的确认文字以批准该篇光合内容'
        )
    row['state'] = 'approved'
    row['approved_at'] = now_iso()
    row['updated_at'] = row['approved_at']
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_guanghe_draft(row)


async def submit_guanghe_draft(
    store_id: str,
    owner_id: str,
    draft_id: str,
    gateway: GuanghePageGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    row = await get_guanghe_draft(store_id, owner_id, draft_id, growth_store)
    if row['state'] != 'approved':
        raise StoreGrowthError(
            'approval_required', '必须先完成三要素核对与人工批准后才可提交'
        )
    if not getattr(gateway, 'supports_submit', False):
        row['state'] = 'manual_pending'
        row['updated_at'] = now_iso()
        await asyncio.to_thread(
            growth_store.save, _NAMESPACE, row, owner_id=owner_id
        )
        raise StoreGrowthError(
            'adapter_unverified',
            'PC 端光合发布表单控件尚未在真实店铺核实，为保护有限编辑重提次数，未自动提交；'
            '请下载内容包在本店 guanghe.taobao.com 页面核对后发布，然后点击回读核验。',
            status_code=409,
        )

    claimed = await asyncio.to_thread(
        growth_store.claim,
        _NAMESPACE,
        row,
        expected_states=('approved',),
        target_state='submitting',
        owner_id=owner_id,
    )
    if not claimed:
        return public_guanghe_draft(
            await get_guanghe_draft(store_id, owner_id, draft_id, growth_store)
        )
    snap = await gateway.submit_post(row)
    readback = await gateway.readback_post(row['title'])
    row['readback'] = readback.model_dump()
    row['submitted_url'] = snap.url
    row['state'] = (
        'published'
        if (readback.found and not readback.account_abnormal)
        else 'needs_review'
    )
    row['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_guanghe_draft(row)


async def readback_guanghe_draft(
    store_id: str,
    owner_id: str,
    draft_id: str,
    gateway: GuanghePageGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    row = await get_guanghe_draft(store_id, owner_id, draft_id, growth_store)
    snap = await gateway.readback_post(row['title'])
    row['readback'] = snap.model_dump()
    if snap.account_abnormal:
        row['state'] = 'blocked_account'
    elif snap.found and row['state'] in ('approved', 'manual_pending', 'submitting', 'needs_review'):
        row['state'] = 'published'
    row['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_guanghe_draft(row)
