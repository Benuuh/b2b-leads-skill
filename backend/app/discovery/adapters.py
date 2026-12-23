"""数据源适配器（spec b2b-leads-2.6 §3.1）。

把"查询条件"翻译成"候选公司列表"：

    输入：{ countries: ["US"], industry: "air freight forwarding", keywords: [], limit: 200 }
    输出：[{ name, domain?, country, city?, source, source_ref, raw }]

三个公开免费源：
- ``eu_ted``            欧盟招标公告库 TED Search API（正在公开采购的机构/企业）
- ``eurostat_comext``   欧盟贸易统计（HS 编码进口金额与趋势 → 国家/品类优先级信号）
- ``google_places``     Google Places Text Search（国家+行业+城市捞实体企业；需 API key）

覆盖不到东南亚，2.6 不解决，记进遗留（§7）。

失败处理（§3.1.6）由 service 层实现：source_error / source_empty /
source_limit / source_parse_error；本轮可用来源全部失败 → run 置 ``partial_no_source``。
"""
from __future__ import annotations

import json
import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from ..errors import AppError
from ..web.http import safe_http
from .registry import CANADA_IMPORTERS_URL, OUTDOOR_RETAILER_URL

USER_TIMEOUT_HINT = 'adapter 请求超时或被拒；记 source_error，不阻塞其他源'

TED_SEARCH_URL = 'https://api.ted.europa.eu/v3/notices/search'
PLACES_TEXT_SEARCH_URL = 'https://places.googleapis.com/v1/places:searchText'
# Eurostat Comext："EU trade since 1988 by HS2-4-6 and CN8"（ds-045409）。
# 维度：freq/reporter/partner/product/flow/time；数值单位千欧元。
EUROSTAT_COMEXT_URL = ('https://ec.europa.eu/eurostat/api/comext/dissemination'
                       '/statistics/1.0/data/ds-045409')

# Eurostat data endpoints accept one ``time`` value per request in this
# adapter. The multi-period contract is not verified against the live API, so
# keep the serial path and cache each (geo, partner, product, period) answer
# instead of silently treating every error as "no data for that month".
_EUROSTAT_CACHE = {}
_EUROSTAT_CACHE_LIMIT = 1000


def _eurostat_cached(url, key):
    if key in _EUROSTAT_CACHE:
        return _EUROSTAT_CACHE[key]
    if len(_EUROSTAT_CACHE) >= _EUROSTAT_CACHE_LIMIT:
        _EUROSTAT_CACHE.clear()
    data = _api_json(url)[1]
    _EUROSTAT_CACHE[key] = data
    return data


def _api_json(url: str, *, method: str = 'GET', body: dict | None = None,
              headers: dict | None = None) -> tuple[int, dict]:
    """有界公开 API JSON 调用；复用 safe_http 的 DNS 固定、robots 与限流路径。"""
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
    merged = {'Accept': 'application/json'}
    if body is not None:
        merged['Content-Type'] = 'application/json'
    merged.update(headers or {})
    page = safe_http(url, method=method, body=payload, headers=merged, delay=1)
    text = page.get('html') or page.get('text') or ''  # JSON 用原始响应文本，避免实体转义
    try:
        return page.get('http_status', 200), json.loads(text)
    except json.JSONDecodeError as error:
        raise AppError('SOURCE_PARSE_ERROR', '数据源返回了无法解析的 JSON',
                       details={'url': url}) from error


def _query_text(industry: str, keywords: list[str]) -> str:
    words = [str(industry or '').strip()] + [str(item).strip() for item in (keywords or [])]
    return ' '.join(dict.fromkeys(word for word in words if word))


def effective_hs(query: dict) -> str | None:
    """Explicit ``hs`` wins; a 4-6 digit keyword is an explicit HS request too.

    No default HS code is ever injected: statistics sources skip when this is
    None (spec §2: remove the default HS 84).
    """
    explicit = str(query.get('hs') or '').strip()
    if explicit:
        digits = re.sub(r'[^0-9]', '', explicit)
        return digits or None
    for keyword in query.get('keywords') or []:
        text = str(keyword or '').strip()
        match = re.search(r'(?<![0-9A-Za-z])([0-9]{4,6})(?![0-9A-Za-z])', text)
        if match and not (len(match.group(1)) == 4 and 2010 <= int(match.group(1)) <= 2100):
            return match.group(1)
    return None


def effective_partner(query: dict) -> str | None:
    value = str(query.get('partner') or '').strip().upper()
    return value or None


def _stable_token(*parts) -> str:
    """Stable, opaque source identifier for rows without an original ID."""
    material = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def _iso2(value) -> str:
    """Country label/code from a public table -> ISO 3166-1 alpha-2 (or '')."""
    text = re.sub(r'\s+', ' ', str(value or '').strip())
    if not text:
        return ''
    upper = text.upper()
    special = {
        'USA': 'US', 'U.S.A.': 'US', 'UNITED STATES': 'US',
        'UNITED STATES OF AMERICA': 'US', 'CANADA': 'CA',
        'UNITED KINGDOM': 'GB', 'UK': 'GB', 'SOUTH KOREA': 'KR',
        'HONG KONG (SAR CHINA)': 'HK', 'HONG KONG': 'HK',
    }
    if upper in special:
        return special[upper]
    if len(upper) == 2 and upper.isalpha():
        return upper
    try:
        import pycountry
        alpha3 = pycountry.countries.get(alpha_3=upper)
        if alpha3:
            return alpha3.alpha_2
        found = pycountry.countries.lookup(text)
        return found.alpha_2
    except Exception:
        return ''


