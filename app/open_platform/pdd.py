"""Pinduoduo client: OAuth token, categories, props, publish, upload.

Protocol verified at these official-shaped sources (2026-11), the
platform's own site being a JavaScript app whose API pages could not be
fetched as text:

* Gateway ``https://gw-api.pinduoduo.com/api/router``; required common
  params ``type``, ``client_id``, ``timestamp`` (seconds),
  ``data_type=JSON``, ``sign``; ``access_token`` on merchant calls;
  ``version`` optional.  Request body is JSON.
  https://open.pinduoduo.com/application/document/api?id=pdd.goods.add
* Sign ``MD5(client_secret + sorted(key+value) + client_secret)``,
  uppercase hex, ``sign`` itself excluded; empty values are skipped.
  Cross-checked against the reference SDK implementation
  (``strtoupper(md5(secret . ksort(k+v) . secret))``) and several
  independent write-ups; the official page is JS-only.
* ``pdd.goods.cats.get`` takes ``parent_cat_id`` (``0`` = root) and
  returns ``goods_cats_get_response.goods_cats_list``.
* ``pdd.goods.add`` field table: ``goods_name``, ``cat_id``,
  ``image_url``, ``carousel_gallery``, ``detail_gallery``,
  ``goods_desc``, ``goods_properties``, ``sku_list[]`` with
  ``price``/``multi_price``/``quantity``/``spec_id_list``/
  ``sku_properties[]``/``thumb_url``/``out_sku_sn``/``weight``,
  ``goods_type``, ``cost_template_id``; money is in **cents**.
* ``pdd.goods.spec.get`` takes ``cat_id`` for the sales specs;
  ``pdd.goods.cat.template.get`` is deprecated in favour of
  ``pdd.goods.cat.rule.get``.
* Upload: ``POST https://gw-upload.pinduoduo.com/api/upload`` multipart,
  the ``file`` part excluded from signing, returning ``url``.
* OAuth: ``POST https://open-api.pinduoduo.com/oauth/token`` with
  ``client_id``, ``client_secret``, ``grant_type=authorization_code``
  and ``code`` (``refresh_token`` for the refresh grant).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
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
from app.open_platform.signing import pdd_sign

GW = 'https://gw-api.pinduoduo.com/api/router'
UPLOAD = 'https://gw-upload.pinduoduo.com/api/upload'
OAUTH = 'https://open-api.pinduoduo.com/oauth/token'
JSON = 'application/json; charset=utf-8'

MAX_CAROUSEL = 10
MAX_DETAIL = 20


def _rows(
    body: Mapping[str, Any], response_key: str, list_key: str
) -> list[Mapping[str, Any]]:
    node = body.get(response_key)
    if not isinstance(node, Mapping):
        return []
    rows = node.get(list_key)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, Mapping)]


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return '' if value is None else str(value)


class PddClient:
    """Async PDD merchant client; one instance per app or shop."""

    platform = 'pdd'

    def __init__(
        self,
        credentials: Credentials,
        transport: Transport,
        *,
        gateway: str = GW,
        upload_url: str = UPLOAD,
        oauth_url: str = OAUTH,
    ) -> None:
        self.credentials = credentials
        self.transport = transport
        self.gateway = gateway
        self.upload_url = upload_url
        self.oauth_url = oauth_url

    # -- request plumbing ----------------------------------------

    def build_params(
        self,
        type_: str,
        biz: Mapping[str, Any] | None = None,
        *,
        now: datetime | None = None,
        need_token: bool = True,
    ) -> dict[str, str]:
        """Common + business params for one ``type``, signed."""
        moment = now or datetime.now(UTC)
        params: dict[str, str] = {
            'type': type_,
            'client_id': self.credentials.app_key,
            'timestamp': str(int(moment.timestamp())),
            'data_type': 'JSON',
            'version': 'V1',
        }
        if need_token:
            if not self.credentials.access_token:
                raise GatewayError(
                    self.platform,
                    f'{type_} 需要 access_token，请先完成拼多多授权',
                    code='missing_access_token',
                )
            params['access_token'] = self.credentials.access_token
        for key, value in (biz or {}).items():
            if value is None:
                continue
            params[key] = _as_param(value)
        params['sign'] = pdd_sign(params, self.credentials.app_secret)
        return params

    async def call(
        self,
        type_: str,
        biz: Mapping[str, Any] | None = None,
        *,
        now: datetime | None = None,
        need_token: bool = True,
    ) -> Mapping[str, Any]:
        """POST one signed call as JSON and unwrap ``<type>_response``."""
        params = self.build_params(type_, biz, now=now, need_token=need_token)
        response = await self.transport.request(
            'POST',
            self.gateway,
            json=params,
            headers={'Content-Type': JSON},
        )
        body = _decode(response.text, response.json)
        self._raise_for_error(body)
        return body

    @staticmethod
    def _raise_for_error(body: Mapping[str, Any]) -> None:
        error = body.get('error_response')
        if not isinstance(error, Mapping):
            return
        raise GatewayError(
            'pdd',
            _text(error, 'error_msg') or _text(error, 'sub_msg'),
            code=_text(error, 'error_code') or _text(error, 'code') or None,
            sub_code=_text(error, 'sub_code') or None,
            payload=error,
        )

    # -- OAuth ---------------------------------------------------

    async def exchange_token(
        self, code: str, *, redirect_uri: str | None = None
    ) -> Mapping[str, Any]:
        """Trade an authorisation ``code`` for ``access_token``."""
        data = {
            'client_id': self.credentials.app_key,
            'client_secret': self.credentials.app_secret,
            'grant_type': 'authorization_code',
            'code': code,
        }
        if redirect_uri:
            data['redirect_uri'] = redirect_uri
        return await self._token_call(data)

    async def refresh_token(self, refresh_token: str) -> Mapping[str, Any]:
        """Refresh an expired ``access_token``."""
        return await self._token_call({
            'client_id': self.credentials.app_key,
            'client_secret': self.credentials.app_secret,
            'grant_type': 'refresh_token',
            'refresh_token': refresh_token,
        })

    async def _token_call(self, data: Mapping[str, str]) -> Mapping[str, Any]:
        response = await self.transport.request(
            'POST',
            self.oauth_url,
            data=data,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
        )
        body = _decode(response.text, response.json)
        self._raise_for_error(body)
        return body

    # -- categories and props ------------------------------------

    async def categories(
        self, parent_cat_id: str = '0', *, now: datetime | None = None
    ) -> list[CategoryNode]:
        """``pdd.goods.cats.get`` from the root (``parent_cat_id=0``)."""
        body = await self.call(
            'pdd.goods.cats.get',
            {'parent_cat_id': parent_cat_id},
            now=now,
        )
        return [
            CategoryNode(
                cat_id=_text(row, 'cat_id'),
                name=_text(row, 'cat_name'),
                parent_id=_text(row, 'parent_cat_id') or parent_cat_id,
                is_leaf=not _has_children(row),
            )
            for row in _rows(body, 'goods_cats_get_response', 'goods_cats_list')
        ]

    async def specs(
        self, cat_id: str, *, now: datetime | None = None
    ) -> list[PropOption]:
        """``pdd.goods.spec.get``: sale specs; ``vid`` is a spec id."""
        body = await self.call(
            'pdd.goods.spec.get', {'cat_id': cat_id}, now=now
        )
        rows = _rows(body, 'goods_spec_get_response', 'goods_spec_list')
        options: list[PropOption] = []
        for row in rows:
            parent = _text(row, 'parent_spec_id')
            name = _text(row, 'spec_name') or _text(row, 'parent_name')
            options.append(
                PropOption(
                    pid=parent or _text(row, 'spec_id'),
                    vid=_text(row, 'spec_id') or None,
                    name=name,
                    value=_text(row, 'spec_name') or None,
                    is_sale=True,
                )
            )
        return options

    async def props(
        self, cat_id: str, *, now: datetime | None = None
    ) -> list[PropOption]:
        """``pdd.goods.cat.template.get``: cat template properties.

        PDD deprecated this endpoint in favour of
        ``pdd.goods.cat.rule.get``; the older one still answers and its
        flat ``properties`` list is the shape this method parses.
        """
        body = await self.call(
            'pdd.goods.cat.template.get', {'cat_id': cat_id}, now=now
        )
        rows = _rows(body, 'goods_cat_template_get_response', 'properties')
        return [
            PropOption(
                pid=_text(row, 'id') or _text(row, 'pid'),
                name=_text(row, 'name'),
                is_required=_as_bool(row.get('required')),
                is_sale=_as_bool(row.get('is_sale')),
            )
            for row in rows
        ]

    # -- upload --------------------------------------------------

    async def upload_image(
        self, path: str, content: bytes, *, filename: str | None = None
    ) -> str:
        """POST to ``gw-upload``; ``file`` is excluded from the signature.

        The signature covers ``type``/``client_id``/``timestamp`` only,
        which is why the multipart part is not in ``build_params``.
        """
        params = self.build_params('pdd.goods.image.upload')
        name = filename or path.rsplit('/', 1)[-1] or 'image.jpg'
        response = await self.transport.request(
            'POST',
            self.upload_url,
            data=params,
            files={'file': (name, content)},
        )
        body = _decode(response.text, response.json)
        self._raise_for_error(body)
        node = body.get('goods_image_upload_response')
        if isinstance(node, Mapping):
            url = _text(node, 'url')
            if url:
                return url
        raise GatewayError('pdd', '上传响应缺少图片 url', payload=dict(body))

    # -- publish -------------------------------------------------

    async def publish(
        self, payload: PublishPayload, *, now: datetime | None = None
    ) -> PublishResult:
        """``pdd.goods.add``; money is converted to cents."""
        biz = self._publish_params(payload)
        body = await self.call('pdd.goods.add', biz, now=now)
        node = body.get('goods_add_response')
        item_id = _text(node, 'goods_id') if isinstance(node, Mapping) else ''
        return PublishResult(
            platform=self.platform,
            item_id=item_id,
            request=biz,
            response=dict(node or {}),
            unsupported=self._unsupported(payload),
        )

    def _publish_params(self, payload: PublishPayload) -> dict[str, Any]:
        biz: dict[str, Any] = {
            'goods_name': payload.title,
            'cat_id': payload.category_id,
            'goods_type': 1,
            'price': price_to_cents(payload.price),
            'sku_list': self._sku_list(payload),
        }
        if payload.desc:
            biz['goods_desc'] = payload.desc
        images = list(payload.images)
        if images:
            biz['carousel_gallery'] = images[:MAX_CAROUSEL]
            biz['image_url'] = images[0]
            if len(images) > 1:
                biz['detail_gallery'] = images[1:][:MAX_DETAIL]
        props = self._goods_properties(payload)
        if props:
            biz['goods_properties'] = props
        return biz

    @staticmethod
    def _goods_properties(payload: PublishPayload) -> list[dict[str, Any]]:
        return [
            {'ref_pid': int(prop.pid), 'vid': int(prop.vid)}
            for prop in payload.props
            if prop.vid
        ]

    @staticmethod
    def _sku_list(payload: PublishPayload) -> list[dict[str, Any]]:
        if not payload.skus:
            return [
                {
                    'price': price_to_cents(payload.price),
                    'multi_price': price_to_cents(payload.price),
                    'quantity': payload.stock,
                    'is_onsale': 1,
                    'limit_quantity': 999,
                }
            ]
        rows: list[dict[str, Any]] = []
        for sku in payload.skus:
            price = price_to_cents(sku.price or payload.price)
            row: dict[str, Any] = {
                'price': price,
                'multi_price': price,
                'quantity': 0 if sku.stock is None else sku.stock,
                'is_onsale': 1,
            }
            if sku.outer_id:
                row['out_sku_sn'] = sku.outer_id
            if sku.image:
                row['thumb_url'] = sku.image
            specs = [int(prop.vid) for prop in sku.props if prop.vid]
            if specs:
                row['spec_id_list'] = str(specs)
                row['sku_properties'] = [
                    {'ref_pid': int(prop.pid), 'vid': int(prop.vid)}
                    for prop in sku.props
                    if prop.vid
                ]
            rows.append(row)
        return rows

    @staticmethod
    def _unsupported(payload: PublishPayload) -> list[str]:
        missing: list[str] = []
        if payload.location_state or payload.location_city:
            missing.append('location')
        if payload.approve_status:
            missing.append('approve_status')
        if len(payload.images) > MAX_CAROUSEL:
            missing.append('images>10')
        extra = set(payload.extra) - {'cost_template_id'}
        missing.extend(sorted(extra))
        return missing


def _decode(text: str, loader: Any) -> Mapping[str, Any]:
    try:
        body = loader()
    except ValueError:
        return {'error_response': {'error_msg': text}}
    if not isinstance(body, Mapping):
        return {'error_response': {'error_msg': text}}
    return body


def _as_param(value: Any) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return str(value)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ('true', '1', 'yes')


def _has_children(row: Mapping[str, Any]) -> bool:
    for key in ('is_leaf', 'has_child', 'has_children'):
        if key in row:
            return not _as_bool(row.get(key))
    return False


__all__ = ['GW', 'OAUTH', 'PddClient', 'UPLOAD', 'price_to_cents']
