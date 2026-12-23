"""Batch-scoped source-record -> company provenance links.

The agent names the unverified source record ids it used on the candidate
(``discovery_links``). The core validates the link ids exist in the same run
and writes the association in the same transaction that creates the Company
row, so a delivered company can always point back to its original source rows.
"""
from __future__ import annotations

from sqlalchemy import select

from ..persistence import transaction, uid, utcnow
from ..persistence.models import (ProspectCompanySourceLink, ProspectSourceCandidate,
                                  ProspectSourceEvent, ProspectMarketStat)


def record_links(session, run_id: str, company_id: str, candidate_ids) -> int:
    """Insert missing links for one company; never raises for unknown ids."""
    ids = [str(item) for item in (candidate_ids or []) if item][:20]
    if not ids or not company_id:
        return 0
    rows = list(session.scalars(select(ProspectSourceCandidate).where(
        ProspectSourceCandidate.run_id == run_id,
        ProspectSourceCandidate.id.in_(ids))))
    if not rows:
        return 0
    existing = {(row.source, row.source_ref) for row in session.scalars(select(
        ProspectCompanySourceLink).where(
        ProspectCompanySourceLink.run_id == run_id,
        ProspectCompanySourceLink.company_id == company_id))}
    added = 0
    for candidate in rows:
        if candidate.record_kind != 'entity':
            continue
        if (candidate.source, candidate.source_ref) in existing:
            continue
        session.add(ProspectCompanySourceLink(
            id=uid('pcl'), run_id=run_id, company_id=company_id,
            source=candidate.source, source_ref=candidate.source_ref,
            candidate_id=candidate.id, role=candidate.role, linked_at=utcnow(),
            evidence_json={'dataset_version': candidate.dataset_version,
                           'identity_key': candidate.identity_key,
                           'source_url': candidate.source_url,
                           'collected_at': candidate.collected_at.isoformat()
                           if candidate.collected_at else None}))
        existing.add((candidate.source, candidate.source_ref))
        added += 1
    return added


def delete_company_links(session, company_id: str) -> None:
    for row in session.scalars(select(ProspectCompanySourceLink).where(
            ProspectCompanySourceLink.company_id == company_id)):
        session.delete(row)


def links_for_companies(session, run_id: str, company_ids: list[str]) -> list[ProspectCompanySourceLink]:
    if not company_ids:
        return []
    return list(session.scalars(select(ProspectCompanySourceLink).where(
        ProspectCompanySourceLink.run_id == run_id,
        ProspectCompanySourceLink.company_id.in_(company_ids))))


