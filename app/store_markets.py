"""Market defaults apply on store creation, never to existing rows."""

import json

_DEFAULT_COUNTRY = {
    'taobao': 'CN',
    'tmall': 'CN',
    'pdd': 'CN',
    'amazon': 'US',
    'noon': 'AE',
}


def default_markets(platforms: list[str]) -> dict[str, list[str]]:
    return {
        platform: [country]
        if (country := _DEFAULT_COUNTRY.get(platform))
        else []
        for platform in platforms
    }


def markets_for_update(
    platforms: list[str] | None,
    countries: list[str] | None,
    platform_countries: dict[str, list[str]] | None,
    *,
    saved: dict[str, list[str]],
    legacy_platforms: list[str],
    legacy_countries: list[str],
) -> dict[str, list[str]] | None:
    """Apply explicit sites and keep saved sites on retained marketplaces."""
    if platform_countries is not None:
        return platform_countries
    current_platforms = list(saved) if saved else legacy_platforms
    selected = current_platforms if platforms is None else platforms
    if countries is not None and len(selected) == 1:
        return {selected[0]: countries}
    if platforms is None:
        return None
    if len(legacy_platforms) == 1 and not saved:
        saved = {legacy_platforms[0]: legacy_countries}
    if not saved and len(selected) > 1 and (
        countries is not None
        or (legacy_countries and set(selected) & set(legacy_platforms))
    ):
        return {}
    return {
        platform: saved.get(platform, sites)
        for platform, sites in default_markets(selected).items()
    }


def row_default_countries(context) -> str:
    values = context.get_current_parameters()
    markets = json.loads(values.get('platform_countries') or '{}')
    if not markets:
        markets = default_markets(
            json.loads(values.get('platforms') or '["taobao"]')
        )
    return json.dumps(
        list(dict.fromkeys(c for cs in markets.values() for c in cs))
    )


def domestic_task_guidance(platforms: list[str]) -> str:
    parts = []
    if any(p in ('taobao', 'tmall') for p in platforms):
        parts.append(
            '淘宝/天猫：本店千牛入口 https://myseller.taobao.com/ 。'
            '参考 knowledge/project/common/taobao-workbenches.md。'
            '可从商品 ID、SKU 库存、付款金额、退款和主图审核入手；'
            '先给本店清单或预览，发布以平台回读为准。'
        )
    if 'pdd' in platforms:
        parts.append(
            '拼多多：本店商家后台 https://mms.pinduoduo.com/ 。'
            '参考 knowledge/project/common/pdd-sites.md。'
            '可根据商家提供的脱敏商品、库存或退款表做分析；'
            '各项金额以导出表注明的单位为准。未提供数据时说明需要的列。'
            '千牛流程不适用于拼多多，不承诺后台上架、改价、退款或回写。'
        )
    return '\n\n' + '\n'.join(parts) if parts else ''
