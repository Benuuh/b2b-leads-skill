"""Discovery source registry (discovery-sources-1).

One offline source of truth for CLI choices, capability declarations,
credential checks, applicability, the planning brief and discovery outcome
statistics. Nothing here performs I/O.

The registry deliberately separates supported, configured and returned data:
supported is static metadata; configured is an environment check; returned is
recorded per run in ``stats_json['discovery']['outcomes']``.
"""
from __future__ import annotations

DISCOVERY_REGISTRY_VERSION = 'discovery-sources-1'
DISCOVERY_PLAN_VERSION = 'discovery-plan-1'

OUTDOOR_RETAILER_URL = 'https://outdoorretailer.com/retailers-of-interest/'
CANADA_IMPORTERS_URL = (
    'https://ised-isde.canada.ca/app/ixb/cid-bdic/exportingCountries.html')

EU_COUNTRIES = frozenset({
    'AT', 'BE', 'BG', 'HR', 'CY', 'CZ', 'DK', 'EE', 'FI', 'FR', 'DE', 'GR',
    'HU', 'IE', 'IT', 'LV', 'LT', 'LU', 'MT', 'NL', 'PL', 'PT', 'RO', 'SK',
    'SI', 'ES', 'SE',
})

# Static, bounded metadata. ``country_scope`` decides applicability; the
# adapter still applies its own query filter when a task asks for a wider list.
SOURCE_REGISTRY = {
    'eu_ted': {
        'label': 'EU TED 招标公告',
        'short_label': 'EU TED',
        'kind': 'api',
        'record_kind': 'entity',
        'roles': ['buyer', 'supplier'],
        'role_label': '采购方 / 中标方（分角色保存）',
        'country_scope': 'EU',
        'credential': None,
        'cost': 'free',
        'url': 'https://ted.europa.eu/',
        'description': 'TED Search API v3：公开采购公告的采购方与中标方；公告另存为事件。',
        'required_params': [],
        'notes': ('公告只说明当时的采购/中标角色，不能推断当前采购意向或商品买家身份。'
                  '采购方与中标方分角色，采购方不是供应商。'),
    },
    'eurostat_comext': {
        'label': 'Eurostat Comext 贸易统计',
        'short_label': 'Eurostat',
        'kind': 'api',
        'record_kind': 'market_stat',
        'roles': [],
        'role_label': '市场统计（不是企业）',
        'country_scope': 'EU',
        'credential': None,
        'cost': 'free',
        'url': 'https://ec.europa.eu/eurostat/web/main/data/database',
        'description': '按报告国、伙伴国和 HS 编码的月度进口金额；只用于选地区和品类。',
        'required_params': ['hs'],
        'notes': ('没有指定商品编码时跳过该统计源，不再默认 HS 84。'
                  '统计行不进入企业候选池，不计入 discovered/qualified。'),
    },
    'google_places': {
        'label': 'Google Places 地点搜索',
        'short_label': 'Google Places',
        'kind': 'api',
        'record_kind': 'entity',
        'roles': ['local_business'],
        'role_label': '本地企业（按地点）',
        'country_scope': 'any',
        'credential': 'PROVIDER_CREDENTIAL_KEY',
        'cost': 'api_quota',
        'url': 'https://developers.google.com/maps/documentation/places/web-service/text-search',
        'description': '国家 + 行业 + 城市的企业地点记录；优先稳定地点 ID。',
        'required_params': [],
        'notes': ('单次上限 20 条；来源标识优先用 stable place id，缺失时才用地址。'
                  '地图记录按地点/门店，不证明总部或采购主体。'),
    },
    'outdoor_retailer_buyers': {
        'label': 'Outdoor Retailer 买家表',
        'short_label': 'OR 买家表',
        'kind': 'web_table',
        'record_kind': 'entity',
        'roles': ['retailer', 'buyer'],
        'role_label': '零售买家（展会意向，不等于采购主体）',
        'country_scope': 'US',
        'credential': None,
        'cost': 'free',
        'url': OUTDOOR_RETAILER_URL,
        'description': 'Outdoor Retailer Retailers of Interest 公开表格：企业、城市、州、国家、主营类别。',
        'required_params': [],
        'notes': ('表格只说明该企业被列为展会意向买家；参会城市不是总部证据。'
                  '类别是展会分类，是否销售目标商品仍需官网逐字段取证。'),
    },
    'canada_importers': {
        'label': '加拿大政府进口商数据库 (CID)',
        'short_label': '加拿大 CID',
        'kind': 'web_table',
        'record_kind': 'entity',
        'roles': ['importer'],
        'role_label': '主要进口商（年度名单）',
        'country_scope': 'CA',
        'credential': None,
        'cost': 'free',
        'url': CANADA_IMPORTERS_URL,
        'description': '按年份、HS 编码与原产国查主要加拿大进口商：企业城市、省、邮编及整组占比。',
        'required_params': ['hs', 'partner'],
        'notes': ('年度 HS 大类名单不能证明具体 SKU、交易日期或当前采购意向；'
                  '名单含报关代理与非居民进口商，缺席不推断没有进口。单家金额留空。'),
    },
    'cantonfair365_suppliers': {
        'label': '广交会365 参展商搜索',
        'short_label': '广交会365 参展商',
        'kind': 'api',
        'record_kind': 'entity',
        'roles': ['supplier'],
        'role_label': '中国出口展参展商 / 供应商',
        'country_scope': 'CN',
        'credential': None,
        'cost': 'free',
        'url': 'https://365.cantonfair.org.cn/zh-CN/search?queryType=2',
        'description': '广交会365（中国进出口商品交易会线上平台）公开供应商搜索：按关键词返回参展商名称、展区、展位和标签。',
        'required_params': ['keyword'],
        'notes': ('供应商搜索结果只是参展商线索；展位/展区是当届展位信息，不等于企业资质、'
                  '产能或主营品类。英文关键词覆盖弱，优先用中文关键词；需官网逐字段取证。'),
    },
    'cantonfair365_products': {
        'label': '广交会365 展品搜索（按展品找供应商）',
        'short_label': '广交会365 展品',
        'kind': 'api',
        'record_kind': 'entity',
        'roles': ['supplier'],
        'role_label': '中国出口展参展商 / 供应商',
        'country_scope': 'CN',
        'credential': None,
        'cost': 'free',
        'url': 'https://365.cantonfair.org.cn/zh-CN/search?queryType=1',
        'description': '广交会365 公开展品搜索：按英文/中文关键词找到展品，再按店铺聚合为该展商一家。',
        'required_params': ['keyword'],
        'notes': ('同一店铺多件展品只生成一家待核企业，展品名和分类作为来源线索保存；'
                  '展品和展区类别不证明企业当前主营或全部产品，需官网取证。'),
    },
}

