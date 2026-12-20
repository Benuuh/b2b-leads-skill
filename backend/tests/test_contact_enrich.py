"""Contact Enrichment v1.0 acceptance fixtures. All contact data are synthetic."""
import json
from datetime import datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.contact.contact_fetch import decode
from app.contact.contact_normalize import normalize
from app.contact.contact_qa import reconcile, metrics
from app.contact.engine import process, start, review, plan
from app.contact.roster import roster, difference
from app.contact.selection import project
from app.errors import AppError
from app.web.errors import WebError

NOW = datetime.fromisoformat('2025-01-15T10:00:00+08:00')
AT = '2025-01-15T08:00:00+08:00'
NAME = '示例甲物流有限公司'
OTHER = '示例乙物流有限公司'
TEL = '010-87654321'
OTHER_TEL = '010-87654322'
BASE = dict(input_id='007', company_name=NAME, business_grade='A')
TASK = dict(mode='contact_enrich', country_code='CN', rows=[BASE])


def page(body, host='directory.example.org', **kw):
    return dict(dict(input_id='007', source_url='https://'+host+'/entry', source_type='directory',
                     html=body, collected_at=AT), **kw)


def run(*pages, **config):
    state = start('demo', roster({**TASK, **config}))
    process(state, {'pages':list(pages)}, [], NOW)
    rows, ev, todo, log = project(state, [], NOW)
    assert reconcile(state['spec'],rows,ev,todo,NOW) == {}
    return state,rows[0],ev,todo,log


@pytest.mark.parametrize('code',[403,404,None])
def test_t01_t02_no_site_and_official_failure(code):
    fail = [page(NAME,'failed.example.org',source_type='official',status=code)] if code else []
    _,row,ev,todo,log = run(*fail,page(NAME+' 电话 '+TEL))
    assert row['phone']=='+861087654321' and row['phone_status']=='observed'
    assert ev[0]['tier']=='S2' and ev[0]['verification_status']=='untested'
    assert row['contact_score']==27 and todo[0]['actions']['phone']=='seek_second_source'
    if code:
        assert log[0]['result']==f'http_{code}'


def test_t03_gbk_short_page_and_links():
    raw = f'<meta charset=gb2312><article>{NAME} <a href="tel:{TEL}">电话</a></article>'
    html,enc=decode(raw.encode('gbk'),'text/html;charset=UTF-8')
    assert enc in ('gb2312','gb18030') and run(page(html))[1]['phone']
    assert decode(NAME.encode('utf-8-sig'),'charset=GBK')[0]==NAME
    with pytest.raises(WebError):
        decode(b'\xff\x00\xaa')


def test_t04_mid_card_alias():
    alias='Demo Logistics Ltd'
    card=page('Member profile | '+alias+' | Tel '+TEL)
    assert run(card)[1]['phone'] is None
    proof=dict(name=alias,source_url='https://demo.example.org/about',excerpt=NAME+' / '+alias)
    assert run(card,rows=[dict(BASE,aliases=[proof])])[1]['phone']
    assert not run(page('Customer: '+NAME+' '+TEL))[1]['phone']


def test_t05_hijack_and_challenge():
    p=page('<title>在线赌场</title>'+NAME+' '+TEL,final_url='https://wrong.example.org/')
    assert run(p)[4][0]['result']=='suspected_hijack'
    assert run(page('安全验证 '+NAME+' '+TEL))[4][0]['result']=='challenge'
    assert run(page(NAME+' '+TEL,final_url='https://other.example.org/'))[1]['phone']


def test_t06_neighbor_and_platform():
    _,row,ev,_,_=run(page(f'<table><tr><td>{NAME}</td><td>传真 {TEL}</td></tr>'
                           f'<tr><td>{OTHER}</td><td>{OTHER_TEL}</td></tr></table>'
                           f'<footer>平台客服 {TEL}</footer>'))
    assert not ev and not row['phone']
    assert not run(page(NAME+'西区分公司 电话 '+TEL))[1]['phone']


