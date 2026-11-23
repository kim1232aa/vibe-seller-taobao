"""Vision config, kie/magpie providers, and the confirm-card registry."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import math
import os
from pathlib import Path

import httpx

from app import vision_catalog, vision_models
from app.config import VIBE_SELLER_DIR
from app.events.bus import event_bus

logger = logging.getLogger(__name__)

VISION_CONFIG_PATH = VIBE_SELLER_DIR / 'vision.json'

_KIE_BASE = 'https://api.kie.ai'
_KIE_UPLOAD_BASE = 'https://kieai.redpandaai.co'
CREDIT_USD = 0.005
USD_CNY = 7.2


ImageModel = vision_catalog.ImageModel


class VisionConfigError(RuntimeError):
    """Missing/invalid vision config. ``status_code`` is 400-style."""

    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


class RatioUnsupported(RuntimeError):
    """This family does not accept the requested ratio as a parameter."""


class AspectRatioMismatch(RuntimeError):
    """Decoded pixels do not match the requested aspect ratio."""


def image_models() -> list[ImageModel]:
    """Selectable tiers in display order; the first is the default."""
    return vision_catalog.current_models()


def default_model() -> str:
    """The default model id: the first selectable tier."""
    return image_models()[0].id


def model_ids() -> list[str]:
    """Valid model ids, in display order (default first)."""
    return [m.id for m in image_models()]


def is_known_model(model_id: str | None) -> bool:
    """Whether ``model_id`` is in the catalog, hidden tiers included."""
    return any(m.id == model_id for m in vision_catalog.all_models())


def resolve_model_id(model_id: str | None) -> str:
    """A requested id → the id to use (catalog, successor, or default)."""
    if is_known_model(model_id):
        return model_id
    successor = vision_catalog.retired_successor(model_id or '')
    if is_known_model(successor):
        return successor
    return default_model()


def resolve_proposal_id(model_id: str | None, keep: str | None = None) -> str:
    """The model a NEW confirm card proposes (visible, or in-flight keep)."""
    ids = model_ids()
    if model_id in ids:
        return model_id
    if model_id and model_id == keep and is_known_model(model_id):
        return model_id
    successor = vision_catalog.retired_successor(model_id or '')
    if successor in ids:
        return successor
    return ids[0]


def get_model(model_id: str | None) -> ImageModel:
    """Resolve a model id to its ``ImageModel`` (see resolve_model_id)."""
    wanted = resolve_model_id(model_id)
    return next(m for m in vision_catalog.all_models() if m.id == wanted)


def catalog_public(include: str | None = None) -> list[dict]:
    """Public catalog rows (id/provider/label/price). Never the kie slug."""
    models = image_models()
    if include and include not in {m.id for m in models}:
        models = models + [
            m for m in vision_catalog.all_models() if m.id == include
        ]
    return [
        {
            'id': m.id,
            'provider': m.provider,
            'label': m.label,
            'usd': round(m.usd, 4),
            'cny': round(m.usd * USD_CNY, 2),
            'default': i == 0,
        }
        for i, m in enumerate(models)
    ]


def resolve_provider(provider: str | None, model: str | None = None) -> str:
    """``kie`` (default) or ``magpie``. A slash in the model id is magpie."""
    if model and '/' in model:
        return 'magpie'
    p = (provider or '').strip().lower()
    if p in ('kie', 'magpie'):
        return p
    return 'kie'


def magpie_catalog_public() -> list[dict]:
    """Gateway model ids as confirm-card rows (no kie.ai prices)."""
    ids = vision_models.MAGPIE_MODEL_IDS
    return [
        {
            'id': mid,
            'provider': 'Magpie',
            'label': mid,
            'usd': 0.0,
            'cny': 0.0,
            'default': i == 0,
        }
        for i, mid in enumerate(ids)
    ]


def resolve_request_model(
    provider: str | None, model: str | None, keep: str | None = None
) -> str:
    """Model id for a new confirm card; magpie defaults to MAGPIE_MODEL_IDS[0]."""
    backend = resolve_provider(provider, model)
    if backend != 'magpie':
        return resolve_proposal_id(model, keep=keep)
    wanted = (model or '').strip()
    if wanted:
        if (
            is_known_model(wanted)
            and wanted not in vision_models.MAGPIE_MODEL_IDS
        ):
            raise VisionConfigError(
                f'model {wanted!r} is a kie catalog id; '
                'do not send it to magpie'
            )
        return wanted
    ids = vision_models.MAGPIE_MODEL_IDS
    return keep if keep in ids else ids[0]


def resolve_confirm_provider(
    *,
    decision_provider: str | None,
    request_provider: str | None,
    model: str | None,
) -> str:
    """Provider after confirm. Explicit request magpie is kept unless changed."""
    explicit = (decision_provider or '').strip().lower()
    if explicit in ('kie', 'magpie'):
        return resolve_provider(explicit, model)
    if model and '/' in model:
        return 'magpie'
    return resolve_provider(request_provider, model)


def build_confirm_card(
    *,
    prompt: str,
    model: str,
    reference_images: list | None = None,
    output_name: str = 'image.png',
    kind: str = '',
    aspect_ratio: str | None = None,
    provider: str | None = None,
) -> dict:
    """Confirm-card payload: prompt/model/catalog plus ratio and provider."""
    backend = resolve_provider(provider, model)
    models = (
        magpie_catalog_public()
        if backend == 'magpie'
        else catalog_public(include=model)
    )
    if backend == 'magpie' and model not in {m['id'] for m in models}:
        models = magpie_catalog_public()
        models.insert(
            0,
            {
                'id': model,
                'provider': 'Magpie',
                'label': model,
                'usd': 0.0,
                'cny': 0.0,
                'default': False,
            },
        )
    return {
        'prompt': prompt,
        'model': model,
        'models': models,
        'reference_images': list(reference_images or []),
        'output_name': output_name,
        'kind': kind,
        'aspect_ratio': aspect_ratio or '',
        'provider': backend,
    }


def config_update_kwargs(body: dict) -> dict:
    """Fields present on a config PUT; omitted keys stay stored."""
    keys = ('kie_api_key', 'magpie_api_key', 'magpie_base_url')
    return {k: body.get(k) or '' for k in keys if k in body}


def vision_ready() -> bool:
    """True when any image backend can run (or VISION_FAKE)."""
    return is_fake() or bool(get_kie_api_key()) or backend_configured('magpie')


# ─────────────────────────── config ───────────────────────────


def load_vision_config() -> dict:
    """Return the raw config dict (``{}`` if unset/unreadable)."""
    try:
        return json.loads(VISION_CONFIG_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


_UNSET = object()


def save_vision_config(
    kie_api_key=_UNSET,
    magpie_api_key=_UNSET,
    magpie_base_url=_UNSET,
) -> None:
    """Persist vision secrets (0600). Empty string clears a field."""
    cfg = load_vision_config()
    if kie_api_key is not _UNSET:
        cfg['kie_api_key'] = (kie_api_key or '').strip()
    if magpie_api_key is not _UNSET:
        cfg['magpie_api_key'] = (magpie_api_key or '').strip()
    if magpie_base_url is not _UNSET:
        cfg['magpie_base_url'] = (magpie_base_url or '').strip()
    VISION_CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding='utf-8')
    try:
        VISION_CONFIG_PATH.chmod(0o600)
    except OSError:
        pass


def _cfg_secret(env_name: str, file_key: str) -> str | None:
    env = os.environ.get(env_name, '').strip()
    if env:
        return env
    return (load_vision_config().get(file_key) or '').strip() or None


def get_kie_api_key() -> str | None:
    """The configured kie.ai key, or None. Env var wins (for CI)."""
    return _cfg_secret('KIE_API_KEY', 'kie_api_key')


def get_magpie_api_key() -> str | None:
    """Magpie gateway key from MAGPIE_API_KEY or vision.json. Env wins."""
    return _cfg_secret('MAGPIE_API_KEY', 'magpie_api_key')


def get_magpie_base_url() -> str | None:
    """Magpie gateway origin from MAGPIE_BASE_URL or vision.json. Env wins."""
    env = os.environ.get('MAGPIE_BASE_URL', '').strip()
    if env:
        return env.rstrip('/')
    url = (load_vision_config().get('magpie_base_url') or '').strip()
    return url.rstrip('/') or None


def mask_key(key: str | None) -> str:
    """Last-4 mask for display; never returns the full secret."""
    if not key:
        return ''
    if len(key) <= 4:
        return '••••'
    return '••••' + key[-4:]


def is_fake() -> bool:
    """True when the network should be skipped (e2e/CI)."""
    return os.environ.get('VISION_FAKE', '').lower() in ('1', 'true', 'yes')


def backend_configured(provider: str | None) -> bool:
    """Whether the named backend has credentials (not VISION_FAKE)."""
    if resolve_provider(provider) == 'magpie':
        return bool(get_magpie_api_key() and get_magpie_base_url())
    return bool(get_kie_api_key())


# Confirm registry: never times out; one pending card per task.

_pending_confirms: dict[str, asyncio.Future] = {}
_pending_by_task: dict[str, str] = {}  # task_id -> request_id
_pending_payload: dict[str, dict] = {}  # card payload for reconnect


def create_confirm(
    request_id: str, task_id: str, payload: dict | None = None
) -> asyncio.Future:
    """Register a pending confirmation and return its future."""
    fut: asyncio.Future = asyncio.get_event_loop().create_future()
    _pending_confirms[request_id] = fut
    _pending_by_task[task_id] = request_id
    _pending_payload[request_id] = payload or {}
    return fut


def get_pending_request(task_id: str) -> dict | None:
    """Still-pending confirm card for ``task_id``, or None."""
    req_id = _pending_by_task.get(task_id)
    if not req_id:
        return None
    fut = _pending_confirms.get(req_id)
    if fut is None or fut.done():
        return None
    return {'request_id': req_id, **_pending_payload.get(req_id, {})}


def supersede_pending(task_id: str) -> str | None:
    """Resolve any pending confirm for this task as superseded.

    Returns the superseded request_id (for an expiry event) or None.
    """
    old_id = _pending_by_task.get(task_id)
    if not old_id:
        return None
    fut = _pending_confirms.get(old_id)
    if fut is not None and not fut.done():
        fut.set_result({'action': 'superseded'})
        return old_id
    return None


def resolve_confirm(request_id: str, payload: dict) -> bool:
    """Resolve a pending confirmation. Returns False if unknown/done."""
    fut = _pending_confirms.get(request_id)
    if fut is None or fut.done():
        return False
    fut.set_result(payload)
    return True


def discard_confirm(request_id: str, task_id: str | None = None) -> None:
    _pending_confirms.pop(request_id, None)
    _pending_payload.pop(request_id, None)
    if task_id and _pending_by_task.get(task_id) == request_id:
        _pending_by_task.pop(task_id, None)


async def interrupt_pending_confirm(task_id: str) -> bool:
    """Retire a pending confirm as ``interrupted`` when the user chats."""
    pending = get_pending_request(task_id)
    if not pending:
        return False
    resolve_confirm(pending['request_id'], {'action': 'interrupted'})
    await event_bus.emit(
        'image_request_interrupted',
        {'task_id': task_id, 'request_id': pending['request_id']},
    )
    return True


async def _upload_local_file(
    client: httpx.AsyncClient, path: Path, api_key: str
) -> str:
    """Base64-upload a local image to kie.ai, return its temp URL."""
    raw = await asyncio.to_thread(path.read_bytes)
    data = base64.b64encode(raw).decode('ascii')
    ext = path.suffix.lstrip('.').lower() or 'png'
    resp = await client.post(
        f'{_KIE_UPLOAD_BASE}/api/file-base64-upload',
        headers={'Authorization': f'Bearer {api_key}'},
        json={
            'base64Data': f'data:image/{ext};base64,{data}',
            'uploadPath': 'images',
            'fileName': path.name,
        },
    )
    body = resp.json()
    url = (body.get('data') or {}).get('downloadUrl') or (
        body.get('data') or {}
    ).get('url')
    if not url:
        raise RuntimeError(f'kie.ai upload failed: {body}')
    return url


async def _resolve_reference(
    client: httpx.AsyncClient, ref: str, task_dir: Path, api_key: str
) -> str | None:
    """Turn a reference (URL or workspace path) into a kie.ai URL."""
    if ref.startswith(('http://', 'https://')):
        return ref
    local = (task_dir / ref).resolve()
    if not local.is_file() or not local.is_relative_to(task_dir.resolve()):
        return None
    return await _upload_local_file(client, local, api_key)


# kie.ai poll budget is per resolution tier (4K tails past 240s).
_POLL_EVERY_S = 4
_POLL_BUDGET_S = {'1K': 240, '2K': 240, '4K': 600}
_POLL_BUDGET_DEFAULT_S = 240


def poll_budget_s(m: ImageModel) -> int:
    """Seconds we are willing to poll for *m*'s resolution tier."""
    return _POLL_BUDGET_S.get(
        str(m.extra.get('resolution') or ''), _POLL_BUDGET_DEFAULT_S
    )


