"""Frozen previews, human confirmation and source-of-truth readback."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

from app.item_manage.batch_edit import ENDPOINT as BATCH_ENDPOINT
from app.item_manage.errors import ItemManageError
from app.item_manage.schemas import (
    ActionPreview,
    BatchOptions,
    ConfirmRequest,
    ItemSnapshot,
)
from app.item_manage.storage import PlanStore
from app.taobao_publish.private_status import endpoint_status

LABELS = {'up': '上架', 'down': '下架', 'delete': '删除', 'restore': '恢复'}
TARGETS = {
    'up': 'on_sale',
    'down': 'inventory',
    'delete': 'recycle',
    'restore': 'inventory',
}
SOURCES = {
    'up': {'inventory'},
    'down': {'on_sale'},
    'delete': {'on_sale', 'inventory'},
    'restore': {'recycle'},
}


class ItemGateway(Protocol):
    async def read_item(
        self, item_id: str, scope: str
    ) -> ItemSnapshot | None: ...

    async def apply(
        self, operation: str, items: Sequence[ItemSnapshot]
    ) -> None: ...


def new_plan(
    store_id: str, owner_id: str, kind: str, label: str, rows: list[dict]
) -> dict:
    now = datetime.now(UTC)
    return {
        'id': str(uuid4()),
        'store_id': store_id,
        'owner_id': owner_id,
        'kind': kind,
        'state': 'preview',
        'rows': rows,
        'created_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=15)).isoformat(),
        'confirmation': f'确认{label} {len(rows)} 件',
        'warnings': [],
    }


def require_confirmation(plan: dict, body: ConfirmRequest) -> None:
    if not body.confirmed or body.confirmation != plan['confirmation']:
        raise ItemManageError(
            'confirmation_required', '请核对预览并输入确认文字'
        )
    if datetime.now(UTC) >= datetime.fromisoformat(plan['expires_at']):
        raise ItemManageError('preview_expired', '预览已过期，请重新生成')


def public_plan(plan: dict) -> dict:
    return {
        k: v
        for k, v in plan.items()
        if k not in ('owner_id', 'content_base64', 'spec')
    }


class ItemManageService:
    def __init__(self, store: PlanStore):
        self.store = store
        self._locks: dict[str, asyncio.Lock] = {}

    async def get_plan(
        self, store_id: str, owner_id: str, plan_id: str
    ) -> dict:
        plan = await asyncio.to_thread(
            self.store.get, store_id, owner_id, plan_id
        )
        if plan is None:
            raise ItemManageError('plan_not_found', '找不到此账号和店铺的预览')
        return plan

    async def save(self, plan: dict) -> dict:
        await asyncio.to_thread(self.store.save, plan)
        return plan

    async def preview_action(
        self,
        store_id: str,
        owner_id: str,
        body: ActionPreview,
        gateway: ItemGateway,
    ) -> dict:
        if body.source_scope not in SOURCES[body.operation]:
            raise ItemManageError('invalid_source', '当前列表不能执行此操作')
        rows = []
        for item_id in body.item_ids:
            snapshot = await gateway.read_item(item_id, body.source_scope)
            if snapshot is None:
                raise ItemManageError(
                    'item_not_found', '部分商品未在源列表找到'
                )
            rows.append({
                'item_id': item_id,
                'before': snapshot.model_dump(),
                'target_scope': TARGETS[body.operation],
                'status': 'preview',
                'after': None,
                'message': '',
            })
        plan = new_plan(
            store_id, owner_id, 'action', LABELS[body.operation], rows
        )
        plan.update(operation=body.operation, options=body.options.model_dump())
        mtop = body.options.channel == 'mtop'
        plan['private_endpoints'] = {
            'batch_fast_edit': endpoint_status(
                BATCH_ENDPOINT, 'not_called',
                fallback_reason=(
                    'awaiting_confirmation' if mtop else 'page_channel_selected'
                ),
                used_key=None, attempts=[],
            ),
        }
        plan['warnings'] = [
            '仅操作预览中的商品；执行前将重新核对 ID、标题、价格、库存和状态。',
            '遇验证码、滑块或风控会暂停；结果不明时请先核对，勿重复提交。',
        ]
        if mtop:
            plan['warnings'].append(
                'batchFastEdit 商品 ID 键名尚待实店核实，最终结果以逐件回读为准。'
            )
        return await self.save(plan)

    async def execute_action(
        self,
        store_id: str,
        owner_id: str,
        plan_id: str,
        body: ConfirmRequest,
        gateway: ItemGateway,
    ) -> dict:
        async with self._locks.setdefault(store_id, asyncio.Lock()):
            plan = await self.get_plan(store_id, owner_id, plan_id)
            if plan['kind'] != 'action':
                raise ItemManageError('wrong_plan_kind', '此预览不是上下架操作')
            if plan['state'] != 'preview':
                return plan
            require_confirmation(plan, body)
            if not await asyncio.to_thread(self.store.claim, plan):
                return await self.get_plan(store_id, owner_id, plan_id)
            plan['state'] = 'executing'
            try:
                await self._execute(plan, gateway)
            except Exception as exc:
                code = (
                    exc.code if isinstance(exc, ItemManageError) else 'unknown'
                )
                plan['state'] = 'needs_review'
                for row in plan['rows']:
                    if row['status'] != 'verified':
                        row.update(
                            status=code
                            if code == 'human_required'
                            else 'unverified',
                            message='执行状态不明，请人工核对；不会自动重放。',
                        )
            return await self.save(plan)

    async def _execute(self, plan: dict, gateway: ItemGateway) -> None:
        snapshots = []
        drift = False
        for row in plan['rows']:
            before = ItemSnapshot.model_validate(row['before'])
            current = await gateway.read_item(before.item_id, before.scope)
            snapshots.append(before)
            if current is None or current.model_dump() != before.model_dump():
                drift = True
                row.update(status='stale', message='源商品已变化，请重新预览。')
        if drift:
            plan['state'] = 'blocked'
            if observation := plan.get('private_endpoints', {}).get('batch_fast_edit'):
                observation['fallback_reason'] = 'source_drift'
            for row in plan['rows']:
                if row['status'] != 'stale':
                    row.update(
                        status='not_executed',
                        message='本批次因状态变化未执行。',
                    )
            return
        options = BatchOptions.model_validate(plan.get('options') or {})
        if options.channel == 'mtop':
            await self._execute_batch_edit(plan, gateway, snapshots, options)
        else:
            try:
                await gateway.apply(plan['operation'], snapshots)
            except ItemManageError as exc:
                if exc.code == 'human_required':
                    raise
                plan['warnings'].append('部分提交响应不明；仅回读，不会重放写入。')
            except Exception:
                plan['warnings'].append('提交响应不明；仅回读，不会重放写入。')
        await self._readback(plan, gateway)

    async def _execute_batch_edit(
        self, plan: dict, gateway: ItemGateway,
        snapshots: Sequence[ItemSnapshot], options: BatchOptions,
    ) -> None:
        observations = plan.setdefault('private_endpoints', {})
        apply = getattr(gateway, 'apply_mtop', None)
        if not callable(apply):
            observations['batch_fast_edit'] = endpoint_status(
                BATCH_ENDPOINT, 'not_called',
                fallback_reason='batch_transport_unavailable',
                used_key=None, attempts=[],
            )
            raise ItemManageError(
                'batch_transport_unavailable', '当前店铺未提供 MTOP 批量通道。',
            )
        try:
            observation = await apply(plan['operation'], snapshots, options)
        except Exception as exc:
            observations['batch_fast_edit'] = endpoint_status(
                BATCH_ENDPOINT, 'unverified_response',
                fallback_reason=f'batch_transport_failed:{type(exc).__name__}',
                used_key=None, attempts=[],
            )
            raise
        observations['batch_fast_edit'] = observation
        if observation['status'] != 'accepted':
            plan['warnings'].append(
                f"batchFastEdit：{observation['fallback_reason']}。"
            )
        if observation['status'] == 'human_required':
            raise ItemManageError('human_required', '请在店铺浏览器人工处理验证。')

    async def readback_action(
        self,
        store_id: str,
        owner_id: str,
        plan_id: str,
        gateway: ItemGateway,
    ) -> dict:
        async with self._locks.setdefault(store_id, asyncio.Lock()):
            plan = await self.get_plan(store_id, owner_id, plan_id)
            if plan['kind'] != 'action' or plan['state'] in (
                'preview',
                'blocked',
            ):
                raise ItemManageError(
                    'readback_unavailable', '此预览尚未执行，无需结果回读'
                )
            await self._readback(plan, gateway)
            return await self.save(plan)

    async def _readback(self, plan: dict, gateway: ItemGateway) -> None:
        for row in plan['rows']:
            try:
                after = await gateway.read_item(
                    row['item_id'], row['target_scope']
                )
                row.update(
                    after=after.model_dump() if after else None,
                    status='verified' if after else 'unverified',
                    message='已在目标列表逐件回读。'
                    if after
                    else '目标列表未确认，不能判为成功；请人工核对。',
                )
            except ItemManageError as exc:
                row.update(
                    status=exc.code
                    if exc.code == 'human_required'
                    else 'unverified',
                    message=exc.message,
                )
                if exc.code == 'human_required':
                    break
        for row in plan['rows']:
            if row['status'] == 'preview':
                row.update(
                    status='unverified', message='回读暂停，请人工核对。'
                )
        verified = all(row['status'] == 'verified' for row in plan['rows'])
        plan['state'] = 'completed' if verified else 'needs_review'
        observation = plan.get('private_endpoints', {}).get('batch_fast_edit')
        if observation is not None and observation['called']:
            observation['readback_verified'] = verified
            observation['unverified'] = not verified or observation['unverified']
            if not verified and observation['fallback_reason'] is None:
                observation['fallback_reason'] = 'target_readback_unconfirmed'