def test_t07_reprints():
    def item(host, family):
        return page(NAME+' '+TEL,host,source_family=family,independence_basis='原始采集记录')
    a=item('example.net','origin')
    assert run(a,item('example.com','origin'))[1]['phone_status']=='observed'
    assert run(a,item('example.com','independent'))[1]['phone_status']=='cross_confirmed'


def test_t08_multiple_phones_are_all_listed():
    s,row,ev,todo,_=run(page(NAME+' '+TEL),page(NAME+' '+OTHER_TEL,'alt.example.org'))
    numbers=normalize('phone',TEL,'CN')[0],normalize('phone',OTHER_TEL,'CN')[0]
    assert row['phone']=='\n'.join(sorted(numbers))
    assert row['phone_status']=='multiple' and row['phone_reason_code']=='multiple_numbers_listed'
    assert row['phone_purpose']=='multiple' and row['phone_next_action']=='none'
    assert set(row['phone_evidence_ids'])=={e['evidence_id'] for e in ev}
    assert 'phone' not in row['actions'] and 'phone' not in todo[0]['actions']
    assert metrics(s['spec'],[row],[])['a_phone']['numerator']==1
    # A business landline and a mobile number are both listed too.
    _,mixed,_,_,_=run(page(f'{NAME} 电话 {TEL} 手机 {OTHER_TEL}'))
    assert mixed['phone_status']=='multiple'
    assert mixed['phone']=='\n'.join(sorted(numbers)) and len(mixed['phone_evidence_ids'])==2


def test_t08_review_keeps_all_numbers_and_removes_disconnected_value():
    s,row,ev,_,_=run(page(NAME+' '+TEL),page(NAME+' '+OTHER_TEL,'alt.example.org'))
    item=dict(input_id='007', normalized_value=ev[0]['normalized_value'], field='phone',
              purpose=ev[0]['purpose'],authorized=True,record_id='review-1',verified_at=NOW.isoformat(),
              verification_status='confirmed')
    review(s,[item],[],NOW)
    listed=project(s,[],NOW)[0][0]
    assert listed['phone_status']=='multiple' and len(listed['phone'].split('\n'))==2
    review(s,[dict(item,record_id='review-2',verification_status='disconnected')],[],NOW)
    remaining=project(s,[],NOW)[0][0]
    assert remaining['phone']==ev[1]['normalized_value'] and remaining['phone_status']=='observed'


def test_t09_registered_address():
    _,row,*_=run(page(NAME+' 注册地址：示例市示例路8号1楼302室',source_type='registry'))
    assert row['address'].endswith('302室') and row['address_purpose']=='registered'
    assert row['contact_score']==0 and row['address_next_action']=='find_office'


def test_t10_empty_and_partial():
    s,row,*_=run(page(NAME+' 暂无'))
    assert row['phone_status']=='missing' and row['needs_followup']
    assert metrics(s['spec'],[row],[])['quality_pass'] is False
    row=run(page(NAME+' <a href="mailto:Ops@EXAMPLE.ORG">邮箱</a>'),fields=['email'])[1]
    assert row['email']=='Ops@example.org' and row['contact_score']==60
    assert not row['needs_followup']


def test_t11_missing_extra_and_cross_reference():
    s=start('demo',roster(dict(TASK, rows=[dict(BASE,input_id=str(i)) for i in range(210)])))
    rows,ev,todo,_=project(s,[],NOW)
    issues=reconcile(s['spec'],rows[:-1],ev,todo,NOW)
    assert issues['missing']==['209'] and issues['followup']==['209']
    s,row,ev,todo,_=run(page(NAME+' '+TEL))
    ev[0]['entity_id']='wrong'
    assert reconcile(s['spec'],[row],ev,todo,NOW)['evidence']


