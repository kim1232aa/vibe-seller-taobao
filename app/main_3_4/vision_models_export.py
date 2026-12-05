"""Single source of truth for the model ids the workbench will accept."""

from __future__ import annotations

from collections.abc import Iterable

from app.main_3_4.gateway_models import cached_gateway_catalog
from app.vision_gateways import split_gateway_model


def review_model_ids() -> list[str]:
    """Reviewer ids the server accepts (live gateway list, custom, or baseline)."""
    from app.main_3_4 import model_registry  # noqa: PLC0415

    return model_registry.review_ids()


def generation_model_ids() -> list[str]:
    """Generation ids the workbench offers (live gateway list, custom, or baseline)."""
    from app.main_3_4 import model_registry  # noqa: PLC0415

    return model_registry.generation_ids()


def builtin_generation_model_ids() -> list[str]:
    """The offline fallback generation ids when no gateway is reachable."""
    from app.main_3_4.ai_generator_prompts import (  # noqa: PLC0415
        RATIO_NONCOMPLIANT_GENERATION_MODELS,
    )
    from app.vision_birdsun import BIRDSUN_MODEL_IDS  # noqa: PLC0415
    from app.vision_models import MAGPIE_MODEL_IDS  # noqa: PLC0415
    from app.vision_nano_banana import NANO_BANANA_MODEL_IDS  # noqa: PLC0415

    return [
        *[
            mid
            for mid in MAGPIE_MODEL_IDS
            if mid not in RATIO_NONCOMPLIANT_GENERATION_MODELS
        ],
        *(f'birdsun:{mid}' for mid in BIRDSUN_MODEL_IDS),
        *(f'nano:{mid}' for mid in NANO_BANANA_MODEL_IDS),
    ]


def default_review_model() -> str:
    from app.main_3_4 import model_registry  # noqa: PLC0415

    return model_registry.default_review()


def default_generation_model() -> str:
    """The generation id used when a request names none."""
    from app.main_3_4 import model_registry  # noqa: PLC0415

    return model_registry.default_generation()


def provider_names() -> dict[str, str]:
    """Display names for built-in and admin-added image gateways."""
    from app import vision  # noqa: PLC0415

    names: dict[str, str] = {
        'magpie': 'Magpie',
        'birdsun': 'Birdsun',
        'nano': 'Nano Banana',
        'chatgpt-pool': 'ChatGPT 号池',
    }
    for provider in vision.get_image_providers():
        if provider.get('id'):
            names[provider['id']] = provider.get('name') or provider['id']
    return names


def model_labels(ids: Iterable[str]) -> dict[str, str]:
    """Human-readable display labels from gateway ``display_name`` metadata."""
    catalog = cached_gateway_catalog()
    pnames = provider_names()
    known = catalog.model_labels if catalog else {}
    out: dict[str, str] = {}
    for mid in ids:
        if mid in known:
            out[mid] = known[mid]
            continue
        pid, bare = split_gateway_model(mid)
        if pid:
            pname = pnames.get(pid, pid)
            out[mid] = f'{pname} / {bare}'
        else:
            out[mid] = f'Magpie / {mid}'
    return out


def all_model_options(
    *, include_generation_pool: bool = False,
) -> dict[str, object]:
    """Everything the workbench pickers need, from the enforcing modules."""
    from app.free_studio.chatgpt_pool import chatgpt_pool_catalog  # noqa: PLC0415
    from app.main_3_4 import model_registry  # noqa: PLC0415

    rev_ids = review_model_ids()
    catalog = cached_gateway_catalog()
    pool = chatgpt_pool_catalog()
    pool_ids = tuple(pool['generation_models']) if pool['available'] else ()
    if include_generation_pool:
        gen_ids = model_registry.generation_ids(pool_ids)
        default = model_registry.default_generation(pool_ids)
    else:
        gen_ids = generation_model_ids()
        if pool_ids and not model_registry.is_customized()['generation']:
            gen_ids = list(dict.fromkeys([*gen_ids, *pool_ids]))
        default = default_generation_model()
    labels = model_labels([*gen_ids, *rev_ids])
    labels.update({
        item['id']: item['display_name'] for item in pool['models']
    })
    return {
        'generation_models': gen_ids,
        'default_generation_model': default,
        'generation_pool': bool(set(gen_ids).intersection(pool_ids)),
        'review_models': rev_ids,
        'default_review_model': default_review_model(),
        'provider_names': provider_names(),
        'model_labels': labels,
        'chatgpt_pool': pool,
        'available_generation_models': list(
            dict.fromkeys([*gen_ids, *pool['generation_models']])
        ),
        'gateway_statuses': list(catalog.gateway_statuses) if catalog else [],
    }
