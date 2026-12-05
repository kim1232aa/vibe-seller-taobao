"""Workspace persistence & safe ZIP project import/export for Free Studio."""

from __future__ import annotations

import io
import json
from pathlib import PurePosixPath
import threading
from typing import Any
import uuid
import zipfile

from app.free_studio import FreeStudioError
from app.free_studio.reference_control import (
    DEFAULT_REFERENCE_STRENGTHS,
    normalize_reference_strengths,
    normalize_reference_usage,
)
from app.free_studio.storage import FreeStudioStorage
from app.free_studio.storage_utils import (
    atomic_write_json,
    now_iso,
    sanitize_id,
)

_MAX_ZIP_UPLOAD_BYTES = 120 * 1024 * 1024
_MAX_ZIP_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
_MAX_ZIP_ENTRIES = 600
_PROJECT_FORMAT = 'vibe-seller-free-studio-canvas'
_VALID_NODE_KINDS = frozenset({
    'reference',
    'character',
    'scene',
    'prop',
    'image',
})


def _default_canvases_state() -> dict[str, Any]:
    return {'version': 1, 'canvases': {}}


def _normalize_viewport(raw: Any) -> dict[str, float]:
    vp = raw if isinstance(raw, dict) else {}
    try:
        x = float(vp.get('x', 0.0))
        y = float(vp.get('y', 0.0))
        zoom = float(vp.get('zoom', 1.0))
    except (TypeError, ValueError):
        return {'x': 0.0, 'y': 0.0, 'zoom': 1.0}
    return {
        'x': round(x, 2),
        'y': round(y, 2),
        'zoom': max(0.25, min(2.0, round(zoom, 3))),
    }


def _normalize_node(raw: dict[str, Any]) -> dict[str, Any]:
    nid = sanitize_id(
        str(raw.get('id') or f'nd_{uuid.uuid4().hex[:10]}'), '节点 ID'
    )
    kind = str(raw.get('kind') or 'image').strip().lower()
    if kind not in _VALID_NODE_KINDS:
        kind = 'image'
    default_usage = {
        'character': 'person',
        'scene': 'composition',
        'prop': 'product',
    }.get(kind, 'general')
    usage_raw = str(raw.get('usage') or default_usage)
    ref_id = str(raw.get('ref_id') or '').strip() or None
    if ref_id:
        ref_id = sanitize_id(ref_id, '参考图 ID')
    source_ref_id = str(raw.get('source_ref_id') or '').strip() or None
    if source_ref_id:
        source_ref_id = sanitize_id(source_ref_id, '源图参考 ID')
    turn_id = str(raw.get('turn_id') or '').strip() or None
    if turn_id:
        turn_id = sanitize_id(turn_id, '轮次 ID')
    image_id = str(raw.get('image_id') or '').strip() or None
    if image_id:
        image_id = sanitize_id(image_id, '图片 ID')

    meta = raw.get('metadata') if isinstance(raw.get('metadata'), dict) else {}
    mask_ref = str(meta.get('mask_ref_id') or '').strip() or None
    if mask_ref:
        meta = {**meta, 'mask_ref_id': sanitize_id(mask_ref, '蒙版 ID')}

    count = int(raw.get('count') or 1)
    count = max(1, min(20, count))
    return {
        'id': nid,
        'kind': kind,
        'title': str(raw.get('title') or kind).strip()[:80] or kind,
        'x': float(raw.get('x') or 0.0),
        'y': float(raw.get('y') or 0.0),
        'width': max(220.0, min(640.0, float(raw.get('width') or 290.0))),
        'description': str(raw.get('description') or '')[:4000],
        'prompt': str(raw.get('prompt') or '')[:8000],
        'usage': normalize_reference_usage(usage_raw),
        'ref_id': ref_id,
        'source_ref_id': source_ref_id,
        'width_px': int(raw.get('width_px') or 0),
        'height_px': int(raw.get('height_px') or 0),
        'model': str(raw.get('model') or '')[:120],
        'output_size': str(raw.get('output_size') or '2k')[:16],
        'aspect_ratio': str(raw.get('aspect_ratio') or '')[:16],
        'count': count,
        'reference_strengths': normalize_reference_strengths(
            raw.get('reference_strengths') or DEFAULT_REFERENCE_STRENGTHS
        ),
        'turn_id': turn_id,
        'image_id': image_id,
        'metadata': meta,
    }


