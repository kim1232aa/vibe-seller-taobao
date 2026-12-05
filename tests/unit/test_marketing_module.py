"""F3 营销草稿模型 / 预览 / 状态机 / 任务指令的离线单元测试。"""

from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError
import pytest

from app.marketing.execution import build_task_prompt
from app.marketing.models import (
    CouponTerms,
    DraftStatus,
    ItemScope,
    MarketingDraft,
    MarketingItem,
    MarketingKind,
    draft_content_hash,
)
from app.marketing.preview import (
    build_preview,
    preview_is_current,
    validate_draft,
)
from app.marketing.store import MarketingStateError, MarketingStore

pytestmark = pytest.mark.unit


def _coupon_draft(**extra) -> MarketingDraft:
    base = {
        'store_id': 'store-1',
        'kind': MarketingKind.COUPON,
        'name': '示例满减券',
        'start_at': '2026-12-10T00:00:00+08:00',
        'end_at': '2026-12-12T00:00:00+08:00',
        'scope': {'mode': 'include', 'item_ids': ['100000000001']},
        'coupon': {
            'amount_off': '10', 'threshold': '100', 'total_count': 100,
        },
    }
    return MarketingDraft.model_validate({**base, **extra})


def _discount_draft(**extra) -> MarketingDraft:
    base = {
        'store_id': 'store-1',
        'kind': MarketingKind.ITEM_DISCOUNT,
        'name': '示例折扣',
        'start_at': '2026-12-10T00:00:00+08:00',
        'end_at': '2026-12-12T00:00:00+08:00',
        'scope': {'mode': 'all', 'item_ids': []},
        'discount': {'discount_rate': '8.5'},
    }
    return MarketingDraft.model_validate({**base, **extra})


def test_kind_requires_matching_terms():
    with pytest.raises(ValidationError):
        _coupon_draft(coupon=None)
    with pytest.raises(ValidationError):
        _discount_draft(discount=None)
    with pytest.raises(ValidationError):
        _coupon_draft(end_at='2026-12-09T00:00:00+08:00')
    with pytest.raises(ValidationError):
        ItemScope(mode='include', item_ids=[])
    with pytest.raises(ValidationError):
        CouponTerms(amount_off=Decimal('10'), threshold=Decimal('5'),
                    total_count=10)


def test_discount_preview_math_and_low_rate_warning():
    draft = _discount_draft(discount={'discount_rate': '4.5'})
    items = [MarketingItem(item_id='100000000001', price=Decimal('199'))]
    preview = build_preview(draft, items)
    assert preview.items[0].new_price == Decimal('89.55')
    assert any('5 折' in w for w in preview.items[0].warnings)
    assert preview.estimated_max_cost is None


def test_coupon_preview_cost_and_zero_price_warning():
    draft = _coupon_draft()
    items = [
        MarketingItem(item_id='100000000001', price=Decimal('199')),
        MarketingItem(item_id='100000000002', price=Decimal('9')),
    ]
    draft.scope = ItemScope(mode='all', item_ids=[])
    preview = build_preview(draft, items)
    assert preview.estimated_max_cost == Decimal('1000.00')
    assert any('0 元单' in w for w in preview.items[1].warnings)
    assert preview.notes


def test_preview_scope_include_and_missing_item():
    draft = _coupon_draft()
    items = [MarketingItem(item_id='100000000001', price=Decimal('199'))]
    draft.scope = ItemScope(
        mode='include', item_ids=['100000000001', '100000000009']
    )
    preview = build_preview(draft, items)
    assert len(preview.items) == 1
    assert any('100000000009' in w for w in preview.warnings)


def test_validate_draft_business_rules():
    draft = _discount_draft(discount={'discount_rate': '0.05'})
    assert validate_draft(draft)
    with pytest.raises(ValueError):
        build_preview(draft, [])
    assert validate_draft(_discount_draft()) == []


def test_store_lifecycle_and_hash_binding(tmp_path: Path):
    store = MarketingStore(tmp_path / 'drafts.json')
    row = store.create(_coupon_draft())
    draft_id = row['id']
    assert row['status'] == DraftStatus.DRAFT.value

    with pytest.raises(MarketingStateError):
        store.confirm(draft_id, preview_hash='x' * 64, confirmed_by='tester')

    draft = MarketingDraft.model_validate(row)
    preview = build_preview(
        draft, [MarketingItem(item_id='100000000001', price=Decimal('199'))]
    )
    row = store.save_preview(draft_id, preview)
    assert row['status'] == DraftStatus.PREVIEWED.value

    with pytest.raises(MarketingStateError):
        store.confirm(draft_id, preview_hash='wrong', confirmed_by='tester')

    row = store.confirm(
        draft_id, preview_hash=preview.draft_hash, confirmed_by='tester'
    )
    assert row['status'] == DraftStatus.CONFIRMED.value
    assert row['confirmed_by'] == 'tester'

    with pytest.raises(MarketingStateError):
        store.update(draft_id, {'name': '改名'})

    row = store.mark_executing(draft_id, 'task-1')
    assert row['status'] == DraftStatus.EXECUTING.value

    with pytest.raises(MarketingStateError):
        store.cancel(draft_id)

    row = store.record_results(
        draft_id,
        [{'item_id': '100000000001', 'ok': True, 'message': '已创建'}],
        finished=True,
    )
    assert row['status'] == DraftStatus.COMPLETED.value
    assert len(row['results']) == 1


def test_edit_invalidates_preview(tmp_path: Path):
    store = MarketingStore(tmp_path / 'drafts.json')
    row = store.create(_coupon_draft())
    draft_id = row['id']
    draft = MarketingDraft.model_validate(row)
    preview = build_preview(draft, [])
    store.save_preview(draft_id, preview)
    updated = store.update(draft_id, {'notes': '补充说明'})
    assert updated['preview'] is None
    assert updated['status'] == DraftStatus.DRAFT.value
    assert draft_content_hash(updated) != preview.draft_hash
    assert not preview_is_current(MarketingDraft.model_validate(updated))


def test_cancel_only_before_execution(tmp_path: Path):
    store = MarketingStore(tmp_path / 'drafts.json')
    row = store.create(_coupon_draft())
    cancelled = store.cancel(row['id'])
    assert cancelled['status'] == DraftStatus.CANCELLED.value
    with pytest.raises(MarketingStateError):
        store.save_preview(row['id'], build_preview(_coupon_draft(), []))


def test_task_prompt_carries_confirmation_discipline():
    draft = _coupon_draft(id='draft-1', status=DraftStatus.CONFIRMED)
    prompt = build_task_prompt(draft, store_name='acme')
    assert 'qianniu-marketing' in prompt
    assert 'qianniu-shared' in prompt
    assert 'AskUserQuestion' in prompt
    assert '验证码' in prompt
    assert '/api/marketing/drafts/draft-1/results' in prompt
    assert '100000000001' in prompt
    assert 'draft-1' in prompt
