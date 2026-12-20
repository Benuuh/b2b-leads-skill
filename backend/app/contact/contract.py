"""Shared constants, without dependencies on the research schemas."""
RULE = 'contact-1'
WEIGHTS = {'phone': 45, 'email': 30, 'address': 25}
SOURCES = ('official', 'directory', 'association', 'map', 'registry', 'aggregator')
STATUS = ('not_searched', 'missing', 'observed', 'cross_confirmed', 'multiple',
          'conflicting', 'stale', 'invalid', 'suppressed', 'verified')
FAILURES = ('http_403', 'http_404', 'rate_limited', 'challenge', 'decode_failed',
            'suspected_hijack', 'identity_ambiguous', 'no_public_value', 'budget_exhausted')
