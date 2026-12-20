"""Fail-closed contact projections and source attribution."""
from collections import Counter, defaultdict
from html import escape
import json
from math import ceil
import os
import tempfile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.errors import AppError
from .contact_qa import reconcile, metrics
from .roster import digest
from .selection import project, independent, key
from .contract import WEIGHTS


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',',':'))


def write(path, text):
    """Replace a single file after flushing. Interrupted staging files are never deliverables."""
    with tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def contribution(rows, evidence, attempts):
    counts, causes = {}, defaultdict(Counter)
    refs = {e['evidence_id']:e for e in evidence}
    seen, filled, contributed, conflicts = set(), set(), defaultdict(list), set()
    bad = {(r['entity_id'],f) for r in rows for f in WEIGHTS if r[f+'_status']=='conflicting'}
    for a in attempts:
        source = a['source_family'] or a['source_type']
        for field, reason in a['reasons'].items():
            pair, output = (a['entity_id'], field), (source, field)
            c = counts.setdefault(output, dict(source=source, field=field, attempts=0, accessible=0,
                produced=0, missing_attempts=0, first_fill=0, corroborations=0, conflicts=0,
                requests=0, elapsed_ms=0))
            c['attempts'] += 1
            c['requests'] += int(a['requested'])
            c['elapsed_ms'] = round(c['elapsed_ms']+a['elapsed_ms'],2)
            c['accessible'] += int(reason in ('observed','identity_ambiguous','no_public_value'))
            if pair not in filled and (source,pair) not in seen:
                c['missing_attempts'] += 1
                seen.add((source,pair))
            items = [refs[r] for r in a['evidence_ids'] if r in refs and refs[r]['field']==field]
            c['produced'] += bool(items)
            if not items:
                causes[output][reason] += 1
            for e in items:
                if e['eligibility'] != 'eligible':
                    continue
                if pair in bad and (source,pair) not in conflicts:
                    c['conflicts'] += 1
                    conflicts.add((source,pair))
                if pair not in filled and e['purpose']!='registered':
                    c['first_fill'] += 1
                    filled.add(pair)
                prior = contributed[key(e)]
                if not independent(prior) and independent([*prior,e]):
                    c['corroborations'] += 1
                prior.append(e)
    for output,c in counts.items():
        c['first_fill_pct'] = round(c['first_fill']*100/c['missing_attempts'],2) if c['missing_attempts'] else None
        c['main_failure'] = next(iter(causes[output].most_common(1)), ('',0))[0]
    return list(counts.values())


def sheet(book, title, records, columns):
    ws = book.create_sheet(title)
    headers = list(dict.fromkeys([*columns, *(k for r in records for k in r)]))
    ws.freeze_panes = 'B2'
    ws.sheet_view.showGridLines = False
    for col, header in enumerate(headers,1):
        ws.column_dimensions[get_column_letter(col)].width = max(len(header)+5, {
            'company_name':40,'email':36,'address':46,'excerpt':74,'source_url':52,'value':80,
            'identity_basis':55,'actions':54,'normalized_value':36,'raw_value':36,
            'entity_id':32,'evidence_id':36,'phone':26,'collected_at':34}.get(header,23))
    for i, record in enumerate([dict(zip(headers,headers)),*records],1):
        lines = 1
        for j, k in enumerate(headers,1):
            value = record.get(k)
            if isinstance(value, (dict,list)):
                value = encode(value)
            if isinstance(value,str) and len(value)>32767:
                raise AppError('CELL_TOO_LONG','单元格超出 Excel 限制，请缩短单条证据或拆批')
            cell = ws.cell(i,j,value)
            if isinstance(value,str):
                cell.data_type = 's'
                cell.number_format = '@'
                width = ws.column_dimensions[get_column_letter(j)].width-3
                lines = max(lines,sum(max(1,ceil(sum(2 if ord(c)>255 else 1 for c in part)/width))
                                      for part in value.splitlines()))
            cell.alignment = Alignment(vertical='center',wrap_text=True)
            if i==1:
                cell.font = Font(bold=True,color='FFFFFF')
                cell.fill = PatternFill('solid',fgColor='184B63')
            elif i%2==0:
                cell.fill = PatternFill('solid',fgColor='EDF6F8')
            if i>1 and k.endswith('_status') and value in ('conflicting','invalid','stale'):
                cell.font = Font(color='A23815',bold=True)
        ws.row_dimensions[i].height = 30 if i==1 else min(405,max(43,17*(lines+1)))
    ws.auto_filter.ref = ws.dimensions


