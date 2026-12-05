"""Settings for the extra image gateways (birdsun and nano-banana).

``app.vision`` owns kie.ai and Magpie; this module owns the two gateways
added later, so their PUT fields, validation and masked summary live in
one place instead of growing ``app/vision.py`` past its line limit.

Request fields (``PUT /api/vision/config``) map to ``vision.json`` keys:

* ``birdsun_api_keys`` — one or more keys, newline/comma separated, tried
  in order on 401/402/429 → ``birdsun_keys`` (a list);
* ``birdsun_base_url`` → ``birdsun_base``;
* ``nano_banana_api_key`` → ``nano_banana_key``;
* ``nano_banana_base_url`` → ``nano_banana_base``;
* ``clear_secrets`` — names from :data:`CLEARABLE_SECRETS` to erase. An
  empty key field means "keep the stored key" (the REST secret guard
  restores it), so erasing needs this explicit list.

Keys are write-only: the summary carries ``*_set`` flags and last-4 masks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from app.vision_magpie import VisionConfigError, validate_magpie_base_url

if TYPE_CHECKING:
    from app.main_3_4 import gateway_health

# How the birdsun key list travels as ONE secret string (settings form,
# reveal, masked-echo restore): one key per line.
KEY_SEP = '\n'

# Extra image gateways the admin adds from Settings. Each entry is the same
# shape as the built-in Magpie one — a base URL and an optional key — and its
# models are addressed as ``<id>:<model>`` (the ``birdsun:`` / ``nano:``
# convention). Nothing here knows whether a gateway is local or remote.
IMAGE_PROVIDERS_KEY = 'image_providers'
KEY_HEALTH_FIELD = 'key_health'
GATEWAY_HEALTH_FIELD = 'gateway_health'
MAX_IMAGE_PROVIDERS = 16
MAX_PROVIDER_NAME = 40
MAX_EXTRA_MODELS = 50
_RESERVED_PROVIDER_IDS = frozenset({'magpie', 'kie', 'birdsun', 'nano'})
_PROVIDER_ID = re.compile(r'^[a-z][a-z0-9_-]{0,23}$')
_GEMINI_IMAGE_RE = re.compile(
    r'(?:^|[/:_-])(?:nano-banana|gemini-[a-z0-9._-]*-image|gemini-image)(?:$|[/:._-])',
    re.IGNORECASE,
)
_HEALTH_FIELD_NAMES = frozenset({
    'identity',
    'health_score',
    'upload_throttled',
    'status',
    'upload_count_today',
    'access_token_status',
    'has_access_token',
    'last_remote_check_result',
    'status_category',
    'quota_remaining',
    'quota',
    'success_count',
    'success',
    'failure_count',
    'fail',
    'image_inflight',
})

CLEARABLE_SECRETS = (
    'kie_api_key',
    'magpie_api_key',
    'birdsun_api_keys',
    'nano_banana_api_key',
)

_SECRET_FILE_KEYS = {
    'kie_api_key': 'kie_api_key',
    'magpie_api_key': 'magpie_api_key',
    'birdsun_api_keys': 'birdsun_keys',
    'nano_banana_api_key': 'nano_banana_key',
}


def validate_https_base(url: object, field: str) -> str:
    """``https://`` origin with a host, trailing slash dropped; '' clears."""
    if url is None:
        return ''
    if not isinstance(url, str):
        raise VisionConfigError(f'{field} must be a string; use https://')
    cleaned = url.strip()
    if not cleaned:
        return ''
    parsed = urlsplit(cleaned)
    if (parsed.scheme or '').lower() != 'https' or not parsed.netloc:
        raise VisionConfigError(
            f'{field} must be a valid https:// URL with a host '
            f'(got scheme {parsed.scheme or "(none)"!r})'
        )
    return cleaned.rstrip('/')


def parse_key_list(raw: object) -> list[str]:
    """Split a newline/comma separated key list; drop blanks and repeats."""
    if raw is None:
        return []
    if isinstance(raw, list):
        parts = raw
    elif isinstance(raw, str):
        parts = raw.replace(',', '\n').split('\n')
    else:
        raise VisionConfigError('birdsun_api_keys must be a string')
    keys: list[str] = []
    for part in parts:
        if not isinstance(part, str):
            raise VisionConfigError('birdsun_api_keys must be strings')
        key = part.strip()
        if key and key not in keys:
            keys.append(key)
    return keys


