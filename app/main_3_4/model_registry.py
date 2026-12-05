"""The workbench's editable and gateway-discovered model lists.

When gateways are configured and reachable, generation and review models are
discovered dynamically from their ``/v1/models`` endpoints (via
``app/main_3_4/gateway_models.py``), with offline fallback to the curated
baseline when no gateway is configured or reachable. Models removed from an
online gateway are automatically filtered out even from saved lists.
"""

from __future__ import annotations

from app import vision
from app.main_3_4.gateway_models import (
    GatewayCatalog,
    cached_gateway_catalog,
    is_online_model,
)
from app.vision_gateways import split_gateway_model

_GEN_KEY = 'workbench_generation_models'
_GEN_DEFAULT_KEY = 'workbench_default_generation_model'
_GEN_HIDDEN_KEY = 'workbench_hidden_generation_models'
_GEN_MANUAL_KEY = 'workbench_manual_generation_models'
_REVIEW_KEY = 'workbench_review_models'
_REVIEW_DEFAULT_KEY = 'workbench_default_review_model'
_REVIEW_HIDDEN_KEY = 'workbench_hidden_review_models'
_REVIEW_MANUAL_KEY = 'workbench_manual_review_models'
_BUILTIN_GENERATION_GATEWAYS = {'birdsun', 'nano'}
_GENERATION_ONLY_GATEWAYS = {'birdsun', 'nano', 'kie'}
MAX_MODELS = 200
MAX_ID_LEN = 120


class ModelListError(ValueError):
    """An invalid model list update (mapped to HTTP 400)."""


def builtin_generation_ids() -> list[str]:
    from app.main_3_4.vision_models_export import (  # noqa: PLC0415
        builtin_generation_model_ids,
    )

    return builtin_generation_model_ids()


def builtin_review_ids() -> list[str]:
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        VERIFIED_REVIEW_MODEL_IDS,
    )

    return list(VERIFIED_REVIEW_MODEL_IDS)


def _builtin_default_generation() -> str:
    """Return offline fallback generation model ID.

    仅离线（cached_gateway_catalog() 为 None 且无用户存储）兜底；
    在线时默认模型来自网关动态发现的第一个可用项（ids[0]，或用户保存的有效默认项）。
    """
    from app.main_3_4.ai_generator_prompts import (  # noqa: PLC0415
        DEFAULT_WORKBENCH_AI_MODEL,
    )

    return DEFAULT_WORKBENCH_AI_MODEL


def _stored(key: str) -> list[str] | None:
    raw = vision.load_vision_config().get(key)
    if isinstance(raw, list):
        ids = [m for m in raw if isinstance(m, str) and m.strip()]
        return ids or None
    return None


def _generation_gateways() -> set[str]:
    return _BUILTIN_GENERATION_GATEWAYS | {
        p['id'] for p in vision.get_image_providers()
    }


def _configured_provider_ids() -> set[str]:
    return {p['id'] for p in vision.get_image_providers() if p.get('id')}


def _configured_dedicated_generation_ids() -> list[str]:
    from app.vision_birdsun import BIRDSUN_MODEL_IDS  # noqa: PLC0415
    from app.vision_nano_banana import NANO_BANANA_MODEL_IDS  # noqa: PLC0415

    ids: list[str] = []
    if vision.backend_configured('birdsun'):
        ids.extend(f'birdsun:{mid}' for mid in BIRDSUN_MODEL_IDS)
    if vision.backend_configured('nano'):
        ids.extend(f'nano:{mid}' for mid in NANO_BANANA_MODEL_IDS)
    return ids


def _is_valid_review_model_id(
    model: str, *, catalog: GatewayCatalog | None = None
) -> bool:
    discovered = set(catalog.available_review_models) if catalog else set()
    provider_id, inner = split_gateway_model(model)
    if provider_id:
        return (
            provider_id not in _GENERATION_ONLY_GATEWAYS
            and provider_id in _configured_provider_ids()
            and bool(inner)
        )
    return '/' in model or model in discovered


