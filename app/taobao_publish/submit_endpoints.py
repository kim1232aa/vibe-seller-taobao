"""Endpoint literals from the notes, without an inferred submit wire schema."""

from collections.abc import Mapping, Sequence
from html import unescape
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from app.main_3_4 import http_mtop
from app.taobao_publish.upload import http_origin

TAOBAO_ORIGIN = 'https://item.upload.taobao.com'
TMALL_ORIGIN = 'https://sell.publish.tmall.com'
TAOBAO_V2_SUBMIT_URL = f'{TAOBAO_ORIGIN}/sell/v2/submit.htm'
TAOBAO_SPU_SUBMIT_URL = f'{TAOBAO_ORIGIN}/sell/spuBased/submit.htm'
TAOBAO_AI_ASYNC_URL = f'{TAOBAO_ORIGIN}/sell/ai/asyncOpt.htm'
TAOBAO_V2_PUBLISH_URL = f'{TAOBAO_ORIGIN}/sell/v2/publish.htm'
TAOBAO_PART_EDIT_URL = f'{TAOBAO_ORIGIN}/sell/partEdit/publish.htm'
TAOBAO_PART_EDIT_ALT_URL = (
    'https://item.publish.taobao.com/sell/partEdit/publish.htm'
)
TMALL_SUBMIT_URL = f'{TMALL_ORIGIN}/tmall/submit.htm'
TMALL_STANDARD_SUBMIT_URL = f'{TMALL_ORIGIN}/tmall/standard/submit.htm'
TMALL_PUBLISH_URL = f'{TMALL_ORIGIN}/tmall/publish.htm'
TMALL_ASYNC_URL = f'{TMALL_ORIGIN}/tmall/asyncOpt.htm'
TMALL_UPLOAD_IMAGE_URLS = (
    'https://item.publish.tmall.com/tmall/uploadImage',
    f'{TMALL_ORIGIN}/tmall/uploadImage',
    'https://item.manager.tmall.com/tmall/uploadImage',
    'https://item.upload.tmall.com/tmall/uploadImage',
)
TAOBAO_CATEGORY_CHILDREN_URL = (
    f'{TAOBAO_ORIGIN}/router/asyncOpt.htm?optType=categorySelectChildren'
)
TMALL_CATEGORY_CHILDREN_URL = (
    f'{TMALL_ORIGIN}/router/asyncOpt.htm?optType=categorySelectChildren'
)
THREE_TO_FOUR_IMAGES_URL = f'{TMALL_ORIGIN}/imageCutUtil/threeToFourImages'
WANGPU_DECORATION_URL = (
    'https://sale.taobao.com/dpss/yinhe/upload/uploadImgNew.do'
)
SPU_MODELS_URL = 'https://spu.taobao.com/manager/ajax/getModels.htm'
TMALL_INVENTORY_URL = 'https://inventorymanage.tmall.com/seller/inventoryDetail/searchItemInventory'
TFX_AUTO_LOGIN_URL = 'https://scm.tmall.com/basic/autoLogin'
TFX_UNLINK_URL = (
    'https://channel.cbbs.tmall.com/webapi/product/'
    'distributorProductManage/unLinkChannelProduct'
)
TFX_BRIDGE_UNLINK_URL = (
    'https://import-jingya.taobao.com/api/bridge/tfx-seller-prod/'
    'DistributorBackendItemFacade/unlink'
)
DELIVERY_TEMPLATE_URL = 'https://adpmanager.taobao.com/user/template_setting.htm?fromType=gpfAddTemplate'
TMALL_DETAIL_URL = 'https://detail.tmall.com/item.htm'

MTOP_VERSION = '1.0'
AIGC_SAVEIMAGE_API = 'mtop.tmall.sell.aigc.modelimage.generateimage.saveimage'
GRANT_CATEGORIES_API = (
    'mtop.alibaba.tos.seller.manager.expandbusiness.grantcat.list'
)
GRANT_BRANDS_API = (
    'mtop.alibaba.tos.seller.manager.expandbusiness.grantbrand.list'
)
TAOBAO_BATCH_FAST_EDIT_API = 'mtop.taobao.sell.pc.manage.async'
TMALL_BATCH_FAST_EDIT_API = 'mtop.tmall.sell.pc.manage.async'

