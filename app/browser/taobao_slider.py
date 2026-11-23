"""淘宝/天猫登录页「向右滑动验证」（nc 滑块）的 Python 移植。

这是 ``refs/dsh-plugin-shop-accounts/lib/slider.mjs`` 的 1:1 移植：常量、
选择器、三套轨迹参数、几何/轨迹纯函数、frame 链偏移累加、CDP 事件序列与
判定语义都照搬原文件，不做重新设计。原项目是 MIT 许可，能力只作用于卖家
自己的账号、自己的浏览器。

边界（诚实，不越过原项目的自有限制）：

* 只做「向右滑到底」的 ``#nc_1_n1z`` 这一种滑块；
* 拼图、点选、短信验证码不碰——这些需要 ``needs_human_verification``；
* 滑不过去就如实返回 ``cleared: False``，绝不伪造。风控会先让滑块动、再
  判定失败并复位，这跟「拖都没拖」必须分得开：``dragged`` 只表示拖过，
  ``cleared`` 只表示松手后滑块真的消失；
* 一套登录最多试三套参数（dense-slow / dense-fast / coarse），试完仍不
  消失就停，不再加试。

诚实声明：本移植只把参考实现的算法与判定语义原样搬过来，**没有**真实淘宝
账号、没有可复现的 punish 页、也没有实时浏览器，因此「真实拖拽是否通过风
控」「frame 坐标在真机 punish 页是否打准」「三套参数是否真像参考项目真机
实测那样第三套通过」都无法在本仓库环境离线验证。可离线验证的只有纯函数与
frame 遍历/判定语义；不声称真实拖拽成功。

传输层：Playwright 的 ``CDPSession.send`` 通过 ``send`` 参数注入（协议为
``send(method, params) -> dict``），因此测试可传 fake sender，本模块本身不
依赖 playwright。``sleep`` 同样注入：默认是 ``_sleep_ms``（参数按参考文件的
毫秒数原样传入，内部换算成秒），测试可传 no-op 避免真实等待。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import math
from typing import Any
from urllib.parse import urljoin, urlparse

# Playwright ``CDPSession.send(method, params) -> dict``，注入以便测试替换。
CdpSend = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
# 睡眠注入：参数是毫秒，默认由 ``_sleep_ms`` 换算成秒；测试传 no-op。
Sleep = Callable[[float], Awaitable[None]]


async def _sleep_ms(ms: float) -> None:
    """按毫秒睡眠：调用点沿用参考文件的毫秒数，内部换算成秒。

    参考实现 ``page.waitForTimeout(ms)`` 吃毫秒，而 ``asyncio.sleep`` 吃秒。
    这一层换算保证移植保持 1:1（调用点不改成小数秒），又不把默认路径放大
    1000 倍。
    """
    await asyncio.sleep(ms / 1000.0)


# 滑块按钮的候选选择器（先精确后宽泛）。
KNOB_SELECTORS = [
    '#nc_1_n1z',
    '.nc_iconfont.btn_slide',
    '[id^="nc_"][id$="_n1z"]',
    '.btn_slide',
]

# 轨道的候选选择器。
TRACK_SELECTORS = ['#nc_1_n1t', '.nc_scale', '#nc_1_wrapper', '.nc-container']

# 三套拖动参数，顺序即优先级。真机实测（同一 punish 页面依次试）：
#   1) 40 步 × 25ms —— 滑到底后被判定失败、复位；
#   2) 150 步不等待 —— 同样失败；
#   3) 90 步 × 12ms、纵向抖动 2px、越过轨道 8px、松手前停 250ms —— 通过。
# 所以从「密、慢一点、略超出」这套开始，失败再依次换更快的与更粗的。
SLIDER_VARIANTS = [
    {
        'label': 'dense-slow',
        'steps': 90,
        'stepMs': 12,
        'jitter': 2,
        'overshoot': 8,
        'holdMs': 250,
    },
    {
        'label': 'dense-fast',
        'steps': 150,
        'stepMs': 0,
        'jitter': 1,
        'overshoot': 0,
        'holdMs': 180,
    },
    {
        'label': 'coarse',
        'steps': 40,
        'stepMs': 25,
        'jitter': 1,
        'overshoot': 6,
        'holdMs': 200,
    },
]

# 原文件的别名导出：ego 端与测试共用同一套参数（顺序即优先级）。
SLIDER_DRAG_VARIANTS = SLIDER_VARIANTS

_PROBE_TEMPLATE = r"""(() => {
  const KNOB = __KNOB__;
  const TRACK = __TRACK__;
  const vis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (!(r.width > 4 && r.height > 4)) return false;
    const st = getComputedStyle(el);
    if (!st) return false;
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) return false;
    return true;
  };
  const rectOf = (el) => {
    const r = el.getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height, right: r.right, bottom: r.bottom };
  };
  const pick = (list) => {
    for (const sel of list) {
      let nodes = [];
      try { nodes = Array.from(document.querySelectorAll(sel)); } catch (e) { continue; }
      const hit = nodes.find(vis);
      if (hit) return { el: hit, sel };
    }
    return null;
  };
  const knob = pick(KNOB);
  const track = pick(TRACK);
  const text = String((document.body && document.body.innerText) || '').replace(/\s+/g, ' ').slice(0, 200);
  if (!knob || !track) return { ok: false, found: false, reason: knob ? 'no-track' : 'no-knob', text, href: location.href };
  return { ok: true, found: true, knob: rectOf(knob.el), track: rectOf(track.el), knobSel: knob.sel, trackSel: track.sel, text, href: location.href };
})()"""

_IFRAME_RECTS_TEMPLATE = r"""(() => {
  const out = { ok: true, found: false, scrollX: Math.round(window.scrollX || 0), scrollY: Math.round(window.scrollY || 0), frames: [], href: location.href };
  let ifs = [];
  try { ifs = Array.from(document.querySelectorAll('iframe')); } catch (e) { ifs = []; }
  for (const el of ifs) {
    try {
      const r = el.getBoundingClientRect();
      if (!(r.width > 4 && r.height > 4)) continue;
      const st = getComputedStyle(el);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) continue;
      out.frames.push({ left: Math.round(r.left), top: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), src: String(el.getAttribute('src') || '') });
    } catch (e) { }
  }
  out.found = out.frames.length > 0;
  return out;
})()"""


def slider_probe_expression() -> str:
    """滑块所在 frame 里跑的探查表达式。

    找不到滑块或轨道时 ``ok`` 必须是 false——跨 frame 遍历器以 ``ok: true``
    作为「找到、可以停」的信号，这里若恒为 true，就会停在第一个 frame 而错过
    验证码那一层。
    """
    return _PROBE_TEMPLATE.replace(
        '__KNOB__', json.dumps(KNOB_SELECTORS)
    ).replace('__TRACK__', json.dumps(TRACK_SELECTORS))


def iframe_rects_expression() -> str:
    """在某一层 frame 里跑：列出这一层所有 iframe 的位置与 src。

    尺寸门槛要小：风控验证码 iframe 只有 390x34（高 34px），用 40 卡会把整层
    漏掉。
    """
    return _IFRAME_RECTS_TEMPLATE


_PROBE_EXPR = slider_probe_expression()
_IFRAME_RECTS_EXPR = iframe_rects_expression()


def _num(value: Any) -> float:
    """``Number(x || 0)`` 的对应物。"""
    return float(value or 0)


def _url_pathname(url: str, base: str | None = None) -> str:
    """``new URL(url[, base]).pathname.toLowerCase()`` 的对应物。"""
    try:
        if base is None:
            return urlparse(str(url or '')).path.lower()
        return urlparse(urljoin(base, str(url or ''))).path.lower()
    except ValueError:
        return ''


def frame_chain_of(frames: Any, target_id: str) -> list[dict[str, Any]]:
    """从 ``Page.getFrameTree`` 拍平结果里取「从根到目标 frame」的链。

    先查重再入队：frame 的父子指针一旦有环，这里必须停下来而不是把同一个
    frame 收两遍。
    """
    list_frames = frames if isinstance(frames, list) else []
    by_id = {str(f.get('id') or ''): f for f in list_frames}
    chain: list[dict[str, Any]] = []
    cur = by_id.get(str(target_id or ''))
    guard: set[str] = set()
    while cur is not None and cur['id'] not in guard:
        guard.add(cur['id'])
        chain.insert(0, cur)
        cur = by_id.get(cur['parentId']) if cur.get('parentId') else None
    return chain


def flatten_frame_tree_with_parents(
    node: Any,
    out: list[dict[str, Any]] | None = None,
    depth: int = 0,
    parent_id: str = '',
) -> list[dict[str, Any]]:
    """把 ``Page.getFrameTree`` 嵌套结构拍平成 ``[{id, url, name, depth, parentId}]``。"""
    if out is None:
        out = []
    if not node or not node.get('frame'):
        return out
    frame = node['frame']
    frame_id = str(frame.get('id') or '')
    out.append({
        'id': frame_id,
        'url': str(frame.get('url') or ''),
        'name': str(frame.get('name') or ''),
        'depth': depth,
        'parentId': str(parent_id or ''),
    })
    for child in node.get('childFrames') or []:
        flatten_frame_tree_with_parents(child, out, depth + 1, frame_id)
    return out


def pick_child_iframe(frames: Any, child_url: str) -> dict[str, Any] | None:
    """在父 frame 的 iframe 列表里挑「承载 childUrl 的那个」。

    匹配规则：先按 URL 路径命中 src；匹配不到就取面积最大的 iframe。
    """
    list_frames = frames if isinstance(frames, list) else []
    if not list_frames:
        return None
    child_path = _url_pathname(child_url)
    if child_path:
        for frame in list_frames:
            src = str(frame.get('src') or '')
            if not src:
                continue
            path = _url_pathname(src.lower(), base='https://x/')
            if path and path == child_path:
                return frame
    return max(list_frames, key=lambda f: _num(f.get('w')) * _num(f.get('h')))


def accumulate_frame_offset(steps: Any) -> dict[str, int]:
    """由「每层 iframe 的偏移」累加成顶层坐标偏移。"""
    list_steps = steps if isinstance(steps, list) else []
    left = top = scroll_x = scroll_y = 0.0
    for step in list_steps:
        left += _num(step.get('left'))
        top += _num(step.get('top'))
        scroll_x += _num(step.get('scrollX'))
        scroll_y += _num(step.get('scrollY'))
    return {
        'left': round(left),
        'top': round(top),
        'scrollX': round(scroll_x),
        'scrollY': round(scroll_y),
    }


def slider_drag_plan(
    probe: Any, offset: Any = None, variant: Any = None
) -> dict[str, Any] | None:
    """根据滑块/轨道几何算拖动轨迹（纯函数）。

    终点 = 轨道右侧再往右 overshoot；滑块能走的距离 = 轨道宽 - 滑块宽，留 2px
    余量，且至少 40px。
    """
    offset = offset or {}
    variant = variant or {}
    if (
        not probe
        or not probe.get('found')
        or not probe.get('knob')
        or not probe.get('track')
    ):
        return None
    overshoot = _num(variant.get('overshoot'))
    steps = max(8, min(200, int(_num(variant.get('steps')) or 90)))
    left = _num(offset.get('left'))
    top = _num(offset.get('top'))
    scroll_x = _num(offset.get('scrollX'))
    scroll_y = _num(offset.get('scrollY'))
    knob = probe['knob']
    track = probe['track']
    start = {
        'x': round(left + knob['x'] + knob['w'] / 2 - scroll_x),
        'y': round(top + knob['y'] + knob['h'] / 2 - scroll_y),
    }
    distance = max(40, round(track['w'] - knob['w'] - 2))
    total = distance + overshoot
    return {
        'start': start,
        'distance': distance,
        'total': total,
        'overshoot': overshoot,
        'steps': steps,
    }


def slider_drag_moves(
    plan: dict[str, Any], variant: Any = None
) -> list[dict[str, int]]:
    """把轨迹拆成折线移动：先快后慢 + 纵向抖动（纯函数）。

    前 85% 走完主要距离，最后 15% 慢慢收尾（人手松手前的减速）；最后一步抖
    动归零。
    """
    variant = variant or {}
    moves: list[dict[str, int]] = []
    n = plan['steps']
    jitter = _num(variant.get('jitter'))
    for i in range(1, n + 1):
        t = i / n
        local = t / 0.85 if t < 0.85 else 1
        eased = 1 - (1 - local) ** 2
        x = round(plan['start']['x'] + plan['total'] * eased)
        dy = 0 if i == n else round(jitter * math.sin(i * 1.9))
        moves.append({'x': x, 'y': plan['start']['y'] + dy})
    return moves


def slider_event_params(
    type_: str, point: dict[str, Any], extra: Any = None
) -> dict[str, Any]:
    """CDP 鼠标事件参数（按下带左键、移动带 buttons、抬起 buttons=0）。"""
    extra = extra or {}
    if type_ == 'mousePressed':
        return {
            'type': type_,
            'x': point['x'],
            'y': point['y'],
            'button': 'left',
            'buttons': 1,
            'clickCount': 1,
        }
    if type_ == 'mouseReleased':
        return {
            'type': type_,
            'x': point['x'],
            'y': point['y'],
            'button': 'left',
            'buttons': 0,
            'clickCount': 1,
        }
    return {
        'type': 'mouseMoved',
        'x': point['x'],
        'y': point['y'],
        'button': extra.get('button') or 'none',
        'buttons': 0 if extra.get('buttons') is None else extra.get('buttons'),
        'clickCount': 0,
    }


def _frame_order(
    frames: list[dict[str, Any]], hints: Any
) -> list[dict[str, Any]]:
    """候选 frame 的优先顺序：命中提示串的子 frame（深优先）→ 主 frame →
    其余 http(s) 子 frame（最多 3 个）。

    这是 frames.mjs ``frameOrder`` 的等价移植，为让本模块自包含而内联。
    """
    hs = [str(h or '').strip().lower() for h in (hints or [])]
    hs = [h for h in hs if h]

    def url_of(f: dict[str, Any]) -> str:
        return str(f.get('url') or '').lower()

    def matched(f: dict[str, Any]) -> bool:
        return bool(hs) and any(h in url_of(f) for h in hs)

    def is_child(f: dict[str, Any]) -> bool:
        return _num(f.get('depth')) > 0

    hits = sorted(
        (f for f in frames if is_child(f) and matched(f)),
        key=lambda f: -_num(f.get('depth')),
    )
    main = [f for f in frames if not is_child(f)]
    rest = sorted(
        (
            f
            for f in frames
            if is_child(f) and not matched(f) and url_of(f).startswith('http')
        ),
        key=lambda f: -_num(f.get('depth')),
    )[:3]
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for f in hits + main + rest:
        if f['id'] in seen:
            continue
        seen.add(f['id'])
        out.append(f)
    return out


async def _eval_in_frames(
    send: CdpSend, expression: str, hints: Any, want_filled: bool
) -> dict[str, Any]:
    """跨 frame 跑表达式，``want_filled=True`` 时停在第一个 ``ok: true`` 的 frame。

    frames.mjs ``__dshEvalInFrames`` 的等价移植。返回 ``{ok, value, frameUrl,
    frameId, depth, tried}``。
    """

    async def plain() -> dict[str, Any]:
        try:
            r = await send(
                'Runtime.evaluate',
                {
                    'expression': expression,
                    'returnByValue': True,
                    'awaitPromise': False,
                },
            )
            value = ((r or {}).get('result') or {}).get('value')
            return {
                'ok': True,
                'value': value,
                'frameUrl': '(主 frame)',
                'frameId': '',
                'depth': 0,
                'tried': [{'frameUrl': '(主 frame)', 'fallback': True}],
            }
        except Exception as exc:  # 保持与原实现一致的兜底
            return {
                'ok': False,
                'value': None,
                'frameUrl': '',
                'frameId': '',
                'depth': -1,
                'tried': [{'error': str(exc)}],
            }

    def flatten(
        node: Any, out: list[dict[str, Any]], depth: int
    ) -> list[dict[str, Any]]:
        if not node or not node.get('frame'):
            return out
        out.append({
            'id': str(node['frame'].get('id') or ''),
            'url': str(node['frame'].get('url') or ''),
            'depth': depth,
        })
        for child in node.get('childFrames') or []:
            flatten(child, out, depth + 1)
        return out

    try:
        tree = await send('Page.getFrameTree', {})
    except Exception:  # Page 域不可用则退回主 frame
        return await plain()
    frames = flatten(tree.get('frameTree'), [], 0)
    if not frames:
        return await plain()
    tried: list[dict[str, Any]] = []
    last: dict[str, Any] | None = None
    for f in _frame_order(frames, hints):
        try:
            world = await send(
                'Page.createIsolatedWorld',
                {
                    'frameId': f['id'],
                    'worldName': 'dsh-shop-accounts-slider',
                    'grantUniversalAccess': False,
                },
            )
            ctx_id = world.get('executionContextId')
            r = await send(
                'Runtime.evaluate',
                {
                    'expression': expression,
                    'returnByValue': True,
                    'awaitPromise': False,
                    'contextId': ctx_id,
                },
            )
            value = ((r or {}).get('result') or {}).get('value')
        except Exception as exc:  # 单个 frame 失败则试下一个
            tried.append({
                'frameId': f['id'],
                'url': f['url'],
                'error': str(exc),
            })
            continue
        tried.append({'frameId': f['id'], 'url': f['url']})
        last = {
            'value': value,
            'frameUrl': f['url'],
            'frameId': f['id'],
            'depth': f['depth'],
        }
        if want_filled:
            if (
                value
                and isinstance(value, dict)
                and (value.get('userFilled') or value.get('passFilled'))
            ):
                return {
                    'ok': True,
                    'value': value,
                    'frameUrl': f['url'],
                    'frameId': f['id'],
                    'depth': f['depth'],
                    'tried': tried,
                }
            if value and isinstance(value, dict) and value.get('ok') is True:
                return {
                    'ok': True,
                    'value': value,
                    'frameUrl': f['url'],
                    'frameId': f['id'],
                    'depth': f['depth'],
                    'tried': tried,
                }
        else:
            return {
                'ok': True,
                'value': value,
                'frameUrl': f['url'],
                'frameId': f['id'],
                'depth': f['depth'],
                'tried': tried,
            }
    return {
        'ok': False,
        'value': (last or {}).get('value'),
        'frameUrl': (last or {}).get('frameUrl') or '',
        'frameId': (last or {}).get('frameId') or '',
        'depth': (last or {}).get('depth', -1),
        'tried': tried,
    }


async def compute_frame_offset(send: CdpSend, frame_id: str) -> dict[str, int]:
    """沿 frame 链把每一层 iframe 的偏移累加起来。

    punish 页是「主页面 → 登录框 → 验证码框」两层，只加最外层那一层事件会打
    偏。拿不到 frame 链就按最外层坐标试（返回全 0）。
    """
    acc = {'left': 0.0, 'top': 0.0, 'scrollX': 0.0, 'scrollY': 0.0}
    try:
        tree = await send('Page.getFrameTree', {})
        flat = flatten_frame_tree_with_parents(tree.get('frameTree'))
        chain = frame_chain_of(flat, frame_id)
        for i in range(1, len(chain)):
            parent_id = chain[i - 1]['id']
            child_url = str(chain[i].get('url') or '')
            world = await send(
                'Page.createIsolatedWorld',
                {
                    'frameId': parent_id,
                    'worldName': 'dsh-shop-accounts-slider',
                    'grantUniversalAccess': False,
                },
            )
            rr = await send(
                'Runtime.evaluate',
                {
                    'expression': _IFRAME_RECTS_EXPR,
                    'returnByValue': True,
                    'awaitPromise': False,
                    'contextId': world.get('executionContextId'),
                },
            )
            rv = ((rr or {}).get('result') or {}).get('value')
            if not rv or not rv.get('frames'):
                continue
            hit = pick_child_iframe(rv.get('frames'), child_url)
            if not hit:
                continue
            acc['left'] += _num(hit.get('left'))
            acc['top'] += _num(hit.get('top'))
            acc['scrollX'] += _num(rv.get('scrollX'))
            acc['scrollY'] += _num(rv.get('scrollY'))
    except Exception:  # 拿不到 frame 链就按最外层坐标试
        return {'left': 0, 'top': 0, 'scrollX': 0, 'scrollY': 0}
    return {
        'left': round(acc['left']),
        'top': round(acc['top']),
        'scrollX': round(acc['scrollX']),
        'scrollY': round(acc['scrollY']),
    }


async def _probe_once(send: CdpSend, hints: Any) -> dict[str, Any]:
    """探一次滑块；返回 ``{res, value}``，``res`` 是 frame 遍历结果。"""
    try:
        res = await _eval_in_frames(send, _PROBE_EXPR, hints or [], True)
        return {'res': res, 'value': (res or {}).get('value') or None}
    except Exception:  # 探不到就当作没出现
        return {'res': None, 'value': None}


async def probe_captcha(send: CdpSend, hints: Any = None) -> dict[str, Any]:
    """探查入口：区分「验证码从未出现」与「出现了」。

    ``has_captcha`` 为 True 仅当滑块与轨道同时被找到；否则携带 ``reason``
    （``no-knob`` / ``no-track`` / None）。
    """
    result = await _probe_once(send, hints)
    value = result['value']
    return {
        'has_captcha': bool(value and value.get('found')),
        'probe': value,
        'depth': (result['res'] or {}).get('depth'),
        'reason': (value or {}).get('reason') if value else None,
    }


async def _dispatch_mouse_event(
    send: CdpSend, type_: str, x: float, y: float, buttons: int, button: str
) -> None:
    if type_ == 'mouseMoved':
        params = slider_event_params(
            type_, {'x': x, 'y': y}, {'button': button, 'buttons': buttons}
        )
    else:
        params = slider_event_params(type_, {'x': x, 'y': y})
    await send('Input.dispatchMouseEvent', params)


async def solve_slider(
    send: CdpSend,
    hints: Any = None,
    sleep: Sleep = _sleep_ms,
) -> dict[str, Any]:
    """滑一次滑块，按三套参数依次尝试；``cleared`` 只在滑块消失时置真。

    返回 ``{ok, found, dragged, cleared, attempts, variant, probe, offset,
    depth, reason}``。``dragged`` 只表示拖过；``cleared`` 只表示松手后滑块
    真的消失（轮询 8 × 400ms 后 probe 不再 found）。
    """
    result: dict[str, Any] = {
        'ok': True,
        'found': False,
        'dragged': False,
        'cleared': False,
        'attempts': [],
        'variant': None,
        'probe': None,
        'offset': None,
        'depth': None,
        'reason': None,
    }

    first = await _probe_once(send, hints)
    result['probe'] = first['value']
    result['depth'] = (first['res'] or {}).get('depth')
    if not first['value'] or not first['value'].get('found'):
        result['reason'] = (first['value'] or {}).get('reason') or 'not-found'
        return result
    result['found'] = True

    for variant in SLIDER_VARIANTS:
        fresh = await _probe_once(send, hints)
        if not fresh['value'] or not fresh['value'].get('found'):
            result['cleared'] = True
            result['variant'] = variant['label']
            return result
        result['probe'] = fresh['value']
        offset = await compute_frame_offset(
            send, (fresh['res'] or {}).get('frameId') or ''
        )
        result['offset'] = offset
        knob = fresh['value']['knob']
        track = fresh['value']['track']
        sx = round(
            _num(offset['left'])
            + knob['x']
            + knob['w'] / 2
            - _num(offset['scrollX'])
        )
        sy = round(
            _num(offset['top'])
            + knob['y']
            + knob['h'] / 2
            - _num(offset['scrollY'])
        )
        distance = max(40, round(track['w'] - knob['w'] - 2))
        total = distance + _num(variant['overshoot'])
        n = max(8, min(200, int(_num(variant['steps']) or 90)))
        attempt: dict[str, Any] = {
            'variant': variant['label'],
            'start': {'x': sx, 'y': sy},
            'distance': distance,
            'steps': n,
        }
        try:
            await _dispatch_mouse_event(
                send, 'mouseMoved', sx - 3, sy - 2, 0, 'none'
            )
            await sleep(140)
            await _dispatch_mouse_event(send, 'mouseMoved', sx, sy, 0, 'none')
            await sleep(90)
            await _dispatch_mouse_event(send, 'mousePressed', sx, sy, 1, 'left')
            for i in range(1, n + 1):
                t = i / n
                local = t / 0.85 if t < 0.85 else 1
                eased = 1 - (1 - local) ** 2
                x = round(sx + total * eased)
                dy = (
                    0
                    if i == n
                    else round(_num(variant['jitter']) * math.sin(i * 1.9))
                )
                await _dispatch_mouse_event(
                    send, 'mouseMoved', x, sy + dy, 1, 'left'
                )
                if _num(variant['stepMs']) > 0:
                    await sleep(_num(variant['stepMs']))
            await _dispatch_mouse_event(
                send, 'mouseMoved', sx + total, sy, 1, 'left'
            )
            await sleep(_num(variant['holdMs']) or 200)
            await _dispatch_mouse_event(
                send, 'mouseReleased', sx + total, sy, 0, 'left'
            )
            result['dragged'] = True
            attempt['steps'] = n
        except Exception as exc:  # 拖失败则换下一套参数
            attempt['error'] = 'drag-failed:' + str(
                getattr(exc, 'message', None) or exc
            )
            result['attempts'].append(attempt)
            continue
        # 松手后轮询：滑块消失 = 通过；还在 = 判定失败、被复位，换下一套参数。
        after = None
        for _ in range(8):
            await sleep(400)
            again = await _probe_once(send, hints)
            after = again['value']
            if not after or not after.get('found'):
                break
        attempt['after'] = (
            {
                'found': True,
                'knobX': round(_num(after['knob']['x'])),
                'text': str(after.get('text') or '')[:40],
            }
            if after and after.get('found')
            else {'found': False}
        )
        result['attempts'].append(attempt)
        result['variant'] = variant['label']
        if not after or not after.get('found'):
            result['cleared'] = True
            return result
    result['cleared'] = False
    result['reason'] = 'slider-not-cleared'
    return result
