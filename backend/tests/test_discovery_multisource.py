"""Multisource discovery: registry, pilots, separation, linking and delivery."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
from sqlalchemy import select

from app import runs
from app.discovery import adapters, registry, service
from app.errors import AppError
from app.persistence import transaction
from app.persistence.models import (Company, ProspectCompanySourceLink,
                                    ProspectMarketStat, ProspectSourceCandidate,
                                    ProspectSourceEvent, Run)

FIXTURES = Path(__file__).parent / 'fixtures' / 'multisource'
US_HTML = FIXTURES / 'outdoor_retailer_2026-12-23.html'
CA_HTML = FIXTURES / 'canada_importers_2024_940179.html'
US_CSV = FIXTURES / 'outdoor_retailer_us_camp_hike_76.csv'
CA_CSV = FIXTURES / 'canada_importers_2024_940179_45.csv'
COLLECTED = '2026-12-23T13:18:54Z'
US_URL = 'https://outdoorretailer.com/retailers-of-interest/'
CA_URL = ('https://ised-isde.canada.ca/app/ixb/cid-bdic/exportingCountries.html'
          '?countryCode=553&hsCode=940179')


def pilot_spec(base, countries):
    spec = deepcopy(base)
    spec['countries'] = countries
    spec['name'] = '多渠道试点 ' + ','.join(countries)
    if 'qualification_policy' in spec and spec['qualification_policy']:
        policy = spec['qualification_policy']
        for condition in policy['required_all']:
            if condition.get('field') in {'entity.headquarters_country', 'entity.country_code'}:
                condition['value'] = countries
    return spec


def fake_http_for(path: Path, url: str):
    html = path.read_text(encoding='utf-8')

    def fetch(target, **kwargs):
        assert target == url
        return {'final_url': url, 'html': html, 'text': html, 'fetched_at': COLLECTED,
                'http_status': 200, 'fetch_status': 'ok', 'source_type': 'official_site',
                'robots_status': 'allowed'}

    return fetch


def test_registry_drives_cli_capabilities_status():
    capabilities = __import__('app.capabilities', fromlist=['capabilities']).capabilities()
    discovery = capabilities['discovery']
    assert set(discovery['sources']) == set(registry.SOURCE_IDS)
    assert discovery['sources']['outdoor_retailer_buyers']['record_kind'] == 'entity'
    assert discovery['sources']['eurostat_comext']['record_kind'] == 'market_stat'
    assert discovery['sources']['canada_importers']['required_params'] == ['hs', 'partner']
    assert set(registry.SOURCE_IDS) == {
        'eu_ted', 'eurostat_comext', 'google_places',
        'outdoor_retailer_buyers', 'canada_importers',
        'cantonfair365_suppliers', 'cantonfair365_products'}
    status = service.sources_status()
    assert status['canada_importers']['supported'] is True
    assert status['canada_importers']['configured'] is True
    assert status['google_places']['credential'] == 'PROVIDER_CREDENTIAL_KEY'
    assert status['outdoor_retailer_buyers']['record_kind'] == 'entity'
    assert 'supported' in status['eu_ted'] and 'configured' in status['eu_ted']


def test_brief_has_discovery_plan_and_no_default_hs(clean_db, packaging_spec):
    from app.segment_brief import inspect_segment
    spec = pilot_spec(packaging_spec, ['US'])
    prepared = inspect_segment(spec)
    plan = prepared['discovery_plan']
    assert plan['plan_version'] == registry.DISCOVERY_PLAN_VERSION
    assert plan['registry_version'] == registry.DISCOVERY_REGISTRY_VERSION
    ids = {item['id'] for item in plan['sources']}
    assert 'outdoor_retailer_buyers' in ids
    us = next(item for item in plan['sources'] if item['id'] == 'outdoor_retailer_buyers')
    assert us['applicable'] and us['ready'] and us['record_kind'] == 'entity'
    de_plan = registry.plan_for_spec(pilot_spec(packaging_spec, ['DE']))
    eurostat = next(item for item in de_plan['sources'] if item['id'] == 'eurostat_comext')
    assert eurostat['applicable'] and not eurostat['ready']
    assert 'hs' in eurostat['missing_params']
    assert plan['hs_values'] == []
    rendered = '\n'.join(line for section in prepared['confirmation_summary']['sections']
                         for line in section['lines'])
    assert '发现渠道计划' in [section['title'] for section in prepared['confirmation_summary']['sections']]
    assert 'HS 范围：未指定' in rendered
    assert '页数预算' in rendered and '费用' in rendered


def test_plan_aliases_and_hs_hint_are_planning_only():
    plan = registry.plan_for_spec({
        'countries': ['CA'], 'keywords': ['folding chair', '2024'],
        'quantity': 50, 'industry': 'outdoor furniture',
    })
    assert plan['hs_values'] == []
    assert plan['data_years'] == [2024]
    assert any(group['term'] == 'folding chair' for group in plan['language_aliases'])
    assert any(hint['prefix'] == '9401' for hint in plan['hs_hints'])


def test_us_outdoor_adapter_fixed_sample_76(monkeypatch):
    monkeypatch.setattr(adapters, 'safe_http', fake_http_for(US_HTML, US_URL))
    query = {'countries': ['US'], 'industry': 'camping', 'keywords': [],
             'limit': 500, 'category': 'CAMP & HIKE'}
    records = adapters.discover_outdoor_retailer_buyers(query)
    assert len(records) == 76
    assert all(item['record_kind'] == 'entity' for item in records)
    assert all(item['country'] == 'US' and item['role'] == 'retailer' for item in records)
    names = {item['name'] for item in records}
    assert 'ACADEMY SPORTS + OUTDOORS' in names
    assert 'GOSSAMER GEAR' in names and 'GOSSAMER GEAR INC' in names
    # The adapter identifies by stable token, not by row position.
    again = adapters.discover_outdoor_retailer_buyers(query)
    assert [item['source_ref'] for item in records] == [item['source_ref'] for item in again]
    assert all(item['dataset_version'] == 'outdoor-retailers-2026' for item in records)


def test_us_outdoor_adapter_header_change_is_parse_error(monkeypatch):
    def fetch(url, **kwargs):
        return {'final_url': url, 'html': '<table><tr><th>A</th><th>B</th></tr></table>',
                'fetched_at': COLLECTED}
    monkeypatch.setattr(adapters, 'safe_http', fetch)
    with pytest.raises(AppError) as error:
        adapters.discover_outdoor_retailer_buyers({'countries': ['US'], 'limit': 10})
    assert error.value.code == 'SOURCE_PARSE_ERROR'


def test_canada_adapter_fixed_sample_45_and_group_stats(monkeypatch):
    monkeypatch.setattr(adapters, 'safe_http', fake_http_for(CA_HTML, CA_URL))
    records = adapters.discover_canada_importers(
        {'countries': ['CA'], 'keywords': [], 'limit': 200, 'hs': '940179',
         'partner': 'CN', 'year': 2024})
    entities = [item for item in records if item['record_kind'] == 'entity']
    stats = [item for item in records if item['record_kind'] == 'market_stat']
    assert len(entities) == 45
    assert len(stats) == 5
    assert all(item['role'] == 'importer' and item['country'] == 'CA' for item in entities)
    assert any(item['name'].startswith('KUMA OUTDOOR GEAR') for item in entities)
    by_metric = {item['metric']: item for item in stats}
    assert by_metric['major_importers_count']['value'] == 45
    assert by_metric['major_importers_value_cad']['value'] == 175153000
    assert round(by_metric['major_importers_cumulative_pct']['value'], 2) == 80.47
    assert by_metric['all_importers_value_cad']['value'] == 217653000
    assert by_metric['total_imports_cad']['value'] == 211205722
    # Per-company values must never be invented from group totals.
    assert all('value' not in item for item in entities)
    assert all(item['dataset_version'] == 'canadian-importers-2024' for item in entities)


def test_canada_adapter_year_mismatch_is_parse_error(monkeypatch):
    monkeypatch.setattr(adapters, 'safe_http', fake_http_for(CA_HTML, CA_URL))
    with pytest.raises(AppError) as error:
        adapters.discover_canada_importers(
            {'countries': ['CA'], 'limit': 10, 'hs': '940179', 'partner': 'CN', 'year': 2023})
    assert error.value.code == 'SOURCE_PARSE_ERROR'


def test_discover_separates_market_stats_from_entity_pool(clean_db, packaging_spec, monkeypatch):
    runs.create('ca-pilot', pilot_spec(packaging_spec, ['CA']))
    monkeypatch.setattr(adapters, 'safe_http', fake_http_for(CA_HTML, CA_URL))
    result = service.discover('ca-pilot', 'canada_importers', limit=200,
                              hs='940179', partner='CN', year=2024)
    assert result['stored_by_kind'] == {'entity': 45, 'market_stat': 5, 'event': 0}
    assert result['stored'] == 50 and len(result['candidate_ids']) == 45
    listing = service.list_candidates('ca-pilot', limit=200)
    assert listing['count'] == 45
    assert all(item['record_kind'] == 'entity' for item in listing['items'])
    assert all(item['role'] == 'importer' for item in listing['items'])
    stats = service.list_market_stats('ca-pilot', limit=200)
    assert stats['count'] == 5
    assert {item['metric'] for item in stats['items']} >= {'major_importers_count'}
    # Replaying the same query adds nothing and never inflates entity counts.
    again = service.discover('ca-pilot', 'canada_importers', limit=200,
                             hs='940179', partner='CN', year=2024)
    assert again['stored'] == 0 and again['duplicates'] == 50
    assert service.list_candidates('ca-pilot', limit=200)['count'] == 45
    with transaction() as session:
        assert len(list(session.scalars(select(ProspectMarketStat)))) == 5
        assert len(list(session.scalars(select(ProspectSourceEvent)))) == 0


def test_discover_without_hs_skips_statistics_source(clean_db, packaging_spec, monkeypatch):
    runs.create('no-hs', packaging_spec)
    called = []
    monkeypatch.setattr(adapters, 'discover_eurostat_comext', lambda query: called.append(query) or [])
    monkeypatch.setattr(adapters, 'discover_eu_ted', lambda query: [])
    with pytest.raises(AppError) as error:
        service.discover('no-hs', 'eurostat_comext')
    assert error.value.code == 'VALIDATION_ERROR'
    assert error.value.details['missing_params'] == ['hs']
    assert called == []
    result = service.discover_all('no-hs', limit=5)
    assert 'eurostat_comext' in result['skipped']
    assert called == []


def test_discover_all_skips_inapplicable_sources(clean_db, packaging_spec, monkeypatch):
    runs.create('us-all', pilot_spec(packaging_spec, ['US']))
    monkey_call = {'called': 0}

    def fake(query):
        monkey_call['called'] += 1
        return []

    monkeypatch.setattr(adapters, 'discover_outdoor_retailer_buyers', fake)
    result = service.discover_all('us-all', limit=5)
    # No network is needed to prove the inapplicable sources are never called.
    assert result['skipped']['eu_ted'] == 'not_applicable_for_countries'
    assert result['skipped']['canada_importers'] == 'not_applicable_for_countries'
    assert monkey_call['called'] == 1


def test_sources_status_shows_returned_separately(clean_db, packaging_spec, monkeypatch):
    runs.create('returned-status', pilot_spec(packaging_spec, ['US']))
    monkeypatch.setattr(adapters, 'safe_http', fake_http_for(US_HTML, US_URL))
    service.discover('returned-status', 'outdoor_retailer_buyers', limit=500,
                     category='CAMP & HIKE')
    status = service.sources_status('returned-status')
    assert status['outdoor_retailer_buyers']['returned'] is True
    assert status['outdoor_retailer_buyers']['last_status'] == 'ok'
    assert status['canada_importers']['returned'] is False
    offline = service.sources_status()
    assert offline['outdoor_retailer_buyers']['returned'] is None


def test_ted_fixture_roles_events_and_entity_records(monkeypatch):
    response = {'notices': [{
        'notice-title': {'eng': ['Supply of folding chairs']},
        'buyer-name': {'eng': ['Stadt Muster GmbH']}, 'buyer-country': ['DEU'],
        'publication-number': '1234-2026', 'winner-partname': ['Stuhl Werk AG'],
        'winner-country': ['AUT'], 'winner-identifier': ['AT123'],
        'notice-type': 'can-standard', 'publication-date': '2026-06-01+02:00',
    }]}

    class Response:
        http_status = 200

    monkeypatch.setattr(adapters, '_api_json', lambda *args, **kwargs: (200, response))
    records = adapters.discover_eu_ted(
        {'countries': ['DE'], 'industry': 'chair', 'keywords': [], 'limit': 10})
    entities = [item for item in records if item['record_kind'] == 'entity']
    events = [item for item in records if item['record_kind'] == 'event']
    roles = {item['role'] for item in entities}
    assert roles == {'buyer', 'supplier'}
    assert any(item['role'] == 'supplier' and item['country'] == 'AT' for item in entities)
    assert len(events) == 1
    assert {party['role'] for party in events[0]['parties']} == {'buyer', 'supplier'}
    assert events[0]['event_year'] == 2026


def test_import_table_csv_requires_provenance_and_is_idempotent(clean_db, packaging_spec):
    from app.discovery.table_import import import_table
    runs.create('import-us', pilot_spec(packaging_spec, ['US']))
    common = dict(source='outdoor_retailer_buyers', source_url=US_URL,
                  collected_at=COLLECTED, filters='COUNTRY=USA;CORE CATEORY=CAMP & HIKE')
    result = import_table('import-us', US_CSV, **common)
    assert result['stored'] == 76 and result['stored_by_kind']['entity'] == 76
    assert result['filtered_out'] == 0
    assert len(result['file_hash']) == 64
    listing = service.list_candidates('import-us', limit=200)
    assert listing['count'] == 76
    first = next(item for item in listing['items']
                 if item['fields']['row_locator'] == 'csv:row:2')
    assert all(item['fields']['row_locator'].startswith('csv:row:')
               for item in listing['items'])
    assert first['fields']['file_hash'] == result['file_hash']
    assert first['fields']['worksheet'] == 'csv'
    assert first['fields']['template'] == 'outdoor_retailer_buyers'
    assert first['source_url'] == US_URL
    assert first['fields']['source_excerpt'].startswith('RETAILER:')
    assert first['collected_at'].startswith('2026-12-23')
    again = import_table('import-us', US_CSV, **common)
    assert again['stored'] == 0 and again['duplicates'] == 76
    with pytest.raises(AppError) as error:
        import_table('import-us', US_CSV, source='outdoor_retailer_buyers',
                     source_url=US_URL, collected_at=COLLECTED, filters='')
    assert error.value.code == 'VALIDATION_ERROR'
    with pytest.raises(AppError) as error:
        import_table('import-us', US_CSV, source='outdoor_retailer_buyers',
                     source_url='http://localhost/table', collected_at=COLLECTED,
                     filters='x')
    assert error.value.code == 'INVALID_URL'


def test_import_table_canada_csv_sets_row_fields(clean_db, packaging_spec):
    from app.discovery.table_import import import_table
    runs.create('import-ca', pilot_spec(packaging_spec, ['CA']))
    result = import_table(
        'import-ca', CA_CSV, source='canada_importers', source_url=CA_URL,
        collected_at=COLLECTED, filters='Province=Ontario|Quebec',
        template='canada_importers', dataset_version='cid-2024-940179-cn',
        extra_fields={'hs': '940179', 'partner': 'CN', 'year': 2024})
    assert result['stored'] > 0
    assert result['filtered_out'] > 0
    listing = service.list_candidates('import-ca', limit=200)
    item = listing['items'][0]
    assert item['fields']['hs'] == '940179'
    assert item['fields']['origin'] == 'CN'
    assert item['fields']['year'] == 2024
    assert item['city'] and item['region'] in {'Ontario', 'Quebec', 'Ontario', 'Québec'}
    assert item['fields']['row_locator'].startswith('csv:row:')
    assert item['role'] == 'importer'


def test_import_table_refuses_formulas_and_bad_files(clean_db, packaging_spec, tmp_path):
    from openpyxl import Workbook
    from app.discovery.table_import import import_table
    runs.create('import-bad', pilot_spec(packaging_spec, ['US']))
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(['RETAILER', 'CITY', 'STATE', 'COUNTRY', 'CORE CATEORY'])
    sheet.append(['=1+1', 'KATY', 'TEXAS', 'USA', 'CAMP & HIKE'])
    path = tmp_path / 'formula.xlsx'
    workbook.save(path)
    with pytest.raises(AppError) as error:
        import_table('import-bad', path, source='outdoor_retailer_buyers',
                     source_url=US_URL, collected_at=COLLECTED,
                     filters='COUNTRY=USA')
    assert error.value.code == 'UNSAFE_TABLE'
    bad = tmp_path / 'bad.xlsm'
    bad.write_bytes(b'not-a-workbook')
    with pytest.raises(AppError) as error:
        import_table('import-bad', bad, source='outdoor_retailer_buyers',
                     source_url=US_URL, collected_at=COLLECTED, filters='x')
    assert error.value.code == 'UNSUPPORTED_TABLE_TYPE'


def test_duplicate_headers_are_deterministic(tmp_path):
    from app.discovery.table_import import _unique_headers
    assert _unique_headers(['Name', 'Name', ' Name ']) == ['Name', 'Name (2)', 'Name (3)']


def test_discovery_links_are_written_and_exported(clean_db, packaging_spec,
                                                    packaging_candidate):
    from app.discovery.table_import import import_table
    runs.create('link-run', packaging_spec)
    imported = import_table('link-run', US_CSV, source='outdoor_retailer_buyers',
                            source_url=US_URL, collected_at=COLLECTED,
                            filters='COUNTRY=USA;CORE CATEORY=CAMP & HIKE')
    candidate_id = imported['candidate_ids'][0]
    candidate = deepcopy(packaging_candidate)
    candidate['discovery_links'] = [candidate_id]
    runs.advance('link-run', {'candidates': [candidate]}, chunk_id='link-chunk')
    with transaction() as session:
        links = list(session.scalars(select(ProspectCompanySourceLink)))
        assert len(links) == 1
        assert links[0].candidate_id == candidate_id
        company = session.scalars(select(Company)).first()
        assert links[0].company_id == company.id
        session.get(Run, 'link-run').demo_only = False
        company.data_json = {**company.data_json, 'demo_only': False}
    exported = runs.export('link-run')
    from openpyxl import load_workbook
    workbook = load_workbook(exported['file'], read_only=True)
    try:
        assert '采购证据' in workbook.sheetnames
        assert '渠道贡献' in workbook.sheetnames
        headers = [cell.value for cell in next(workbook['采购证据'].iter_rows(max_row=1))]
        assert '来源记录ID' in headers and '待核项' in headers
        contribution = next(workbook['渠道贡献'].iter_rows(min_row=2, max_row=2))
        assert contribution[0].value == 'outdoor_retailer_buyers'
    finally:
        workbook.close()
    candidate2 = deepcopy(packaging_candidate)
    runs.advance('link-run', {'candidates': [candidate2]}, chunk_id='dup-chunk')
    # A replay does not create a second Company or a second link.
    with transaction() as session:
        assert len(list(session.scalars(select(ProspectCompanySourceLink)))) == 1


def test_invalid_discovery_links_rejected_offline(packaging_spec, packaging_candidate):
    from app.pipeline import precheck_candidate
    candidate = deepcopy(packaging_candidate)
    candidate['discovery_links'] = ['not-a-source-candidate']
    with pytest.raises(AppError) as error:
        precheck_candidate(candidate, packaging_spec)
    assert error.value.code == 'VALIDATION_ERROR'


def test_upgrade_from_004_adds_columns_without_losing_evidence(clean_db, packaging_spec):
    from sqlalchemy import text
    from app import persistence
    from app.persistence import transaction
    from app.persistence.models import Run

    runs.create('legacy-004', pilot_spec(packaging_spec, ['US']))
    with transaction() as session:
        session.add(ProspectSourceCandidate(
            id='psc_' + 'a' * 32, run_id='legacy-004', source='eu_ted',
            source_ref='ted:legacy', name='Legacy Buyer', country='US', status='pending',
            raw_json={}))
    with transaction() as session:
        connection = session.connection()
        for table in ('prospect_company_source_links', 'prospect_source_events',
                      'prospect_market_stats'):
            connection.execute(text(f'DROP TABLE {table}'))
        connection.execute(text('ALTER TABLE prospect_source_candidates '
                                'DROP CONSTRAINT uq_prospect_source_candidate_ref'))
        for column in ('record_kind', 'role', 'region', 'identity_key', 'source_url',
                       'collected_at', 'dataset_version', 'query_hash', 'fields_json'):
            connection.execute(text(f'ALTER TABLE prospect_source_candidates DROP COLUMN {column}'))
        connection.execute(text("UPDATE alembic_version SET version_num='skill_v2_004'"))
    assert persistence.initialize()['schema_revision'] == 'skill_v2_005'
    with transaction() as session:
        row = session.get(ProspectSourceCandidate, 'psc_' + 'a' * 32)
        assert row.name == 'Legacy Buyer' and row.record_kind == 'entity'
        assert row.fields_json == {}
        assert session.scalar(text('SELECT count(*) FROM prospect_market_stats')) == 0
