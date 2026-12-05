"""Verified 2026-11 live Qianniu all_sucai spec, selectors, and naming rules.

Live observations from real store verification (2026-11):
1. Official 3:4 slot hint (「3:4主图 ⓘ」):
   ``图片要求：宽高比为3:4，推荐尺寸1440x1920；至多可上传5张。``
   Official 1:1 slot hint (「1:1主图 ⓘ」):
   ``比例为1:1，推荐尺寸1440x1440；至多可上传5张。``
   Workbench generation targets align to ``1440x1920`` (3:4) and
   ``1440x1440`` (1:1); platform minimum acceptable dimensions remain
   ``750x1000`` (3:4) and ``750x750`` (1:1) for legacy/upload compatibility.
2. Upload material modal verbatim rules:
   - ``确保主体清晰不变形，不过度P图``
   - ``素材格式：1440px*1440px 或 1440px*1920px, jpg/jpeg/png``
   - ``支持 JPG/BMP/GIF/HEIC/PNG/JPEG/WEBP，文件大小不超过20MB，尺寸不小于200px``
   - Prefix classification: ``1_xxx`` main, ``2_xxx`` white-bg,
     ``3_xxx`` transparent, ``4_xxx`` scene, ``5_xxx`` lifestyle.
     Generated filenames should use ``1_<itemId>_<n>.jpg``.
3. Picker modal hard rule: ``比例为3:4，图片大小不超过20MB``.
4. Slotting != persistence (``落位 ≠ 生效``): uploading/selecting into ``td[3]``
   only mutates form state and is lost on page refresh unless inline ``发布``
   and ``提交主图修改 -> 确定`` are confirmed. Callers must park at
   ``PENDING_PUBLISH`` until publish + full-page reload readback passes.
5. Verified selectors:
   - Container: ``#icestarkNode``
   - Rows: ``#icestarkNode table tbody tr``
   - ``td[1]`` title + ``ID:xxx``; ``td[2]`` 1:1 ``img.image-item``;
     ``td[3]`` 3:4 slot (``.image-empty`` when empty, ``img.image-item`` with
     ``naturalWidth``/``naturalHeight`` 3:4 when filled); ``td[4]`` ``发布``.
6. Real picker iframe URL:
   ``https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index?type=pic&...``
   (differs from upstream docs naming ``sucai.wangpu.taobao.com``).
7. Selection interaction: must click the image card body itself (clicking
   filename text does not select); confirm button becomes ``确定（1）``.
8. Slot ordering: up to 5 slots per item; slot index ``i`` in 3:4 aligns with
   slot index ``i`` in 1:1.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

DEFAULT_MANUAL_UPLOAD_URL = (
    'https://myseller.taobao.com/home.htm/SellManage/all_sucai'
    '?current=1&pageSize=20'
)
VERIFIED_ALL_SUCAI_ROUTE = 'qianniu_all_sucai_v1'
VERIFIED_SELECTOR_IFRAME_ORIGIN = 'https://market.m.taobao.com'
VERIFIED_SELECTOR_IFRAME_PATH = '/app/crs-qn/sucai-selector-ng/'
VERIFIED_SELECTOR_IFRAME_INDEX_PATH = '/app/crs-qn/sucai-selector-ng/index'
# Upstream docs previously named sucai.wangpu.taobao.com; live verification on
# 2026-11 proved the picker iframe actually loads from market.m.taobao.com.
LEGACY_UPSTREAM_IFRAME_HOST = 'sucai.wangpu.taobao.com'

# 1440x1920 / 1440x1440 是 2026-11 真店页面实测推荐值；
# 750x1000 是平台最低可接受规格，保留供存量候选与审核下限校验使用。
VERIFIED_RECOMMENDED_3_4_WIDTH = 1440
VERIFIED_RECOMMENDED_3_4_HEIGHT = 1920
VERIFIED_RECOMMENDED_1_1_SIZE = 1440
MIN_ACCEPTABLE_3_4_WIDTH = 750
MIN_ACCEPTABLE_3_4_HEIGHT = 1000
MIN_ACCEPTABLE_1_1_SIZE = 750

# 历史兼容别名（750x1000 / 800x800），仍由 app.main_3_4 对外导出。
# 两个工作台的生成目标使用 VERIFIED_RECOMMENDED_*，下限使用 MIN_ACCEPTABLE_*。
RECOMMENDED_3_4_WIDTH = MIN_ACCEPTABLE_3_4_WIDTH
RECOMMENDED_3_4_HEIGHT = MIN_ACCEPTABLE_3_4_HEIGHT
RECOMMENDED_1_1_SIZE = 800
MAX_MAIN_3_4_SLOTS = 5
VERIFIED_MODAL_MAX_BYTES = 20 * 1024 * 1024  # 20 MB stated in picker modal
MODAL_MIN_SIDE_PX = 200

UPLOAD_PREFIX_MAIN = '1_'
UPLOAD_PREFIX_MAP: dict[str, str] = {
    'main': '1_',
    'white_bg': '2_',
    'transparent': '3_',
    'scene': '4_',
    'lifestyle': '5_',
}


@dataclass(frozen=True)
class AllSucaiRouteSpec:
    """Verified 2026-11 Qianniu ``all_sucai`` selectors and limits."""

    route_id: str = VERIFIED_ALL_SUCAI_ROUTE
    page_url: str = DEFAULT_MANUAL_UPLOAD_URL
    container_selector: str = '#icestarkNode'
    row_selector: str = '#icestarkNode table tbody tr'
    item_cell_index: int = 1
    main_1_1_cell_index: int = 2
    main_3_4_cell_index: int = 3
    action_cell_index: int = 4
    empty_slot_selector: str = 'td[3] .image-empty'
    filled_image_selector: str = 'td[3] img.image-item'
    publish_action_text: str = '发布'
    selector_iframe_origin: str = VERIFIED_SELECTOR_IFRAME_ORIGIN
    selector_iframe_path: str = VERIFIED_SELECTOR_IFRAME_PATH
    selector_iframe_index_path: str = VERIFIED_SELECTOR_IFRAME_INDEX_PATH
    legacy_upstream_iframe_host: str = LEGACY_UPSTREAM_IFRAME_HOST
    recommended_width: int = VERIFIED_RECOMMENDED_3_4_WIDTH
    recommended_height: int = VERIFIED_RECOMMENDED_3_4_HEIGHT
    recommended_1_1_size: int = VERIFIED_RECOMMENDED_1_1_SIZE
    min_width: int = MIN_ACCEPTABLE_3_4_WIDTH
    min_height: int = MIN_ACCEPTABLE_3_4_HEIGHT
    min_1_1_size: int = MIN_ACCEPTABLE_1_1_SIZE
    max_slots: int = MAX_MAIN_3_4_SLOTS
    modal_max_bytes: int = VERIFIED_MODAL_MAX_BYTES
    require_card_body_click: bool = True


ALL_SUCAI_ROUTE_SPEC = AllSucaiRouteSpec()


def candidate_filename(
    item_id: str,
    slot_index: int = 1,
    ext: str = 'jpg',
    *,
    target_aspect: str = '3:4',
) -> str:
    """Format a candidate filename with the main-image prefix and slot."""
    if not 1 <= slot_index <= MAX_MAIN_3_4_SLOTS:
        raise ValueError(
            f'slot_index must be between 1 and {MAX_MAIN_3_4_SLOTS}'
        )
    safe_item = re.sub(r'[^A-Za-z0-9_-]', '_', item_id.strip()) or 'item'
    clean_ext = ext.lstrip('.').lower() or 'jpg'
    suffix = '_1x1' if target_aspect == '1:1' else ''
    return f'{UPLOAD_PREFIX_MAIN}{safe_item}_{slot_index}{suffix}.{clean_ext}'
