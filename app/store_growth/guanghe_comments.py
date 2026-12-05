"""Own-store Guanghe comment inspection queue and single-reply authorization.

Implements ``04-content-traffic.md`` §1 & §4, ``05-automation.md`` Channel 4,
and ``templates.md`` §7:
  - Strictly scoped to the bound store's own Guanghe posts/comments.
  - Marks ``ask_everybody`` (问大家) and ``trade_review`` (评价管理) as
    ``manual_only`` because Web Seller Center redirects them to item lists.
  - Separates author self-comments (e.g. carrying a ``删除`` action), idle
    chatter, after-sales complaints, uncertain items, and real inquiries.
  - Enforces a hard redline filter on every reply (zero phone numbers, WeChat,
    QQ, external links, or mass-promo spam).
  - Strictly single-comment authorization and submission (no batch marketing or
    bulk replies) with one-way claim & readback verification, and honest
    ``COMMENT_REPLY_ADAPTER_VERIFIED = False`` status for unverified live DOM.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.main_3_4.llm_repair import FieldSpec, SchemaSpec
from app.store_growth.errors import StoreGrowthError
from app.store_growth.guanghe_content import GUANGHE_HOME_URL
from app.store_growth.llm_judge import JudgeCaller, run_structured_judge
from app.store_growth.storage import GrowthStore, now_iso

COMMENT_REPLY_ADAPTER_VERIFIED = False
_NAMESPACE = 'guanghe_comments'

CommentSurface = Literal['guanghe_comment', 'ask_everybody', 'trade_review']
TriageCategory = Literal[
    'inquiry',
    'uncertain',
    'skip_chitchat',
    'after_sales_negative',
    'author_self',
    'manual_only',
]

REPLY_TEMPLATES: dict[str, dict[str, str]] = {
    'inquiry': {
        'label': '询价类',
        'text': (
            '您好，该系列常规规格都有覆盖。方便说明一下您的使用场景和接口/容量要求，'
            '我帮您核对适配型号~'
        ),
    },
    'params': {
        'label': '确认参数类',
        'text': (
            '这款规格在商品详情页「参数表」里有完整标注；如果已有主机设备，'
            '也可以把接口口径或型号告诉我，帮您确认是否通用。'
        ),
    },
    'b2b_order': {
        'label': '单位采购/跟单类',
        'text': (
            '批量或单位采购支持按配置核算报价、对公转账与开具增值税发票，'
            '常规质保一年。方便通过站内私信告知型号和数量，这边为您整理明细。'
        ),
    },
}

_REPLY_REDLINE_RE = re.compile(
    r'(?<!\d)1[3-9]\d[-]?\d{4}[-]?\d{4}(?!\d)'
    r'|0\d{2,3}-\d{7,8}'
    r'|微信|V信|wx|QQ|加我|\+v|同号|公众号|二维码'
    r'|https?://|www\.|[a-z0-9-]+\.(?:com|cn|net|org|top)\b'
    r'|返现|好评返|加群|刷单',
    re.I,
)
_NEGATIVE_RE = re.compile(
    r'差评|退货|退款|破损|漏气|坏了|不能用|投诉|假货|骗子|维权|不给解决|态度差'
)
_B2B_RE = re.compile(
    r'发票|开票|专票|普票|对公|报销|高校|科研|批量|采购|报价单|合同|质保'
)
_PARAMS_RE = re.compile(
    r'通用|适配|口径|接口|尺寸|型号|规格|材质|耐温|电压|功率|参数|怎么量|多大|多厚|几升'
)
_INQUIRY_RE = re.compile(
    r'[?？]|多少钱|什么价|报价|怎么卖|有货吗|能用吗|怎么选|推荐|请问'
)
_CHITCHAT_RE = re.compile(
    r'^(?:666|不错|挺好|好看|赞|支持|收藏了|路过|看看|打卡|学到了|谢谢|感谢|👍+|👏+|🙂+)[！!。~]*$'
)

_COMMENT_SCAN_JS = r"""() => {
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
  const rows = [];
  const candidates = document.querySelectorAll(
    '[data-comment-id], [class*="commentItem"], [class*="CommentItem"], li, tr'
  );
  for (const el of candidates) {
    if (!visible(el)) continue;
    const text = (el.innerText || '').trim();
    if (!text || text.length > 600) continue;
    const cid = el.getAttribute('data-comment-id') || '';
    const hasDelete = [...el.querySelectorAll('button, a, span')]
      .some(node => (node.innerText || '').trim() === '删除');
    if (cid || hasDelete) {
      rows.push({
        comment_id: cid,
        text,
        has_delete_action: hasDelete,
      });
    }
  }
  return {
    href: location.href,
    title: document.title || '',
    rows: rows.slice(0, 100),
    body_excerpt: body.slice(0, 3000),
  };
}"""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CommentIngestItem(StrictModel):
    comment_id: str = Field(min_length=1, max_length=100)
    post_id: str = Field(default='', max_length=100)
    post_title: str = Field(default='', max_length=160)
    post_store_id: str = Field(default='', max_length=100)
    surface: CommentSurface = 'guanghe_comment'
    author_name: str = Field(default='', max_length=80)
    content: str = Field(min_length=1, max_length=1000)
    created_at: str = Field(default='', max_length=60)
    is_author_self: bool = False
    has_delete_action: bool = False
    already_replied: bool = False


class CommentIngestRequest(StrictModel):
    comments: list[CommentIngestItem] = Field(min_length=1, max_length=100)
    use_ai: bool = False
    profile_id: str | None = Field(default=None, max_length=120)
    model_override: str | None = Field(default=None, max_length=120)


class CommentDraftUpdate(StrictModel):
    reply_text: str = Field(min_length=1, max_length=500)


class SingleCommentAuthorizeRequest(StrictModel):
    comment_id: str = Field(min_length=1, max_length=100)
    reply_text: str = Field(min_length=1, max_length=500)
    confirmed: bool = False
    confirmation: str = ''


class CommentGateway(Protocol):
    supports_submit: bool

    async def scan_store_comments(self) -> dict[str, Any]: ...

    async def submit_single_reply(
        self, *, comment_id: str, post_id: str, reply_text: str
    ) -> dict[str, Any]: ...

    async def readback_comment(
        self, *, comment_id: str, reply_text: str
    ) -> dict[str, Any]: ...


class StoreGuangheCommentGateway:
    """Read-only comment scanner/readback on the store's own Guanghe page."""

    supports_submit = COMMENT_REPLY_ADAPTER_VERIFIED

    def __init__(self, store: Any) -> None:
        self.store = store

    async def _eval_guanghe(self) -> dict[str, Any]:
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
                '请先打开已绑定的店铺浏览器并登录千牛/光合平台。',
                status_code=409,
            )
        try:
            page = getattr(opened.driver, 'page', None) or opened.driver
            host = (urlsplit(str(getattr(page, 'url', ''))).hostname or '').lower()
            if not (host == 'guanghe.taobao.com' or host.endswith('.guanghe.taobao.com')):
                raise StoreGrowthError(
                    'session_unavailable',
                    '当前页面不在本店光合后台，请手动进入 guanghe.taobao.com 后重试。',
                    status_code=409,
                )
            data = await page.evaluate(_COMMENT_SCAN_JS)
            if isinstance(data, dict) and data.get('error'):
                code = str(data['error'])
                msg = (
                    '光合页面出现验证码或滑块，请在店铺浏览器人工处理。'
                    if code == 'human_required'
                    else '光合页面未登录，请先在店铺浏览器完成登录。'
                )
                raise StoreGrowthError(code, msg, status_code=409)
            return data if isinstance(data, dict) else {}
        finally:
            if cleanup is not None:
                await cleanup()

    async def scan_store_comments(self) -> dict[str, Any]:
        return await self._eval_guanghe()

    async def submit_single_reply(
        self, *, comment_id: str, post_id: str, reply_text: str
    ) -> dict[str, Any]:
        del comment_id, post_id, reply_text
        raise StoreGrowthError(
            'adapter_unverified',
            '光合评论区回复提交控件尚未在真实店铺核实，已阻止盲目提交；'
            '请复制下方通过合规校验的授权回复，在已打开的光合评论区粘贴发送后点击回读核验。',
            status_code=409,
        )

    async def readback_comment(
        self, *, comment_id: str, reply_text: str
    ) -> dict[str, Any]:
        data = await self._eval_guanghe()
        excerpt = str(data.get('body_excerpt') or '')
        snippet = reply_text.strip()[:24]
        found = bool(snippet and snippet in excerpt)
        return {
            'url': str(data.get('href') or GUANGHE_HOME_URL),
            'comment_id': comment_id,
            'found': found,
            'excerpt': excerpt[:400],
        }


