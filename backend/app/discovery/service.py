"""discover 服务层：未核实候选池、市场统计、事件、信封落库与失败矩阵。

硬约束（§3.1.3）：``prospect_source_candidates`` 不是候选公司。不进合格计数、
不进去重池。只有 ``advance`` 之后才算。``market_stat`` 保存在独立表，永不进入
企业候选池；``event`` 同样单独保存，事件中的具名主体才会生成 entity 待核记录。

multisource-1 起来源由 :mod:`app.discovery.registry` 统一描述；返回记录用
``record_kind`` 区分 entity / market_stat / event。每次调用的结果（成功、空、
失败、跳过）写入 ``run.stats_json['discovery']['outcomes']``，与静态的
supported / configured 状态分开。
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from sqlalchemy import select

from ..errors import AppError
from ..persistence import transaction, uid, utcnow
from ..persistence.models import (ProspectCompanySourceLink, ProspectMarketStat,
                                  ProspectSourceCandidate, ProspectSourceEnvelope,
                                  ProspectSourceEvent, Run)
from . import adapters as adapter_module
from . import envelopes
from . import registry

REJECT_REASONS_REQUIRED = 'reason 必填（硬规矩 #12：事后要能复盘）'
DISCOVERY_STATS_VERSION = 'discovery-outcomes-1'

_KIND_TABLES = {
    'entity': ProspectSourceCandidate,
    'market_stat': ProspectMarketStat,
    'event': ProspectSourceEvent,
}


def _run_exists(run_id: str) -> bool:
    with transaction() as session:
        return session.get(Run, run_id) is not None


def _adapter(source: str):
    """动态查找 adapter，保证测试可替换、未来可插拔（不经 ADAPTERS 静态绑定）。"""
    adapter = getattr(adapter_module, 'discover_' + source, None)
    if adapter is None:
        raise AppError('VALIDATION_ERROR', f'未知数据源: {source}',
                       details={'supported': list(registry.SOURCE_IDS)})
    return adapter


def _hash(value) -> str:
    material = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def _when(value):
    """Parse a public ISO timestamp from an adapter into an aware datetime."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _query_from_run(run_id: str, limit: int, params: dict | None = None) -> dict:
    with transaction() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise AppError('RUN_NOT_FOUND', f'批次不存在: {run_id}', 404)
        spec = run.spec_json or {}
        segment = spec.get('segment') or spec
        query = {
            'countries': [str(item).upper()[:2] for item in (segment.get('countries') or [])],
            'industry': str(segment.get('industry') or ''),
            'keywords': list(segment.get('keywords') or [])[:10],
            'limit': max(1, min(int(limit), 200)),
        }
    for key in ('hs', 'partner', 'category'):
        value = (params or {}).get(key)
        if value not in (None, ''):
            query[key] = str(value).strip()
    year = (params or {}).get('year')
    if year not in (None, ''):
        query['year'] = int(year)
    return query


def _missing_required(source: str, query: dict) -> list[str]:
    missing = []
    for param in (registry.get_source(source) or {}).get('required_params', []):
        if param == 'hs' and not adapter_module.effective_hs(query):
            missing.append('hs')
        elif param == 'partner' and not adapter_module.effective_partner(query):
            missing.append('partner')
        elif param == 'keyword' and not adapter_module._query_text(
                query.get('industry'), query.get('keywords')).strip():
            missing.append('keyword')
    return missing


def _failure_from_error(source: str, error: BaseException) -> dict:
    """Map transport/parser failures into the stable source failure matrix."""
    code = getattr(error, 'code', None)
    message = getattr(error, 'message', None) or str(error) or type(error).__name__
    if isinstance(error, AppError):
        mapping = {'SOURCE_LIMIT': 'source_limit', 'SOURCE_PARSE_ERROR': 'source_parse_error',
                   'SOURCE_EMPTY': 'source_empty', 'VALIDATION_ERROR': 'source_validation_error'}
        return {'code': mapping.get(code, 'source_error'), 'message': message,
                'detail_code': code, 'source': source}
    if isinstance(error, AppError) is False and code:
        # WebError (or compatible) carries a code/message pair.
        mapping = {'RATE_LIMITED': 'source_rate_limited', 'ACCESS_BLOCKED': 'source_access_denied',
                   'ROBOTS_DISALLOWED': 'source_access_denied', 'ROBOTS_UNKNOWN': 'source_access_denied',
                   'LOGIN_REQUIRED': 'source_access_denied', 'HTTP_ERROR': 'source_error',
                   'SOURCE_PARSE_ERROR': 'source_parse_error'}
        return {'code': mapping.get(code, 'source_error'), 'message': message,
                'detail_code': code, 'source': source}
    return {'code': 'source_error', 'message': f'{type(error).__name__}: {message}'[:500],
            'source': source}


