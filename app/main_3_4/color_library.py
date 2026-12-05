"""Multi-color reference-image queues with round-robin draw (from OneMix).

Matches a color description to a color library, then draws 1-2 reference
images per queue in round-robin order. JSON persistence with atomic writes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import random
import re
import tempfile
import threading
import time
from typing import Any

SUPPORTED_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp'}

COLOR_SYNONYMS: dict[str, list[str]] = {
    '黑': ['黑', '炭黑', '碳黑', '墨黑', '黑灰', '深黑', '纯黑', '暗黑', 'black', 'charcoal'],
    '白': ['白', '纯白', '米白', '奶白', '象牙白', '亮白', '洁白', '雪白', 'white', 'ivory', 'cream'],
    '灰': ['灰', '花灰', '浅灰', '深灰', '麻灰', '银灰', '铁灰', '中灰', 'gray', 'grey'],
    '红': ['红', '大红', '酒红', '玫红', '西瓜红', '橘红', '朱红', 'red', 'crimson', 'ruby'],
    '粉': ['粉', '浅粉', '肉粉', '裸粉', '粉红', '藕粉', 'pink', 'rose', 'blush'],
    '蓝': ['蓝', '藏青', '深蓝', '浅蓝', '天蓝', '牛仔蓝', '雾霾蓝', '宝蓝', '海蓝', 'blue', 'navy'],
    '黄': ['黄', '明黄', '姜黄', '浅黄', '土黄', '鹅黄', 'yellow', 'mustard'],
    '绿': ['绿', '军绿', '墨绿', '翠绿', '浅绿', '薄荷绿', '橄榄绿', '牛油果绿', 'green', 'olive'],
    '咖': ['咖', '卡其', '驼色', '咖啡', '棕色', '深棕', '浅棕', '焦糖', '巧克力', '茶色', 'brown', 'khaki', 'camel', 'coffee', 'tan'],
    '紫': ['紫', '深紫', '浅紫', '香芋紫', '紫罗兰', 'purple', 'violet', 'lavender'],
    '橙': ['橙', '桔色', '橘色', '暖橙', 'orange'],
}


class ColorQueue:
    """One color family's ordered reference-image queue."""

    def __init__(
        self,
        color_id: str,
        name: str,
        folder: str = '',
        images: list[str] | None = None,
        current_index: int = 0,
    ):
        self.color_id = color_id
        self.name = (name or '').strip()
        self.folder = (folder or '').strip()
        self.images: list[str] = [str(x).replace('\\', '/') for x in (images or [])]
        self.current_index = current_index

    def add_image(self, img_path: str):
        p = str(Path(img_path).resolve()).replace('\\', '/')
        if p not in self.images and Path(p).exists():
            self.images.append(p)

    def remove_image(self, img_path: str):
        target = str(Path(img_path).resolve()).replace('\\', '/')
        target_raw = str(img_path).replace('\\', '/')
        to_remove = []
        for x in self.images:
            x_norm = str(Path(x).resolve()).replace('\\', '/')
            x_raw = str(x).replace('\\', '/')
            if x_norm == target or x_raw in (target_raw, target):
                to_remove.append(x)
        for item in to_remove:
            self.images.remove(item)
        if self.current_index >= len(self.images):
            self.current_index = 0

    def scan_folder(self, folder_path: str | None = None) -> int:
        target = Path(folder_path or self.folder)
        if not target.exists() or not target.is_dir():
            return 0
        self.folder = str(target.resolve()).replace('\\', '/')
        new_imgs = []
        for item in target.rglob('*'):
            if item.is_file() and item.suffix.lower() in SUPPORTED_EXTS:
                if any(x in item.parts for x in ['AI生成', '新买家秀', 'AI买家秀', '.git']):
                    continue
                new_imgs.append(str(item.resolve()).replace('\\', '/'))
        self.images = sorted(new_imgs)
        self.current_index = 0
        return len(self.images)

    def draw(self, count: int = 1) -> list[str]:
        valid_images = [img for img in self.images if Path(img).exists()]
        if not valid_images:
            return []
        count = max(1, min(count, len(valid_images)))
        picked = []
        n = len(valid_images)
        for _ in range(count):
            idx = self.current_index % n
            picked.append(valid_images[idx])
            self.current_index = (self.current_index + 1) % n
        return picked

    def to_dict(self) -> dict[str, Any]:
        real_images = [img for img in self.images if Path(img).exists()]
        return {
            'id': self.color_id,
            'name': self.name,
            'folder': self.folder,
            # Keep temporarily offline NAS/removable-drive paths in the saved
            # configuration; draw() still filters them at selection time.
            'images': list(self.images),
            'current_index': self.current_index,
            'count': len(real_images),
        }


