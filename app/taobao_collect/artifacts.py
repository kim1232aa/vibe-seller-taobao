"""Artifact collection, fetchFile persistence, and pure CDP eval helpers."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import unquote, urlsplit

from app.taobao_collect.models import RPA_CODES, RpaError, RpaResult

_CD_FILENAME_RE = re.compile(
    r"filename\*?=(?:UTF-8''|\")?([^;\"]+)", re.IGNORECASE
)
_KNOWN_EXT_RE = re.compile(r'\.(xlsx|xls|csv|zip|txt)\b', re.IGNORECASE)
_BAD_FILENAME_CHARS_RE = re.compile(r'[\\/:*?"<>|\r\n]+')
_IGNORED_DOWNLOAD_EXT_RE = re.compile(
    r'\.(crdownload|tmp|part)$', re.IGNORECASE
)


def state_match(value: Any, expect: str) -> dict[str, bool]:
    """Match an ``expr_exists`` observation against expected element state."""
    want = str(expect or 'visible').lower()
    if isinstance(value, Mapping) and value.get('blocked'):
        return {'ok': False, 'blocked': True}
    found = bool(value.get('found')) if isinstance(value, Mapping) else False
    vis = bool(value.get('visible')) if isinstance(value, Mapping) else False
    if want in {'hidden', 'not-visible', 'absent', 'detached', 'not-present'}:
        return {'ok': (not found) or (not vis), 'blocked': False}
    if want == 'disabled':
        dis = (
            bool(value.get('disabled')) if isinstance(value, Mapping) else False
        )
        return {'ok': found and dis, 'blocked': False}
    if want == 'enabled':
        dis = (
            bool(value.get('disabled')) if isinstance(value, Mapping) else False
        )
        return {'ok': found and not dis, 'blocked': False}
    if want == 'attached':
        return {'ok': found, 'blocked': False}
    return {'ok': found and vis, 'blocked': False}


def check_cdp_reply(reply: Any) -> Any:
    """Raise ``RuntimeError`` when a CDP response carries a protocol error."""
    if isinstance(reply, Mapping) and reply.get('error'):
        err = reply['error']
        if isinstance(err, Mapping):
            msg = err.get('message') or err.get('data') or str(err)
            code = err.get('code')
            detail = f' ({code})' if code is not None else ''
            raise RuntimeError(f'CDP error{detail}: {msg}')
        raise RuntimeError(f'CDP error: {err}')
    return reply


def _raise_eval_exception(details: Any) -> None:
    msg = ''
    if isinstance(details, Mapping):
        exc = details.get('exception') or {}
        msg = (
            (exc.get('description') if isinstance(exc, Mapping) else '')
            or details.get('text')
            or ''
        )
    raise RuntimeError(str(msg or 'Runtime.evaluate exception'))


def unwrap_cdp_eval(reply: Any) -> Any:
    """Unwrap CDP ``Runtime.evaluate`` response or raise on CDP/JS error."""
    check_cdp_reply(reply)
    if isinstance(reply, Mapping):
        if reply.get('exceptionDetails'):
            _raise_eval_exception(reply['exceptionDetails'])
        res = reply.get('result')
        if isinstance(res, Mapping):
            if res.get('exceptionDetails'):
                _raise_eval_exception(res['exceptionDetails'])
            if res.get('subtype') == 'error':
                desc = (
                    res.get('description')
                    or res.get('value')
                    or 'Runtime.evaluate error'
                )
                raise RuntimeError(str(desc))
            if 'value' in res:
                return res['value']
            if res.get('type') == 'undefined':
                return None
        if 'value' in reply:
            return reply['value']
    return reply


def extract_eval_output(value: Any) -> Any:
    """Extract payload field from structured DOM/eval result dicts."""
    if isinstance(value, Mapping):
        if 'text' in value:
            return value['text']
        if 'items' in value and value.get('ok') is True:
            return value['items']
        if 'value' in value:
            return value['value']
    return value


def match_text_condition(text: str, expect: str, mode: str) -> bool:
    """Compare observed text against *expect* with equals/contains/regex."""
    if mode == 'regex':
        return bool(re.search(expect, text))
    if mode == 'equals':
        return text == expect
    return expect in text


def check_eval_payload(
    val: Any,
    *,
    require: bool,
    optional: bool,
    step_id: str,
    recipe_id: str,
    not_found_code: str,
    not_found_msg: str,
) -> tuple[bool, Any]:
    """Validate DOM/user-eval response; return ``(skipped, extracted)``."""
    if isinstance(val, Mapping) and val.get('blocked'):
        if optional:
            return True, None
        raise RpaError(
            f'Target inside cross-origin iframe: {step_id}',
            code=RPA_CODES['TARGET_NOT_AVAILABLE'],
            recipe_id=recipe_id,
            step_id=step_id,
        )
    if require and isinstance(val, Mapping) and val.get('found') is False:
        if optional:
            return True, None
        raise RpaError(
            not_found_msg or f'Target missing: {step_id}',
            code=not_found_code or RPA_CODES['TARGET_NOT_AVAILABLE'],
            recipe_id=recipe_id,
            step_id=step_id,
        )
    if isinstance(val, Mapping) and (
        val.get('ok') is False or val.get('error')
    ):
        if optional:
            return True, None
        raise RpaError(
            f'Page script failed at {step_id}: {val.get("error") or ""}',
            code=RPA_CODES['STEP_FAILED'],
            recipe_id=recipe_id,
            step_id=step_id,
        )
    return False, extract_eval_output(val)


def eval_text_str(val: Any, *, step_id: str, recipe_id: str) -> str:
    """Extract text from ``expr_text`` reply or raise on cross-origin block."""
    if isinstance(val, Mapping) and val.get('blocked'):
        raise RpaError(
            f'Text inside cross-origin iframe: {step_id}',
            code=RPA_CODES['TARGET_NOT_AVAILABLE'],
            recipe_id=recipe_id,
            step_id=step_id,
        )
    if isinstance(val, Mapping):
        return str(val.get('text') or '')
    return str(val or '')


def mouse_click_params(x: float, y: float) -> tuple[dict[str, Any], ...]:
    """Build CDP ``Input.dispatchMouseEvent`` sequence for one left click."""
    px, py = round(x), round(y)
    return (
        {
            'type': 'mouseMoved',
            'x': px,
            'y': py,
            'button': 'none',
            'clickCount': 0,
        },
        {
            'type': 'mousePressed',
            'x': px,
            'y': py,
            'button': 'left',
            'clickCount': 1,
        },
        {
            'type': 'mouseReleased',
            'x': px,
            'y': py,
            'button': 'left',
            'clickCount': 1,
        },
    )


def rect_coords(rect: Any) -> tuple[float, float] | None:
    """Return ``(x, y)`` when *rect* describes a visible clickable target."""
    if (
        isinstance(rect, Mapping)
        and rect.get('found')
        and rect.get('visible') is not False
        and isinstance(rect.get('x'), int | float)
        and isinstance(rect.get('y'), int | float)
    ):
        return float(rect['x']), float(rect['y'])
    return None


def download_behavior_calls(
    dl_dir: Path,
) -> tuple[tuple[str, dict[str, Any]], ...]:
    """Build Browser-first then Page-fallback download behavior CDP payloads."""
    dl_str = str(dl_dir)
    return (
        (
            'Browser.setDownloadBehavior',
            {
                'behavior': 'allow',
                'downloadPath': dl_str,
                'eventsEnabled': True,
            },
        ),
        (
            'Page.setDownloadBehavior',
            {'behavior': 'allow', 'downloadPath': dl_str},
        ),
    )


def key_press_events(key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build CDP keyDown/keyUp payloads for *key*."""
    vk = 13 if key == 'Enter' else (27 if key == 'Escape' else 0)
    return (
        {'type': 'keyDown', 'key': key, 'windowsVirtualKeyCode': vk},
        {'type': 'keyUp', 'key': key},
    )