FORM_CONTENT_TYPE = 'application/x-www-form-urlencoded;charset=UTF-8'
TOKEN_NAMES = (
    '_tb_token_',
    '_scm_token_',
    'tokenValue',
    'x-xsrf-token',
    'submitToken',
)
# Wire facts read from the reference build's Submit / SubmitToken /
# TfxUnlinkByEdit functions: the five editor DTO sections are not the form;
# the form carries catId, itemId and one jsonBody, plus Tmall-only flags.
LOCAL_FORM_KEYS = (
    'catId',
    'itemId',
    'jsonBody',
    'copyItemMode',
    'globalExtendInfo',
)
# The five Tmall flags are sent with the 4-byte value "null" (Submit writes
# length 0x4 and the pointer to the "null" literal at 0x123e091), not "true".
TMALL_NULL_FLAGS = (
    'isLightCombine',
    'isSetsCombine',
    'combineToNormal',
    'tmSpuPublishType',
    'spu_qf_param',
)
# TfxUnlinkByEdit writes a 1-byte value whose pointer is runtime's
# staticuint64s[0x30], i.e. the ASCII character "0".
COPY_ITEM_MODE_EDIT = '0'
GLOBAL_EXTEND_INFO_TEMPLATE = '{"startTraceId":"%s"}'
RENDER_ID_COOKIE = 'x-gpf-render-trace-id'
SUBMIT_HEADER_NAMES = (
    'accept',
    'referer',
    'x-gpf-renderid',
    'x-gpf-render-trace-id',
    'x-gpf-submit-trace-id',
    'x-requested-with',
    'x-xsrf-token',
)

_ORIGINS = {'taobao': TAOBAO_ORIGIN, 'tmall': TMALL_ORIGIN}
_SUBMIT_URLS = {
    ('taobao', 'v2'): TAOBAO_V2_SUBMIT_URL,
    ('taobao', 'spuBased'): TAOBAO_SPU_SUBMIT_URL,
    ('tmall', 'default'): TMALL_SUBMIT_URL,
    ('tmall', 'standard'): TMALL_STANDARD_SUBMIT_URL,
}
_BATCH_PATHS = {
    ('taobao', 'recycleItem'): '/taobao/recycle/batchFastEdit.htm',
    ('taobao', 'batchUpShelf'): '/taobao/manager/batchFastEdit.htm',
    **dict.fromkeys(
        (
            ('tmall', 'batchUpShelf'),
            ('tmall', 'batchDownShelf'),
            ('tmall', 'batchDelete'),
        ),
        '/tmall/manager/batchFastEdit.htm',
    ),
}

FormFields = Mapping[str, Any] | Sequence[tuple[str, Any]]


def _query(url: str, params: FormFields) -> str:
    pairs = params.items() if isinstance(params, Mapping) else params
    query = urlencode([
        (key, value) for key, value in pairs if value is not None
    ])
    if not query:
        return url
    return url + ('&' if '?' in url else '?') + query


def _origin(platform: str) -> str:
    if platform not in _ORIGINS:
        raise ValueError(f'Unsupported publish platform: {platform}')
    return _ORIGINS[platform]


def submit_url(platform: str = 'taobao', mode: str = 'v2') -> str:
    """Resolve only known create/edit submit variants on the target platform."""
    if platform == 'tmall' and mode in ('v2', 'tmall'):
        mode = 'default'
    if mode in ('spu', 'spu_based'):
        mode = 'spuBased'
    if (url := _SUBMIT_URLS.get((platform, mode))) is None:
        raise ValueError(f'Unsupported submit mode: {platform}/{mode}')
    return url