def test_t12_replay_budget_and_duplicate_rows():
    p=page(NAME+' '+TEL)
    s,row,ev,_,log=run(p,p,rows=[BASE,dict(BASE,input_id='008')])
    previous=json.dumps(s,sort_keys=True)
    process(s,dict(pages=[p,p]),[],NOW)
    assert json.dumps(s,sort_keys=True)==previous and len(log)==len(ev)==1
    assert project(s,[],NOW)[0][1]['duplicate_of']=='007'
    s,row,*_=run(p,page_budget=0)
    assert row['phone_reason_code']=='budget_exhausted' and not s['reservations']


def test_t13_no_leak():
    s,row,ev,todo,log=run(page(NAME+' 电话 '+TEL+' 邮箱 Mail@example.org'),
                         exclusions=[dict(type='phone',value='+861087654321')])
    assert TEL not in json.dumps([row,ev,todo,log]) and row['phone_status']=='suppressed'
    assert row['email']=='Mail@example.org'
    rows,ev,todo,log=project(s,[dict(type='company',value=NAME)],NOW)
    assert not ev and not log and not todo and 'company_name' not in rows[0]


def test_t14_legacy_mode():
    from app.schemas import parse_segment
    from app.capabilities import RULE_VERSION
    assert RULE_VERSION=='b2b-policy-3-cn1'
    # Contact fields cannot accidentally get into legacy research.
    with pytest.raises((AppError,ValueError)):
        parse_segment(TASK)


def test_csv_json_id_generation_and_bad_ids(tmp_path):
    csv=tmp_path/'名单.csv'
    csv.write_text('序号,企业\n001,甲\n,乙\n',encoding='utf-8-sig')
    task=dict(mode='contact_enrich',input_file=csv.name,columns={'input_id':'序号','company_name':'企业'})
    a=roster(task,tmp_path)
    assert a['rows'][0]['input_id']=='001' and a==roster(task,tmp_path)
    csv.write_text('序号,企业\n001,丙\n,乙\n',encoding='utf-8')
    assert difference(a,roster(task,tmp_path))['changed']==['001']
    with pytest.raises(AppError,match='补全') as exc:
        roster(dict(TASK,rows=[BASE,BASE]))
    assert exc.value.details['row']==2
    assert not plan(run(rows=[dict(BASE,company_name='')])[0],[],NOW)


def test_stale_and_scope():
    p=page(NAME+' '+TEL,published_at='2020-12-14T00:00:00Z')
    assert run(p)[1]['phone_status']=='stale'
    assert normalize('phone','87654321','CN')[1]=='invalid'
    assert normalize('phone','+86 10 87654321 转123','CN')[0].endswith('ext. 123')
    assert run(page(NAME+' '+TEL,collected_at=None))[4][0]['result']=='missing_timestamp'
    assert run(page(NAME+' 业务邮箱 Ops@example.org'))[1]['contact_score']==18
    assert '高德' not in str(plan(run(country_code='DE')[0],[],NOW))


def test_live_transport_uses_existing_limits_and_decodes(monkeypatch):
    from app.web import http
    from app.contact.contact_fetch import fetch
    calls=[]
    monkeypatch.setattr(http,'_robots_rule',lambda u,d:d)
    def response(url,**kwargs):
        calls.append(url)
        if len(calls)==1:
            return url,302,{'location':'/contact'},b''
        return url,203,{'content-type':'text/html;charset=gbk'},(NAME+' 电话 '+TEL).encode('gbk')
    monkeypatch.setattr(http,'_rate_limited_request',response)
    item=fetch('https://example.org/')
    assert item['encoding']=='gbk' and item['redirects']==['https://example.org/contact']
    assert item['status']==203 and TEL in item['html']