SOURCE_IDS = tuple(SOURCE_REGISTRY)

# Keyword -> local-language search aliases. Planning aid only; never evidence.
TERM_ALIASES = {
    'folding chair': (
        'folding chair', 'foldable chair', 'camp chair', 'camping chair',
        'folding camp chair', 'chaise pliante', 'chaise de camping',
        '折叠椅', '折叠露营椅', '露营椅',
    ),
    'chair': (
        'chair', 'chairs', 'seat', 'seats', 'seating', 'chaise', 'silla',
        'stuhl', 'siège', 'stoel', '椅', '座椅',
    ),
    'outdoor furniture': (
        'outdoor furniture', 'patio furniture', 'garden furniture',
        'mobilier de jardin', 'meuble extérieur', 'muebles de exterior',
        'móveis de exterior', '户外家具', '庭院家具',
    ),
    'camping': (
        'camping', 'camp', 'camping gear', 'outdoor gear', 'plein air',
        'acampada', '露营', '野营',
    ),
}

# HS codes are a search entry point, not a qualification rule. No default code
# is ever injected: statistics sources skip when the caller gave no HS range.
HS_HINTS = {
    'chair': {
        'prefix': '9401',
        'example': '940179',
        'label': 'Seats, with metal frames (HS 9401 / 940179)',
        'note': ('940179 是“其他金属框架座具”的 HS6，范围宽于折叠露营椅；'
                 '只作检索入口，不证明具体 SKU。'),
    },
    'furniture': {
        'prefix': '9403',
        'example': '9403',
        'label': 'Other furniture (HS 9403)',
        'note': 'HS 9403 是其他家具的大类，是否覆盖目标品类需逐项确认。',
    },
}


def source_ids() -> tuple[str, ...]:
    return SOURCE_IDS


def source_ids_or_all() -> tuple[str, ...]:
    return (*SOURCE_IDS, 'all')


def get_source(source_id: str) -> dict:
    return SOURCE_REGISTRY.get(source_id)


def source_label(source_id: str) -> str:
    return (SOURCE_REGISTRY.get(source_id) or {}).get('label') or source_id


