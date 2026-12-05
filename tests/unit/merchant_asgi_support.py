"""Shared ASGI support fixture and helpers for Taobao merchant MCP tests."""

from __future__ import annotations

from contextlib import asynccontextmanager
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
import httpx
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import mcp_server
from app.api_token_scope import ApiTokenScopeMiddleware
from app.auth import create_token
from app.buyershow.storage import BuyerShowStorage
from app.config import AI_BOT_ROLE, AI_BOT_USER_ID
from app.database import get_db
from app.free_studio.storage import FreeStudioStorage
from app.image_library.paths import LibraryPaths
from app.interactive_only import InteractiveOnlyMiddleware
from app.item_manage.service import ItemManageService
from app.item_manage.storage import PlanStore
from app.marketing.store import MarketingStore
from app.models.app_settings import AppSettings
from app.models.base import Base
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store
from app.models.task import Task
from app.models.user import User
from app.routers import (
    detail_studio as detail_routes,
    image_library as lib_routes,
    item_manage as item_routes,
    marketing as marketing_routes,
    tasks as tasks_routes,
    video_reverse as reverse_routes,
    video_studio as video_routes,
)
from tests.unit.test_item_manage_excel_health import workbook_bytes
from tests.unit.test_item_manage_service import FakeGateway
from tests.unit.video_reverse_fixtures import stage1_payload, stage2_payload

DETAIL = 'vibe_seller_taobao_detail_studio'
LIBRARY = 'vibe_seller_taobao_image_library'
ITEM_MANAGE = 'vibe_seller_taobao_item_manage'
MARKETING = 'vibe_seller_taobao_marketing'
VIDEO = 'vibe_seller_taobao_video_studio'


def img_bytes(size=(750, 1000), color=(40, 120, 200), fmt='JPEG') -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format=fmt)
    return buf.getvalue()


async def invoke(tool: str, action: str, **args):
    return json.loads(
        await mcp_server.handle_tool_call(tool, {'action': action, **args})
    )