def _ted_values(value) -> list[str]:
    """TED i18n fields -> one language's name list (English preferred)."""
    if isinstance(value, dict):
        for key in ('eng', 'en', 'fra'):
            if value.get(key):
                return _ted_values(value[key])
        for item in value.values():
            names = _ted_values(item)
            if names:
                return names
        return []
    if isinstance(value, list):
        names = []
        for item in value:
            for name in _ted_values(item):
                if name not in names:
                    names.append(name)
        return names
    text = str(value or '').strip()
    return [text] if text else []


def _clean_header(text: str) -> str:
    """Collapse whitespace and strip footnote superscript noise for matching."""
    value = re.sub(r'\s+', ' ', str(text or '').strip())
    return value


ISO2_TO_ISO3 = {
    'AT': 'AUT', 'BE': 'BEL', 'BG': 'BGR', 'HR': 'HRV', 'CY': 'CYP', 'CZ': 'CZE',
    'DK': 'DNK', 'EE': 'EST', 'FI': 'FIN', 'FR': 'FRA', 'DE': 'DEU', 'GR': 'GRC',
    'HU': 'HUN', 'IE': 'IRL', 'IT': 'ITA', 'LV': 'LVA', 'LT': 'LTU', 'LU': 'LUX',
    'MT': 'MLT', 'NL': 'NLD', 'PL': 'POL', 'PT': 'PRT', 'RO': 'ROU', 'SK': 'SVK',
    'SI': 'SVN', 'ES': 'ESP', 'SE': 'SWE',
}


def _ted_value(value) -> str:
    """TED 字段可能是 {'eng': ['...']} 或列表或标量；取英文优先。"""
    if isinstance(value, dict):
        for key in ('eng', 'en', 'fra'):
            if value.get(key):
                return _ted_value(value[key])
        for item in value.values():
            text = _ted_value(item)
            if text:
                return text
        return ''
    if isinstance(value, list):
        return _ted_value(value[0]) if value else ''
    return str(value or '').strip()


def discover_eu_ted(query: dict) -> list[dict]:
    """TED 公开招标公告：采购方、中标方分角色保存，并另存公告事件。

    专家查询语法：``buyer-country in (DEU) AND FT ~ "关键词"``（实测 v3 API）。
    """
    countries = [str(item).upper() for item in (query.get('countries') or []) if len(str(item)) == 2]
    limit = max(1, min(int(query.get('limit') or 50), 200))
    text = _query_text(query.get('industry'), query.get('keywords')) or 'supply'
    clauses = []
    iso3 = [ISO2_TO_ISO3[code] for code in countries if code in ISO2_TO_ISO3]
    if iso3:
        clauses.append('buyer-country in (' + ', '.join(iso3[:10]) + ')')
    clauses.append(f'FT ~ "{text}"')
    body = {
        'query': ' AND '.join(clauses),
        'fields': ['notice-title', 'buyer-name', 'buyer-country', 'publication-number',
                   'winner-partname', 'winner-country', 'winner-identifier',
                   'notice-type', 'publication-date'],
        'limit': limit, 'page': 1,
    }
    _, data = _api_json(TED_SEARCH_URL, method='POST', body=body)
    results = []
    for notice in (data.get('notices') or [])[:limit]:
        fields = notice.get('fields') or notice
        pub = _ted_value(fields.get('publication-number')) or str(notice.get('id') or '')
        if not pub:
            continue
        buyers = _ted_values(fields.get('buyer-name'))
        winners = _ted_values(fields.get('winner-partname'))
        buyer_countries = _ted_values(fields.get('buyer-country'))
        country = _iso2(buyer_countries[0]) if buyer_countries else ''
        title = _ted_value(fields.get('notice-title'))
        notice_type = _ted_value(fields.get('notice-type'))
        publication_date = _ted_value(fields.get('publication-date'))
        notice_year = int(publication_date[:4]) if publication_date[:4].isdigit() else None
        winner_countries = _ted_values(fields.get('winner-country'))
        winner_identifiers = _ted_values(fields.get('winner-identifier'))
        parties = []
        for index, name in enumerate(buyers):
            # First buyer keeps the historical source_ref for compatibility.
            ref = 'ted:' + pub if index == 0 else f'ted:{pub}:buyer:{index}'
            results.append({
                'name': name[:500], 'domain': None, 'country': country, 'city': None,
                'role': 'buyer', 'record_kind': 'entity', 'source': 'eu_ted', 'source_ref': ref,
                'source_url': f'https://ted.europa.eu/en/notice/{pub}',
                'fields': {'notice_type': notice_type, 'publication_date': publication_date,
                           'publication_number': pub, 'party_role': 'buyer',
                           'caveat': '公告只说明当时的采购角色，不能推断当前采购意向'},
                'raw': notice,
            })
            parties.append({'name': name[:500], 'role': 'buyer', 'country': country,
                            'source_ref': ref})
        for index, name in enumerate(winners):
            ref = f'ted:{pub}:winner:{index}'
            wcountry = _iso2(winner_countries[index]) if index < len(winner_countries) else ''
            wident = winner_identifiers[index] if index < len(winner_identifiers) else None
            results.append({
                'name': name[:500], 'domain': None, 'country': wcountry, 'city': None,
                'role': 'supplier', 'record_kind': 'entity', 'source': 'eu_ted', 'source_ref': ref,
                'source_url': f'https://ted.europa.eu/en/notice/{pub}',
                'fields': {'notice_type': notice_type, 'publication_date': publication_date,
                           'publication_number': pub, 'party_role': 'supplier',
                           'caveat': '中标公告的中标方不等于商品买家；仅证明当时角色',
                           **({'winner_identifier': wident} if wident else {})},
                'raw': notice,
            })
            parties.append({'name': name[:500], 'role': 'supplier', 'country': wcountry,
                            'source_ref': ref})
        results.append({
            'record_kind': 'event', 'source': 'eu_ted', 'source_ref': f'ted:{pub}:event',
            'event_type': notice_type or 'ted-notice',
            'event_year': notice_year, 'event_date': publication_date[:10] or None,
            'title': title[:1000] or None,
            'parties': parties,
            'source_url': f'https://ted.europa.eu/en/notice/{pub}',
            'fields': {'publication_number': pub, 'notice_type': notice_type,
                       'publication_date': publication_date},
            'raw': notice,
        })
    return results