def _record_outcome(run_id: str, source: str, outcome: dict) -> None:
    """Persist the latest per-source outcome separately from static registry state."""
    with transaction() as session:
        run = session.get(Run, run_id)
        if run is None:
            return
        stats = dict(run.stats_json or {})
        discovery = dict(stats.get('discovery') or {})
        outcomes = dict(discovery.get('outcomes') or {})
        outcomes[source] = outcome
        discovery['version'] = DISCOVERY_STATS_VERSION
        discovery['outcomes'] = outcomes
        stats['discovery'] = discovery
        run.stats_json = stats


def discover(run_id: str, source: str, limit: int = 50, **params) -> dict:
    """跑一个 adapter，记录按 record_kind 分流落库。单源失败记原因，不抛断批。"""
    if source not in registry.SOURCE_REGISTRY:
        raise AppError('VALIDATION_ERROR', f'未知数据源: {source}',
                       details={'supported': list(registry.SOURCE_IDS)})
    query = _query_from_run(run_id, limit, params)
    missing = _missing_required(source, query)
    if missing:
        raise AppError('VALIDATION_ERROR',
                       f"{registry.source_label(source)} 需要参数 {', '.join('--' + item for item in missing)}；"
                       '未指定时跳过该来源，不默认任何 HS',
                       details={'source': source, 'missing_params': missing})
    query_hash = _hash({key: value for key, value in query.items() if key != 'limit'})
    started = utcnow()
    try:
        records = _adapter(source)(query)
        failure = None
    except AppError as error:
        records, failure = [], _failure_from_error(source, error)
    except Exception as error:  # 单源失败不阻塞其他源（§3.1.6）
        records, failure = [], _failure_from_error(source, error)

    return ingest_records(run_id, source, records, query=query, query_hash=query_hash,
                          failure=failure, started=started)


