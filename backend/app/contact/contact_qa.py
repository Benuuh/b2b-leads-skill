"""Fail closed before serialization. Never put a contact value in an error."""
from collections import Counter
from app.rules.evidence import observation_valid
from .contract import WEIGHTS, STATUS
from .contact_normalize import normalize, instant, aliases
from .selection import independent, qualify, choose
from datetime import timedelta


def reconcile(spec, rows, evidence, todo, now):
    expected = {r['input_id']: r for r in spec['rows']}
    ids = Counter(r.get('input_id') for r in rows)
    issues = {k: sorted(v, key=str) for k,v in {
        'missing': expected.keys() - ids.keys(), 'extra': ids.keys() - expected.keys(),
        'duplicates': {k for k,n in ids.items() if n != 1}}.items() if v}
    refs = {e['evidence_id']: e for e in evidence}
    keys = {(e['entity_id'], e['field'], e['purpose'], e['normalized_value'], e['source_url'],
             e['locator'], e['content_hash']) for e in evidence}
    if len(refs) != len(evidence) or len(keys) != len(evidence):
        issues['duplicate_evidence'] = True
    expected_todo, used = {}, set()
    indexed = {}
    for e in evidence:
        indexed.setdefault((e['entity_id'],e['field']),[]).append(e)
    cutoff = now - timedelta(days=spec['freshness_days'])
    for row in rows:
        uid = row.get('input_id')
        if uid not in expected:
            continue
        src = expected[uid]
        if row['entity_id'] != src['entity_id'] or row['duplicate_of'] != src['duplicate_of']:
            issues.setdefault('identity', []).append(uid)
        actions = {}
        if ('company_name' in row and (row['company_name'] != src['company_name']
                                       or row['business_grade'] != src['business_grade'])):
            issues.setdefault('roster_changed', []).append(uid)
        names = {src['company_name'].strip(), *(item['name'] for item in aliases(src))}
        for field in WEIGHTS:
            status, action = row.get(field+'_status'), row.get(field+'_next_action')
            if status not in STATUS or not action or not row.get(field+'_reason_code'):
                issues.setdefault('state', []).append([uid, field])
            if action not in ('none','do_not_contact'):
                actions[field] = action
            ids = row.get(field+'_evidence_ids', [])
            candidates = row.get(field+'_candidate_ids', [])
            used.update(candidates)
            value = row.get(field)
            ok = (bool(value) == bool(ids) == (status in ('observed','verified','cross_confirmed','multiple'))
                  and len(ids) == len(set(ids)) and set(ids) <= set(candidates))
            items = []
            visible = indexed.get((src['entity_id'],field),[])
            if Counter(candidates) != Counter(e['evidence_id'] for e in visible):
                ok = False
            if visible:
                expected_choice = choose(field,visible,[])
                if (expected_choice['value'] != value or set(expected_choice['evidence_ids']) != set(ids)
                        or expected_choice['status'] != status):
                    ok = False
            if field == 'address':
                registered = choose(field,[e for e in visible if e['purpose']=='registered'],[])
                if (row.get('registered_address') != registered['value'] or
                        row.get('registered_address_evidence_ids',[]) != registered['evidence_ids']):
                    ok = False
            for ref in candidates:
                e = refs.get(ref)
                if not e or e['entity_id'] != row['entity_id'] or e['field'] != field:
                    ok = False
                    continue
                basis = e.get('identity_basis') or {}
                title = basis.get('title')
                if (not title or title not in names or not e.get('locator') or not e.get('content_hash')
                        or not e.get('raw_value') or e['raw_value'] not in e.get('excerpt','')
                        or (title.casefold() not in e['excerpt'].casefold()
                            and not basis.get('official_basis'))
                        or not observation_valid(dict(source_url=e.get('source_url'), retrieved_at=e.get('collected_at'),
                                                 source_excerpt=e.get('excerpt'),source_type=e.get('source_type')),now=now)):
                    ok = False
                if ref not in ids and ref not in row.get('registered_address_evidence_ids',[]):
                    continue
                if ref not in ids:
                    ok = ok and qualify(e,cutoff)=='eligible' and e['purpose']=='registered'
                    continue
                items.append(e)
                if field == 'phone' and status == 'multiple':
                    ok = ok and (row[field+'_purpose'] == 'multiple'
                                 and e['normalized_value'] in value.split('\n')
                                 and e['raw_value'] in e['excerpt'] and e['identity_basis'].get('title')
                                 and normalize(field, e['raw_value'], src['country_code']) == (e['normalized_value'],'valid')
                                 and qualify(e, cutoff) == 'eligible'
                                 and observation_valid(dict(source_url=e['source_url'], retrieved_at=e['collected_at'],
                                                            source_excerpt=e['excerpt'], source_type=e['source_type']), now=now))
                else:
                    ok = ok and (e['normalized_value'] == value and e['purpose'] == row[field+'_purpose']
                                 and e['raw_value'] in e['excerpt'] and e['identity_basis'].get('title')
                                 and normalize(field, e['raw_value'], src['country_code']) == (value,'valid')
                                 and qualify(e, cutoff) == 'eligible'
                                 and observation_valid(dict(source_url=e['source_url'], retrieved_at=e['collected_at'],
                                                            source_excerpt=e['excerpt'], source_type=e['source_type']), now=now))
            if status == 'cross_confirmed' and not independent(items):
                ok = False
            if status == 'verified' and not all(e.get('record_id') and e.get('verified_at')
                                              and e['verification_status']=='confirmed' for e in items):
                ok = False
            if not ok:
                issues.setdefault('evidence', []).append([uid,field])
        if actions:
            expected_todo[uid] = actions
        if bool(actions) != row.get('needs_followup') or actions != row.get('actions'):
            issues.setdefault('actions', []).append(uid)
    if used != refs.keys():
        issues['orphan_evidence'] = True
    actual = {r['input_id']: r['actions'] for r in todo}
    if actual != expected_todo or len(actual) != len(todo):
        issues['followup'] = sorted(uid for uid in actual.keys() | expected_todo.keys()
                                   if actual.get(uid) != expected_todo.get(uid))
        issues['followup_duplicates'] = len(todo)-len(actual)
    return issues


