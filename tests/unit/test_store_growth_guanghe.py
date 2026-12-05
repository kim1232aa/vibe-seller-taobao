"""Offline tests for Guanghe drafts, 1440x1440 PIL cards, human gate & readback."""

from __future__ import annotations

from io import BytesIO
import zipfile

from PIL import Image
from playwright.async_api import async_playwright
import pytest

from app.store_growth.errors import StoreGrowthError
from app.store_growth.guanghe_content import (
    CardPoint,
    GuangheApproveRequest,
    GuangheDraftInput,
    GuangheReadbackSnapshot,
    StoreGuangheBrowserGateway,
    approve_guanghe_draft,
    export_guanghe_bundle,
    lint_guanghe_content,
    readback_guanghe_draft,
    save_guanghe_draft,
    submit_guanghe_draft,
)
from app.store_growth.guanghe_media import DISCLAIMER_TEXT
from app.store_growth.storage import GrowthStore

pytestmark = pytest.mark.unit


class FakeGuangheGateway:
    supports_submit = True

    def __init__(self, *, found: bool = True, abnormal: bool = False):
        self.found = found
        self.abnormal = abnormal
        self.submitted: list[str] = []

    async def submit_post(self, draft):
        self.submitted.append(draft['id'])
        return GuangheReadbackSnapshot(
            url='https://guanghe.taobao.com/publish/done',
            found=True,
            status_text='公域审核中',
        )

    async def readback_post(self, title: str) -> GuangheReadbackSnapshot:
        return GuangheReadbackSnapshot(
            url='https://guanghe.taobao.com/manage/list',
            found=self.found,
            status_text='公域审核中',
            account_abnormal=self.abnormal,
            excerpt=title if self.found else '',
        )


def test_lint_blocks_marketing_jargon_contacts_and_account_abnormal():
    bad = GuangheDraftInput(
        topic_type='science',
        title='反应釜温度传感器选购指南',
        body=(
            '我们工厂直销现货速发，尺寸拿不准的发给客服核对，'
            '微信号 abc123，详情见 https://example.com，双写词接搜索流量。'
        ),
        item_ids=[],
        creator_declaration='',
        rejection_reason='account_abnormal',
        reedit_count=2,
        render_card=False,
    )
    lint = lint_guanghe_content(bad)
    assert lint['passed'] is False
    assert lint['blocked_by_account'] is True
    joined = ' '.join(lint['errors'])
    assert 'contact_leak' in joined
    assert 'supply_promise' in joined
    assert 'cs_redirect' in joined
    assert 'ops_jargon' in joined
    assert any('重提 2 次' in w for w in lint['warnings'])