def split_gateway_keys(raw: object) -> list[str]:
    """Split a single or multi-line/comma gateway key string into unique keys."""
    if raw is None:
        return []
    if isinstance(raw, list):
        parts = raw
    elif isinstance(raw, str):
        parts = raw.replace(',', '\n').split('\n')
    else:
        return []
    keys: list[str] = []
    for part in parts:
        if not isinstance(part, str):
            continue
        key = part.strip()
        if key and key not in keys:
            keys.append(key)
    return keys


def first_gateway_key(raw: object) -> str | None:
    """Return the first non-empty key from a single or multi-key value."""
    keys = split_gateway_keys(raw)
    return keys[0] if keys else None


def is_gemini_native_image_model(model: str) -> bool:
    """True for Gemini image models that require ``generateContent`` aspectRatio."""
    cleaned = (model or '').strip()
    if not cleaned:
        return False
    _, bare = split_gateway_model(cleaned)
    lowered = bare.lower()
    if 'image-to-text' in lowered:
        return False
    return bool(_GEMINI_IMAGE_RE.search(lowered))


def parse_extra_models(raw: object) -> list[str]:
    """Normalize optional manual fallback model ids for one gateway."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts: list[object] = raw.replace(',', '\n').split('\n')
    elif isinstance(raw, list):
        parts = raw
    else:
        raise VisionConfigError('image_providers: extra_models must be a list')
    out: list[str] = []
    for item in parts:
        if not isinstance(item, str):
            raise VisionConfigError(
                'image_providers: extra_models entries must be strings'
            )
        mid = item.strip()
        if not mid:
            continue
        if len(mid) > 120 or any(c.isspace() for c in mid):
            raise VisionConfigError(
                f'image_providers: invalid extra model id {mid!r}'
            )
        if mid not in out:
            out.append(mid)
    if len(out) > MAX_EXTRA_MODELS:
        raise VisionConfigError(
            f'image_providers: at most {MAX_EXTRA_MODELS} extra_models'
        )
    return out


def configured_image_providers(config: dict) -> list[dict]:
    raw = config.get(IMAGE_PROVIDERS_KEY)
    return [
        row for row in (raw if isinstance(raw, list) else [])
        if isinstance(row, dict) and row.get('id') and row.get('base_url')
    ]


def split_gateway_model(model: str) -> tuple[str, str]:
    provider, separator, name = model.partition(':')
    if separator and '/' not in provider:
        return provider, name
    return '', model


def image_provider_identity(row: dict) -> tuple[str, str]:
    return (
        str(row.get('id') or '').strip().lower(),
        validate_magpie_base_url(row.get('base_url')),
    )


def parse_key_health(raw: object) -> dict[str, dict[str, Any]]:
    """Validate and normalize key health data (irreversible fingerprints only)."""
    if raw is None:
        return {}
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    pairs: list[tuple[str, object]] = []
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if not isinstance(k, str) or not k.strip():
                raise VisionConfigError('key_health keys must be non-empty strings')
            pairs.append((k, v))
    elif isinstance(raw, list | tuple):
        for item in raw:
            raw_id = (
                item.identity
                if isinstance(item, gateway_health.Health)
                else (item.get('identity') if isinstance(item, Mapping) else None)
            )
            if not isinstance(raw_id, str) or not raw_id.strip():
                raise VisionConfigError('key_health list items require an identity')
            pairs.append((raw_id, item))
    else:
        raise VisionConfigError('key_health must be an object or list')

    out: dict[str, dict[str, Any]] = {}
    for raw_id, entry in pairs:
        if not gateway_health.is_key_identity(raw_id):
            raise VisionConfigError(
                'key_health identity must be an irreversible key fingerprint'
            )
        identity = raw_id.strip().lower()
        try:
            parsed = gateway_health.parse_health_entry(entry, identity=identity)
        except ValueError as exc:
            raise VisionConfigError(f'key_health invalid entry: {exc}') from exc
        out[identity] = gateway_health.health_to_dict(parsed, identity=identity)
    return out


def _is_health_record(value: object) -> bool:
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    if isinstance(value, gateway_health.Health):
        return True
    return isinstance(value, Mapping) and (
        not value or all(k in _HEALTH_FIELD_NAMES for k in value)
    )


def parse_gateway_health(raw: object) -> dict[str, Any]:
    """Validate flat or provider-scoped ``gateway_health`` (fingerprints only)."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise VisionConfigError('gateway_health must be an object')
    if all(_is_health_record(v) for v in raw.values()):
        return parse_key_health(raw)
    scoped: dict[str, Any] = {}
    for scope, sub in raw.items():
        if not isinstance(scope, str) or not scope.strip():
            raise VisionConfigError('gateway_health scope keys must be strings')
        parsed_sub = parse_key_health(sub)
        if parsed_sub:
            scoped[scope.strip()] = parsed_sub
    return scoped


