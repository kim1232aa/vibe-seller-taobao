"""Offline tests for own-store comments, sentiment search/import & growth API."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright
import pytest

from app.auth import get_current_user
from app.item_manage.service import ItemManageService
from app.item_manage.storage import PlanStore
from app.routers import item_manage as item_manage_router
from app.store_growth import router as growth_router_mod
from app.store_growth.errors import StoreGrowthError
from app.store_growth.guanghe_comments import (
    CommentIngestItem,
    CommentIngestRequest,
    SingleCommentAuthorizeRequest,
    StoreGuangheCommentGateway,
    authorize_single_reply,
    ingest_store_comments,
    scan_store_comments_from_browser,
    submit_single_reply,
    validate_comment_reply_text,
)
from app.store_growth.sentiment import (
    FeedbackImportRequest,
    SentimentSearchRequest,
    import_feedback,
    search_feedback,
)
from app.store_growth.storage import GrowthStore

pytestmark = pytest.mark.unit


class FakeCommentGateway:
    supports_submit = True

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def scan_store_comments(self):
        return {
            'href': 'https://guanghe.taobao.com/comments',
            'title': '本店科普帖',
            'rows': [
                {'comment_id': 'c-scan-1', 'text': '请问DN50能配吗？', 'has_delete_action': False},
                {'comment_id': 'c-scan-2', 'text': '课代表总结如下', 'has_delete_action': True},
            ],
        }

    async def submit_single_reply(self, *, comment_id: str, post_id: str, reply_text: str):
        del post_id
        self.sent.append((comment_id, reply_text))
        return {'ok': True}

    async def readback_comment(self, *, comment_id: str, reply_text: str):
        return {
            'url': 'https://guanghe.taobao.com/comments',
            'comment_id': comment_id,
            'found': any(cid == comment_id and txt == reply_text for cid, txt in self.sent),
            'excerpt': reply_text,
        }


async def test_comment_triage_redlines_client_only_boundary_and_single_reply(tmp_path):
    store = GrowthStore(tmp_path / 'growth.sqlite3')

    # Cross-store comment is strictly rejected.
    with pytest.raises(StoreGrowthError, match='cross_store_comment_forbidden'):
        await ingest_store_comments(
            'acme',
            'operator',
            CommentIngestRequest(
                comments=[
                    CommentIngestItem(
                        comment_id='c-other',
                        post_store_id='other-store',
                        content='多少钱？',
                    )
                ]
            ),
            store,
        )

    res = await ingest_store_comments(
        'acme',
        'operator',
        CommentIngestRequest(
            comments=[
                CommentIngestItem(
                    comment_id='c-self',
                    post_store_id='acme',
                    content='课代表总结：接口看外径',
                    has_delete_action=True,
                ),
                CommentIngestItem(
                    comment_id='c-chat',
                    post_store_id='acme',
                    content='666',
                ),
                CommentIngestItem(
                    comment_id='c-neg',
                    post_store_id='acme',
                    content='收到漏气了怎么退货差评',
                ),
                CommentIngestItem(
                    comment_id='c-ask',
                    post_store_id='acme',
                    surface='ask_everybody',
                    content='这个耐温多少度？',
                ),
                CommentIngestItem(
                    comment_id='c-q',
                    post_store_id='acme',
                    content='请问这批反应釜能开增值税专票吗？',
                ),
            ]
        ),
        store,
    )
    by_id = {it['comment_id']: it for it in res['items']}
    assert by_id['c-self']['triage'] == 'author_self'
    assert by_id['c-self']['reply_allowed'] is False
    assert by_id['c-chat']['triage'] == 'skip_chitchat'
    assert by_id['c-chat']['reply_allowed'] is False
    assert by_id['c-neg']['triage'] == 'after_sales_negative'
    assert by_id['c-neg']['manual_only'] is True
    assert by_id['c-ask']['triage'] == 'manual_only'
    assert by_id['c-ask']['manual_only'] is True
    assert by_id['c-q']['triage'] == 'inquiry'
    assert by_id['c-q']['template_key'] == 'b2b_order'
    assert by_id['c-q']['reply_allowed'] is True

    # Redline check forbids phone/WeChat/URLs.
    assert validate_comment_reply_text('加微信 abc123 联系 13800001111')
    with pytest.raises(StoreGrowthError, match='redline_blocked'):
        await authorize_single_reply(
            'acme',
            'operator',
            SingleCommentAuthorizeRequest(
                comment_id='c-q',
                reply_text='请加微信联系 https://example.com',
                confirmed=True,
                confirmation='确认单条回复 c-q',
            ),
            store,
        )

    # Single-comment authorize -> verified submit -> readback -> blocks replay.
    clean_reply = by_id['c-q']['draft_reply']
    auth = await authorize_single_reply(
        'acme',
        'operator',
        SingleCommentAuthorizeRequest(
            comment_id='c-q',
            reply_text=clean_reply,
            confirmed=True,
            confirmation='确认单条回复 c-q',
        ),
        store,
    )
    assert auth['state'] == 'authorized'
    gw = FakeCommentGateway()
    sent = await submit_single_reply('acme', 'operator', 'c-q', gw, store)
    assert sent['state'] == 'replied'
    assert gw.sent == [('c-q', clean_reply)]

    with pytest.raises(StoreGrowthError, match='already_replied'):
        await authorize_single_reply(
            'acme',
            'operator',
            SingleCommentAuthorizeRequest(
                comment_id='c-q',
                reply_text=clean_reply,
                confirmed=True,
                confirmation='确认单条回复 c-q',
            ),
            store,
        )


async def test_store_guanghe_comment_browser_scan_fixture(tmp_path, monkeypatch):
    html = """<!doctype html><html><head><meta charset="utf-8"><title>光合评论区</title></head><body>
    <div data-comment-id="c-dom-1">DN50 法兰能适配吗？</div>
    <div data-comment-id="c-dom-2">作者补记 <button>删除</button></div>
    </body></html>"""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        ctx = await browser.new_context()
        await ctx.route(
            '**/*',
            lambda route: route.fulfill(
                status=200, content_type='text/html', body=html
            ),
        )
        page = await ctx.new_page()
        await page.goto('https://guanghe.taobao.com/comments')

        class DummyOpened:
            driver = type('Drv', (), {'page': page})()

        async def fake_resolve(_store, **_kwargs):
            return DummyOpened(), None

        import app.main_3_4.session_provider as sp  # noqa: PLC0415

        monkeypatch.setattr(sp, 'resolve_session_for_store', fake_resolve)
        store = GrowthStore(tmp_path / 'growth.sqlite3')
        scanned = await scan_store_comments_from_browser(
            'acme', 'operator', StoreGuangheCommentGateway(object()), store
        )
        by_id = {it['comment_id']: it for it in scanned['items']}
        assert by_id['c-dom-1']['triage'] == 'inquiry'
        assert by_id['c-dom-2']['triage'] == 'author_self'
        await ctx.close()
        await browser.close()


async def test_sentiment_gb18030_import_and_restricted_source_disclosure(tmp_path):
    import base64  # noqa: PLC0415

    store = GrowthStore(tmp_path / 'growth.sqlite3')
    gb_csv = (
        '商品ID,评价内容,日期\n'
        '100000000001,口径说明不够清晰容易买错尺寸,2026-12-01\n'
        '100000000001,做工稳定推荐实验室长期复购,2026-12-02\n'
    ).encode('gb18030')

    imported = await import_feedback(
        'acme',
        'operator',
        FeedbackImportRequest(
            source_type='qianniu_reviews',
            csv_base64=base64.b64encode(gb_csv).decode(),
        ),
        store,
    )
    assert imported['imported_count'] == 2

    res = await search_feedback(
        'acme',
        'operator',
        SentimentSearchRequest(
            keyword='口径',
            scope='domestic',
            requested_sources=['xiaohongshu', 'tianyancha'],
        ),
        store,
    )
    assert res['local_count'] == 1
    assert res['search_provider_configured'] is False
    assert {r['id'] for r in res['restricted_sources']} == {'xiaohongshu', 'tianyancha'}
    assert res['notices']
    assert res['growth_suggestions']


def test_growth_api_router_enforces_human_gate_and_serves_all_domains(tmp_path):
    growth_store = GrowthStore(tmp_path / 'growth.sqlite3')
    item_service = ItemManageService(PlanStore(tmp_path / 'plans.sqlite3'))

    async def fake_judge(prompt: str) -> str:
        return json.dumps({
            'newTitle': 'B',
            'newTitle_confidence': 0.85,
            'execute': '执行',
            'execute_confidence': 0.88,
            'reason': '字节利用率明显提升',
        })

    async def user(request: Request):
        request.state.auth_via = request.headers.get('x-test-auth', 'session')
        return SimpleNamespace(
            id=request.headers.get('x-test-user', 'operator'),
            role=request.headers.get('x-test-role', 'admin'),
        )

    async def store_dep():
        return SimpleNamespace(id='acme', name='acme')

    @asynccontextmanager
    async def empty_gw(_store):
        yield None

    app = FastAPI()
    app.include_router(item_manage_router.router)
    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[item_manage_router.dep_store] = store_dep
    app.dependency_overrides[item_manage_router.get_service] = lambda: item_service
    app.dependency_overrides[item_manage_router.get_gateway_factory] = lambda: empty_gw
    app.dependency_overrides[growth_router_mod.get_growth_store] = lambda: growth_store
    app.dependency_overrides[growth_router_mod.get_title_judge_caller] = lambda: fake_judge

    root = '/api/stores/acme/item-manage/growth'
    with TestClient(app) as http:
        caps = http.get(f'{root}/capabilities')
        assert caps.status_code == 200
        assert caps.json()['title_cdp_adapter_verified'] is False
        assert caps.json()['guanghe_publish_adapter_verified'] is False
        assert caps.json()['comment_reply_adapter_verified'] is False

        # Jev title plan -> api_token/ai_bot refused on confirm -> human allowed.
        plan = http.post(
            f'{root}/titles/judge',
            json={
                'items': [
                    {
                        'item_id': '100000000001',
                        'current_title': '冷凝器卡箍',
                        'core_keyword': '冷凝器卡箍',
                        'candidate_titles': [
                            '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件'
                        ],
                    }
                ]
            },
        ).json()
        assert plan['approved_count'] == 1
        assert (
            http.post(
                f'{root}/titles/plans/{plan["id"]}/confirm',
                json={'confirmed': True, 'confirmation': plan['confirmation']},
                headers={'x-test-auth': 'api_token'},
            ).status_code
            == 403
        )
        assert (
            http.post(
                f'{root}/titles/plans/{plan["id"]}/confirm',
                json={'confirmed': True, 'confirmation': plan['confirmation']},
                headers={'x-test-role': 'ai_bot'},
            ).status_code
            == 403
        )
        ok_confirm = http.post(
            f'{root}/titles/plans/{plan["id"]}/confirm',
            json={'confirmed': True, 'confirmation': plan['confirmation']},
        )
        assert ok_confirm.status_code == 200
        assert ok_confirm.json()['state'] == 'confirmed'

        # Comment single authorize requires human session.
        http.post(
            f'{root}/comments/ingest',
            json={
                'comments': [
                    {
                        'comment_id': 'c-1',
                        'post_store_id': 'acme',
                        'content': '这款口径多大？',
                    }
                ]
            },
        )
        assert (
            http.post(
                f'{root}/comments/c-1/authorize-reply',
                json={
                    'comment_id': 'c-1',
                    'reply_text': '详情页参数表有标注。',
                    'confirmed': True,
                    'confirmation': '确认单条回复 c-1',
                },
                headers={'x-test-auth': 'service'},
            ).status_code
            == 403
        )
        auth_res = http.post(
            f'{root}/comments/c-1/authorize-reply',
            json={
                'comment_id': 'c-1',
                'reply_text': '详情页参数表有标注。',
                'confirmed': True,
                'confirmation': '确认单条回复 c-1',
            },
        )
        assert auth_res.status_code == 200
        assert auth_res.json()['state'] == 'authorized'
