"""Unit tests covering the 10 audited collection port gaps and regressions.

Every test uses offline synthetic placeholders (``100000000001``, ``acme``,
``widget-006``) and fails on pre-fix code.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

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
from app.models.base import Base
from app.models.store import Store
from app.models.user import User
from app.routers import collect as collect_router_mod
from app.routers.collect import collect_router
from app.taobao_collect import (
    detail,
    douyin_capture,
    platforms,
    regexes,
    window_json,
)
from app.taobao_collect.desc_decrypt import RxDecryptError, fetch_desc

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_COLLECT_CLI_PATH = (
    _ROOT
    / 'app'
    / 'skills_v2'
    / 'qianniu-collect'
    / 'scripts'
    / 'collect_recipes.py'
)


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        'collect_recipes_cli', _COLLECT_CLI_PATH
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules['collect_recipes_cli'] = mod
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = prev
    return mod


@pytest_asyncio.fixture
async def collect_api_client():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    test_app = FastAPI()
    test_app.include_router(collect_router)

    async def _db_override():
        session = session_maker()
        try:
            yield session
        finally:
            await session.close()

    async def _user_override():
        return User(
            id='u-admin',
            username='admin',
            email='admin@example.com',
            password_hash='x',
            role='admin',
        )

    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[get_current_user] = _user_override

    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url='http://testserver'
    ) as client:
        yield client, session_maker

    await engine.dispose()


class TestGap1DroppedFields:
    def test_normalise_detail_keeps_all_reverse_noted_fields(self):
        raw = {
            'itemId': '100000000001',
            'goodsName': '基础纯棉短袖 widget-006',
            'sellTotal': '4500',
            'soldTotalCount': '4800',
            'sortOrder': '3',
            'moreQuantity': 'true',
            'upShelfDate_m': '2026-10-15',
            'priceTitle': '活动价',
            'priceTail': '起',
            'priceColor': '#FF5000',
            'showTitle': '限时优惠',
            'lineThrough': 'true',
            'sugProm': '满减券',
            'areaId': '440100',
            'postage': '0.00',
            'favCount': '999',
            'onSale': True,
            'rootCategoryName': '男装',
            'shopType': 'C',
            'thumb': '//img.alicdn.com/imgextra/i1/1/thumb_s800.jpg',
            'oneMainImages': ['//img.alicdn.com/imgextra/i1/1/one_s800.jpg'],
            'taobaoDescUrl': 'https://desc.taobao.com/tb.js',
            'tmallDescUrl': 'https://desc.tmall.com/tm.js',
            'loginPromotion': True,
            'specs': {'fit': 'loose'},
            'consumerProtection': {
                'serviceProtection': {
                    'basicService': {
                        'id': 'bs1',
                        'name': '基础保障',
                        'services': [{'serviceId': '7d', 'name': '7天无理由'}],
                    }
                },
                'items': [{'serviceId': 'freight', 'name': '运费险'}],
            },
            'resource': {
                'guaranteeItemFloat': {
                    'services': [{'serviceCode': 'S1', 'name': '极速退款'}],
                    'deliveryService': [
                        {'serviceCode': 'D1', 'name': '48小时发货'}
                    ],
                    'originService': [
                        {'serviceCode': 'O1', 'name': '正品保障'}
                    ],
                    'oldFloatService': [
                        {'serviceCode': 'OF1', 'name': '假一赔四'}
                    ],
                }
            },
            'diagnoseInfoV2': {
                'qualityGrade': 2,
                'qualityScore': 92.5,
                'diagnoseCompList': ['主图清晰'],
            },
            'specsList': [
                {
                    'pid': '1627207',
                    'name': '颜色',
                    'hasImage': 'true',
                    'values': [
                        {
                            'vid': '28320',
                            'name': '白色',
                            'image': '//img.alicdn.com/c_s800.jpg',
                            'sortOrder': '1',
                        }
                    ],
                }
            ],
            'groupProps': [{'基本信息': [{'品牌': 'acme'}, {'材质': '纯棉'}]}],
            'skuBase': {
                'props': [
                    {
                        'pid': '1627207',
                        'name': '颜色',
                        'nameDesc': '主色',
                        'sortOrder': '1',
                        'hasImage': 'true',
                        'values': [
                            {
                                'vid': '28320',
                                'name': '白色',
                                'image': '//img.alicdn.com/c_s800.jpg',
                                'sortOrder': '2',
                            }
                        ],
                    }
                ],
                'skus': [{'skuId': '501', 'propPath': '1627207:28320'}],
            },
            'skuCore': {
                'sku2Info': {
                    '0': {'moreQuantity': 'true', 'price': {'priceText': '59'}},
                    '501': {
                        'price': {
                            'priceMoney': '5900',
                            'sugProm': '立减10元',
                            'showTitle': '到手价',
                            'priceTitle': '活动价',
                            'priceTail': '元',
                            'priceColor': '#FF0000',
                        },
                        'quantity': 80,
                        'moreQuantity': 'false',
                    },
                }
            },
        }
        out = detail.normalise_detail(raw)
        assert out['goods_name'] == '基础纯棉短袖 widget-006'
        assert out['title'] == '基础纯棉短袖 widget-006'
        assert out['sell_total'] == '4500'
        assert out['sold_total_count'] == '4800'
        assert out['sold'] == 4800
        assert out['sort_order'] == '3'
        assert out['more_quantity'] == 'true'
        assert out['up_shelf_date_m'] == '2026-10-15'
        assert out['price_title'] == '活动价'
        assert out['price_tail'] == '起'
        assert out['price_color'] == '#FF5000'
        assert out['show_title'] == '限时优惠'
        assert out['line_through'] == 'true'
        assert out['sug_prom'] == '满减券'
        assert out['basic_service']['id'] == 'bs1'
        assert out['basic_service']['name'] == '基础保障'
        assert out['service_protection']['basicService']['id'] == 'bs1'
        assert out['service_protection']['items'][0]['serviceId'] == 'freight'
        assert out['guarantee_item_float']['services'][0]['serviceCode'] == 'S1'
        assert out['delivery_service'][0]['serviceCode'] == 'D1'
        assert out['origin_service'][0]['serviceCode'] == 'O1'
        assert out['old_float_service'][0]['serviceCode'] == 'OF1'
        assert out['diagnose_info_v2']['qualityScore'] == 92.5
        assert out['specs_list'][0]['values'][0]['sortOrder'] == '1'
        assert out['specs_list'][0]['values'][0]['image'] == (
            'https://img.alicdn.com/c.jpg'
        )
        assert out['sku_props'][0]['nameDesc'] == '主色'
        assert out['sku_props'][0]['values'][0]['sortOrder'] == '2'
        assert out['skus'][0]['more_quantity'] == 'false'
        assert out['skus'][0]['sug_prom'] == '立减10元'
        assert out['skus'][0]['price_title'] == '活动价'
        assert out['skus'][0]['price_tail'] == '元'
        assert out['skus'][0]['price_color'] == '#FF0000'
        assert out['group_props'] == [
            {'name': '品牌', 'values': ['acme']},
            {'name': '材质', 'values': ['纯棉']},
        ]
        assert out['images'] == ['https://img.alicdn.com/imgextra/i1/1/one.jpg']
        assert out['thumb'] == 'https://img.alicdn.com/imgextra/i1/1/thumb.jpg'
        assert out['area_id'] == '440100'
        assert out['postage'] == '0.00'
        assert out['fav_count'] == '999'
        assert out['on_sale'] is True
        assert out['root_category_name'] == '男装'
        assert out['shop_type'] == 'C'
        assert out['taobao_desc_url'] == 'https://desc.taobao.com/tb.js'
        assert out['tmall_desc_url'] == 'https://desc.tmall.com/tm.js'
        assert out['login_promotion'] is True
        assert out['specs'] == {'fit': 'loose'}


class TestGap2IcePropsVsSaleProps:
    def test_ice_props_come_from_item_attributes_not_sku_base(self):
        res = {
            'item': {'itemId': '100000000001', 'title': 'ICE属性测试'},
            'skuBase': {
                'props': [
                    {
                        'pid': '1627207',
                        'name': '颜色',
                        'values': [{'vid': '1', 'name': '黑色'}],
                    },
                    {
                        'pid': '20509',
                        'name': '尺码',
                        'values': [{'vid': '2', 'name': 'M'}],
                    },
                ],
                'skus': [],
            },
            'componentsVO': {
                'extensionInfoVO': {
                    'infos': [
                        {
                            'type': 'BASE_PROPS',
                            'title': '参数',
                            'items': [
                                {'title': '面料', 'text': ['纯棉']},
                                {'title': '版型', 'text': ['宽松']},
                            ],
                        }
                    ]
                }
            },
        }
        out = detail.normalise_ice_res(res)
        assert out['sale_props'] == [
            {'name': '颜色', 'values': ['黑色']},
            {'name': '尺码', 'values': ['M']},
        ]
        assert out['props'] == [
            {'name': '面料', 'values': ['纯棉']},
            {'name': '版型', 'values': ['宽松']},
        ]

        no_item_attrs = {
            'item': {'itemId': '100000000002', 'title': '无商品属性'},
            'skuBase': res['skuBase'],
        }
        out2 = detail.normalise_ice_res(no_item_attrs)
        assert out2['props'] == []
        assert len(out2['sale_props']) == 2


class TestGap3NoSquareTo34Copy:
    def test_3_4_images_never_derived_from_square_images(self):
        out = regexes.empty_detail('taobao', '100000000001')
        regexes.set_detail_images(out, ['https://img.alicdn.com/a.jpg'])
        assert out['images'] == ['https://img.alicdn.com/a.jpg']
        assert out['images_3_4'] == []

        ice = detail.normalise_ice_res({
            'item': {
                'itemId': '100000000001',
                'title': '无3比4',
                'images': ['//img.alicdn.com/square_s800.jpg'],
            }
        })
        assert ice['images'] == ['https://img.alicdn.com/square.jpg']
        assert ice['images_3_4'] == []

        ice_with_vert = detail.normalise_ice_res({
            'item': {
                'itemId': '100000000001',
                'title': '含verticalImage',
                'images': ['//img.alicdn.com/square_s800.jpg'],
                'verticalImage': '//img.alicdn.com/vert_s800.jpg',
            }
        })
        assert ice_with_vert['images_3_4'] == [
            'https://img.alicdn.com/vert.jpg'
        ]

        tmall_html = (
            '<script>window.__INITIAL_STATE__ = {"apiStack": '
            + json.dumps({
                'itemId': '100000000003',
                'title': '天猫方图',
                'images': ['https://img.alicdn.com/tm_sq.jpg'],
            })
            + '};</script>'
        )
        tm = platforms.parse_tmall_detail(tmall_html, '100000000003')
        assert tm['images'] == ['https://img.alicdn.com/tm_sq.jpg']
        assert tm['images_3_4'] == []


class TestGap4CanonicalPlatformsAnd1688Routing:
    async def test_1688_collects_without_taobao_store_and_ignores_substring(
        self, collect_api_client, monkeypatch
    ):
        client, session_maker = collect_api_client
        # Amazon store with 'taobao' in a fake substring name/json must NOT count
        # as Taobao, and a 1688-only store must work for 1688 links.
        async with session_maker() as db:
            db.add_all([
                Store(
                    id='store-amz',
                    name='AmzStore',
                    platforms='["taobao"]',
                    platform_countries='{"amazon": ["us"]}',
                ),
                Store(
                    id='store-1688',
                    name='货源店',
                    platforms='["1688"]',
                ),
            ])
            await db.commit()

        # Taobao URL must reject with 400 (no true taobao/tmall store).
        resp_tb = await client.post(
            '/api/collect/item',
            json={'url': 'https://item.taobao.com/item.htm?id=100000000001'},
        )
        assert resp_tb.status_code == 400

        class _Fake1688Page:
            url = 'https://detail.1688.com/offer/800000000001.html'

            async def evaluate(self, _expr):
                return {
                    'initData': {
                        'globalData': {
                            'offerBaseInfo': {
                                'offerId': '800000000001',
                                'subject': '1688源头商品',
                            },
                            'images': ['https://cbu01.alicdn.com/1688.jpg'],
                        }
                    },
                    'contextModel': None,
                }

            async def content(self):
                return ''

        class _FakeCdpDriver:
            page = _Fake1688Page()

            async def open_page(self, _url):
                return None

            async def get_cookies(self):
                return []

            async def close(self):
                return None

        async def _fake_refresh(_store):
            return None

        async def _fake_connect(*, cdp_port, timeout_ms):
            assert cdp_port == 19333
            return _FakeCdpDriver()

        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'refresh_external_session',
            _fake_refresh,
        )
        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'get_cdp_port',
            lambda sid: 19333 if sid == 'store-1688' else None,
        )
        monkeypatch.setattr(
            collect_router_mod.CdpSucaiDriver, 'connect', _fake_connect
        )

        resp_1688 = await client.post(
            '/api/collect/item',
            json={
                'url': 'https://detail.1688.com/offer/800000000001.html',
                'fetch_desc': False,
            },
        )
        assert resp_1688.status_code == 200
        assert resp_1688.json()['detail']['title'] == '1688源头商品'

    async def test_1688_with_no_stores_uses_accurate_message(
        self, collect_api_client, monkeypatch
    ):
        client, _ = collect_api_client
        monkeypatch.setattr(
            collect_router_mod.browser_manager,
            'get_cdp_port',
            lambda _sid: None,
        )
        resp = await client.post(
            '/api/collect/item',
            json={'url': 'https://detail.1688.com/offer/800000000001.html'},
        )
        assert resp.status_code == 400
        assert '1688 无需淘宝店铺' in resp.json()['detail']

    async def test_use_mtop_falls_back_to_page_detail_on_challenge(
        self, collect_api_client, monkeypatch
    ):
        client, session_factory = collect_api_client
        tb_store = Store(
            id='store-tb-fb',
            name='淘宝测试店',
            platforms='["taobao"]',
        )
        async with session_factory() as db:
            db.add(tb_store)
            await db.commit()

        class _FakeTbPage:
            url = 'https://item.taobao.com/item.htm?id=100000000042'

            async def evaluate(self, _expr):
                return {
                    'item': {'itemId': '100000000042', 'title': '回退采集成功'}
                }

            async def content(self):
                return ''

        class _FakeTbDriver:
            page = _FakeTbPage()

            async def open_page(self, _url):
                return None

            async def get_cookies(self):
                return []

            async def close(self):
                return None

        async def _fake_open(*_args, **_kwargs):
            from types import SimpleNamespace  # noqa: PLC0415

            return SimpleNamespace(driver=_FakeTbDriver()), None

        async def _boom_mtop(self, _item_id, _cookies, **_kwargs):
            raise collect_router_mod.collect_detail.DetailError(
                'mtop detail failed: human_required'
            )

        async def _ok_detail(self, _page, _item_id, **_kwargs):
            from app.taobao_collect.collect_service import (  # noqa: PLC0415
                CollectOutcome,
            )

            return CollectOutcome(
                ok=True,
                kind='ok',
                detail={
                    'item_id': '100000000042',
                    'platform': 'taobao',
                    'title': '回退采集成功',
                },
            )

        monkeypatch.setattr(
            collect_router_mod, '_open_collect_session', _fake_open
        )
        monkeypatch.setattr(
            collect_router_mod.CollectService, 'detail_via_mtop', _boom_mtop
        )
        monkeypatch.setattr(
            collect_router_mod.CollectService, 'detail', _ok_detail
        )

        resp = await client.post(
            '/api/collect/item',
            json={
                'item_id': '100000000042',
                'store_id': tb_store.id,
                'use_mtop': True,
                'fetch_desc': False,
            },
        )
        assert resp.status_code == 200
        assert resp.json()['detail']['title'] == '回退采集成功'


class TestGap5And6DomFallbackAndImageFilter:
    async def test_dom_fallback_port_and_40px_icon_filter(self):
        assert 'shadowRoot' in window_json.DOM_FALLBACK_JS
        assert 'IFRAME' in window_json.DOM_FALLBACK_JS
        assert '6000' in window_json.DOM_FALLBACK_JS
        assert 'nw > 2 ? nw : boxW' in window_json.DOM_FALLBACK_JS
        assert 'item.w < 40 && item.h < 40' in window_json.DOM_FALLBACK_JS

        class _DomPage:
            async def evaluate(self, expr):
                if 'formValues' in expr:
                    return {
                        'found': False,
                        'html': '',
                        'picMeta': [],
                        'wireless': [],
                    }
                return {
                    'found': True,
                    'source': 'dom_fallback',
                    'dropped': 1,
                    'images': [
                        {
                            'src': 'data:image/png;base64,AAAA',
                            'w': 800,
                            'h': 800,
                        },
                        {
                            'src': 'https://img.alicdn.com/icon_24.png',
                            'w': 24,
                            'h': 24,
                        },
                        {
                            'src': 'https://img.alicdn.com/thumb_64_s800.jpg',
                            'w': 64,
                            'h': 64,
                        },
                        {
                            'src': 'https://example.com/detail_full.webp',
                            'w': 0,
                            'h': 0,
                        },
                    ],
                }

        merged = await window_json.enrich(
            _DomPage(), {'item_id': '1', 'desc': {'images': []}}
        )
        assert merged['desc']['source'] == 'dom_fallback'
        assert merged['desc']['images'] == [
            'https://img.alicdn.com/thumb_64.jpg',
            'https://example.com/detail_full.webp',
        ]
        assert merged['desc']['dropped_icons'] == 3


class TestGap7And8RecipeProductionEntryAndSkill:
    async def test_recipe_route_binds_id_from_selected_store_product_list(
        self, collect_api_client, monkeypatch
    ):
        client, sessions = collect_api_client
        async with sessions() as db:
            db.add(Store(id='tb-1', name='acme', platforms='["taobao"]'))
            await db.commit()

        class SellerPage:
            url = 'about:blank'
            visited = []

            async def send(self, method, params):
                if method == 'Page.navigate':
                    self.url = params['url']
                    self.visited.append(self.url)
                    return {'frameId': 'fixture'}
                if method != 'Runtime.evaluate':
                    return {}
                expr = params['expression']
                if expr == 'location.href':
                    value = self.url
                elif 'goodsIds' in expr:
                    value = {
                        'found': True,
                        'visible': True,
                        'ids': ['1000000000011', '1000000000012'],
                        'href': self.url,
                    }
                elif expr == 'document.readyState':
                    value = 'complete'
                else:
                    value = {
                        'found': True,
                        'visible': True,
                        'ok': True,
                        'text': '示例商品',
                    }
                return {'result': {'value': value}}

        page = SellerPage()

        async def connect(store, *, route_url=None):
            assert store.id == 'tb-1'
            return SimpleNamespace(driver=page), None

        monkeypatch.setattr(
            collect_router_mod, 'resolve_session_for_store', connect
        )
        response = await client.post(
            '/api/collect/recipes/run',
            json={
                'recipe_id': 'tb_product_image_detail',
                'store_id': 'tb-1',
            },
        )
        assert response.status_code == 200, response.text
        assert page.visited == [
            'https://myseller.taobao.com/home.htm/SellManage/on_sale',
            'https://item.taobao.com/item.htm?ft=t&id=1000000000011',
        ]
        assert response.json()['recipe_id'] == 'tb_product_image_detail'
        assert response.json()['ok'] is True, response.text

    async def test_recipe_routes_and_cli(
        self, collect_api_client, monkeypatch, capsys
    ):
        client, session_maker = collect_api_client
        async with session_maker() as db:
            db.add(Store(id='tb-1', name='示例淘宝店', platforms='["taobao"]'))
            await db.commit()

        listed = (
            await client.get(
                '/api/collect/recipes?platform=taobao&verified_only=true'
            )
        ).json()
        assert listed['total'] == 13

        # Across all three bundled platforms: 13 taobao + 1 tmall + 8 pdd.
        all_listed = (
            await client.get('/api/collect/recipes?verified_only=true')
        ).json()
        assert all_listed['total'] == 22

        prev = await client.post(
            '/api/collect/recipes/run',
            json={
                'recipe_id': 'tb_shop_overview',
                'start': '2026-10-03',
                'end': '2026-11-01',
                'dry_run': True,
            },
        )
        assert prev.status_code == 200
        assert prev.json()['dry_run'] is True
        assert prev.json()['ops_count'] > 0

        bad = await client.post(
            '/api/collect/recipes/run',
            json={'recipe_id': 'tb_product_overall_metrics', 'dry_run': True},
        )
        assert bad.status_code == 400

        sample_json = json.dumps({
            'content': {'code': 0, 'data': {'self': {'uv': [1]}}}
        })

        class _FakeCdpPage:
            url = 'https://sycm.taobao.com/portal/home.htm'

            async def send(self, method, params):
                if method == 'Page.navigate':
                    self.url = params['url']
                    return {'frameId': 'm'}
                expr = str(params.get('expression') or '')
                if expr == 'location.href':
                    return {'result': {'value': self.url}}
                if 'trend/v3.json' in expr:
                    return {
                        'result': {'value': {'ok': True, 'value': sample_json}}
                    }
                return {'result': {'value': {'found': False, 'visible': False}}}

        class _FakeDriver:
            page = _FakeCdpPage()

            async def send(self, method, params):
                return await self.page.send(method, params)

        async def _fake_resolve(store, *, route_url=None):
            async def _cleanup():
                return None

            return SimpleNamespace(driver=_FakeDriver()), _cleanup

        monkeypatch.setattr(
            collect_router_mod, 'resolve_session_for_store', _fake_resolve
        )

        run_resp = await client.post(
            '/api/collect/recipes/run',
            json={
                'recipe_id': 'tb_shop_overview',
                'store_id': 'tb-1',
                'start': '2026-10-03',
                'end': '2026-11-01',
            },
        )
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body['ok'] is True
        assert body['outputs']['overviewResponse'] == sample_json
        assert body['artifact_status']['ok'] is True

        # CLI wrapper parity
        cli = _load_cli()
        monkeypatch.setattr(
            cli,
            '_request',
            lambda m, p, b=None, **kw: (
                200,
                {'ok': False, 'code': 'LOGIN_REQUIRED'},
            ),
        )
        assert cli.main(['run', 'tb_shop_overview']) == 1
        out = json.loads(capsys.readouterr().out)
        assert out['code'] == 'LOGIN_REQUIRED'

        skill_md = (
            _ROOT / 'app' / 'skills_v2' / 'qianniu-collect' / 'SKILL.md'
        ).read_text(encoding='utf-8')
        assert 'collect_recipes.py' in skill_md
        assert '.claude/skills/qianniu-collect/recipes/taobao/' in skill_md
        manifest = (_ROOT / 'app' / 'skills_v2' / 'MANIFEST.txt').read_text(
            encoding='utf-8'
        )
        assert 'qianniu-collect/scripts/collect_recipes.py' in manifest


class TestGap9And10DecryptGuardAndDouyinLiveXhr:
    async def test_fetch_desc_does_not_fabricate_vendor_key(self, monkeypatch):
        from app.taobao_collect import desc_decrypt, mtop_client  # noqa: PLC0415

        with pytest.raises(RxDecryptError, match='unverified'):
            desc_decrypt.rx_api_decrypt('opaque-unverified-cipher-123456')

        async def _fake_mtop(*_args, **_kwargs):
            return mtop_client.MtopResult(
                ok=True,
                kind=mtop_client.OK,
                data={'enc': 'opaque-unverified-cipher-123456'},
                ret=('SUCCESS::ok',),
                error=None,
            )

        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', _fake_mtop)
        res = await fetch_desc(
            None,
            '100000000001',
            cookies={'_m_h5_tk': 'tok_1', 'cookie2': 'c'},
        )
        assert 'unverified' in (res['error'] or '')

    async def test_douyin_live_page_captures_signed_pack_xhr_sku_tree(self):
        pack_payload = {
            'code': 0,
            'promotion_h5': {
                'page_meta': {
                    'common_meta': {
                        'title': '抖店实时XHR商品',
                        'promotion_id': '3500000000099',
                        'images': ['https://p3.ecombdimg.com/dy1.jpg'],
                        'sku_spec_info': [
                            {
                                'spec_id': '1',
                                'name': '颜色',
                                'spec_ids': ['101', '102'],
                                'spec_names': ['奶白', '墨黑'],
                                'spec_imgs': [
                                    'https://p3.ecombdimg.com/c1.jpg',
                                    '',
                                ],
                            }
                        ],
                    },
                    'sku_meta': {
                        'sku_mappings': {
                            '101': {
                                'sku_id': 'dy_sku_101',
                                'price': 6900,
                                'origin_price': 9900,
                                'stock_num': 50,
                            }
                        }
                    },
                }
            },
        }

        class _FakeResponse:
            url = (
                'https://haohuo.jinritemai.com/aweme/v2/shop/promotion/pack/h5/'
                '?is_h5=1&a_bogus=page_signed'
            )

            async def json(self):
                return pack_payload

        class _LiveDouyinPage:
            def __init__(self):
                self.url = 'about:blank'
                self._listeners = {}
                self.init_scripts = []

            def add_init_script(self, script):
                self.init_scripts.append(script)

            def on(self, event, fn):
                self._listeners.setdefault(event, []).append(fn)

            def remove_listener(self, event, fn):
                if event in self._listeners and fn in self._listeners[event]:
                    self._listeners[event].remove(fn)

            async def goto(self, target_url, wait_until=None):
                self.url = target_url
                for fn in list(self._listeners.get('response', ())):
                    fn(_FakeResponse())

            async def evaluate(self, _expr):
                return {'href': self.url, 'packPayloads': None}

            async def content(self):
                return '<html><title>抖音商品</title></html>'

        page = _LiveDouyinPage()
        out = await platforms.collect_douyin_detail(
            page,
            '3500000000099',
            source_url=(
                'https://haohuo.jinritemai.com/ecommerce/trade/detail/'
                'index.html?id=3500000000099'
            ),
        )
        assert (
            page.init_scripts
            and douyin_capture.DOUYIN_PACK_INIT_JS == page.init_scripts[0]
        )
        assert out['source'] == 'douyin_pack_h5'
        assert out['title'] == '抖店实时XHR商品'
        assert out['sku_props'][0]['values'][0]['image'] == (
            'https://p3.ecombdimg.com/c1.jpg'
        )
        assert out['skus'][0]['skuId'] == 'dy_sku_101'
        assert out['skus'][0]['price'] == '69'
        assert out['skus'][0]['quantity'] == 50
        assert out['images_3_4'] == []

    def test_douyin_pack_zero_stock_sku_keeps_zero(self):
        out = regexes.empty_detail('douyin', '3500000000099')
        pack = {
            'code': 0,
            'promotion_h5': {
                'page_meta': {
                    'common_meta': {
                        'title': '抖店零库存商品',
                        'promotion_id': '3500000000099',
                        'images': ['https://p3.ecombdimg.com/dy1.jpg'],
                    },
                    'sku_meta': {
                        'sku_mappings': {
                            '101': {
                                'sku_id': 'dy_sku_101',
                                'price': 6900,
                                'stock_num': 0,
                            }
                        }
                    },
                }
            },
        }
        ok, err = regexes.parse_douyin_pack(
            pack,
            out,
            clean_imgs=lambda v: (
                list(v) if isinstance(v, (list, tuple)) else []
            ),
        )
        assert ok and err is None
        assert out['skus'][0]['quantity'] == 0
