"""Douyin / Doudian client: token, category props, publish, material.

Protocol verified at these official pages (2026-11):

* Gateway ``https://openapi-fxg.jinritemai.com``, the method appended as
  a path (``/product/addV2``), common params ``app_key``, ``method``,
  ``access_token``, ``param_json``, ``timestamp`` (GMT+8
  ``%Y-%m-%d %H:%M:%S``), ``v=2``, ``sign``, optional ``sign_method``;
  GET and POST both accepted, ``param_json`` may travel in the body:
  https://op.jinritemai.com/docs/guide-docs/10/23
  https://op.jinritemai.com/docs/api-do/148/814
* Sign: keys of ``param_json`` sorted, compact JSON; every request param
  sorted, ``access_token`` and ``sign_method`` excluded; ``app_secret``
  concatenated at both ends; MD5 (**lowercase** hex, per the guide's Go
  sample ``toLowerCase()``) or ``hmac-sha256``.
* ``token.create`` with ``{"code": ..., "grant_type":
  "authorization_code"}``, or ``{"grant_type": "authorization_self",
  "shop_id": ...}`` for a self-developed app (code left empty):
  https://op.jinritemai.com/docs/guide/140/583
* ``product.addV2`` field table (``name``, ``category_leaf_id``,
  ``pic`` pipe-separated, ``description`` only images, ``price`` and
  ``stock_num`` in cents/pieces, ``product_type``, ``pay_type``,
  ``reduce_type``, ``freight_id`` required with ``0`` = free shipping,
  ``delivery_delay_day``, ``presell_type``):
  https://op.jinritemai.com/docs/api-docs/14/249
* ``product_format_new`` shape ``{"<property_id>": [{"diy_type": 0,
  "name": "...", "value": <vid>}]}``:
  https://op.jinritemai.com/docs/question-docs/92/3288
* ``material.uploadImageSync`` takes ``url`` + ``material_name`` as
  ``param_json`` (no multipart) and returns ``material_id``/``byte_url``:
  https://op.jinritemai.com/docs/guide-docs/171
* ``product.getCatePropertyV2`` takes ``category_leaf_id`` and returns
  the property list used by ``product_format_new``:
  https://op.jinritemai.com/docs/api-docs/14/1373
* Success is ``code == 10000``; errors carry ``code``, ``sub_code``,
  ``sub_msg``/``message``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
from typing import Any

from app.open_platform.base import (
    CategoryNode,
    Credentials,
    GatewayError,
    PropOption,
    PublishPayload,
    PublishResult,
    Transport,
    price_to_cents,
)
from app.open_platform.signing import douyin_sign

GW = 'https://openapi-fxg.jinritemai.com'
GMT8 = timezone(timedelta(hours=8))
JSON = 'application/json; charset=utf-8'
OK_CODE = 10000
PRODUCT_TYPE_NORMAL = 0
PAY_TYPE_ONLINE = 1
REDUCE_TYPE_ON_ORDER = 1


def _compact(value: Any) -> str:
    """The compact JSON the signature and ``param_json`` both use."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    )


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return '' if value is None else str(value)


def _decode(text: str, loader: Any) -> Mapping[str, Any]:
    try:
        body = loader()
    except ValueError:
        return {'code': -1, 'message': text}
    if not isinstance(body, Mapping):
        return {'code': -1, 'message': text}
    return body


