from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from app.taobao_collect.font_decode import font_decode_expression
from app.taobao_collect.inventory import InventoryCapture, inventory_context
from app.taobao_collect.models import RpaError
from app.taobao_collect.protected_text import (
    contains_protected_text,
    map_output_texts,
    private_use_codes,
)
from app.taobao_collect.sycm_top import parse_shop_top, shop_top_context

BEFORE_HANDLERS = {
    'inventory_context': inventory_context,
    'sycm_shop_context': shop_top_context,
}
AFTER_HANDLERS = {
    'inventory_capture': InventoryCapture,
    'pdd_decrypt': private_use_codes,
    'sycm_top': parse_shop_top,
}


def validate_context(names, params) -> dict:
    contexts = {}
    for name in names:
        try:
            contexts[name] = BEFORE_HANDLERS[name](params)
        except ValueError as exc:
            raise RpaError(
                str(exc),
                code='INVALID_DSL',
                step_id=f'before:{name}',
            ) from exc
    return contexts


def validate_capabilities(collection, recipe_id='') -> tuple[list, list]:
    if not isinstance(collection, Mapping):
        raise RpaError('collection must be an object', code='INVALID_DSL')
    caps = collection.get('capabilities', {})
    if not isinstance(caps, Mapping):
        raise RpaError(
            'collection.capabilities must be an object',
            code='INVALID_DSL',
            recipe_id=recipe_id,
        )
    phases = []
    for phase, handlers in (
        ('before', BEFORE_HANDLERS),
        ('after', AFTER_HANDLERS),
    ):
        names = caps.get(phase, [])
        if not isinstance(names, list) or any(
            not isinstance(name, str) or not name.strip() for name in names
        ):
            raise RpaError(
                f'capabilities.{phase} must be an array of non-empty names',
                code='INVALID_DSL',
                recipe_id=recipe_id,
            )
        missing = [name for name in names if name not in handlers]
        if missing:
            raise RpaError(
                f'Recipe {recipe_id} declares unsupported {phase} '
                f'capabilities: {", ".join(missing)}',
                code='UNSUPPORTED_CAPABILITY',
                recipe_id=recipe_id,
            )
        phases.append(names)
    return phases[0], phases[1]