_RATIO_TOLERANCE = 0.02


def kie_family_id(model_id: str) -> str:
    """Served catalog model id → family id (exact id or ``{id}-{suffix}``)."""
    wanted = (model_id or '').strip()
    families = vision_catalog.served().families
    ids = {f['id'] for f in families}
    if wanted in ids:
        return wanted
    for fam in families:
        fid = fam['id']
        prefix = fid + '-'
        if wanted.startswith(prefix) and wanted[len(prefix) :] in {
            t['suffix'] for t in fam['tiers'] if t['suffix']
        }:
            return fid
    return wanted


def apply_kie_ratio(image_input: dict, family_id: str, ratio: str) -> dict:
    """Write the family's documented ratio field, or raise unsupported."""
    cap = vision_models.RATIO_CAPABILITIES.get(family_id)
    wanted = (ratio or '').strip()
    if not cap or not wanted:
        raise RatioUnsupported(
            f'{family_id} does not accept aspect ratio {wanted or ratio!r} '
            f'(unsupported-for-ratio)'
        )
    mapped = (cap.get('map') or {}).get(wanted, wanted)
    if mapped not in cap['values']:
        raise RatioUnsupported(
            f'{family_id} does not accept aspect ratio {wanted} '
            f'(unsupported-for-ratio; documented values: '
            f'{", ".join(cap["values"])})'
        )
    field = cap['field']
    image_input[field] = mapped
    return image_input


