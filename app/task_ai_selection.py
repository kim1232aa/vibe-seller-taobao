import asyncio

from fastapi import HTTPException

from app.ai.chatgpt_pool_profiles import (
    get_pool_profile,
    is_pool_profile,
    is_pool_text_model,
)
from app.ai.profiles import DEFAULT_PROFILE_ID, ProfileManager
from app.models.task import Task
from app.schemas.task import TaskAISelection


async def validate_model_profile(profile_id: str, model: str | None) -> None:
    if is_pool_profile(profile_id):
        if not await asyncio.to_thread(get_pool_profile, profile_id):
            raise HTTPException(
                status_code=422, detail='选择的 ChatGPT 号池账号当前不可用'
            )
        if model is not None and not is_pool_text_model(model):
            raise HTTPException(status_code=422, detail='请选择号池对话模型')
        return
    if (
        model is not None
        and await asyncio.to_thread(ProfileManager.get_profile, profile_id) is None
    ):
        raise HTTPException(
            status_code=422,
            detail='Choose a configured AI provider to select a model.',
        )


async def resolve_task_selection(
    task: Task, selection: TaskAISelection
) -> tuple[str, str | None]:
    current_profile = task.ai_profile_id or DEFAULT_PROFILE_ID
    profile_id = selection.profile_id or current_profile
    if 'model' in selection.model_fields_set:
        model = selection.model
    else:
        model = task.ai_model if profile_id == current_profile else None
    if 'model' in selection.model_fields_set or is_pool_profile(profile_id):
        await validate_model_profile(profile_id, model)
    return profile_id, model
