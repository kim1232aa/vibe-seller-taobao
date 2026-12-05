"""营销草稿的 JSON 落盘与状态机（仓库外数据目录，原子写）。

状态机：draft → previewed → confirmed → executing → completed/failed；
draft/previewed/confirmed 可 cancel。确认必须绑定预览哈希，草稿内容
一改预览即失效；executing 只能由回传结果推进，界面不能直接改完成。
"""

from datetime import UTC, datetime
import os
from pathlib import Path
from typing import Any
import uuid

from app import config as app_config
from app.marketing.models import (
    DraftStatus,
    MarketingDraft,
    MarketingPreview,
    draft_content_hash,
)
from app.utils.json_file import read_json_object, update_json_file

_REPO_ROOT = Path(__file__).resolve().parents[2]


class MarketingStateError(ValueError):
    """非法状态迁移或过期确认。"""


def get_marketing_root() -> Path:
    """``<VIBE_HOME>/marketing``，可用 ``VIBE_MARKETING_DIR`` 覆盖。"""
    override = os.environ.get('VIBE_MARKETING_DIR', '').strip()
    if override:
        root = Path(override)
    else:
        home = os.environ.get('VIBE_HOME', '').strip()
        base = Path(home) if home else Path(app_config.VIBE_SELLER_DIR)
        root = base / 'marketing'
    resolved = root.resolve()
    repo = _REPO_ROOT.resolve()
    if resolved == repo or resolved.is_relative_to(repo):
        raise MarketingStateError('营销数据目录必须位于仓库外')
    return root


def _now() -> str:
    return datetime.now(UTC).isoformat()


