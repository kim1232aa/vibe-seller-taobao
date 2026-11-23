# 12 · 淘宝开放平台 TOP API 通道与 C 店长期主线

> ⛔ **官方资质核查（以淘宝开放平台现行标准为准，2025-08 更新）**：
> 淘宝开放平台「商家自研应用（商家后台系统）」存在**两道硬门槛**：
> 1. **公司主体**（支付宝企业认证）；
> 2. **仅限具备开发能力的天猫卖家**，**淘宝集市卖家（C 店）不支持接入**（即使开发者账号完成企业认证，只要店铺非天猫同样无法通过审批）。
>
> 因此：
> - **淘宝 C 店卖家**：不要浪费时间申请自研 TOP API，直接采用本篇第 5 节的「**C 店长期主线打法**」或从淘宝服务市场订购合规 SaaS 工具。
> - **天猫 / 具备资质的企业店铺**：可按本篇第 2~4 节开通 TOP API，且严格遵守「只读分析优先、钱袋子写操作由人工确认」的护栏。

## 1. TOP API 弥补浏览器通道的哪些短板

浏览器通道（商品管家 / CDP / `bsk`）擅长编辑页内的字段写入，但在以下三类任务上天然吃力：

| 浏览器通道吃力的场景 | 原因 | TOP API 对应能力（天猫适用） |
|---|---|---|
| 订单级异常筛查（待发货/退款/地址异常） | 订单后台翻页慢、结构化导出繁琐 | `taobao.trades.sold.get`（只读查询） |
| 周期性数据监控（运营日报/库存预警） | 浏览器长周期后台挂机易断连或会话过期 | 只读接口 + 定时脚本 |
| 7×24 客服知识库应答（RAG） | 夜间无人工值守 | 本地 FAQ 向量库 + 合规应答草稿 |

## 2. 四模块能力 × 黄金护栏映射（动手前必核对）

| 模块 | TOP API 原始能力 | 本技能安全口径（护栏优先于能力） |
|---|---|---|
| 商品管理 | 查商品、上下架、改标题/价格/库存、发新品 | ✅ 仅用只读查询（`taobao.items.listing.get` / `taobao.item.get`）做台账与 SEO 分析；⛔ `taobao.item.add` 发新品、⛔ 改价/库存/运费仍属红线，**通道再官方也不自动执行** |
| 订单处理 | 查订单、异常预警、批量发货、退款 | ✅ 只读查询 + 异常汇总表交人工；⚠️ 发货/退款属敏感写操作，脚本最多输出**待确认清单**，必须人工复核执行 |
| 客服辅助 | RAG 知识库问答 | ✅ 直接复用 [templates.md](templates.md) 话术与详情页 FAQ 作为底料；**自动回复严禁留电话/微信/外链**，不确定时输出草稿交人工 |
| 数据分析 | 运营日报、竞品价格变动预警、库存预警 | ✅ 全只读，最适合优先落地；竞品价格监控严守公开页面只读比对 |

## 3. 天猫/企业店开通 SOP（C 店跳过，直看第 5 节）

1. 在 `https://open.taobao.com/` 完成企业开发者认证并确认店铺为天猫主体。
2. 创建商家自研应用，申请**商品 / 交易 / 物流**只读所需权限包（官方审批通常约 1 周）。
3. 获取 `AppKey`、`AppSecret` 与授权签发的 `SessionKey`（连同 `refresh_token`）。
4. 按最小权限原则仅勾选只读接口；编辑页细粒度字段仍走 CDP 通道。

## 4. 技术规范与最小签名调用示例（纯标准库 / `httpx`）