class DouyinClient:
    """Async Doudian client; one instance per app (and shop, via token)."""

    platform = 'douyin'

    def __init__(
        self,
        credentials: Credentials,
        transport: Transport,
        *,
        gateway: str = GW,
        sign_method: str = 'md5',
    ) -> None:
        self.credentials = credentials
        self.transport = transport
        self.gateway = gateway
        self.sign_method = sign_method

    # -- request plumbing ----------------------------------------

    def build_params(
        self,
        method: str,
        param_json: Mapping[str, Any] | None = None,
        *,
        now: datetime | None = None,
        need_token: bool = True,
    ) -> dict[str, str]:
        """Common params for one ``method``, signed and ready to send."""
        if need_token and not self.credentials.access_token:
            raise GatewayError(
                self.platform,
                f'{method} 需要 access_token，请先完成抖店授权',
                code='missing_access_token',
            )
        moment = (now or datetime.now(GMT8)).astimezone(GMT8)
        params: dict[str, str] = {
            'app_key': self.credentials.app_key,
            'method': method,
            'param_json': _compact(param_json or {}),
            'timestamp': moment.strftime('%Y-%m-%d %H:%M:%S'),
            'v': '2',
        }
        if need_token and self.credentials.access_token:
            params['access_token'] = self.credentials.access_token
        if self.sign_method != 'md5':
            params['sign_method'] = self.sign_method
        params['sign'] = douyin_sign(
            params, self.credentials.app_secret, method=self.sign_method
        )
        return params

    async def call(
        self,
        method: str,
        param_json: Mapping[str, Any] | None = None,
        *,
        now: datetime | None = None,
        need_token: bool = True,
    ) -> Mapping[str, Any]:
        """POST ``/<method path>`` and return the decoded body."""
        params = self.build_params(
            method, param_json, now=now, need_token=need_token
        )
        response = await self.transport.request(
            'POST',
            self._url(method),
            data=params,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
        )
        body = _decode(response.text, response.json)
        self._raise_for_error(body)
        return body

    def _url(self, method: str) -> str:
        return f'{self.gateway}/{method.replace(".", "/")}'

    @staticmethod
    def _raise_for_error(body: Mapping[str, Any]) -> None:
        code = body.get('code')
        if code in (None, 0, OK_CODE, '10000', '0'):
            return
        raise GatewayError(
            'douyin',
            _text(body, 'sub_msg') or _text(body, 'message'),
            code=str(code),
            sub_code=_text(body, 'sub_code') or None,
            payload=body,
        )

    # -- token ---------------------------------------------------

    async def create_token(
        self,
        *,
        code: str | None = None,
        shop_id: str | None = None,
        now: datetime | None = None,
    ) -> Mapping[str, Any]:
        """``token.create``: authorisation code, or the self-use grant."""
        if code:
            param: dict[str, Any] = {
                'code': code,
                'grant_type': 'authorization_code',
            }
        else:
            param = {'code': '', 'grant_type': 'authorization_self'}
            if shop_id:
                param['shop_id'] = shop_id
        body = await self.call('token.create', param, now=now, need_token=False)
        data = body.get('data')
        return dict(data) if isinstance(data, Mapping) else dict(body)

    # -- categories and props ------------------------------------

    async def categories(
        self, parent_id: str = '0', *, now: datetime | None = None
    ) -> list[CategoryNode]:
        """``shop.getShopCategory``; walk ``id`` down to the leaf."""
        body = await self.call(
            'shop.getShopCategory',
            {'id': parent_id},
            now=now,
        )
        data = body.get('data')
        rows = data if isinstance(data, list) else []
        return [
            CategoryNode(
                cat_id=_text(row, 'id') or _text(row, 'category_id'),
                name=_text(row, 'name'),
                parent_id=_text(row, 'parent_id') or parent_id,
                is_leaf=_as_bool(row.get('is_leaf')),
            )
            for row in rows
            if isinstance(row, Mapping)
        ]

    async def props(
        self, category_leaf_id: str, *, now: datetime | None = None
    ) -> list[PropOption]:
        """``product.getCatePropertyV2`` for one leaf category."""
        body = await self.call(
            'product.getCatePropertyV2',
            {'category_leaf_id': category_leaf_id},
            now=now,
        )
        rows = body.get('data')
        if not isinstance(rows, list):
            return []
        options: list[PropOption] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            pid = _text(row, 'property_id') or _text(row, 'id')
            required = str(row.get('required', '')) == '1'
            options.append(
                PropOption(
                    pid=pid,
                    name=_text(row, 'property_name') or _text(row, 'name'),
                    is_required=required,
                )
            )
            for option in row.get('options') or []:
                if not isinstance(option, Mapping):
                    continue
                options.append(
                    PropOption(
                        pid=pid,
                        vid=_text(option, 'id') or _text(option, 'value_id'),
                        value=_text(option, 'name'),
                        is_required=required,
                    )
                )
        return options

    # -- material upload -----------------------------------------

    async def upload_image(
        self,
        url: str,
        *,
        material_name: str = 'image.jpg',
        folder_id: str | None = None,
        now: datetime | None = None,
    ) -> Mapping[str, Any]:
        """``material.uploadImageSync``: a public URL, not file bytes."""
        param: dict[str, Any] = {
            'url': url,
            'material_name': material_name,
        }
        if folder_id:
            param['folder_id'] = folder_id
        body = await self.call('material.uploadImageSync', param, now=now)
        data = body.get('data')
        return dict(data) if isinstance(data, Mapping) else dict(body)

    # -- publish -------------------------------------------------

    async def publish(
        self, payload: PublishPayload, *, now: datetime | None = None
    ) -> PublishResult:
        """``product.addV2``; single-variant products only for now."""
        unsupported = self._unsupported(payload)
        biz = self._publish_params(payload, unsupported)
        body = await self.call('product.addV2', biz, now=now)
        data = body.get('data')
        item_id = ''
        if isinstance(data, Mapping):
            item_id = _text(data, 'product_id')
        return PublishResult(
            platform=self.platform,
            item_id=item_id,
            request=biz,
            response=dict(data or body),
            unsupported=unsupported,
            warnings=self._warnings(payload),
        )

    def _publish_params(
        self, payload: PublishPayload, unsupported: list[str]
    ) -> dict[str, Any]:
        biz: dict[str, Any] = {
            'name': payload.title,
            'category_leaf_id': payload.category_id,
            'price': price_to_cents(payload.price),
            'stock_num': payload.stock,
            'product_type': PRODUCT_TYPE_NORMAL,
            'pay_type': PAY_TYPE_ONLINE,
            'reduce_type': REDUCE_TYPE_ON_ORDER,
            'presell_type': 0,
            'delivery_delay_day': 2,
        }
        if payload.images:
            biz['pic'] = '|'.join(payload.images[:5])
            if payload.desc:
                biz['description'] = '|'.join(payload.images[:5])
        product_format = self._product_format(payload, unsupported)
        if product_format:
            biz['product_format_new'] = _compact(product_format)
        freight = payload.extra.get('freight_id')
        if freight is not None:
            biz['freight_id'] = str(freight)
        return biz

    @staticmethod
    def _product_format(
        payload: PublishPayload, unsupported: list[str]
    ) -> dict[str, list[dict[str, Any]]]:
        """``{pid: [{diy_type, name, value}]}``; needs the option name."""
        out: dict[str, list[dict[str, Any]]] = {}
        for prop in payload.props:
            if not prop.vid:
                continue
            if not prop.name:
                unsupported.append(f'props:{prop.pid}')
                continue
            out.setdefault(str(prop.pid), []).append({
                'diy_type': 0,
                'name': prop.name,
                'value': int(prop.vid),
            })
        return out

    @staticmethod
    def _unsupported(payload: PublishPayload) -> list[str]:
        missing: list[str] = []
        # spec_prices_v2's exact per-variant shape is not confirmed on a
        # fetchable official page, so variants are reported, never guessed.
        if payload.skus:
            missing.append('skus')
        if payload.location_state or payload.location_city:
            missing.append('location')
        if payload.approve_status:
            missing.append('approve_status')
        if len(payload.images) > 5:
            missing.append('images>5')
        if payload.extra.get('freight_id') is None:
            missing.append('freight_id')
        extra = set(payload.extra) - {'freight_id'}
        missing.extend(sorted(extra))
        return missing

    @staticmethod
    def _warnings(payload: PublishPayload) -> list[str]:
        notes = ['publish 响应字段 product_id 未用真实凭证确认']
        if payload.skus:
            notes.append('多规格商品未提交，仅发布单规格')
        return notes


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ('true', '1', 'yes')


__all__ = ['DouyinClient', 'GW', 'OK_CODE']