def test_live_cache_and_reservation(monkeypatch):
    from app.contact import contact_fetch
    calls=[]
    def fake(url):
        calls.append(url)
        return dict(html=f'<article>{NAME} {TEL}</article><article>{OTHER} {OTHER_TEL}</article>',
                    status=200,collected_at=datetime.now().astimezone().isoformat(),redirects=[],final_url=url)
    monkeypatch.setattr(contact_fetch,'fetch',fake)
    state=start('sample',roster(dict(TASK,rows=[BASE,dict(BASE,input_id='008',company_name=OTHER)])))
    data=dict(pages=[page(None,input_id=i,public_access=True) for i in ('007','008')])
    with pytest.raises(AppError):
        process(state,data,[],NOW)
    process(state,data,[],NOW,allow_fetch=True)
    assert len(calls)==1 and len(state['evidence'])==2 and len(state['cache'])==1


def test_controller_postgres_lifecycle_and_revocation(clean_db,tmp_path,monkeypatch):
    from app.cli import dispatch,parser
    from app.runs import suppression_add
    from app.contact.controller import folder
    from app.config import settings
    monkeypatch.setattr(settings,'artifact_root',tmp_path/'files')
    def command(action,*args):
        return dispatch(parser().parse_args(['contact-enrich',action,'--run','qa',*map(str,args)]))
    task=tmp_path/'source.json'
    task.write_text(json.dumps(dict(TASK, rows=[BASE,dict(BASE,input_id='008',company_name='=1+1')])))
    source=task.read_bytes()
    assert command('create','--spec-json',task)['metrics']['rows']==2
    assert command('pause')['status']=='paused'
    data=tmp_path/'evidence.json'
    at=datetime.now().astimezone().isoformat()
    data.write_text(json.dumps(dict(pages=[page(NAME+' 电话 '+TEL,collected_at=at)])))
    with pytest.raises(AppError):
        command('process','--input-json',data)
    result=command('process','--resume','--input-json',data)
    bundle=Path(result['directory'])
    assert command('process','--input-json',data)['attempts']==1
    assert command('export')['metrics']['a_phone']['numerator']==1
    assert task.read_bytes()==source and Path(result['progress']).is_file()
    with (bundle/'contacts.xlsx').open('rb') as f:
        book=load_workbook(f)
    assert book.sheetnames==['企业主表','证据明细','待补视图','来源统计','运行说明']
    assert book.active['A2'].value=='007' and book.active['B3'].data_type=='s'
    assert not any(cell.data_type=='f' for ws in book for row in ws for cell in row)
    book.close()
    # Round-trip the actual XLSX through the importer.
    x=roster(dict(mode='contact_enrich',input_file=str(bundle/'contacts.xlsx')))
    assert x['rows'][0]['input_id']=='007'
    task.write_text(json.dumps(TASK))
    with pytest.raises(AppError) as exc:
        command('create','--spec-json',task)
    assert exc.value.code=='NEW_SNAPSHOT_REQUIRED'
    suppression_add('phone','+861087654321')
    assert not (bundle/'contacts.xlsx').exists()
    assert command('export')['metrics']['a_phone']['numerator']==0
    assert TEL not in (bundle/'evidence.jsonl').read_text()
    assert (folder('qa')/'snapshot.json').is_file()


def test_fail_closed_when_projection_damaged(tmp_path,monkeypatch):
    from app.contact import delivery
    s,row,ev,todo,log=run(page(NAME+' '+TEL))
    row['phone_evidence_ids']=['dangling']
    monkeypatch.setattr(delivery,'project',lambda *a:([row],ev,todo,log))
    with pytest.raises(AppError) as exc:
        delivery.export(s,[],NOW,tmp_path)
    assert exc.value.code=='CONTACT_QA_FAILED'
    assert (tmp_path/'qa-failed.json').is_file() and not (tmp_path/'manifest.json').exists()


def test_office_and_registration_remain_separate():
    _,row,ev,_,_=run(page(NAME+' 办公地址：示例路88号甲楼706室'),
                     page(NAME+' 注册地址：示例街9号乙楼103室','registry.example.org',source_type='registry'))
    assert row['address_purpose']=='office' and row['contact_score']==15
    assert row['registered_address'].endswith('103室') and row['registered_address_evidence_ids']
    assert len(ev)==2