def validate_comment_reply_text(reply_text: str) -> list[str]:
    """Enforce zero phone, WeChat, QQ, external URL, or spam phrases."""
    text = (reply_text or '').strip()
    issues: list[str] = []
    if not text:
        issues.append('回复内容不能为空')
        return issues
    if len(text) > 500:
        issues.append('回复内容不得超过 500 字')
    if hits := _REPLY_REDLINE_RE.findall(text):
        issues.append(
            '严禁在逛逛/评论回复中出现手机号、微信号、QQ、外链或促销返现诱导词'
            f'（命中: {", ".join(sorted(set(hits[:4])))}）'
        )
    return issues


def _reply_hash(comment_id: str, reply_text: str) -> str:
    raw = f'{comment_id}:{reply_text.strip()}'
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _deterministic_triage(item: CommentIngestItem) -> dict[str, Any]:
    if item.surface != 'guanghe_comment':
        return {
            'triage': 'manual_only',
            'confidence': 1.0,
            'reply_allowed': False,
            'manual_only': True,
            'template_key': '',
            'draft_reply': '',
            'reason': '「问大家」与评价管理仅在千牛 PC/手机客户端可达，Web 端不自动回复',
        }
    if item.is_author_self or item.has_delete_action:
        return {
            'triage': 'author_self',
            'confidence': 1.0,
            'reply_allowed': False,
            'manual_only': False,
            'template_key': '',
            'draft_reply': '',
            'reason': '作者历史自评（含删除操作或同主体账号），自动跳过',
        }
    text = item.content.strip()
    if _NEGATIVE_RE.search(text):
        return {
            'triage': 'after_sales_negative',
            'confidence': 0.9,
            'reply_allowed': False,
            'manual_only': True,
            'template_key': '',
            'draft_reply': '',
            'reason': '疑似中差评或售后问题，须在 48 小时内由人工通过旺旺/电话沟通解决',
        }
    if _CHITCHAT_RE.match(text):
        return {
            'triage': 'skip_chitchat',
            'confidence': 0.85,
            'reply_allowed': False,
            'manual_only': False,
            'template_key': '',
            'draft_reply': '',
            'reason': '普通闲聊/互动，不发送模板垃圾回复',
        }
    if _B2B_RE.search(text):
        return {
            'triage': 'inquiry',
            'confidence': 0.85,
            'reply_allowed': True,
            'manual_only': False,
            'template_key': 'b2b_order',
            'draft_reply': REPLY_TEMPLATES['b2b_order']['text'],
            'reason': '单位采购/开票跟单咨询，匹配合规站内私信模板草稿',
        }
    if _PARAMS_RE.search(text):
        return {
            'triage': 'inquiry',
            'confidence': 0.85,
            'reply_allowed': True,
            'manual_only': False,
            'template_key': 'params',
            'draft_reply': REPLY_TEMPLATES['params']['text'],
            'reason': '参数/适配型号咨询，匹配参数确认模板草稿',
        }
    if _INQUIRY_RE.search(text):
        return {
            'triage': 'inquiry',
            'confidence': 0.78,
            'reply_allowed': True,
            'manual_only': False,
            'template_key': 'inquiry',
            'draft_reply': REPLY_TEMPLATES['inquiry']['text'],
            'reason': '询价/选型类提问，匹配询价模板草稿',
        }
    return {
        'triage': 'uncertain',
        'confidence': 0.4,
        'reply_allowed': True,
        'manual_only': False,
        'template_key': 'params',
        'draft_reply': '',
        'reason': '语义拿不准（置信度 < 0.5），生成待人工审阅项，须人工撰写/确认回复',
    }


