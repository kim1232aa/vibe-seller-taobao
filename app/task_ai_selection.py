import asyncio

from fastapi import HTTPException

from app.ai.profiles import DEFAULT_PROFILE_ID, ProfileManager
from app.models.task import Task
from app.schemas.task import TaskAISelection


async def validate_model_profile(profile_id: str, model: str | None) -> None:
    if (
        model is not None
        and await asyncio.to_thread(ProfileManager.get_profile, profile_id)
        is None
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
        await validate_model_profile(profile_id, selection.model)
        return profile_id, selection.model
    return profile_id, task.ai_model if profile_id == current_profile else None