def _normalize_edge(
    raw: dict[str, Any], valid_ids: set[str]
) -> dict[str, Any] | None:
    src = str(raw.get('source') or '').strip()
    tgt = str(raw.get('target') or '').strip()
    if not src or not tgt or src == tgt:
        return None
    if src not in valid_ids or tgt not in valid_ids:
        return None
    eid = sanitize_id(
        str(raw.get('id') or f'ed_{uuid.uuid4().hex[:10]}'), '连线 ID'
    )
    raw_usage = str(raw.get('usage') or 'auto').strip().lower()
    usage = (
        'auto' if raw_usage == 'auto' else normalize_reference_usage(raw_usage)
    )
    return {
        'id': eid,
        'source': src,
        'target': tgt,
        'usage': usage,
        'label': str(raw.get('label') or '').strip()[:60],
    }


def _safe_zip_member(name: str) -> PurePosixPath:
    if not name or name.startswith(('/', '\\')) or ':' in name:
        raise FreeStudioError(
            'invalid_project_archive',
            f'非法压缩包路径: {name}',
            status_code=400,
        )
    posix = PurePosixPath(name.replace('\\', '/'))
    if '..' in posix.parts:
        raise FreeStudioError(
            'invalid_project_archive', f'非法越界路径: {name}', status_code=400
        )
    return posix