def optional_sheets(session, run_id: str, company_ids: list[str], company_names: dict,
                    outcomes: dict | None = None) -> list[dict]:
    """Build the optional 采购证据 / 渠道贡献 / 市场统计 sheets for an export.

    Returns an empty list for legacy runs without any linked discovery records
    so existing exports keep the historical sheet list exactly.
    """
    links = links_for_companies(session, run_id, company_ids)
    if not links:
        return []
    candidates = {row.id: row for row in session.scalars(select(ProspectSourceCandidate).where(
        ProspectSourceCandidate.run_id == run_id,
        ProspectSourceCandidate.id.in_({link.candidate_id for link in links if link.candidate_id})))}
    events = list(session.scalars(select(ProspectSourceEvent).where(
        ProspectSourceEvent.run_id == run_id)))
    stats = list(session.scalars(select(ProspectMarketStat).where(
        ProspectMarketStat.run_id == run_id)))
    from . import registry

    evidence_columns = ['company_id', 'company_name', 'source', 'source_label', 'source_ref',
                        'role', 'country', 'city', 'region', 'category', 'year', 'origin',
                        'hs', 'collected_at', 'source_url', 'row_locator', 'excerpt',
                        'caveat', 'pending_review']
    evidence_headers = {
        'company_id': '企业ID', 'company_name': '企业名称', 'source': '来源ID',
        'source_label': '来源', 'source_ref': '来源记录ID', 'role': '原始角色',
        'country': '国家', 'city': '城市', 'region': '州/省', 'category': '来源类别',
        'year': '数据年份', 'origin': '原产国', 'hs': 'HS 编码', 'collected_at': '采集时间',
        'source_url': '来源网址', 'row_locator': '原始行定位', 'excerpt': '原文摘录',
        'caveat': '口径说明', 'pending_review': '待核项',
    }
    evidence_rows = []
    for link in sorted(links, key=lambda item: (item.company_id, item.source, item.source_ref)):
        candidate = candidates.get(link.candidate_id or '')
        if candidate is None:
            continue
        fields = candidate.fields_json or {}
        evidence_rows.append({
            'company_id': link.company_id,
            'company_name': company_names.get(link.company_id, ''),
            'source': link.source,
            'source_label': registry.source_label(link.source),
            'source_ref': link.source_ref,
            'role': candidate.role or link.role,
            'country': candidate.country,
            'city': candidate.city,
            'region': candidate.region,
            'category': fields.get('category'),
            'year': fields.get('year'),
            'origin': fields.get('origin'),
            'hs': fields.get('hs'),
            'collected_at': candidate.collected_at.isoformat() if candidate.collected_at else None,
            'source_url': candidate.source_url,
            'row_locator': fields.get('row_locator'),
            'excerpt': fields.get('source_excerpt') or fields.get('excerpt'),
            'caveat': fields.get('caveat') or fields.get('note'),
            'pending_review': fields.get('pending_review') or (
                '名单身份只证明当时被列入/归类；官网主体、当前经营与角色需另行核对'),
        })

    contribution_columns = ['source', 'source_label', 'record_kind', 'source_records',
                            'linked_exported', 'sole_source_exported', 'multi_source_exported',
                            'last_status', 'note']
    contribution_headers = {
        'source': '来源ID', 'source_label': '来源', 'record_kind': '记录类型',
        'source_records': '本批次源记录数', 'linked_exported': '关联交付企业数',
        'sole_source_exported': '仅本来源发现企业数', 'multi_source_exported': '多源佐证企业数',
        'last_status': '最近一次返回', 'note': '口径说明',
    }
    by_company: dict[str, set[str]] = {}
    for link in links:
        by_company.setdefault(link.company_id, set()).add(link.source)
    from collections import Counter
    linked_counts = Counter(link.source for link in links)
    sole_counts = Counter(next(iter(sources)) for sources in by_company.values() if len(sources) == 1)
    multi_counts = Counter(source for sources in by_company.values() if len(sources) > 1
                           for source in sources)
    total_counts = Counter(row.source for row in session.scalars(select(ProspectSourceCandidate).where(
        ProspectSourceCandidate.run_id == run_id)))
    stats_counts = Counter(row.source for row in stats)
    event_counts = Counter(row.source for row in events)
    contribution_rows = []
    for source in sorted(set(linked_counts) | set(total_counts) | set(stats_counts) | set(event_counts)):
        outcome = (outcomes or {}).get(source) or {}
        contribution_rows.append({
            'source': source, 'source_label': registry.source_label(source),
            'record_kind': registry.SOURCE_REGISTRY.get(source, {}).get('record_kind'),
            'source_records': total_counts.get(source, 0) + stats_counts.get(source, 0)
                              + event_counts.get(source, 0),
            'linked_exported': len({link.company_id for link in links if link.source == source}),
            'sole_source_exported': sole_counts.get(source, 0),
            'multi_source_exported': multi_counts.get(source, 0),
            'last_status': outcome.get('status'),
            'note': ('首次发现归一个来源；仅本来源发现的交付企业单列，多源佐证另计，'
                     '不要把交叉命中相加。'),
        })

    sheets = [
        {'name': '采购证据', 'columns': evidence_columns, 'headers': evidence_headers,
         'rows': evidence_rows, 'id_column': 'company_id'},
        {'name': '渠道贡献', 'columns': contribution_columns, 'headers': contribution_headers,
         'rows': contribution_rows},
    ]
    if stats:
        stat_columns = ['source', 'source_label', 'metric', 'value', 'unit', 'geography',
                        'partner', 'product_code', 'period', 'label', 'source_ref', 'source_url']
        stat_headers = {'source': '来源ID', 'source_label': '来源', 'metric': '指标',
                        'value': '数值', 'unit': '单位', 'geography': '报告国家/地区',
                        'partner': '伙伴国', 'product_code': 'HS 编码', 'period': '期间',
                        'label': '说明', 'source_ref': '来源记录ID', 'source_url': '来源网址'}
        stat_rows = [{
            'source': row.source, 'source_label': registry.source_label(row.source),
            'metric': row.metric, 'value': row.value, 'unit': row.unit,
            'geography': row.geography, 'partner': row.partner,
            'product_code': row.product_code, 'period': row.period,
            'label': row.label, 'source_ref': row.source_ref, 'source_url': row.source_url,
        } for row in stats]
        sheets.append({'name': '市场统计', 'columns': stat_columns, 'headers': stat_headers,
                       'rows': stat_rows})
    return sheets