def make_step_record(recipe_id: str, op: Mapping[str, Any]) -> dict[str, Any]:
    """Create initial trace record for one op execution."""
    return {
        'recipe_id': recipe_id,
        'step_id': str(op.get('step_id') or ''),
        'op': op['op'],
        'action': op.get('action') or op['op'],
        'status': 'ok',
        'ms': 0,
    }


def last_step_id(trace: list[dict[str, Any]], *, failed: bool = False) -> str:
    """Return the last relevant step id from a trace list."""
    if failed:
        return next(
            (r['step_id'] for r in reversed(trace) if r['status'] == 'failed'),
            '',
        )
    return next(
        (r['step_id'] for r in reversed(trace) if r.get('action') != 'stepGap'),
        trace[-1]['step_id'] if trace else '',
    )


def eval_text_match(
    val: Any, op: Mapping[str, Any], *, step_id: str, recipe_id: str
) -> bool:
    """Evaluate ``textCondition`` / ``assertText`` against ``expr_text`` reply."""
    txt = eval_text_str(val, step_id=step_id, recipe_id=recipe_id)
    return match_text_condition(
        txt, str(op.get('expect') or ''), str(op['mode'])
    )


def build_rpa_result(
    *,
    ok: bool,
    code: str,
    recipe_id: str,
    step_id: str,
    error: str,
    dsl: Mapping[str, Any] | None = None,
    outputs: Mapping[str, Any] | None = None,
    final_url: str = '',
    window: Mapping[str, str] | None = None,
    steps: list[dict[str, Any]] | None = None,
    preprocess: Mapping[str, Any] | None = None,
    postprocess: Mapping[str, Any] | None = None,
) -> RpaResult:
    """Build an ``RpaResult`` with collected artifacts attached."""
    out_map = dict(outputs or {})
    arts = collect_artifacts(dsl, out_map) if dsl is not None else []
    return RpaResult(
        ok=ok,
        code=code,
        recipe_id=recipe_id,
        step_id=step_id,
        error=error,
        outputs=out_map,
        artifacts=arts,
        final_url=final_url,
        window=dict(window or {}),
        steps=list(steps or []),
        preprocess=dict(preprocess or {}),
        postprocess=dict(postprocess or {}),
    )


