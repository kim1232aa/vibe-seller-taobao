"""Hand-checked two-shot contracts for offline reverse/migration tests."""

from __future__ import annotations

BASE_FIELDS = (
    '主要语言 视频比例 视频类型 内容类型 视频风格 使用环境 视频总时长 '
    '人物构成 角色1特征 其他角色特征 整体基调 讲话方式 语速 情绪变化 '
    '画面色调 光线风格 拍摄质感 背景音乐 人声方式 环境声 音效'
).split()
SENTENCE_COLUMNS = (
    '句子编号 开始时间 结束时间 持续时间 对应镜头编号 声音事件编号 '
    '声音类型 说话人/声音来源 声音ID 语言识别 原始台词 中文翻译 '
    '台词功能 营销结构标签 说话方式 声音情绪 情绪强度 语速节奏 '
    '停顿与重音 对应画面主体 对应动作状态 口播关键词 声音连续性备注'
).split()
SHOT_COLUMNS = (
    '镜头编号 开始时间 结束时间 持续时间 场景编号 场景标题 镜头标题 '
    '画面详细描述 地点与环境 人物描述 情绪状态 动作与走位 产品描述 '
    '屏幕文字与图形 对应句子编号'
).split()
SCRIPT_COLUMNS = (
    '镜头编号 来源镜头 来源句子 镜头核心内容 起始状态 动作过程 结束状态 '
    '场景与环境 人物 情绪变化 产品状态 口型是否可见提示 讲话模式提示 '
    '景别与角度 运镜 画面构图 光线与色彩 背景音乐 音效 环境声 '
    '转场方式 前后衔接 参考帧时间戳秒数 产品画面位置 参考帧角色分类 '
    '参考帧生图指导要求 参考帧重绘风险备注 是否必须换脸换商品'
).split()
VISUAL_COLUMNS = (
    '镜头编号 开始时间 结束时间 持续时间 来源镜头 原镜头功能 '
    '改写后镜头功能 场景与环境 人物 改写后动作 产品状态 情绪变化 '
    '景别与角度 运镜 画面构图 光线与色彩 转场方式 前后衔接 改写说明'
).split()
AUDIO_COLUMNS = (
    '镜头编号 改写后英文口播 中文翻译 声音类型 谁说话 声音身份 '
    '画内画外 是否需要口型 是否口型同步 声音营销功能 情绪 强度 '
    '语速 停顿和重音 声音连续关系'
).split()


def stage1_payload() -> dict:
    base = [
        {'分类': '基础信息', '字段': field, '内容': '无'}
        for field in BASE_FIELDS
    ]
    for row in base:
        if row['字段'] == '主要语言':
            row['内容'] = 'Spanish'
        elif row['字段'] == '视频总时长':
            row['内容'] = '6.0秒'
        elif row['字段'] == '人物构成':
            row['内容'] = '仅手部'
        elif row['字段'] == '角色1特征':
            row['内容'] = (
                '只见一名成人的双手，手部肤色偏浅，手指自然弯曲，'
                '正在拿起白色物件并将其放回桌面，未显示面部、头发、'
                '全身、服装或鞋饰，这些特征无法从画面确认。'
            )
    sentences, shots, scripts = [], [], []
    for idx, start, end, frame in (
        (1, '00:00.000', '00:03.000', '00:01.000'),
        (2, '00:03.000', '00:06.000', '00:04.000'),
    ):
        sid, shot_id = f'S{idx:02d}', f'镜头{idx}'
        sentence = dict.fromkeys(SENTENCE_COLUMNS, '无')
        sentence.update({
            '句子编号': sid,
            '开始时间': start,
            '结束时间': end,
            '持续时间': '00:03.000',
            '对应镜头编号': shot_id,
            '声音事件编号': f'A{idx:02d}',
            '声音类型': '画外音VO',
            '说话人/声音来源': '角色A',
            '声音ID': 'Voice_A',
            '语言识别': 'Spanish',
            '原始台词': 'Mira esto.',
            '中文翻译': '看看这个。',
            '情绪强度': '5',
        })
        shot = dict.fromkeys(SHOT_COLUMNS, '无')
        shot.update({
            '镜头编号': shot_id,
            '开始时间': start,
            '结束时间': end,
            '持续时间': '00:03.000',
            '场景编号': '场景1',
            '画面详细描述': '双手在白色桌面上操作物件',
            '对应句子编号': sid,
        })
        script = dict.fromkeys(SCRIPT_COLUMNS, '无')
        script.update({
            '镜头编号': shot_id,
            '来源镜头': shot_id,
            '来源句子': sid,
            '镜头核心内容': '手部展示物件',
            '参考帧时间戳秒数': frame,
            '产品画面位置': '画面中央',
            '运镜': '固定机位',
            '口型是否可见提示': '未露脸/画面外',
            '讲话模式提示': '画外音旁白',
        })
        sentences.append(sentence)
        shots.append(shot)
        scripts.append(script)
    return {
        '基础设定': base,
        '逐句脚本': sentences,
        '真实镜头': shots,
        '镜头整理': scripts,
    }


def stage2_payload() -> dict:
    visual, audio = [], []
    for idx, start, end in (
        (1, '00:00.000', '00:03.000'),
        (2, '00:03.000', '00:06.000'),
    ):
        row = dict.fromkeys(VISUAL_COLUMNS, '无')
        row.update({
            '镜头编号': f'镜头{idx}',
            '来源镜头': f'镜头{idx}',
            '开始时间': start,
            '结束时间': end,
            '持续时间': '00:03.000',
            '原镜头功能': '展示',
            '改写后镜头功能': '展示',
            '改写后动作': '手部拿起收纳盒',
            '场景与环境': '白色桌面',
            '运镜': '固定机位',
        })
        line = dict.fromkeys(AUDIO_COLUMNS, '无')
        line.update({
            '镜头编号': f'镜头{idx}',
            '改写后英文口播': '[旁白]: 看看这个收纳盒。',
            '中文翻译': '[旁白]: 看看这个收纳盒。',
            '声音类型': '画外音VO',
            '谁说话': '旁白',
            '声音身份': 'Voice_A',
            '画内画外': '画外',
            '是否需要口型': '否',
            '是否口型同步': '否',
            '强度': '5',
        })
        visual.append(row)
        audio.append(line)
    return {
        '迁移策略': '08 Before / After 型：保留展示顺序',
        '视轨': visual,
        '听轨': audio,
    }