def test_siblings_reprints_and_no_inferred_alias():
    a=page(NAME+' '+TEL,'a.paper.example.org',independence_basis='source a')
    b=page(NAME+' '+TEL,'b.paper.example.org',independence_basis='source b')
    assert run(a,b)[1]['phone_status']=='observed'
    assert not run(page('Demo Logistics '+TEL),rows=[dict(BASE,aliases=['Demo Logistics'])])[2]


def test_published_mark_survives_refetch_and_unconfirmed_hints():
    p=page(NAME+' 电话 '+TEL,published_at='2020-12-14T00:00:00Z')
    state=run(p)[0]
    newer=dict(p,collected_at=NOW.isoformat(),published_at=None)
    process(state,dict(pages=[newer],operation_key='again',recheck=['phone']),[],NOW)
    assert project(state,[],NOW)[0][0]['phone_status']=='stale'
    assert run(page(NAME+' '+TEL,source_type='official'))[1]['phone'] is None
    assert not run(page(NAME+' 电话 010-****4321'))[1]['phone']


def test_only_explicit_authorized_review_of_exact_purpose():
    from pydantic import ValidationError
    state,row,*_=run(page(NAME+' '+TEL))
    rec=dict(record_id='r1',input_id='007',field='phone',purpose='mobile',
             normalized_value=row['phone'],verification_status='confirmed',verified_at=NOW.isoformat())
    with pytest.raises(ValidationError):
        review(state,[rec],[],NOW)
    with pytest.raises(AppError):
        review(state,[dict(rec,authorized=True)],[],NOW)


def test_zero_denominator_no_quality_claim():
    s,row,*_=run(rows=[dict(BASE,business_grade='')])
    numbers=metrics(s['spec'],[row],[])
    assert numbers['a_phone']['percent'] is None and numbers['a_phone_target_met'] is None
    assert numbers['traceable']['percent'] is None and not numbers['quality_pass']


def test_shared_domain_never_merges_branches():
    a=dict(BASE,website_url='https://example.org')
    b=dict(a,input_id='008',company_name=NAME+'东区分公司')
    s=run(rows=[a,b])[0]
    assert len({r['entity_id'] for r in s['spec']['rows']})==2
    assert len(plan(s,[],NOW))==6


def test_raw_contact_owner_must_be_bound():
    row=dict(BASE,website_url='https://directory.example.org')
    html=f'<title>{NAME}</title><p>电话 {TEL}</p>'
    assert run(page(html,source_type='official'),rows=[row])[1]['phone']
    mixed=f'<title>{NAME}</title><article>{OTHER} 电话 {TEL}</article>'
    assert not run(page(mixed,source_type='official'),rows=[row])[1]['phone']


def test_newlines_match_xlsx_and_jsonl(tmp_path):
    from app.contact.delivery import export
    state=run(page(NAME+'\r\nContact text\r电话 '+TEL))[0]
    export(state,[],NOW,tmp_path)
    evidence=json.loads((tmp_path/'evidence.jsonl').read_text(encoding='utf8'))
    book=load_workbook(tmp_path/'contacts.xlsx',read_only=True)
    header,values=list(book['证据明细'].values)
    assert dict(zip(header,values))['excerpt']==evidence['excerpt']
    book.close()
    rows,ev,todo,attempts=project(state,[dict(type='phone',value=TEL)],NOW)
    assert not ev and attempts[0]['evidence_ids']==[] and rows[0]['phone_status']=='suppressed'


def test_missing_name_and_json_array_import(tmp_path):
    source=tmp_path/'input.json'
    source.write_text('[{"input_id":"0004"}]',encoding='utf8')
    spec=roster(dict(mode='contact_enrich',input_file=source.name),tmp_path)
    state=start('demo',spec)
    row=project(state,[],NOW)[0][0]
    assert row['input_id']=='0004' and row['phone_next_action']=='review_identity'
    assert not plan(state,[],NOW)