def build_compile_failure(exc: RpaError, dsl_input: Any) -> RpaResult:
    """Convert a compile-stage ``RpaError`` into an attributed ``RpaResult``."""
    rid = exc.recipe_id
    if not rid and isinstance(dsl_input, Mapping):
        rid = str(dsl_input.get('id') or '')
    return build_rpa_result(
        ok=False,
        code=exc.code,
        recipe_id=rid,
        step_id=exc.step_id,
        error=str(exc),
        steps=[
            {
                'recipe_id': rid,
                'step_id': exc.step_id,
                'op': 'compile',
                'action': '',
                'status': 'failed',
                'code': exc.code,
                'error': str(exc),
                'ms': 0,
            }
        ],
    )


def list_downloads(directory: Path) -> list[dict[str, Any]]:
    """List completed non-empty files in *directory*."""
    if not directory.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        if _IGNORED_DOWNLOAD_EXT_RE.search(entry.name):
            continue
        size = entry.stat().st_size
        if size > 0:
            out.append({'name': entry.name, 'path': str(entry), 'size': size})
    return out


def make_temp_download_dir() -> Path:
    """Create a cross-platform temporary directory for downloads."""
    return Path(tempfile.mkdtemp(prefix='taobao-collect-dl-'))


def finalize_download_path(
    primary_path: str, save_name: str, directory: Path
) -> str:
    """Copy a completed download to *save_name* inside *directory* if given."""
    clean = _BAD_FILENAME_CHARS_RE.sub('_', Path(save_name).name).strip()
    if not clean:
        return primary_path
    target = directory / clean[:120]
    try:
        shutil.copyfile(primary_path, target)
        return str(target)
    except OSError:
        return primary_path


def output_name_hint(url: str) -> dict[str, str]:
    """Derive safe basename/extension hint from a download URL."""
    try:
        parsed = urlsplit(str(url or ''))
        parts = [p for p in parsed.path.split('/') if p]
        seg = parts[-1] if parts else ''
        dot = seg.rfind('.')
        if dot > 0:
            return {'base': seg[:dot], 'ext': seg[dot:]}
        return {'base': seg or 'file', 'ext': '.bin'}
    except ValueError:
        return {'base': 'file', 'ext': '.bin'}