def discover_eurostat_comext(query: dict) -> list[dict]:
    """Eurostat Comext：某 reporter 从 partner 进口某 HS 编码的月度金额与趋势。

    产出的是 market_stat 市场统计，不是公司候选，也不进待核企业池——
    每条代表一个进口流（国家 × 月份）的金额。没有指定 HS 时跳过，不默认 84。
    """
    countries = [str(item).upper() for item in (query.get('countries') or []) if len(str(item)) == 2]
    if not countries:
        return []
    limit = max(1, min(int(query.get('limit') or 50), 200))
    product = effective_hs(query)
    if not product:
        return []
    partner = (effective_partner(query) or 'CN')[:2]
    now = datetime.now(timezone.utc)
    months = []
    year, month = now.year, now.month
    for _ in range(6):  # 近 6 个月：金额与趋势（§3.1.2）
        months.append(f'{year}-{month:02d}')
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    results = []
    consecutive_failures = 0
    for geo in countries[:5]:
        for period in months:
            if len(results) >= limit:
                break
            url = (f'{EUROSTAT_COMEXT_URL}?format=JSON&freq=M&reporter={geo}'
                   f'&partner={partner}&product={product}&flow=1&time={period}')
            key = (geo, partner, product, period)
            try:
                data = _eurostat_cached(url, key)
            except AppError:
                consecutive_failures += 1
                # A single unpublished month is not a source outage. Repeated
                # failures with no usable result are classified for the caller.
                if consecutive_failures >= 3 and not results:
                    raise AppError('SOURCE_ERROR', 'Eurostat 连续请求失败；保留串行路径并停止该源',
                                   details={'source': 'eurostat_comext', 'failures': consecutive_failures})
                continue
            consecutive_failures = 0
            value = data.get('value') or {}
            for index, amount in value.items():
                results.append({
                    'record_kind': 'market_stat', 'source': 'eurostat_comext',
                    'source_ref': f'eurostat:ds-045409/{geo}/{partner}/HS{product}/{period}',
                    'metric': 'import_value_thousand_eur', 'value': amount,
                    'unit': 'thousand_eur', 'geography': geo, 'partner': partner,
                    'product_code': product, 'period': period, 'label': data.get('label'),
                    'source_url': url,
                    'fields': {'flow': 'imports', 'freq': 'M', 'reporter': geo},
                    'raw': {'reporter': geo, 'partner': partner, 'product': product,
                            'time': period, 'amount_thousand_eur': amount, 'label':
                            data.get('label')},
                })
                break  # 每个时间段取一个聚合值
    return results[:limit]


