"""Unit tests for the shared captcha_auto_solve setting helper and API."""

from __future__ import annotations

import os

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import models  # noqa: F401
from app.auth import get_current_user
from app.database import get_db
from app.models.app_settings import AppSettings
from app.models.base import Base
from app.models.user import User
from app.routers.app_settings import router as settings_router
from app.utils.captcha import (
    CAPTCHA_AUTO_SOLVE_ENV,
    is_captcha_auto_solve_enabled,
    set_captcha_auto_solve_env,
)

pytestmark = pytest.mark.unit


@pytest_asyncio.fixture
async def settings_client():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    test_app = FastAPI()
    test_app.include_router(settings_router)

    async def _db_override():
        session = maker()
        try:
            yield session
        finally:
            await session.close()

    async def _admin_override():
        return User(
            id='u-admin',
            username='admin',
            email='admin@example.com',
            password_hash='x',
            role='admin',
        )

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[get_current_user] = _admin_override

    transport = ASGITransport(app=test_app)
    async with AsyncClient(
        transport=transport, base_url='http://testserver'
    ) as client:
        yield client, maker

    await engine.dispose()


def test_captcha_helper_defaults_false_and_round_trips(monkeypatch):
    monkeypatch.delenv(CAPTCHA_AUTO_SOLVE_ENV, raising=False)
    assert is_captcha_auto_solve_enabled() is False

    assert set_captcha_auto_solve_env(True) == 'true'
    assert os.environ[CAPTCHA_AUTO_SOLVE_ENV] == 'true'
    assert is_captcha_auto_solve_enabled() is True

    assert set_captcha_auto_solve_env(False) == 'false'
    assert os.environ[CAPTCHA_AUTO_SOLVE_ENV] == 'false'
    assert is_captcha_auto_solve_enabled() is False


@pytest.mark.asyncio
async def test_settings_api_normalizes_captcha_auto_solve_boolean(
    settings_client, monkeypatch
):
    client, maker = settings_client
    monkeypatch.delenv(CAPTCHA_AUTO_SOLVE_ENV, raising=False)

    initial = await client.get('/api/settings')
    assert initial.status_code == 200
    assert initial.json()['captcha_auto_solve'] == 'false'

    enable = await client.put(
        '/api/settings', json={'captcha_auto_solve': True}
    )
    assert enable.status_code == 200
    assert os.environ[CAPTCHA_AUTO_SOLVE_ENV] == 'true'
    assert is_captcha_auto_solve_enabled() is True

    async with maker() as db:
        row = await db.get(AppSettings, 'captcha_auto_solve')
        assert row is not None and row.value == 'true'

    fetched = await client.get('/api/settings')
    assert fetched.json()['captcha_auto_solve'] == 'true'

    disable = await client.put(
        '/api/settings', json={'captcha_auto_solve': False}
    )
    assert disable.status_code == 200
    assert os.environ[CAPTCHA_AUTO_SOLVE_ENV] == 'false'
    assert is_captcha_auto_solve_enabled() is False
