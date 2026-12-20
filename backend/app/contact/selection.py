"""One projection for progress, recovery, QA and every delivery format."""
from collections import defaultdict
from datetime import timedelta

from app.rules.contacts import normalize_domain
from tldextract import TLDExtract
from .contact_normalize import Suppress, instant
from .contract import WEIGHTS

_suffixes = TLDExtract(suffix_list_urls=(), cache_dir=None)


def independent(items):
    for i, a in enumerate(items):
        for b in items[:i]:
            a_domain, b_domain = (normalize_domain(e['source_url']) for e in (a, b))
            if (a['independence_basis'] and b['independence_basis']
                    and a['source_family'].casefold() != b['source_family'].casefold()
                    and _suffixes(a_domain).top_domain_under_public_suffix !=
                    _suffixes(b_domain).top_domain_under_public_suffix
                    and a_domain != b_domain and not a_domain.endswith('.' + b_domain)
                    and not b_domain.endswith('.' + a_domain)):
                return True
    return False


def key(e):
    return tuple(e[k] for k in ('entity_id', 'field', 'purpose', 'normalized_value'))


def qualify(e, cutoff):
    if e['verification_status'] in ('wrong_party', 'disconnected') or e['format_status'] == 'invalid':
        return 'invalid'
    if e['identity_status'] != 'bound' or e['format_status'] != 'valid' or e['tier'] == 'S3':
        return 'review'
    if any(instant(e[k]) < cutoff for k in ('collected_at', 'published_at') if e.get(k)):
        return 'stale'
    return 'eligible'


def choose(field, candidates, failures, *, second=False, restricted=False, requested=True):
    def empty(status, reason, action):
        return dict(value=None, status=status, reason_code=reason, next_action=action,
                    evidence_ids=[], purpose=None, coefficient=0)
    if restricted:
        return empty('suppressed', 'excluded', 'do_not_contact')
    if not requested:
        return empty('not_searched', 'not_requested', 'none')
    groups = defaultdict(list)
    for ev in candidates:
        if ev['eligibility'] == 'eligible':
            groups[key(ev)].append(ev)
    choices = defaultdict(list)
    for (_, _, purpose, value), items in groups.items():
        verified = items[0]['verification_status'] == 'confirmed'
        cross = independent(items)
        strength = 1 if verified or cross else 0.8 if any(e['tier']=='S1' for e in items) else 0.6
        status = 'verified' if verified else 'cross_confirmed' if cross else 'observed'
        reason = {'verified': 'manual_confirmation', 'cross_confirmed': 'independent_sources',
                  'observed': 'single_source'}[status]
        action = 'seek_second_source' if second and status == 'observed' else 'none'
        if any(e['domain_mismatch'] for e in items) and status == 'observed':
            action, reason = 'seek_second_source', 'email_domain_mismatch'
        if purpose == 'registered':
            action, reason, strength = 'find_office', 'registered_only', 0
        choices[purpose].append(dict(value=value, status=status, reason_code=reason, next_action=action,
                                     evidence_ids=sorted(e['evidence_id'] for e in items),
                                     purpose=purpose, coefficient=strength))
    if field == 'phone':
        options = [option for matches in choices.values() for option in matches]
        values = sorted({option['value'] for option in options})
        if len(values) > 1:
            # A company can have several equally valid public numbers.  Listing
            # all of them is the delivery choice; do not turn that into a
            # resolver task or discard every value while waiting for a "main"
            # number.  Keep every eligible number's evidence and the strongest
            # evidence coefficient.
            return dict(value='\n'.join(values), status='multiple',
                        reason_code='multiple_numbers_listed', next_action='none',
                        evidence_ids=sorted({i for option in options for i in option['evidence_ids']}),
                        purpose='multiple', coefficient=max(option['coefficient'] for option in options))
    ready = []
    for purpose, matches in choices.items():
        if purpose == 'registered' and 'office' in choices:
            continue
        confirmed = [c for c in matches if c['status'] == 'verified']
        if len(matches) > 1 and len(confirmed) != 1:
            return empty('conflicting', 'same_purpose_conflict', 'resolve_conflict')
        ready.append((confirmed or matches)[0])
    if ready:
        return max(ready, key=lambda c: (c['purpose'] != 'registered', c['status']=='verified',
                                         c['coefficient'], c['purpose']=='business', c['value']))
    reasons = {e['eligibility'] for e in candidates}
    if 'stale' in reasons:
        return empty('stale', 'expired', 'refresh')
    if 'review' in reasons:
        return empty('missing', 'identity_ambiguous', 'review_identity')
    if 'invalid' in reasons:
        return empty('invalid', 'no_valid_candidate', 'find_replacement')
    if 'suppressed' in failures:
        return empty('suppressed', 'excluded', 'do_not_contact')
    if not failures or failures[-1] == 'budget_exhausted':
        return empty('not_searched', failures[-1] if failures else 'not_searched', 'resume')
    return empty('missing', failures[-1], 'try_alternate')