def _not_banned_review(model_id: str) -> bool:
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        KNOWN_NON_VISION_MODELS,
    )

    _, bare = split_gateway_model(model_id)
    return (
        model_id not in KNOWN_NON_VISION_MODELS
        and bare not in KNOWN_NON_VISION_MODELS
    )


def _not_banned_generation(model_id: str) -> bool:
    from app.main_3_4.ai_generator_prompts import (  # noqa: PLC0415
        RATIO_NONCOMPLIANT_GENERATION_MODELS,
    )

    _, bare = split_gateway_model(model_id)
    return (
        model_id not in RATIO_NONCOMPLIANT_GENERATION_MODELS
        and bare not in RATIO_NONCOMPLIANT_GENERATION_MODELS
    )


def generation_ids(pool_ids: tuple[str, ...] = ()) -> list[str]:
    catalog = cached_gateway_catalog()
    providers = {'', *_generation_gateways()}
    stored = _stored(_GEN_KEY)
    hidden = set(_stored(_GEN_HIDDEN_KEY) or ())
    manual = set(_stored(_GEN_MANUAL_KEY) or ())
    pool_ids = tuple(mid for mid in pool_ids if _not_banned_generation(mid))
    visible_pool = [mid for mid in pool_ids if mid not in hidden]

    def with_pool(ids: list[str]) -> list[str]:
        return list(dict.fromkeys([*ids, *visible_pool]))[:MAX_MODELS]

    live_discovered: list[str] = []
    if catalog is not None:
        if catalog.online_gateways:
            live_discovered = [
                mid
                for mid in catalog.generation_models
                if _not_banned_generation(mid)
            ]
        live_discovered = list(
            dict.fromkeys([
                *live_discovered,
                *_configured_dedicated_generation_ids(),
            ])
        )
    if stored:
        available = [
            mid
            for mid in stored
            if split_gateway_model(mid)[0] in providers
            and _not_banned_generation(mid)
            and (mid in pool_ids or mid in manual or is_online_model(mid, catalog))
        ]
        merged = list(available)
        seen = set(merged)
        for mid in live_discovered:
            if mid not in seen and mid not in hidden:
                merged.append(mid)
                seen.add(mid)
        if merged:
            return with_pool(merged)

    if catalog is not None:
        if catalog.online_gateways:
            return with_pool([m for m in live_discovered if m not in hidden])
        if catalog.gateway_statuses:
            return with_pool(_configured_dedicated_generation_ids())

    return with_pool(builtin_generation_ids())


def review_ids() -> list[str]:
    catalog = cached_gateway_catalog()
    stored = _stored(_REVIEW_KEY)
    hidden = set(_stored(_REVIEW_HIDDEN_KEY) or ())
    manual = set(_stored(_REVIEW_MANUAL_KEY) or ())
    live_discovered: list[str] = []
    if catalog is not None and catalog.online_gateways:
        live_discovered = [
            mid
            for mid in catalog.review_models
            if _not_banned_review(mid)
        ]
    if stored:
        available = [
            mid
            for mid in stored
            if _is_valid_review_model_id(mid, catalog=catalog)
            and _not_banned_review(mid)
            and (mid in manual or is_online_model(mid, catalog))
        ]
        merged = list(available)
        seen = set(merged)
        for mid in live_discovered:
            if mid not in seen and mid not in hidden:
                merged.append(mid)
                seen.add(mid)
        if merged:
            return merged[:MAX_MODELS]

    if catalog is not None:
        if catalog.online_gateways:
            return [m for m in live_discovered if m not in hidden][:MAX_MODELS]
        if catalog.gateway_statuses:
            return []

    return builtin_review_ids()