async def _ai_triage_if_needed(
    item: CommentIngestItem,
    base: dict[str, Any],
    *,
    caller: JudgeCaller | None,
    profile_id: str | None,
    model_override: str | None,
) -> dict[str, Any]:
    if base['triage'] not in ('uncertain', 'inquiry'):
        return base
    schema = SchemaSpec(
        root_type='object',
        fields=(
            FieldSpec(
                'category',
                'str',
                required=True,
                enum=('inquiry', 'params', 'b2b_order', 'chitchat', 'after_sales', 'uncertain'),
            ),
            FieldSpec(
                'confidence', 'number', required=True, min_value=0.0, max_value=1.0
            ),
            FieldSpec('reason', 'str', required=True, non_empty=True),
        ),
        allow_additional_fields=True,
    )
    prompt = (
        '请对以下淘宝逛逛店铺自己帖子下的买家评论做分类，输出 1 个 JSON 对象：'
        '{category, confidence, reason}。\n'
        f'标题：{item.post_title}\n评论：{item.content}'
    )
    data, _model, _rounds = await run_structured_judge(
        prompt,
        schema,
        caller=caller,
        profile_id=profile_id,
        model_override=model_override,
    )
    conf = float(data['confidence'])
    cat = str(data['category'])
    if conf < 0.5 or cat == 'uncertain':
        return {
            **base,
            'triage': 'uncertain',
            'confidence': conf,
            'draft_reply': '',
            'reason': f'AI 判定低置信（{conf:.2f}），按 SOP 转人工审阅：{data["reason"]}',
        }
    if cat == 'chitchat':
        return {
            **base,
            'triage': 'skip_chitchat',
            'confidence': conf,
            'reply_allowed': False,
            'draft_reply': '',
            'reason': f'AI 判定为普通闲聊：{data["reason"]}',
        }
    if cat == 'after_sales':
        return {
            **base,
            'triage': 'after_sales_negative',
            'confidence': conf,
            'reply_allowed': False,
            'manual_only': True,
            'draft_reply': '',
            'reason': f'AI 判定涉售后/差评，转人工旺旺处理：{data["reason"]}',
        }
    tpl_key = cat if cat in REPLY_TEMPLATES else 'inquiry'
    return {
        **base,
        'triage': 'inquiry',
        'confidence': conf,
        'reply_allowed': True,
        'template_key': tpl_key,
        'draft_reply': REPLY_TEMPLATES[tpl_key]['text'],
        'reason': str(data['reason']),
    }