def _safe_norm_base(url: object) -> str:
    try:
        return validate_magpie_base_url(url, allow_empty=True)
    except VisionConfigError:
        return str(url or '').strip().rstrip('/')


def _collect_config_health_sources(
    config: Mapping[str, Any],
    *,
    base_url: str | None,
    key_fps: set[str],
) -> list[object]:
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    sources: list[object] = []
    target_base = _safe_norm_base(base_url)
    matched_ids: set[str] = set()
    provider_sources: list[object] = []

    for row in configured_image_providers(dict(config)):
        row_base = _safe_norm_base(row.get('base_url'))
        row_fps = {
            gateway_health.key_identity(k)
            for k in split_gateway_keys(row.get('api_key'))
        } - {''}
        if (target_base and row_base == target_base) or (key_fps & row_fps):
            pid = str(row.get('id') or '').strip().lower()
            if pid:
                matched_ids.add(pid)
            kh = row.get(KEY_HEALTH_FIELD) or row.get('health')
            if kh:
                provider_sources.append(kh)

    magpie_base = _safe_norm_base(config.get('magpie_base_url'))
    if target_base and magpie_base and target_base == magpie_base:
        matched_ids.add('magpie')
    for legacy_id, base_key, secret_key, fallback_base in (
        ('birdsun', 'birdsun_base', 'birdsun_keys', 'https://birdsun.click/v1'),
        ('nano', 'nano_banana_base', 'nano_banana_key', ''),
    ):
        l_base = _safe_norm_base(config.get(base_key) or fallback_base)
        l_fps = {
            gateway_health.key_identity(k)
            for k in split_gateway_keys(config.get(secret_key))
        } - {''}
        if (target_base and l_base and target_base == l_base) or (
            key_fps & l_fps
        ):
            matched_ids.add(legacy_id)

    for top_field in (KEY_HEALTH_FIELD, GATEWAY_HEALTH_FIELD):
        top_val = config.get(top_field)
        if not isinstance(top_val, Mapping) or not top_val:
            continue
        if all(_is_health_record(v) for v in top_val.values()):
            sources.append(top_val)
            continue
        for scope, sub in top_val.items():
            if not isinstance(scope, str) or not isinstance(sub, Mapping):
                continue
            cleaned_scope = scope.strip()
            if (
                cleaned_scope.lower() in matched_ids
                or (target_base and _safe_norm_base(cleaned_scope) == target_base)
                or (base_url and cleaned_scope == str(base_url).strip())
            ):
                sources.append(sub)

    sources.extend(provider_sources)
    return sources


def resolve_gateway_key_health(
    config: Mapping[str, Any] | None,
    *,
    base_url: str | None,
    keys: Sequence[str],
    mask=None,
    explicit: object = None,
) -> dict[str, gateway_health.Health]:
    """Resolve configured :class:`Health` records keyed by short fingerprint."""
    del mask
    if not keys:
        return {}
    from app.main_3_4 import gateway_health  # noqa: PLC0415

    key_fps = [gateway_health.key_identity(k) for k in keys]
    key_fps = [fp for fp in key_fps if fp]
    if not key_fps:
        return {}

    if explicit is not None:
        if isinstance(explicit, Mapping):
            for k in explicit:
                if not gateway_health.is_key_identity(k):
                    raise VisionConfigError(
                        'key_health identity must be an irreversible key fingerprint'
                    )
        sources: list[object] = [explicit]
    elif isinstance(config, Mapping):
        sources = _collect_config_health_sources(
            config, base_url=base_url, key_fps=set(key_fps)
        )
    else:
        return {}

    resolved: dict[str, gateway_health.Health] = {}
    for source in sources:
        for fp in key_fps:
            matched = gateway_health.match_key_health_entry(fp, source)
            if matched is None:
                continue
            try:
                resolved[fp] = gateway_health.parse_health_entry(
                    matched, identity=fp
                )
            except ValueError:
                continue
    return resolved


