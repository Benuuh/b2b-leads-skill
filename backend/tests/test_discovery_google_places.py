"""Google Places adapter shape; network is mocked so no API key is needed."""
from __future__ import annotations

from app.discovery import adapters


def test_google_places_uses_stable_place_id_and_region(monkeypatch):
    monkeypatch.setenv('PROVIDER_CREDENTIAL_KEY', 'test-key')
    captured = {}

    def fake_post(url, body, headers):
        captured.update(url=url, body=body, headers=dict(headers))
        return {'places': [{
            'id': 'ChIJ-abc123', 'displayName': {'text': 'Acme Outdoor'},
            'formattedAddress': '1 Main Street, Austin', 'websiteUri': 'https://acme-outdoor.test/',
            'addressComponents': [
                {'shortText': 'US', 'types': ['country']},
                {'longText': 'Austin', 'types': ['locality']},
                {'longText': 'Texas', 'types': ['administrative_area_level_1']},
            ]}]}

    monkeypatch.setattr(adapters, '_google_places_post', fake_post)
    records = adapters.discover_google_places(
        {'countries': ['US'], 'industry': 'outdoor furniture', 'keywords': [], 'limit': 20})
    assert len(records) == 1
    item = records[0]
    assert item['source_ref'] == 'places:ChIJ-abc123'
    assert item['fields']['place_id'] == 'ChIJ-abc123'
    assert item['country'] == 'US' and item['city'] == 'Austin' and item['region'] == 'Texas'
    assert item['domain'] == 'acme-outdoor.test'
    assert item['source_url'].endswith('place_id:ChIJ-abc123')
    assert captured['headers']['X-Goog-FieldMask'].startswith('places.id,')
    assert 'places.id' in captured['headers']['X-Goog-FieldMask']
    assert 'places:searchText' in captured['url']
    assert captured['body']['pageSize'] == 20
    assert 'outdoor furniture' in captured['body']['textQuery']


def test_google_places_without_key_does_not_call_network(monkeypatch):
    monkeypatch.delenv('PROVIDER_CREDENTIAL_KEY', raising=False)

    def fail(*args, **kwargs):
        raise AssertionError('network must not be called without a credential')

    monkeypatch.setattr(adapters, '_google_places_post', fail)
    try:
        adapters.discover_google_places({'countries': ['US'], 'industry': 'x', 'limit': 5})
    except adapters.AppError as error:
        assert error.code == 'SOURCE_LIMIT'
        assert 'PROVIDER_CREDENTIAL_KEY' in error.message
    else:
        raise AssertionError('missing credential must fail')
