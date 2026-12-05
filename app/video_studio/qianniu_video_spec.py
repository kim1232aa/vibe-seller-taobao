"""Verified live Qianniu main-image video selectors, JS probes & Yinhe parser.

Live reconnaissance notes (verified live on real Qianniu seller session,
2026-12-03, strictly read-only — no live video upload or submit was run):
1. ``SellManage/all_sucai`` only has 1:1 and 3:4 image columns (no video).
2. ``material-center/material-management`` (``sellerMaterialDataListV2``)
   carries ``itemVideo`` (``component='union_material_column_ic_main_video'``)
   with ``templateId=None`` (so Yinhe ``form/save.do`` is not used) and
   clicking the cell opens a read-only ``MaterialDetail_drawer`` panel.
   However, ``itemVideo.defaultValue.materialGroup[0].list[].bizId`` matches
   ``publish.htm`` ``formValues.auctionVideos[].videoId`` 1:1 (verified live).
3. Real main-image video upload/binding lives on the item edit page:
   ``https://upload.taobao.com/auction/publish/edit.htm?item_num_id={id}&auto=false&itemId={id}``
   (redirects to ``https://item.upload.taobao.com/sell/v2/publish.htm``):
   - Field container: ``#sell-field-auctionVideos`` (verified live; distinct
     from ``#sell-field-afterSaleVideoNew``).
   - Live page requirement text:
     ``视频要求：时长5秒-5分钟以内；宽高比支持1:1、3:4、9:16, 最多可上传5个``.
   - Empty slot: ``#sell-field-auctionVideos .sell-component-single-video.emptyVideo``
     (text ``上传视频``; remains rendered while bound count < 5).
   - Clicking the empty slot opens ``.next-dialog.wdeDialog.wde-select-sucai``
     embedding iframe ``https://sucai.wangpu.taobao.com/videoSelector.htm``
     (NOT ``sucai-selector-ng`` used by images).
   - Inside ``videoSelector.htm``:
     * Real file input exists: ``input[type="file"][name="file"]`` with
       ``accept=".wmv,.avi,.mpg,.mpeg,.3gp,.mov,.mp4,..."``.
     * Upload trigger ``button:has-text("本地上传")`` opens a native file
       chooser directly (``expect_file_chooser``).
     * Cards match ``[class*="VideoList--videoItem--"]``; clicking the card
       body checks it and enables ``button:has-text("确认上传")``
       (``确认上传(0)`` -> ``确认上传(1)``).
   - Submit button: ``button:has-text("提交宝贝信息")``.
4. [UNVERIFIED LIVE - real upload & submit forbidden during reconnaissance]:
   - Post-upload progress/transcode text inside ``videoSelector.htm`` and
     whether a newly uploaded card prepends immediately or needs search/reload.
   - Optional smart-cut modal (``无需优化，直接上传``) after ``确认上传``.
   - Redirect to ``success.htm?primaryId={item_id}`` after clicking submit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.main_3_4.http_mtop import extract_punish_url
from app.video_studio import VideoStudioError

EDIT_ITEM_URL_TEMPLATE = (
    'https://upload.taobao.com/auction/publish/edit.htm'
    '?item_num_id={item_id}&auto=false&itemId={item_id}'
)
YINHE_QUERY_URL = 'https://sale.taobao.com/dpss/yinhe/list/query.do'

VIDEO_FIELD_SELECTOR = '#sell-field-auctionVideos'
EMPTY_VIDEO_SLOT_SELECTOR = (
    '#sell-field-auctionVideos .sell-component-single-video.emptyVideo'
)
PICKER_DIALOG_SELECTOR = '.next-dialog.wdeDialog.wde-select-sucai'
PICKER_IFRAME_SUBSTRING = 'videoSelector'
LOCAL_UPLOAD_BTN_SELECTOR = 'button:has-text("本地上传")'
FILE_INPUT_SELECTOR = 'input[type="file"][name="file"]'
VIDEO_SEARCH_INPUT_SELECTOR = 'input[placeholder="搜索视频名称/ID"]'
VIDEO_CARD_SELECTOR = '[class*="VideoList--videoItem--"]'
CONFIRM_UPLOAD_BTN_SELECTOR = 'button:has-text("确认上传")'
SUBMIT_ITEM_BTN_SELECTOR = 'button:has-text("提交宝贝信息")'
SMART_CUT_SKIP_TEXT = '无需优化，直接上传'

CHECK_FRAME_STATE_JS = """() => {
  const href = location.href || '';
  const body = document.body ? (document.body.innerText || '') : '';
  const chSel = '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="/punish"], .nc-container';
  const chEl = [...document.querySelectorAll(chSel)]
    .find(el => el.getClientRects().length > 0);
  const punishIframe = document.querySelector('iframe[src*="/punish"]');
  const loginEl = document.querySelector('#login, #login-box, .login-box');
  const hasChallenge = /\\b(?:punish|captcha|verify)\\b|__x5sec/i.test(location.pathname)
    || Boolean(chEl);
  const hasLogin = /^login(?:myseller)?\\.taobao\\.com$/i.test(location.hostname)
    || Boolean(loginEl)
    || body.includes('亲，请登录')
    || body.includes('密码登录')
    || body.includes('扫码登录');
  return {
    href,
    hasChallenge,
    hasLogin,
    punishSrc: punishIframe ? (punishIframe.getAttribute('src') || '') : '',
    bodySample: body.slice(0, 400),
  };
}"""

READ_AUCTION_VIDEOS_JS = """() => {
  const gs = window.GlobalStore;
  const eng = gs && gs.engine;
  const fv = (eng && typeof eng.getModels === 'function'
    ? eng.getModels('formValues') : null)
    || (window.Json && window.Json.models && window.Json.models.formValues)
    || {};
  const list = Array.isArray(fv.auctionVideos) ? fv.auctionVideos : [];
  const comp = (eng && typeof eng.getComponent === 'function'
    ? eng.getComponent('auctionVideos') : null);
  const props = (comp && typeof comp.getProps === 'function'
    ? comp.getProps() : null)
    || (window.Json && window.Json.components
      && window.Json.components.auctionVideos
      && window.Json.components.auctionVideos.props)
    || {};
  const field = document.getElementById('sell-field-auctionVideos');
  const emptySlots = field
    ? field.querySelectorAll('.sell-component-single-video.emptyVideo').length
    : 0;
  const filledSlots = field
    ? field.querySelectorAll('.sell-component-single-video:not(.emptyVideo)').length
    : 0;
  const videos = list.map(entry => {
    const info = (entry && entry.videoInfo) || {};
    const tip = (entry && entry.tip) || {};
    const vid = entry && (entry.videoId || info.videoId || '');
    return {
      videoId: vid ? String(vid) : '',
      videoUrl: info.videoUrl ? String(info.videoUrl) : '',
      auditStatus: tip.text ? String(tip.text) : '',
    };
  }).filter(x => x.videoId);
  return {
    foundField: Boolean(field),
    title: typeof fv.title === 'string' ? fv.title : '',
    maxItems: Number(props.maxItems) || 5,
    emptySlots,
    filledSlots,
    videos,
  };
}"""

READ_VIDEO_CARDS_JS = """() => {
  const cards = [...document.querySelectorAll('[class*="VideoList--videoItem--"]')];
  return cards.map((card, idx) => {
    const img = card.querySelector('img');
    const title = (img && (img.getAttribute('title') || img.getAttribute('alt')))
      || '';
    const txt = (card.innerText || '').trim();
    const firstLine = txt.split(/\\r?\\n/)[0] || '';
    const checked = Boolean(
      card.querySelector('input[type="checkbox"]:checked')
      || card.querySelector('.next-checkbox-wrapper.checked')
    );
    return {
      index: idx,
      title: (title || firstLine).trim(),
      text: txt.slice(0, 160),
      checked,
    };
  });
}"""

PREP_SUBMIT_JS = """() => {
  const ov = document.getElementById('browser-skill-overlay');
  if (ov) ov.remove();
  if (document.activeElement && typeof document.activeElement.blur === 'function') {
    document.activeElement.blur();
  }
  const btn = [...document.querySelectorAll('button')]
    .find(b => (b.innerText || '').trim() === '提交宝贝信息');
  if (!btn) return {found: false};
  btn.scrollIntoView({block: 'center'});
  return {found: true, disabled: Boolean(btn.disabled)};
}"""


@dataclass(frozen=True)
class QianniuVideoItemSnapshot:
    """Snapshot of bound main-image videos on a Qianniu product."""

    item_id: str
    title: str = ''
    video_ids: tuple[str, ...] = ()
    filled_count: int = 0
    empty_slots: int = 1
    max_items: int = 5
    audit_statuses: tuple[str, ...] = ()


@dataclass(frozen=True)
class VideoBindReceipt:
    """Result of uploading and binding a video inside the edit form."""

    staged_video_id: str | None = None
    before_video_ids: tuple[str, ...] = ()
    after_stage_video_ids: tuple[str, ...] = ()
    matched_card_title: str = ''


@dataclass(frozen=True)
class VideoSubmitReceipt:
    """Result of clicking submit on the Qianniu item edit page."""

    submitted: bool
    success_url: str | None = None
    primary_id: str | None = None


@dataclass(frozen=True)
class VideoReadbackResult:
    """Verified post-reload readback outcome."""

    matched: bool
    observed_video_ids: tuple[str, ...] = ()
    new_video_ids: tuple[str, ...] = ()
    audit_status: str | None = None
    detail: str = ''


def build_edit_item_url(item_id: str) -> str:
    """Return the Qianniu v2 item edit URL for *item_id*."""
    return EDIT_ITEM_URL_TEMPLATE.format(item_id=item_id.strip())


def classify_item_video_observation(
    payload: Mapping[str, Any], item_id: str
) -> tuple[str, tuple[str, ...]]:
    """Return ``present``, ``missing``, or ``unknown`` without guessing.

    A row that was not returned, or a returned row without the ``itemVideo``
    field, stays ``unknown``. An explicit empty video list is ``missing``.
    """
    data = payload.get('data')
    root = data if isinstance(data, Mapping) else payload
    rows = root.get('list')
    if rows is None:
        rows = root.get('dataSource')
    if rows is None:
        rows = root.get('rows')
    if not isinstance(rows, list):
        return 'unknown', ()
    clean_id = item_id.strip()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        domain = row.get('domainInfo')
        domain_id = (
            str(domain.get('domainId') or '').strip()
            if isinstance(domain, Mapping)
            else str(row.get('itemId') or '').strip()
        )
        if domain_id != clean_id:
            continue
        saw_field = False
        ids: list[str] = []
        for group in row.get('material') or ():
            if not isinstance(group, Mapping):
                continue
            for vo in group.get('formVOList') or ():
                if not isinstance(vo, Mapping):
                    continue
                form = vo.get('form')
                items = (
                    form.get('items') if isinstance(form, Mapping) else ()
                ) or ()
                for item in items:
                    if (
                        not isinstance(item, Mapping)
                        or item.get('name') != 'itemVideo'
                    ):
                        continue
                    saw_field = True
                    val = item.get('defaultValue')
                    if val is None:
                        val = item.get('value')
                    if not isinstance(val, Mapping):
                        return 'unknown', ()
                    groups = val.get('materialGroup')
                    if not isinstance(groups, list):
                        return 'unknown', ()
                    if not groups or not isinstance(groups[0], Mapping):
                        continue
                    entries = groups[0].get('list')
                    if not isinstance(entries, list):
                        return 'unknown', ()
                    ids.extend(
                        str(entry.get('bizId')).strip()
                        for entry in entries
                        if isinstance(entry, Mapping) and entry.get('bizId')
                    )
        if not saw_field:
            return 'unknown', ()
        unique = tuple(dict.fromkeys(video_id for video_id in ids if video_id))
        return ('present', unique) if unique else ('missing', ())
    return 'unknown', ()


def parse_yinhe_item_video(
    payload: Mapping[str, Any], item_id: str
) -> tuple[list[str], str | None]:
    """Parse ``itemVideo.defaultValue.materialGroup[0].list`` from Yinhe.

    Verified live (2026-12-03): ``bizId`` in ``sellerMaterialDataListV2``
    matches ``publish.htm`` ``formValues.auctionVideos[].videoId`` 1:1.
    """
    data = payload.get('data')
    root = data if isinstance(data, Mapping) else payload
    rows = root.get('list') or root.get('dataSource') or root.get('rows') or []
    if not isinstance(rows, list):
        return [], None
    clean_id = item_id.strip()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        domain = row.get('domainInfo')
        domain_id = (
            str(domain.get('domainId') or '').strip()
            if isinstance(domain, Mapping)
            else str(row.get('itemId') or '').strip()
        )
        if domain_id != clean_id:
            continue
        for group in row.get('material') or ():
            if not isinstance(group, Mapping):
                continue
            for vo in group.get('formVOList') or ():
                if not isinstance(vo, Mapping):
                    continue
                form = vo.get('form')
                items = (
                    form.get('items') if isinstance(form, Mapping) else ()
                ) or ()
                for item in items:
                    if (
                        not isinstance(item, Mapping)
                        or item.get('name') != 'itemVideo'
                    ):
                        continue
                    cp = item.get('componentProps')
                    status_name = (
                        str(cp.get('materialStatusName') or '').strip() or None
                        if isinstance(cp, Mapping)
                        else None
                    )
                    val = item.get('defaultValue') or item.get('value')
                    if not isinstance(val, Mapping):
                        return [], status_name
                    mg = val.get('materialGroup')
                    if not isinstance(mg, list) or not mg:
                        return [], status_name
                    first = mg[0] if isinstance(mg[0], Mapping) else {}
                    vlist = first.get('list') or ()
                    ids = [
                        str(entry.get('bizId')).strip()
                        for entry in vlist
                        if isinstance(entry, Mapping) and entry.get('bizId')
                    ]
                    return ids, status_name
    return [], None


async def fetch_yinhe_item_videos_http(
    client: httpx.AsyncClient,
    item_id: str,
    *,
    tb_token: str = '',
) -> tuple[list[str], str | None]:
    """Read ``itemVideo`` via Yinhe list query using an injected HTTP client."""
    params: dict[str, Any] = {
        'code': 'sellerMaterialDataListV2',
        'useNewForm': 'true',
        'sceneId': 24,
        'productionConfigId': 46,
        'RESERVED_SCENE_SELECT': 24,
        'currentPage': 1,
        'pageSize': 10,
        'itemIdOrName': item_id.strip(),
    }
    if tb_token:
        params['_tb_token_'] = tb_token
    resp = await client.get(YINHE_QUERY_URL, params=params)
    body_text = resp.text
    punish = extract_punish_url(
        resp.headers.get('location', ''),
        None,
        body_text,
        origin=YINHE_QUERY_URL,
    )
    if punish or any(
        marker in body_text
        for marker in (
            'baxia-dialog-content',
            'nc_1_wrapper',
            'FAIL_SYS_USER_VALIDATE',
            '_____tmd_____/punish',
        )
    ):
        raise VideoStudioError(
            'HUMAN_REQUIRED',
            '千牛触发安全验证（滑块/验证码），需要人工完成验证后重试。',
            status_code=409,
            detail={'human_required': True, 'punish_url': punish},
        )
    if resp.status_code == 302:
        raise VideoStudioError(
            'SESSION_UNAVAILABLE',
            '千牛登录已失效，请重新登录店铺浏览器。',
            status_code=409,
        )
    if not 200 <= resp.status_code < 300:
        raise VideoStudioError(
            'NETWORK_ERROR',
            f'千牛素材查询返回 HTTP {resp.status_code}',
            status_code=502,
        )
    return parse_yinhe_item_video(resp.json(), item_id)