def default_generation(pool_ids: tuple[str, ...] | None = None) -> str:
    from app.free_studio.chatgpt_pool import (  # noqa: PLC0415
        chatgpt_pool_catalog,
        is_pool_model,
    )

    chosen = vision.load_vision_config().get(_GEN_DEFAULT_KEY)
    chosen_is_pool = isinstance(chosen, str) and is_pool_model(chosen)
    if chosen_is_pool:
        if pool_ids is None:
            pool = chatgpt_pool_catalog()
            pool_ids = tuple(pool['generation_models']) if pool['available'] else ()
        if chosen in pool_ids and chosen in generation_ids(pool_ids):
            return chosen
    ids = generation_ids()
    if chosen_is_pool:
        ids = [mid for mid in ids if not is_pool_model(mid)]
    if not ids:
        return ''
    if isinstance(chosen, str) and chosen in ids:
        return chosen
    if cached_gateway_catalog() is None and _stored(_GEN_KEY) is None:
        builtin = _builtin_default_generation()
        if builtin in ids:
            return builtin
    return ids[0]


def default_review() -> str:
    ids = review_ids()
    if not ids:
        return ''
    chosen = vision.load_vision_config().get(_REVIEW_DEFAULT_KEY)
    if isinstance(chosen, str) and chosen in ids:
        return chosen
    return ids[0]


def is_customized() -> dict[str, bool]:
    return {
        'generation': _stored(_GEN_KEY) is not None,
        'review': _stored(_REVIEW_KEY) is not None,
    }


def _clean_ids(raw: object, label: str) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ModelListError(f'{label} must be a non-empty list')
    if len(raw) > MAX_MODELS:
        raise ModelListError(f'{label}: at most {MAX_MODELS} models')
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ModelListError(f'{label}: every id must be a string')
        mid = item.strip()
        if len(mid) > MAX_ID_LEN or any(c.isspace() for c in mid):
            raise ModelListError(f'{label}: invalid model id {mid!r}')
        if mid not in out:
            out.append(mid)
    return out


def validate_generation_ids(raw: object) -> list[str]:
    from app.main_3_4.ai_generator_prompts import (  # noqa: PLC0415
        RATIO_NONCOMPLIANT_GENERATION_MODELS,
    )

    ids = _clean_ids(raw, 'generation_models')
    provider_ids = _generation_gateways()
    catalog = cached_gateway_catalog()
    discovered = set(catalog.generation_models) if catalog else set()
    for mid in ids:
        _, bare = split_gateway_model(mid)
        if (
            mid in RATIO_NONCOMPLIANT_GENERATION_MODELS
            or bare in RATIO_NONCOMPLIANT_GENERATION_MODELS
        ):
            raise ModelListError(
                f'{mid} ignores the size/ratio parameter (measured) and '
                'cannot produce a 3:4 main image'
            )
        provider_id, model = split_gateway_model(mid)
        if provider_id:
            if provider_id not in provider_ids:
                raise ModelListError(
                    f'{mid}: unknown image provider {provider_id!r}'
                )
            if not model:
                raise ModelListError(f'{mid}: model name missing')
            continue
        if '/' not in mid and mid not in discovered:
            raise ModelListError(
                f'{mid}: use vendor/model (Magpie), birdsun:<model>, '
                'nano:<model> or <gateway>:<model> for a gateway added in '
                'Settings'
            )
    return ids


def validate_review_ids(raw: object) -> list[str]:
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        KNOWN_NON_VISION_MODELS,
    )

    ids = _clean_ids(raw, 'review_models')
    configured = _configured_provider_ids()
    catalog = cached_gateway_catalog()
    discovered = set(catalog.available_review_models) if catalog else set()
    for mid in ids:
        _, bare = split_gateway_model(mid)
        if mid in KNOWN_NON_VISION_MODELS or bare in KNOWN_NON_VISION_MODELS:
            raise ModelListError(
                f'{mid} is a known text-only model and cannot see images'
            )
        provider_id, inner = split_gateway_model(mid)
        if provider_id:
            if provider_id in _GENERATION_ONLY_GATEWAYS:
                raise ModelListError(
                    f'{mid}: review models are Magpie ids (vendor/model)'
                )
            if provider_id not in configured:
                raise ModelListError(
                    f'{mid}: review models are Magpie ids (vendor/model) or '
                    f'configured gateway <id>:<model> (unknown {provider_id!r})'
                )
            if not inner:
                raise ModelListError(f'{mid}: model name missing')
            continue
        if '/' not in mid and mid not in discovered:
            raise ModelListError(
                f'{mid}: review models are Magpie ids (vendor/model)'
            )
    return ids


