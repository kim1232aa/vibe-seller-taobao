"""taobao_slider 移植的离线单测。

只有纯函数与 fake CDP sender 可验证：几何、轨迹、变体顺序、偏移累加、判定
映射、事件参数形状、不伪造 cleared。真实拖拽成功与否无法在此环境验证——见
交付报告。

fake sender 用 ``time.monotonic`` 记录每次 ``CDPSession.send`` 的调用，sleep
传 no-op，因此断言里没有真实等待。
"""

from __future__ import annotations

import asyncio
import time

import pytest

import app.browser.taobao_slider as taobao_slider
from app.browser.taobao_slider import (
    KNOB_SELECTORS,
    SLIDER_DRAG_VARIANTS,
    SLIDER_VARIANTS,
    TRACK_SELECTORS,
    accumulate_frame_offset,
    flatten_frame_tree_with_parents,
    frame_chain_of,
    iframe_rects_expression,
    pick_child_iframe,
    probe_captcha,
    slider_drag_moves,
    slider_drag_plan,
    slider_event_params,
    slider_probe_expression,
    solve_slider,
)

pytestmark = pytest.mark.unit


async def _noop_sleep(_seconds: float) -> None:
    """No-op sleep：单测断言里不做真实等待。"""
    return None


def _recording_sleep(recorded):
    """记录每次 sleep 收到的毫秒数，不做真实等待。"""

    async def sleep(ms: float) -> None:
        recorded.append(ms)

    return sleep


def _fake_cdp(calls: list[dict], script: dict):
    """返回记录调用序列的 fake ``CDPSession.send``。

    ``script`` 按 ``method`` 返回可编程响应；未列出的 method 抛错（与真实
    CDP 拒绝未知域一致），便于断言「没有发不该发的请求」。
    """

    async def send(method, params):
        calls.append({
            't': time.monotonic(),
            'method': method,
            'params': params,
        })
        if method in script:
            return script[method](params)
        raise RuntimeError(f'fake-cdp: unexpected method {method}')

    return send


def _probe(found=True, knob=None, track=None, reason=None):
    """构造 probe 表达式会返回的值形状。"""
    if not found:
        return {'ok': False, 'found': False, 'reason': reason or 'no-knob'}
    knob = knob or {'x': 0, 'y': 0, 'w': 42, 'h': 34}
    track = track or {'x': 0, 'y': 0, 'w': 390, 'h': 34}
    return {'ok': True, 'found': True, 'knob': knob, 'track': track}


def _evaluate(value):
    """Runtime.evaluate 的响应。"""
    return {'result': {'value': value}}


def _frame_tree():
    """单根 frame 的 Page.getFrameTree 响应。"""
    return {
        'frameTree': {
            'frame': {'id': 'r', 'url': 'https://a/', 'name': ''},
            'childFrames': [],
        }
    }


def _isolated_world(_params):
    """Page.createIsolatedWorld 的响应。"""
    return {'executionContextId': 1}


# -- 探查表达式 -------------------------------------------------------------


def test_probe_expression_covers_taobao_selectors_and_ok_false_when_missing():
    expr = slider_probe_expression()
    assert '#nc_1_n1z' in expr
    assert '#nc_1_n1t' in expr
    assert 'found: false' in expr
    assert 'return { ok: true, found: true' in expr
    assert "visibility === 'hidden'" in expr
    # 尺寸门槛要小于 40：验证码框只有 390x34。
    assert 'r.width > 4 && r.height > 4' in expr
    iframe_expr = iframe_rects_expression()
    assert 'r.width > 4 && r.height > 4' in iframe_expr


