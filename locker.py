"""locker.py — 맵달SEOUL 1층 물품보관함(LOCKER) 메뉴.

  · /locker 페이지(static/locker.html)의 요금표·실시간 빈 칸 현황
  · 상단 메뉴·푸터에 LOCKER 추가 (서빙 파이프라인 공통 변환, 멱등)
  · 새누라커(SAENU Locker) 관리자 '이용 현황' 화면을 서버가 읽기만 해서 칸 상태를 숫자로 요약

안전 원칙
  · 새누 관리자에는 조회 요청(로그인·이용 현황)만 보낸다. 문열기 등 원격 명령 주소(_Socket)와
    상세·제어 스크립트(_jQuery)는 _saenu_post 가 거부한다.
  · 응답 안의 비밀번호·이름·연락처는 파싱 단계에서 버리고 칸 번호·크기·상태만 남긴다.
  · 고객 화면·공개 API 에는 칸 번호 없이 숫자만 내보낸다.
"""
import datetime
import hmac
import html as _html
import http.cookiejar
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

locker_router = APIRouter()

KST = datetime.timezone(datetime.timedelta(hours=9))
PRICING_KEY = 'locker_pricing'

# 현재 키오스크 요금 (2026-12-30 새누 관리자 결제 내역으로 확인) — 칸 크기별 기본 10시간, 이후 1시간마다 1,000원, 상한 없음.
# 사용자 결정(12/30): 새누가 키오스크 요금을 M1로 바꿀 때까지 이 요금을 노출한다.
CURRENT_PRICING = {
    'kind': 'kiosk',
    'sizes': {'short': {'base_h': 10, 'base': 2000}, 'long': {'base_h': 10, 'base': 3000}},
    'repeat_h': 1,
    'repeat': 1000,
}

# M1 요금표 (2026-12-30 사용자 확정, 키오스크 변경 후 적용) — 전 칸 동일, 2시간 계단, 24시간 10,000원, 24시간마다 반복.
M1_PRICING = {
    'kind': 'steps',
    'steps': [[2, 1000], [4, 2000], [6, 2500], [8, 3500], [10, 4000], [12, 4500],
              [14, 5500], [16, 6500], [18, 7500], [20, 8500], [22, 9500], [24, 10000]],
    'grace_min': 10,     # 계단 경계 유예(분)
    'cycle_h': 24,       # 이 시간마다 요금표를 처음부터 다시 적용
    'max_h': 72,         # 최대 보관 시간
}
PRESETS = {'kiosk_now': CURRENT_PRICING, 'm1': M1_PRICING}
DEFAULT_PRICING = CURRENT_PRICING

STALE_OVERDUE_H = 24     # 만료 후 이 시간이 지난 '시간초과' 칸 = 사용 불가로 따로 센다
CACHE_TTL_S = 120        # 현황 갱신 주기
_HTTP_TIMEOUT_S = 12


# ═══════════════════════════ 요금 ═══════════════════════════════════════
def _valid_kiosk(p):
    """키오스크형 — 칸 크기별 기본 시간·요금 + 반복 단위·요금."""
    try:
        sizes = {k: {'base_h': int(p['sizes'][k]['base_h']), 'base': int(p['sizes'][k]['base'])}
                 for k in ('short', 'long')}
        rh, rw = int(p['repeat_h']), int(p['repeat'])
    except (KeyError, TypeError, ValueError):
        return None
    if rh <= 0 or rw < 0 or any(v['base_h'] <= 0 or v['base'] < 0 for v in sizes.values()):
        return None
    return {'kind': 'kiosk', 'sizes': sizes, 'repeat_h': rh, 'repeat': rw}


def _valid_pricing(p):
    """저장값 검증. kiosk: 칸 크기별 기본+반복 / steps: 계단은 시간·금액 모두 증가, 마지막 계단 = cycle_h."""
    if not isinstance(p, dict):
        return None
    if p.get('kind') == 'kiosk':
        return _valid_kiosk(p)
    try:
        steps = [[int(h), int(w)] for h, w in p['steps']]
        grace, cycle, mx = int(p['grace_min']), int(p['cycle_h']), int(p['max_h'])
    except (KeyError, TypeError, ValueError):
        return None
    if not steps or not (0 <= grace < 60) or cycle <= 0 or mx < cycle:
        return None
    if steps[-1][0] != cycle:
        return None
    for (h0, w0), (h1, w1) in zip(steps, steps[1:]):
        if h1 <= h0 or w1 < w0:
            return None
    if steps[0][0] <= 0 or steps[0][1] < 0:
        return None
    return {'kind': 'steps', 'steps': steps, 'grace_min': grace, 'cycle_h': cycle, 'max_h': mx}