def _parse_ratio(ratio: str) -> tuple[int, int]:
    parts = (ratio or '').strip().split(':')
    msg = f'invalid aspect ratio {ratio!r} (unsupported-for-ratio)'
    if len(parts) != 2:
        raise RatioUnsupported(msg)
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError:
        raise RatioUnsupported(msg)
    if w <= 0 or h <= 0:
        raise RatioUnsupported(msg)
    return w, h


# Magpie live call (2026-11-24): size=1024x1365 for 3:4 returned 1086x1448.
# Short side is computed, not a per-ratio constant.
_MAGPIE_SIZE_SHORT = 1024


def magpie_size(ratio: str, *, short: int = _MAGPIE_SIZE_SHORT) -> str:
    """``{width}x{height}`` for magpie's live-verified ``size`` field."""
    rw, rh = _parse_ratio(ratio)
    if rw <= rh:
        width = short
        height = max(1, round(short * rh / rw))
    else:
        height = short
        width = max(1, round(short * rw / rh))
    return f'{width}x{height}'


def _fmt_ratio(width: int, height: int) -> str:
    g = math.gcd(width, height) or 1
    return f'{width // g}:{height // g}'


def assert_image_aspect(data: bytes, ratio: str, model: str) -> None:
    """Decode bytes and fail unless width:height matches ``ratio``."""
    try:
        from PIL import Image  # noqa: PLC0415 — optional, same as _fake_png
    except ImportError as e:
        raise AspectRatioMismatch(
            f'{model}: cannot verify {ratio} (Pillow not installed)'
        ) from e
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        width, height = img.size
    except Exception as e:
        raise AspectRatioMismatch(
            f'{model}: returned bytes are not a decodable image '
            f'(requested {ratio})'
        ) from e
    rw, rh = _parse_ratio(ratio)
    expected = rw / rh
    actual = width / height
    if abs(actual - expected) / expected > _RATIO_TOLERANCE:
        got = _fmt_ratio(width, height)
        raise AspectRatioMismatch(
            f'{model} returned {width}x{height} ({got}), not {ratio}'
        )