async def test_pil_card_rendering_bundle_zip_and_approval_flow(tmp_path):
    store = GrowthStore(tmp_path / 'growth.sqlite3')
    clean = GuangheDraftInput(
        topic_type='science',
        title='四氟与304不锈钢耐腐蚀性怎么选',
        body=(
            '在常规实验室工况下，不同介质对材质耐受度差异较大。'
            '1）强酸强碱与有机溶剂工况建议优先采用聚四氟乙烯材质；'
            '2）中性溶液及需要较高机械承压的连接位可采用 304 不锈钢卡箍；'
            '3）选型前建议先用游标卡尺核对法兰外径与中心距，再与现有主机口径比对确认。'
        ),
        item_ids=['100000000001'],
        topics=['实验器材选型'],
        card_points=[
            CardPoint(label='聚四氟乙烯', detail='耐强酸强碱，适合腐蚀介质', tone='good'),
            CardPoint(label='304不锈钢', detail='机械强度高，谨慎用于强酸', tone='caution'),
            CardPoint(label='碳钢普通件', detail='禁用高湿酸雾腐蚀环境', tone='avoid'),
        ],
        render_card=True,
    )
    saved = await save_guanghe_draft(
        'acme', 'operator', clean, store, growth_root=tmp_path
    )
    assert saved['lint']['passed'] is True
    assert saved['has_card'] is True
    assert saved['card']['width'] == 1440
    assert saved['card']['height'] == 1440
    assert saved['card']['disclaimer'] == DISCLAIMER_TEXT

    card_file = tmp_path / 'cards' / f'{saved["id"]}.jpg'
    assert card_file.is_file()
    with Image.open(card_file) as img:
        assert img.size == (1440, 1440)
        assert img.mode == 'RGB'

    bundle = await export_guanghe_bundle(
        'acme', 'operator', saved['id'], store, growth_root=tmp_path
    )
    with zipfile.ZipFile(BytesIO(bundle)) as zf:
        names = set(zf.namelist())
        assert names == {'draft.md', 'checklist.json', 'knowledge_card.jpg'}
        assert '四氟与304不锈钢耐腐蚀性怎么选' in zf.read('draft.md').decode('utf-8')

    with pytest.raises(StoreGrowthError, match='checklist_incomplete'):
        await approve_guanghe_draft(
            'acme',
            'operator',
            saved['id'],
            GuangheApproveRequest(
                confirmed=True,
                confirmation=saved['confirmation'],
                checked_title=True,
                checked_body=False,
                checked_items_and_declaration=True,
            ),
            store,
        )

    approved = await approve_guanghe_draft(
        'acme',
        'operator',
        saved['id'],
        GuangheApproveRequest(
            confirmed=True,
            confirmation=saved['confirmation'],
            checked_title=True,
            checked_body=True,
            checked_items_and_declaration=True,
        ),
        store,
    )
    assert approved['state'] == 'approved'

    # Unverified live adapter stops honestly.
    with pytest.raises(StoreGrowthError, match='adapter_unverified'):
        await submit_guanghe_draft(
            'acme',
            'operator',
            saved['id'],
            StoreGuangheBrowserGateway(object()),
            store,
        )

    # Verified injected gateway completes submit -> readback -> published.
    saved2 = await save_guanghe_draft(
        'acme', 'operator', clean, store, growth_root=tmp_path
    )
    await approve_guanghe_draft(
        'acme',
        'operator',
        saved2['id'],
        GuangheApproveRequest(
            confirmed=True,
            confirmation=saved2['confirmation'],
            checked_title=True,
            checked_body=True,
            checked_items_and_declaration=True,
        ),
        store,
    )
    gw = FakeGuangheGateway(found=True)
    published = await submit_guanghe_draft('acme', 'operator', saved2['id'], gw, store)
    assert published['state'] == 'published'
    assert gw.submitted == [saved2['id']]


async def test_store_guanghe_browser_gateway_readback_and_challenge_stop(
    tmp_path, monkeypatch
):
    html = """<!doctype html><html><head><meta charset="utf-8"><title>光合平台</title></head><body>
    <div>内容管理列表</div>
    <div>四氟与304不锈钢耐腐蚀性怎么选</div>
    <div>公域审核中</div>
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
        await page.goto('https://guanghe.taobao.com/manage')

        class DummyOpened:
            driver = type('Drv', (), {'page': page})()

        async def fake_resolve(_store, **_kwargs):
            return DummyOpened(), None

        import app.main_3_4.session_provider as sp  # noqa: PLC0415

        monkeypatch.setattr(sp, 'resolve_session_for_store', fake_resolve)

        store = GrowthStore(tmp_path / 'growth.sqlite3')
        draft = await save_guanghe_draft(
            'acme',
            'operator',
            GuangheDraftInput(
                title='四氟与304不锈钢耐腐蚀性怎么选',
                body='纯知识对照' * 25,
                item_ids=['100000000001'],
                render_card=False,
            ),
            store,
            growth_root=tmp_path,
        )
        await approve_guanghe_draft(
            'acme',
            'operator',
            draft['id'],
            GuangheApproveRequest(
                confirmed=True,
                confirmation=draft['confirmation'],
                checked_title=True,
                checked_body=True,
                checked_items_and_declaration=True,
            ),
            store,
        )
        rb = await readback_guanghe_draft(
            'acme', 'operator', draft['id'], StoreGuangheBrowserGateway(object()), store
        )
        assert rb['state'] == 'published'
        assert rb['readback']['found'] is True
        assert '公域审核中' in rb['readback']['status_text']

        # Captcha/challenge stops cleanly with human_required.
        await page.evaluate("""() => {
          const el = document.createElement('div');
          el.id = 'nc_1_wrapper';
          el.textContent = '滑块验证';
          document.body.append(el);
        }""")
        with pytest.raises(StoreGrowthError, match='human_required'):
            await StoreGuangheBrowserGateway(object()).readback_post('any')

        await ctx.close()
        await browser.close()