class MarketingStore:
    """单文件 JSON 存储；读写经 ``update_json_file`` 跨线程串行。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _require(self, blob: dict, draft_id: str) -> dict:
        draft = (blob.get('drafts') or {}).get(draft_id)
        if not isinstance(draft, dict):
            raise MarketingStateError(f'草稿不存在：{draft_id}')
        return draft

    def list_drafts(self, store_id: str | None = None) -> list[dict]:
        blob = read_json_object(self.path)
        rows = [
            dict(row)
            for row in (blob.get('drafts') or {}).values()
            if isinstance(row, dict)
            and (store_id is None or row.get('store_id') == store_id)
        ]
        rows.sort(key=lambda row: row.get('created_at', ''), reverse=True)
        return rows

    def get(self, draft_id: str) -> dict | None:
        blob = read_json_object(self.path)
        row = (blob.get('drafts') or {}).get(draft_id)
        return dict(row) if isinstance(row, dict) else None

    def create(self, draft: MarketingDraft) -> dict:
        record = draft.model_dump(mode='json')
        record['id'] = uuid.uuid4().hex
        record['status'] = DraftStatus.DRAFT.value
        record['preview'] = None
        record['results'] = []
        record['created_at'] = _now()
        record['updated_at'] = record['created_at']

        def mutate(blob: dict) -> None:
            blob.setdefault('drafts', {})[record['id']] = record

        update_json_file(self.path, mutate)
        return dict(record)

    def update(self, draft_id: str, changes: dict[str, Any]) -> dict:
        out: dict = {}

        def mutate(blob: dict) -> None:
            row = self._require(blob, draft_id)
            if row.get('status') not in (
                DraftStatus.DRAFT.value, DraftStatus.PREVIEWED.value
            ):
                raise MarketingStateError('只有草稿/已预览状态可以编辑')
            merged = {**row, **changes}
            merged['id'] = draft_id
            merged['status'] = DraftStatus.DRAFT.value
            draft = MarketingDraft.model_validate(merged)
            fresh = draft.model_dump(mode='json')
            fresh['preview'] = None
            fresh['results'] = []
            fresh['created_at'] = row.get('created_at', '')
            fresh['updated_at'] = _now()
            blob['drafts'][draft_id] = fresh
            out['draft'] = dict(fresh)

        update_json_file(self.path, mutate)
        return out['draft']

    def save_preview(
        self, draft_id: str, preview: MarketingPreview
    ) -> dict:
        out: dict = {}

        def mutate(blob: dict) -> None:
            row = self._require(blob, draft_id)
            if row.get('status') not in (
                DraftStatus.DRAFT.value, DraftStatus.PREVIEWED.value
            ):
                raise MarketingStateError('当前状态不能重新预览')
            if preview.draft_hash != draft_content_hash(row):
                raise MarketingStateError('预览与草稿内容不一致，请重新生成')
            row['preview'] = preview.model_dump(mode='json')
            row['status'] = DraftStatus.PREVIEWED.value
            row['updated_at'] = _now()
            out['draft'] = dict(row)

        update_json_file(self.path, mutate)
        return out['draft']

    def confirm(
        self, draft_id: str, *, preview_hash: str, confirmed_by: str
    ) -> dict:
        out: dict = {}

        def mutate(blob: dict) -> None:
            row = self._require(blob, draft_id)
            if row.get('status') != DraftStatus.PREVIEWED.value:
                raise MarketingStateError('请先生成预览再确认')
            preview = row.get('preview') or {}
            if preview.get('draft_hash') != preview_hash:
                raise MarketingStateError('确认的预览版本不匹配，请重新预览')
            if draft_content_hash(row) != preview_hash:
                raise MarketingStateError('草稿已改动，预览失效，请重新预览')
            row['status'] = DraftStatus.CONFIRMED.value
            row['confirmed_at'] = _now()
            row['confirmed_by'] = confirmed_by
            row['updated_at'] = row['confirmed_at']
            out['draft'] = dict(row)

        update_json_file(self.path, mutate)
        return out['draft']

    def mark_executing(self, draft_id: str, task_id: str) -> dict:
        out: dict = {}

        def mutate(blob: dict) -> None:
            row = self._require(blob, draft_id)
            if row.get('status') != DraftStatus.CONFIRMED.value:
                raise MarketingStateError('只有人工确认后的草稿可以开始执行')
            if draft_content_hash(row) != (
                (row.get('preview') or {}).get('draft_hash')
            ):
                raise MarketingStateError('草稿已改动，请重新预览并确认')
            row['status'] = DraftStatus.EXECUTING.value
            row['task_id'] = task_id
            row['updated_at'] = _now()
            out['draft'] = dict(row)

        update_json_file(self.path, mutate)
        return out['draft']

    def record_results(
        self,
        draft_id: str,
        results: list[dict],
        *,
        finished: bool | None = None,
    ) -> dict:
        out: dict = {}

        def mutate(blob: dict) -> None:
            row = self._require(blob, draft_id)
            if row.get('status') != DraftStatus.EXECUTING.value:
                raise MarketingStateError('只有执行中的草稿可以回传结果')
            merged = {
                item['item_id']: item
                for item in (row.get('results') or [])
                if isinstance(item, dict) and item.get('item_id')
            }
            for item in results:
                merged[item['item_id']] = item
            row['results'] = list(merged.values())
            if finished is True:
                row['status'] = DraftStatus.COMPLETED.value
            elif finished is False:
                row['status'] = DraftStatus.FAILED.value
            row['updated_at'] = _now()
            out['draft'] = dict(row)

        update_json_file(self.path, mutate)
        return out['draft']

    def cancel(self, draft_id: str) -> dict:
        out: dict = {}

        def mutate(blob: dict) -> None:
            row = self._require(blob, draft_id)
            if row.get('status') not in (
                DraftStatus.DRAFT.value,
                DraftStatus.PREVIEWED.value,
                DraftStatus.CONFIRMED.value,
            ):
                raise MarketingStateError(
                    '执行中/已结束的草稿不能在这里取消；'
                    '执行中请在 AI 任务里停止'
                )
            row['status'] = DraftStatus.CANCELLED.value
            row['updated_at'] = _now()
            out['draft'] = dict(row)

        update_json_file(self.path, mutate)
        return out['draft']
