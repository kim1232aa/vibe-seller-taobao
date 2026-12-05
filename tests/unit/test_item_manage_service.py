"""Offline confirmation, frozen preview and per-item readback contracts."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from app.item_manage.schemas import ActionPreview, ConfirmRequest, ItemSnapshot
from app.item_manage.service import ItemManageError, ItemManageService
from app.item_manage.storage import PlanStore

pytestmark = pytest.mark.unit


class FakeGateway:
    def __init__(self):
        self.items = {
            '100000000001': ItemSnapshot(
                item_id='100000000001',
                title='widget-006',
                scope='on_sale',
                price='10.00',
                stock=5,
            ),
            '100000000002': ItemSnapshot(
                item_id='100000000002',
                title='widget-007',
                scope='on_sale',
                price='20.00',
                stock=8,
            ),
        }
        self.writes = []
        self.reads = []
        self.block_on = ''
        self.no_change = False

    async def read_item(self, item_id, scope):
        self.reads.append((item_id, scope))
        item = self.items.get(item_id)
        return (
            item.model_copy(deep=True) if item and item.scope == scope else None
        )

    async def apply(self, operation, items):
        if self.block_on:
            raise ItemManageError(self.block_on, '请人工处理')
        self.writes.append((operation, [i.item_id for i in items]))
        if not self.no_change:
            scope = {
                'down': 'inventory',
                'up': 'on_sale',
                'delete': 'recycle',
                'restore': 'inventory',
            }[operation]
            for item in items:
                self.items[item.item_id] = item.model_copy(
                    update={'scope': scope}
                )


@pytest.fixture
def service(tmp_path):
    return ItemManageService(PlanStore(tmp_path / 'plans.sqlite3'))


async def preview(service, gateway, ids=None):
    return await service.preview_action(
        'acme',
        'operator',
        ActionPreview(
            operation='down',
            item_ids=ids or ['100000000001'],
        ),
        gateway,
    )


async def test_preview_is_read_only_and_requires_exact_confirmation(service):
    gateway = FakeGateway()
    plan = await preview(service, gateway)
    assert gateway.writes == []
    assert plan['rows'][0]['before']['title'] == 'widget-006'
    assert plan['rows'][0]['target_scope'] == 'inventory'
    for body in (
        ConfirmRequest(),
        ConfirmRequest(confirmed=True, confirmation='确认删除 1 件'),
    ):
        with pytest.raises(ItemManageError, match='confirmation_required'):
            await service.execute_action(
                'acme', 'operator', plan['id'], body, gateway
            )
    assert gateway.writes == []


async def test_executes_frozen_ids_and_reads_every_target_and_is_idempotent(
    service,
):
    gateway = FakeGateway()
    plan = await preview(service, gateway, ['100000000001', '100000000002'])
    body = ConfirmRequest(confirmed=True, confirmation=plan['confirmation'])
    done = await service.execute_action(
        'acme', 'operator', plan['id'], body, gateway
    )
    assert [r['status'] for r in done['rows']] == ['verified', 'verified']
    assert gateway.writes == [('down', ['100000000001', '100000000002'])]
    assert ('100000000001', 'inventory') in gateway.reads
    assert ('100000000002', 'inventory') in gateway.reads
    again = await service.execute_action(
        'acme', 'operator', plan['id'], body, gateway
    )
    assert again == done
    assert len(gateway.writes) == 1
    restored_service = ItemManageService(service.store)
    assert (
        await restored_service.get_plan('acme', 'operator', plan['id'])
    ) == done


async def test_drift_blocks_entire_batch_before_any_write(service):
    gateway = FakeGateway()
    plan = await preview(service, gateway, ['100000000001', '100000000002'])
    gateway.items['100000000002'].title = 'changed title'
    result = await service.execute_action(
        'acme',
        'operator',
        plan['id'],
        ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        gateway,
    )
    assert result['state'] == 'blocked'
    assert gateway.writes == []
    assert result['rows'][1]['status'] == 'stale'


async def test_a_submit_without_target_readback_is_unknown_not_success(service):
    gateway = FakeGateway()
    gateway.no_change = True
    plan = await preview(service, gateway)
    result = await service.execute_action(
        'acme',
        'operator',
        plan['id'],
        ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        gateway,
    )
    assert result['rows'][0]['status'] == 'unverified'
    assert result['state'] == 'needs_review'
    assert len(gateway.writes) == 1


async def test_human_challenge_pauses_without_replaying_the_write(service):
    gateway = FakeGateway()
    gateway.block_on = 'human_required'
    plan = await preview(service, gateway)
    result = await service.execute_action(
        'acme',
        'operator',
        plan['id'],
        ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        gateway,
    )
    assert result['state'] == 'needs_review'
    assert result['rows'][0]['status'] == 'human_required'
    await service.execute_action(
        'acme',
        'operator',
        plan['id'],
        ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
        gateway,
    )
    assert gateway.writes == []


async def test_other_user_or_store_cannot_consume_plan(service):
    plan = await preview(service, FakeGateway())
    for store, user in [('other', 'operator'), ('acme', 'other')]:
        with pytest.raises(ItemManageError, match='plan_not_found'):
            await service.get_plan(store, user, plan['id'])


async def test_expired_plan_cannot_write(service):
    gateway = FakeGateway()
    plan = await preview(service, gateway)
    plan['expires_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    service.store.save(plan)
    with pytest.raises(ItemManageError, match='preview_expired'):
        await service.execute_action(
            'acme',
            'operator',
            plan['id'],
            ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
            gateway,
        )
    assert gateway.writes == []


async def test_duplicate_ids_are_rejected_and_missing_items_never_become_plan(
    service,
):
    with pytest.raises(ValueError):
        ActionPreview(operation='down', item_ids=['100000000001'] * 2)
    gateway = FakeGateway()
    with pytest.raises(ItemManageError, match='item_not_found'):
        await preview(service, gateway, ['100000000003'])
    assert gateway.writes == []


async def test_delete_and_restore_require_actual_recycle_and_inventory_readback(
    service,
):
    gateway = FakeGateway()
    for operation, target in [('delete', 'recycle'), ('restore', 'inventory')]:
        plan = await service.preview_action(
            'acme',
            'operator',
            ActionPreview(
                operation=operation,
                item_ids=['100000000001'],
                source_scope=gateway.items['100000000001'].scope,
            ),
            gateway,
        )
        result = await service.execute_action(
            'acme',
            'operator',
            plan['id'],
            ConfirmRequest(confirmed=True, confirmation=plan['confirmation']),
            gateway,
        )
        assert result['rows'][0]['after']['scope'] == target
        assert result['rows'][0]['status'] == 'verified'


async def test_plan_return_value_cannot_mutate_frozen_server_preview(service):
    gateway = FakeGateway()
    plan = await preview(service, gateway)
    changed = deepcopy(plan)
    changed['rows'][0]['before']['item_id'] = '100000000002'
    stored = await service.get_plan('acme', 'operator', plan['id'])
    assert stored['rows'][0]['before']['item_id'] == '100000000001'