def parse_image_providers(
    raw: object, existing: object = None
) -> list[dict]:
    """An omitted or blank key keeps the saved value for the same ID and URL.

    An explicit null clears the key.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise VisionConfigError('image_providers must be a list')
    if len(raw) > MAX_IMAGE_PROVIDERS:
        raise VisionConfigError(
            f'image_providers: at most {MAX_IMAGE_PROVIDERS} gateways'
        )
    stored = {
        item.get('id'): item
        for item in (existing if isinstance(existing, list) else [])
        if isinstance(item, dict)
    }
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise VisionConfigError('image_providers: every entry must be an object')
        pid, base_url = image_provider_identity(item)
        if not _PROVIDER_ID.match(pid):
            raise VisionConfigError(
                f'image_providers: id {pid!r} must be 1-24 chars, '
                'a-z 0-9 _ -, starting with a letter'
            )
        if pid in _RESERVED_PROVIDER_IDS:
            raise VisionConfigError(
                f'image_providers: id {pid!r} is reserved (built-in gateway)'
            )
        if pid in seen:
            raise VisionConfigError(f'image_providers: duplicate id {pid!r}')
        seen.add(pid)
        name = str(item.get('name') or '').strip()[:MAX_PROVIDER_NAME] or pid
        key = item.get('api_key')
        if key is not None and not isinstance(key, str):
            raise VisionConfigError('image_providers: api_key must be a string')
        previous = stored.get(pid, {})
        saved_key = (key or '').strip()
        clearing_key = 'api_key' in item and key is None
        if (
            not clearing_key
            and not saved_key
            and previous.get('base_url') == base_url
        ):
            saved_key = previous.get('api_key') or ''
        entry: dict = {
            'id': pid,
            'name': name,
            'base_url': base_url,
            'api_key': saved_key,
        }
        if 'extra_models' in item:
            extra_models = parse_extra_models(item.get('extra_models'))
        else:
            extra_models = parse_extra_models(previous.get('extra_models'))
        if extra_models:
            entry['extra_models'] = extra_models
        if KEY_HEALTH_FIELD in item or 'health' in item:
            raw_kh = (
                item.get(KEY_HEALTH_FIELD)
                if KEY_HEALTH_FIELD in item
                else item.get('health')
            )
            key_health = parse_key_health(raw_kh)
        elif (
            not clearing_key
            and previous.get('base_url') == base_url
            and previous.get(KEY_HEALTH_FIELD)
        ):
            key_health = parse_key_health(previous.get(KEY_HEALTH_FIELD))
        else:
            key_health = {}
        if key_health:
            entry[KEY_HEALTH_FIELD] = key_health
        out.append(entry)
    return out


def gateway_updates(body: dict, existing: object = None) -> dict:
    """Validated ``vision.json`` updates for the gateway fields in *body*.

    Raises :class:`VisionConfigError` before anything is written.
    """
    out: dict = {}
    if 'image_providers' in body:
        out[IMAGE_PROVIDERS_KEY] = parse_image_providers(
            body.get('image_providers'), existing
        )
    if KEY_HEALTH_FIELD in body:
        raw_kh = body.get(KEY_HEALTH_FIELD)
        out[KEY_HEALTH_FIELD] = (
            None if raw_kh is None else parse_gateway_health(raw_kh)
        )
    if GATEWAY_HEALTH_FIELD in body:
        raw_gh = body.get(GATEWAY_HEALTH_FIELD)
        out[GATEWAY_HEALTH_FIELD] = (
            None if raw_gh is None else parse_gateway_health(raw_gh)
        )
    if 'birdsun_base_url' in body:
        out['birdsun_base'] = validate_https_base(
            body.get('birdsun_base_url'), 'birdsun_base_url'
        )
    if 'nano_banana_base_url' in body:
        out['nano_banana_base'] = validate_https_base(
            body.get('nano_banana_base_url'), 'nano_banana_base_url'
        )
    keys = parse_key_list(body.get('birdsun_api_keys'))
    if keys:
        out['birdsun_keys'] = keys
    nano = body.get('nano_banana_api_key')
    if nano is not None and not isinstance(nano, str):
        raise VisionConfigError('nano_banana_api_key must be a string')
    if nano and nano.strip():
        out['nano_banana_key'] = nano.strip()
    clear = body.get('clear_secrets') or []
    if not isinstance(clear, list) or any(
        name not in CLEARABLE_SECRETS for name in clear
    ):
        raise VisionConfigError(
            'clear_secrets must list only: ' + ', '.join(CLEARABLE_SECRETS)
        )
    for name in clear:
        file_key = _SECRET_FILE_KEYS[name]
        out[file_key] = [] if file_key == 'birdsun_keys' else ''
    return out


def _mask_gateway_key(raw: object, mask) -> tuple[bool, str, int]:
    keys = split_gateway_keys(raw)
    if not keys:
        return False, '', 0
    if len(keys) == 1:
        return True, mask(keys[0]), 1
    return True, ' / '.join(mask(k) for k in keys[:3]), len(keys)


def lookup_gateway_credentials(
    config: dict,
    gateway_id: str,
    *,
    magpie_base: str | None = None,
    magpie_key: str | None = None,
    birdsun_base: str | None = None,
    birdsun_keys: list[str] | None = None,
    nano_base: str | None = None,
    nano_key: str | None = None,
) -> tuple[str, str, str] | None:
    """Resolve ``(display_name, base_url, first_api_key)`` for *gateway_id*."""
    gid = (gateway_id or '').strip().lower()
    if gid in ('', 'magpie'):
        base = (magpie_base or '').strip()
        return ('Magpie', base, first_gateway_key(magpie_key) or '') if base else None
    if gid == 'nano':
        base = (nano_base or '').strip()
        return ('Nano Banana', base, first_gateway_key(nano_key) or '') if base else None
    if gid == 'birdsun':
        base = (birdsun_base or '').strip()
        key = first_gateway_key(birdsun_keys) or ''
        return ('Birdsun', base, key) if base else None
    for row in configured_image_providers(config):
        if str(row.get('id') or '').strip().lower() == gid:
            return (
                str(row.get('name') or row['id']).strip() or row['id'],
                str(row.get('base_url') or '').strip(),
                first_gateway_key(row.get('api_key')) or '',
            )
    return None


def merge_legacy_gateways_into_providers(config: dict) -> tuple[dict, list[str]]:
    """Migrate legacy ``nano_banana_*`` and ``birdsun_*`` slots into ``image_providers``.

    Returns ``(extra_updates, merged_ids)``. Preserves every stored credential
    and remaps ``workbench_generation_models`` / default model prefixes cleanly.
    """
    providers = [dict(p) for p in configured_image_providers(config)]
    existing_ids = {p['id'] for p in providers}
    existing_urls = {p['base_url']: p['id'] for p in providers}
    merged_ids: list[str] = []
    prefix_remap: dict[str, str] = {}

    def _alloc_id(preferred: str) -> str:
        if preferred not in existing_ids and preferred not in _RESERVED_PROVIDER_IDS:
            existing_ids.add(preferred)
            return preferred
        idx = 2
        while f'{preferred}-{idx}' in existing_ids:
            idx += 1
        chosen = f'{preferred}-{idx}'
        existing_ids.add(chosen)
        return chosen

    nano_base_raw = (config.get('nano_banana_base') or '').strip()
    nano_key_raw = (config.get('nano_banana_key') or '').strip()
    if nano_base_raw and nano_key_raw:
        norm = validate_magpie_base_url(nano_base_raw, allow_empty=False)
        target_id = existing_urls.get(norm)
        if not target_id:
            target_id = _alloc_id('gemini-relay')
            providers.append({
                'id': target_id,
                'name': 'Gemini 聚合中转',
                'base_url': norm,
                'api_key': nano_key_raw,
            })
            existing_urls[norm] = target_id
        prefix_remap['nano'] = target_id
        merged_ids.append(target_id)

    birdsun_base_raw = (config.get('birdsun_base') or '').strip()
    birdsun_keys = split_gateway_keys(config.get('birdsun_keys'))
    if birdsun_keys:
        norm = validate_magpie_base_url(
            birdsun_base_raw or 'https://birdsun.click/v1', allow_empty=False
        )
        target_id = existing_urls.get(norm)
        if not target_id:
            target_id = _alloc_id('birdsun-gw')
            providers.append({
                'id': target_id,
                'name': 'Birdsun 聚合生图',
                'base_url': norm,
                'api_key': KEY_SEP.join(birdsun_keys),
                'extra_models': ['gpt-image-2.5-sunburst'],
            })
            existing_urls[norm] = target_id
        prefix_remap['birdsun'] = target_id
        merged_ids.append(target_id)

    updates: dict = {}
    if merged_ids:
        updates[IMAGE_PROVIDERS_KEY] = providers
        if 'nano' in prefix_remap:
            updates['nano_banana_base'] = ''
            updates['nano_banana_key'] = ''
        if 'birdsun' in prefix_remap:
            updates['birdsun_base'] = ''
            updates['birdsun_keys'] = []

        def _remap_mid(mid: str) -> str:
            pid, inner = split_gateway_model(mid)
            if pid in prefix_remap and inner:
                return f'{prefix_remap[pid]}:{inner}'
            return mid

        raw_gen = config.get('workbench_generation_models')
        if isinstance(raw_gen, list):
            updates['workbench_generation_models'] = list(
                dict.fromkeys(_remap_mid(m) for m in raw_gen if isinstance(m, str))
            )
        raw_def = config.get('workbench_default_generation_model')
        if isinstance(raw_def, str) and raw_def:
            updates['workbench_default_generation_model'] = _remap_mid(raw_def)

    return updates, merged_ids


def resolve_workbench_generation_route(model: str) -> tuple[str, str]:
    """Resolve ``(resolved_model, provider)`` for 3:4 workbench & Buyer Show."""
    from app import vision  # noqa: PLC0415

    cleaned = (model or '').strip()
    if cleaned.startswith('birdsun:'):
        return cleaned.split(':', 1)[1], 'birdsun'
    if cleaned.startswith('nano:'):
        return cleaned.split(':', 1)[1], 'nano'
    prefix, inner = split_gateway_model(cleaned)
    if prefix:
        vision.resolve_request_model('magpie', inner)
        return cleaned, 'magpie'
    return vision.resolve_request_model('magpie', cleaned), 'magpie'


def is_unified_gateway_model(model: str | None) -> bool:
    """True if *model* targets a configured gateway or discovered Magpie model."""
    cleaned = (model or '').strip()
    if not cleaned:
        return False
    if '/' in cleaned:
        return True
    from app import vision  # noqa: PLC0415
    from app.main_3_4.gateway_models import (  # noqa: PLC0415
        cached_gateway_catalog,
    )

    prefix, inner = split_gateway_model(cleaned)
    if prefix and inner:
        return any(p.get('id') == prefix for p in vision.get_image_providers())
    catalog = cached_gateway_catalog()
    return bool(catalog and cleaned in catalog.generation_models)


def gateway_summary(
    *,
    birdsun_keys: list[str],
    birdsun_base: str | None,
    nano_key: str | None,
    nano_base: str | None,
    mask,
    providers: list[dict] | None = None,
) -> dict:
    """Masked status of the extra gateways for the settings page."""
    provider_rows = []
    for p in providers or []:
        if not isinstance(p, dict) or not p.get('id'):
            continue
        key_set, key_masked, key_count = _mask_gateway_key(
            p.get('api_key'), mask
        )
        provider_row: dict[str, Any] = {
            'id': p['id'],
            'name': p.get('name') or p['id'],
            'base_url': p.get('base_url') or '',
            'api_key_set': key_set,
            'api_key_masked': key_masked,
            'api_key_count': key_count,
            'extra_models': list(p.get('extra_models') or []),
        }
        kh = p.get(KEY_HEALTH_FIELD)
        if isinstance(kh, Mapping) and kh:
            provider_row['key_health_count'] = len(kh)
        provider_rows.append(provider_row)
    return {
        'image_providers': provider_rows,
        'birdsun_api_keys_set': bool(birdsun_keys),
        'birdsun_key_count': len(birdsun_keys),
        'birdsun_api_keys_masked': [mask(k) for k in birdsun_keys],
        'birdsun_base_url': birdsun_base or '',
        'birdsun_base_url_set': bool(birdsun_base),
        'nano_banana_api_key_set': bool(nano_key),
        'nano_banana_api_key_masked': mask(nano_key),
        'nano_banana_base_url': nano_base or '',
        'nano_banana_base_url_set': bool(nano_base),
    }