class ColorManager:
    """Registry of color queues plus smart matching and drawing."""

    def __init__(self, config_file: str | Path, *, initialize_missing: bool = True):
        self.config_file = Path(config_file)
        self._lock = threading.RLock()
        self.queues: dict[str, ColorQueue] = {}
        self.draw_count_default = 1
        self.fallback_strategy = 'random'
        self.load(initialize_missing=initialize_missing)

    def load(self, *, initialize_missing: bool = True):
        with self._lock:
            if self.config_file.exists():
                try:
                    data = json.loads(self.config_file.read_text(encoding='utf-8'))
                    self.draw_count_default = data.get('draw_count_default', 1)
                    self.fallback_strategy = data.get('fallback_strategy', 'random')
                    for c_data in data.get('colors', []):
                        cq = ColorQueue(
                            color_id=c_data.get('id', f"c_{c_data.get('name')}"),
                            name=c_data.get('name', '未命名'),
                            folder=c_data.get('folder', ''),
                            images=c_data.get('images', []),
                            current_index=c_data.get('current_index', 0),
                        )
                        self.queues[cq.color_id] = cq
                    return
                except (OSError, ValueError) as exc:
                    raise ValueError(
                        f'颜色图库配置已损坏，未覆盖原文件: {self.config_file}'
                    ) from exc
            if initialize_missing:
                self._init_defaults()

    def _init_defaults(self):
        self.queues = {}
        self.add_color_queue('color_black', '黑色')
        self.add_color_queue('color_white', '白色')
        self.add_color_queue('color_gray', '灰色')
        self.save()

    def save(self):
        with self._lock:
            data = {
                'draw_count_default': self.draw_count_default,
                'fallback_strategy': self.fallback_strategy,
                'colors': [cq.to_dict() for cq in self.queues.values()],
            }
            parent_dir = self.config_file.parent
            parent_dir.mkdir(parents=True, exist_ok=True)
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    'w',
                    dir=str(parent_dir),
                    delete=False,
                    encoding='utf-8',
                    suffix='.tmp',
                ) as tf:
                    json.dump(data, tf, ensure_ascii=False, indent=2)
                    tf.flush()
                    os.fsync(tf.fileno())
                    temp_path = tf.name
                os.replace(temp_path, str(self.config_file))
            except Exception:
                if temp_path is not None:
                    try:
                        os.unlink(temp_path)
                    except OSError:
                        pass
                raise

    def add_color_queue(
        self,
        color_id: str = '',
        name: str = '',
        folder: str = '',
        images: list[str] | None = None,
    ) -> ColorQueue:
        with self._lock:
            if not color_id and not name:
                color_id = f'c_{int(time.time() * 1000)}'
                color_name = '未命名色系'
            elif not name:
                color_name = color_id
                color_id = f'c_{int(time.time() * 1000)}'
            elif not color_id:
                color_name = name
                color_id = f'c_{int(time.time() * 1000)}'
            else:
                color_name = name
            cq = ColorQueue(
                color_id=color_id, name=color_name, folder=folder, images=images or []
            )
            if folder:
                cq.scan_folder(folder)
            self.queues[color_id] = cq
            self.save()
            return cq

    def remove_color_queue(self, color_id: str) -> bool:
        with self._lock:
            if color_id in self.queues:
                del self.queues[color_id]
                self.save()
                return True
            return False

    def delete_color_queue(self, color_id: str) -> bool:
        return self.remove_color_queue(color_id)

    def scan_folder_for_color(self, color_id: str, folder_path: str):
        with self._lock:
            queue = self.queues.get(color_id)
            if queue:
                queue.folder = folder_path.strip()
                queue.scan_folder(folder_path)
                self.save()
                return queue
            return None

    def add_image_to_queue(self, color_id: str, image_path: str) -> bool:
        with self._lock:
            q = self.queues.get(color_id)
            if q:
                q.add_image(image_path)
                self.save()
                return True
            return False

    def remove_image_from_queue(self, color_id: str, image_path: str) -> bool:
        with self._lock:
            q = self.queues.get(color_id)
            if q:
                q.remove_image(image_path)
                self.save()
                return True
            return False

    def get_color_queue(self, color_id: str) -> ColorQueue | None:
        with self._lock:
            return self.queues.get(color_id)

    def match_color_queue(
        self, detected_text: str
    ) -> tuple[ColorQueue | None, bool, str]:
        """Return (queue, is_fallback, decision_reason)."""
        with self._lock:
            if not self.queues:
                return None, False, '未配置任何商品颜色库'

            available_queues = [q for q in self.queues.values() if q.images]
            if not available_queues:
                first_q = next(iter(self.queues.values()))
                return first_q, False, '已配置色系但均未上传参考图'

            raw_text = (detected_text or '').strip()
            clean_text = re.sub(
                r'(?:非|无|不含|除|不是|没有)\s*[一-龥a-zA-Z0-9_\-]{1,8}', ' ', raw_text
            )
            clean_text = re.sub(
                r'\b(?:not|non|no|without)\s+[a-zA-Z0-9_\-]+\b',
                ' ',
                clean_text,
                flags=re.IGNORECASE,
            )
            norm_text = clean_text.lower()

            matched_candidates = []
            for q in available_queues:
                q_name = q.name.strip().lower()
                q_hits = []
                if q_name:
                    if q_name.isascii():
                        for m_name in re.finditer(
                            r'\b' + re.escape(q_name) + r'\b', norm_text
                        ):
                            q_hits.append((m_name.start(), len(q_name), True, q_name))
                    else:
                        start_pos = 0
                        while True:
                            idx_name = norm_text.find(q_name, start_pos)
                            if idx_name == -1:
                                break
                            q_hits.append((idx_name, len(q_name), True, q_name))
                            start_pos = idx_name + 1

                for base_color, synonyms in COLOR_SYNONYMS.items():
                    if base_color in q_name or any(s in q_name for s in synonyms):
                        for syn in synonyms:
                            syn_lower = syn.lower()
                            if syn_lower.isascii():
                                for m_syn in re.finditer(
                                    r'\b' + re.escape(syn_lower) + r'\b', norm_text
                                ):
                                    q_hits.append(
                                        (m_syn.start(), len(syn_lower), False, syn_lower)
                                    )
                            else:
                                start_pos = 0
                                while True:
                                    s_idx = norm_text.find(syn_lower, start_pos)
                                    if s_idx == -1:
                                        break
                                    q_hits.append((s_idx, len(syn_lower), False, syn_lower))
                                    start_pos = s_idx + 1

                if q_hits:
                    best_q_hit = min(q_hits, key=lambda h: (h[0], -h[1], 0 if h[2] else 1))
                    matched_candidates.append(
                        (best_q_hit[0], -best_q_hit[1], 0 if best_q_hit[2] else 1, q, best_q_hit[3])
                    )

            if matched_candidates:
                matched_candidates.sort(key=lambda x: (x[0], x[1], x[2]))
                best = matched_candidates[0]
                best_q = best[3]
                best_hit = best[4]
                return best_q, False, f'精确优先命中主色 [{best_q.name}] (匹配词: {best_hit})'

            if self.fallback_strategy == 'first':
                chosen_q = available_queues[0]
                fallback_label = '首个可用'
            else:
                chosen_q = random.choice(available_queues)
                fallback_label = '随机'
            available_names = [q.name for q in available_queues]
            reason = (
                f'原图反推颜色 [{raw_text[:30]}] 未在当前色系 {available_names} 中找到，'
                f'自动{fallback_label}抽取色系 [{chosen_q.name}]'
            )
            return chosen_q, True, reason

    def draw_reference_images(
        self, detected_text: str = '', count: int | None = None
    ) -> dict[str, Any]:
        with self._lock:
            if count is None:
                count = self.draw_count_default
            queue, is_fallback, reason = self.match_color_queue(detected_text)
            if not queue or not queue.images:
                return {
                    'ok': False,
                    'msg': f'未能获取有效参考图: {reason}',
                    'color_name': queue.name if queue else '未知',
                    'matched_color_name': queue.name if queue else '未知',
                    'is_fallback': is_fallback,
                    'images': [],
                    'selected_images': [],
                    'reason': reason,
                    'decision_reason': reason,
                }
            drawn_images = queue.draw(count=count)
            self.save()
            return {
                'ok': True,
                'color_name': queue.name,
                'matched_color_name': queue.name,
                'color_id': queue.color_id,
                'is_fallback': is_fallback,
                'reason': reason,
                'decision_reason': reason,
                'images': drawn_images,
                'selected_images': drawn_images,
                'current_index': queue.current_index,
                'total_in_queue': len(queue.images),
            }

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            c_list = [cq.to_dict() for cq in self.queues.values()]
            return {
                'draw_count_default': self.draw_count_default,
                'fallback_strategy': self.fallback_strategy,
                'colors': c_list,
                'queues': c_list,
            }