def _google_places_post(url: str, body: dict, headers: dict) -> dict:
    """POST to the fixed Google Places endpoint via the normal system proxy.

    ``safe_http`` pins public DNS addresses and intentionally ignores proxies;
    some networks can only reach Google endpoints through a system proxy.  This
    helper is deliberately limited to the fixed Places endpoint.  It still
    checks robots.txt, uses certifi's CA bundle and sends an explicit research UA.
    """
    import urllib.error
    import urllib.request
    import ssl
    from urllib.robotparser import RobotFileParser
    from ..web.http import USER_AGENT

    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    proxies = urllib.request.getproxies()
    handlers = [urllib.request.HTTPSHandler(context=context)]
    if proxies.get('https') or proxies.get('http'):
        handlers.append(urllib.request.ProxyHandler(proxies))
    opener = urllib.request.build_opener(*handlers)
    try:
        robots_request = urllib.request.Request(
            'https://places.googleapis.com/robots.txt',
            headers={'User-Agent': USER_AGENT})
        with opener.open(robots_request, timeout=20) as response:
            robots = response.read(256 * 1024).decode('utf-8', 'replace')
        parser = RobotFileParser()
        parser.parse(robots.splitlines())
        if not parser.can_fetch(USER_AGENT, url):
            raise AppError('SOURCE_ACCESS_DENIED', 'Google Places robots.txt 不允许该接口')
    except urllib.error.HTTPError as error:
        if error.code not in (404, 410):
            raise AppError('SOURCE_ERROR',
                           f'无法确认 Google Places robots.txt（HTTP {error.code}）') from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        proxy_note = proxies.get('https') or proxies.get('http') or '未配置代理'
        raise AppError('SOURCE_ERROR',
                       f'Google Places 网络不可用（{type(error).__name__}）；当前代理：{proxy_note}') from error

    request = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'), method='POST',
        headers={**headers, 'User-Agent': USER_AGENT, 'Accept': 'application/json',
                 'Content-Type': 'application/json'})
    try:
        with opener.open(request, timeout=30) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise AppError('SOURCE_ERROR', 'Google Places 响应超过 2 MiB 上限')
            return json.loads(raw)
    except urllib.error.HTTPError as error:
        detail = error.read(200000).decode('utf-8', 'replace')
        try:
            message = json.loads(detail).get('error', {}).get('message', '')
        except ValueError:
            message = detail[:200]
        code = 'SOURCE_LIMIT' if error.code == 429 else 'SOURCE_ERROR'
        raise AppError(code, f'Google Places API HTTP {error.code}: {message[:300]}',
                       details={'source': 'google_places', 'http_status': error.code}) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AppError('SOURCE_ERROR',
                       f'Google Places 请求失败（{type(error).__name__}）') from error
    except ValueError as error:
        raise AppError('SOURCE_PARSE_ERROR', 'Google Places 返回无法解析的 JSON') from error


def discover_google_places(query: dict) -> list[dict]:
    """Google Places Text Search：国家+行业+城市捞实体企业。需 PROVIDER 凭据。"""
    import os
    api_key = os.getenv('PROVIDER_CREDENTIAL_KEY', '').strip()
    if not api_key:
        raise AppError('SOURCE_LIMIT', 'google_places 需要 PROVIDER_CREDENTIAL_KEY；超限或缺失时停该源，不重试',
                       details={'source': 'google_places'})
    countries = [str(item).upper() for item in (query.get('countries') or []) if len(str(item)) == 2]
    limit = max(1, min(int(query.get('limit') or 20), 20))
    text = _query_text(query.get('industry'), query.get('keywords'))
    if countries:
        text = f'{text} in ' + ' or '.join(countries)
    headers = {'X-Goog-Api-Key': api_key,
               'X-Goog-FieldMask': ('places.id,places.displayName,places.formattedAddress,'
                                    'places.websiteUri,places.addressComponents')}
    data = _google_places_post(PLACES_TEXT_SEARCH_URL,
                               {'textQuery': text, 'pageSize': limit}, headers)
    results = []
    for place in (data.get('places') or [])[:limit]:
        components = place.get('addressComponents') or []
        country = next((item.get('shortText', '')[:2].upper() for item in components
                        if 'country' in (item.get('types') or [])), None)
        city = next((item.get('longText') for item in components
                     if 'locality' in (item.get('types') or [])), None)
        region = next((item.get('longText') for item in components
                       if 'administrative_area_level_1' in (item.get('types') or [])), None)
        website = place.get('websiteUri') or None
        domain = urlsplit(website).hostname if website else None
        display = (place.get('displayName') or {}).get('text') if isinstance(place.get('displayName'), dict) else None
        address = re.sub(r'\s+', ' ', str(place.get('formattedAddress') or ''))[:200]
        place_id = str(place.get('id') or '').strip()
        results.append({
            'name': str(display or '').strip()[:500],
            'domain': domain,
            'country': country,
            'city': str(city)[:255] if city else None,
            'region': str(region)[:255] if region else None,
            'role': 'local_business',
            'source': 'google_places',
            # Stable place id first; address only as the documented fallback.
            'source_ref': ('places:' + place_id) if place_id else ('places:' + address),
            'source_url': (f'https://www.google.com/maps/place/?q=place_id:{place_id}'
                           if place_id else None),
            'fields': {'place_id': place_id or None, 'formatted_address': address or None,
                       'website': website},
            'raw': place,
        })
    return [item for item in results if item['name']]


def _html_rows(table) -> list[list[str]]:
    rows = []
    for row in table.find_all('tr'):
        rows.append([_clean_header(cell.get_text(' ', strip=True)) for cell in row.find_all(['th', 'td'])])
    return rows


