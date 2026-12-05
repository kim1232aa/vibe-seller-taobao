"""Structured product-profile extraction prompt and JSON parser (from OneMix)."""

from __future__ import annotations

import json
import re
from typing import Any

KEY_INFO_EXTRACTION_PROMPT = """\
### 角色设定
你是一个专业的电商商品分析师和视觉策划师。你的任务是从【商品文本信息】中提取**极其详细**的商品信息，这些信息将用于后续的AI背景生成。
### 任务要求
请严格按照以下JSON格式输出，提取的信息越详细越好：
{
  "商品基础身份": {
    "品牌": "提取品牌名称",
    "商品全称": "提取完整商品名称",
    "商品品类": "提取核心品类，如'智能手机'、'全价猫粮'、'S925银手链'",
    "型号/系列": "提取具体型号或系列名称"
  },
  "核心规格参数": {
    "尺寸规格": "提取所有尺寸信息（长宽高、直径、手围等）",
    "重量": "提取重量信息",
    "颜色": "提取所有提到的颜色",
    "材质成分": "提取详细材质，如'S925银'、'95%棉+5%氨纶'、'鸡肉粉'",
    "包装形式": "提取包装描述，如'袋装'、'盒装'、'瓶装'"
  },
  "视觉特征描述": {
    "整体形状": "描述商品的整体轮廓和形状",
    "表面质感": "描述表面触感和视觉质感，如'磨砂'、'镜面'、'哑光'、'颗粒感'",
    "光泽度": "描述反光特性，如'高反光'、'漫反射'、'无光泽'",
    "纹理细节": "描述表面纹理，如'编织纹'、'拉丝'、'颗粒感'",
    "透明度": "如适用，描述透明度，如'透明'、'半透明'、'不透明'"
  },
  "使用场景联想": {
    "主要使用场景": "根据商品类型推断主要使用场景",
    "次要使用场景": "推断其他可能的使用场景",
    "目标用户画像": "推断目标用户特征（年龄、性别、生活方式等）",
    "情感联想": "商品可能引发的情感，如'温馨'、'科技感'、'奢华'、'自然'"
  },
  "摆放与展示建议": {
    "推荐摆放姿态": "推断最适合的展示姿态，如'直立'、'平铺'、'悬挂'、'斜放'",
    "推荐拍摄视角": "推断最佳拍摄角度，如'平视'、'45度俯视'、'正俯拍'、'微仰视'",
    "推荐光影风格": "根据材质推断适合的光影，如'硬光突出质感'、'柔光营造温馨'、'逆光勾勒轮廓'"
  },
  "风格与调性": {
    "设计风格": "提取或推断设计风格，如'极简'、'复古'、'国潮'、'科技感'",
    "色彩调性": "描述整体色彩氛围，如'清新'、'沉稳'、'活泼'、'高级灰'",
    "品牌调性关键词": "提取3-5个关键词描述品牌调性"
  }
}

【提取原则】
1. 不要遗漏任何细节，即使看起来不重要。
2. 如果文本中没有明确提到某项，请根据商品类型进行合理推断，并在值中注明"（推断）"。
3. 提取的信息将用于AI创意生成，请尽量提供丰富的描述性词汇。
"""

OCR_TEXT_PROMPT = (
    '请对图片中的所有印刷体、手写体文字进行 OCR，按阅读顺序输出纯文本。'
    '不要解释，不要加引号，不要 Markdown。'
)

COMPETITOR_SUMMARY_PROMPT = (
    '你是电商视觉分析师。请根据商品图，用中文归纳：背景与场景、主色调、构图、'
    '卖点文案风格、装饰元素。输出一段可直接用于「文生图/商品图生成」提示词的文字描述，'
    '要求保留商品类别与大致展示角度，但不要出现具体品牌商标名称。纯文本输出。'
)


def build_key_info_extraction_prompt(text: str) -> str:
    return (
        f'{KEY_INFO_EXTRACTION_PROMPT}\n\n'
        '请阅读下面的商品文本并执行提取：\n\n'
        '【商品文本信息】\n'
        f'{text}\n\n'
        '仅输出 JSON 对象，不要输出任何解释。'
    )


def parse_key_info_json(raw: str) -> dict[str, Any] | None:
    """Parse the model reply into a dict; tolerate ```json fences and prose."""
    if not raw:
        return None
    text = raw.strip()
    candidates = [text]
    fenced = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, re.DOTALL)
    if fenced:
        candidates.append(fenced.group(1))
    brace = re.search(r'(\{.*\})', text, re.DOTALL)
    if brace:
        candidates.append(brace.group(1))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None