def ingest_records(run_id: str, source: str, records: list[dict], *, query: dict,
                   query_hash: str, failure: dict | None = None,
                   started: object | None = None) -> dict:
    """Store pre-fetched source records with provenance and outcome bookkeeping.

    Used by both live adapters and the CSV/XLSX table importer. Callers remain
    responsible for validating required parameters and shaping the records.
    """
    with transaction() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise AppError('RUN_NOT_FOUND', f'批次不存在: {run_id}', 404)
        done = utcnow()
        started = started or done
        stored_ids = []
        candidate_ids = []
        stored_by_kind = {'entity': 0, 'market_stat': 0, 'event': 0}
        seen = {
            'entity': set(session.scalars(select(ProspectSourceCandidate.source_ref).where(
                ProspectSourceCandidate.run_id == run_id,
                ProspectSourceCandidate.source == source)).all()),
            'market_stat': set(session.scalars(select(ProspectMarketStat.source_ref).where(
                ProspectMarketStat.run_id == run_id,
                ProspectMarketStat.source == source)).all()),
            'event': set(session.scalars(select(ProspectSourceEvent.source_ref).where(
                ProspectSourceEvent.run_id == run_id,
                ProspectSourceEvent.source == source)).all()),
        }
        duplicates = invalid = 0
        for item in records or []:
            kind = item.get('record_kind') or registry.SOURCE_REGISTRY[source]['record_kind']
            if kind not in _KIND_TABLES:
                invalid += 1
                continue
            ref = str(item.get('source_ref') or '')
            if not ref:
                invalid += 1
                continue
            if ref in seen[kind]:
                duplicates += 1
                continue
            envelope_payload = {'query': query, 'raw': item.get('raw')}
            try:
                ciphertext, sha256, mode = envelopes.seal(envelope_payload)
            except envelopes.EnvelopeSecretUnavailable:
                # §3.5 开发降级：明文存信封并打 dev-insecure 标记。
                ciphertext, sha256, mode = envelopes.seal(envelope_payload, secret='')
                mode = 'dev-insecure'
            envelope_kwargs = dict(run_id=run_id, source=source, source_ref=ref,
                                   envelope_ciphertext=ciphertext, envelope_sha256=sha256,
                                   fetched_at=done)
            record_query = {key: value for key, value in query.items() if key != 'limit'}
            if kind == 'entity':
                candidate_id = uid('psc')
                session.add(ProspectSourceCandidate(
                    id=candidate_id, run_id=run_id, source=source, source_ref=ref,
                    name=str(item.get('name') or '')[:500], domain=item.get('domain'),
                    country=(str(item.get('country') or '')[:2].upper() or None),
                    city=item.get('city'), status='pending',
                    role=item.get('role') or (registry.SOURCE_REGISTRY[source].get('roles') or [None])[0],
                    region=item.get('region'), identity_key=item.get('identity_key') or ref,
                    source_url=item.get('source_url'), collected_at=_when(item.get('collected_at')) or done,
                    dataset_version=item.get('dataset_version'), query_hash=query_hash,
                    fields_json=item.get('fields') or {},
                    raw_json={'query': record_query, 'seal_mode': mode,
                              'record_kind': kind}))
                stored_by_kind['entity'] += 1
                stored_ids.append(candidate_id)
                candidate_ids.append(candidate_id)
            elif kind == 'market_stat':
                stat_id = uid('pms')
                session.add(ProspectMarketStat(
                    id=stat_id, run_id=run_id, source=source, source_ref=ref,
                    metric=str(item.get('metric') or 'value')[:120],
                    value=(float(item['value']) if isinstance(item.get('value'), (int, float))
                           and not isinstance(item.get('value'), bool) else None),
                    unit=item.get('unit'), geography=item.get('geography'),
                    partner=item.get('partner'), product_code=item.get('product_code'),
                    period=str(item.get('period')) if item.get('period') is not None else None,
                    label=item.get('label'), source_url=item.get('source_url'),
                    collected_at=_when(item.get('collected_at')) or done,
                    dataset_version=item.get('dataset_version'), query_hash=query_hash,
                    fields_json=item.get('fields') or {}))
                stored_by_kind['market_stat'] += 1
                stored_ids.append(stat_id)
            else:  # event
                event_id = uid('pse')
                year = item.get('event_year')
                session.add(ProspectSourceEvent(
                    id=event_id, run_id=run_id, source=source, source_ref=ref,
                    event_type=item.get('event_type'), event_year=int(year) if year else None,
                    event_date=item.get('event_date'), title=item.get('title'),
                    parties_json=item.get('parties') or [], source_url=item.get('source_url'),
                    collected_at=_when(item.get('collected_at')) or done,
                    dataset_version=item.get('dataset_version'), query_hash=query_hash,
                    fields_json=item.get('fields') or {}))
                stored_by_kind['event'] += 1
                stored_ids.append(event_id)
            session.add(ProspectSourceEnvelope(id=uid('pse'), **envelope_kwargs))
            seen[kind].add(ref)

        if failure is None and not records:
            failure = {'code': 'source_empty', 'message': '源返回空结果，不算失败', 'source': source}
        total = stored_by_kind['entity'] + stored_by_kind['market_stat'] + stored_by_kind['event']
        status = 'error' if failure and failure.get('code') != 'source_empty' else (
            'empty' if failure else 'ok')
        outcome = {
            'at': done.isoformat(), 'started_at': started.isoformat(),
            'status': status, 'returned': status == 'ok',
            'returned_records': len(records or []), 'stored': total,
            'stored_by_kind': stored_by_kind, 'duplicates': duplicates, 'invalid': invalid,
            'failure': failure, 'query_hash': query_hash,
            'params': {key: query[key] for key in ('hs', 'year', 'partner', 'category') if key in query},
        }
        stats = dict(run.stats_json or {})
        discovery = dict(stats.get('discovery') or {})
        outcomes = dict(discovery.get('outcomes') or {})
        outcomes[source] = outcome
        discovery['version'] = DISCOVERY_STATS_VERSION
        discovery['outcomes'] = outcomes
        stats['discovery'] = discovery
        run.stats_json = stats
        return {
            'run_id': run_id, 'source': source, 'record_kind': registry.SOURCE_REGISTRY[source]['record_kind'],
            'stored': total, 'stored_by_kind': stored_by_kind,
            'candidate_ids': candidate_ids,
            'record_ids': stored_ids, 'duplicates': duplicates, 'invalid': invalid,
            'status': status, 'failure': failure, 'query_hash': query_hash,
            'returned_records': len(records or []),
        }