def discover_outdoor_retailer_buyers(query: dict) -> list[dict]:
    """Outdoor Retailer ``Retailers of Interest`` public HTML table.

    One table, header-mapped. The table is an attendance/interest list: category
    is the show's category, city is the listing city, not proof of HQ or buying.
    """
    from bs4 import BeautifulSoup
    page = safe_http(OUTDOOR_RETAILER_URL, delay=2)
    soup = BeautifulSoup(page.get('html') or '', 'html.parser')
    chosen = None
    for table in soup.find_all('table'):
        rows = table.find_all('tr')
        if len(rows) < 2:
            continue
        header = _html_rows(table)[0]
        mapping = {}
        for index, value in enumerate(header):
            upper = value.upper()
            if upper.startswith('RETAILER'):
                mapping['name'] = index
            elif upper == 'CITY':
                mapping['city'] = index
            elif upper in {'STATE', 'PROVINCE'}:
                mapping['region'] = index
            elif upper == 'COUNTRY':
                mapping['country'] = index
            elif 'CORE' in upper and 'CATE' in upper:
                mapping['category'] = index
        if {'name', 'city', 'region', 'country', 'category'} <= set(mapping):
            chosen = (_html_rows(table), mapping)
            break
    if chosen is None:
        raise AppError('SOURCE_PARSE_ERROR',
                       'Outdoor Retailer 页面表头已变化（需要 RETAILER/CITY/STATE/COUNTRY/CORE CATEGORY）；停止解析',
                       details={'source': 'outdoor_retailer_buyers',
                                'url': page.get('final_url') or OUTDOOR_RETAILER_URL})
    rows, mapping = chosen
    header = rows[0]
    countries = {str(item).upper() for item in (query.get('countries') or [])}
    category_filter = str(query.get('category') or '').strip().casefold()
    dataset_version = 'outdoor_retailers-live'
    year_match = re.search(r'Headed to OR in\s*(\d{4})', soup.get_text(' ', strip=True))
    if year_match:
        dataset_version = f'outdoor-retailers-{year_match.group(1)}'
    limit = max(1, min(int(query.get('limit') or 50), 500))
    results = []
    for row_number, cells in enumerate(rows[1:], start=2):
        if len(cells) <= max(mapping.values()):
            continue
        name = cells[mapping['name']].strip()
        if not name:
            continue
        country = _iso2(cells[mapping['country']])
        category = cells[mapping['category']].strip()
        if countries and country not in countries:
            continue
        if category_filter and category.casefold() != category_filter:
            continue
        city = cells[mapping['city']].strip()
        region = cells[mapping['region']].strip()
        identity = _stable_token(dataset_version, sorted(countries), category_filter,
                                 name.casefold(), city.casefold(), region.casefold(), 'retailer')
        results.append({
            'record_kind': 'entity', 'source': 'outdoor_retailer_buyers',
            'source_ref': 'orretailer:' + identity[:24],
            'identity_key': identity, 'name': name[:500], 'domain': None,
            'country': country or None, 'city': city[:255] or None,
            'region': region[:255] or None, 'role': 'retailer',
            'dataset_version': dataset_version,
            'source_url': page.get('final_url') or OUTDOOR_RETAILER_URL,
            'collected_at': page.get('fetched_at'),
            'fields': {'category': category, 'dataset_version': dataset_version,
                       'row_locator': f'html:row:{row_number}',
                       'source_excerpt': ' | '.join(
                           f'{header[index]}: {cells[index]}'
                           for index in range(min(len(header), len(cells)))),
                       'caveat': '展会买家意向表：类别是展会分类，参会城市不是总部证据',
                       'pending_review': '需官网核实主体、经营地、品类与采购角色'},
            'raw': {'headers': header, 'row': cells, 'row_number': row_number},
        })
        if len(results) >= limit:
            break
    return results


CANADA_COUNTRY_CODES = {'CN': '553'}


def _parse_float(text) -> float | None:
    value = re.sub(r'[^0-9.\-]', '', str(text or ''))
    try:
        return float(value) if value not in {'', '-', '.'} else None
    except ValueError:
        return None


