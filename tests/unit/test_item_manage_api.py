"""Independent router: official Excel flow and interactive-only write gate."""

import base64
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import openpyxl
import pytest

from app.auth import get_current_user
from app.item_manage.service import ItemManageService
from app.item_manage.storage import PlanStore
from app.routers import item_manage as routes
from tests.unit.test_item_manage_excel_health import workbook_bytes
from tests.unit.test_item_manage_service import FakeGateway

pytestmark = pytest.mark.unit
ROOT = '/api/stores/acme/item-manage'


@pytest.fixture
def client(tmp_path):
    service = ItemManageService(PlanStore(tmp_path / 'plans.sqlite3'))
    gateway = FakeGateway()

    @asynccontextmanager
    async def factory(_store):
        yield gateway

    async def user(request: Request):
        request.state.auth_via = request.headers.get('x-test-auth', 'session')
        return SimpleNamespace(
            id=request.headers.get('x-test-user', 'operator'), role='admin'
        )

    async def store():
        return SimpleNamespace(id='acme', name='acme')

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[routes.dep_store] = store
    app.dependency_overrides[routes.get_service] = lambda: service
    app.dependency_overrides[routes.get_gateway_factory] = lambda: factory
    with TestClient(app) as http:
        yield http, gateway


def test_only_interactive_confirmation_can_execute(client):
    http, gateway = client
    response = http.post(
        ROOT + '/actions/preview',
        json={
            'operation': 'down',
            'item_ids': ['100000000001'],
        },
    )
    assert response.status_code == 200
    plan = response.json()
    for mode in ['api_token', 'service']:
        denied = http.post(
            ROOT + f'/plans/{plan["id"]}/execute',
            json={
                'confirmed': True,
                'confirmation': plan['confirmation'],
            },
            headers={'x-test-auth': mode},
        )
        assert denied.status_code == 403
    assert gateway.writes == []
    done = http.post(
        ROOT + f'/plans/{plan["id"]}/execute',
        json={
            'confirmed': True,
            'confirmation': plan['confirmation'],
        },
    )
    assert done.json()['rows'][0]['status'] == 'verified'
    assert (
        http.get(
            ROOT + f'/plans/{plan["id"]}', headers={'x-test-user': 'other'}
        ).status_code
        == 404
    )


def test_excel_round_trip_requires_confirmation_then_parses_and_reads_back(
    client,
):
    http, gateway = client
    uploaded = http.post(
        ROOT + '/excel/inspect',
        json={
            'filename': 'official.xlsx',
            'content_base64': base64.b64encode(workbook_bytes()).decode(),
        },
    )
    assert uploaded.status_code == 200
    workbook = uploaded.json()
    assert len(workbook['rows']) == 2
    preview = http.post(
        ROOT + '/excel/preview',
        json={
            'workbook_id': workbook['workbook_id'],
            'columns': {'price': '价格', 'stock': '库存', 'title': '商品标题'},
            'edits': [{'item_id': '100000000001', 'fields': {'价格': '12.50'}}],
        },
    )
    assert preview.status_code == 200
    plan = preview.json()
    assert 'content_base64' not in plan
    assert gateway.writes == []
    file = http.post(ROOT + f'/plans/{plan["id"]}/file').json()
    wb = openpyxl.load_workbook(
        BytesIO(base64.b64decode(file['content_base64']))
    )
    assert wb.active['C2'].value == '12.50'
    assert wb.active['C3'].value == 20
    rejected = http.post(ROOT + f'/plans/{plan["id"]}/import', json={})
    assert rejected.status_code == 409
    confirmed = http.post(
        ROOT + f'/plans/{plan["id"]}/import',
        json={
            'confirmed': True,
            'confirmation': plan['confirmation'],
        },
    )
    assert confirmed.json()['state'] == 'awaiting_import'
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['商品ID', '导入结果', '失败原因'])
    ws.append(['100000000001', '成功', ''])
    out = BytesIO()
    wb.save(out)
    gateway.items['100000000001'].price = '12.50'
    result = http.post(
        ROOT + f'/plans/{plan["id"]}/import-results',
        json={
            'filename': 'result.xlsx',
            'content_base64': base64.b64encode(out.getvalue()).decode(),
        },
    )
    assert result.status_code == 200
    assert result.json()['rows'][0]['status'] == 'verified'
    assert gateway.writes == []


def test_excel_result_success_without_matching_live_values_is_unverified(
    client,
):
    http, _gateway = client
    workbook = http.post(
        ROOT + '/excel/inspect',
        json={
            'filename': 'official.xlsx',
            'content_base64': base64.b64encode(workbook_bytes()).decode(),
        },
    ).json()
    plan = http.post(
        ROOT + '/excel/preview',
        json={
            'workbook_id': workbook['workbook_id'],
            'columns': {'stock': '库存'},
            'edits': [{'item_id': '100000000001', 'fields': {'库存': 0}}],
        },
    ).json()
    http.post(
        ROOT + f'/plans/{plan["id"]}/import',
        json={
            'confirmed': True,
            'confirmation': plan['confirmation'],
        },
    )
    wb = openpyxl.Workbook()
    wb.active.append(['商品ID', '导入结果'])
    wb.active.append(['100000000001', '成功'])
    out = BytesIO()
    wb.save(out)
    result = http.post(
        ROOT + f'/plans/{plan["id"]}/import-results',
        json={
            'filename': 'result.xlsx',
            'content_base64': base64.b64encode(out.getvalue()).decode(),
        },
    ).json()
    assert result['state'] == 'needs_review'
    assert result['rows'][0]['status'] == 'unverified'
