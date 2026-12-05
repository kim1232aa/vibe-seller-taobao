"""Task profile options backed by imported ChatGPT Web accounts."""

import asyncio
from importlib.util import find_spec

from app.chatgpt_core.runtime import default_runtime
from app.chatgpt_core.utils.helper import IMAGE_MODELS
from app.schemas.task import TaskAISelection
from app.text_utils import sanitize_json

POOL_PROFILE_PREFIX = 'chatgpt-pool:'


def is_pool_profile(profile_id: str) -> bool:
    return profile_id.startswith(POOL_PROFILE_PREFIX)


def is_pool_text_model(model: str) -> bool:
    return model not in IMAGE_MODELS and not model.startswith('chatgpt-pool/')


def _default_model(account: dict) -> str:
    model = str(account.get('default_model_slug') or '').strip()
    if model and is_pool_text_model(model):
        try:
            return TaskAISelection(model=model).model or 'auto'
        except ValueError:
            pass
    return 'auto'


def list_pool_profiles() -> list[dict]:
    runtime = default_runtime()
    if not runtime.config.enabled or (
        runtime.backend_factory is None and find_spec('curl_cffi') is None
    ):
        return []
    profiles = []
    for account in runtime.accounts.list_text_accounts():
        account_id = account['token_id']
        profiles.append({
            'id': f'{POOL_PROFILE_PREFIX}{account_id}',
            'name': f'ChatGPT 号池 / {account["type"]} · {account_id}',
            'backend': 'direct',
            'api_format': 'openai',
            'env': {'OPENAI_MODEL': _default_model(account)},
        })
    return profiles


def get_pool_profile(profile_id: str) -> dict | None:
    return next(
        (row for row in list_pool_profiles() if row['id'] == profile_id), None
    )


async def complete_pool_chat(
    body: dict, account_id: str, timeout: float
) -> dict:
    from app.chatgpt_core.protocol.openai_v1_chat_complete import (  # noqa: PLC0415
        handle,
    )

    async with asyncio.timeout(timeout):
        response = await asyncio.to_thread(
            handle, sanitize_json(body), account_id=account_id
        )
    if not isinstance(response, dict):
        raise ValueError('Expected a JSON object from the ChatGPT pool.')
    return sanitize_json(response)