def ratio(n, d):
    return dict(numerator=n, denominator=d, percent=round(n*100/d, 2) if d else None)


def metrics(spec, rows, reviews):
    a = [r for r in rows if r['input_id'] in spec['original_a_ids']]
    n = len(rows)
    shown = sum(bool(r[f]) for r in rows for f in WEIGHTS) + sum(
        bool(r.get('registered_address')) and r['address_purpose']!='registered' for r in rows)
    office = lambda r: r['address_purpose'] == 'office'
    tested = [r for r in reviews if r['field']=='phone']
    def distinct(statuses):
        return len({r['normalized_value'] for r in tested if r['verification_status'] in statuses})
    calls = len({r['normalized_value'] for r in tested})
    return dict(rows=n, entities=len({r['entity_id'] for r in rows}),
                duplicate_inputs=sum(bool(r['duplicate_of']) for r in rows),
                missing_grade=sum(not r['business_grade'] for r in spec['rows']),
                a_phone=ratio(sum(bool(r['phone']) for r in a), len(a)),
                a_entity_phone=ratio(len({r['entity_id'] for r in a if r['phone']}), len({r['entity_id'] for r in a})),
                traceable=ratio(shown, shown), traceability_pass=bool(shown),
                a_phone_target_met=(sum(bool(r['phone']) for r in a)*10 >= 9*len(a)) if a else None,
                quality_pass=bool(shown) and (not a or 'phone' not in spec['fields'] or
                                              sum(bool(r['phone']) for r in a)*10 >= 9*len(a)),
                retained=ratio(n, len(spec['rows'])), state_action=ratio(n*3,len(spec['rows'])*3),
                email=ratio(sum(bool(r['email']) for r in rows), n),
                office=ratio(sum(office(r) for r in rows), n),
                registered_only=ratio(sum(r['address_purpose']=='registered' for r in rows), n),
                complete=ratio(sum(bool(r['phone'] and r['email'] and office(r)) for r in rows), n),
                followup=sum(r['needs_followup'] for r in rows),
                answered=ratio(distinct({'confirmed','wrong_party'}), calls),
                target_confirmed=ratio(distinct({'confirmed'}), calls),
                reachability='已导入' if calls else '未测')
