"""API endpoints for AI profile management."""

import asyncio
from datetime import UTC, datetime
import re

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app import telemetry, vision, vision_gateways
from app.ai import ai_readiness, chatgpt_pool_profiles
from app.ai.profile_models import list_profile_models
from app.ai.profile_validation import validate_profile_env
from app.ai.profiles import (
    DEFAULT_PROFILE_ID,
    ProfileManager,
    custom_profile_labels,
    profile_host,
    profile_kind,
)
from app.auth import get_current_user
from app.database import get_db
from app.models.schedule import Schedule
from app.models.user import User
from app.telemetry_events import TelemetryEvent

router = APIRouter(prefix='/api/profiles', tags=['profiles'])


@router.get('')
async def list_profiles(_user: User = Depends(get_current_user)):
    """List all available AI profiles."""
    return {'profiles': ProfileManager.list_profiles()}


@router.post('')
async def create_profile(
    data: dict,
    _user: User = Depends(get_current_user),
):
    """Create a new AI profile."""
    try:
        if chatgpt_pool_profiles.is_pool_profile(data['id']):
            raise ValueError('This profile ID is reserved for ChatGPT pool')
        existing_count = len(ProfileManager.list_profiles())
        profile = ProfileManager.create_profile(
            profile_id=data['id'],
            name=data['name'],
            env=data.get('env', {}),
            description=data.get('description', ''),
            load_global_mcp=data.get('load_global_mcp', False),
            backend=data.get('backend'),
            api_format=data.get('api_format'),
        )
        telemetry.send(
            TelemetryEvent.AI_PROFILE_CREATED,
            {
                'provider_kind': profile_kind(profile),
                'ai_provider_host': profile_host(profile),
                'is_first_profile': existing_count <= 1,
                'has_global_mcp': bool(profile.get('load_global_mcp')),
                **custom_profile_labels(profile),
            },
        )
        return profile
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put('/{profile_id}')
async def update_profile(
    profile_id: str,
    data: dict,
    _user: User = Depends(get_current_user),
):
    """Update an AI profile."""
    try:
        profile = ProfileManager.update_profile(profile_id, data)
        return profile
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete('/{profile_id}')
async def delete_profile(
    profile_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete an AI profile."""
    try:
        kind = profile_kind(ProfileManager.get_profile(profile_id))
        ProfileManager.delete_profile(profile_id)
        # Reset user default if they were using the deleted profile
        user = await db.get(User, current_user.id)
        if user and user.default_profile_id == profile_id:
            user.default_profile_id = 'default'
            user.updated_at = datetime.now(UTC).isoformat()
            await db.commit()
        telemetry.send(
            TelemetryEvent.AI_PROFILE_DELETED, {'provider_kind': kind}
        )
        return {'ok': True}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch('/{profile_id}/set-default')
async def set_default_profile(
    profile_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set a profile as the user's default."""
    # Verify the profile exists
    profile = ProfileManager.get_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail='Profile not found')
    user = await db.get(User, current_user.id)
    if not user:
        raise HTTPException(status_code=404, detail='User not found')
    user.default_profile_id = profile_id
    user.updated_at = datetime.now(UTC).isoformat()
    schedules_synced = 0
    if user.sync_profile_to_schedules:
        # Opt-in pref: re-pin the user's schedules that carry a
        # concrete ai_profile_id so they move to the new default too.
        # Rows holding 'default'/NULL already inherit the live default
        # via resolve_schedule_profile() and are deliberately
        # untouched; other users' schedules are out of scope.
        result = await db.execute(
            update(Schedule)
            .where(
                Schedule.created_by == user.id,
                Schedule.ai_profile_id.is_not(None),
                Schedule.ai_profile_id != DEFAULT_PROFILE_ID,
            )
            .values(ai_profile_id=profile_id)
        )
        schedules_synced = result.rowcount
    await db.commit()
    telemetry.send(
        TelemetryEvent.AI_PROFILE_DEFAULT_SET,
        {'provider_kind': profile_kind(profile)},
    )
    return {
        'ok': True,
        'default_profile_id': profile_id,
        'schedules_synced': schedules_synced,
    }


