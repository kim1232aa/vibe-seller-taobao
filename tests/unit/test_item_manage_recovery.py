"""Interrupted writes recover by reads only; never assume a toast was success."""

import pytest

from app.item_manage.errors import ItemManageError
from app.item_manage.schemas import ActionPreview, ConfirmRequest
from app.item_manage.service import ItemManageService
from app.item_manage.storage import PlanStore
from tests.unit.test_item_manage_service import FakeGateway

pytestmark = pytest.mark.unit


async def test_partial_submission_error_still_records_observed_target_rows(
    tmp_path,
):
    gateway = FakeGateway()
    service = ItemManageService(PlanStore(tmp_path / 'plans.sqlite3'))
    plan = await service.preview_action(
        'acme',
        'operator',
        ActionPreview(
            operation='down',
            item_ids=[
                '100000000001',
                '100000000002',
            ],
        ),
        gateway,
    )
    original = gateway.apply

    async def partial(operation, items):
        await original(operation, items[:1])
        raise ItemManageError('network_error', '提交响应不明')

    gateway.apply = partial
    result = await service.execute_action(
        'acme',
        'operator',
        plan['id'],
        ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        gateway,
    )
    assert result['rows'][0]['status'] == 'verified'
    assert result['rows'][1]['status'] == 'unverified'
    assert result['state'] == 'needs_review'
    reads = await service.readback_action(
        'acme', 'operator', plan['id'], gateway
    )
    assert reads['rows'][0]['status'] == 'verified'
    assert reads['rows'][1]['status'] == 'unverified'
    assert len(gateway.writes) == 1


async def test_interrupted_executing_plan_can_be_read_back_without_resubmitting(
    tmp_path,
):
    gateway = FakeGateway()
    service = ItemManageService(PlanStore(tmp_path / 'plans.sqlite3'))
    plan = await service.preview_action(
        'acme',
        'operator',
        ActionPreview(operation='down', item_ids=['100000000001']),
        gateway,
    )
    assert service.store.claim(plan)
    gateway.items['100000000001'].scope = 'inventory'
    result = await service.readback_action(
        'acme', 'operator', plan['id'], gateway
    )
    assert result['state'] == 'completed'
    assert result['rows'][0]['status'] == 'verified'
    assert gateway.writes == []