def source_applies(source_id: str, countries: list[str]) -> bool:
    """Whether this source is a candidate for the segment's countries."""
    scope = (SOURCE_REGISTRY.get(source_id) or {}).get('country_scope')
    if scope == 'any':
        return True
    if scope == 'EU':
        return bool(set(str(item).upper() for item in countries) & EU_COUNTRIES)
    if scope == 'US':
        return 'US' in (str(item).upper() for item in countries)
    if scope == 'CA':
        return 'CA' in (str(item).upper() for item in countries)
    if scope == 'CN':
        return 'CN' in (str(item).upper() for item in countries)
    return True


def credential_name(source_id: str) -> str | None:
    return (SOURCE_REGISTRY.get(source_id) or {}).get('credential')


def source_configured(source_id: str, environ=None) -> bool:
    """Credential is the only configuration gate; public sources need none."""
    import os
    name = credential_name(source_id)
    if not name:
        return True
    env = os.environ if environ is None else environ
    return bool(str(env.get(name, '')).strip())


def public_metadata(source_id: str) -> dict:
    """Registry entry safe to show in capabilities (no environment values)."""
    entry = SOURCE_REGISTRY[source_id]
    return {
        'id': source_id,
        **{key: list(value) if isinstance(value, tuple) else value
           for key, value in entry.items() if key not in {'notes'}},
        'note': entry.get('notes', ''),
    }


def _terms(spec: dict) -> list[str]:
    values = [spec.get('industry') or '', *(spec.get('keywords') or [])]
    terms = []
    for value in values:
        text = str(value or '').strip()
        if text and text not in terms:
            terms.append(text)
    return terms


def _alias_groups(terms: list[str]) -> list[dict]:
    """Return matched local-language alias groups for planning only."""
    groups = []
    for term in terms:
        lowered = term.casefold()
        for key, aliases in TERM_ALIASES.items():
            matched = key in lowered or any(str(alias).casefold() in lowered for alias in aliases)
            if matched and not any(group['term'] == key for group in groups):
                groups.append({'term': key, 'aliases': list(aliases)})
    return groups


def _hs_values(terms: list[str]) -> list[str]:
    import re
    codes = []
    for term in terms:
        for token in re.findall(r'(?<![0-9A-Za-z])([0-9]{4,6})(?![0-9A-Za-z])', term):
            if token not in codes and not (len(token) == 4 and 2010 <= int(token) <= 2100):
                codes.append(token)
    return codes


def _year_values(terms: list[str]) -> list[int]:
    import re
    years = []
    for term in terms:
        for token in re.findall(r'(?<![0-9A-Za-z])((?:19|20)[0-9]{2})(?![0-9A-Za-z])', term):
            year = int(token)
            if year not in years:
                years.append(year)
    return years


def _partner_hint(terms: list[str]) -> str | None:
    """Very small planning hint; the actual query parameter stays explicit."""
    lowered = ' '.join(terms).casefold()
    hints = {'中国': 'CN', 'china': 'CN', '中国香港': 'HK', 'hong kong': 'HK'}
    for needle, code in hints.items():
        if needle in lowered:
            return code
    import re
    for term in terms:
        for token in re.findall(r'(?<![A-Za-z])([A-Z]{2})(?![A-Za-z])', term):
            if token not in {'HS', 'EU', 'US', 'CA', 'UK', 'IT', 'AI', 'OR'}:
                return token
    return None