def _plan_for_run(run_id: str, params: dict | None = None) -> tuple[dict, dict]:
    with transaction() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise AppError('RUN_NOT_FOUND', f'批次不存在: {run_id}', 404)
        spec = run.spec_json or {}
        plan = (run.plan_json or {}).get('discovery')
        fixed = {
            'page_limit_total': (run.plan_json or {}).get('page_limit_total'),
            'page_limit_per_company': (run.plan_json or {}).get('page_limit_per_company'),
            'paid_sources': spec.get('paid_sources', False),
            'budget': spec.get('budget', 0),
            'candidate_limit': ((run.plan_json or {}).get('initial_limits') or {}).get('candidate_limit'),
        }
    return spec, {'plan': plan, 'fixed': fixed}


def discovery_plan(run_id: str) -> dict:
    """The frozen registry plan plus the current live registry state."""
    spec, context = _plan_for_run(run_id)
    plan = context['plan'] or registry.plan_for_spec(spec, fixed_plan=context['fixed'])
    # Always expose live configured/ready state; the frozen plan keeps its
    # version and source list from create time.
    live = registry.plan_for_spec(spec, fixed_plan=context['fixed'])
    return {'run_id': run_id, 'frozen': plan, 'live': live,
            'note': 'frozen 创建时冻结；live 反映当前来源注册表与凭据状态。'
                    'ready 不等于本次已成功返回；成功与否看 outcomes。'}


def discover_all(run_id: str, limit: int = 50, **params) -> dict:
    """跑全部已就绪且适用的来源；单源失败不阻塞，全部失败才 partial_no_source。"""
    spec, context = _plan_for_run(run_id, params)
    query = _query_from_run(run_id, limit, params)
    outcomes = {}
    skipped = {}
    for source in registry.SOURCE_IDS:
        if not registry.source_applies(source, query.get('countries') or []):
            skipped[source] = 'not_applicable_for_countries'
            continue
        missing = _missing_required(source, query)
        if missing:
            skipped[source] = 'missing_params:' + ','.join(missing)
            continue
        if not registry.source_configured(source):
            skipped[source] = 'credential_missing'
            continue
        outcomes[source] = discover(run_id, source, limit=limit, **params)
    total = sum(outcome.get('stored', 0) for outcome in outcomes.values())
    all_failed = bool(outcomes) and all(outcome.get('failure') for outcome in outcomes.values())
    if all_failed:
        _mark_partial_no_source(run_id, outcomes)
    return {'run_id': run_id, 'sources': outcomes, 'skipped': skipped,
            'stored': total, 'partial_no_source': all_failed}


def _mark_partial_no_source(run_id: str, outcomes: dict) -> None:
    """硬规矩 #4：所有可用来源失败 → run 置 partial_no_source，保留已有候选。
    这里记录的是本轮没有可用数据源；不代表整个 run 失败或没有历史数据。"""
    with transaction() as session:
        run = session.get(Run, run_id)
        if run is None:
            return
        stats = dict(run.stats_json or {})
        stats['partial_no_source'] = {
            'at': utcnow().isoformat(),
            'sources': {source: outcome['failure'] for source, outcome in outcomes.items()},
            'note': '本轮没有可用数据源；保留已有候选，暂停 discover'}
        run.stats_json = stats


def list_candidates(run_id: str, source: str | None = None,
                    status: str | None = None, cursor: str | None = None,
                    limit: int = 100) -> dict:
    """discover --list：有界分页查看未核实池。不计入 discovered/qualified。"""
    try:
        offset = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        raise AppError('VALIDATION_ERROR', 'cursor 必须是非负整数') from None
    page = max(1, min(int(limit or 100), 200))
    statement = select(ProspectSourceCandidate).where(ProspectSourceCandidate.run_id == run_id)
    if source:
        statement = statement.where(ProspectSourceCandidate.source == source)
    if status:
        statement = statement.where(ProspectSourceCandidate.status == status)
    with transaction() as session:
        rows = session.scalars(statement.order_by(ProspectSourceCandidate.created_at,
            ProspectSourceCandidate.id).offset(offset).limit(page + 1)).all()
        has_more = len(rows) > page
        rows = rows[:page]
        items = [{'id': row.id, 'source': row.source, 'name': row.name, 'domain': row.domain,
                  'country': row.country, 'city': row.city, 'region': row.region,
                  'status': row.status, 'source_ref': row.source_ref,
                  'record_kind': row.record_kind, 'role': row.role,
                  'identity_key': row.identity_key, 'source_url': row.source_url,
                  'collected_at': row.collected_at.isoformat() if row.collected_at else None,
                  'dataset_version': row.dataset_version, 'fields': row.fields_json or {},
                  'reject_reason': row.reject_reason} for row in rows]
    return {'run_id': run_id, 'items': items, 'count': len(items),
            'cursor': str(offset + len(items)) if has_more else None,
            'has_more': has_more, 'limit': page,
            'note': '未核实候选不进合格计数、不进去重池（§3.1.3）'}


