"""Read and copy one same-store product into its warehouse, with a durable log."""

from contextlib import asynccontextmanager
import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser.collect_publish_session import (
    StoreBrowserStartError,
    resolve_action_session,
)
from app.browser.machine_lock import MachineLock, MachineLockTimeout
from app.config import AI_BOT_ROLE, DATA_DIR
from app.collect_publish_repo import get_collected_item
from app.database import get_db
from app.main_3_4.repository import store_platforms
from app.main_3_4.session_provider import resolve_session_for_store
from app.models.store import Store
from app.store_category_props_repo import load_store_category_props
from app.taobao_collect import seller_listing
from app.taobao_publish import warehouse as w
from app.taobao_publish import warehouse_ledger as ledger

router = APIRouter(prefix='/api/publish/warehouse', tags=['warehouse'])
logger = logging.getLogger(__name__)
WAREHOUSE_LOCK_DIR = DATA_DIR / 'warehouse-locks'


@asynccontextmanager
async def _attempt_lock(pk):
    WAREHOUSE_LOCK_DIR.mkdir(parents=True, exist_ok=True)
    lock = MachineLock(pk, WAREHOUSE_LOCK_DIR)
    try:
        await lock.acquire(timeout=0)
    except MachineLockTimeout as exc:
        raise HTTPException(409, '入仓操作仍在进行，请等待本次结果。') from exc
    try:
        yield
    finally:
        lock.release()


class WarehouseTarget(BaseModel):
    collected_item_id: str
    store_id: str


class WarehouseExecute(WarehouseTarget):
    freight_template: str = Field(min_length=1, max_length=160)


class WarehouseConfirm(WarehouseTarget):
    outcome: str = Field(pattern='^(warehoused|not_created)$')
    target_item_id: str | None = None
    expected_updated_at: str | None = None


async def _target(db: AsyncSession, body: WarehouseTarget):
    record = await get_collected_item(db, body.collected_item_id)
    store = await db.get(Store, body.store_id)
    if not record or not store:
        raise HTTPException(404, '采集记录或目标店铺不存在')
    if record.platform != 'taobao' or record.collect_store_id != store.id:
        raise HTTPException(409, '本入口只复制当前采集店铺自己的淘宝商品。')
    if 'taobao' not in store_platforms(store):
        raise HTTPException(409, '所选店铺不是淘宝店铺。')
    return record, store


async def _context(store, db):
    reasons = []
    try:
        opened, cleanup = await resolve_action_session(
            store,
            route_url=w.TAOBAO_V2_PUBLISH_URL,
            resolver=resolve_session_for_store,
            start_db=db,
            failure_reason=reasons.append,
        )
    except StoreBrowserStartError as exc:
        raise w.CheckError(str(exc)) from exc
    if opened is not None and cleanup is not None:
        return opened, cleanup
    reason = reasons[-1] if reasons else None
    if reason == 'connect_failed':
        raise w.CheckError(
            f'店铺「{store.name}」浏览器连接不上。请在店铺设置核对会话绑定。'
        )
    if reason == 'navigation_failed':
        raise w.CheckError('店铺浏览器已连接，但千牛发布页未打开。')
    if reason == 'login_redirect':
        raise w.CheckError('千牛已跳转到登录页。请核对所选店铺窗口的账号。')
    if reason == 'no_port':
        raise w.CheckError(f'店铺「{store.name}」没有已连接的浏览器会话。')
    raise w.CheckError('未能确认所选店铺窗口的千牛登录状态。')


async def _read_source_listing(page, item_id):
    try:
        return await seller_listing.read_seller_listing(page, item_id)
    except seller_listing.SellerListingError as exc:
        reason = await w.publish_block_reason(page)
        raise w.CheckError(
            f'读不到该商品的卖家编辑页表单：{exc}。{reason}'
        ) from exc