def discover_canada_importers(query: dict) -> list[dict]:
    """Canadian Importers Database: major importers for HS x origin x latest year.

    The page is a public table. The summary table is stored as market_stat only;
    the 45-company list becomes entity records. Individual importer values are
    never present in the source and are never inferred.
    """
    from bs4 import BeautifulSoup
    hs = effective_hs(query)
    partner = effective_partner(query)
    if not hs or not partner:
        raise AppError('VALIDATION_ERROR',
                       'canada_importers 需要 --hs 和 --partner（原产国 ISO2，或 CID 数字代码）',
                       details={'source': 'canada_importers'})
    partner_code = partner if partner.isdigit() else CANADA_COUNTRY_CODES.get(partner)
    if not partner_code:
        raise AppError('VALIDATION_ERROR',
                       f'canada_importers 未配置原产国 {partner} 的 CID 代码；可传 CID 页面的数字代码',
                       details={'source': 'canada_importers', 'supported': sorted(CANADA_COUNTRY_CODES)})
    url = f'{CANADA_IMPORTERS_URL}?countryCode={partner_code}&hsCode={hs}'
    page = safe_http(url, delay=2)
    soup = BeautifulSoup(page.get('html') or '', 'html.parser')
    lead = soup.find('p', class_='lead')
    lead_text = lead.get_text(' ', strip=True) if lead else soup.get_text(' ', strip=True)
    match = re.search(r'Major Canadian importers in\s+(\d{4})\s+from:\s*(.+)', lead_text)
    if not match:
        raise AppError('SOURCE_PARSE_ERROR',
                       '加拿大进口商页面缺少年份/原产国标题，表头可能已变化；停止解析',
                       details={'source': 'canada_importers', 'url': page.get('final_url') or url})
    year = int(match.group(1))
    origin_text = match.group(2).strip()
    requested_year = query.get('year')
    if requested_year not in (None, '', 0) and int(requested_year) != year:
        raise AppError('SOURCE_PARSE_ERROR',
                       f'加拿大进口商页面年份为 {year}，与请求年份 {requested_year} 不一致',
                       details={'source': 'canada_importers', 'page_year': year})
    origin_iso = _iso2(origin_text) or (partner if not partner.isdigit() else '')
    if origin_iso and not partner.isdigit() and origin_iso != partner:
        raise AppError('SOURCE_PARSE_ERROR',
                       f'加拿大进口商页面原产国为 {origin_text}（{origin_iso}），与请求 {partner} 不一致',
                       details={'source': 'canada_importers', 'origin': origin_iso})
    dataset_version = f'canadian-importers-{year}'
    tables = [_html_rows(t) for t in soup.find_all('table')]
    summary = next((rows for rows in tables if rows and rows[0]
                    and rows[0][0].casefold().startswith('number of importers')), None)
    company_table = next((rows for rows in tables if rows and rows[0]
                          and rows[0][0].casefold().startswith('company name')), None)
    if summary is None or company_table is None:
        raise AppError('SOURCE_PARSE_ERROR',
                       '加拿大进口商页面缺少数额表或企业表（表头已变化）；停止解析',
                       details={'source': 'canada_importers', 'url': page.get('final_url') or url})
    origin_label = origin_iso or origin_text
    scope = {'country_code': partner_code, 'hs': hs, 'year': year}
    results: list[dict] = []

    def add_stat(metric: str, value: float | None, unit: str, extra: dict | None = None):
        if value is None:
            return
        results.append({
            'record_kind': 'market_stat', 'source': 'canada_importers',
            'source_ref': f'ca_cid:{partner_code}:{hs}:{year}:stat:{metric}',
            'metric': metric, 'value': value, 'unit': unit,
            'geography': 'CA', 'partner': origin_label, 'product_code': hs,
            'period': str(year), 'dataset_version': dataset_version,
            'source_url': page.get('final_url') or url, 'collected_at': page.get('fetched_at'),
            'label': f'{year} {origin_text} HS {hs} 加拿大主要进口商（整组口径）',
            'fields': {**scope, **(extra or {})},
        })

    breakpoints = []
    major_count = major_value = major_share = None
    all_value = total_imports = None
    for cells in summary[1:]:
        if len(cells) < 3:
            continue
        first = cells[0].strip()
        if first.isdigit() and '%' in cells[2]:
            row = {'count': int(first), 'value': _parse_float(cells[1]),
                   'cumulative_pct': _parse_float(cells[2])}
            breakpoints.append(row)
            if major_count is None or row['count'] > major_count:
                major_count, major_value, major_share = (
                    row['count'], row['value'], row['cumulative_pct'])
        elif first.casefold() == 'all':
            all_value = _parse_float(cells[1])
        elif first.casefold().startswith('total imports'):
            total_imports = _parse_float(cells[1])
    add_stat('major_importers_count', major_count, 'companies',
             {'breakpoints': breakpoints, 'note': '整组家数，不是单家数据'})
    add_stat('major_importers_value_cad', major_value, 'CAD')
    add_stat('major_importers_cumulative_pct', major_share, 'percent')
    add_stat('all_importers_value_cad', all_value, 'CAD')
    add_stat('total_imports_cad', total_imports, 'CAD')

    company_header = company_table[0]
    if len(company_header) < 4 or 'city' not in [c.casefold() for c in company_header] \
            or not any('postal' in c.casefold() for c in company_header):
        raise AppError('SOURCE_PARSE_ERROR',
                       '加拿大进口商企业表表头已变化（需要 Company name/City/Province/Postal code）',
                       details={'source': 'canada_importers'})
    limit = max(1, min(int(query.get('limit') or 200), 500))
    for row_number, cells in enumerate(company_table[1:], start=2):
        if len(cells) < 4:
            continue
        name, city, province, postal = (cells[0].strip(), cells[1].strip(),
                                        cells[2].strip(), cells[3].strip())
        if not name or not city:
            continue
        identity = _stable_token(dataset_version, scope, name.casefold(), city.casefold(),
                                 province.casefold(), 'importer')
        results.append({
            'record_kind': 'entity', 'source': 'canada_importers',
            'source_ref': 'ca_cid:' + identity[:24], 'identity_key': identity,
            'name': name[:500], 'domain': None, 'country': 'CA',
            'city': city[:255], 'region': province[:255], 'role': 'importer',
            'dataset_version': dataset_version,
            'source_url': page.get('final_url') or url, 'collected_at': page.get('fetched_at'),
            'fields': {'hs': hs, 'origin': origin_label, 'year': year,
                       'postal_code': postal or None, 'dataset_version': dataset_version,
                       'row_locator': f'html:row:{row_number}',
                       'source_excerpt': ' | '.join(
                           f'{company_header[index]}: {cells[index]}'
                           for index in range(min(len(company_header), len(cells)))),
                       'list_basis': 'major importers list (up to 80% of imports, group level)',
                       'caveat': ('年度 HS 大类名单不证明具体 SKU、交易日期或当前采购意向；'
                                  '名单可能含报关代理和非居民进口商，缺席不能推断没有进口。')},
            'raw': {'headers': company_header, 'row': cells},
        })
        if sum(1 for item in results if item.get('record_kind') == 'entity') >= limit:
            break
    return results


