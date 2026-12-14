"""Bind observations to one card, one business purpose and one field."""
from datetime import datetime
import re
from urllib.parse import unquote
from bs4 import BeautifulSoup
from app.delivery.selection import normalize_name, suppression_sets
from app.rules.contacts import normalize_domain, validate_email, validate_phone
from app.rules.evidence import observation_valid
from app.web.security import normalize_url
from app.web.errors import WebError
from .roster import digest, require


PHONE = re.compile(r'(?<![\d*×])(?:\+?\d|\(\d)(?:[\d().（） \t-]{4,24}\d)'
                   r'(?:\s*(?:转|分机|ext\.?|x)\s*\d{1,7})?(?![\d*×])', re.I)
MAIL = re.compile(r'(?<![\w.*+-])[a-z0-9_+%.-]+@[a-z0-9.-]+\.[a-z]{2,}(?![a-z0-9-])', re.I | re.ASCII)
ADDRESS = re.compile(r'(注册地址|注册地|办公地址|联系地址|公司地址|地址|registered address|office address|address)'
                     r'\s*[:：]?\s*(.{5,300}?)(?=\s*(?:电话|手机|联系方式|传真|邮箱|网址|tel\b|fax\b|email\b|[|；;\n]|$))', re.I)
NON_BUSINESS = re.compile(r'传真|传真号|平台客服|网站建设|技术支持|建站|平台热线|fax|webmaster|powered by|'
                          r'(?:order|license|registration)\s*(?:number|no)|统一社会信用代码|备案号|邮编', re.I)
MULTIPLE = re.compile(r'(?:有限公司|分公司|营业部|办事处|有限责任公司|公司总部|集团总部|\b(?:ltd|inc|llc)\b)', re.I)


def instant(value):
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        dt = None
    require(dt and dt.tzinfo is not None, 'TIMEZONE_REQUIRED')
    return dt


def normalize(field, raw, country):
    if field == 'phone':
        text = re.sub(r'(转|分机)', ' ext. ', raw).replace('（', '(').replace('）', ')')
        if country == 'CN':
            text = re.sub(r'^(?:\+?86[- ]*)?\(0\)(?=\d)', '0', text)
            text = re.sub(r'^\+86[- ]*0(?=[1-9])', '+86', text)
            if len(re.sub(r'\D', '', text.split('ext')[0])) <= 8:
                return raw, 'invalid'
        phone = validate_phone(text, country or None)
        ext = phone['phone_extension']
        value = (phone['phone'] or raw) + ((' ext. ' + ext) if ext else '')
        return value, 'valid' if phone['phone_status'] == 'valid' else 'invalid'
    if field == 'email':
        plain = raw.strip(' <>()[]《》')
        result = validate_email(plain)
        return plain.split('@')[0] + '@' + result['email'].split('@')[-1], result['syntax_status']
    value = ' '.join(raw.split()).strip(' ;；')
    valid = len(value) >= 5 and not re.search(r'[*×]|待定|未知|仅定位|^[-\d., ]+$', value)
    return value, 'valid' if valid else 'invalid'


class Suppress:
    def __init__(self, rules):
        self.sets = suppression_sets(rules)
        self.numbers = set(self.sets['phone'])
        for phone in list(self.numbers):
            if phone.startswith('86'):
                self.numbers.add(('0' if len(phone[2:]) != 11 or not phone[2:].startswith('1') else '') + phone[2:])
            if phone.startswith(('0', '1')):
                self.numbers.add('86' + phone.lstrip('0'))

    def domain(self, url):
        domain = normalize_domain(url)
        return any(domain == banned or domain.endswith('.' + banned) for banned in self.sets['domain'])

    def row(self, row):
        return (self.domain(row['website_url']) or any(
            normalize_name(row[k]) in self.sets['company'] for k in ('input_id', 'company_name', 'entity_id')))

    def contains(self, text):
        if not any(self.sets.values()):
            return False
        value = unquote(str(text)).casefold()
        # Arbitrary prose can contain "ext" before a forbidden number.
        digits = re.sub(r'\D', '', value)
        return (any(number in digits for number in self.numbers)
                or any(s in value for s in self.sets['email'] | self.sets['domain'])
                or any(s in normalize_name(value) for s in self.sets['company']))

    def clean(self, text):
        if not self.contains(text):
            return text
        for pattern in (PHONE, MAIL):
            text = pattern.sub(lambda m: '[屏蔽]' if self.contains(m[0]) else m[0], text)
        return '' if self.contains(text) else text


def aliases(row):
    for alias in row['aliases']:
        if not isinstance(alias, dict):
            continue
        try:
            normalize_url(alias['source_url'])
        except WebError:
            continue
        if all(name.casefold() in alias['excerpt'].casefold()
               for name in (alias['name'], row['company_name'].strip())):
            yield alias


