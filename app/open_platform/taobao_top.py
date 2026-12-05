"""Taobao TOP client: category, product/trade reads and legacy publish.

Protocol verified at these official pages (2026-11):

* Gateway, common params, sign algorithm and the worked example used in
  the tests:
  https://developer.alibaba.com/docs/doc.htm?articleId=101617&docType=1&treeId=512
  Domestic gateway is ``https://gw.api.taobao.com/router/rest``; the
  older ``https://eco.taobao.com/router/rest`` still answers and is the
  pair the publish guide cites.  This client defaults to ``gw``.
  Sign: ``md5(secret + sorted(key+value) + secret)`` uppercase hex,
  ``timestamp`` in GMT+8 ``%Y-%m-%d %H:%M:%S`` inside +/-10 minutes.
* Publish flow, the field names below (``cid``/``num``/``price``/
  ``type``/``stuff_status``/``props``/``sku_properties``/
  ``sku_quantities``/``sku_prices``/``postage_id``/``pic_path``) and
  ``taobao.item.add`` needing a seller session:
  https://open.alitrip.com/docs/doc.htm?articleId=108956&docType=1&treeId=1
* ``taobao.item.add`` field table (``approve_status``, ``pic_path``
  needing an image-space path, ``image`` taking bytes):
  https://developer.alibaba.com/docs/api.htm?apiId=294
* ``taobao.itemprops.get`` / ``taobao.itempropvalues.get`` argument
  shapes: same publish guide, section 二.
* Legacy-method caveat: the official migration notice (open.alitrip.com
  support announcement 25658, 2022-07-29) says ``taobao.item.add`` /
  ``tmall.item.schema.add`` are replaced by
  ``alibaba.item.publish.submit`` from 2022-08-31. This adapter
  implements the legacy method exactly as the cited guide documents
  it; whether the gateway still accepts it is unverified (no
  credentials were ever configured here).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from app.open_platform.base import (
    CategoryNode,
    Credentials,
    GatewayError,
    PropOption,
    PropValue,
    PublishPayload,
    PublishResult,
    Transport,
)
from app.open_platform.read_methods import top_read_params
from app.open_platform.signing import taobao_sign

GW = 'https://gw.api.taobao.com/router/rest'
GMT8 = timezone(timedelta(hours=8))
FORM = 'application/x-www-form-urlencoded; charset=utf-8'
CAT_FIELDS = 'cid,parent_cid,name,is_parent'
PROP_FIELDS = 'pid,name,must,multi,prop_values,is_key_prop,is_sale_prop'
VALUE_FIELDS = 'cid,pid,prop_name,vid,name,status,sort_order'

# Documented constants of the publish guide's mandatory-field step.
ITEM_TYPE = 'fixed'
STUFF_STATUS = 'new'


def _response(body: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    node = body.get(key)
    return node if isinstance(node, Mapping) else {}


def _rows(
    body: Mapping[str, Any], response_key: str, list_key: str, row_key: str
) -> list[Mapping[str, Any]]:
    """TOP wraps lists as ``node.list.row``; accept a bare list too."""
    node = _response(body, response_key).get(list_key)
    if isinstance(node, Mapping):
        node = node.get(row_key)
    if not isinstance(node, list):
        return []
    return [row for row in node if isinstance(row, Mapping)]


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return '' if value is None else str(value)


class TaobaoClient:
    """Thin async wrapper over the TOP gateway; one instance per app."""

    platform = 'taobao'

    def __init__(
        self,
        credentials: Credentials,
        transport: Transport,
        *,
        gateway: str = GW,
    ) -> None:
        self.credentials = credentials
        self.transport = transport
        self.gateway = gateway

    # -- request plumbing ----------------------------------------

    def build_params(
        self,
        method: str,
        biz: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> dict[str, str]:
        """Common + business params, signed, session included when set."""
        moment = (now or datetime.now(GMT8)).astimezone(GMT8)
        params = {
            'method': method,
            'app_key': self.credentials.app_key,
            'timestamp': moment.strftime('%Y-%m-%d %H:%M:%S'),
            'format': 'json',
            'v': '2.0',
            'sign_method': 'md5',
        }
        if self.credentials.session:
            params['session'] = self.credentials.session
        for key, value in biz.items():
            if value is None:
                continue
            params[key] = value if isinstance(value, str) else str(value)
        params['sign'] = taobao_sign(
            params, self.credentials.app_secret, method='md5'
        )
        return params

    async def call(
        self,
        method: str,
        biz: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> Mapping[str, Any]:
        """POST one signed call and return the response body."""
        params = self.build_params(method, biz, now=now)
        response = await self.transport.request(
            'POST',
            self.gateway,
            data=params,
            headers={'Content-Type': FORM},
        )
        body = self._decode(response.text, response.json)
        self._raise_for_error(body)
        return body

    @staticmethod
    def _decode(text: str, loader: Any) -> Mapping[str, Any]:
        try:
            body = loader()
        except ValueError:
            return {'error_response': {'msg': text}}
        if not isinstance(body, Mapping):
            return {'error_response': {'msg': text}}
        return body

    def _raise_for_error(self, body: Mapping[str, Any]) -> None:
        error = body.get('error_response')
        if not isinstance(error, Mapping):
            return
        raise GatewayError(
            self.platform,
            _text(error, 'sub_msg') or _text(error, 'msg'),
            code=_text(error, 'code') or None,
            sub_code=_text(error, 'sub_code') or None,
            payload=error,
        )

    # -- category tree -------------------------------------------

    async def categories(
        self, parent_cid: str = '0', *, now: datetime | None = None
    ) -> list[CategoryNode]:
        """``taobao.itemcats.get``; walk ``parent_cid`` down to the leaf."""
        body = await self.call(
            'taobao.itemcats.get',
            {'parent_cid': parent_cid, 'fields': CAT_FIELDS},
            now=now,
        )
        rows = _rows(body, 'item_cats_get_response', 'item_cats', 'item_cat')
        nodes = [
            CategoryNode(
                cat_id=_text(row, 'cid'),
                name=_text(row, 'name'),
                parent_id=_text(row, 'parent_cid') or parent_cid,
                is_leaf=not _as_bool(row.get('is_parent')),
            )
            for row in rows
        ]
        return nodes

    # -- props and values ----------------------------------------

    async def props(
        self, cid: str, *, now: datetime | None = None
    ) -> list[PropOption]:
        """``taobao.itemprops.get``: properties of one leaf category."""
        body = await self.call(
            'taobao.itemprops.get',
            {'cid': cid, 'fields': PROP_FIELDS},
            now=now,
        )
        rows = _rows(body, 'item_props_get_response', 'item_props', 'item_prop')
        return [
            PropOption(
                pid=_text(row, 'pid'),
                name=_text(row, 'name'),
                is_sale=_as_bool(row.get('is_sale_prop')),
                is_required=_as_bool(row.get('must')),
            )
            for row in rows
        ]

    async def prop_values(
        self,
        cid: str,
        pid: str,
        *,
        now: datetime | None = None,
    ) -> list[PropOption]:
        """``taobao.itempropvalues.get`` for one ``pid`` of a category."""
        body = await self.call(
            'taobao.itempropvalues.get',
            {'cid': cid, 'pvs': pid, 'fields': VALUE_FIELDS},
            now=now,
        )
        rows = _rows(
            body,
            'item_propvalues_get_response',
            'prop_values',
            'prop_value',
        )
        return [
            PropOption(
                pid=_text(row, 'pid') or pid,
                vid=_text(row, 'vid'),
                name=_text(row, 'prop_name'),
                value=_text(row, 'name'),
            )
            for row in rows
        ]

    async def read_only(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> Mapping[str, Any]:
        """Seller reads only; parameter availability is unverified live."""
        biz = top_read_params(method, params)
        if not self.credentials.session:
            raise GatewayError(
                self.platform,
                'TOP 卖家只读查询需要 SessionKey，请先完成店铺授权',
                code='missing_session',
            )
        if isinstance(biz.get('use_has_next'), bool):
            biz['use_has_next'] = str(biz['use_has_next']).lower()
        return await self.call(method, biz, now=now)

    async def trades_sold_get(
        self, *, now: datetime | None = None, **params: Any
    ) -> Mapping[str, Any]:
        """``taobao.trades.sold.get``; fields/filters are configurable."""
        return await self.read_only('taobao.trades.sold.get', params, now=now)

    async def items_onsale_get(
        self, *, now: datetime | None = None, **params: Any
    ) -> Mapping[str, Any]:
        """``taobao.items.onsale.get``; unverified with live permissions."""
        return await self.read_only('taobao.items.onsale.get', params, now=now)

    async def items_listing_get(
        self, *, now: datetime | None = None, **params: Any
    ) -> Mapping[str, Any]:
        """Legacy ``taobao.items.listing.get``; availability unverified."""
        return await self.read_only('taobao.items.listing.get', params, now=now)

    async def item_get(
        self, *, now: datetime | None = None, **params: Any
    ) -> Mapping[str, Any]:
        """``taobao.item.get`` using explicit ``num_iid`` and ``fields``."""
        return await self.read_only('taobao.item.get', params, now=now)

    # -- publish -------------------------------------------------

    async def publish(
        self,
        payload: PublishPayload,
        *,
        now: datetime | None = None,
    ) -> PublishResult:
        """``taobao.item.add``; needs a seller ``session`` in credentials."""
        if not self.credentials.session:
            raise GatewayError(
                self.platform,
                'taobao.item.add 需要卖家 session，请先完成淘宝授权',
                code='missing_session',
            )
        biz = self._publish_params(payload)
        body = await self.call('taobao.item.add', biz, now=now)
        response = body.get('item_add_response')
        item = response.get('item') if isinstance(response, Mapping) else None
        item_id = _text(item, 'num_iid') if isinstance(item, Mapping) else ''
        return PublishResult(
            platform=self.platform,
            item_id=item_id,
            request=dict(biz),
            response=dict(response or {}),
            unsupported=self._unsupported(payload),
        )

    def _publish_params(self, payload: PublishPayload) -> dict[str, str]:
        biz: dict[str, str] = {
            'type': ITEM_TYPE,
            'stuff_status': STUFF_STATUS,
            'cid': payload.category_id,
            'title': payload.title,
            'desc': payload.desc,
            'num': str(payload.stock),
            'price': payload.price,
        }
        if payload.approve_status:
            biz['approve_status'] = payload.approve_status
        if payload.location_state:
            biz['location.state'] = payload.location_state
        if payload.location_city:
            biz['location.city'] = payload.location_city
        props = _join_props(payload.props)
        if props:
            biz['props'] = props
        if payload.skus:
            _add_skus(biz, payload.skus)
        return biz

    @staticmethod
    def _unsupported(payload: PublishPayload) -> list[str]:
        # pic_path must point inside the seller's own image space, which
        # needs taobao.picture.upload — out of this adapter's scope.  A
        # plain http URL is rejected by TOP, so the images are reported
        # rather than guessed.
        missing: list[str] = []
        if payload.images:
            missing.append('images')
        extra = set(payload.extra) - {'postage_id'}
        missing.extend(sorted(extra))
        return missing


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ('true', '1', 'yes')


def _join_props(props: Sequence[PropValue]) -> str:
    return ';'.join(f'{prop.pid}:{prop.vid}' for prop in props)


def _add_skus(biz: dict[str, str], skus: Sequence[Any]) -> None:
    """Build the parallel ``sku_*`` strings; only documented fields."""
    props, prices, stocks, outers, barcodes = [], [], [], [], []
    for sku in skus:
        props.append(';'.join(f'{p.pid}:{p.vid}' for p in sku.props))
        prices.append(sku.price or '')
        stocks.append('' if sku.stock is None else str(sku.stock))
        outers.append(sku.outer_id or '0')
        barcodes.append(sku.barcode or '0')
    biz['sku_properties'] = ','.join(props)
    biz['sku_prices'] = ','.join(prices)
    biz['sku_quantities'] = ','.join(stocks)
    biz['sku_outer_ids'] = ','.join(outers)
    biz['sku_barcode'] = ','.join(barcodes)


__all__ = ['GW', 'TaobaoClient']