class GenerationTimeout(RuntimeError):
    """Poll budget ran out; ``kie_task_id`` must be resumed, not recreated."""

    def __init__(self, kie_task_id: str, waited_s: int, model_id: str):
        self.kie_task_id = kie_task_id
        self.waited_s = waited_s
        self.model_id = model_id
        super().__init__(
            f'kie.ai generation still running after {waited_s}s '
            f'(model {model_id}, kie taskId {kie_task_id})'
        )


async def generate_image(
    *,
    prompt: str,
    model: str,
    reference_images: list[str],
    task_dir: Path,
    resume_task_id: str | None = None,
    aspect_ratio: str | None = None,
    provider: str | None = None,
) -> bytes:
    """Generate one image. Magpie sends size+aspect_ratio; pixels are checked."""
    ratio = (aspect_ratio or '').strip() or None
    backend = resolve_provider(provider, model)
    check_pixels = bool(ratio) and ratio.lower() != 'auto'
    if check_pixels:
        magpie_size(ratio) if backend == 'magpie' else _parse_ratio(ratio)
    if is_fake():
        png = _fake_png(prompt, model, ratio if check_pixels else None)
        if check_pixels:
            assert_image_aspect(png, ratio, model)
        return png
    if backend == 'magpie':
        png = await _generate_magpie(
            prompt=prompt,
            model=model,
            aspect_ratio=ratio,
            reference_images=reference_images,
            task_dir=task_dir,
        )
    else:
        png = await _generate_kie(
            prompt=prompt,
            model=model,
            reference_images=reference_images,
            task_dir=task_dir,
            resume_task_id=resume_task_id,
            aspect_ratio=ratio,
        )
    if check_pixels:
        assert_image_aspect(png, ratio, model)
    return png