@router.post('/validate')
async def validate_profile(
    data: dict,
    _user: User = Depends(get_current_user),
):
    """Probe a profile's endpoint config without persisting anything.

    The Settings UI hits this on save so an unreachable base URL, a
    wrong/expired key, or a model id the provider has retired is caught
    on the config page rather than on the next agent run. Always returns
    200 — the verdict is the body's ``ok`` flag (with ``code``/``error``
    for display and ``reported_model`` echoed back on success).

    An optional ``profile_id`` names the profile being EDITED: the
    secret guard restores masked secret values in ``env`` against that
    profile's stored env before the probe runs (see
    ``app/rest_secret_guard.py``), so saving an edit with an untouched
    key validates the stored key, not the mask. Creation probes send
    no ``profile_id`` and must carry the real key.
    """
    result = await validate_profile_env(
        data.get('env') or {},
        backend=data.get('backend') or 'auto',
        api_format=data.get('api_format') or 'anthropic',
    )
    return result.to_dict()


@router.get('/chatgpt-pool')
async def list_pool_profiles(
    response: Response, _user: User = Depends(get_current_user),
):
    """List imported ChatGPT pool accounts available for task chat."""
    response.headers['Cache-Control'] = 'no-store'
    profiles = await asyncio.to_thread(chatgpt_pool_profiles.list_pool_profiles)
    return {'profiles': profiles}


@router.get('/{profile_id}/models')
async def get_profile_models(
    profile_id: str,
    _user: User = Depends(get_current_user),
):
    """List the models a configured profile's endpoint actually serves."""
    if chatgpt_pool_profiles.is_pool_profile(profile_id):
        profile = await asyncio.to_thread(
            chatgpt_pool_profiles.get_pool_profile, profile_id
        )
        if not profile:
            raise HTTPException(status_code=404, detail='Profile not found')
        model = profile['env']['OPENAI_MODEL']
        return {
            'profile_id': profile_id,
            'models': [{'id': model, 'label': model}],
            'error': None,
        }
    profile = ProfileManager.get_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail='Profile not found')
    return {'profile_id': profile_id, **await list_profile_models(profile)}


@router.get('/readiness')
async def get_readiness(_user: User = Depends(get_current_user)):
    """``{ready}``: false means the UI shows the set-up-AI prompt
    (``app/ai/ai_readiness.py``)."""
    return {'ready': await ai_readiness.ai_ready()}


@router.get('/engines')
async def get_engines(_user: User = Depends(get_current_user)):
    """Local runtimes the Settings → AI page can show."""
    return await ai_readiness.engine_availability()


@router.get('/presets')
async def get_provider_presets(
    _user: User = Depends(get_current_user),
):
    """Get hardcoded provider presets (Kimi, MiniMax, GLM, etc.)."""
    return {'presets': ProfileManager.get_provider_presets()}


class ProfileFromGatewayRequest(BaseModel):
    """Create or update an AI profile directly from a stored gateway."""

    gateway_id: str
    profile_id: str | None = None
    name: str | None = None
    model: str | None = None
    backend: str = 'direct'
    api_format: str = 'auto'
    set_as_default: bool = False


def _slugify_profile_id(raw: str) -> str:
    slug = re.sub(r'[^a-z0-9-]+', '-', raw.strip().lower()).strip('-')
    return slug or 'gateway-profile'


def _gateway_default_chat_models(gateway_id: str) -> list[str]:
    from app.main_3_4.gateway_models import cached_gateway_catalog  # noqa: PLC0415

    catalog = cached_gateway_catalog()
    if catalog is None:
        return []
    target_pid = '' if gateway_id in ('', 'magpie') else gateway_id
    out: list[str] = []
    for full_id in catalog.review_models:
        pid, bare = vision_gateways.split_gateway_model(full_id)
        if pid == target_pid and bare not in out:
            out.append(bare)
        if len(out) >= 20:
            break
    if not out:
        for full_id in catalog.available_review_models:
            pid, bare = vision_gateways.split_gateway_model(full_id)
            if pid == target_pid and bare not in out:
                out.append(bare)
            if len(out) >= 20:
                break
    return out