def pricing():
    """관리자 저장값(site_settings) 우선, 없거나 잘못되면 현재 키오스크 요금."""
    try:
        import admin_v2 as av
        r = av.one('SELECT value FROM site_settings WHERE key=?', (PRICING_KEY,))
        if r:
            v = _valid_pricing(json.loads(r.get('value') or '{}'))
            if v:
                return v
    except Exception:
        pass
    return json.loads(json.dumps(DEFAULT_PRICING))


def fee_for(minutes, p=None, size='short'):
    """보관 minutes 분의 요금(원).
    kiosk: 기본 시간까지 기본 요금, 이후 반복 단위마다(올림) 반복 요금.
    steps: 계단 경계 + grace_min 분까지는 앞 계단 요금."""
    p = p or DEFAULT_PRICING
    minutes = max(0, int(minutes))
    if p.get('kind') == 'kiosk':
        b = p['sizes'][size]
        over = minutes - b['base_h'] * 60
        unit = p['repeat_h'] * 60
        return b['base'] + (max(0, -(-over // unit)) * p['repeat'] if over > 0 else 0)
    cycle_m = p['cycle_h'] * 60
    full = p['steps'][-1][1]
    cycles, rest = divmod(minutes, cycle_m)
    if cycles and rest <= p['grace_min']:
        return cycles * full                         # 24h·48h 경계 유예
    fee = cycles * full
    for h, won in p['steps']:
        if rest <= h * 60 + p['grace_min']:
            return fee + won
    return fee + full


# ═══════════════════════════ 메뉴 · 페이지 변환 ══════════════════════════
_NAV_RE = re.compile(r'(<div><a class="top[^"]*" href="/mapdal-seoul"[^>]*>MAPDAL SEOUL</a></div>)')
_FOOT_RE = re.compile(r'(<li><a href="/mapdal-seoul">MAPDAL SEOUL</a></li>)(</ul>)')
_PRICE_MARK = '<!--MP_LOCKER_PRICE_BLOCK-->'


def _w(n):
    return '₩{:,}'.format(int(n))


def _hl(head, value, note):
    return '<div><b><span>%s</span> <em>%s</em></b><span>%s</span></div>' % (head, value, note)


def _block(sub, thead, rows, highlights):
    return ('<p class="sub">%s</p><div class="lk-price"><table class="lk-tb"><thead><tr>%s</tr></thead>'
            '<tbody>%s</tbody></table><div class="lk-hl">%s</div></div>' % (sub, thead, rows, highlights))


def _kiosk_block(p):
    s, l = p['sizes']['short'], p['sizes']['long']
    rep = '+%s / %dh' % (_w(p['repeat']), p['repeat_h'])
    thead = '<th>보관 시간</th><th style="text-align:right">작은 칸</th><th style="text-align:right">큰 칸</th>'
    rows = '<tr><td>~ %dh</td><td class="w">%s</td><td class="w">%s</td></tr>' % (s['base_h'], _w(s['base']), _w(l['base']))
    if s['base_h'] != l['base_h']:
        rows = ('<tr><td>~ %dh</td><td class="w">%s</td><td class="w">—</td></tr>'
                '<tr><td>~ %dh</td><td class="w">—</td><td class="w">%s</td></tr>'
                % (s['base_h'], _w(s['base']), l['base_h'], _w(l['base'])))
    rows += '<tr><td>+%dh</td><td class="w">+%s</td><td class="w">+%s</td></tr>' % (
        p['repeat_h'], _w(p['repeat']), _w(p['repeat']))
    hl = (_hl('작은 칸', '%dh · %s' % (s['base_h'], _w(s['base'])), '기본 시간 안에 찾으면 추가 요금이 없습니다')
          + _hl('큰 칸', '%dh · %s' % (l['base_h'], _w(l['base'])), '캐리어가 들어가는 칸')
          + _hl('추가 요금', rep, '기본 시간이 지나면 시간마다 붙습니다')
          + '<div><b>결제</b><span>보관함 키오스크에서 결제합니다</span></div>')
    return _block('칸 크기에 따라 기본 요금이 다릅니다.', thead, rows, hl)


def _steps_block(p):
    """언어와 무관한 표기(~2h · 2h–4h · ₩1,000) — 번역 사전 없이 4개 언어에서 그대로 읽힌다."""
    rows, prev = [], 0
    for h, won in p['steps']:
        span = ('%dh – %dh' % (prev, h)) if prev else ('~ %dh' % h)
        rows.append('<tr><td>%s</td><td class="w">%s</td></tr>' % (span, _w(won)))
        prev = h
    h0, w0 = p['steps'][0]
    hl = (_hl('처음', '%dh · %s' % (h0, _w(w0)), '짧게 맡겨도 부담 없이')
          + _hl('하루 최대', _w(p['steps'][-1][1]), '하루가 지나면 요금표가 처음부터 다시 적용됩니다')
          + _hl('경계 유예', '%d<span>분</span>' % p['grace_min'], '시간 구간이 바뀌어도 유예 시간 안에 찾으면 앞 구간 요금입니다')
          + _hl('최대 보관', '%d<span>시간</span>' % p['max_h'], '보관함 키오스크에서 결제합니다'))
    thead = '<th>보관 시간</th><th style="text-align:right">요금</th>'
    return _block('작은 칸·큰 칸 모두 같은 요금입니다.', thead, ''.join(rows), hl)


def price_block_html(p=None):
    p = p or pricing()
    return _kiosk_block(p) if p.get('kind') == 'kiosk' else _steps_block(p)


def apply(html, path=''):
    """서빙 파이프라인 공통 변환 — 상단 메뉴·푸터 LOCKER 추가(멱등), /locker 요금표 채우기."""
    if not isinstance(html, str) or '</html>' not in html:
        return html
    on = (path or '').rstrip('/') in ('/locker', '/locker.html')
    if not (on or is_public()):                    # 공개 전: 다른 페이지에는 메뉴·푸터 링크를 달지 않는다
        return html
    if 'href="/locker">LOCKER</a></div>' not in html:
        cls = 'top active-page' if on else 'top'
        html = _NAV_RE.sub(lambda m: m.group(1) + '<div><a class="%s" href="/locker">LOCKER</a></div>' % cls,
                           html, count=1)
    if '<li><a href="/locker">' not in html:
        html = _FOOT_RE.sub(lambda m: m.group(1) + '<li><a href="/locker">LOCKER · 물품보관함</a></li>' + m.group(2),
                            html, count=1)
    if _PRICE_MARK in html:
        html = html.replace(_PRICE_MARK, price_block_html(), 1)
    return html


# ═══════════════════════════ 공개 전 미리보기 ════════════════════════════
#   기본은 비공개. LOCKER_PUBLIC=1 이면 일반 공개(메뉴·사이트맵·검색 노출).
#   비공개 동안에는 ① 미리보기 링크 /locker?pv=<LOCKER_PREVIEW_TOKEN> (쿠키로 유지) ② 관리자 로그인만 열람.
PV_COOKIE = 'mp_lk_pv'
PV_COOKIE_AGE = 30 * 86400
_PV_MARK = 'mpLockerPreview'


def is_public():
    return _env('LOCKER_PUBLIC') == '1'


def _pv_token():
    t = _env('LOCKER_PREVIEW_TOKEN')
    return t if len(t) >= 16 else ''


def preview_access(request):
    """(열람 허용, 새로 발급할 쿠키 값 또는 None)."""
    if is_public():
        return True, None
    tok = _pv_token()
    q = (request.query_params.get('pv') or '').strip()
    if tok and q and hmac.compare_digest(q, tok):
        return True, tok
    c = request.cookies.get(PV_COOKIE) or ''
    if tok and c and hmac.compare_digest(c, tok):
        return True, None
    try:
        import admin_v2 as av
        av.get_actor(request)                      # 관리자 세션(조회전용 포함)
        return True, None
    except Exception:
        return False, None


def preview_finish(html, resp_headers):
    """비공개 열람 화면 — 상단 안내 띠 + 검색 제외 헤더(멱등)."""
    resp_headers['X-Robots-Tag'] = 'noindex, nofollow'
    if ('id="%s"' % _PV_MARK) in html:
        return html
    bar = ('<div id="%s" style="position:relative;z-index:200;background:#141414;color:#fff;'
           'font:700 12.5px/1.55 -apple-system,BlinkMacSystemFont,\'Apple SD Gothic Neo\',\'Noto Sans KR\',sans-serif;'
           'padding:9px 16px;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:6px 12px;'
           'text-align:center;border-bottom:3px solid #E8442E">'
           '<span style="font-family:\'IBM Plex Mono\',monospace;font-size:10.5px;letter-spacing:.14em;'
           'background:#E8442E;padding:3px 8px">PREVIEW</span>'
           '<span>🔒 공개 전 미리보기 · 일반 방문자에게는 메뉴와 이 페이지가 보이지 않습니다</span></div>') % _PV_MARK
    m = re.search(r'<body[^>]*>', html, re.I)
    return (html[:m.end()] + '\n' + bar + html[m.end():]) if m else (bar + html)


# ═══════════════════════════ 새누 관리자 읽기 ════════════════════════════
def _env(k, d=''):
    return (os.getenv(k) or d).strip()


def _base():
    return _env('SAENU_BASE', 'https://adm.s-locker.com/vN2/')


_Q_LOGIN_PAGE = 'm=login'
_Q_LOGIN = 'm=login&s=LoginPrss'
_Q_MONITOR = 'm=totalControl&s=unitcode_monitor'
_ALLOWED_QUERIES = (_Q_LOGIN_PAGE, _Q_LOGIN, _Q_MONITOR)

# 성수동K컬쳐 키오스크 (unitcode, 표시 이름) — 2026-12-30 관리자 kiosk_all 목록. SAENU_KIOSKS 로 덮어쓸 수 있음.
DEFAULT_KIOSKS = (('5806', '100'), ('5807', '200'), ('5880', '300'), ('5881', '400'),
                  ('5808', '500'), ('5809', '600'), ('5882', '700'), ('5883', '800'))


def _url(q):
    return _base() + '?' + q


def _allowed(url):
    """조회 주소만 허용 — 원격 명령(_Socket)·상세/제어 스크립트(_jQuery)는 어떤 경우에도 거부."""
    u = urllib.parse.urlsplit(url)
    if '_socket' in u.path.lower() or '_jquery' in u.path.lower():
        return False
    base = urllib.parse.urlsplit(_base())
    if (u.scheme, u.netloc) != (base.scheme, base.netloc):
        return False
    return u.path == base.path and u.query in _ALLOWED_QUERIES


class _Saenu:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.logged_in = False

    def _open(self, url, data=None):
        if not _allowed(url):
            raise PermissionError('blocked saenu url')
        headers = {'User-Agent': 'mapdal-locker-status/1.0'}
        if data is not None:
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        req = urllib.request.Request(url, data=data, headers=headers)
        with self.op.open(req, timeout=_HTTP_TIMEOUT_S) as r:
            raw = r.read()
        return raw.decode('euc-kr', 'replace')

    def post(self, url, fields):
        return self._open(url, urllib.parse.urlencode(fields, encoding='euc-kr').encode('ascii'))

    def login(self):
        uid, pw = _env('SAENU_ADMIN_ID'), _env('SAENU_ADMIN_PW')
        if not (uid and pw):
            raise RuntimeError('saenu credentials not configured')
        self.jar.clear()
        self._open(_url(_Q_LOGIN_PAGE))              # 세션 쿠키(PHPSESSID)는 로그인 화면에서 먼저 받는다
        body = self.post(_url(_Q_LOGIN), {'mb_id': uid, 'mb_password': pw})
        if 'alert(' in body:                          # 실패: 경고창 + 이동 / 성공: 이동만
            raise RuntimeError('saenu login failed')
        self.logged_in = True

    def monitor(self, unitcode):
        url = _url(_Q_MONITOR)
        fields = {'unitcode': unitcode}
        if not self.logged_in:
            self.login()
        body = self.post(url, fields)
        if is_logged_out(body):                       # 세션 만료 → 한 번만 다시 로그인
            self.login()
            body = self.post(url, fields)
            if is_logged_out(body):
                raise RuntimeError('saenu session lost')
        return body


def is_logged_out(body):
    """세션이 없으면 새누는 200 + 로그인 이동 스크립트(m=login)만 돌려준다. 칸 스크립트가 없으면 실패로 본다."""
    if not body or '#locker-' not in body:
        return True
    return 'm=login' in body and '#comment-' not in body


# ── 이용 현황 HTML 해석 ─────────────────────────────────────────────────
#   칸 위치/크기: $("#locker-301").css({...height:"107.1px"...})  · 상태 글자: $("#comment-301").html("사용중<br>시간초과")
_CSS_RE = re.compile(r'\$\(\s*["\']#locker-(\d+)["\']\s*\)\.css\(\s*\{([^}]*)\}', re.S)
_HEIGHT_RE = re.compile(r'height["\']?\s*:\s*["\']?([\d.]+)')
_COMMENT_RE = re.compile(r'\$\(\s*["\']#comment-(\d+)["\']\s*\)\.html\(\s*(["\'])(.*?)\2\s*\)', re.S)
_TAG_RE = re.compile(r'<[^>]+>')


def _state_of(text):
    t = re.sub(r'\s+', '', _TAG_RE.sub(' ', _html.unescape(text or '')))
    if '고장' in t:
        return 'broken'
    if '시간초과' in t:
        return 'overdue'
    if '사용중' in t or '사용' in t:
        return 'used'
    return 'free'


_IMG_RE = re.compile(r'\$\(\s*["\']#locker-img-(\d+)["\']\s*\)\.attr\(\s*["\']src["\']\s*,\s*["\']([^"\']*)["\']')


def parse_monitor(body):
    """이용 현황 응답 → [{'no': 301, 'size': 'short'|'long', 'state': ...}] — 칸 번호·크기·상태만 남긴다.
    0번은 제어부(키오스크 본체)라 제외. 글자가 없어도 빨간 칸이면 사용중으로 본다."""
    heights = {}
    for no, css in _CSS_RE.findall(body or ''):
        m = _HEIGHT_RE.search(css)
        if m:
            heights[int(no)] = float(m.group(1))
    states = {int(no): _state_of(txt) for no, _q, txt in _COMMENT_RE.findall(body or '')}
    for no, src in _IMG_RE.findall(body or ''):
        if int(no) not in states and 'red' in src.lower():
            states[int(no)] = 'used'
    nos = sorted(n for n in heights if n > 0)
    if not nos:
        return []
    hs = sorted(set(heights[n] for n in nos))
    tall = hs[-1] if len(hs) > 1 else None
    return [{'no': n, 'size': 'long' if tall is not None and heights[n] >= tall - 0.5 else 'short',
             'state': states.get(n, 'free')} for n in nos]


_END_RE = re.compile(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)')


def overdue_ends(body):
    """리스트 모드 표(div#list_ok)에서 칸별 만료 시각만 꺼낸다 {칸번호: datetime(KST)}.
    열 순서: 번호 / 보관타입 / 시작, 만료일 / 비밀번호 / 연락처 / 이름 / 초과 / 관리 —
    1열(번호)과 3열(시작, 만료일)만 읽고, 비밀번호·연락처·이름 열은 건드리지 않는다."""
    out = {}
    for row in re.findall(r'<tr\b.*?</tr>', body or '', re.S | re.I):
        cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S | re.I)
        if len(cells) < 3:
            continue
        m = re.fullmatch(r'\s*(\d{1,4})\s*', _TAG_RE.sub(' ', _html.unescape(cells[0])))
        if not m:
            continue
        no = int(m.group(1))
        dates = _END_RE.findall(_TAG_RE.sub(' ', _html.unescape(cells[2])))
        if len(dates) >= 2:
            try:
                fmt = '%Y-%m-%d %H:%M:%S' if len(dates[1]) > 16 else '%Y-%m-%d %H:%M'
                out[no] = datetime.datetime.strptime(dates[1], fmt).replace(tzinfo=KST)
            except ValueError:
                pass
    return out


def summarize(kiosks, now=None):
    """kiosks: [{'name','boxes':[...],'ends':{no:dt}}] → 공개용 숫자 요약 (칸 번호 없음)."""
    now = now or datetime.datetime.now(KST)
    stale = datetime.timedelta(hours=STALE_OVERDUE_H)

    def bucket(b, ends):
        s = b['state']
        if s == 'free':
            return 'free'
        if s == 'broken':
            return 'unavailable'
        if s == 'overdue':
            end = ends.get(b['no'])
            return 'unavailable' if (end is None or now - end >= stale) else 'in_use'
        return 'in_use'

    zero = lambda: {'total': 0, 'free': 0, 'in_use': 0, 'unavailable': 0}
    tot, by_size, ks = zero(), {'short': zero(), 'long': zero()}, []
    for k in kiosks:
        kc = dict(zero(), name=k['name'], short_free=0, long_free=0)
        for b in k['boxes']:
            g = bucket(b, k.get('ends') or {})
            for c in (tot, by_size[b['size']], kc):
                c['total'] += 1
                c[g] += 1
            if g == 'free':
                kc[b['size'] + '_free'] += 1
        ks.append(kc)
    return {'total': tot, 'by_size': by_size, 'kiosks': ks}


# ── 캐시 · 백그라운드 갱신 ──────────────────────────────────────────────
_STATE = {'data': None, 'ts': 0.0, 'error': '', 'busy': False}
_LOCK = threading.Lock()
_CLIENT = {'c': None}


def _kiosk_list():
    """SAENU_KIOSKS='5880:300,5881:400,…' (unitcode:표시이름) — 없으면 기본 8대."""
    out = []
    for part in _env('SAENU_KIOSKS').split(','):
        code, _, name = part.strip().partition(':')
        if code.strip().isdigit():
            out.append((code.strip(), (name or code).strip()))
    return out or list(DEFAULT_KIOSKS)


def refresh():
    with _LOCK:
        if _STATE['busy']:
            return
        _STATE['busy'] = True
    try:
        kl = _kiosk_list()
        c = _CLIENT['c'] or _Saenu()
        _CLIENT['c'] = c
        kiosks = []
        for code, name in kl:
            body = c.monitor(code)
            boxes = parse_monitor(body)
            if not boxes:
                raise RuntimeError('monitor parse empty: %s' % name)
            ends = overdue_ends(body) if any(b['state'] == 'overdue' for b in boxes) else {}
            kiosks.append({'name': name, 'boxes': boxes, 'ends': ends})
            del body
        data = summarize(kiosks)
        data['updated'] = datetime.datetime.now(KST).strftime('%Y-%m-%d %H:%M')
        with _LOCK:
            _STATE.update(data=data, ts=time.time(), error='')
    except Exception as e:
        _CLIENT['c'] = None
        with _LOCK:
            _STATE['error'] = type(e).__name__
        print('[locker] status refresh failed: %s' % type(e).__name__, flush=True)
    finally:
        with _LOCK:
            _STATE['busy'] = False


def status_snapshot():
    """캐시를 돌려주고, 오래됐으면 백그라운드로 갱신을 건다(요청은 기다리지 않음)."""
    with _LOCK:
        data, ts, busy = _STATE['data'], _STATE['ts'], _STATE['busy']
    if not busy and time.time() - ts > CACHE_TTL_S:
        threading.Thread(target=refresh, daemon=True).start()
    fresh = data is not None and time.time() - ts <= CACHE_TTL_S * 5
    return data if fresh else None


# ═══════════════════════════ API ════════════════════════════════════════
@locker_router.get('/api/locker/status')
def api_locker_status(request: Request):
    if not preview_access(request)[0]:             # 공개 전에는 미리보기 열람자만 (새누 조회도 일어나지 않음)
        return Response(status_code=404)
    d = status_snapshot()
    with _LOCK:
        pending = _STATE['data'] is None and not _STATE['error']
    body = {'ok': d is not None, 'pending': d is None and pending, 'pricing': pricing()}
    if d:
        body.update({'updated': d['updated'], 'total': d['total'], 'by_size': d['by_size'],
                     'kiosks': [{'name': k['name'], 'free': k['free'], 'short_free': k['short_free'],
                                 'long_free': k['long_free'], 'total': k['total']} for k in d['kiosks']]})
    return JSONResponse(body, headers={'Cache-Control': 'no-store'})


@locker_router.get('/admin/api/locker/pricing')
def admin_locker_pricing_get(request: Request):
    import admin_v2 as av
    av.get_actor(request)
    return {'pricing': pricing(), 'default': DEFAULT_PRICING, 'presets': PRESETS}


@locker_router.put('/admin/api/locker/pricing')
async def admin_locker_pricing_put(request: Request):
    import admin_v2 as av
    actor = av.get_actor(request)
    av.need(actor, av.RANK['MANAGER'], '물품보관함 요금 변경')
    body = await request.json()
    if isinstance(body, dict) and body.get('preset') in PRESETS:     # {"preset": "m1"} — 키오스크 요금이 바뀐 뒤 전환
        body = PRESETS[body['preset']]
    v = _valid_pricing(body)
    if not v:
        return JSONResponse({'ok': False, 'error': '요금표 형식이 올바르지 않습니다'}, status_code=400)
    av._setting_put(PRICING_KEY, v, actor['name'])
    av.audit(actor, 'locker_pricing', PRICING_KEY, json.dumps(v, ensure_ascii=False)[:280])
    return {'ok': True, 'pricing': v}