def public_comment(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != 'owner_id'}


async def ingest_store_comments(
    store_id: str,
    owner_id: str,
    req: CommentIngestRequest,
    growth_store: GrowthStore,
    *,
    caller: JudgeCaller | None = None,
) -> dict[str, Any]:
    """Ingest and triage real comments belonging strictly to *store_id*."""
    saved: list[dict[str, Any]] = []
    for item in req.comments:
        if item.post_store_id.strip() and item.post_store_id.strip() != store_id:
            raise StoreGrowthError(
                'cross_store_comment_forbidden',
                f'评论 {item.comment_id} 归属店铺 {item.post_store_id} 与当前店铺不符，禁止跨店入队',
                status_code=400,
            )
        existing = await asyncio.to_thread(
            growth_store.get, _NAMESPACE, store_id, item.comment_id, owner_id=owner_id
        )
        triage = _deterministic_triage(item)
        if req.use_ai:
            triage = await _ai_triage_if_needed(
                item,
                triage,
                caller=caller,
                profile_id=req.profile_id,
                model_override=req.model_override,
            )
        if item.already_replied or (existing and existing.get('state') == 'replied'):
            state = 'replied'
        elif not triage['reply_allowed']:
            state = 'skipped'
        elif triage['draft_reply']:
            state = 'drafted'
        else:
            state = 'pending'

        record = {
            'id': item.comment_id,
            'comment_id': item.comment_id,
            'store_id': store_id,
            'owner_id': owner_id,
            'post_id': item.post_id.strip(),
            'post_title': item.post_title.strip(),
            'surface': item.surface,
            'author_name': item.author_name.strip(),
            'content': item.content.strip(),
            'is_author_self': item.is_author_self or item.has_delete_action,
            'triage': triage['triage'],
            'confidence': triage['confidence'],
            'reply_allowed': triage['reply_allowed'],
            'manual_only': triage['manual_only'],
            'triage_reason': triage['reason'],
            'template_key': triage['template_key'],
            'draft_reply': (
                existing.get('draft_reply')
                if existing and existing.get('draft_reply') and state != 'replied'
                else triage['draft_reply']
            ),
            'state': state,
            'confirmation': f'确认单条回复 {item.comment_id}',
            'authorized_hash': existing.get('authorized_hash') if existing else None,
            'readback': existing.get('readback') if existing else None,
            'created_at': item.created_at or (existing.get('created_at') if existing else now_iso()),
            'updated_at': now_iso(),
        }
        await asyncio.to_thread(
            growth_store.save, _NAMESPACE, record, owner_id=owner_id
        )
        saved.append(public_comment(record))
    return {'items': saved, 'count': len(saved)}


