"""lounge.py — SEUNG SU LOUNGE 물품보관함 실시간 현황 (새누라커 관리자 연동 · 조회 전용)

  · 새누라커 관리자(adm.s-locker.com)에 서버가 로그인해 '이용 현황' 화면만 읽는다.
    문 열기·초기화 등 제어 요청(/_Socket/)은 이 모듈에 구현하지 않는다 — _URLS 밖의 주소는 호출할 수 없다.
  · 공개 API 는 칸 번호·크기·사용 여부만 내려준다. 이용 시각·초과 여부·이용자 정보·비밀번호는 다루지 않는다.
  · 방문자가 있을 때만 최대 TTL 에 1번 갱신한다(요청은 항상 캐시로 응답, 갱신은 백그라운드 1개).
    실패하면 마지막 정상값을 유지하고 간격을 늘려 재시도한다(로그인 연속 실패로 계정이 잠기지 않도록).

환경변수
  SLOCKER_ID / SLOCKER_PW   새누라커 관리자 계정 (미설정 = 현황 '준비 중' 표시 · 요금 안내는 정상 노출)
  SLOCKER_TTL               갱신 간격 초 (기본 60 · 최소 30)
"""
import datetime
import http.cookiejar
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from fastapi import APIRouter
from fastapi.responses import JSONResponse

lounge_router = APIRouter()

LOUNGE_PATH = '/seung-su-lounge'
LOUNGE_NAME = 'SEUNG SU LOUNGE'

# (키오스크 표시 번호, 새누라커 UNITCODE)
KIOSKS = (('100', '5806'), ('200', '5807'), ('300', '5880'), ('400', '5881'),
          ('500', '5808'), ('600', '5809'), ('700', '5882'), ('800', '5883'))

_BASE = 'https://adm.s-locker.com/vN2/'
_URLS = {'home': _BASE + '?m=login',
         'login': _BASE + '?m=login&s=LoginPrss',
         'monitor': _BASE + '?m=totalControl&s=unitcode_monitor'}
_TIMEOUT = 15
_MAX_BYTES = 3_000_000
_EXPIRE = 1800                       # 이보다 오래된 현황은 내려주지 않는다(초)
_BACKOFF = (60, 120, 300, 600)
_LARGE_MIN_H = 125.0                 # 배치도 높이(px) — 소형 107.1 · 대형 143.1
OPEN_HOUR, CLOSE_HOUR = 11, 21       # 매장 운영시간 (KST)
KST = datetime.timezone(datetime.timedelta(hours=9))


class LoungeError(Exception):
    pass


class SessionExpired(LoungeError):
    pass


def _conf():
    return (os.getenv('SLOCKER_ID') or '').strip(), (os.getenv('SLOCKER_PW') or '').strip()


def _ttl():
    try:
        return max(30, int(os.getenv('SLOCKER_TTL') or 60))
    except ValueError:
        return 60


# ── 화면 해석 ──────────────────────────────────────────────────────────
_BOX_RE = re.compile(r'\$\("#locker-(\d+)"\)\.css\(\{([^}]*)\}\)')
_DIM_RE = re.compile(r'"(left|top|width|height)"\s*:\s*"([\d.]+)px"')
_IMG_RE = re.compile(r'\$\("#locker-img-(\d+)"\)\.attr\("src"\s*,\s*"[^"]*?([^/"]+)"\)')
_CMT_RE = re.compile(r'\$\("#comment-(\d+)"\)\.html\("(.*?)"\);')
_NET_RE = re.compile(r'네트워크:\s*<strong>\s*(온라인|오프라인)')


