"""Open-platform settings and explicitly allowlisted seller reads."""

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.auth import get_current_user
from app.models.user import User
from app.open_platform import service, settings
from app.open_platform.base import GatewayError
from app.open_platform.settings import Platform

router = APIRouter(prefix='/api/open-platform', tags=['open-platform'])


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    method: str = Field(min_length=1, max_length=120)
    params: dict[str, Any] = Field(default_factory=dict)


async def admin_user(user: User = Depends(get_current_user)) -> User:
    if user.role != 'admin':
        raise HTTPException(status_code=403, detail='Admin access required')
    return user


async def get_transport():
    client = httpx.AsyncClient(
        timeout=15,
        follow_redirects=False,
        trust_env=False,
    )
    try:
        yield client
    finally:
        await client.aclose()


def _no_store(response: Response) -> None:
    response.headers['Cache-Control'] = 'no-store'


@router.get('/config')
async def get_config(
    response: Response,
    _user: User = Depends(get_current_user),
):
    _no_store(response)
    try:
        return await asyncio.to_thread(settings.public_config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.put('/config/{platform}')
async def put_config(
    platform: Platform,
    body: dict,
    response: Response,
    _user: User = Depends(admin_user),
):
    _no_store(response)
    try:
        return await asyncio.to_thread(
            settings.save_credentials, platform, body
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except OSError:
        raise HTTPException(
            status_code=500, detail='开放平台加密配置保存失败'
        ) from None


async def _read(platform, method, params, transport):
    credentials = None
    try:
        credentials = await asyncio.to_thread(
            settings.get_credentials, platform
        )
        return await service.read(
            platform, credentials, transport, method, params
        )
    except GatewayError as exc:
        raise HTTPException(
            status_code=502,
            detail=service.scrub(
                {
                    'code': exc.code,
                    'sub_code': exc.sub_code,
                    'message': exc.message,
                },
                credentials,
            ),
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except httpx.HTTPError:
        raise HTTPException(
            status_code=502,
            detail={
                'code': 'transport_error',
                'message': '开放平台网络请求失败或超时，请检查连接与授权后重试',
            },
        ) from None


@router.post('/{platform}/read')
async def read_method(
    platform: Platform,
    body: ReadRequest,
    response: Response,
    _user: User = Depends(admin_user),
    transport=Depends(get_transport),
):
    _no_store(response)
    return await _read(platform, body.method, body.params, transport)


@router.post('/{platform}/test')
async def test_connection(
    platform: Platform,
    response: Response,
    _user: User = Depends(admin_user),
    transport=Depends(get_transport),
):
    _no_store(response)
    method, params = {
        'taobao': (
            'taobao.items.onsale.get',
            {
                'fields': 'num_iid',
                'page_no': 1,
                'page_size': 1,
            },
        ),
        'pdd': ('pdd.goods.cats.get', {'parent_cat_id': '0'}),
        'douyin': ('shop.getShopCategory', {'parent_id': '0'}),
    }[platform]
    return await _read(platform, method, params, transport)