def test_constants_match_reference():
    assert KNOB_SELECTORS == [
        '#nc_1_n1z',
        '.nc_iconfont.btn_slide',
        '[id^="nc_"][id$="_n1z"]',
        '.btn_slide',
    ]
    assert TRACK_SELECTORS == [
        '#nc_1_n1t',
        '.nc_scale',
        '#nc_1_wrapper',
        '.nc-container',
    ]
    assert SLIDER_DRAG_VARIANTS is SLIDER_VARIANTS
    assert SLIDER_VARIANTS == [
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


# -- frame 链 / 偏移 ----------------------------------------------------------


def test_frame_chain_from_root_to_target_in_order_and_cycle_guarded():
    frames = [
        {'id': 'root', 'parentId': ''},
        {'id': 'mid', 'parentId': 'root'},
        {'id': 'leaf', 'parentId': 'mid'},
    ]
    chain = frame_chain_of(frames, 'leaf')
    assert [f['id'] for f in chain] == ['root', 'mid', 'leaf']
    cyclic = [
        {'id': 'a', 'parentId': 'b'},
        {'id': 'b', 'parentId': 'a'},
    ]
    assert len(frame_chain_of(cyclic, 'a')) <= 2


def test_flatten_frame_tree_with_parents():
    tree = {
        'frame': {'id': '1', 'url': 'https://a/', 'name': ''},
        'childFrames': [
            {
                'frame': {'id': '2', 'url': 'https://b/', 'name': ''},
                'childFrames': [],
            }
        ],
    }
    flat = flatten_frame_tree_with_parents(tree)
    assert [f['id'] for f in flat] == ['1', '2']
    assert flat[0]['parentId'] == ''
    assert flat[1]['parentId'] == '1'
    assert flat[1]['depth'] == 1


def test_pick_child_iframe_by_pathname_then_largest_area():
    frames = [
        {
            'left': 1135,
            'top': 243,
            'w': 456,
            'h': 603,
            'src': 'https://havanalogin.taobao.com/mini_login.htm?x=1',
        },
        {
            'left': 0,
            'top': 0,
            'w': 0,
            'h': 0,
            'src': 'https://assets.example.com/page/io.html',
        },
    ]
    hit = pick_child_iframe(
        frames, 'https://havanalogin.taobao.com/mini_login.htm?lang=zh_CN'
    )
    assert hit['left'] == 1135
    # 小尺寸验证码框按 pathname 命中（390x34 也要命中）。
    small = [
        {
            'left': 33,
            'top': 259,
            'w': 390,
            'h': 34,
            'src': 'https://havanalogin.taobao.com/newlogin/_____tmd_____/punish',
        },
        {
            'left': 0,
            'top': 0,
            'w': 300,
            'h': 40,
            'src': 'https://example.invalid/other.html',
        },
    ]
    hit2 = pick_child_iframe(
        small,
        'https://havanalogin.taobao.com/newlogin/login.do/_____tmd_____/punish?x5step=2',
    )
    assert hit2['w'] == 390


def test_accumulate_frame_offset_sums_every_layer():
    acc = accumulate_frame_offset([
        {'left': 1135, 'top': 243, 'scrollX': 10, 'scrollY': 20},
        {'left': 33, 'top': 259},
    ])
    assert acc == {'left': 1168, 'top': 502, 'scrollX': 10, 'scrollY': 20}


# -- 几何 / 轨迹 ---------------------------------------------------------------


def test_drag_plan_and_moves_match_reference_math():
    probe = _probe(
        knob={'x': 0, 'y': 0, 'w': 42, 'h': 34},
        track={'x': 0, 'y': 0, 'w': 390, 'h': 34},
    )
    offset = {'left': 1168, 'top': 502, 'scrollX': 0, 'scrollY': 0}
    variant = SLIDER_DRAG_VARIANTS[0]
    plan = slider_drag_plan(probe, offset, variant)
    assert plan['start'] == {'x': 1189, 'y': 519}
    assert plan['distance'] == 346
    assert plan['total'] == 346 + variant['overshoot']
    assert plan['steps'] == variant['steps']
    moves = slider_drag_moves(plan, variant)
    assert len(moves) == variant['steps']
    assert moves[-1]['x'] >= 1189 + 346
    assert moves[0]['x'] < moves[-1]['x']
    fast = slider_drag_plan(probe, offset, SLIDER_DRAG_VARIANTS[1])
    assert fast['steps'] > plan['steps']


def test_trajectory_is_deterministic_and_eased_with_final_zero_jitter():
    probe = _probe(
        knob={'x': 10, 'y': 20, 'w': 42, 'h': 34},
        track={'x': 0, 'y': 0, 'w': 390, 'h': 34},
    )
    plan = slider_drag_plan(
        probe,
        {'left': 0, 'top': 0, 'scrollX': 0, 'scrollY': 0},
        SLIDER_DRAG_VARIANTS[0],
    )
    moves_a = slider_drag_moves(plan, SLIDER_DRAG_VARIANTS[0])
    moves_b = slider_drag_moves(plan, SLIDER_DRAG_VARIANTS[0])
    assert moves_a == moves_b
    assert moves_a[-1]['y'] == plan['start']['y']
    # 前 85% 走完主要距离：第 0.85n 步的 x 已到终点（local=1 → eased=1）。
    step_085 = moves_a[round(plan['steps'] * 0.85) - 1]
    assert step_085['x'] == round(plan['start']['x'] + plan['total'])


def test_geometry_clamps_distance_to_at_least_40_when_track_minus_knob_small():
    # 轨道比滑块还窄：distance 也要被夹到 40。
    probe = _probe(
        knob={'x': 0, 'y': 0, 'w': 100, 'h': 34},
        track={'x': 0, 'y': 0, 'w': 60, 'h': 34},
    )
    plan = slider_drag_plan(probe, {}, SLIDER_DRAG_VARIANTS[0])
    assert plan['distance'] == 40


def test_drag_plan_returns_none_when_probe_missing_knob_or_track():
    assert slider_drag_plan(None, {}, {}) is None
    assert slider_drag_plan({'found': False}, {}, {}) is None
    assert slider_drag_plan({'found': True, 'knob': {}}, {}, {}) is None
    assert slider_drag_plan({'found': True, 'track': {}}, {}, {}) is None


# -- 事件参数 ------------------------------------------------------------------


def test_event_params_pressed_move_released_shape():
    point = {'x': 1189, 'y': 519}
    down = slider_event_params('mousePressed', point)
    assert down == {
        'type': 'mousePressed',
        'x': 1189,
        'y': 519,
        'button': 'left',
        'buttons': 1,
        'clickCount': 1,
    }
    move = slider_event_params(
        'mouseMoved', {'x': 1200, 'y': 519}, {'button': 'left', 'buttons': 1}
    )
    assert move == {
        'type': 'mouseMoved',
        'x': 1200,
        'y': 519,
        'button': 'left',
        'buttons': 1,
        'clickCount': 0,
    }
    up = slider_event_params('mouseReleased', point)
    assert up == {
        'type': 'mouseReleased',
        'x': 1189,
        'y': 519,
        'button': 'left',
        'buttons': 0,
        'clickCount': 1,
    }


# -- probe 入口 -----------------------------------------------------------------


async def test_probe_captcha_false_when_challenge_never_appears():
    calls: list[dict] = []
    send = _fake_cdp(
        calls,
        {
            'Runtime.evaluate': lambda _p: _evaluate(_probe(found=False)),
            'Page.getFrameTree': lambda _p: _frame_tree(),
            'Page.createIsolatedWorld': _isolated_world,
        },
    )
    result = await probe_captcha(send, [])
    assert result['has_captcha'] is False
    assert result['reason'] == 'no-knob'


# -- 判定语义 ------------------------------------------------------------------


async def test_solve_slider_never_fabricates_cleared_when_knob_remains():
    """knob 一直在：三套参数拖完仍 cleared=False、reason=slider-not-cleared。"""
    calls: list[dict] = []
    send = _fake_cdp(
        calls,
        {
            'Runtime.evaluate': lambda _p: _evaluate(_probe(found=True)),
            'Page.getFrameTree': lambda _p: _frame_tree(),
            'Page.createIsolatedWorld': _isolated_world,
            'Input.dispatchMouseEvent': lambda _p: {},
        },
    )
    result = await solve_slider(send, [], sleep=_noop_sleep)
    assert result['dragged'] is True
    assert result['cleared'] is False
    assert result['reason'] == 'slider-not-cleared'
    assert len(result['attempts']) == len(SLIDER_VARIANTS)
    assert [a['variant'] for a in result['attempts']] == [
        'dense-slow',
        'dense-fast',
        'coarse',
    ]
    dispatched = [c for c in calls if c['method'] == 'Input.dispatchMouseEvent']
    assert dispatched
    assert all('buttons' in c['params'] for c in dispatched)


async def test_solve_slider_emits_exact_event_sequence_and_sleep_ms():
    """断言完整事件序列与参数形状，以及注入 sleep 收到的参考毫秒数。

    这一条若有人把默认 sleep 改回裸 ``asyncio.sleep``（吃秒）而调用点仍传
    毫秒，会在这里直接暴露：sleep 记录仍应是 140/90/…/400，而不是被换算。
    """
    calls: list[dict] = []
    sleeps: list[float] = []
    send = _fake_cdp(
        calls,
        {
            'Runtime.evaluate': lambda _p: _evaluate(_probe(found=True)),
            'Page.getFrameTree': lambda _p: _frame_tree(),
            'Page.createIsolatedWorld': _isolated_world,
            'Input.dispatchMouseEvent': lambda _p: {},
        },
    )
    await solve_slider(send, [], sleep=_recording_sleep(sleeps))

    dispatched = [
        c['params'] for c in calls if c['method'] == 'Input.dispatchMouseEvent'
    ]
    # 三套参数各产生一轮完整拖拽：pre-move(×2) + pressed + n 步 move +
    # 收尾 move + released = n + 5 个事件。
    dense_slow = dispatched[0 : SLIDER_VARIANTS[0]['steps'] + 5]
    dense_fast = dispatched[
        SLIDER_VARIANTS[0]['steps'] + 5 : SLIDER_VARIANTS[0]['steps']
        + 5
        + SLIDER_VARIANTS[1]['steps']
        + 5
    ]
    coarse = dispatched[
        SLIDER_VARIANTS[0]['steps'] + 5 + SLIDER_VARIANTS[1]['steps'] + 5 :
    ]
    assert len(dense_fast) == SLIDER_VARIANTS[1]['steps'] + 5
    assert len(coarse) == SLIDER_VARIANTS[2]['steps'] + 5

    # 起点：轨道 390 宽、滑块 42 宽、无偏移 → start.x = 0 + 0 + 21 = 21，
    # start.y = 0 + 0 + 17 = 17；distance = 390 - 42 - 2 = 346。
    sx, sy = 21, 17
    for segment, variant in zip(
        (dense_slow, dense_fast, coarse), SLIDER_VARIANTS, strict=True
    ):
        total = 346 + variant['overshoot']
        assert segment[0] == {
            'type': 'mouseMoved',
            'x': sx - 3,
            'y': sy - 2,
            'button': 'none',
            'buttons': 0,
            'clickCount': 0,
        }
        assert segment[1] == {
            'type': 'mouseMoved',
            'x': sx,
            'y': sy,
            'button': 'none',
            'buttons': 0,
            'clickCount': 0,
        }
        assert segment[2] == {
            'type': 'mousePressed',
            'x': sx,
            'y': sy,
            'button': 'left',
            'buttons': 1,
            'clickCount': 1,
        }
        # 每步 mouseMoved 都按住左键（buttons 1），x 单调向右（先快后慢）。
        stream = segment[3:-2]
        assert all(
            p['type'] == 'mouseMoved'
            and p['button'] == 'left'
            and p['buttons'] == 1
            and p['clickCount'] == 0
            for p in stream
        )
        xs = [p['x'] for p in stream]
        assert xs == sorted(xs)
        assert xs[-1] == sx + total
        # 收尾 move 与 released 落在 overshoot 后的终点。
        assert segment[-2] == {
            'type': 'mouseMoved',
            'x': sx + total,
            'y': sy,
            'button': 'left',
            'buttons': 1,
            'clickCount': 0,
        }
        assert segment[-1] == {
            'type': 'mouseReleased',
            'x': sx + total,
            'y': sy,
            'button': 'left',
            'buttons': 0,
            'clickCount': 1,
        }

    # 每套参数的 sleep 序列：pre-move 140、90；每步 stepMs（>0 才发）；
    # hold；轮询 400×8。
    expected_sleeps: list[float] = []
    for variant in SLIDER_VARIANTS:
        expected_sleeps.append(140)
        expected_sleeps.append(90)
        if variant['stepMs'] > 0:
            expected_sleeps.extend(
                [float(variant['stepMs'])] * variant['steps']
            )
        expected_sleeps.append(float(variant['holdMs']))
        expected_sleeps.extend([400.0] * 8)
    assert sleeps == expected_sleeps
    assert sleeps[0] == 140
    assert sleeps[1] == 90
    assert 250 in sleeps
    assert 400 in sleeps


async def test_sleep_ms_converts_milliseconds_to_seconds(monkeypatch):
    """默认 sleep 的换算层：``_sleep_ms(140)`` 必须把 140ms 换算成 0.14s。"""
    seen: list[float] = []

    async def fake_asyncio_sleep(seconds: float) -> None:
        seen.append(seconds)

    monkeypatch.setattr(asyncio, 'sleep', fake_asyncio_sleep)
    await taobao_slider._sleep_ms(140)
    assert seen == [0.14]


async def test_solve_slider_reports_cleared_only_when_knob_gone():
    """松手后 probe 不再 found → cleared=True（滑块真的消失）。"""
    calls: list[dict] = []
    state = {'probes': 0}

    def probe_expression():
        state['probes'] += 1
        # 前两次探测 found（入口 + 变体循环 fresh），松手后轮询 not found。
        return (
            _probe(found=True) if state['probes'] <= 2 else _probe(found=False)
        )

    def evaluate(params):
        expression = params.get('expression') or ''
        if '#nc_1_n1z' in expression:
            return _evaluate(probe_expression())
        # iframe 列表表达式（单根 frame 下不会被调用）。
        return _evaluate({
            'ok': True,
            'found': False,
            'scrollX': 0,
            'scrollY': 0,
            'frames': [],
        })

    send = _fake_cdp(
        calls,
        {
            'Runtime.evaluate': evaluate,
            'Page.getFrameTree': lambda _p: _frame_tree(),
            'Page.createIsolatedWorld': _isolated_world,
            'Input.dispatchMouseEvent': lambda _p: {},
        },
    )
    result = await solve_slider(send, [], sleep=_noop_sleep)
    assert result['cleared'] is True
    assert result['dragged'] is True
    assert result['variant'] == 'dense-slow'
    # 一旦消失就停，不再试第二套参数。
    assert len(result['attempts']) == 1
    assert result['attempts'][0]['after'] == {'found': False}


async def test_solve_slider_stops_after_three_attempts_and_records_each():
    """knob 一直在：恰好三套参数、每套记录 start/distance/steps/post-release knob。"""
    calls: list[dict] = []
    send = _fake_cdp(
        calls,
        {
            'Runtime.evaluate': lambda _p: _evaluate(_probe(found=True)),
            'Page.getFrameTree': lambda _p: _frame_tree(),
            'Page.createIsolatedWorld': _isolated_world,
            'Input.dispatchMouseEvent': lambda _p: {},
        },
    )
    result = await solve_slider(send, [], sleep=_noop_sleep)
    assert len(result['attempts']) == 3
    for attempt in result['attempts']:
        assert set(attempt) >= {
            'variant',
            'start',
            'distance',
            'steps',
            'after',
        }
        assert attempt['distance'] >= 40
        assert attempt['steps'] >= 8
        assert attempt['after']['found'] is True
        assert 'knobX' in attempt['after']


async def test_solve_slider_found_false_when_challenge_absent():
    calls: list[dict] = []
    send = _fake_cdp(
        calls,
        {
            'Runtime.evaluate': lambda _p: _evaluate(_probe(found=False)),
            'Page.getFrameTree': lambda _p: _frame_tree(),
            'Page.createIsolatedWorld': _isolated_world,
        },
    )
    result = await solve_slider(send, [], sleep=_noop_sleep)
    assert result['found'] is False
    assert result['cleared'] is False
    assert result['dragged'] is False
    assert result['reason'] == 'no-knob'