def list_market_stats(run_id: str, source: str | None = None, cursor: str | None = None,
                      limit: int = 100) -> dict:
    """查看独立的市场统计行。它们永远不是企业候选，也不进 discovered。"""
    try:
        offset = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        raise AppError('VALIDATION_ERROR', 'cursor 必须是非负整数') from None
    page = max(1, min(int(limit or 100), 200))
    statement = select(ProspectMarketStat).where(ProspectMarketStat.run_id == run_id)
    if source:
        statement = statement.where(ProspectMarketStat.source == source)
    with transaction() as session:
        rows = session.scalars(statement.order_by(ProspectMarketStat.created_at,
            ProspectMarketStat.id).offset(offset).limit(page + 1)).all()
        has_more = len(rows) > page
        rows = rows[:page]
        items = [{'id': row.id, 'source': row.source, 'source_ref': row.source_ref,
                  'metric': row.metric, 'value': row.value, 'unit': row.unit,
                  'geography': row.geography, 'partner': row.partner,
                  'product_code': row.product_code, 'period': row.period, 'label': row.label,
                  'source_url': row.source_url, 'fields': row.fields_json or {}}
                 for row in rows]
    return {'run_id': run_id, 'record_kind': 'market_stat', 'items': items,
            'count': len(items), 'cursor': str(offset + len(items)) if has_more else None,
            'has_more': has_more, 'limit': page,
            'note': '市场统计只用于选择地区和品类，不是企业候选，不计入 discovered/qualified'}


def list_events(run_id: str, source: str | None = None, cursor: str | None = None,
                limit: int = 100) -> dict:
    try:
        offset = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        raise AppError('VALIDATION_ERROR', 'cursor 必须是非负整数') from None
    page = max(1, min(int(limit or 100), 200))
    statement = select(ProspectSourceEvent).where(ProspectSourceEvent.run_id == run_id)
    if source:
        statement = statement.where(ProspectSourceEvent.source == source)
    with transaction() as session:
        rows = session.scalars(statement.order_by(ProspectSourceEvent.created_at,
            ProspectSourceEvent.id).offset(offset).limit(page + 1)).all()
        has_more = len(rows) > page
        rows = rows[:page]
        items = [{'id': row.id, 'source': row.source, 'source_ref': row.source_ref,
                  'event_type': row.event_type, 'event_year': row.event_year,
                  'event_date': row.event_date, 'title': row.title,
                  'parties': row.parties_json or [], 'source_url': row.source_url,
                  'fields': row.fields_json or {}} for row in rows]
    return {'run_id': run_id, 'record_kind': 'event', 'items': items,
            'count': len(items), 'cursor': str(offset + len(items)) if has_more else None,
            'has_more': has_more, 'limit': page,
            'note': '事件只记录当时的公告/交易与各方角色，不推断当前采购意向'}


def reject_candidate(run_id: str, candidate_id: str, reason: str) -> dict:
    """--reject：reason 必填，空串报错（硬规矩 #12）。"""
    if not str(reason or '').strip():
        raise AppError('VALIDATION_ERROR', REJECT_REASONS_REQUIRED)
    with transaction() as session:
        row = session.get(ProspectSourceCandidate, candidate_id)
        if row is None or row.run_id != run_id:
            raise AppError('NOT_FOUND', f'未核实候选不存在: {candidate_id}', 404)
        row.status = 'rejected'
        row.reject_reason = str(reason).strip()
    return {'id': candidate_id, 'status': 'rejected', 'reason': str(reason).strip()}


def verify_candidate(run_id: str, candidate_id: str) -> dict:
    """核实通过：置 verified。真正进入候选公司仍必须走 advance + 证据。"""
    with transaction() as session:
        row = session.get(ProspectSourceCandidate, candidate_id)
        if row is None or row.run_id != run_id:
            raise AppError('NOT_FOUND', f'未核实候选不存在: {candidate_id}', 404)
        row.status = 'verified'
        return {'id': candidate_id, 'status': 'verified'}