def publish_page_url(
    platform: str = 'taobao',
    *,
    item_id: str | int | None = None,
    category_id: str | int | None = None,
    from_ai_publish: bool = False,
    part_edit: bool = False,
    alternate: bool = False,
) -> str:
    _origin(platform)
    if part_edit:
        if platform != 'taobao' or item_id is None or item_id == '':
            raise ValueError('Part edit requires a Taobao item ID')
        url = TAOBAO_PART_EDIT_ALT_URL if alternate else TAOBAO_PART_EDIT_URL
        return _query(url, {'itemId': item_id})
    if alternate:
        raise ValueError('Alternate host is only known for Taobao part edit')
    url = TMALL_PUBLISH_URL if platform == 'tmall' else TAOBAO_V2_PUBLISH_URL
    return _query(
        url,
        {
            'itemId': item_id,
            'catId': category_id,
            'fromAIPublish': 'true' if from_ai_publish else None,
        },
    )


def router_url(platform: str, path: str, **query: Any) -> str:
    if not re.fullmatch(r'[A-Za-z0-9]+(?:[A-Za-z0-9_-]*)(?:\.htm)?', path):
        raise ValueError('Expected a relative router entry name')
    return _query(f'{_origin(platform)}/router/{path}', query)


def category_children_url(
    platform: str = 'taobao', parent_id: str | int | None = None,
) -> str:
    return router_url(
        platform, 'asyncOpt.htm', optType='categorySelectChildren',
        parent_cid=parent_id,
    )


def async_opt_url(platform: str, **query: Any) -> str:
    _origin(platform)
    url = TAOBAO_AI_ASYNC_URL if platform == 'taobao' else TMALL_ASYNC_URL
    return _query(url, query)


def tmall_select_prop_url(category_id: str | int) -> str:
    return async_opt_url('tmall', optType='selectProp', catId=category_id)


def three_to_four_images_url(render_trace: str) -> str:
    return _query(THREE_TO_FOUR_IMAGES_URL, {'gpfRenderTrace': render_trace})


def tmall_upload_image_url(host: str = 'sell.publish.tmall.com') -> str:
    url = f'https://{host}/tmall/uploadImage'
    if url not in TMALL_UPLOAD_IMAGE_URLS:
        raise ValueError('Unsupported Tmall upload host')
    return url


def wangpu_decoration_upload_url(
    *, template_id: str | int, form_def_id: str | int, domain_id: str | int
) -> str:
    """Require the current shop's template identifiers, not captured values."""
    return _query(
        WANGPU_DECORATION_URL,
        {
            'templateId': template_id,
            'fieldKey': 'sc_item_img_800_800_scene',
            'formDefId': form_def_id,
            'domainId': domain_id,
            'domainType': 1001,
            'bizId': 5,
            'bizType': 22,
        },
    )


def spu_models_url() -> str:
    return _query(SPU_MODELS_URL, [('ac', 'table'), ('ac', 'pagination')])


def tmall_inventory_url(category: str | int, page: int, size: int = 200) -> str:
    return _query(
        TMALL_INVENTORY_URL,
        {
            'category': category,
            'currentPage': page,
            'pageSize': size,
        },
    )


def tmall_detail_url(item_id: str | int) -> str:
    return _query(TMALL_DETAIL_URL, {'id': item_id})


def batch_fast_edit_path(platform: str, operation: str) -> str:
    """Known MTOP inner URL; its item-ID field is still unverified."""
    if (path := _BATCH_PATHS.get((platform, operation))) is None:
        raise ValueError(f'Unsupported batch edit: {platform}/{operation}')
    return _query(path, {'optType': operation, 'action': 'submit'})


def mtop_url(api: str, version: str = MTOP_VERSION) -> str:
    if not re.fullmatch(r'[a-z0-9]+(?:\.[a-z0-9]+)+', api) or not re.fullmatch(
        r'[0-9]+\.[0-9]+', version
    ):
        raise ValueError('Invalid MTOP API or version')
    return f'{http_mtop.BASE_URL}/{api}/{version}/'


AIGC_SAVEIMAGE_URL = mtop_url(AIGC_SAVEIMAGE_API)
GRANT_CATEGORIES_URL = mtop_url(GRANT_CATEGORIES_API)
GRANT_BRANDS_URL = mtop_url(GRANT_BRANDS_API)
TAOBAO_BATCH_FAST_EDIT_URL = mtop_url(TAOBAO_BATCH_FAST_EDIT_API)
TMALL_BATCH_FAST_EDIT_URL = mtop_url(TMALL_BATCH_FAST_EDIT_API)


