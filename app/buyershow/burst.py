from __future__ import annotations

from asyncio import to_thread
from collections.abc import Awaitable, Callable
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PIL import Image, ImageOps

from app.buyershow.gateway import BuyerShowError

SCENE_ASSET_RULE = (
    '\n【素材用途】仅生成商家自制的商品场景素材，不冒充消费者或客服，'
    '不生成评价、评分、用户身份、订单、聊天记录或购买见证。'
    '参考图中的这些信息一律忽略，不要复刻。'
)

BURST_SHOTS = (
    '斜俯拍平铺，展示商品与已有配件的排列，不凭空增加商品数量',
    '较低角度的整体展示，有真实包装时可同框，不虚构包装文字',
    '近距离拍摄材质、边缘与工艺细节，不改变商品设计',
    '侧面三分之四视角，改变机位照出立体轮廓并保持环境一致',
)


def validate_burst(enabled: bool, mode: str, engine: str, ratio: str) -> None:
    if enabled and (mode, engine, ratio) != ('single', 'gateway', '9:16'):
        raise BuyerShowError(
            'invalid_request', '连拍仅支持普通网关单图 9:16', status_code=400
        )


async def generate_burst_frames(
    primary: bytes,
    generate: Callable[..., Awaitable[tuple[bytes, str]]],
    kwargs: dict[str, Any],
    stop_checker: Callable[[], bool],
) -> list[bytes]:
    with TemporaryDirectory(prefix='buyershow_scene_') as tmp:
        anchor = Path(tmp) / 'scene.png'
        await to_thread(_save_anchor, anchor, primary)
        frames = []
        for index, shot in enumerate(BURST_SHOTS, 1):
            if stop_checker():
                raise BuyerShowError(
                    'cancelled', '任务已被用户手动停止', status_code=499
                )
            image, _ = await generate(**{
                **kwargs,
                'prompt': (
                    f'{kwargs["prompt"]}\n【本次只生成连拍镜头 {index}】{shot}。'
                    '这条机位指令覆盖原场景提示中的构图与机位。第一张参考图是首张场景成图，'
                    '保持其房间、陈设、光照及色调一致；其余参考图用来严格保留商品外观。'
                    '不要拼图，也不要原样复制首张。' + SCENE_ASSET_RULE
                ),
                'reference_paths': [anchor, *kwargs['reference_paths']],
            })
            frames.append(image)
    return frames


def _save_anchor(path: Path, data: bytes) -> None:
    with Image.open(io.BytesIO(data)) as source:
        ImageOps.exif_transpose(source).convert('RGB').save(path, format='PNG')