def plan_for_spec(spec: dict, *, fixed_plan: dict | None = None) -> dict:
    """Offline discovery plan shown in brief and frozen on a new run.

    The plan is descriptive advice. It never lowers evidence requirements and
    never invents an HS code or a partner country.
    """
    countries = [str(item).upper() for item in (spec.get('countries') or [])]
    terms = _terms(spec)
    hs_values = _hs_values(terms)
    years = _year_values(terms)
    partner_hint = _partner_hint(terms)
    aliases = _alias_groups(terms)
    if fixed_plan is None:
        from app.capabilities import LIMITS
        fixed = {
            'page_limit_total': LIMITS['page_limit_total']['default'],
            'page_limit_per_company': LIMITS['page_limit_per_company']['default'],
            'paid_sources': False, 'budget': 0,
            'candidate_limit': int(spec.get('quantity') or LIMITS['quantity']['default'])
            * LIMITS['candidate_multiplier'],
        }
    else:
        fixed = fixed_plan
    sources = []
    for source_id, entry in SOURCE_REGISTRY.items():
        applicable = source_applies(source_id, countries)
        missing = []
        if applicable:
            for param in entry['required_params']:
                if param == 'hs' and not hs_values:
                    missing.append('hs')
                elif param == 'partner' and not partner_hint:
                    missing.append('partner')
                elif param == 'keyword' and not terms:
                    missing.append('keyword')
        sources.append({
            'id': source_id,
            'label': entry['label'],
            'kind': entry['kind'],
            'record_kind': entry['record_kind'],
            'roles': list(entry['roles']),
            'role_label': entry['role_label'],
            'applicable': applicable,
            'ready': bool(applicable and not missing and source_configured(source_id)),
            'configured': source_configured(source_id),
            'missing_params': missing,
            'credential': entry['credential'] or 'public',
            'cost': entry['cost'],
            'url': entry['url'],
            'note': entry.get('notes', ''),
        })
    hs_hints = []
    lowered = ' '.join(terms).casefold()
    for key, hint in HS_HINTS.items():
        if key in lowered and hint not in hs_hints:
            hs_hints.append(dict(hint))
    return {
        'plan_version': DISCOVERY_PLAN_VERSION,
        'registry_version': DISCOVERY_REGISTRY_VERSION,
        'countries': countries,
        'terms': terms,
        'language_aliases': aliases,
        'hs_values': hs_values,
        'hs_hints': hs_hints,
        'data_years': years,
        'partner_hint': partner_hint,
        'sources': sources,
        'page_budget': {
            'page_limit_total': fixed.get('page_limit_total'),
            'page_limit_per_company': fixed.get('page_limit_per_company'),
            'shared_directory_contract': 'shared-page-budget-1',
            'note': '网页表格按页计入共享预算；具体调用前先看剩余页数。',
        },
        'fees': {
            'paid_sources': bool(fixed.get('paid_sources')),
            'budget': fixed.get('budget', 0),
            'source_cost': '全部已注册来源为免费公开入口；Google Places 使用已有 API 配额。',
        },
        'note': ('来源注册表只说明可选来源；未指定 HS 时不运行统计源，不默认任何 HS。'
                 '“ready”只表示在本批次可用，不代表本次已成功返回。'),
    }


def plan_summary_lines(plan: dict) -> list[str]:
    """Short Chinese lines for the confirmation brief section."""
    lines = []
    ready = [item for item in plan.get('sources', []) if item.get('ready')]
    applicable = [item for item in plan.get('sources', []) if item.get('applicable')]
    if ready:
        lines.append('适用来源：' + '；'.join(
            f"{item['label']}（{item['record_kind']}，{item['role_label']}）" for item in ready))
    else:
        lines.append('适用来源：当前没有已就绪的结构化发现源；可用原生搜索继续发现，'
                     '或运行 discover --plan 查看缺什么参数。')
    blocked = [item for item in applicable if not item.get('ready')]
    for item in blocked:
        missing = '、'.join(item.get('missing_params') or [])
        reason = f'缺少参数 {missing}' if missing else ('缺少凭据' if not item.get('configured') else '未就绪')
        lines.append(f"未就绪：{item['label']}（{reason}）")
    lines.append('国家：' + ('、'.join(plan.get('countries') or []) or '未指定'))
    lines.append('检索词：' + ('、'.join(plan.get('terms') or []) or '未指定'))
    if plan.get('language_aliases'):
        lines.append('当地语言别名：' + '；'.join(
            f"{group['term']} → {' / '.join(group['aliases'])}"
            for group in plan['language_aliases']))
    if plan.get('hs_values'):
        lines.append('HS 范围：' + '、'.join(plan['hs_values']))
    else:
        lines.append('HS 范围：未指定（统计源会跳过，不默认任何 HS）')
    for hint in plan.get('hs_hints') or []:
        lines.append(f"HS 提示：{hint.get('label')} —— {hint.get('note')}")
    lines.append('数据年份：' + ('、'.join(str(year) for year in plan.get('data_years') or []) or '由来源页面决定'))
    budget = plan.get('page_budget') or {}
    fees = plan.get('fees') or {}
    lines.append(f"页数预算：批次总计 {budget.get('page_limit_total')} 页，单企业 "
                 f"{budget.get('page_limit_per_company')} 页"
                 + (f"（共享合同 {budget.get('shared_directory_contract')}）"
                    if budget.get('shared_directory_contract') else ''))
    lines.append(f"费用：{'付费来源已开启' if fees.get('paid_sources') else '零付费'}"
                 f"；金额预算 {fees.get('budget', 0)}。{fees.get('source_cost', '')}")
    lines.append(plan.get('note', ''))
    return [line for line in lines if line]