class FreeStudioCanvasStore:
    """Thread-safe JSON store + ZIP exporter/importer for canvas projects."""

    def __init__(self, storage: FreeStudioStorage) -> None:
        self.storage = storage
        self.file = storage.root / 'canvases.json'
        self._lock = threading.RLock()

    def _load_locked(self) -> dict[str, Any]:
        self.storage.ensure_dirs_sync()
        if not self.file.exists():
            state = _default_canvases_state()
            atomic_write_json(self.file, state)
            return state
        try:
            loaded = json.loads(self.file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            loaded = {}
        state = _default_canvases_state()
        if isinstance(loaded, dict) and isinstance(
            loaded.get('canvases'), dict
        ):
            state['canvases'] = loaded['canvases']
        return state

    def _save_locked(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.file, state)

    def list_canvases_sync(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_locked()
            rows = [
                json.loads(json.dumps(c))
                for c in state['canvases'].values()
                if isinstance(c, dict)
            ]
        rows.sort(key=lambda c: str(c.get('updated_at') or ''), reverse=True)
        return rows

    def get_canvas_sync(self, canvas_id: str) -> dict[str, Any]:
        cid = sanitize_id(canvas_id, '画布 ID')
        with self._lock:
            state = self._load_locked()
            canvas = state['canvases'].get(cid)
            if not isinstance(canvas, dict):
                raise FreeStudioError(
                    'not_found', '画布项目不存在', status_code=404
                )
            return json.loads(json.dumps(canvas))

    def create_canvas_sync(
        self,
        *,
        title: str = '新建节点画布',
        session_id: str | None = None,
        nodes: list[dict[str, Any]] | None = None,
        edges: list[dict[str, Any]] | None = None,
        viewport: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = f'cvs_{uuid.uuid4().hex[:12]}'
        now = now_iso()
        clean_nodes = [_normalize_node(n) for n in (nodes or [])]
        valid_ids = {n['id'] for n in clean_nodes}
        clean_edges = [
            e
            for raw in (edges or [])
            if (e := _normalize_edge(raw, valid_ids)) is not None
        ]
        sid = sanitize_id(session_id, '会话 ID') if session_id else None
        record = {
            'id': cid,
            'title': (title or '').strip()[:100] or '新建节点画布',
            'session_id': sid,
            'viewport': _normalize_viewport(viewport),
            'nodes': clean_nodes,
            'edges': clean_edges,
            'created_at': now,
            'updated_at': now,
        }
        with self._lock:
            state = self._load_locked()
            state['canvases'][cid] = record
            self._save_locked(state)
        return json.loads(json.dumps(record))

    def save_canvas_sync(
        self,
        canvas_id: str,
        *,
        title: str | None = None,
        session_id: str | None = None,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        viewport: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = sanitize_id(canvas_id, '画布 ID')
        clean_nodes = [_normalize_node(n) for n in nodes]
        valid_ids = {n['id'] for n in clean_nodes}
        clean_edges = [
            e
            for raw in edges
            if (e := _normalize_edge(raw, valid_ids)) is not None
        ]
        with self._lock:
            state = self._load_locked()
            existing = state['canvases'].get(cid)
            if not isinstance(existing, dict):
                raise FreeStudioError(
                    'not_found', '画布项目不存在', status_code=404
                )
            if title is not None and title.strip():
                existing['title'] = title.strip()[:100]
            if session_id is not None:
                existing['session_id'] = (
                    sanitize_id(session_id, '会话 ID') if session_id else None
                )
            existing['nodes'] = clean_nodes
            existing['edges'] = clean_edges
            if viewport is not None:
                existing['viewport'] = _normalize_viewport(viewport)
            existing['updated_at'] = now_iso()
            self._save_locked(state)
            return json.loads(json.dumps(existing))

    def delete_canvas_sync(self, canvas_id: str) -> bool:
        cid = sanitize_id(canvas_id, '画布 ID')
        with self._lock:
            state = self._load_locked()
            removed = state['canvases'].pop(cid, None)
            if removed is None:
                raise FreeStudioError(
                    'not_found', '画布项目不存在', status_code=404
                )
            self._save_locked(state)
        return True

    def bind_session_sync(
        self, canvas_id: str, session_id: str
    ) -> dict[str, Any]:
        cid = sanitize_id(canvas_id, '画布 ID')
        sid = sanitize_id(session_id, '会话 ID')
        with self._lock:
            state = self._load_locked()
            existing = state['canvases'].get(cid)
            if not isinstance(existing, dict):
                raise FreeStudioError(
                    'not_found', '画布项目不存在', status_code=404
                )
            existing['session_id'] = sid
            existing['updated_at'] = now_iso()
            self._save_locked(state)
            return json.loads(json.dumps(existing))

    def export_canvas_zip_sync(self, canvas_id: str) -> tuple[str, bytes]:
        canvas = self.get_canvas_sync(canvas_id)
        session_id = str(canvas.get('session_id') or '').strip()
        session_turns: list[dict[str, Any]] = []
        if session_id:
            try:
                sess = self.storage.get_session_sync(session_id)
                session_turns = list(sess.get('turns') or [])
            except FreeStudioError:
                session_turns = []

        ref_ids: set[str] = set()
        turn_ids_used: set[str] = set()
        for node in canvas.get('nodes') or []:
            for key in ('ref_id', 'source_ref_id'):
                if node.get(key):
                    ref_ids.add(str(node[key]))
            meta = node.get('metadata') or {}
            if meta.get('mask_ref_id'):
                ref_ids.add(str(meta['mask_ref_id']))
            if node.get('turn_id'):
                turn_ids_used.add(str(node['turn_id']))

        bundled_refs: dict[str, dict[str, Any]] = {}
        bundled_turns: list[dict[str, Any]] = []
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for rid in sorted(ref_ids):
                try:
                    raw_bytes, display_name = (
                        self.storage.read_source_bytes_sync(ref_id=rid)
                    )
                    src_path = self.storage.resolve_reference_path_sync(rid)
                except FreeStudioError:
                    continue
                arc = f'assets/refs/{rid}{src_path.suffix.lower() or ".png"}'
                zf.writestr(arc, raw_bytes)
                bundled_refs[rid] = {
                    'ref_id': rid,
                    'name': display_name,
                    'archive_path': arc,
                }

            for turn in session_turns:
                tid = str(turn.get('id') or '')
                if tid not in turn_ids_used or turn.get('results_deleted'):
                    continue
                turn_copy = json.loads(json.dumps(turn))
                out_files: dict[str, str] = {}
                for img in turn.get('images') or []:
                    if img.get('status') != 'success' or not img.get(
                        'filename'
                    ):
                        continue
                    iid = str(img.get('id') or '')
                    try:
                        img_path = self.storage.resolve_output_path_sync(
                            session_id, tid, iid
                        )
                    except FreeStudioError:
                        continue
                    arc = f'assets/outputs/{tid}/{iid}.png'
                    zf.writestr(arc, img_path.read_bytes())
                    out_files[iid] = arc
                turn_copy['_archive_outputs'] = out_files
                bundled_turns.append(turn_copy)

            project_payload = {
                'format': _PROJECT_FORMAT,
                'version': 1,
                'title': canvas.get('title') or '画布项目',
                'viewport': canvas.get('viewport')
                or {'x': 0, 'y': 0, 'zoom': 1},
                'nodes': canvas.get('nodes') or [],
                'edges': canvas.get('edges') or [],
                'references': bundled_refs,
                'turns': bundled_turns,
            }
            manifest = {
                'format': _PROJECT_FORMAT,
                'version': 1,
                'exported_at': now_iso(),
                'title': project_payload['title'],
                'node_count': len(project_payload['nodes']),
                'edge_count': len(project_payload['edges']),
                'ref_count': len(bundled_refs),
                'turn_count': len(bundled_turns),
            }
            zf.writestr(
                'manifest.json',
                json.dumps(manifest, ensure_ascii=False, indent=2),
            )
            zf.writestr(
                'project.json',
                json.dumps(project_payload, ensure_ascii=False, indent=2),
            )

        filename = f'{canvas_id}.zip'
        return filename, buf.getvalue()

    def import_canvas_zip_sync(self, raw_bytes: bytes) -> dict[str, Any]:
        if not raw_bytes:
            raise FreeStudioError(
                'empty_archive', '导入文件为空', status_code=400
            )
        if len(raw_bytes) > _MAX_ZIP_UPLOAD_BYTES:
            raise FreeStudioError(
                'archive_too_large',
                '项目 ZIP 文件超过 120MB 上限',
                status_code=413,
            )

        # Support direct JSON project import as well as ZIP bundle
        if raw_bytes.lstrip().startswith(b'{'):
            try:
                project = json.loads(raw_bytes.decode('utf-8'))
            except (UnicodeDecodeError, ValueError) as exc:
                raise FreeStudioError(
                    'invalid_project_json',
                    f'项目 JSON 解析失败: {exc}',
                    status_code=400,
                ) from exc
            return self._restore_project_payload(project, {})

        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
                infos = zf.infolist()
                if len(infos) > _MAX_ZIP_ENTRIES:
                    raise FreeStudioError(
                        'invalid_project_archive',
                        f'压缩包内文件过多（超过 {_MAX_ZIP_ENTRIES} 个）',
                        status_code=400,
                    )
                total_uncompressed = 0
                entries: dict[str, bytes] = {}
                for info in infos:
                    if info.is_dir():
                        continue
                    posix = _safe_zip_member(info.filename)
                    total_uncompressed += info.file_size
                    if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                        raise FreeStudioError(
                            'archive_too_large',
                            '压缩包解压体积超过 250MB 安全限制',
                            status_code=413,
                        )
                    entries[posix.as_posix()] = zf.read(info.filename)
        except zipfile.BadZipFile as exc:
            raise FreeStudioError(
                'invalid_project_archive',
                f'无效的 ZIP 项目包: {exc}',
                status_code=400,
            ) from exc

        raw_project = entries.get('project.json')
        if raw_project is None:
            raise FreeStudioError(
                'invalid_project_archive',
                'ZIP 缺少 project.json',
                status_code=400,
            )
        try:
            project = json.loads(raw_project.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as exc:
            raise FreeStudioError(
                'invalid_project_archive',
                f'project.json 格式错误: {exc}',
                status_code=400,
            ) from exc
        return self._restore_project_payload(project, entries)

    def _restore_project_payload(
        self, project: Any, entries: dict[str, bytes]
    ) -> dict[str, Any]:
        if not isinstance(project, dict) or not isinstance(
            project.get('nodes'), list
        ):
            raise FreeStudioError(
                'invalid_project_archive',
                'project.json 缺少有效的 nodes 列表',
                status_code=400,
            )
        title = str(project.get('title') or '导入画布项目').strip()[:100]
        ref_id_map: dict[str, str] = {}
        refs_meta = project.get('references')
        if isinstance(refs_meta, dict):
            for old_rid, info in refs_meta.items():
                if not isinstance(info, dict):
                    continue
                arc = str(info.get('archive_path') or '')
                if arc and arc in entries:
                    saved = self.storage.save_reference_sync(
                        filename=str(info.get('name') or f'{old_rid}.png'),
                        raw_bytes=entries[arc],
                    )
                    ref_id_map[str(old_rid)] = str(saved['ref_id'])

        # Restore bundled historical turns into a new linked session if outputs exist
        turn_id_map: dict[str, str] = {}
        image_id_map: dict[str, str] = {}
        restored_session_id: str | None = None
        for turn in project.get('turns') or []:
            if not isinstance(turn, dict):
                continue
            out_map = turn.get('_archive_outputs')
            if not isinstance(out_map, dict) or not out_map:
                continue
            success_imgs = [
                im
                for im in (turn.get('images') or [])
                if isinstance(im, dict)
                and str(im.get('id') or '') in out_map
                and out_map[str(im['id'])] in entries
            ]
            if not success_imgs:
                continue
            mapped_refs = []
            for r in turn.get('references') or []:
                if not isinstance(r, dict):
                    continue
                old_r = str(r.get('ref_id') or '')
                new_r = ref_id_map.get(old_r)
                if new_r:
                    mapped_refs.append({
                        'ref_id': new_r,
                        'usage': normalize_reference_usage(r.get('usage')),
                        'name': str(r.get('name') or ''),
                    })
            sess, created_turn = self.storage.create_or_append_turn_sync(
                session_id=restored_session_id,
                title=f'{title}（导入）',
                prompt=str(turn.get('prompt') or '导入画布节点'),
                effective_prompt=str(
                    turn.get('effective_prompt') or turn.get('prompt') or ''
                ),
                model=str(turn.get('model') or 'imported'),
                provider=str(turn.get('provider') or ''),
                mode='edit' if mapped_refs else 'generate',
                output_size=str(turn.get('output_size') or '2k'),
                aspect_ratio=str(turn.get('aspect_ratio') or ''),
                resolved_aspect_ratio=str(
                    turn.get('resolved_aspect_ratio') or ''
                ),
                target_pixels=None,
                count=len(success_imgs),
                references=mapped_refs,
                reference_strengths=normalize_reference_strengths(
                    turn.get('reference_strengths')
                ),
            )
            restored_session_id = str(sess['id'])
            old_tid = str(turn.get('id') or '')
            new_tid = str(created_turn['id'])
            turn_id_map[old_tid] = new_tid
            for old_im, new_im in zip(
                success_imgs, created_turn['images'], strict=True
            ):
                raw_img = entries[out_map[str(old_im['id'])]]
                self.storage.record_image_success_sync(
                    restored_session_id, new_tid, str(new_im['id']), raw_img
                )
                image_id_map[str(old_im['id'])] = str(new_im['id'])

        # Remap node IDs/references safely
        existing_ref_ids = (
            {str(r.get('ref_id')) for r in self.storage.list_references_sync()}
            if not entries
            else set()
        )
        node_id_map: dict[str, str] = {}
        remapped_nodes: list[dict[str, Any]] = []
        for idx, raw_node in enumerate(project['nodes']):
            if not isinstance(raw_node, dict):
                continue
            old_nid = str(raw_node.get('id') or f'n_{idx}')
            new_nid = f'nd_{uuid.uuid4().hex[:10]}'
            node_id_map[old_nid] = new_nid
            copy_node = dict(raw_node)
            copy_node['id'] = new_nid
            if copy_node.get('ref_id'):
                old_r = str(copy_node['ref_id'])
                copy_node['ref_id'] = ref_id_map.get(
                    old_r, old_r if old_r in existing_ref_ids else None
                )
            if copy_node.get('source_ref_id'):
                old_sr = str(copy_node['source_ref_id'])
                copy_node['source_ref_id'] = ref_id_map.get(
                    old_sr, old_sr if old_sr in existing_ref_ids else None
                )
            if copy_node.get('turn_id'):
                copy_node['turn_id'] = turn_id_map.get(
                    str(copy_node['turn_id'])
                )
            if copy_node.get('image_id'):
                copy_node['image_id'] = image_id_map.get(
                    str(copy_node['image_id'])
                )
            meta = copy_node.get('metadata')
            if isinstance(meta, dict) and meta.get('mask_ref_id'):
                old_mr = str(meta['mask_ref_id'])
                mapped_mask = ref_id_map.get(
                    old_mr, old_mr if old_mr in existing_ref_ids else None
                )
                copy_node['metadata'] = {**meta, 'mask_ref_id': mapped_mask}
            remapped_nodes.append(copy_node)

        remapped_edges: list[dict[str, Any]] = []
        for raw_edge in project.get('edges') or []:
            if not isinstance(raw_edge, dict):
                continue
            nsrc = node_id_map.get(str(raw_edge.get('source') or ''))
            ntgt = node_id_map.get(str(raw_edge.get('target') or ''))
            if nsrc and ntgt:
                remapped_edges.append({
                    **raw_edge,
                    'id': f'ed_{uuid.uuid4().hex[:10]}',
                    'source': nsrc,
                    'target': ntgt,
                })

        return self.create_canvas_sync(
            title=title,
            session_id=restored_session_id,
            nodes=remapped_nodes,
            edges=remapped_edges,
            viewport=project.get('viewport'),
        )