@asynccontextmanager
async def merchant_env(tmp_path, monkeypatch):
    """A live FastAPI app over ASGI with two stores and both role tokens.

    Yields the human UI client, the AI-bot client, the task workspaces and
    the image ids that must stay invisible to a store-bound task.
    """
    home = tmp_path / 'vibe_home'
    home.mkdir(parents=True)
    task_root = home / 'tasks' / 'acme-task'
    task_root.mkdir(parents=True)
    other_task_root = home / 'tasks' / 'acme-task-2'
    other_task_root.mkdir(parents=True)

    monkeypatch.setenv('VIBE_HOME', str(home))
    monkeypatch.setenv('DETAIL_STUDIO_DIR', str(home / 'detail_studio'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.setenv('VIBE_MARKETING_DIR', str(home / 'marketing'))
    monkeypatch.setenv('FREE_STUDIO_DIR', str(home / 'free_studio'))
    monkeypatch.setattr(mcp_server, 'VIBE_SELLER_DIR', home)
    monkeypatch.setattr(
        'app.main_3_4.ecommerce_presets.PRESET_PROMPTS_FILE',
        tmp_path / 'studio_presets.json',
    )

    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    lib_paths = LibraryPaths(
        home=home,
        data=home / 'data',
        downloads=home / 'downloads',
        materials=home / 'material_center',
        buyershow=home / 'buyershow',
        free_studio=home / 'free_studio',
    )
    acme_img = home / 'main_3_4' / 'acme' / 'acme_slot.png'
    other_img = home / 'main_3_4' / 'other' / 'other_slot.png'
    mat_img = home / 'material_center' / 'acme' / 'acme_scene.png'
    for path, color in (
        (acme_img, (200, 40, 40)),
        (other_img, (40, 200, 40)),
        (mat_img, (40, 40, 200)),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(img_bytes((800, 800), color, fmt='PNG'))

    buyer_storage = BuyerShowStorage(lib_paths.buyershow)
    bs_task = buyer_storage.save_source_and_create_task_sync(
        filename='bs.png',
        raw_bytes=img_bytes((600, 800), (90, 90, 90), fmt='PNG'),
        mode='single',
        custom_prompt='global',
        ai_model='acme/bs',
    )
    bs_meta = buyer_storage.write_single_output_sync(
        bs_task['task_id'],
        img_bytes((600, 800), (110, 110, 110), fmt='PNG'),
        'bs',
    )
    buyer_storage.update_task_sync(
        bs_task['task_id'], {**bs_meta, 'status': 'succeeded'}
    )
    bs_img_id = (
        f'buyershow:{bs_task["task_id"]}:'
        + __import__('hashlib')
        .sha256(bs_meta['panorama_filename'].encode('utf-8'))
        .hexdigest()[:24]
    )

    fs_storage = FreeStudioStorage(lib_paths.free_studio)
    fs_sess, fs_turn = fs_storage.create_or_append_turn_sync(
        session_id=None,
        title='global free',
        prompt='free prompt',
        effective_prompt='free prompt',
        model='fake/m',
        provider='magpie',
        mode='generate',
        output_size='2k',
        aspect_ratio='1:1',
        resolved_aspect_ratio='1:1',
        target_pixels=(512, 512),
        count=1,
        references=[],
        reference_strengths={},
    )
    fs_img_id = f'free_studio:{fs_turn["images"][0]["id"]}'
    fs_storage.record_image_success_sync(
        fs_sess['id'],
        fs_turn['id'],
        fs_turn['images'][0]['id'],
        img_bytes((512, 512), (10, 150, 150), fmt='PNG'),
    )

    async with sessions() as db:
        db.add_all([
            AppSettings(key='auth_required', value='true'),
            User(
                id=AI_BOT_USER_ID,
                username='ai-bot',
                email='bot@example.com',
                password_hash='x',
                role=AI_BOT_ROLE,
                is_active=True,
            ),
            User(
                id='human-admin',
                username='operator',
                email='operator@example.com',
                password_hash='x',
                role='admin',
                is_active=True,
            ),
            Store(id='acme', name='Acme Shop', platforms='["taobao"]'),
            Store(id='other', name='Other Shop', platforms='["taobao"]'),
            Task(
                id='acme-task',
                title='acme task',
                store_id='acme',
                created_by='human-admin',
                status='running',
            ),
            Task(
                id='acme-task-2',
                title='acme task 2',
                store_id='acme',
                created_by='human-admin',
                status='running',
            ),
            MaterialCenterItem(
                id='mc-acme',
                store_id='acme',
                item_id='100000000001',
                title='Acme 陶瓷杯',
                cover_url='https://example.com/acme-cup.jpg',
                reference_images=[
                    {'slot': 1, 'url': 'https://example.com/acme-cup.jpg'}
                ],
                copy_draft={'sell_point_1': '双层防烫'},
            ),
            Main34Item(
                id='m34-acme',
                store_id='acme',
                item_id='100000000001',
                title='Acme 陶瓷杯',
            ),
            Main34Item(
                id='m34-other',
                store_id='other',
                item_id='200000000001',
                title='Other 商品',
            ),
        ])
        await db.flush()
        db.add_all([
            Main34Candidate(
                candidate_id='cand_acme',
                workbench_item_id='m34-acme',
                store_id='acme',
                item_id='100000000001',
                image_path=str(acme_img),
                model='acme/model',
                generation_note=json.dumps({'prompt': 'Acme 主图'}),
                ai_review='{"verdict":"pass","reasons":[]}',
                created_at='2026-12-01T10:00:00+00:00',
            ),
            Main34Candidate(
                candidate_id='cand_other',
                workbench_item_id='m34-other',
                store_id='other',
                item_id='200000000001',
                image_path=str(other_img),
                model='other/model',
                generation_note=json.dumps({'prompt': 'Other 主图'}),
                ai_review='{"verdict":"pass","reasons":[]}',
                created_at='2026-12-01T11:00:00+00:00',
            ),
            MaterialCenterCandidate(
                candidate_id='mat_acme',
                center_item_id='mc-acme',
                store_id='acme',
                item_id='100000000001',
                image_path=str(mat_img),
                material_type='scene',
                model='acme/mat-model',
                generation_note='Acme 场景',
                created_at='2026-12-01T12:00:00+00:00',
            ),
        ])
        await db.commit()

    fake_gateway = FakeGateway()

    async def fake_list_items(scope: str):
        return [
            item.model_copy(deep=True)
            for item in fake_gateway.items.values()
            if item.scope == scope
        ]

    async def fake_export_excel():
        return 'qianniu-export.xlsx', workbook_bytes()

    fake_gateway.list_items = fake_list_items
    fake_gateway.export_excel = fake_export_excel
    item_service = ItemManageService(PlanStore(tmp_path / 'item_plans.sqlite3'))
    mkt_store = MarketingStore(home / 'marketing' / 'drafts.json')

    @asynccontextmanager
    async def gateway_factory(_store):
        yield fake_gateway

    rev_responses = iter([stage1_payload(), stage2_payload()])

    def rev_reply(_request):
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                next(rev_responses), ensure_ascii=False
                            )
                        }
                    }
                ]
            },
        )

    rev_gateway = httpx.AsyncClient(transport=httpx.MockTransport(rev_reply))

    app = FastAPI()
    app.add_middleware(ApiTokenScopeMiddleware)
    app.add_middleware(InteractiveOnlyMiddleware)
    for router in (
        tasks_routes.router,
        detail_routes.router,
        lib_routes.router,
        item_routes.router,
        marketing_routes.router,
        video_routes.router,
        reverse_routes.router,
    ):
        app.include_router(router)

    async def override_db():
        db = sessions()
        try:
            yield db
        finally:
            await db.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[lib_routes.get_library_paths] = lambda: lib_paths
    app.dependency_overrides[item_routes.get_service] = lambda: item_service
    app.dependency_overrides[item_routes.get_gateway_factory] = lambda: (
        gateway_factory
    )
    app.dependency_overrides[marketing_routes.get_marketing_store] = lambda: (
        mkt_store
    )
    app.dependency_overrides[reverse_routes.get_reverse_gateway_client] = (
        lambda: rev_gateway
    )

    monkeypatch.setattr(
        'app.routers.detail_studio.refresh_gateway_catalog',
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )

    bot_jwt = create_token(AI_BOT_USER_ID, AI_BOT_ROLE)
    human_jwt = create_token('human-admin', 'admin')
    monkeypatch.setitem(mcp_server._config, 'task_id', 'acme-task')
    monkeypatch.setitem(mcp_server._config, 'auth_token', bot_jwt)

    transport = httpx.ASGITransport(app=app)
    real_client = httpx.AsyncClient

    def local_client(**kwargs):
        assert kwargs.get('trust_env') is False
        return real_client(transport=transport, **kwargs)

    monkeypatch.setattr(mcp_server.httpx, 'AsyncClient', local_client)

    async with (
        real_client(
            transport=transport,
            base_url='http://test',
            cookies={'auth_token': human_jwt},
        ) as human_ui,
        real_client(
            transport=transport,
            base_url='http://test',
            cookies={'auth_token': bot_jwt},
        ) as bot_http,
    ):
        yield SimpleNamespace(
            human_ui=human_ui,
            bot_http=bot_http,
            task_root=task_root,
            other_task_root=other_task_root,
            bs_img_id=bs_img_id,
            fs_img_id=fs_img_id,
            fake_gateway=fake_gateway,
            tmp_path=tmp_path,
        )

    await rev_gateway.aclose()
    await engine.dispose()