async def _read(db, record, store):
    opened, cleanup = await _context(store, db)
    page = None
    try:
        page = await w.source_page(opened.driver.page.context, record.item_id)
        listing = await _read_source_listing(page, record.item_id)
        expected = await w.snapshot(page)
        names = await w.freight_names(page)
        # The live combobox is the authority for the template NAME; the
        # listing's id-only fallback appears before the field renders.
        current = expected['freight_template']
        if not names or not current or current not in names:
            raise w.CheckError(
                '源商品的运费模板在当前店铺中不可用：'
                f'{current or "（未读到）"}；可选 {len(names)} 个模板，请人工核对。'
            )
        detail = seller_listing.merge_seller_listing(json.loads(record.detail_json or '{}'), listing)
        return page, expected, {
            'title': expected['title'], 'category_id': expected['category_id'],
            'sku_count': len(expected['sku_rows']), 'image_count': len(expected['originals']),
            'freight_template': current, 'freight_options': names,
            'ship_from': expected['ship_from'], 'weight_kg': expected['weight_kg'],
            'dispatch_time': expected['dispatch_time'],
        }, detail
    finally:
        if page is not None:
            await page.close()
        await cleanup()


async def _read_checked(db, record, store):
    try:
        return await _read(db, record, store)
    except (w.CheckError, seller_listing.SellerListingError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/prepare')
async def prepare(body: WarehouseTarget, db: AsyncSession = Depends(get_db), _user=Depends(get_current_user)):
    record, store = await _target(db, body)
    pk = ledger.key(record, store)
    rec = await ledger.get(db, pk)
    if rec and (result := _existing_result(rec)):
        return result
    _page, snap, public, _detail = await _read_checked(db, record, store)
    # Do NOT refresh the shared collected record here: prepare only needs the
    # live snapshot for the ledger. Overwriting the shared record's images/desc
    # would pollute later cross-store publishes that must use the original collect.
    payload = {'snapshot': w.signature(snap), 'freight_options': public['freight_options'],
               'source_form': snap}
    rec = await ledger.prepare(db, record, store, payload)
    return _existing_result(rec) or {**public, 'store_id': store.id,
                                     'source_item_id': record.item_id, 'record_id': rec.id}


def _result(rec, message=None):
    return {'status': rec.status, 'record_id': rec.id, 'updated_at': rec.updated_at,
            'target_item_id': rec.target_item_id, 'message': message or rec.error or ''}


def _existing_result(rec):
    if rec.status == 'warehoused':
        return {**_result(rec), 'status': 'already_warehoused'}
    if rec.status in ('submitting', 'awaiting_verification'):
        return {**_result(rec), 'status': 'awaiting_verification'}
    return None


async def _verify(ctx, target_id):
    return await w.in_warehouse(ctx, target_id)


@router.post('/execute')
async def execute(body: WarehouseExecute, db: AsyncSession = Depends(get_db), _user=Depends(get_current_user)):
    record, store = await _target(db, body)
    pk = ledger.key(record, store)
    async with _attempt_lock(pk):
        return await _execute_prepared(body, db, record, store, pk)


async def _execute_prepared(body, db, record, store, pk):
    rec = await ledger.get(db, pk)
    if rec is None:
        raise HTTPException(409, '请先从本店读取真实商品及运费模板，再发起入仓。')
    if result := _existing_result(rec):
        return result
    payload = json.loads(rec.payload_json or '{}')
    if body.freight_template not in payload.get('freight_options', []):
        raise HTTPException(409, '运费模板不在本店实际可选列表内，未提交。')
    if not await ledger.claim(db, pk, payload['snapshot']):
        rec = await db.get(ledger.PublishRecord, pk)
        raise HTTPException(409, rec.error or '资料已变化或已提交，请重新读取并核对。')
    opened = cleanup = page = None
    started_send = False
    try:
        opened, cleanup = await _context(store, db)
        context = opened.driver.page.context
        source = await w.source_page(context, record.item_id)
        try:
            listing = await _read_source_listing(source, record.item_id)
        finally:
            await source.close()
        source_form = payload['source_form']
        category_defaults = await load_store_category_props(
            db, store.id, source_form['category_id']
        )
        page = await w.copy_page(context, record.item_id)
        expected = await w.prepare_form(
            page, record.item_id, source_form, body.freight_template,
            source_category=listing.get('cat_prop'),
            category_defaults=category_defaults,
        )
        try:
            started_send = True
            new_id, reason = await w.send_once(page, record.item_id, expected)
        except w.NotSubmitted as exc:
            await ledger.finish(db, pk, 'precheck_failed', f'未点击提交：{exc}')
            return _result(await ledger.get(db, pk))
        except Exception as exc:
            await ledger.finish(db, pk, 'awaiting_verification',
                                f'提交已发起但响应未确认（{type(exc).__name__}），不会重试，请在仓库核查。')
            return _result(await ledger.get(db, pk))
        if not new_id:
            await ledger.finish(db, pk, 'awaiting_verification', reason)
            return _result(await ledger.get(db, pk))
        await ledger.finish(db, pk, 'awaiting_verification',
                            '已收到创建回执，正在核查仓库列表；暂未宣称入仓成功。', new_id)
        try:
            verified = await _verify(opened.driver.page.context, new_id)
        except Exception as exc:
            logger.info('warehouse readback failed for %s: %s', new_id, exc)
            verified = False
        if not verified:
            await ledger.finish(db, pk, 'awaiting_verification',
                                '有新商品 ID，但仓库列表尚未核实；请勿重复提交。', new_id)
        else:
            await ledger.finish(db, pk, 'warehoused',
                                '已在本店仓库列表找到新商品；原在售商品未编辑。', new_id)
        return _result(await ledger.get(db, pk))
    except Exception as exc:
        logger.info('warehouse form check failed for %s: %s', record.item_id, exc)
        await ledger.finish(db, pk, 'awaiting_verification' if started_send else 'precheck_failed',
                            f'{type(exc).__name__}: {exc}')
        return _result(await ledger.get(db, pk))
    finally:
        if page is not None:
            await page.close()
        if cleanup is not None:
            await cleanup()


@router.post('/confirm')
async def confirm(
    body: WarehouseConfirm,
    db: AsyncSession = Depends(get_db),
    _user=Depends(get_current_user),
):
    """Operator recovery for a stuck submitting/awaiting_verification attempt.

    After a crash mid-submit the ledger can stay in ``submitting`` forever with
    no way to re-prepare. Let the operator confirm the real warehouse outcome:
    ``warehoused`` (with the new item ID) closes the attempt; ``not_created``
    resets it to ``precheck_failed`` so prepare/execute can run again.
    """
    if _user.role == AI_BOT_ROLE:
        raise HTTPException(403, '请由店铺操作员核查入仓结果。')
    record, store = await _target(db, body)
    pk = ledger.key(record, store)
    async with _attempt_lock(pk):
        rec = await ledger.get(db, pk)
        if rec is None:
            raise HTTPException(404, '没有待核查的入仓记录。')
        if rec.status not in ('submitting', 'awaiting_verification') or (
            body.expected_updated_at
            and body.expected_updated_at != rec.updated_at
        ):
            raise HTTPException(409, '入仓记录状态已更新，请重新读取核查。')
        if body.outcome == 'warehoused':
            new_id = (body.target_item_id or '').strip()
            if not w.ID.fullmatch(new_id) or new_id == record.item_id:
                raise HTTPException(
                    422, '确认已入仓必须提供仓库中的新商品 ID。'
                )
            if rec.target_item_id and rec.target_item_id != new_id:
                raise HTTPException(409, '核查 ID 与已收到的创建回执不一致。')
            rec = await ledger.finish(
                db,
                pk,
                'warehoused',
                '操作员人工确认已入仓。',
                new_id,
                manual=True,
            )
        else:
            note = '操作员人工确认未建品，可重新读取入仓。'
            rec = await ledger.finish(
                db,
                pk,
                'precheck_failed',
                note,
                manual=True,
                audit=[
                    {
                        'note': note,
                        'previous_target_item_id': rec.target_item_id,
                    }
                ],
            )
        if rec is None:
            raise HTTPException(409, '入仓结果已变化，请重新核查。')
        return _result(rec)
