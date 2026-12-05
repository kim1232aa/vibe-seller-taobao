"""Live model discovery from configured Magpie-compatible ``/v1/models`` gateways."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC
import hashlib
import time
from typing import Any

import httpx

from app import vision, vision_gateways
from app.ai.profile_models import _models_url, extract_gateway_model_entries
from app.main_3_4 import gateway_health
from app.main_3_4.ai_generator_prompts import (
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
)
from app.main_3_4.vision_reviewer import KNOWN_NON_VISION_MODELS

CACHE_TTL_S = 60.0
DISCOVERY_TIMEOUT_S = 8.0

_IMAGE_NAME_HINTS = (
    'gpt-image',
    'minimax-image',
    'nano-banana',
    'flux',
    'seedream',
    'ideogram',
    'dall-e',
    'imagen',
    'qwen-image',
)
_NON_CHAT_HINTS = (
    'embedding',
    'whisper',
    'tts',
    'audio',
    'moderation',
    'rerank',
    'speech',
    'seedance',
    'lyria',
    'transcribe',
    'robotics',
    'live-translate',
    '-live',
    'deep-research',
)


@dataclass(frozen=True)
class GatewaySpec:
    """One configured OpenAI-compatible gateway to probe via ``/v1/models``."""

    provider_id: str  # '' for default Magpie; else e.g. 'local'
    name: str
    base_url: str
    api_key: str = ''
    extra_models: tuple[str, ...] = ()
    api_keys: tuple[str, ...] = ()
    has_configured_keys: bool = False


@dataclass(frozen=True)
class GatewayCatalog:
    """Aggregated live model catalog across configured gateways."""

    fingerprint: str
    fetched_at: float
    generation_models: tuple[str, ...] = ()
    review_models: tuple[str, ...] = ()
    available_review_models: tuple[str, ...] = ()
    model_labels: dict[str, str] = field(default_factory=dict)
    online_gateways: frozenset[str] = frozenset()
    online_raw_ids: dict[str, frozenset[str]] = field(default_factory=dict)
    gateway_statuses: tuple[dict[str, Any], ...] = ()


_CATALOG_CACHE: dict[str, GatewayCatalog] = {}


def clear_gateway_models_cache() -> None:
    """Invalidate cached gateway ``/v1/models`` snapshots."""
    _CATALOG_CACHE.clear()


def _configured_gateways() -> list[GatewaySpec]:
    cfg = vision.load_vision_config()
    coordinator = gateway_health.get_default_coordinator()

    def _ordered_keys(
        raw_key: object, base_url: str
    ) -> tuple[str, tuple[str, ...], bool]:
        keys = vision_gateways.split_gateway_keys(raw_key)
        if not keys:
            return '', (), False
        health_by_fp = vision_gateways.resolve_gateway_key_health(
            cfg, base_url=base_url, keys=keys, mask=vision.mask_key
        )
        ordered = coordinator.order_keys(keys, health_by_key=health_by_fp)
        first = ordered[0] if ordered else ''
        return first, tuple(ordered), True

    specs: list[GatewaySpec] = []
    magpie_base = vision.get_magpie_base_url()
    if magpie_base:
        first, ordered, has_keys = _ordered_keys(
            vision.get_magpie_api_key(), magpie_base
        )
        specs.append(
            GatewaySpec(
                provider_id='',
                name='Magpie',
                base_url=magpie_base,
                api_key=first,
                api_keys=ordered,
                has_configured_keys=has_keys,
            )
        )
    for provider in vision.get_image_providers():
        pid = str(provider.get('id') or '').strip()
        base = str(provider.get('base_url') or '').strip()
        if not pid or not base:
            continue
        raw_extra = provider.get('extra_models') or ()
        extra_models = tuple(
            str(m).strip()
            for m in raw_extra
            if isinstance(m, str) and m.strip()
        )
        first, ordered, has_keys = _ordered_keys(provider.get('api_key'), base)
        specs.append(
            GatewaySpec(
                provider_id=pid,
                name=str(provider.get('name') or pid).strip() or pid,
                base_url=base,
                api_key=first,
                extra_models=extra_models,
                api_keys=ordered,
                has_configured_keys=has_keys,
            )
        )
    return specs


def _fingerprint(specs: Iterable[GatewaySpec]) -> str:
    parts = []
    for s in specs:
        if s.api_keys:
            key_blob = '\n'.join(s.api_keys)
        elif s.has_configured_keys:
            key_blob = '__all_keys_in_cooldown__'
        else:
            key_blob = s.api_key
        parts.append(
            f'{s.provider_id}|{s.name}|{s.base_url}|'
            f'{hashlib.sha256(key_blob.encode()).hexdigest()[:12]}|'
            f'{",".join(s.extra_models)}'
        )
    return ';'.join(parts)


def _qualify_id(provider_id: str, raw_id: str) -> str:
    return f'{provider_id}:{raw_id}' if provider_id else raw_id


def _is_image_gen_entry(entry: dict[str, Any]) -> bool:
    raw_id = entry['id'].lower()
    if 'image-to-text' in raw_id:
        return False
    modalities = entry.get('modalities')
    if isinstance(modalities, dict) or hasattr(modalities, 'get'):
        outputs = {str(x).lower() for x in (modalities.get('output') or [])}
        if 'image' in outputs:
            return True
        if outputs:
            return False
    if entry.get('type') == 'image':
        return True
    if vision_gateways.is_gemini_native_image_model(entry['id']):
        return True
    return any(hint in raw_id for hint in _IMAGE_NAME_HINTS)


def _is_vision_review_entry(entry: dict[str, Any]) -> bool:
    if _is_image_gen_entry(entry):
        return False
    raw_id = entry['id']
    if raw_id in KNOWN_NON_VISION_MODELS:
        return False
    lowered = raw_id.lower()
    if any(hint in lowered for hint in _NON_CHAT_HINTS):
        return False
    modalities = entry.get('modalities')
    if isinstance(modalities, dict) or hasattr(modalities, 'get'):
        inputs = {str(x).lower() for x in (modalities.get('input') or [])}
        outputs = {str(x).lower() for x in (modalities.get('output') or [])}
        if outputs & {'image', 'video', 'audio'}:
            return False
        return 'image' in inputs
    return True


def _is_default_review_candidate(raw_id: str) -> bool:
    return '/' not in raw_id or raw_id.startswith('auto/')


def _merge_extra_entries(
    entries: list[dict[str, Any]], extra_models: Iterable[str]
) -> list[dict[str, Any]]:
    seen = {e['id'] for e in entries}
    merged = list(entries)
    for mid in extra_models:
        if mid in seen:
            continue
        seen.add(mid)
        merged.append({
            'id': mid,
            'label': mid,
            'modalities': None,
            'type': 'image' if any(
                h in mid.lower() for h in _IMAGE_NAME_HINTS
            ) or vision_gateways.is_gemini_native_image_model(mid) else '',
            'owned_by': 'manual',
        })
    return merged


async def _probe_with_key(
    active: httpx.AsyncClient,
    url: str,
    api_key: str,
) -> tuple[list[dict[str, Any]], str | None, gateway_health.UpstreamError | None]:
    headers = {
        'Accept': 'application/json',
        'User-Agent': vision.MAGPIE_USER_AGENT,
    }
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    entries: list[dict[str, Any]] = []
    err: str | None = None
    quota_err: gateway_health.UpstreamError | None = None
    try:
        resp = await active.get(url, headers=headers)
        if 200 <= resp.status_code < 300:
            try:
                payload = resp.json()
                entries = extract_gateway_model_entries(payload)
                if not entries:
                    err = 'no_models'
            except ValueError:
                err = 'invalid_json'
        else:
            err = f'http_{resp.status_code}'
            upstream = gateway_health.UpstreamError(
                status_code=resp.status_code,
                message=(resp.text or '')[:500],
            )
            if gateway_health.is_upload_quota(upstream):
                quota_err = upstream
    except Exception as exc:  # noqa: BLE001
        err = type(exc).__name__

    # 9Router and compatible gateways expose image-generation models on
    # /v1/models/image separately from /v1/models; probe quietly only when
    # /v1/models succeeded and contained no image-gen models.
    if err is None and not any(_is_image_gen_entry(e) for e in entries):
        try:
            img_resp = await active.get(f'{url}/image', headers=headers)
            if 200 <= img_resp.status_code < 300:
                img_payload = img_resp.json()
                img_entries = extract_gateway_model_entries(img_payload)
                seen_ids = {e['id'] for e in entries}
                for item in img_entries:
                    if item['id'] not in seen_ids:
                        entries.append({**item, 'type': 'image'})
                        seen_ids.add(item['id'])
        except Exception:  # noqa: BLE001
            pass
    return entries, err, quota_err


async def _fetch_one_gateway(
    spec: GatewaySpec,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[GatewaySpec, list[dict[str, Any]], str | None]:
    raw_keys = (
        list(spec.api_keys)
        if spec.api_keys
        else ([spec.api_key] if spec.api_key else [])
    )
    if spec.has_configured_keys and not raw_keys:
        return spec, [], 'all_keys_in_cooldown'
    if not raw_keys and not vision.magpie_is_loopback(spec.base_url):
        return spec, [], 'missing_api_key'
    url = _models_url(spec.base_url)
    owns_client = client is None
    active = client or httpx.AsyncClient(
        timeout=DISCOVERY_TIMEOUT_S,
        trust_env=not vision.magpie_is_loopback(spec.base_url),
    )
    entries: list[dict[str, Any]] = []
    err: str | None = None
    try:
        if not raw_keys:
            entries, err, _ = await _probe_with_key(active, url, '')
        else:
            coordinator = gateway_health.get_default_coordinator()
            health_by_fp = vision_gateways.resolve_gateway_key_health(
                vision.load_vision_config(),
                base_url=spec.base_url,
                keys=raw_keys,
                mask=vision.mask_key,
            )
            tried: set[str] = set()
            while True:
                picked = coordinator.acquire_key(
                    raw_keys,
                    health_by_key=health_by_fp,
                    excluded_identities=tried,
                )
                if picked is None:
                    if err is None:
                        err = 'all_keys_in_cooldown'
                    break
                active_key, identity = picked
                try:
                    entries, err, quota_err = await _probe_with_key(
                        active, url, active_key
                    )
                finally:
                    coordinator.release_key(identity)
                if err is None:
                    break
                if quota_err is not None:
                    _, persist_path = coordinator.note_error(
                        identity, quota_err
                    )
                    if persist_path is not None:
                        await asyncio.to_thread(
                            coordinator.persist_cooldowns, persist_path
                        )
                tried.add(identity)
                if not (
                    quota_err is not None
                    or err in ('http_401', 'http_402', 'http_429')
                ):
                    break
    finally:
        if owns_client:
            await active.aclose()

    if spec.extra_models:
        entries = _merge_extra_entries(entries, spec.extra_models)
        if entries:
            err = None

    if err is not None:
        return spec, [], err
    return spec, entries, None


def _is_top_or_auto(model_id: str) -> bool:
    _, bare = vision_gateways.split_gateway_model(model_id)
    return '/' not in bare or bare.startswith('auto/')


def _order_models(ids: Iterable[str]) -> list[str]:
    """Prioritize ``auto/`` or top-level models while keeping gateway order."""
    unique = list(dict.fromkeys(ids))
    return sorted(unique, key=lambda mid: 0 if _is_top_or_auto(mid) else 1)


def _assemble_catalog(
    fp: str,
    fetched_at: float,
    results: list[tuple[GatewaySpec, list[dict[str, Any]], str | None]],
) -> GatewayCatalog:
    gen_models: list[str] = []
    default_review: list[str] = []
    all_review: list[str] = []
    labels: dict[str, str] = {}
    online_gateways: set[str] = set()
    online_raw_ids: dict[str, frozenset[str]] = {}
    statuses: list[dict[str, Any]] = []

    for spec, entries, err in results:
        if err is not None:
            statuses.append({
                'id': spec.provider_id or 'magpie',
                'name': spec.name,
                'ok': False,
                'error': err,
                'generation_count': 0,
                'review_count': 0,
            })
            continue
        online_gateways.add(spec.provider_id)
        online_raw_ids[spec.provider_id] = frozenset(e['id'] for e in entries)
        gen_count = 0
        rev_count = 0
        gateway_auto_reviews: list[str] = []
        gateway_all_reviews: list[str] = []

        label_counts: dict[str, int] = {}
        for entry in entries:
            lbl = entry['label']
            label_counts[lbl] = label_counts.get(lbl, 0) + 1

        for entry in entries:
            raw_id = entry['id']
            full_id = _qualify_id(spec.provider_id, raw_id)
            display = entry['label']
            if label_counts.get(display, 0) > 1 and '/' in raw_id:
                channel = raw_id.split('/', 1)[0]
                labels[full_id] = f'{spec.name} / {display} ({channel})'
            else:
                labels[full_id] = f'{spec.name} / {display}'
            if _is_image_gen_entry(entry):
                if (
                    raw_id not in RATIO_NONCOMPLIANT_GENERATION_MODELS
                    and full_id not in RATIO_NONCOMPLIANT_GENERATION_MODELS
                ):
                    gen_models.append(full_id)
                    gen_count += 1
            elif _is_vision_review_entry(entry):
                rev_count += 1
                gateway_all_reviews.append(full_id)
                if _is_default_review_candidate(raw_id):
                    gateway_auto_reviews.append(full_id)

        picked_reviews = gateway_auto_reviews or gateway_all_reviews
        default_review.extend(picked_reviews)
        all_review.extend(gateway_all_reviews)
        statuses.append({
            'id': spec.provider_id or 'magpie',
            'name': spec.name,
            'ok': True,
            'error': None,
            'generation_count': gen_count,
            'review_count': rev_count,
        })

    return GatewayCatalog(
        fingerprint=fp,
        fetched_at=fetched_at,
        generation_models=tuple(_order_models(gen_models)),
        review_models=tuple(_order_models(default_review)),
        available_review_models=tuple(_order_models(all_review)),
        model_labels=labels,
        online_gateways=frozenset(online_gateways),
        online_raw_ids=online_raw_ids,
        gateway_statuses=tuple(statuses),
    )


def cached_gateway_catalog() -> GatewayCatalog | None:
    """Return fresh cached catalog matching current config, or ``None``."""
    specs = _configured_gateways()
    if not specs:
        return None
    fp = _fingerprint(specs)
    cached = _CATALOG_CACHE.get(fp)
    if cached is None:
        return None
    if time.monotonic() - cached.fetched_at > CACHE_TTL_S:
        return None
    return cached


async def refresh_gateway_catalog(
    *,
    force: bool = False,
    client: httpx.AsyncClient | None = None,
) -> GatewayCatalog:
    """Concurrently discover models from all configured gateways."""
    specs = _configured_gateways()
    fp = _fingerprint(specs)
    now = time.monotonic()
    if not force and fp in _CATALOG_CACHE:
        cached = _CATALOG_CACHE[fp]
        if now - cached.fetched_at <= CACHE_TTL_S:
            return cached
    if not specs:
        empty = GatewayCatalog(fingerprint=fp, fetched_at=now)
        _CATALOG_CACHE[fp] = empty
        return empty
    results = list(
        await asyncio.gather(
            *(_fetch_one_gateway(spec, client=client) for spec in specs)
        )
    )
    catalog = _assemble_catalog(fp, now, results)
    _CATALOG_CACHE.clear()
    _CATALOG_CACHE[fp] = catalog
    return catalog


def is_online_model(model_id: str, catalog: GatewayCatalog | None) -> bool:
    """False if *model_id* belongs to an online gateway that no longer lists it."""
    if catalog is None:
        return True
    pid, bare = vision_gateways.split_gateway_model(model_id)
    if pid in ('birdsun', 'nano'):
        if catalog.online_gateways:
            return vision.backend_configured(pid)
        return True
    if pid not in catalog.online_gateways:
        return True
    return bare in catalog.online_raw_ids.get(pid, frozenset())


def gateway_health_overview(
    config: Mapping[str, Any],
    *,
    magpie_base: str | None,
    magpie_key: str | None,
    birdsun_base: str | None,
    birdsun_keys: list[str],
    nano_base: str | None,
    nano_key: str | None,
    mask,
    coordinator: gateway_health.GatewayKeyCoordinator | None = None,
) -> list[dict[str, Any]]:
    """Build secret-free per-gateway key health & 24h cooldown status rows."""
    coord = coordinator or gateway_health.get_default_coordinator()
    cooldowns = coord.snapshot_cooldowns()
    specs: list[tuple[str, str, str | None, list[str]]] = []
    magpie_keys = vision_gateways.split_gateway_keys(magpie_key)
    if magpie_base or magpie_keys:
        specs.append(('magpie', 'Magpie', magpie_base, magpie_keys))
    for row in vision_gateways.configured_image_providers(dict(config)):
        specs.append((
            str(row['id']),
            str(row.get('name') or row['id']),
            str(row.get('base_url') or ''),
            vision_gateways.split_gateway_keys(row.get('api_key')),
        ))
    if birdsun_keys:
        specs.append((
            'birdsun',
            'Birdsun',
            birdsun_base or 'https://birdsun.click/v1',
            list(birdsun_keys),
        ))
    nano_keys = vision_gateways.split_gateway_keys(nano_key)
    if nano_keys:
        specs.append(('nano', 'Nano Banana', nano_base, nano_keys))

    out: list[dict[str, Any]] = []
    for gid, name, base_url, keys in specs:
        resolved = vision_gateways.resolve_gateway_key_health(
            config, base_url=base_url, keys=keys, mask=mask
        )
        rows: list[dict[str, Any]] = []
        for raw_key in keys:
            fp = gateway_health.key_identity(raw_key)
            if not fp:
                continue
            base_h = resolved.get(fp)
            inflight = coord.inflight_count(fp)
            eff = gateway_health.effective_health(
                base_h or gateway_health.Health(identity=fp),
                active_inflight=inflight,
            )
            exp = cooldowns.get(fp)
            rows.append({
                'identity': fp,
                'masked': mask(raw_key),
                'health_score': gateway_health.score_account(eff),
                'has_custom_health': base_h is not None,
                'inflight': inflight,
                'cooldown_blocked': exp is not None,
                'cooldown_until': (
                    exp.astimezone(UTC).isoformat() if exp is not None else None
                ),
                'upload_throttled': bool(eff.upload_throttled),
                'status': eff.status,
            })
        out.append({
            'id': gid,
            'name': name,
            'key_count': len(rows),
            'cooled_count': sum(1 for r in rows if r['cooldown_blocked']),
            'inflight_total': sum(r['inflight'] for r in rows),
            'keys': rows,
        })
    return out