- **签名规则**：合并公共参数与业务参数，按参数名 ASCII 升序拼接 `key + value`，用 `AppSecret` 做 `hmac-sha256` 取大写十六进制。
- **凭证隔离**：`TOP_APP_KEY`、`TOP_APP_SECRET`、`TOP_SESSION_KEY` 只能通过环境变量或本地受保护凭据库注入，**严禁写入仓库、日志或提示词**。
- **`SessionKey` 24 小时过期**：上线前先配好 `refresh_token` 自动刷新任务，否则每日手动续签极易弃用。
- **QPS 纪律**：单次请求间隔 `>= 500ms`，避免触发限流；全量记录调用方法、参数摘要与返回码便于回放。
- **敏感操作硬闸**：任何写接口必须强制 `--confirm` 人工确认参数，绝不接入无人值守定时队列。

```python
"""Minimal TOP API hmac-sha256 client (credentials from env vars only)."""

import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request

GATEWAY = 'https://gw.api.taobao.com/router/rest'


def call_top_api(method: str, session: str | None = None, **biz: str) -> dict:
    app_key = os.environ['TOP_APP_KEY']
    app_secret = os.environ['TOP_APP_SECRET']
    params: dict[str, str] = {
        'method': method,
        'app_key': app_key,
        'format': 'json',
        'v': '2.0',
        'sign_method': 'hmac-sha256',
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    if session:
        params['session'] = session
    for key, val in biz.items():
        params[key] = str(val)

    plain = ''.join(f'{k}{params[k]}' for k in sorted(params))
    params['sign'] = (
        hmac.new(app_secret.encode('utf-8'), plain.encode('utf-8'), hashlib.sha256)
        .hexdigest()
        .upper()
    )
    body = urllib.parse.urlencode(params).encode('utf-8')
    req = urllib.request.Request(GATEWAY, data=body, method='POST')
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    time.sleep(0.5)
    return data
```

## 5. 与浏览器通道的分工

| 任务类型 | 推荐通道 |
|---|---|
| 编辑页字段写入（标题/必填属性/SKU 文本/视频绑定/FAQ） | 商品管家 > CDP（`browser-use` / Playwright）— TOP API 无法覆盖编辑页细粒度操作 |
| 发新品、改价、改库存、改运费模板 | 人工主导（或显式授权后用 `qianniu-listing` 审核导入） |
| 订单查询与异常筛查 | 天猫店用 TOP API 只读接口；C 店在千牛订单页筛选或用服务市场工具 |
| 运营日报 / 库存预警 | 天猫店用 TOP API 只读定时脚本；C 店用生意参谋周报 + 导出表解析 |
| 逛逛图文 / 视频上传 / 问大家 | 仅浏览器或千牛客户端可达（TOP API 无对应能力） |

## 6. C 店长期主线打法（立即可用，不依赖 TOP API）

1. **竞品价格只读监测**：定期抽查公开搜索页/竞品页价格快照，波动超 5% 写入台账提醒——仅读公开信息，不登录买家小号、不异常高频抓取。
2. **本地客服知识库先行**：直接把 [templates.md](templates.md) 话术与商品 FAQ 整理成可检索知识库，辅助旺旺快速首响；未来如升级天猫店可无缝衔接 API。
3. **订单异常人工筛查**：每日在千牛订单页按「待发货 / 退款中 / 留言备注」快速过滤并登记异常台账。
4. **结构化订单/进销存替代**：若 C 店确有大单量 ERP 需求，从淘宝服务市场订购官方合规的订单管理或进销存 SaaS 应用（由服务商解决平台资质）。
5. **运营周报**：在生意参谋定期记录自然搜索访客、质量分/扶优分均值与询盘转化率，并配合 `.claude/skills/qianniu-growth/scripts/quality_score_parser.py` 跟踪 48h 质量分变化。

## 7. 合规避坑清单

- ⛔ **先核资质再投入开发**：C 店不支持商家自研 TOP API，不要轻信过时网文盲目申请。
- ⛔ **严禁违规用途**：任何 API 或自动化手段严禁用于刷单、虚假发货或异常抓取，触发平台风控后果严重。
- **多店铺授权隔离**：不同店铺或应用严格隔离 Token 与 Session，杜绝跨店串号。