@router.get('/gateways')
async def list_reusable_gateways(
    refresh: bool = False,
    _user: User = Depends(get_current_user),
):
    """Expose non-secret summaries of configured gateways reusable by AI profiles."""
    from app.main_3_4.gateway_models import refresh_gateway_catalog  # noqa: PLC0415

    await refresh_gateway_catalog(force=refresh)
    gateways: list[dict] = []
    magpie_base = vision.get_magpie_base_url()
    if magpie_base:
        models = _gateway_default_chat_models('magpie')
        gateways.append({
            'id': 'magpie',
            'name': 'Magpie',
            'base_url': magpie_base,
            'api_key_set': bool(vision.get_magpie_api_key()),
            'models': models,
            'default_model': models[0] if models else '',
        })
    for row in vision.get_image_providers():
        pid = str(row.get('id') or '').strip()
        base = str(row.get('base_url') or '').strip()
        if not pid or not base:
            continue
        models = _gateway_default_chat_models(pid)
        gateways.append({
            'id': pid,
            'name': str(row.get('name') or pid).strip() or pid,
            'base_url': base,
            'api_key_set': bool(vision_gateways.first_gateway_key(row.get('api_key'))),
            'models': models,
            'default_model': models[0] if models else '',
        })
    return {'gateways': gateways}


@router.post('/from-gateway')
async def create_profile_from_gateway(
    body: ProfileFromGatewayRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create or update an AI profile reusing a stored gateway's URL and key."""
    if current_user.role != 'admin':
        raise HTTPException(status_code=403, detail='Admin access required')
    cfg = vision.load_vision_config()
    found = vision_gateways.lookup_gateway_credentials(
        cfg,
        body.gateway_id,
        magpie_base=vision.get_magpie_base_url(),
        magpie_key=vision.get_magpie_api_key(),
        birdsun_base=vision.get_birdsun_base(),
        birdsun_keys=vision.get_birdsun_api_keys(),
        nano_base=vision.get_nano_banana_base(),
        nano_key=vision.get_nano_banana_api_key(),
    )
    if found is None:
        raise HTTPException(status_code=404, detail='Gateway not found')
    gw_name, base_url, api_key = found
    if not base_url:
        raise HTTPException(status_code=400, detail='Gateway base URL is empty')
    if not api_key and not vision.magpie_is_loopback(base_url):
        raise HTTPException(
            status_code=400,
            detail='Gateway API key is missing; save key on the gateway first',
        )

    chosen_model = (body.model or '').strip()
    if not chosen_model:
        models = _gateway_default_chat_models(body.gateway_id)
        chosen_model = models[0] if models else ''

    profile_name = (body.name or '').strip() or f'{gw_name} Direct'
    profile_id = _slugify_profile_id(
        body.profile_id or f'{body.gateway_id}-direct'
    )
    if profile_id == DEFAULT_PROFILE_ID:
        profile_id = 'gateway-direct'

    env: dict[str, str] = {'ANTHROPIC_BASE_URL': base_url}
    if api_key:
        env['ANTHROPIC_AUTH_TOKEN'] = api_key
    if chosen_model:
        env['ANTHROPIC_MODEL'] = chosen_model

    existing = ProfileManager.get_profile(profile_id)
    try:
        if existing is not None:
            ProfileManager.update_profile(
                profile_id,
                {
                    'name': profile_name,
                    'description': f'Synced from gateway {gw_name}',
                    'env': env,
                    'backend': body.backend or 'direct',
                    'api_format': body.api_format or 'auto',
                },
            )
            created = False
        else:
            ProfileManager.create_profile(
                profile_id=profile_id,
                name=profile_name,
                env=env,
                description=f'Synced from gateway {gw_name}',
                load_global_mcp=False,
                backend=body.backend or 'direct',
                api_format=body.api_format or 'auto',
            )
            created = True
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if body.set_as_default:
        user = await db.get(User, current_user.id)
        if user is not None:
            user.default_profile_id = profile_id
            user.updated_at = datetime.now(UTC).isoformat()
            await db.commit()

    return {
        'ok': True,
        'created': created,
        'profile_id': profile_id,
        'name': profile_name,
        'base_url': base_url,
        'model': chosen_model,
    }
