"""Persisted Excel previews and guided official import with per-row verification."""

import asyncio
import base64
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from app.item_manage import excel
from app.item_manage.errors import ItemManageError
from app.item_manage.schemas import ConfirmRequest, ExcelPreview, ExcelUpload
from app.item_manage.service import (
    ItemGateway,
    ItemManageService,
    new_plan,
    require_confirmation,
)

IMPORT_STEPS = [
    '在店铺浏览器打开商品管理 → 更多批量操作 → excel商品批量导出，导出选定商品。',
    '上传新鲜导出文件；按原表头编辑或应用规则，核对每件商品的差异。',
    '下载生成的 import.xlsx；确认预览后，在官方商品管理 → 更多批量操作 → 批量导入上传该文件。',
    '下载官方导入结果文件并上传到此页；会逐行解析成功/失败，再从商品列表回读实际值。',
    '如遇验证码或滑块，请在店铺浏览器人工处理；对结果不明的商品先核对，勿重复导入。',
]


class ExcelWorkflow:
    def __init__(self, service: ItemManageService):
        self.service = service

    async def upload(
        self, store_id: str, owner_id: str, body: ExcelUpload
    ) -> dict:
        data = await asyncio.to_thread(
            excel.decode_upload, body.filename, body.content_base64
        )
        inspected = await asyncio.to_thread(excel.inspect_workbook, data)
        workbook_id = str(uuid4())
        await self.service.save({
            'id': workbook_id,
            'store_id': store_id,
            'owner_id': owner_id,
            'state': 'uploaded',
            'kind': 'workbook',
            'content_base64': body.content_base64,
        })
        return {**inspected, 'workbook_id': workbook_id}

    async def preview(
        self, store_id: str, owner_id: str, body: ExcelPreview
    ) -> dict:
        workbook = await self.service.get_plan(
            store_id, owner_id, body.workbook_id
        )
        if workbook['kind'] != 'workbook':
            raise ItemManageError('wrong_plan_kind', '请先上传官方导出文件')
        data = base64.b64decode(workbook['content_base64'])
        changes = await asyncio.to_thread(
            excel.preview_changes, data, body.model_dump()
        )
        plan = new_plan(
            store_id, owner_id, 'excel', '官方导入', changes['rows']
        )
        plan.update(changes)
        plan.update(
            content_base64=workbook['content_base64'],
            workbook_id=body.workbook_id,
            steps=IMPORT_STEPS,
        )
        return await self.service.save(plan)

    async def file(self, store_id: str, owner_id: str, plan_id: str) -> dict:
        plan = await self.service.get_plan(store_id, owner_id, plan_id)
        if plan['kind'] != 'excel':
            raise ItemManageError('wrong_plan_kind', '此预览不是 Excel 修改')
        data = base64.b64decode(plan['content_base64'])
        output = await asyncio.to_thread(
            excel.generate_workbook, data, plan['spec']
        )
        return {
            'filename': 'import.xlsx',
            'content_base64': base64.b64encode(output).decode(),
            'steps': IMPORT_STEPS,
        }

    async def begin_import(
        self, store_id: str, owner_id: str, plan_id: str, body: ConfirmRequest
    ) -> dict:
        plan = await self.service.get_plan(store_id, owner_id, plan_id)
        if plan['kind'] != 'excel':
            raise ItemManageError('wrong_plan_kind', '此预览不是 Excel 修改')
        if plan['state'] != 'preview':
            return plan
        require_confirmation(plan, body)
        if not await asyncio.to_thread(
            self.service.store.claim, plan, 'awaiting_import'
        ):
            return await self.service.get_plan(store_id, owner_id, plan_id)
        plan['state'] = 'awaiting_import'
        for row in plan['rows']:
            row.update(
                status='awaiting_import',
                message='请按指引在千牛官方页面导入文件。',
            )
        return await self.service.save(plan)

    async def import_results(
        self,
        store_id: str,
        owner_id: str,
        plan_id: str,
        body: ExcelUpload,
        gateway: ItemGateway | None,
    ) -> dict:
        plan = await self.service.get_plan(store_id, owner_id, plan_id)
        if plan['kind'] != 'excel' or plan['state'] not in (
            'awaiting_import',
            'needs_review',
            'completed',
        ):
            raise ItemManageError(
                'confirmation_required', '请先核对差异并确认官方导入步骤'
            )
        data = await asyncio.to_thread(
            excel.decode_upload, body.filename, body.content_base64
        )
        results = await asyncio.to_thread(excel.parse_import_results, data)
        reported = {r['item_id']: r for r in results['rows']}
        expected_ids = {r['item_id'] for r in plan['rows']}
        extras = [r for r in reported if r not in expected_ids]
        plan['unexpected_result_ids'] = extras
        plan['helper_output'] = results['helper_output']
        for row in plan['rows']:
            result = reported.get(row['item_id'])
            row.update(
                after=None,
                import_result=result,
                status='unverified',
                message='未能在源商品列表核实全部修改。',
            )
            if result is None:
                row['message'] = '官方结果缺少此商品，不能判为成功。'
            elif result['status'] == 'failed':
                row.update(
                    status='failed',
                    message=result['reason'] or '官方导入报告失败。',
                )
            if gateway is None:
                continue
            try:
                after = await gateway.read_item(row['item_id'], 'on_sale')
                if after is None:
                    after = await gateway.read_item(row['item_id'], 'inventory')
                row['after'] = after.model_dump() if after else None
                matches = after is not None and matches_expected(
                    row['expected'], after.model_dump()
                )
                if (
                    result
                    and result['status'] == 'reported_success'
                    and matches
                ):
                    row.update(
                        status='verified',
                        message='官方报告成功，实际字段逐件回读一致。',
                    )
            except ItemManageError as exc:
                row.update(
                    status='human_required'
                    if exc.code == 'human_required'
                    else 'unverified',
                    message=exc.message,
                )
                if exc.code == 'human_required':
                    break
        plan['state'] = (
            'completed'
            if not extras
            and all(r['status'] == 'verified' for r in plan['rows'])
            else 'needs_review'
        )
        return await self.service.save(plan)


def matches_expected(expected: dict, observed: dict) -> bool:
    for key, value in expected.items():
        actual = observed.get(key)
        if actual is None:
            return False
        if key == 'title':
            if actual != value:
                return False
        else:
            try:
                if Decimal(str(actual)) != Decimal(str(value)):
                    return False
            except InvalidOperation:
                return False
    return True