async def list_store_comments(
    store_id: str, owner_id: str, growth_store: GrowthStore
) -> dict[str, Any]:
    rows = await asyncio.to_thread(
        growth_store.list_records, _NAMESPACE, store_id, owner_id=owner_id
    )
    items = [public_comment(r) for r in rows]
    pending = [
        r for r in items if r.get('reply_allowed') and r.get('state') in ('pending', 'drafted', 'authorized')
    ]
    return {
        'items': items,
        'pending_count': len(pending),
        'reply_adapter_verified': COMMENT_REPLY_ADAPTER_VERIFIED,
        'templates': REPLY_TEMPLATES,
    }


async def scan_store_comments_from_browser(
    store_id: str,
    owner_id: str,
    gateway: CommentGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    """Read visible Guanghe comments from the store's own browser session."""
    raw = await gateway.scan_store_comments()
    parsed: list[CommentIngestItem] = []
    for idx, row in enumerate(raw.get('rows') or [], start=1):
        text = str(row.get('text') or '').strip()
        if not text:
            continue
        cid = str(row.get('comment_id') or '').strip() or f'scan-{idx}'
        parsed.append(
            CommentIngestItem(
                comment_id=cid,
                post_title=str(raw.get('title') or '店铺光合内容'),
                post_store_id=store_id,
                surface='guanghe_comment',
                content=text,
                has_delete_action=bool(row.get('has_delete_action')),
                is_author_self=bool(row.get('has_delete_action')),
            )
        )
    if not parsed:
        return {
            'items': [],
            'count': 0,
            'page_url': str(raw.get('href') or GUANGHE_HOME_URL),
            'note': '当前光合页面未识别到带标识的评论行，可粘贴导出评论列表入队核对',
        }
    res = await ingest_store_comments(
        store_id,
        owner_id,
        CommentIngestRequest(comments=parsed),
        growth_store,
    )
    return {**res, 'page_url': str(raw.get('href') or GUANGHE_HOME_URL)}


async def update_comment_draft(
    store_id: str,
    owner_id: str,
    comment_id: str,
    body: CommentDraftUpdate,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    row = await asyncio.to_thread(
        growth_store.get, _NAMESPACE, store_id, comment_id, owner_id=owner_id
    )
    if row is None:
        raise StoreGrowthError('comment_not_found', '找不到该条店铺评论', status_code=404)
    if not row.get('reply_allowed') or row.get('manual_only'):
        raise StoreGrowthError(
            'reply_not_allowed',
            f'该记录不可在 Web 自动回复（{row.get("triage_reason", "")}）',
        )
    if row.get('state') == 'replied':
        raise StoreGrowthError('already_replied', '该评论已回复，不能重复回复')
    if issues := validate_comment_reply_text(body.reply_text):
        raise StoreGrowthError('redline_blocked', '；'.join(issues), status_code=400)
    row['draft_reply'] = body.reply_text.strip()
    row['state'] = 'drafted'
    row['authorized_hash'] = None
    row['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_comment(row)


async def authorize_single_reply(
    store_id: str,
    owner_id: str,
    body: SingleCommentAuthorizeRequest,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    """Explicitly authorize ONE single comment reply (never batch)."""
    row = await asyncio.to_thread(
        growth_store.get, _NAMESPACE, store_id, body.comment_id, owner_id=owner_id
    )
    if row is None:
        raise StoreGrowthError('comment_not_found', '找不到该条店铺评论', status_code=404)
    if not row.get('reply_allowed') or row.get('manual_only'):
        raise StoreGrowthError(
            'reply_not_allowed',
            f'该记录被阻断回复（{row.get("triage_reason", "")}）',
        )
    if row.get('state') == 'replied':
        raise StoreGrowthError('already_replied', '该评论已完成回复，不允许重复发送')
    if issues := validate_comment_reply_text(body.reply_text):
        raise StoreGrowthError('redline_blocked', '；'.join(issues), status_code=400)
    expected_confirm = f'确认单条回复 {body.comment_id}'
    if not body.confirmed or body.confirmation != expected_confirm:
        raise StoreGrowthError(
            'confirmation_required', f'请精确输入单条授权文字：{expected_confirm}'
        )
    row['draft_reply'] = body.reply_text.strip()
    row['authorized_hash'] = _reply_hash(body.comment_id, body.reply_text)
    row['authorized_at'] = now_iso()
    row['state'] = 'authorized'
    row['updated_at'] = row['authorized_at']
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_comment(row)


async def submit_single_reply(
    store_id: str,
    owner_id: str,
    comment_id: str,
    gateway: CommentGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    """Submit ONE authorized comment reply via a verified gateway."""
    row = await asyncio.to_thread(
        growth_store.get, _NAMESPACE, store_id, comment_id, owner_id=owner_id
    )
    if row is None:
        raise StoreGrowthError('comment_not_found', '找不到该条店铺评论', status_code=404)
    if row.get('state') == 'replied':
        return public_comment(row)
    if row.get('state') != 'authorized' or not row.get('authorized_hash'):
        raise StoreGrowthError(
            'authorization_required', '必须先完成人工单条授权后才能发送回复'
        )
    reply_text = str(row.get('draft_reply') or '').strip()
    if _reply_hash(comment_id, reply_text) != row.get('authorized_hash'):
        raise StoreGrowthError('stale_authorization', '回复草稿已改动，请重新单条授权')
    if issues := validate_comment_reply_text(reply_text):
        raise StoreGrowthError('redline_blocked', '；'.join(issues), status_code=400)

    if not getattr(gateway, 'supports_submit', False):
        row['state'] = 'manual_pending'
        row['updated_at'] = now_iso()
        await asyncio.to_thread(
            growth_store.save, _NAMESPACE, row, owner_id=owner_id
        )
        raise StoreGrowthError(
            'adapter_unverified',
            '光合评论区回复提交控件尚未在真实店铺核实，已保存单条合规授权草稿；'
            '请复制话术在已打开的本店光合评论区人工粘贴发送后点「回读核验」。',
            status_code=409,
        )

    claimed = await asyncio.to_thread(
        growth_store.claim,
        _NAMESPACE,
        row,
        expected_states=('authorized',),
        target_state='submitting',
        owner_id=owner_id,
    )
    if not claimed:
        latest = await asyncio.to_thread(
            growth_store.get, _NAMESPACE, store_id, comment_id, owner_id=owner_id
        )
        assert latest is not None
        return public_comment(latest)

    await gateway.submit_single_reply(
        comment_id=comment_id,
        post_id=str(row.get('post_id') or ''),
        reply_text=reply_text,
    )
    readback = await gateway.readback_comment(
        comment_id=comment_id, reply_text=reply_text
    )
    row['readback'] = readback
    row['state'] = 'replied' if readback.get('found') else 'needs_review'
    row['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_comment(row)


async def readback_single_reply(
    store_id: str,
    owner_id: str,
    comment_id: str,
    gateway: CommentGateway,
    growth_store: GrowthStore,
) -> dict[str, Any]:
    row = await asyncio.to_thread(
        growth_store.get, _NAMESPACE, store_id, comment_id, owner_id=owner_id
    )
    if row is None:
        raise StoreGrowthError('comment_not_found', '找不到该条店铺评论', status_code=404)
    reply_text = str(row.get('draft_reply') or '').strip()
    readback = await gateway.readback_comment(
        comment_id=comment_id, reply_text=reply_text
    )
    row['readback'] = readback
    if readback.get('found') and row.get('state') in (
        'authorized',
        'manual_pending',
        'submitting',
        'needs_review',
    ):
        row['state'] = 'replied'
    row['updated_at'] = now_iso()
    await asyncio.to_thread(
        growth_store.save, _NAMESPACE, row, owner_id=owner_id
    )
    return public_comment(row)