def write_fetch_file(
    directory: Path,
    got: Mapping[str, Any],
    hint: Mapping[str, str] | None = None,
) -> Path:
    """Decode hex payload from ``fetchFile`` and persist under *directory*."""
    hex_str = str(got.get('hex') or '')
    try:
        payload = bytes.fromhex(hex_str)
    except ValueError as exc:
        raise ValueError(f'Invalid hex payload from fetchFile: {exc}') from exc
    directory.mkdir(parents=True, exist_ok=True)
    cd = str(got.get('filename') or '')
    matched = _CD_FILENAME_RE.search(cd)
    name = (
        unquote(matched.group(1)).replace('"', '').replace("'", '').strip()
        if matched
        else ''
    )
    ext_match = _KNOWN_EXT_RE.search(name)
    if any(ord(ch) > 0x7F for ch in name) and any(
        0xC0 <= ord(ch) <= 0xFF for ch in name
    ):
        name = ''
    if not name:
        stamp = datetime.now().strftime('%Y%m%d%H%M')
        base = (hint or {}).get('base') or 'file'
        ext = (
            ext_match.group(0).lower()
            if ext_match
            else ((hint or {}).get('ext') or '.bin')
        )
        name = f'{base}-{stamp}{ext}'
    name = _BAD_FILENAME_CHARS_RE.sub('_', name)[:120]
    target = directory / name
    stem, suffix = target.stem, target.suffix
    for idx in range(2, 20):
        if not target.exists():
            break
        target = directory / f'{stem}-{idx}{suffix}'
    target.write_bytes(payload)
    return target


def collect_artifacts(
    dsl: Mapping[str, Any], outputs: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Build declared artifact inventory with presence and byte size."""
    coll = dsl.get('collection')
    tpl = (dsl.get('raw') or {}).get('template')
    declared = (
        (coll.get('artifacts') if isinstance(coll, Mapping) else None)
        or (tpl.get('artifacts') if isinstance(tpl, Mapping) else None)
        or []
    )
    out: list[dict[str, Any]] = []
    for spec in declared:
        if not isinstance(spec, Mapping):
            continue
        key = str(
            spec.get('output_key')
            or spec.get('outputKey')
            or spec.get('pointer')
            or ''
        ).strip()
        kind = str(spec.get('kind') or 'json_string')
        role = str(spec.get('role') or 'business')
        if kind == 'raw_envelope' and not key:
            has = bool(outputs)
            size = (
                len(json.dumps(dict(outputs), ensure_ascii=False).encode())
                if has
                else 0
            )
            out.append({
                'role': role,
                'kind': kind,
                'output_key': '',
                'present': has,
                'bytes': size,
            })
            continue
        if not key:
            continue
        val = outputs.get(key)
        present = val is not None and str(val) != ''
        size = len(str(val).encode('utf-8')) if present else 0
        file_path = ''
        if present and kind == 'download_ref':
            file_path = str(val)
            p = Path(file_path)
            if p.is_file():
                size = p.stat().st_size
                present = size > 0
            else:
                size = 0
                present = False
        row: dict[str, Any] = {
            'role': role,
            'kind': kind,
            'output_key': key,
            'present': present,
            'bytes': size,
        }
        if file_path:
            row['file_path'] = file_path
        out.append(row)
    return out


def artifact_status(result: RpaResult | Mapping[str, Any]) -> dict[str, Any]:
    """Check whether a run produced any usable business artifact."""
    code = result.code if isinstance(result, RpaResult) else result.get('code')
    if code in {'PDD_FONT_DECRYPT_FAILED', 'PROTECTED_DATA_UNSUPPORTED'}:
        return {'ok': False, 'reason': 'protected_data'}
    arts = (
        result.artifacts
        if isinstance(result, RpaResult)
        else (result.get('artifacts') or [])
    )
    if not arts:
        return {'ok': False, 'reason': 'no_artifact_declared'}
    present = [a for a in arts if a.get('present')]
    if not present:
        return {'ok': False, 'reason': 'empty_business_data'}
    return {'ok': True, 'artifacts': present}