class CapabilityRunner:
    def __init__(self, compiled, outputs):
        self.compiled = compiled
        self.outputs = outputs
        self.preprocess: dict[str, Any] = {}
        self.postprocess: dict[str, Any] = {}
        self.inventory: InventoryCapture | None = None
        self.evaluate = None
        self.sleep = None

    def bind_evaluate(self, evaluate) -> None:
        """Bind the page ``Runtime.evaluate`` transport used by decode."""
        self.evaluate = evaluate

    def bind_sleep(self, sleep) -> None:
        """Bind the millisecond sleep used for the lazy-font retry."""
        self.sleep = sleep

    def before(self):
        declared = self.compiled.get('dsl', {}).get('collection', {})
        before, after = validate_capabilities(declared)
        plan_before, plan_after = validate_capabilities({
            'capabilities': {
                'before': self.compiled.get('preprocess', before),
                'after': self.compiled.get('postprocess', after),
            }
        })
        if plan_before != before or plan_after != after:
            raise RpaError(
                'Compiled capability chain differs from recipe declaration',
                code='INVALID_DSL',
            )
        self.preprocess.update(
            validate_context(
                before,
                self.compiled.get('params', {}),
            )
        )
        if 'inventory_context' in self.preprocess:
            self.inventory = InventoryCapture(
                self.preprocess['inventory_context']
            )
        if 'inventory_capture' in after and self.inventory is None:
            raise RpaError(
                'inventory_capture requires inventory_context',
                code='INVENTORY_CAPTURE_FAILED',
                step_id='before:inventory_context',
            )

    def observe(self, key, value):
        if self.inventory is not None:
            self.inventory.observe(key, value, self.outputs)

    def reject_protected_output(self, value: Any) -> None:
        platform = self.compiled.get('dsl', {}).get('platform')
        if str(platform or '').strip().lower() != 'pdd':
            return
        if contains_protected_text(value):
            self.postprocess['pdd_decrypt'] = {
                'action': 'blocked',
                'reason': 'protected_data',
            }
            raise self._fail_decrypt('报表含受保护字形，请由商家导出官方报表')

    async def after(self):
        self.reject_protected_output(self.outputs)
        _, names = validate_capabilities(
            self.compiled.get('dsl', {}).get('collection', {})
        )
        for name in names:
            if name == 'pdd_decrypt':
                await self._decrypt_protected_text()
            elif name == 'inventory_capture':
                capture = self.inventory.finish(self.outputs)
                self.outputs['inventory_capture'] = capture
                self.postprocess[name] = {
                    'action': 'capture',
                    'items': len(capture['items']),
                    'pages': capture['pages'],
                }

            elif name == 'sycm_top':
                try:
                    top = parse_shop_top(self.outputs.get('sycm_top_response'))
                except ValueError as exc:
                    raise RpaError(
                        str(exc),
                        code='SYCM_TOP_PARSE_FAILED',
                        step_id='after:sycm_top',
                    ) from exc
                self.outputs['sycm_top'] = {
                    **top,
                    'window': self.compiled.get('window', {}),
                    'query': self.preprocess.get('sycm_shop_context', {}),
                }
                self.postprocess[name] = {
                    'action': 'parse',
                    'items': len(top['items']),
                }

            else:
                raise RpaError(
                    f'No runtime executor for capability: {name}',
                    code='UNSUPPORTED_CAPABILITY',
                    step_id=f'after:{name}',
                )

    def _fail_decrypt(self, message: str, *, unresolved=None) -> RpaError:
        return RpaError(
            message,
            code='PDD_FONT_DECRYPT_FAILED',
            step_id='after:pdd_decrypt',
            unresolved=unresolved,
        )

    async def _decrypt_protected_text(self):
        codes = private_use_codes(self.outputs)
        if not codes:
            self.postprocess['pdd_decrypt'] = {
                'action': 'skip',
                'reason': 'no-private-use-characters',
            }
            return
        if self.evaluate is None:
            message = (
                '页面包含受保护字形，但当前运行没有可用的页面求值通道，'
                '无法按字形还原数字'
            )
            self.postprocess['pdd_decrypt'] = {
                'action': 'decrypt-failed',
                'reason': 'no-evaluate-transport',
                'unresolved': codes,
                'error': message,
            }
            raise self._fail_decrypt(message, unresolved=codes)

        # 页面字体可能懒加载：第一次一个字形都没画出来时，等 600ms 再试一次
        # （与原版 rpa.mjs 的两次求值策略一致）。
        raw: Any = None
        attempts = 0
        try:
            for attempt in range(2):
                attempts = attempt + 1
                if attempt:
                    if self.sleep is not None:
                        await self.sleep(600)
                    else:
                        await asyncio.sleep(0.6)
                raw = await self.evaluate(font_decode_expression(codes))
                if isinstance(raw, Mapping) and raw.get('mapping'):
                    break
        except Exception as exc:
            message = f'页面字体解码失败：{exc}'
            self.postprocess['pdd_decrypt'] = {
                'action': 'decrypt-failed',
                'reason': 'evaluate-error',
                'unresolved': codes,
                'error': message,
            }
            raise self._fail_decrypt(message, unresolved=codes) from exc
        if not isinstance(raw, Mapping) or not raw.get('ok'):
            reason = (
                str(raw.get('reason') or 'no-reference-digits')
                if isinstance(raw, Mapping)
                else 'empty-eval-result'
            )
            tried = raw.get('tried') if isinstance(raw, Mapping) else None
            message = f'没能认出页面字体里的数字字形：{reason}'
            self.postprocess['pdd_decrypt'] = {
                'action': 'decrypt-failed',
                'reason': reason,
                'triedFamilies': tried if isinstance(tried, list) else [],
                'unresolved': codes,
                'error': message,
            }
            raise self._fail_decrypt(message, unresolved=codes)

        mapping = raw.get('mapping')
        if not isinstance(mapping, Mapping) or not mapping:
            message = '没能认出页面字体里的数字字形'
            self.postprocess['pdd_decrypt'] = {
                'action': 'decrypt-failed',
                'reason': 'empty-mapping',
                'unresolved': codes,
                'error': message,
            }
            raise self._fail_decrypt(message, unresolved=codes)

        has_digit = _mapping_has(mapping)
        unresolved = [code for code in codes if not has_digit(code)]
        replaced = map_output_texts(self.outputs, mapping)
        stats = {
            'action': 'decrypt',
            'mapping': dict(mapping),
            'decodedCodes': len(mapping),
            'totalCodes': len(codes),
            'unresolved': unresolved,
            'referenceFamily': str(raw.get('referenceFamily') or ''),
            'replacedLeaves': replaced,
            'conflicts': raw.get('conflicts') or [],
            'attempts': attempts,
            'codes': codes,
        }
        # 认不出的码位多半是 `.` `%` `¥` 这类符号（参考位图只有 0–9）：
        # 保持原文、不猜数，也不判整轮失败（与原版一致）。
        if unresolved:
            stats['action'] = 'decrypt-partial'
            stats['remaining'] = unresolved
        self.postprocess['pdd_decrypt'] = stats


def _mapping_has(mapping: Mapping[str, Any]):
    def has(code: str) -> bool:
        hex_key = code[2:] if code.startswith('U+') else code
        return hex_key in mapping or code in mapping

    return has


__all__ = [
    'AFTER_HANDLERS',
    'BEFORE_HANDLERS',
    'CapabilityRunner',
    'validate_capabilities',
    'validate_context',
]