CANTONFAIR365_API = 'https://www.cantonfair.org.cn/appbuyerapi/exhibition/'
CANTONFAIR365_SHOP_URL = 'https://365.cantonfair.org.cn/zh-CN/shops?id='


def _cantonfair365_api(endpoint: str, payload: dict):
    """POST to the public Canton Fair 365 JSON search API (robots-checked)."""
    import uuid
    headers = {
        'Content-Type': 'application/json;charset=utf-8',
        'locale': 'zh-CN', 'accept-language': 'zh-CN', 'cus-os-type': 'WEB',
        'deviceid': str(uuid.uuid4()),
        'Origin': 'https://365.cantonfair.org.cn',
        'Referer': 'https://365.cantonfair.org.cn/',
    }
    page = safe_http(
        CANTONFAIR365_API + endpoint, method='POST',
        body=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers=headers, delay=1)
    try:
        data = json.loads(page.get('html') or page.get('text') or '')
    except (TypeError, ValueError) as error:
        raise AppError('SOURCE_PARSE_ERROR', '广交会365 返回无法解析的 JSON；停止解析',
                       details={'source': endpoint}) from error
    if str(data.get('errCode')) != '0':
        raise AppError('SOURCE_PARSE_ERROR',
                       f"广交会365 接口返回 errCode={data.get('errCode')}: "
                       f"{str(data.get('errMsg') or '')[:300]}",
                       details={'source': endpoint})
    return data.get('result') or {}, page


def _cantonfair365_category_id(query: dict) -> str:
    value = str(query.get('category') or '').strip()
    return value if value.isdigit() else ''


def discover_cantonfair365_suppliers(query: dict) -> list[dict]:
    """Canton Fair 365 supplier search: keyword -> unique exhibiting suppliers.

    The public search API is the same JSON endpoint the official 365 search page
    calls. Results are directory leads only: booth/area is show metadata, not
    proof of current products or legal status. Use Chinese keywords for better
    coverage (English keyword coverage is sparse in this endpoint).
    """
    keyword = _query_text(query.get('industry'), query.get('keywords')).strip()
    if not keyword:
        return []
    limit = max(1, min(int(query.get('limit') or 50), 200))
    page_size = min(40, limit)
    category_id = _cantonfair365_category_id(query)
    collected: dict[str, dict] = {}
    page_index = 1
    while page_index <= 10 and len(collected) < limit:
        result, page = _cantonfair365_api('queryshop', {
            'keyword': keyword[:200], 'categoryId': category_id,
            'pageIndex': page_index, 'pageSize': page_size,
            'searchProductShop': 'N', 'searchBooth': 'N',
            'isOffline': 'N', 'companyType': '',
        })
        items = result.get('itemList') or result.get('productList') or []
        total = result.get('totalElements')
        for index, item in enumerate(items):
            shop_no = str(item.get('shopNo') or item.get('id') or item.get('code') or '').strip()
            name = str(item.get('name') or item.get('companyName') or '').strip()
            if not shop_no or not name or shop_no in collected:
                continue
            booths = []
            for show in item.get('offlineShops') or []:
                for area in show.get('areas') or []:
                    booth = area.get('booth') or {}
                    booths.append({
                        'period': booth.get('period') or show.get('period'),
                        'area': area.get('areaName'), 'booth': booth.get('booth'),
                        'session': booth.get('session'),
                    })
            area_names = sorted({row['area'] for row in booths if row.get('area')})
            session = str(item.get('session') or next(
                (row.get('session') for row in booths if row.get('session')), '') or '')
            tags = list(item.get('tagDescList') or [])
            excerpt = (f"广交会365 参展商：{name}；" +
                       ('；'.join(f"{row['area']} {row['booth'] or ''}".strip() for row in booths[:4])
                        or '搜索命中参展商'))
            identity = 'cf365:shop:' + shop_no
            collected[shop_no] = {
                'record_kind': 'entity', 'source': 'cantonfair365_suppliers',
                'source_ref': 'cf365:supplier:' + shop_no, 'identity_key': identity,
                'name': name[:500], 'domain': None, 'country': 'CN',
                'city': None, 'region': None, 'role': 'supplier',
                'dataset_version': f'cantonfair-365-{session}' if session else 'cantonfair-365',
                'source_url': CANTONFAIR365_SHOP_URL + shop_no,
                'collected_at': page.get('fetched_at'),
                'fields': {
                    'session': session, 'tags': tags, 'booths': booths[:20],
                    'area_names': area_names,
                    'is_brand_enterprise': item.get('isBrandEnterprise'),
                    'is_offline_enterprise': item.get('isOfflineEnterprise'),
                    'source_excerpt': excerpt,
                    'row_locator': f'api:queryshop:page{page_index}:row{index + 1}',
                    'caveat': ('广交会365 参展商目录（自报/平台展示）；展位、展区和标签只是当届参展线索，'
                               '不证明企业资质、产能或当前主营，需官网逐字段核实'),
                },
                'raw': {'shopNo': shop_no, 'name': name, 'tags': tags,
                        'session': session, 'booths': booths[:20], 'keyword': keyword},
            }
            if len(collected) >= limit:
                break
        if not items:
            break
        if isinstance(total, (int, float)) and total > 0 and page_index * page_size >= total:
            break
        if len(items) < page_size:
            break
        page_index += 1
    return list(collected.values())


