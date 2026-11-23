"""Artifact collection, fetchFile persistence, and pure CDP eval helpers."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import json
from pathlib import Path
import re
import tempfile
from typing import Any
from urllib.parse import unquote, urlsplit

from app.taobao_collect.models import RpaResult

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
    if want == 'attached':
        return {'ok': found, 'blocked': False}
    return {'ok': found and vis, 'blocked': False}


def unwrap_cdp_eval(reply: Any) -> Any:
    """Unwrap CDP ``Runtime.evaluate`` response or raise on JS exception."""
    if isinstance(reply, Mapping):
        if reply.get('exceptionDetails'):
            details = reply['exceptionDetails']
            msg = ''
            if isinstance(details, Mapping):
                exc = details.get('exception') or {}
                msg = (
                    (exc.get('description') if isinstance(exc, Mapping) else '')
                    or details.get('text')
                    or ''
                )
            raise RuntimeError(str(msg or 'Runtime.evaluate exception'))
        res = reply.get('result')
        if isinstance(res, Mapping) and 'value' in res:
            return res['value']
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
    """Check whether a run produced any non-empty business artifact."""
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
