"""Bounded enrichment. Input order is immutable. Work is shared only inside an entity."""
from collections import defaultdict
from datetime import datetime, timezone
from time import monotonic

from app.schemas import ContactBatch, ContactReview
from app.web.security import normalize_url
from app.web.errors import WebError
from app.rules.contacts import normalize_domain
from . import contact_fetch
from .contact_normalize import instant, extract, Suppress
from .roster import digest, require, difference
from .selection import key, project
from .contract import WEIGHTS


def start(run_id, spec, previous=None):
    return dict(run_id=run_id, spec=spec, snapshot_hash=digest(spec), paused=False,
                difference=difference(previous, spec) if previous else {},
                attempts=[], evidence={}, reviews={}, cache={}, operations={}, reservations={},
                created_at=datetime.now(timezone.utc).isoformat())


def plan(state, rules, now):
    rows, _, _, _ = project(state, rules, now)
    priority, other = [], []
    planned = set()
    for src, row in zip(state['spec']['rows'], rows):
        if not row.get('company_name','').strip():
            continue
        name, city = src['company_name'], src['city']
        cn = src['country_code'] == 'CN'
        queries = {
            'official': f'"{name}" 联系我们' if cn else f'"{name}" contact offices',
            'association': f'"{name}" 协会 邮箱' if cn else f'"{name}" association email',
            'jctrans': f'"{name}" "{city}" JCtrans 联系方式',
            'logistics': f'"{name}" 物流巴巴 电话', 'shipping': f'"{name}" 搜航网',
            'amap': f'"{city}" "{name}" 高德地图', 'registry': f'"{name}" 注册地址',
            'directory': f'"{name}" "{city}" business directory'}
        for field, action in row['actions'].items():
            if (src['entity_id'],field) in planned:
                continue
            planned.add((src['entity_id'],field))
            order = ['official'] if src['website_url'] else []
            if field == 'email':
                order += ['association']
            if cn and field == 'address':
                order += ['amap']
            order += ['jctrans','logistics','shipping'] if cn else ['directory']
            if cn and field == 'phone':
                order += ['amap']
            if cn and field == 'address':
                order += ['registry']
            target = priority if action in ('seek_second_source','resolve_conflict') else other
            target.append(dict(input_id=src['input_id'], field=field, action=action,
                               queries=[queries[k] for k in order]))
    return priority + other


def review(state, data, rules, now):
    by_id = {r['input_id']:r['entity_id'] for r in state['spec']['rows']}
    visible = {key(e):e for e in project(state, rules, now)[1]}
    updates = {}
    for raw in data:
        item = ContactReview.model_validate(raw).model_dump()
        item['entity_id'] = by_id.get(item['input_id'])
        ref = visible.get(key(item))
        require(ref and instant(ref['collected_at']) <= instant(item['verified_at']) <= now,
                'INVALID_REVIEW')
        rid = item['record_id']
        require(updates.get(rid, state['reviews'].get(rid, item)) == item, 'REVIEW_REPLAY_MISMATCH')
        updates[rid] = item
    state['reviews'].update(updates)


def _page(p, now):
    try:
        p['source_url'] = normalize_url(p['source_url'])
        p['final_url'] = normalize_url(p['final_url'] or p['source_url'])
        p['redirects'] = [normalize_url(url) for url in p['redirects']]
    except WebError:
        require(False, 'UNSAFE_URL')
    if p['collected_at']:
        require(instant(p['collected_at']) <= now, 'FUTURE_COLLECTION')
    if p['published_at']:
        require(instant(p['published_at']) <= now, 'FUTURE_PUBLICATION')
    return p


