"""Unit tests for Taobao collect recipes, selection, and CDP RPA executor.

All tests run completely offline using an injected fake CDP ``send`` transport
and no-op millisecond ``sleep``. All test identifiers and payloads are
synthetic placeholders (``acme``, ``widget-006``, ``100000000001``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


async def _noop_sleep(_ms: float) -> None:
    return None


def _recording_sleep(sleeps: list[float]):
    async def sleep(ms: float) -> None:
        sleeps.append(ms)

    return sleep


class FakeCdpPage:
    """Programmable fake CDP transport matching ``send(method, params)``."""

    def __init__(
        self,
        *,
        initial_url: str = 'about:blank',
        pages: dict[str, dict] | None = None,
        eval_exceptions: set[str] | None = None,
        allow_download_behavior: bool = True,
        download_drop: tuple[str, bytes] | None = None,
    ) -> None:
        self.url = initial_url
        self.pages = pages or {}
        self.eval_exceptions = eval_exceptions or set()
        self.allow_download_behavior = allow_download_behavior
        self.download_drop = download_drop
        self.download_dir: Path | None = None
        self.calls: list[tuple[str, dict]] = []

    def _page_state(self) -> dict:
        if self.url in self.pages:
            return self.pages[self.url]
        for key, state in self.pages.items():
            if key != '*' and key in self.url:
                return state
        return self.pages.get('*', {})

    async def send(self, method: str, params: dict) -> dict:
        self.calls.append((method, params))
        if method == 'Page.navigate':
            self.url = str(params['url'])
            return {'frameId': 'main'}
        if method in {
            'Browser.setDownloadBehavior',
            'Page.setDownloadBehavior',
        }:
            if not self.allow_download_behavior:
                raise RuntimeError('download behavior unsupported')
            self.download_dir = Path(str(params['downloadPath']))
            return {}
        if method in {'Input.dispatchMouseEvent', 'Input.dispatchKeyEvent'}:
            return {}
        if method != 'Runtime.evaluate':
            raise RuntimeError(f'unexpected CDP method: {method}')

        expr = str(params.get('expression') or '')
        if expr == 'location.href':
            return {'result': {'value': self.url}}
        if expr == 'document.readyState':
            return {
                'result': {
                    'value': self._page_state().get('readyState', 'complete')
                }
            }

        for marker in self.eval_exceptions:
            if marker in expr:
                return {
                    'result': {'type': 'object', 'subtype': 'error'},
                    'exceptionDetails': {'text': f'Uncaught {marker}'},
                }

        state = self._page_state()
        if 'fetchfile' in expr.lower() or 'x-user-defined' in expr:
            resp = state.get('fetchFile')
            if resp is not None:
                return {'result': {'value': resp}}

        if 'window.__rpa' in expr:
            return {'result': {'value': self._eval_dom(expr, state)}}

        if 'const v = (function(){' in expr:
            if 'evalError' in state:
                return {
                    'result': {
                        'value': {'ok': False, 'error': state['evalError']}
                    }
                }
            if 'evalHandler' in state:
                return {'result': {'value': state['evalHandler'](expr)}}
            return {
                'result': {
                    'value': {'ok': True, 'value': state.get('evalValue')}
                }
            }

        return {'result': {'value': None}}

    def _eval_dom(self, expr: str, state: dict) -> dict:
        elements = state.get('elements') or {}
        if 'scrollIntoView' in expr and 'getBoundingClientRect' not in expr:
            # Scroll action when no click/rect
            if 'window.scrollTo' in expr:
                return {'ok': True}

        matched_sel = None
        for sel in elements:
            if json.dumps(sel, ensure_ascii=False)[1:-1] in expr or sel in expr:
                matched_sel = sel
                break

        # Cross-origin iframe check
        if (
            state.get('crossOriginBlocked')
            and 'frame' in expr
            and 'scopedDoc' in expr
            and state['crossOriginBlocked'] in expr
        ):
            return {'blocked': True}

        # Frame-scoped login guard: only match inside frame if frameElements set
        frame_elements = state.get('frameElements') or {}
        if (
            'iframe#alibaba-login-box' in expr
            and 'scopedDoc' in expr
            and 'hit = window.__rpa.find(' in expr
        ):
            # Distinguish main-doc login guard vs iframe-scoped login guard
            tail = expr.split('window.__rpa.find(', 1)[1]
            # Second arg is frameSpec (non-null when frame-scoped)
            if ', null);' not in tail:
                for fsel, fmeta in frame_elements.items():
                    if fsel in tail:
                        return {
                            'found': True,
                            'visible': fmeta.get('visible', True),
                        }
                return {'found': False, 'visible': False}

        el = elements.get(matched_sel) if matched_sel else None

        # The existence probe also reads attributes for its disabled flag,
        # so identify it by its return shape before the attribute reader.
        if 'return { found: Boolean(el), ' in expr:
            if not el:
                return {'found': False, 'visible': False, 'disabled': False}
            return {
                'found': True,
                'visible': el.get('visible', True),
                'disabled': el.get('disabled', False),
            }

        if 'const spec =' in expr or 'window.__rpa.selectNodes' in expr:
            return {'ok': True, 'items': state.get('queryAllItems', [])}

        if 'w: Math.round(r.width)' in expr:
            if not el:
                return {'found': False}
            if 'x' in el and 'y' in el:
                return {
                    'found': True,
                    'visible': el.get('visible', True),
                    'x': el['x'],
                    'y': el['y'],
                    'w': 40,
                    'h': 20,
                }
            return {'found': True, 'visible': el.get('visible', True)}

        if 'hit.el.click()' in expr:
            if not el:
                return {'found': False}
            if self.download_drop and self.download_dir:
                name, body = self.download_drop
                self.download_dir.mkdir(parents=True, exist_ok=True)
                (self.download_dir / name).write_bytes(body)
            return {'found': True, 'clicked': el.get('clicked', True)}

        if "m === 'value'" in expr and "m === 'innerHTML'" in expr:
            if not el:
                return {'found': False}
            return {'found': True, 'text': str(el.get('text', ''))}

        if 'el.focus()' in expr and 'HTMLInputElement.prototype' in expr:
            if not el:
                return {'found': False}
            return {'found': True, 'value': el.get('value', '')}

        if 'getAttribute(' in expr:
            if not el:
                return {'found': False}
            return {'found': True, 'value': el.get('attr')}

        if "MouseEvent('mouseover'" in expr:
            return {'found': bool(el)}

        if 'hit.el.scrollIntoView' in expr:
            return {'found': bool(el)}

        if not el:
            return {'found': False, 'visible': False}
        return {'found': True, 'visible': el.get('visible', True)}