def cards(html):
    soup = BeautifulSoup(html.replace('\r\n','\n').replace('\r','\n'), 'html.parser')
    for tag in soup.select('script,style,template,noscript,footer,nav,head,[hidden],[aria-hidden=true],'
                           '[style*="display:none"],[style*="display: none"],.footer,.platform-service'):
        tag.decompose()
    for a in soup.select('a[href]'):
        href = unquote(a['href']).split('?')[0]
        if href.lower().startswith(('tel:', 'mailto:')):
            linked = href.split(':', 1)[1]
            if linked not in a.get_text(' ',strip=True):
                a.insert_after(' ' + linked + ' ')
    for br in soup.select('br'):
        br.replace_with('\n')
    selector = 'tr,article,li,.card,.company,.branch,.office,.item,[itemtype*="Organization"]'
    nodes = [node for node in soup.select(selector) if not node.select_one(selector)]
    if not nodes:
        containers = soup.find_all(['section', 'div', 'p'], recursive=True)
        # Sibling paragraphs can be a heading and its data. Different business
        # headings must never inherit each other's values.
        named = [tag for tag in containers if MULTIPLE.search(tag.get_text(' ', strip=True))
                 and not any(MULTIPLE.search(c.get_text(' ', strip=True))
                             for c in tag.find_all(['section', 'div', 'p']))]
        nodes = named if len(named) >= 2 else [soup]
    for index, node in enumerate(nodes, 1):
        text = re.sub(r'[ \t]+', ' ', node.get_text(' ')).strip()
        if text:
            yield index, text


def binding(row, page, text, *, sole=False):
    name = row['company_name'].strip()
    official = (page['source_type'] == 'official' and row['website_basis']
                and normalize_domain(page['final_url']) == normalize_domain(row['website_url']))
    for candidate in [dict(name=name), *aliases(row)]:
        title = candidate['name']
        match = re.search(r'(?<![A-Za-z0-9])' + re.escape(title) + r'(?![A-Za-z0-9]|.{0,8}(?:分公司|办事处|营业部))',
                          text, re.I)
        if not match:
            continue
        before, after = text[:match.start()], text[match.end():]
        remainder = re.sub(re.escape(title), '', before+' '+after, flags=re.I)
        if MULTIPLE.search(remainder) or re.search(
                r'客户|合作伙伴|案例|customer|partner|client|供应商|服务于', before[-32:], re.I):
            return None
        if re.search(r'[\u4e00-\u9fff]$', before) and not re.search(r'名称|单位|会员|企业|公司名', before):
            return None
        return dict(title=title, method='verified_alias' if 'source_url' in candidate else 'same_card',
                    alias_proof=candidate if 'source_url' in candidate else None,
                    official_basis=row['website_basis'] if official else '')
    # An already verified site may present a literal channel without a heading.
    # Require an exact field observation and a confirmed domain, never free prose.
    if (sole and official and page['expected_values'] and not MULTIPLE.search(text)
            and re.fullmatch(r'(?:(?:电话|邮箱|手机|tel|phone|email)\s*[:：]?\s*)?'
                             r'[\d+(). \t-]+|[a-zA-Z0-9._+%-]+@[a-zA-Z0-9.-]+', text, re.I)):
        return dict(title=name, method='confirmed_site_literal', official_basis=row['website_basis'])
    return None


def official_blocks(row, page):
    """Separate page-wide ownership from the literal contact excerpt.

    Only accept a single unambiguous owner and a labelled, visible business
    field. Never borrow the title of a directory or a group for a branch.
    """
    if (page['source_type'] != 'official' or not row['website_url']
            or normalize_domain(page['final_url']) != normalize_domain(row['website_url'])):
        return
    name = row['company_name'].strip()
    soup = BeautifulSoup(page['html'].replace('\r\n','\n').replace('\r','\n'), 'html.parser')
    for tag in soup.select('script,style,nav,template,noscript,[hidden],[aria-hidden=true],'
                           '[style*="display:none"],[style*="display: none"]'):
        tag.decompose()
    body = soup.get_text(' ', strip=True)
    owners = [node.get_text(' ', strip=True) for node in soup.select('title,h1,footer,.copyright')]
    owners += [s for s in soup.stripped_strings if name in s and re.search('版权所有|copyright|©',s,re.I)]
    owner = next((s for s in owners if name in s and len(s)<500 and not re.search(
        r'客户|合作伙伴|案例|customer|partner|client|分公司|办事处', s.replace(name,''), re.I)), None)
    if not owner or MULTIPLE.search(owner.replace(name,'')):
        return
    for tag in soup.select('head'):
        tag.decompose()
    proof = dict(title=name,method='official_page_owner',official_basis=owner)
    other = MULTIPLE.search(body.replace(name,''))
    for node in soup.select('p,li,tr,address,div,section,footer,span,td,a'):
        line = node.get_text(' ', strip=True)
        if not 6 <= len(line) <= 500 or MULTIPLE.search(line.replace(name,'')):
            continue
        if re.search(r'建站|技术支持|平台客服|网站建设|powered by|webmaster|客户案例',line,re.I):
            continue
        if other and name not in line:
            continue
        if re.search(r'电话|总机|手机|热线|邮箱|办公地址|公司地址|tel\b|phone|e-?mail|address',line,re.I):
            yield line, proof