_MAGPIE_MIME = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
    'gif': 'image/gif',
}


def _magpie_reference_payload(ref: str, task_dir: Path) -> str:
    if ref.startswith(('http://', 'https://', 'data:')):
        return ref
    local = (task_dir / ref).resolve()
    if not local.is_file() or not local.is_relative_to(task_dir.resolve()):
        raise VisionConfigError(f'reference image not found: {ref}')
    ext = local.suffix.lstrip('.').lower() or 'png'
    mime = _MAGPIE_MIME.get(ext, 'image/png')
    b64 = base64.b64encode(local.read_bytes()).decode('ascii')
    return f'data:{mime};base64,{b64}'


async def _generate_magpie(
    *,
    prompt: str,
    model: str,
    aspect_ratio: str | None,
    reference_images: list[str] | None = None,
    task_dir: Path | None = None,
) -> bytes:
    api_key = get_magpie_api_key()
    if not api_key:
        raise VisionConfigError('magpie API key not configured')
    base = get_magpie_base_url()
    if not base:
        raise VisionConfigError('magpie base URL not configured')
    refs = [r for r in (reference_images or []) if r]
    payloads: list[str] = []
    if refs:
        if task_dir is None:
            raise VisionConfigError('reference images require a task directory')
        payloads = [_magpie_reference_payload(r, task_dir) for r in refs]
    body: dict = {'model': model, 'prompt': prompt}
    if len(payloads) == 1:
        body['image'] = payloads[0]
    elif len(payloads) > 1:
        body['images'] = payloads
    if aspect_ratio:
        if aspect_ratio.lower() == 'auto':
            raise RatioUnsupported(
                'magpie does not accept aspect ratio '
                f'{aspect_ratio!r} (unsupported-for-ratio)'
            )
        body['size'] = magpie_size(aspect_ratio)
        body['aspect_ratio'] = aspect_ratio
    logger.info('magpie generate model=%s key=%s', model, mask_key(api_key))
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            f'{base}/v1/images/generations',
            headers={'Authorization': f'Bearer {api_key}'},
            json=body,
        )
        try:
            payload = resp.json()
        except ValueError as e:
            raise RuntimeError(
                f'magpie generation failed: HTTP {resp.status_code}'
            ) from e
        data = payload.get('data') if isinstance(payload, dict) else None
        if not data:
            err = (
                (payload.get('error') or {})
                if isinstance(payload, dict)
                else payload
            )
            raise RuntimeError(f'magpie generation failed: {err or payload}')
        item = data[0]
        raw = item.get('b64_json')
        if raw:
            return base64.b64decode(raw)
        url = item.get('url')
        if url:
            img = await client.get(url)
            return img.content
        raise RuntimeError(f'magpie generation failed: {payload}')


