# 官方开放平台发布通道（淘宝 TOP / 拼多多 / 抖店）

从「设置 → 集成 → 开放平台（只读）」进入。管理员可以按平台保存应用和店铺授权、测试连通性、选择只读方法并查看返回。商品和订单查询使用当前配置的店铺授权，每个平台各保存一组。接口清单由 `app/open_platform/read_methods.py` 提供。

商家要给商品补视频，从左侧「主图视频」进入，在项目内预览、确认成片，再选择千牛商品。页面上传是默认通道。直连分片上传要有经过核实的店铺适配器，控件会显示可用状态。下文的发布方法属于底层适配代码，设置页只提供只读查询。

## 一句话对照

| 渠道 | 网关 | 签名 | 需要什么 |
|---|---|---|---|
| 淘宝 TOP | `https://gw.api.taobao.com/router/rest` | `md5(secret + 排序拼接 + secret)`，**大写** hex；另有 `hmac`/`hmac-sha256` 大写 | `app_key` + `app_secret` + 卖家 `session` |
| 拼多多 | `https://gw-api.pinduoduo.com/api/router`（上传 `https://gw-upload.pinduoduo.com/api/upload`） | `md5(secret + 排序拼接 + secret)`，**大写** hex | `client_id` + `client_secret` + `access_token` |
| 抖店 | `https://openapi-fxg.jinritemai.com`（方法名做路径，如 `/product/addV2`） | `md5(secret + 排序拼接 + secret)`，**小写** hex；或 `hmac-sha256` 小写 | `app_key` + `app_secret` + `access_token` |

三家都排除 `sign` 本身；抖店额外排除 `access_token`、`sign_method`，并先把 `param_json` 内部按 key 排序、紧凑序列化。

## 各渠道实现情况

### 淘宝 TOP — `taobao_top.py`

| 用途 | API |
|---|---|
| 类目树 | `taobao.itemcats.get`（`parent_cid`，`parent_cid=0` 为一级，逐层下钻到叶子） |
| 类目属性 | `taobao.itemprops.get`（`cid`，`fields` 见 `PROP_FIELDS`） |
| 属性值 | `taobao.itempropvalues.get`（`cid`, `pvs=pid`, `fields`） |
| 发布 | `taobao.item.add` |

- 公共参数：`method` / `app_key` / `timestamp`（GMT+8 `%Y-%m-%d %H:%M:%S`，服务端容忍 ±10 分钟）/ `format=json` / `v=2.0` / `sign_method=md5` / `sign`，`session` 有则带。
- `taobao.item.add` **必须**卖家 `session`；没有时在发请求前就抛 `GatewayError(code='missing_session')`。
- 未支持：`images`。文档要求 `pic_path` 指向卖家图片空间内的相对路径，需先走 `taobao.picture.upload`（本层未实现）；直接塞 http 链接会被 TOP 拒，所以如实写进 `PublishResult.unsupported`，不发。
- `extra` 白名单只放行 `postage_id`（运费模板，文档明确），其余键原样列入 `unsupported`。

### 拼多多 — `pdd.py`

| 用途 | API |
|---|---|
| 换取 token | `POST https://open-api.pinduoduo.com/oauth/token`（`grant_type=authorization_code` / `refresh_token`） |
| 类目 | `pdd.goods.cats.get`（`parent_cat_id=0` 为根） |
| 销售规格 | `pdd.goods.spec.get`（`cat_id`） |
| 类目属性模板 | `pdd.goods.cat.template.get`（官方已标废弃，推荐 `pdd.goods.cat.rule.get`；两者返回结构不同，这里只解析前者） |
| 图片上传 | `POST https://gw-upload.pinduoduo.com/api/upload`，multipart `file`，**不参与签名** |
| 发布 | `pdd.goods.add` |

- 请求体是 JSON（`Content-Type: application/json; charset=utf-8`）；`timestamp` 是**秒**；`data_type=JSON` 大写。
- 金额单位是**分**：`price_to_cents()` 统一换算，`1.005` 这类超过两位小数的价格直接报错。
- 无 SKU 时按文档示例补一条 `sku_list`（`price`/`multi_price`/`quantity`/`is_onsale`/`limit_quantity=999`）。
- 未支持：`location`、`approve_status`、`images>10`，以及 `extra` 里除 `cost_template_id` 之外的键。

### 抖店 — `douyin.py`