def observed(text, country):
    for match in PHONE.finditer(text):
        prefix = re.split(r'[|;\n；,\d]', text[:match.start()])[-1][-28:]
        if NON_BUSINESS.search(prefix) or re.search(r'[*×]\s*$', text[:match.start()]):
            continue
        if re.match(r'\s*(?:\(|（)?(?:fax\b|传真)',text[match.end():],re.I) and \
                not re.search(r'电话|热线|手机|tel\b|phone',prefix,re.I):
            continue
        purpose = 'business'
        for label, kind in [('总机|switchboard', 'switchboard'), ('销售|sales', 'sales'),
                            ('客服|service', 'service'), ('手机|mobile', 'mobile')]:
            if re.search(label, prefix, re.I):
                purpose = kind
                break
        if re.search(r'(?:转|分机|ext\.?|x)\s*\d+$', match[0], re.I):
            purpose += '_extension'
        yield 'phone', purpose, match[0]
    for match in MAIL.finditer(text):
        if not NON_BUSINESS.search(re.split(r'[|;\n；,\d]', text[:match.start()])[-1][-22:]):
            yield 'email', 'business', match[0]
    for match in ADDRESS.finditer(text):
        registered = match[1].lower().startswith(('注册', 'registered'))
        yield 'address', 'registered' if registered else 'office', match[2].strip()


def extract(run_id, row, page, fields, blocked, now):
    """Return candidates plus per-field failure flags. Raw pages are not logs."""
    result, hidden, bound = {}, set(), False
    parts = list(cards(page['html']))
    blocks = [(index,text,binding(row,page,text,sole=len(parts)==1)) for index,text in parts]
    if '<' in page['html'] and page['source_type']=='official':
        labelled = sorted(official_blocks(row,page),key=lambda item: len(item[0]))
        blocks = [(f'owner-{i}',text,proof) for i,(text,proof) in enumerate(labelled,1)] + blocks
    accepted = set()
    for index, text, proof in blocks:
        if not proof:
            continue
        bound = True
        observations = list(observed(text, row['country_code']))
        # Structured address observations still need the *literal* original
        # address in the bound excerpt. Never append a label or infer a city.
        for address in page['expected_values'].get('address', []):
            if address and address in text and not any(k=='address' for k,_,_ in observations):
                purpose = 'registered' if re.search('注册地|注册地址|registered address',text,re.I) else 'office'
                observations.append(('address',purpose,address))
        for field, purpose, raw in observations:
            if field not in fields:
                continue
            if page['source_type'] == 'registry' and field == 'address':
                purpose = 'registered'
            value, status = normalize(field, raw, row['country_code'])
            if (field,purpose,value) in accepted:
                continue
            expected = page['expected_values'].get(field)
            if expected and value not in {normalize(field, v, row['country_code'])[0] for v in expected}:
                continue
            excerpt = blocked.clean(text)
            if (blocked.contains(raw) or blocked.contains(value) or not excerpt or raw not in excerpt
                    or blocked.contains([proof, page['source_family'], page['locator'], page['independence_basis']])):
                hidden.add(field)
                continue
            if len(excerpt) > 16000:
                continue
            source = page['source_type']
            official = bool(proof['official_basis'])
            tier = 'S1' if official or (source == 'registry' and purpose == 'registered') else 'S2'
            if (source == 'official' and not official) or (source == 'registry' and purpose != 'registered'):
                tier = 'S3'
            if source == 'map' and field == 'address' and '办公' not in text:
                tier = 'S3'
            mismatch = (field == 'email' and row['website_basis'] and
                        normalize_domain(value.rsplit('@', 1)[-1]) != normalize_domain(row['website_url']))
            loc = f"{page['locator']}#card-{index}"
            url = page['final_url']
            if not observation_valid(dict(source_url=url, retrieved_at=page['collected_at'],
                                          source_type=source, source_excerpt=excerpt), now=now):
                continue
            accepted.add((field,purpose,value))
            cid = digest([run_id, row['entity_id'], field, purpose, value, url, loc, digest(text)])
            item = dict(evidence_id='EV'+cid[:28], entity_id=row['entity_id'], field=field,
                        purpose=purpose, raw_value=raw, normalized_value=value,
                        source_type=source, source_family=page['source_family'] or normalize_domain(url),
                        independence_basis=page['independence_basis'], source_url=url, locator=loc,
                        content_hash=digest(text), excerpt=excerpt, identity_basis=proof,
                        collected_at=page['collected_at'], published_at=page['published_at'],
                        tier=tier, confidence={'S1': 'high', 'S2': 'medium', 'S3': 'low'}[tier],
                        identity_status='bound', format_status=status, domain_mismatch=bool(mismatch),
                        verification_status='untested')
            result[item['evidence_id']] = item
    return list(result.values()), hidden, bound
