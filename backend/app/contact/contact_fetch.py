"""Contact-only decoding, bounded transport and isolation of unrelated pages."""
import codecs
from datetime import datetime, timezone
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from app.persistence.host_limits import limit
from app.web.errors import WebError
from app.web.http import safe_http, request_deadline
from app.web.observation import observation_context
from app.web.security import normalize_url
from app.rules.contacts import normalize_domain


def decode(raw, content_type=''):
    if raw.startswith(codecs.BOM_UTF8):
        raw = raw[3:]
    candidates = []
    for text in (content_type, raw[:4096].decode('ascii', 'ignore')):
        match = re.search(r'charset\s*=\s*["\x27]?([\w-]+)', text, re.I)
        if match and match[1].lower() in {'gb2312', 'gbk', 'gb18030', 'utf-8', 'utf8'}:
            candidates.append(match[1].lower())
    options = []
    for encoding in dict.fromkeys(['utf-8', *candidates, 'gb18030']):
        try:
            value = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]', value):
            continue
        bad = len(re.findall(r'锟斤拷|Ã.|Â.|祎祎|鈥|銆|ï¿½|[\ue000-\uf8ff]', value))
        options.append((bad, encoding, value))
    if not options or min(x[0] for x in options):
        raise WebError('DECODE_FAILED', '联系页无法可靠解码')
    _, encoding, value = next(x for x in options if not x[0])
    return value, encoding


def fetch(url):
    trace = {'redirects': [], 'final_url': url, 'status': None}
    try:
        with request_deadline(30), observation_context(purpose='contact', host_limiter=limit):
            result = safe_http(url, contact_trace=trace)
        trace.update(html=result['html'], collected_at=result['fetched_at'])
    except WebError as exc:
        if exc.upstream_status:
            trace['status'] = exc.upstream_status
        if exc.retry_after_s:
            trace['retry_after_s'] = exc.retry_after_s
        trace['reason'] = {
            'ACCESS_BLOCKED': 'challenge', 'LOGIN_REQUIRED': 'challenge',
            'REDIRECT_LIMIT': 'abnormal_redirect'
        }.get(exc.code, exc.code.lower())
    trace.setdefault('collected_at', datetime.now(timezone.utc).isoformat())
    return trace


def screen(page, row):
    code = page.get('status')
    if code == 429:
        return 'rate_limited'
    if code and not 200 <= code < 300:
        return f'http_{code}'
    if page.get('reason'):
        return page['reason']
    html = page['html']
    soup = BeautifulSoup(html, 'html.parser')
    text = soup.get_text(' ', strip=True)
    if soup.select_one('input[type=password], iframe[src*=recaptcha], .g-recaptcha') or re.search(
            r'验证码校验|请完成.{0,6}验证|登录后查看|安全验证|访问受限|verify you are human|'
            r'complete the captcha|(?:sign|log) in to continue|access denied|checking your browser', text, re.I):
        return 'challenge'
    title = soup.title.get_text(strip=True) if soup.title else ''
    redirected = normalize_domain(page['source_url']) != normalize_domain(page['final_url'])
    absent = row['company_name'].strip().casefold() not in text.casefold()
    unrelated = r'娱乐城|博彩|在线赌场|casino|betting|域名出售|domain for sale|彩票|成人直播'
    suspicious = sum((redirected, bool(re.search(unrelated, title, re.I)),
                      bool(re.search(unrelated, text, re.I)) and absent,
                      bool(re.search(r'©|copyright|版权所有', text, re.I)) and absent))
    if suspicious >= 2 and (redirected or absent or re.search(unrelated, title, re.I)):
        return 'suspected_hijack'
    if redirected and absent or urlsplit(page['source_url']).scheme == 'https' and \
            urlsplit(page['final_url']).scheme == 'http':
        return 'abnormal_redirect'
    return None


def links(html, url):
    """Short contact/branch pages are allowed. Never follow an arbitrary link."""
    soup = BeautifulSoup(html, 'html.parser')
    result = []
    for a in soup.select('a[href]'):
        if not re.search(r'联系我们|联系方式|分支机构|contact|offices|english|/en/',
                         a.get_text(' ', strip=True) + ' ' + a['href'], re.I):
            continue
        try:
            link = normalize_url(urljoin(url, a['href']))
        except (WebError, ValueError):
            continue
        if normalize_domain(link) == normalize_domain(url) and link != url and link not in result:
            result.append(link)
    return result[:5]