def explain_envelope(run_id: str, candidate_id: str, *, confirmed: bool = False) -> dict:
    """--explain：解密信封，需人确认（§3.1.5）。解密失败返回状态，不中断。"""
    if not confirmed:
        raise AppError('CONFIRMATION_REQUIRED',
                       '解密原始记录信封需人确认；重跑时加 --yes', 428,
                       details={'candidate_id': candidate_id})
    with transaction() as session:
        candidate = session.get(ProspectSourceCandidate, candidate_id)
        if candidate is None or candidate.run_id != run_id:
            raise AppError('NOT_FOUND', f'未核实候选不存在: {candidate_id}', 404)
        envelope = session.scalars(select(ProspectSourceEnvelope).where(
            ProspectSourceEnvelope.run_id == run_id,
            ProspectSourceEnvelope.source_ref == candidate.source_ref)).first()
    if envelope is None:
        return {'id': candidate_id, 'status': 'undecryptable', 'reason': 'envelope_missing'}
    from ..secrets import secrets_status
    status = secrets_status()
    if status['envelope'] == 'dev-insecure':
        return {'id': candidate_id, 'status': 'ok', 'mode': 'plaintext',
                'envelope_sha256': envelope.envelope_sha256,
                'payload': {'note': 'dev-insecure：开发环境信封为明文存储'},
                'source_ref': candidate.source_ref}
    result = envelopes.open_envelope(envelope.envelope_ciphertext)
    if result['status'] != 'ok':
        # 硬规矩 #3：解密失败返回状态；原密文保留（不动数据库），另存 hex。
        result.setdefault('envelope_sha256', envelope.envelope_sha256)
        result['ciphertext_hex'] = envelope.envelope_ciphertext  # base64 文本原样返回
        return {'id': candidate_id, **result}
    return {'id': candidate_id, 'status': 'ok', 'mode': result.get('mode'),
            'envelope_sha256': envelope.envelope_sha256,
            'payload': result['payload'], 'source_ref': candidate.source_ref}


def enable_legacy(run_id: str) -> dict:
    """--legacy-search（§3.6 降级模式）：跳过所有 adapter，直接人工发现流程。

    产出结构与新版一致，只是没有 source_ref；status 标 ``mode: legacy``，
    导出报告第一行写明。降级是保命，不是退步。
    """
    if not _run_exists(run_id):
        raise AppError('RUN_NOT_FOUND', f'批次不存在: {run_id}', 404)
    with transaction() as session:
        run = session.get(Run, run_id)
        stats = dict(run.stats_json or {})  # 拷贝：原地改 JSONB 不会被 flush（硬坑）。
        stats['mode'] = 'legacy'
        stats['legacy_note'] = '本轮为降级模式：已注册数据源不可用或被明确指定跳过，发现环节回到人工搜索；候选无 source_ref。'
        run.stats_json = stats
    return {'run_id': run_id, 'mode': 'legacy',
            'note': '已跳过数据源适配器；请按 SKILL.md 的人工发现流程继续，候选仍走 advance + 证据提交。'}


def sources_status(run_id: str | None = None) -> dict:
    """sources 命令：支持 / 已配置 / 本次已成功返回，三项分开。"""
    import os
    from ..secrets import secrets_status
    secrets = secrets_status()
    outcomes = {}
    if run_id:
        with transaction() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise AppError('RUN_NOT_FOUND', f'批次不存在: {run_id}', 404)
            outcomes = dict(((run.stats_json or {}).get('discovery') or {}).get('outcomes') or {})
    result = {}
    for source_id, entry in registry.SOURCE_REGISTRY.items():
        configured = registry.source_configured(source_id)
        outcome = outcomes.get(source_id) or {}
        returned = bool(outcome.get('returned'))
        result[source_id] = {
            'available': configured,
            'supported': True,
            'configured': configured,
            'returned': returned if run_id else None,
            'last_status': outcome.get('status') if run_id else None,
            'last_outcome': outcome or None,
            'credential': entry.get('credential') or 'public',
            'label': entry['label'],
            'kind': entry['kind'],
            'record_kind': entry['record_kind'],
            'roles': list(entry['roles']),
            'role_label': entry['role_label'],
            'country_scope': entry['country_scope'],
            'cost': entry['cost'],
            'url': entry['url'],
            'required_params': list(entry['required_params']),
            'note': entry.get('notes', ''),
        }
    result['registry_version'] = registry.DISCOVERY_REGISTRY_VERSION
    result['secrets'] = secrets
    result['note'] = ('supported 为静态注册表；configured 为当前凭据环境；'
                      'returned 只表示该批次最近一次调用是否成功返回。'
                      '结构化源当前覆盖美国零售买家表、加拿大进口商库、EU TED、Eurostat 与 Google Places；'
                      '未覆盖东南亚。')
    return result