def project(state, rules, now):
    spec = state['spec']
    blocked = Suppress(spec['exclusions'] + rules)
    restricted = {r['entity_id'] for r in spec['rows'] if blocked.row(r)}
    restricted_fields = set()
    cutoff = now - timedelta(days=spec['freshness_days'])
    evidence, attempts, rows = [], [], []
    candidates, failures = defaultdict(list), defaultdict(list)
    reviews = {}
    for review in sorted(state['reviews'].values(), key=lambda r: instant(r['verified_at'])):
        reviews[key(review)] = review
    for item in state['evidence'].values():
        eid, field = item['entity_id'], item['field']
        if eid in restricted:
            continue
        if blocked.contains(item):
            failures[eid, field].append('suppressed')
            restricted_fields.add((eid,field))
            continue
        review = reviews.get(key(item), {})
        ev = dict(item, **{k: review[k] for k in ('record_id','verified_at','verification_status') if k in review})
        if blocked.contains(ev):
            failures[eid, field].append('suppressed')
            continue
        ev['eligibility'] = qualify(ev, cutoff)
        evidence.append(ev)
        candidates[eid, field].append(ev)
    permitted_ids = {e['evidence_id'] for e in evidence}
    for attempt in state['attempts']:
        eid = attempt['entity_id']
        if eid in restricted or blocked.contains(attempt):
            continue
        safe_ids = [ref for ref in attempt['evidence_ids'] if ref in permitted_ids]
        reasons = {f:'suppressed' if (eid,f) in restricted_fields and not candidates[eid,f] else reason
                   for f,reason in attempt['reasons'].items()}
        sanitized = dict(attempt,evidence_ids=safe_ids,reasons=reasons)
        if reasons and all(v=='suppressed' for v in reasons.values()):
            sanitized.update(result='suppressed',next_action='do_not_contact')
        attempts.append(sanitized)
        for f, reason in attempt['reasons'].items():
            if reason != 'observed':
                failures[eid, f].append(reason)
    scope = spec['fields']
    denominator = sum(WEIGHTS[k] for k in scope)
    for src in spec['rows']:
        eid = src['entity_id']
        private = eid in restricted
        out = {k: src[k] for k in ('input_id','entity_id','duplicate_of')}
        if not private:
            out.update(company_name=src['company_name'], business_grade=src['business_grade'])
        score, actions = 0, {}
        for field, weight in WEIGHTS.items():
            values = candidates[eid, field]
            choice = choose(field, values, failures[eid, field], restricted=private,
                            requested=field in scope, second=spec['require_second'] or
                            (field == 'phone' and src['input_id'] in spec['original_a_ids']))
            if not private and not src['company_name'].strip() and field in scope:
                choice.update(status='missing', reason_code='identity_ambiguous', next_action='review_identity')
            score += weight * choice.pop('coefficient')
            out[field] = choice.pop('value')
            out.update({field+'_'+k: v for k,v in choice.items()})
            out[field+'_candidate_ids'] = sorted(ev['evidence_id'] for ev in values)
            if choice['next_action'] not in ('none', 'do_not_contact'):
                actions[field] = choice['next_action']
        if not private:
            registered = [e for e in candidates[eid,'address'] if e['purpose']=='registered']
            reg = choose('address', registered, [], requested='address' in scope)
            out.update(registered_address=reg['value'], registered_address_evidence_ids=reg['evidence_ids'])
            if reg['status']=='conflicting':
                actions['address'] = out['address_next_action'] = 'resolve_conflict'
                out['address_reason_code'] = 'registered_conflict'
            out.update(contact_score=round(score * 100 / denominator, 2), score_scope=scope)
        rows.append(dict(out, needs_followup=bool(actions), actions=actions))
    todo = [dict(input_id=r['input_id'], entity_id=r['entity_id'], actions=r['actions'])
            for r in rows if r['needs_followup']]
    return rows, evidence, todo, attempts