def workbook(path, rows, evidence, todo, stats, manifest):
    book = Workbook()
    book.remove(book.active)
    sheet(book,'企业主表',rows,['input_id','company_name','business_grade','phone','email','address',
          'address_purpose','registered_address','contact_score','needs_followup','actions','entity_id','duplicate_of'])
    sheet(book,'证据明细',evidence,['evidence_id','entity_id','field','purpose','raw_value','normalized_value',
          'source_url','excerpt','collected_at','confidence','source_family','identity_basis','verification_status'])
    sheet(book,'待补视图',todo,['input_id','entity_id','actions'])
    sheet(book,'来源统计',stats,['source','field','attempts','accessible','produced','first_fill',
          'corroborations','conflicts','elapsed_ms','main_failure'])
    notes = [dict(key=k,value=v) for k,v in manifest.items() if k not in ('metrics','difference','review_sample')]
    notes.append(dict(key='review_sample',value=str(len(manifest['review_sample']))+' 条，详见 manifest.json'))
    notes.extend(dict(key=k,value=v) for k,v in manifest['metrics'].items())
    notes.append(dict(key='差异详情',value='manifest.json → difference，按 input_id 比较'))
    sheet(book,'运行说明',notes,['key','value'])
    book.save(path)


def status(state, rules, now):
    rows, evidence, todo, attempts = project(state,rules,now)
    issues = reconcile(state['spec'],rows,evidence,todo,now)
    if issues:
        raise AppError('CONTACT_QA_FAILED','名单或证据对账失败', details=issues)
    summaries = metrics(state['spec'], rows, state['reviews'].values())
    stopped = ('paused' if state['paused'] else 'budget_exhausted' if todo and any(
        a['result']=='budget_exhausted' for a in attempts) else 'needs_followup' if todo else
        'complete' if summaries['quality_pass'] else 'quality_gap')
    return dict(run_id=state['run_id'], mode='contact_enrich', status=stopped, metrics=summaries,
                pages_used=len(state['cache']), requests=sum(a['requested'] for a in attempts),
                attempts=len(attempts), evidence=len(evidence), qa='passed'), (rows,evidence,todo,attempts)


def progress(path, summary):
    m = summary['metrics']
    data = [('输入',m['rows']),('独立企业',m['entities']),('待补',m['followup']),
            ('证据',summary['evidence']),('实际详情请求',summary['requests']),('已用页数',summary['pages_used'])]
    for k, label in [('a_phone','A级公开电话'),('traceable','来源可追溯'),('office','办公地址'),('email','邮箱')]:
        metric = m[k]
        data.append((label, f"{metric['numerator']} / {metric['denominator']}" if metric['denominator'] else 'N/A'))
    cards = ''.join(f'<div>{label}<strong>{value}</strong></div>' for label,value in data)
    write(path, '<!doctype html><html lang="zh"><meta charset="utf-8"><meta http-equiv="refresh" content="30">'
          '<meta name="viewport" content="width=device-width, initial-scale=1"><title>联系方式补全</title>'
          '<style>body{font:17px system-ui;color:#183f55;max-width:960px;margin:5vw auto;padding:20px}'
          'main{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:14px}'
          'div{background:#edf6f8;padding:20px}strong{display:block;font-size:30px}</style>'
          f'<h1>联系方式补全 · {escape(summary["run_id"])}</h1><p>{summary["status"]}</p><main>{cards}</main>'
          f'<p>公开渠道不代表接通。人工可达性 {m["reachability"]}</p></html>')


def export(state, rules, now, directory, *, label='contact_enrich', sample=None):
    from app.release import versions
    spec = state['spec']
    directory.mkdir(parents=True, exist_ok=True)
    try:
        summary, (rows, evidence, todo, attempts) = status(state,rules,now)
    except AppError as exc:
        write(directory/'qa-failed.json',encode(exc.body()))
        raise
    stats = contribution(rows,evidence,attempts)
    manifest = dict(summary, label=label, versions=versions(), evaluated_at=now.isoformat(),
                    snapshot_hash=state['snapshot_hash'], difference=state['difference'],
                    gaps=dict(Counter(f+':'+r[f+'_reason_code'] for r in rows for f in r['actions'])),
                    created_with=state.get('created_with',versions()),
                    definitions={'input_id':'原名单 ID','entity_id':'独立企业 ID','duplicate_of':'重复行代表 ID',
                                 'evidence_ids':'优先值证据','candidate_ids':'全部候选证据',
                                 'status':'字段状态','reason_code':'原因','next_action':'下一步',
                                 'phone':'多个合格号码以换行分隔全部列出',
                                 'office':'办公地址','registered':'注册地址','null':'分母为零时为 N/A'},
                    review_sample=sample or [], tokens=None,
                    unexecuted=['自动外呼','发信'] + ([] if state['reviews'] else ['人工拨测']),
                    **{k:spec[k] for k in ('fields','page_budget','total_budget','input_hash','columns',
                                           'rule_version','sheet','require_second','freshness_days')})
    # Publish the manifest last. The caller owns one replaceable bundle per run.
    for filename,records in [('main',rows),('evidence',evidence),('attempts',attempts),
                             ('followup',todo),('sources',stats)]:
        write(directory/(filename+'.jsonl'), ''.join(encode(r)+'\n' for r in records))
    workbook(directory/'contacts.xlsx',rows,evidence,todo,stats,manifest)
    manifest['files'] = {p.name:digest(p.read_bytes()) for p in directory.iterdir()
                         if p.suffix in ('.jsonl','.xlsx')}
    write(directory/'manifest.json',encode(manifest))
    progress(directory/'progress.html',summary)
    return manifest