def build_update(body: dict) -> dict:
    """Validated ``vision.json`` changes for a model-list PUT."""
    from app.free_studio.chatgpt_pool import chatgpt_pool_catalog  # noqa: PLC0415

    catalog = cached_gateway_catalog()
    out: dict = {}

    def generation_options() -> list[str]:
        pool = chatgpt_pool_catalog()
        pool_ids = tuple(pool['generation_models']) if pool['available'] else ()
        return generation_ids(pool_ids)

    for kind, key, dkey, hkey, mkey, validate, available in (
        (
            'generation',
            _GEN_KEY,
            _GEN_DEFAULT_KEY,
            _GEN_HIDDEN_KEY,
            _GEN_MANUAL_KEY,
            validate_generation_ids,
            generation_options,
        ),
        (
            'review',
            _REVIEW_KEY,
            _REVIEW_DEFAULT_KEY,
            _REVIEW_HIDDEN_KEY,
            _REVIEW_MANUAL_KEY,
            validate_review_ids,
            review_ids,
        ),
    ):
        if body.get(f'reset_{kind}'):
            out[key] = None
            out[dkey] = None
            out[hkey] = None
            out[mkey] = None
            continue
        ids = None
        if f'{kind}_models' in body:
            prev_visible = set(available())
            ids = validate(body.get(f'{kind}_models'))
            out[key] = ids
            id_set = set(ids)
            prev_hidden = set(_stored(hkey) or ())
            next_hidden = sorted((prev_hidden | (prev_visible - id_set)) - id_set)
            out[hkey] = next_hidden or None
            prev_manual = set(_stored(mkey) or ())
            next_manual = [
                mid
                for mid in ids
                if mid in prev_manual
                or (catalog is not None and not is_online_model(mid, catalog))
            ]
            out[mkey] = next_manual or None
        default = body.get(f'default_{kind}_model')
        if default is not None:
            pool = ids or available()
            if default not in pool:
                raise ModelListError(
                    f'default_{kind}_model must be one of {kind}_models'
                )
            out[dkey] = default
        elif ids is not None:
            current = vision.load_vision_config().get(dkey)
            if current not in ids:
                out[dkey] = None
    return out


def summary() -> dict:
    from app.free_studio.chatgpt_pool import chatgpt_pool_catalog  # noqa: PLC0415
    from app.main_3_4.vision_models_export import (  # noqa: PLC0415
        model_labels,
        provider_names,
    )

    catalog = cached_gateway_catalog()
    pool = chatgpt_pool_catalog()
    pool_ids = tuple(pool['generation_models']) if pool['available'] else ()
    gen_ids = generation_ids(pool_ids)
    rev_ids = review_ids()
    avail_pool = pool['generation_models']
    avail_gen = (
        list(dict.fromkeys([*catalog.generation_models, *gen_ids, *avail_pool]))
        if catalog
        else list(
            dict.fromkeys([*builtin_generation_ids(), *gen_ids, *avail_pool])
        )
    )
    avail_rev = (
        list(dict.fromkeys([*catalog.available_review_models, *rev_ids]))
        if catalog
        else list(dict.fromkeys([*builtin_review_ids(), *rev_ids]))
    )
    labels = model_labels([*avail_gen, *avail_rev])
    labels.update({
        item['id']: item['display_name'] for item in pool['models']
    })
    return {
        'generation_models': gen_ids,
        'default_generation_model': default_generation(pool_ids),
        'generation_pool': bool(set(gen_ids).intersection(pool_ids)),
        'chatgpt_pool': pool,
        'review_models': rev_ids,
        'default_review_model': default_review(),
        'builtin_generation_models': builtin_generation_ids(),
        'builtin_review_models': builtin_review_ids(),
        'available_generation_models': avail_gen,
        'available_review_models': avail_rev,
        'model_labels': labels,
        'provider_names': provider_names(),
        'gateway_statuses': list(catalog.gateway_statuses) if catalog else [],
        'customized': is_customized(),
    }