def process(state, payload, rules, now, *, allow_fetch=False, save=lambda: None, recordings=None):
    require(not state['paused'], 'RUN_PAUSED')
    spec = state['spec']
    batch = ContactBatch.model_validate(payload)
    require(not batch.recheck or batch.operation_key, 'RECHECK_KEY_REQUIRED')
    op = batch.operation_key or digest(payload)
    require(state['operations'].get(op, digest(payload)) == digest(payload), 'OPERATION_MISMATCH')
    if op in state['operations']:
        # Identical operations cannot consume a second reservation. A refresh
        # uses a new operation key and explicitly specified recheck fields.
        return
    inputs = {r['input_id']:r for r in spec['rows']}
    queue = [_page(p.model_dump(), now) for p in batch.pages]
    require(all(p['input_id'] in inputs for p in queue), 'UNKNOWN_INPUT_ID')
    require(all(p['html'] is not None or (p['public_access'] and allow_fetch) for p in queue),
            'PUBLIC_ACCESS_REQUIRED')
    blocked = Suppress(spec['exclusions'] + rules)
    rows, _, _, _ = project(state, rules, now)
    work = defaultdict(set)
    for row in rows:
        if row.get('company_name','').strip():
            work[row['entity_id']].update(set(row['actions']) | (set(batch.recheck) & set(spec['fields'])))
    # Evaluate all observations already obtained together, even if an earlier
    # card appears sufficient. A later conflict must not be silently dropped.
    seen = {a['attempt_id'] for a in state['attempts']}
    used = defaultdict(set)
    for r in state['reservations'].values():
        used[r['entity_id']].add(r['page_key'])
    while queue:
        page = queue.pop(0)
        src = inputs[page['input_id']]
        eid = src['entity_id']
        url = page['source_url']
        online = page['html'] is None
        requested = page['fields'] or spec['fields']
        fields = [f for f in spec['fields'] if f in requested and f in work[eid]]
        if not fields or blocked.row(src):
            continue
        if online:
            current = next(r for r in project(state,rules,now)[0] if r['input_id']==src['input_id'])
            fields = [f for f in fields if f in current['actions'] or f in batch.recheck]
            if not fields:
                continue
        revision = batch.operation_key if batch.recheck else ''
        prior = state['cache'].get(digest([url,revision,'live']),{})
        if online and not revision and prior.get('collected_at'):
            age = now - instant(prior['collected_at'])
            if age.days >= spec['freshness_days']:
                revision = now.date().isoformat()
        cost_key = digest([url, revision, 'live' if online else 'archive'])
        aid = digest([eid, cost_key, fields, page['locator'], page['html'], page['expected_values'],
                      page['collected_at'] if not online else None])
        if aid in seen:
            continue
        prohibited = blocked.contains([url,page['final_url'],page['redirects'],page['source_family']])
        exhausted = ((cost_key not in used[eid] and len(used[eid]) >= spec['page_budget']) or
                     (cost_key not in state['cache'] and len(state['cache']) >= spec['total_budget']))
        cached = cost_key in state['cache']
        t0 = monotonic()
        result = 'suppressed' if prohibited else 'budget_exhausted' if exhausted else ''
        at = now.isoformat()
        if not result:
            if not cached:
                # Reserve before dispatch. An interrupted reservation is never silently re-billed.
                state['cache'][cost_key] = {'reason':'interrupted', 'status':None, 'collected_at':at}
            state['reservations'][aid] = dict(entity_id=eid, page_key=cost_key, online=online)
            if online:
                if not cached:
                    save()
                    state['cache'][cost_key] = (contact_fetch.fetch(url) if recordings is None
                                                else recordings[url])
                    save()
                page.update(state['cache'][cost_key])
                if recordings is None:
                    now = datetime.now(timezone.utc)
                    at = now.isoformat()
                else:
                    at = page['collected_at']
            else:
                page['encoding'] = 'unicode'
                state['cache'][cost_key] = {'archived': True}
            if not page['collected_at']:
                result = 'missing_timestamp'
            elif blocked.contains([page['final_url'],page['redirects']]):
                result, prohibited = 'suppressed', True
            else:
                result = contact_fetch.screen(page, src)
        found, hidden, bound = [], set(), False
        if not result:
            found, hidden, bound = extract(state['run_id'], src, page, fields, blocked, now)
            if online and recordings is None and page['source_type']=='official' and src['website_basis'] and \
                    normalize_domain(src['website_url']) == normalize_domain(page['final_url']):
                for link in contact_fetch.links(page['html'], page['final_url']):
                    if digest([link,revision,'live']) not in state['cache']:
                        queue.append(dict(page, source_url=link, final_url=link, redirects=[], html=None,
                                          collected_at=None, published_at=None, locator='', expected_values={}))
        reasons = {}
        for f in fields:
            reasons[f] = result or ('observed' if any(e['field']==f for e in found)
                                    else 'suppressed' if f in hidden else 'no_public_value'
                                    if bound else 'identity_ambiguous')
        for e in found:
            previous = state['evidence'].get(e['evidence_id'])
            if not previous or instant(previous['collected_at']) < instant(e['collected_at']):
                if previous and previous.get('published_at'):
                    e['published_at'] = previous['published_at']
                state['evidence'][e['evidence_id']] = e
        state['attempts'].append(dict(attempt_id=aid, input_id=src['input_id'], entity_id=eid,
            source_type=page['source_type'], source_family='' if prohibited else
            page['source_family'] or normalize_domain(url),
            request_url=None if prohibited else url, final_url=None if prohibited else page['final_url'],
            redirects=[] if prohibited else page['redirects'], status=None if exhausted or prohibited else page['status'],
            encoding=page.get('encoding'), attempted_at=at, collected_at=page.get('collected_at'),
            retry_after_s=page.get('retry_after_s'),
            reasons=reasons, result='observed' if found else next(iter(reasons.values())),
            next_action='resume' if exhausted else 'none' if all(v=='observed' for v in reasons.values())
            else 'do_not_contact' if prohibited else 'try_alternate',
            evidence_ids=[e['evidence_id'] for e in found], cached=cached,
            requested=online and not cached and aid in state['reservations'],
            elapsed_ms=round(1000*(monotonic()-t0),2)))
        seen.add(aid)
        save()
    state['operations'][op] = digest(payload)
    save()