class _TokenElements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tokens: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag in ('input', 'meta'):
            fields = dict(attrs)
            name = fields.get('name') or fields.get('id')
            value = fields.get('value' if tag == 'input' else 'content')
            if name in TOKEN_NAMES and value:
                self.tokens.setdefault(name, value)


def extract_publish_page_tokens(
    html: str,
    cookies: Mapping[str, str] | Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """Recognize the named page token slots; no aliases or token generation."""
    parser = _TokenElements()
    parser.feed(html)
    parser.close()
    tokens = parser.tokens
    for name in TOKEN_NAMES:
        for match in re.finditer(
            rf"""(?<![\w$-])["']?{re.escape(name)}["']?\s*[:=]\s*"""
            r"""(?P<q>["'])(?P<value>.*?)(?P=q)""",
            html,
        ):
            if match['value']:
                tokens.setdefault(name, unescape(match['value']))
                break
    jar: dict[str, Any] = {}
    if isinstance(cookies, Mapping):
        jar = dict(cookies)
    else:
        for entry in cookies or ():
            cname, cval = entry.get('name'), entry.get('value')
            if isinstance(cname, str) and isinstance(cval, str) and cval:
                jar[cname] = cval
    for name in TOKEN_NAMES:
        value = jar.get(name)
        if (
            isinstance(value, str)
            and value
            and (name == '_tb_token_' or name not in tokens)
        ):
            tokens[name] = value
    return tokens


def _form_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ''
    if isinstance(value, (bool, dict, list, tuple)):
        return json.dumps(
            value, ensure_ascii=False, separators=(',', ':'), allow_nan=False
        )
    if isinstance(value, (int, float)):
        return str(value)
    raise TypeError('Unsupported submit form value')


def build_submit_form_body(
    fields: FormFields, *, page_fields: FormFields = ()
) -> str:
    """Merge explicitly named form controls, preserving untouched duplicates.

    Go FormatSubmitData's wire names remain unverified (§18.4). The caller
    must provide verified names and choose where to encode the editor values;
    this helper never inserts the five DTO sections or token field names.
    """
    overrides = list(fields.items() if isinstance(fields, Mapping) else fields)
    old = (
        page_fields.items() if isinstance(page_fields, Mapping) else page_fields
    )
    names = {key for key, _ in overrides}
    pairs = [(key, value) for key, value in old if key not in names] + overrides
    if any(not isinstance(key, str) or not key for key, _ in pairs):
        raise ValueError('Submit form field names must be nonempty strings')
    return urlencode([(key, _form_value(value)) for key, value in pairs])


async def fetch_grant_categories(
    session_cookies: Mapping[str, str],
    data: Mapping[str, Any] | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> http_mtop.MtopResponse:
    """Uses the repo's POST MTOP client; the notes only observe the GET URL."""
    options = {} if client is None else {'client': client}
    return await http_mtop.call_mtop(
        GRANT_CATEGORIES_API,
        MTOP_VERSION,
        data or {},
        session_cookies,
        **options,
    )


async def fetch_grant_brands(
    session_cookies: Mapping[str, str],
    data: Mapping[str, Any] | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> http_mtop.MtopResponse:
    """Uses the repo's POST MTOP client; the notes only observe the GET URL."""
    options = {} if client is None else {'client': client}
    return await http_mtop.call_mtop(
        GRANT_BRANDS_API, MTOP_VERSION, data or {}, session_cookies, **options
    )


_ID_FIELDS = frozenset(('itemNewId', 'itemNewID', 'ItemNewID', 'item_new_id'))
_ALLOWED_HEADERS = frozenset(SUBMIT_HEADER_NAMES)
_SECRET_NAME = (
    r'[\w-]*(?:cookie|token|session|x5sec|password|auth|signature|secret|'
    r'credential|api[_-]?key|_m_h5_tk|gpf[-_](?:render|submit))[\w-]*'
)
_SECRET_FIELD = re.compile(_SECRET_NAME + r'|headers', re.IGNORECASE)
_SENSITIVE = re.compile(
    rf"""(?i)({_SECRET_NAME}["']?\s*[:=]\s*)"""
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s&<>,}]+)"""
)
_SECRET_HEADER = re.compile(
    r'(?im)(\b(?:set-cookie|cookie|authorization|proxy-authorization)'
    r'\s*:\s*)[^\r\n]+'
)
_SENSITIVE_HTML_ELEMENT = re.compile(r'(?i)<(?:input|meta)\b[^>]*>')
_SENSITIVE_HTML_FIELD = re.compile(
    rf"""(?i)\b(?:name|id|http-equiv)\s*=\s*["']?{_SECRET_NAME}(?=[\s"'/>])"""
)
_STRUCTURED_SECRET = re.compile(
    rf"""(?i)["']?(?:{_SECRET_NAME}|headers)["']?\s*[:=]\s*(?:\[|\{{)"""
)
_INVALID_RESPONSE = object()


def same_origin(left: str, right: str) -> bool:
    try:
        return http_origin(left) == http_origin(right)
    except ValueError:
        return False


def valid_submit_action(action: str, endpoint: str) -> bool:
    return (
        same_origin(action, endpoint)
        and urlsplit(action).path == urlsplit(endpoint).path
    )


def submit_request_headers(*sources: Mapping[str, str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for source in sources:
        for key, value in source.items():
            name = key.lower()
            if not isinstance(value, str) or '\r' in value or '\n' in value:
                raise ValueError('Invalid browser submit header value')
            if name == 'content-type' and value == FORM_CONTENT_TYPE:
                continue
            if name not in _ALLOWED_HEADERS:
                raise ValueError('Unsupported browser submit header')
            values[name] = value
    return {**values, 'Content-Type': FORM_CONTENT_TYPE}


def _usable_header_value(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and '\r' not in value
        and '\n' not in value
    )


def build_local_submit_headers(
    page_headers: Mapping[str, str],
) -> dict[str, str]:
    """Return only header names allowed by the reference Submit path.

    It maps the ``x-gpf-render-trace-id`` cookie to ``x-gpf-renderid`` and
    sends CSRF as ``x-xsrf-token``. The browser handles normal cookies.
    """
    allowed = {name.lower(): name for name in SUBMIT_HEADER_NAMES}
    out: dict[str, str] = {}
    for key, value in page_headers.items():
        canonical = allowed.get(key.lower())
        if canonical is not None and _usable_header_value(value):
            out[canonical] = value
    return out


_CSRF_TOKEN_OBJECT = re.compile(r'\bwindow\.csrfToken\s*=\s*\{([^{}]*)\}')
_CSRF_TOKEN_NAME = re.compile(
    r"""(?<![\w$-])["']?tokenName["']?\s*:\s*(["'])x-xsrf-token\1""",
    re.IGNORECASE,
)


def _scoped_publish_cookies(
    cookies: Sequence[Mapping[str, Any]], url: str
) -> list[tuple[tuple[int, int], str, str]]:
    target = urlsplit(url)
    host, target_path = target.hostname or '', target.path or '/'
    rows = []
    for row in cookies:
        if not isinstance(row, Mapping):
            continue
        name, domain, path, value = (
            row.get('name'),
            row.get('domain'),
            row.get('path'),
            row.get('value'),
        )
        if (
            not isinstance(name, str)
            or not isinstance(domain, str)
            or not isinstance(path, str)
            or not path.startswith('/')
            or not isinstance(value, str)
            or not _usable_header_value(value)
            or (row.get('secure') and target.scheme != 'https')
        ):
            continue
        domain = domain.lower()
        bare_domain = domain.removeprefix('.')
        if host != bare_domain and not (
            domain.startswith('.') and host.endswith(domain)
        ):
            continue
        if target_path != path and not target_path.startswith(
            path if path.endswith('/') else path + '/'
        ):
            continue
        rows.append(((len(path), len(bare_domain)), name, value))
    return sorted(rows, key=lambda row: row[0], reverse=True)


def _scoped_publish_cookie(
    cookies: Sequence[Mapping[str, Any]], name: str, url: str
) -> str:
    return next(
        (
            value
            for _, key, value in _scoped_publish_cookies(cookies, url)
            if key == name
        ),
        '',
    )


def resolve_local_submit_headers(
    html: str,
    cookies: Sequence[Mapping[str, Any]],
    *,
    page_url: str,
    endpoint: str,
) -> dict[str, str]:
    """Map the rendered page's tokens onto the reference header names."""
    render = _scoped_publish_cookie(cookies, RENDER_ID_COOKIE, page_url)
    xsrf = ''
    for match in _CSRF_TOKEN_OBJECT.finditer(html):
        if _CSRF_TOKEN_NAME.search(match[1]):
            value = extract_publish_page_tokens(match[1]).get('tokenValue', '')
            if _usable_header_value(value):
                xsrf = value
                break
    if not xsrf:
        tokens = extract_publish_page_tokens(_CSRF_TOKEN_OBJECT.sub('', html))
        xsrf = next(
            (
                value
                for value in (
                    _scoped_publish_cookie(cookies, 'x-xsrf-token', endpoint),
                    tokens.get('x-xsrf-token', ''),
                    _scoped_publish_cookie(cookies, 'XSRF-TOKEN', endpoint),
                    tokens.get('tokenValue', ''),
                    _scoped_publish_cookie(cookies, 'tokenValue', endpoint),
                )
                if _usable_header_value(value)
            ),
            '',
        )
    return build_local_submit_headers({
        'x-gpf-renderid': render,
        'x-xsrf-token': xsrf,
        'referer': page_url,
    })


def submit_response_redactions(
    html: str,
    cookies: Sequence[Mapping[str, Any]],
    headers: Mapping[str, str],
    endpoint: str,
) -> dict[str, str]:
    tokens = extract_publish_page_tokens(html)
    tokens.update({
        name: headers[name]
        for name in ('x-gpf-renderid', 'x-xsrf-token')
        if name in headers
    })
    tokens.update({
        f'cookie-{index}': value
        for index, (_, _, value) in enumerate(
            _scoped_publish_cookies(cookies, endpoint)
        )
        if len(value) >= 6
    })
    return tokens


def diagnostic_body(text: str, tokens: Mapping[str, str]) -> str:
    """Remove known secrets and named sensitive response fields."""
    values = sorted(
        {v for v in tokens.values() if isinstance(v, str) and v},
        key=lambda value: (-len(value), value),
    )
    known = re.compile('|'.join(map(re.escape, values))) if values else None

    def clean_text(value: str) -> str:
        clean = _SENSITIVE_HTML_ELEMENT.sub(
            lambda match: (
                '[redacted]'
                if _SENSITIVE_HTML_FIELD.search(match[0])
                else match[0]
            ),
            unescape(value),
        )
        clean = _SECRET_HEADER.sub(r'\1[redacted]', clean)
        clean = _SENSITIVE.sub(r'\1[redacted]', clean)
        return known.sub('[redacted]', clean) if known else clean

    def clean_json(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                clean_text(key): '[redacted]'
                if _SECRET_FIELD.fullmatch(key)
                else clean_json(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [clean_json(item) for item in value]
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            clean = clean_text(str(value))
            return value if clean == str(value) else clean
        return value

    try:
        data = _decode_submit_response(text, reject_duplicates=False)
        if data is not _INVALID_RESPONSE:
            return json.dumps(
                clean_json(data), ensure_ascii=False, separators=(',', ':')
            )
    except RecursionError:
        return '[响应嵌套过深，正文未保留]'
    if _STRUCTURED_SECRET.search(unescape(text)):
        return '[响应包含无法解析的敏感字段，正文未保留]'
    return clean_text(text)


def _decode_submit_response(
    body: str, *, reject_duplicates: bool = True
) -> Any:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError('Duplicate keys in submit response')
        return fields

    text = body.strip()
    wrapper = re.fullmatch(r'[\w.$]+\s*\((.*)\)\s*;?', text, re.DOTALL)
    try:
        return json.loads(
            wrapper[1] if wrapper else text,
            object_pairs_hook=unique_object if reject_duplicates else None,
        )
    except (ValueError, RecursionError):
        return _INVALID_RESPONSE


def parse_submit_response(body: str) -> Any:
    """Decode JSON/JSONP without silently accepting conflicting object keys."""
    data, _ = parse_submit_response_with_status(body)
    return data


def parse_submit_response_with_status(body: str) -> tuple[Any, bool]:
    data = _decode_submit_response(body)
    return (None, False) if data is _INVALID_RESPONSE else (data, True)


def describe_submit_response(
    data: Any, *, status: int | None, json_parsed: bool, source_id: str
) -> str:
    scopes = submit_response_objects(data)
    if isinstance(data, Mapping) and isinstance(data.get('result'), Mapping):
        scopes += (data['result'],)
    status_keys = {
        'success',
        'ret',
        'error',
        'errorCode',
        'errCode',
        'errMsg',
        'errorMessage',
        'globalMessage',
    }
    id_keys = _ID_FIELDS | {'itemId', 'newItemId'}
    present = {key for scope in scopes for key in scope.keys() & status_keys}
    if any(
        isinstance(models := scope.get('models'), Mapping)
        and 'globalMessage' in models
        for scope in scopes
    ):
        present.add('models.globalMessage')
    ids = {key for scope in scopes for key in scope.keys() & id_keys}
    source_echo = any(
        str(scope[key]) == source_id
        for scope in scopes
        for key in scope.keys() & id_keys
        if type(scope[key]) in (str, int)
    )
    return (
        f'HTTP {status if status is not None else "未知（页面内置提交）"}，'
        f'JSON 解析={"是" if json_parsed else "否"}，'
        f'成功/错误字段={"、".join(sorted(present)) or "无"}，'
        f'ID 字段={"、".join(sorted(ids)) or "无"}，'
        f'等于源商品 ID={"是" if source_echo else "否"}'
    )


def submit_response_objects(data: Any) -> tuple[Mapping[str, Any], ...]:
    objects = (data, data.get('data')) if isinstance(data, Mapping) else ()
    return tuple(obj for obj in objects if isinstance(obj, Mapping))


def has_unclassified_notice(data: Any) -> bool:
    for obj in submit_response_objects(data):
        models = obj.get('models')
        message = models.get('globalMessage') if isinstance(models, Mapping) else None
        if isinstance(message, Mapping) and (kind := message.get('type')):
            if kind not in ('success', 'error'):
                return True
    return False


def submit_data_has_error(data: Any, *, include_unclassified: bool = True) -> bool:
    for obj in submit_response_objects(data):
        if 'success' in obj and obj['success'] is not True:
            return True
        if any(
            obj.get(k) not in (None, '', 0, '0', False)
            for k in ('error', 'errorCode', 'errCode')
        ):
            return True
        if 'ret' in obj:
            ret = obj['ret']
            if (
                not isinstance(ret, list)
                or not ret
                or not all(
                    isinstance(code, str)
                    and code.partition('::')[0] == 'SUCCESS'
                    for code in ret
                )
            ):
                return True
        models = obj.get('models')
        if isinstance(models, Mapping):
            gm = models.get('globalMessage')
            if isinstance(gm, Mapping):
                gm_type = gm.get('type')
                if gm_type == 'error' or (include_unclassified and gm_type and gm_type != 'success'):
                    return True
            if models.get('formError'):
                return True
    return False


def extract_created_item_id(data: Any, *, source_id: str) -> str | None:
    """Accept only a unique explicit new ID; never guess from itemId or HTML."""
    ids = set()
    for obj in submit_response_objects(data):
        for key in obj.keys() & _ID_FIELDS:
            value = obj[key]
            if not isinstance(value, (str, int)) or not re.fullmatch(
                r'[1-9][0-9]{0,39}', str(value)
            ):
                return None
            ids.add(str(value))
    return next(iter(ids)) if len(ids) == 1 and source_id not in ids else None


def live_text_controls(
    raw: Mapping[str, Any], tokens: Mapping[str, str]
) -> tuple[tuple[str, str], ...]:
    """Fill only existing, empty, named token controls on the page."""
    result = []
    for key, value in raw.get('fields', ()):
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError('Expected text controls from the live form')
        result.append((key, value or tokens.get(key, value)))
    return tuple(result)


def is_image_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    url = f'https:{value}' if value.startswith('//') else value
    return same_origin(url, url)