def parse_monitor(html, kid):
    """'이용 현황' 화면 → 키오스크 1대. 0번 칸은 결제 화면(본체)이라 칸 수에서 뺀다."""
    if 'mb_password' in html and '#locker-' not in html:
        raise SessionExpired('login required')
    dims = {}
    for m in _BOX_RE.finditer(html):
        d = {k: float(v) for k, v in _DIM_RE.findall(m.group(2))}
        if len(d) == 4:
            dims[m.group(1)] = d
    imgs, cmts = dict(_IMG_RE.findall(html)), dict(_CMT_RE.findall(html))
    nos = [n for n in dims if n != '0']
    if not nos or not any(n in imgs for n in nos):
        raise LoungeError('monitor layout not recognized')
    w = max(d['left'] + d['width'] for d in dims.values())
    h = max(d['top'] + d['height'] for d in dims.values())

    def rect(d):
        return [round(d['left'] / w * 100, 2), round(d['top'] / h * 100, 2),
                round(d['width'] / w * 100, 2), round(d['height'] / h * 100, 2)]
    boxes, cnt = [], {'free': 0, 'used': 0, 'down': 0}
    size = {'S': [0, 0], 'L': [0, 0]}                       # [이용 가능, 전체]
    for n in sorted(nos, key=int):
        cmt = re.sub(r'<[^>]+>', ' ', cmts.get(n, '')).strip()
        if '고장' in cmt or '장애' in cmt:
            st = 'down'
        elif 'blue' in imgs.get(n, '') and not cmt:
            st = 'free'
        else:
            st = 'used'                                     # 모르는 표시는 이용 불가 쪽으로 둔다
        sz = 'L' if dims[n]['height'] >= _LARGE_MIN_H else 'S'
        cnt[st] += 1
        size[sz][1] += 1
        size[sz][0] += st == 'free'
        boxes.append([n, st, sz] + rect(dims[n]))
    net = _NET_RE.search(html)
    return {'id': kid, 'online': bool(net and net.group(1) == '온라인'), 'total': len(boxes), **cnt,
            'small': size['S'], 'large': size['L'],
            'panel': rect(dims['0']) if '0' in dims else None, 'boxes': boxes}


