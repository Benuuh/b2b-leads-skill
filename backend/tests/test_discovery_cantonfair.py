"""Canton Fair 365 public JSON search adapters: domestic supplier discovery."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from app import runs
from app.discovery import adapters, registry, service
from app.errors import AppError

FIXTURES = Path(__file__).parent / 'fixtures' / 'multisource'
SUPPLIERS = FIXTURES / 'cantonfair_suppliers_folding_chair.json'
PRODUCTS = FIXTURES / 'cantonfair_products_camping_chair.json'
COLLECTED = '2026-12-23T22:00:00Z'


def fake_api(monkeypatch, calls=None):
    def fetch(url, **kwargs):
        body = json.loads(kwargs['body'].decode('utf-8'))
        if calls is not None:
            calls.append((url, body, dict(kwargs.get('headers') or {})))
        assert kwargs.get('method') == 'POST'
        assert kwargs['headers'].get('deviceid')
        assert kwargs['headers'].get('cus-os-type') == 'WEB'
        if url.endswith('/queryshop'):
            data = json.loads(SUPPLIERS.read_text(encoding='utf-8'))
        elif url.endswith('/queryproduct'):
            data = json.loads(PRODUCTS.read_text(encoding='utf-8'))
        else:
            raise AssertionError(url)
        return {'html': json.dumps(data), 'text': '', 'fetched_at': COLLECTED,
                'final_url': url, 'http_status': 200, 'fetch_status': 'ok',
                'source_type': 'official_site'}
    monkeypatch.setattr(adapters, 'safe_http', fetch)
    return fetch


def cn_spec(base, *, industry='折叠椅'):
    spec = deepcopy(base)
    spec['countries'] = ['CN']
    spec['industry'] = industry
    spec['keywords'] = []
    spec['name'] = '国内折叠椅供应商'
    for condition in (spec.get('qualification_policy') or {}).get('required_all', []):
        if condition.get('field') in {'entity.country_code', 'entity.headquarters_country'}:
            condition['value'] = ['CN']
    return spec


def test_cantonfair_suppliers_fixture():
    assert json.loads(SUPPLIERS.read_text(encoding='utf-8'))['result']['totalElements'] == 132


def test_cantonfair_supplier_search_maps_fields(monkeypatch):
    calls = []
    fake_api(monkeypatch, calls)
    records = adapters.discover_cantonfair365_suppliers(
        {'countries': ['CN'], 'industry': '折叠椅', 'keywords': [], 'limit': 10})
    assert len(records) == 10
    assert len(calls) == 1 and calls[0][1]['keyword'] == '折叠椅'
    assert calls[0][1]['pageSize'] == 10 and calls[0][1]['pageIndex'] == 1
    first = records[0]
    assert first['record_kind'] == 'entity' and first['source'] == 'cantonfair365_suppliers'
    assert first['name'] == '金华市希能折叠桌制造有限公司'
    assert first['country'] == 'CN' and first['role'] == 'supplier'
    assert first['source_url'].endswith('?id=1446114679')
    assert first['fields']['area_names'] == ['家具']
    assert first['fields']['session'] == '140'
    assert first['fields']['booths'][0]['booth'] == '9.3K17-18'
    assert first['fields']['source_excerpt'].startswith('广交会365 参展商：')
    assert first['fields']['row_locator'] == 'api:queryshop:page1:row1'
    assert all('@' not in json.dumps(item['fields']) for item in records)


def test_cantonfair_product_search_aggregates_by_shop(monkeypatch):
    calls = []
    fake_api(monkeypatch, calls)
    records = adapters.discover_cantonfair365_products(
        {'countries': ['CN'], 'industry': 'camping chair', 'keywords': [], 'limit': 20})
    assert len(records) == 4                       # 11 products -> 4 shops
    assert calls[0][1]['searchProductShop'] == 'Y'
    by_name = {item['name']: item for item in records}
    huifu = by_name['汇孚集团有限公司']
    assert huifu['fields']['product_count'] == 8
    assert len(huifu['fields']['examples']) == 5
    assert '户外椅' in huifu['fields']['categories']
    assert huifu['fields']['categories'][0] == '建材及家具'
    assert huifu['record_kind'] == 'entity' and huifu['role'] == 'supplier'
    assert huifu['source_ref'].startswith('cf365:product-shop:')
    assert len({item['source_ref'] for item in records}) == 4
    assert all(item['country'] == 'CN' for item in records)


def test_cantonfair_requires_a_keyword(monkeypatch, clean_db, packaging_spec):
    calls = []
    fake_api(monkeypatch, calls)
    spec = cn_spec(packaging_spec)
    spec['industry'] = ''
    spec['keywords'] = []
    spec['example_domains'] = ['example.org']
    runs.create('cantonfake-empty', spec)
    with pytest.raises(AppError) as error:
        service.discover('cantonfake-empty', 'cantonfair365_suppliers')
    assert error.value.code == 'VALIDATION_ERROR'
    assert error.value.details['missing_params'] == ['keyword']
    assert calls == []
    plan = registry.plan_for_spec(spec)
    canton = [item for item in plan['sources'] if item['id'].startswith('cantonfair365_')]
    assert len(canton) == 2 and all('keyword' in item['missing_params'] for item in canton)


def test_cantonfair_plan_ready_for_cn_keyword(packaging_spec):
    spec = cn_spec(packaging_spec)
    plan = registry.plan_for_spec(spec)
    canton = [item for item in plan['sources'] if item['id'].startswith('cantonfair365_')]
    assert len(canton) == 2 and all(item['applicable'] and item['ready'] for item in canton)
    assert plan['language_aliases']
    assert any(group['term'] == 'folding chair' for group in plan['language_aliases'])


def test_discover_all_for_china_hits_both_cantonfair_sources(clean_db, packaging_spec, monkeypatch):
    runs.create('canton-cn', cn_spec(packaging_spec))
    calls = []
    fake_api(monkeypatch, calls)
    result = service.discover_all('canton-cn', limit=20)
    assert set(result['sources']) == {'cantonfair365_suppliers', 'cantonfair365_products'}
    assert result['stored'] == 14
    assert result['sources']['cantonfair365_suppliers']['stored'] == 10
    assert result['sources']['cantonfair365_products']['stored'] == 4
    assert 'outdoor_retailer_buyers' in result['skipped']
    assert 'canada_importers' in result['skipped']
    listing = service.list_candidates('canton-cn', limit=50)
    assert listing['count'] == 14
    assert all(item['source'].startswith('cantonfair365_') for item in listing['items'])
    # Replaying the same keywords is idempotent for both sources.
    again = service.discover_all('canton-cn', limit=20)
    assert again['stored'] == 0
    assert service.list_candidates('canton-cn', limit=50)['count'] == 14