| 用途 | API |
|---|---|
| 取 token | `token.create`（`{"code","grant_type":"authorization_code"}`；自用型 `{"code":"","grant_type":"authorization_self","shop_id"}`） |
| 类目 | `shop.getShopCategory` |
| 类目属性 | `product.getCatePropertyV2`（`category_leaf_id`） |
| 图片 | `material.uploadImageSync`（传**公网 URL** + `material_name`，不是 multipart） |
| 发布 | `product.addV2` |

- 成功码是 `10000`（不是 0）；错误带 `code`/`sub_code`/`sub_msg`，原样抛。
- 金额单位是**分**，`stock_num` 是件数；`freight_id` 必传（`0` = 包邮），未提供时列入 `unsupported`。
- `product_format_new` 形如 `{"<property_id>": [{"diy_type": 0, "name": "<属性值名>", "value": <vid>}]}`——需要 `name`，所以 `PropValue.name` 缺失时该项进 `unsupported`，不猜。
- 未支持：`skus`（`spec_prices_v2` 的逐行结构没有抓到可复核的官方页面，不猜）、`location`、`approve_status`、`images>5`、缺 `freight_id`。

## 怎么拿凭证

1. **淘宝 TOP**：<https://open.taobao.com> 注册开发者 → 创建应用 → 拿 `app_key`/`app_secret` → 应用申请「商品发布」类目权限 → 走 OAuth 拿卖家 `session`（约一年有效）。
2. **拼多多**：<https://open.pinduoduo.com> 创建应用 → `client_id`/`client_secret` → 店铺授权页拿 `code` → `exchange_token()` 换 `access_token`。
3. **抖店**：<https://op.jinritemai.com> 创建应用 → `app_key`/`app_secret` → 店铺授权拿 `code` → `create_token(code=...)`；自研应用用 `authorization_self` + `shop_id`。

环境变量（`.env` 或进程环境，绝不写进仓库）：

```
VIBE_TOP_APP_KEY / VIBE_TOP_APP_SECRET / VIBE_TOP_SESSION
VIBE_PDD_CLIENT_ID / VIBE_PDD_CLIENT_SECRET / VIBE_PDD_ACCESS_TOKEN
VIBE_DOUYIN_APP_KEY / VIBE_DOUYIN_APP_SECRET / VIBE_DOUYIN_ACCESS_TOKEN
```

`credentials.resolve(platform, session_factory)` 先读环境变量，缺的字段再读 `app_settings` 表的
`open_platform_<platform>_<field>` 行（只读）。缺必需项时抛 `CredentialError`，消息直接点名环境变量；
`Credentials` 的 `repr` 与 `masked_summary()` 只给掩码，任何路径都不打印明文。

## 验证到什么程度

**已在代码与测试中固定（有官方页面依据）**

- 淘宝签名算法与官方样例：`secret=helloworld` → `66987CB115214E59E6EC978214934FB8`，测试独立复算。
- 三家公共参数集合、`Content-Type`、请求方法、URL 路径、排序拼接规则。
- 抖店 `access_token`/`sign_method` 不参与签名；MD5 小写（文档 Go 示例 `toLowerCase()`）。
- 拼多多上传端点的 multipart `file` 不进签名。
- 各平台错误响应字段名与透传行为（`GatewayError` 带 `code`/`sub_code`/`message`）。

**未用真实凭证验证**

- 任何一次真实发布（无 app_key/secret/session/token），因此 `PublishResult.item_id` 的字段名
  （TOP `item.num_iid`、PDD `goods_id`、抖店 `product_id`）只是按文档推断，首次联调需核对。
- 抖店 `product.addV2` 的多规格 `spec_prices_v2`、拼多多 `pdd.goods.cat.rule.get` 的新结构：未实现。
- 淘宝图片空间上传（`taobao.picture.upload`）未接入，因此 `pic_path` 始终不传。
- 拼多多官方文档站是 JS 应用，签名规则以官方 SDK 实现与多份文档镜像交叉确认，未能在官方页面正文中直接引用。
- 抖店 `shop.getShopCategory` 的入参名（`id`）依据第三方 SDK 字段表，官方页面正文未直接抓到。

## 测试

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q tests/unit/test_open_platform_*.py
```

38 个用例，全部注入录制型 `Transport`，不触网；断言完整 URL、方法、`Content-Type` 以及**含 `sign` 的整套参数**，
期望签名在测试里用 `hashlib` 按文档算法独立复算。