# ── 새누라커 접속 ──────────────────────────────────────────────────────
class Client:
    def __init__(self):
        self.op = None

    def _open(self, key, data=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        with self.op.open(_URLS[key], body, timeout=_TIMEOUT) as r:
            return r.read(_MAX_BYTES).decode('cp949', 'replace')

    def login(self):
        uid, pw = _conf()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.op.addheaders = [('User-Agent', 'mapdal-lounge/1.0 (+https://mapdal.kr)')]
        self._open('home')
        self._open('login', {'mb_id': uid, 'mb_password': pw})

    def _kiosk(self, kid, code):
        return parse_monitor(self._open('monitor', {'unitcode': code, 'kiosk_all': code}), kid)

    def fetch(self):
        fresh = self.op is None
        if fresh:
            self.login()
        out = []
        for kid, code in KIOSKS:
            try:
                out.append(self._kiosk(kid, code))
            except SessionExpired:
                if fresh:                                   # 방금 로그인했는데도 거부 = 계정 문제 → 반복하지 않는다
                    self.op = None
                    raise
                fresh = True
                self.login()
                out.append(self._kiosk(kid, code))
        return out


# ── 캐시 ───────────────────────────────────────────────────────────────
_LOCK = threading.Lock()
_ST = {'kiosks': None, 'at': 0.0, 'updated': '', 'fail': 0, 'next': 0.0, 'running': False}
_CLIENT = Client()


def _refresh():
    try:
        kiosks = _CLIENT.fetch()
        with _LOCK:
            _ST.update(kiosks=kiosks, at=time.monotonic(), fail=0, next=0.0,
                       updated=datetime.datetime.now(KST).isoformat(timespec='seconds'))
    except Exception as e:
        _CLIENT.op = None
        with _LOCK:
            wait = _BACKOFF[min(_ST['fail'], len(_BACKOFF) - 1)]
            _ST['fail'] += 1
            _ST['next'] = time.monotonic() + wait
        # 예외 본문에는 계정값이 들어가지 않는다 — 종류만 남긴다.
        print('[lounge] refresh failed (%s) — retry in %ds' % (type(e).__name__, wait), flush=True)
    finally:
        with _LOCK:
            _ST['running'] = False


def _spawn():
    threading.Thread(target=_refresh, name='lounge-refresh', daemon=True).start()


def snapshot():
    """공개 응답. state: ok · loading(첫 조회 중) · unavailable(연동 불가/미설정)"""
    now = datetime.datetime.now(KST)
    base = {'open': OPEN_HOUR <= now.hour < CLOSE_HOUR, 'ttl': _ttl()}
    if not all(_conf()):
        return {**base, 'state': 'unavailable', 'kiosks': []}
    t = time.monotonic()
    with _LOCK:
        age = (t - _ST['at']) if _ST['kiosks'] is not None else None
        start = (age is None or age >= _ttl()) and not _ST['running'] and t >= _ST['next']
        if start:
            _ST['running'] = True
        kiosks, updated, running = _ST['kiosks'], _ST['updated'], _ST['running']
    if start:
        _spawn()
    if kiosks is None or age > _EXPIRE:
        return {**base, 'state': 'loading' if running else 'unavailable', 'kiosks': []}
    tot = {k: sum(x[k] for x in kiosks) for k in ('total', 'free', 'used', 'down')}
    for k in ('small', 'large'):
        tot[k] = [sum(x[k][0] for x in kiosks), sum(x[k][1] for x in kiosks)]
    return {**base, 'state': 'ok', 'updated': updated, 'online': any(x['online'] for x in kiosks),
            'sum': tot, 'kiosks': kiosks}


@lounge_router.get('/api/lounge/status')
def api_lounge_status():
    return JSONResponse(snapshot(), headers={'Cache-Control': 'no-store'})


# ── 전 페이지 메뉴·푸터 (정적 HTML 무수정 · 멱등) ───────────────────────
_NAV_RE = re.compile(r'<div>\s*<a class="top[^"]*" href="/mapdal-seoul"[^>]*>\s*MAPDAL SEOUL\s*</a>\s*</div>')
_NAV_HAS = re.compile(r'<a class="top[^"]*" href="%s"' % LOUNGE_PATH)
_FOOT_SRC = '<li><a href="/mapdal-seoul">MAPDAL SEOUL</a></li></ul>'
_LINK = '<a href="%s">%s</a>' % (LOUNGE_PATH, LOUNGE_NAME)

# 메뉴가 6개가 되면서 노트북 폭(1025~1420px)에서 두세 줄로 접히거나 영어 화면이 가로로 넘친다 → 간격·글자만 줄여 한 줄 유지.
_NAV_CSS = ('<style id="mpLoungeNav">@media(min-width:1025px) and (max-width:1420px){'
            'header nav.main a.top{white-space:nowrap;padding-left:10px;padding-right:10px;font-size:13px;letter-spacing:.03em}'
            'header .util{gap:12px}header .util a,header .util button{white-space:nowrap}}'
            '@media(min-width:1025px) and (max-width:1180px){header .header-inner{padding-left:16px;padding-right:16px}'
            'header nav.main{gap:0}header nav.main a.top{padding-left:6px;padding-right:6px;font-size:12px;letter-spacing:0}'
            'header .util{gap:6px}}</style>')


def nav_apply(html):
    if not _NAV_HAS.search(html):
        html = _NAV_RE.sub(lambda m: m.group(0) + '<div><a class="top" href="%s">%s</a></div>'
                           % (LOUNGE_PATH, LOUNGE_NAME), html, count=1)
    if '<li>' + _LINK not in html:
        html = html.replace(_FOOT_SRC, _FOOT_SRC[:-5] + '<li>' + _LINK + '</li></ul>', 1)
    if 'id="mpLoungeNav"' not in html and _NAV_HAS.search(html):
        html = html.replace('</head>', _NAV_CSS + '</head>', 1)
    return html