def discover_cantonfair365_products(query: dict) -> list[dict]:
    """Canton Fair 365 product search -> aggregate by supplier (shopNo).

    Product search has much better English coverage than supplier search
    ("camping chair" 11 products vs. supplier keyword 1). Several products from
    one shop become one entity; only example product names/categories are kept.
    """
    keyword = _query_text(query.get('industry'), query.get('keywords')).strip()
    if not keyword:
        return []
    limit = max(1, min(int(query.get('limit') or 50), 200))
    page_size = min(20, limit)
    category_id = _cantonfair365_category_id(query)
    shops: dict[str, dict] = {}
    page_index = 1
    while page_index <= 10:
        result, page = _cantonfair365_api('queryproduct', {
            'keyword': keyword[:200], 'categoryId': category_id,
            'pageIndex': page_index, 'pageSize': page_size,
            'searchProductShop': 'Y', 'searchBooth': 'N',
            'isOffline': 'N',
        })
        items = result.get('productList') or result.get('itemList') or []
        total = result.get('totalElements')
        for index, item in enumerate(items):
            shop_no = str(item.get('shopNo') or '').strip()
            name = str(item.get('shopName') or item.get('companyName') or '').strip()
            if not shop_no or not name:
                continue
            entry = shops.get(shop_no)
            if entry is None:
                entry = {
                    'record_kind': 'entity', 'source': 'cantonfair365_products',
                    'source_ref': 'cf365:product-shop:' + shop_no,
                    'identity_key': 'cf365:shop:' + shop_no,
                    'name': name[:500], 'domain': None, 'country': 'CN',
                    'city': None, 'region': None, 'role': 'supplier',
                    'dataset_version': 'cantonfair-365-products',
                    'source_url': CANTONFAIR365_SHOP_URL + shop_no,
                    'collected_at': page.get('fetched_at'),
                    'fields': {'categories': [], 'examples': [], 'product_count': 0,
                               'source_excerpt': '', 'caveat':
                               ('广交会365 展品搜索按店铺聚合；展品名/分类是平台展示线索，'
                                '不证明企业当前主营或全部产品，需官网核实')},
                    'raw': {'shopNo': shop_no, 'shopName': name, 'keyword': keyword,
                            'products': []},
                }
                shops[shop_no] = entry
            fields = entry['fields']
            fields['product_count'] += 1
            product_name = str(item.get('productName') or item.get('productNameEn') or '').strip()
            if product_name and product_name not in fields['examples'] and len(fields['examples']) < 5:
                fields['examples'].append(product_name[:300])
            for category in item.get('categoryInfo') or []:
                label = str(category.get('label') or category.get('name') or '').strip()
                if label and label not in fields['categories']:
                    fields['categories'].append(label)
            if not entry.get('region') and item.get('originProvinceName'):
                entry['region'] = str(item['originProvinceName'])[:255]
            if not entry.get('city') and item.get('originCityName'):
                entry['city'] = str(item['originCityName'])[:255]
            origin_name = str(item.get('originCountryName') or '').strip()
            if origin_name:
                entry['fields']['origin_country'] = origin_name
            entry['fields']['row_locator'] = (
                entry['fields'].get('row_locator')
                or f'api:queryproduct:page{page_index}:row{index + 1}')
            raw_entry = entry['raw']
            raw_entry.setdefault('products', []).append({
                'productNo': item.get('productNo'), 'productName': product_name,
                'categoryInfo': item.get('categoryInfo'),
                'originProvinceName': item.get('originProvinceName'),
                'originCityName': item.get('originCityName')})
        if not items:
            break
        if isinstance(total, (int, float)) and total > 0 and page_index * page_size >= total:
            break
        if len(items) < page_size:
            break
        page_index += 1
    records = []
    for entry in shops.values():
        fields = entry['fields']
        fields['source_excerpt'] = (
            f"广交会365 展品：{entry['name']}；" +
            '；'.join(fields['examples'][:3]))
        fields['categories'] = fields['categories'][:20]
        fields['examples'] = fields['examples'][:5]
        records.append(entry)
        if len(records) >= limit:
            break
    return records


ADAPTERS = {
    'eu_ted': discover_eu_ted,
    'eurostat_comext': discover_eurostat_comext,
    'google_places': discover_google_places,
    'outdoor_retailer_buyers': discover_outdoor_retailer_buyers,
    'canada_importers': discover_canada_importers,
    'cantonfair365_suppliers': discover_cantonfair365_suppliers,
    'cantonfair365_products': discover_cantonfair365_products,
}

SOURCES = tuple(ADAPTERS)