async def _generate_kie(
    *,
    prompt: str,
    model: str,
    reference_images: list[str],
    task_dir: Path,
    resume_task_id: str | None,
    aspect_ratio: str | None,
) -> bytes:
    if aspect_ratio:
        apply_kie_ratio({}, kie_family_id(model), aspect_ratio)
    api_key = get_kie_api_key()
    if not api_key:
        raise RuntimeError('kie.ai API key not configured')
    m = get_model(model)

    async with httpx.AsyncClient(timeout=120) as client:
        if resume_task_id:
            kie_task = resume_task_id
            logger.info(
                'Resuming kie.ai job %s (model %s) instead of creating a '
                'new one',
                kie_task,
                m.id,
            )
        else:
            resolved: list[str] = []
            for ref in reference_images or []:
                url = await _resolve_reference(client, ref, task_dir, api_key)
                if url:
                    resolved.append(url)

            image_input: dict = {'prompt': prompt}
            if m.ref_array:
                image_input[m.ref_field] = resolved
            elif resolved:
                image_input[m.ref_field] = resolved[0]
            image_input.update(m.extra)
            if aspect_ratio:
                apply_kie_ratio(image_input, kie_family_id(model), aspect_ratio)

            create = await client.post(
                f'{_KIE_BASE}/api/v1/jobs/createTask',
                headers={'Authorization': f'Bearer {api_key}'},
                json={'model': m.slug, 'input': image_input},
            )
            cbody = create.json()
            kie_task = (cbody.get('data') or {}).get('taskId')
            if not kie_task:
                raise RuntimeError(f'kie.ai createTask failed: {cbody}')

        budget_s = poll_budget_s(m)
        result_url = None
        for _ in range(max(1, budget_s // _POLL_EVERY_S)):
            await asyncio.sleep(_POLL_EVERY_S)
            info = await client.get(
                f'{_KIE_BASE}/api/v1/jobs/recordInfo',
                params={'taskId': kie_task},
                headers={'Authorization': f'Bearer {api_key}'},
            )
            data = info.json().get('data') or {}
            state = data.get('state')
            if state == 'success':
                result_json = json.loads(data.get('resultJson') or '{}')
                urls = result_json.get('resultUrls') or []
                if urls:
                    result_url = urls[0]
                break
            if state == 'fail':
                raise RuntimeError(
                    f'kie.ai generation failed: {data.get("failMsg")}'
                )
        if not result_url:
            raise GenerationTimeout(kie_task, budget_s, m.id)

        img = await client.get(result_url)
        return img.content


def _fake_png(
    prompt: str, model: str, aspect_ratio: str | None = None
) -> bytes:
    """Deterministic placeholder PNG for VISION_FAKE (Pillow if present)."""
    try:
        from PIL import Image, ImageDraw  # noqa: PLC0415

        width, height = 512, 512
        if aspect_ratio:
            rw, rh = _parse_ratio(aspect_ratio)
            if rw <= rh:
                width, height = max(1, 512 * rw // rh), 512
            else:
                width, height = 512, max(1, 512 * rh // rw)
        img = Image.new('RGB', (width, height), (240, 240, 245))
        draw = ImageDraw.Draw(img)
        draw.rectangle(
            [8, 8, max(9, width - 9), max(9, height - 9)],
            outline=(30, 41, 82),
            width=4,
        )
        draw.text((20, 20), f'FAKE\n{model}', fill=(30, 41, 82))
        draw.text(
            (20, max(20, height - 42)),
            (prompt or '')[:60],
            fill=(90, 90, 100),
        )
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return buf.getvalue()
    except Exception:
        return base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42m'
            'NkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
        )
