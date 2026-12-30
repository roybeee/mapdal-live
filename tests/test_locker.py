"""물품보관함(LOCKER) — 새누 현황 해석 · 개인정보 미보관 · 원격 명령 차단 · M1 요금 · 메뉴 주입 · 번역."""
import datetime
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import i18n  # noqa: E402
import locker  # noqa: E402

KST = locker.KST


def box(no, h, color, comment=None):
    s = ('$("#locker-%d").css({ "left":"0px", "top":"0px", "width":"86.25px", "height":"%spx" });'
         '$("#locker-no-%d").css({ "color":"#FFF" });$("#locker-img-%d").css({ "width":"86.25px", "height":"%spx" });'
         '$("#comment-%d").css({ "line-height":"14px" });$("#locker-img-%d").attr("src","/vN2/Images/_Common/locker_box_%s.png");'
         % (no, h, no, no, h, no, no, color))
    if comment is not None:
        s += '$("#comment-%d").html("%s");' % (no, comment)
    return s


USED = "<span style='color:#fff;'>사용중</span>"
OVER = "<span style='color:#fff;'>사용중</span><br /><span style='color:#000; font-weight:bold'>시간초과</span>"
BROKEN = "<span style='color:#fff;'>고장</span><br /><span style='color:#000; font-weight:bold'>시간초과</span>"


def row(no, start, end, pw='8462', phone='010-1234-5678', name='홍길동'):
    return ('<tr><td>%d</td><td>1회 이용</td><td>%s<br>~ %s</td><td>%s</td><td>%s</td><td>%s</td><td>3일</td>'
            '<td><a href="#">관리</a></td></tr>' % (no, start, end, pw, phone, name))


SAMPLE = ('<script>' + box(0, '431.1', 'blue', "<span style='color:#1f5144;'>DB장애</span>")
          + box(701, '107.1', 'red', OVER) + box(702, '107.1', 'red', OVER) + box(703, '107.1', 'red', BROKEN)
          + box(708, '107.1', 'blue') + box(725, '143.1', 'blue') + box(726, '143.1', 'red', USED)
          + box(727, '143.1', 'red') + '</script>'
          + '<div id="list_ok" style="display:none"><table><tr><th>번호</th><th>보관타입</th><th>시작, 만료일</th>'
            '<th>비밀번호</th><th>연락처</th><th>이름</th><th>초과</th><th>관리</th></tr>'
          + row(701, '2026-07-29 11:00:00', '2026-07-29 21:00:00')
          + row(702, '2026-12-30 08:00:00', '2026-12-30 18:00:00')
          + row(726, '2026-12-30 15:45:00', '2026-12-31 01:45:00') + '</table></div>')

NOW = datetime.datetime(2026, 12, 30, 22, 50, tzinfo=KST)


def test_parse_monitor_sizes_states_and_excludes_control_unit():
    boxes = {b['no']: b for b in locker.parse_monitor(SAMPLE)}
    assert 0 not in boxes                                   # 제어부(DB장애 표기) 제외
    assert boxes[701] == {'no': 701, 'size': 'short', 'state': 'overdue'}
    assert boxes[703]['state'] == 'broken'
    assert boxes[708] == {'no': 708, 'size': 'short', 'state': 'free'}
    assert boxes[725]['size'] == 'long' and boxes[725]['state'] == 'free'
    assert boxes[726]['state'] == 'used'
    assert boxes[727]['state'] == 'used'                    # 글자 없이 빨간 칸 = 사용중


def test_overdue_ends_reads_only_number_and_dates_never_personal_columns():
    ends = locker.overdue_ends(SAMPLE)
    assert set(ends) == {701, 702, 726}
    assert ends[702] == datetime.datetime(2026, 12, 30, 18, 0, tzinfo=KST)
    blob = json.dumps({str(k): v.isoformat() for k, v in ends.items()}) + json.dumps(locker.parse_monitor(SAMPLE))
    for secret in ('8462', '010-1234-5678', '홍길동'):
        assert secret not in blob


def test_summarize_overdue_over_a_day_is_unavailable():
    k = {'name': '700', 'boxes': locker.parse_monitor(SAMPLE), 'ends': locker.overdue_ends(SAMPLE)}
    s = locker.summarize([k], now=NOW)
    t = s['total']
    assert t['total'] == 7
    assert t['free'] == 2                    # 708, 725
    assert t['unavailable'] == 2             # 701(153일 초과) · 703(고장)
    assert t['in_use'] == 3                  # 702(4시간 50분 초과) · 726 · 727
    assert s['by_size']['long'] == {'total': 3, 'free': 1, 'in_use': 2, 'unavailable': 0}
    assert s['kiosks'][0]['short_free'] == 1 and s['kiosks'][0]['long_free'] == 1


def test_summarize_overdue_without_end_time_is_unavailable():
    k = {'name': '700', 'boxes': [{'no': 1, 'size': 'short', 'state': 'overdue'}], 'ends': {}}
    assert locker.summarize([k], now=NOW)['total']['unavailable'] == 1


@pytest.mark.parametrize('url,ok', [
    ('https://adm.s-locker.com/vN2/?m=totalControl&s=unitcode_monitor', True),
    ('https://adm.s-locker.com/vN2/?m=login', True),
    ('https://adm.s-locker.com/vN2/?m=login&s=LoginPrss', True),
    ('https://adm.s-locker.com/vN2/_Socket/', False),
    ('https://adm.s-locker.com/vN2/_Socket/?cmd=open&locker_no=701', False),
    ('https://adm.s-locker.com/vN2/_jQuery/?in=totalControl_unitcode_monitor_Info', False),
    ('https://adm.s-locker.com/vN2/?m=totalControl&s=extended_item_list', False),
    ('https://evil.example.com/vN2/?m=totalControl&s=unitcode_monitor', False),
    ('http://adm.s-locker.com/vN2/?m=totalControl&s=unitcode_monitor', False),
])
def test_only_read_only_saenu_urls_allowed(url, ok):
    assert locker._allowed(url) is ok


def test_client_refuses_remote_command_url_before_network(monkeypatch):
    c = locker._Saenu()
    monkeypatch.setattr(c.op, 'open', lambda *a, **k: pytest.fail('network must not be touched'))
    with pytest.raises(PermissionError):
        c.post('https://adm.s-locker.com/vN2/_Socket/', {'cmd': 'open'})


class FakeResp:
    def __init__(self, body):
        self.b = body.encode('euc-kr')

    def read(self):
        return self.b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_client(monkeypatch, replies):
    monkeypatch.setenv('SAENU_ADMIN_ID', 'u')
    monkeypatch.setenv('SAENU_ADMIN_PW', 'p')
    c = locker._Saenu()
    seen = []

    def op(req, timeout=None):
        seen.append(req.full_url)
        return FakeResp(replies.pop(0))
    monkeypatch.setattr(c.op, 'open', op)
    return c, seen


def test_login_failure_alert_raises(monkeypatch):
    c, _ = fake_client(monkeypatch, ['<html>login</html>',
                                     "<script>alert(\"\\n아이디와 비밀번호 정보가 정상적으로 입력되지 않았습니다.\");location.href='/vN2';</script>"])
    with pytest.raises(RuntimeError):
        c.login()


def test_monitor_relogs_once_when_session_expired(monkeypatch):
    out = "<script type='text/javascript'>top.location.href='/vN2?m=login';</script>"
    ok = "<script type='text/javascript'>location.href='/vN2';</script>"
    c, seen = fake_client(monkeypatch, ['', ok, out, '', ok, SAMPLE])
    body = c.monitor('5882')
    assert '#locker-701' in body
    assert sum('LoginPrss' in u for u in seen) == 2


def test_monitor_gives_up_after_second_logout(monkeypatch):
    out = "<script type='text/javascript'>top.location.href='/vN2?m=login';</script>"
    ok = "<script type='text/javascript'>location.href='/vN2';</script>"
    c, _ = fake_client(monkeypatch, ['', ok, out, '', ok, out])
    with pytest.raises(RuntimeError):
        c.monitor('5882')


@pytest.mark.parametrize('minutes,fee', [
    (0, 1000), (120, 1000), (130, 1000), (131, 2000), (240, 2000), (360, 2500), (480, 3500),
    (600, 4000), (720, 4500), (840, 5500), (1320, 9500), (1440, 10000),
    (1450, 10000), (1451, 11000), (2880, 20000), (4320, 30000),
])
def test_m1_fee(minutes, fee):
    assert locker.fee_for(minutes, locker.M1_PRICING) == fee


@pytest.mark.parametrize('minutes,size,fee', [
    (0, 'short', 2000), (600, 'short', 2000), (601, 'short', 3000), (660, 'short', 3000),
    (661, 'short', 4000), (1440, 'short', 16000), (600, 'long', 3000), (601, 'long', 4000),
    (1440, 'long', 17000),
])
def test_current_kiosk_fee(minutes, size, fee):
    assert locker.DEFAULT_PRICING is locker.CURRENT_PRICING
    assert locker.fee_for(minutes, size=size) == fee


def test_pricing_validation():
    assert locker._valid_pricing(locker.CURRENT_PRICING) == locker.CURRENT_PRICING
    assert locker._valid_pricing(locker.M1_PRICING) == locker.M1_PRICING
    k = json.loads(json.dumps(locker.CURRENT_PRICING))
    k['repeat_h'] = 0
    assert locker._valid_pricing(k) is None
    del k['sizes']['long']
    assert locker._valid_pricing(k) is None
    bad = json.loads(json.dumps(locker.M1_PRICING))
    bad['steps'][3][1] = 100                       # 금액이 줄어드는 계단
    assert locker._valid_pricing(bad) is None
    assert locker._valid_pricing({'steps': [[2, 1000]], 'grace_min': 10, 'cycle_h': 24, 'max_h': 72}) is None
    assert locker._valid_pricing({'steps': 'x'}) is None


def _page():
    return (ROOT / 'static' / 'locker.html').read_text(encoding='utf-8')


def test_apply_adds_menu_footer_once_and_shows_current_kiosk_prices(monkeypatch):
    monkeypatch.setattr(locker, 'pricing', lambda: locker.CURRENT_PRICING)
    h = locker.apply(_page(), '/locker')
    assert h.count('href="/locker">LOCKER</a></div>') == 1
    assert 'class="top active-page" href="/locker"' in h
    assert h.count('<li><a href="/locker">LOCKER · 물품보관함</a></li>') == 1
    assert '<!--MP_LOCKER' not in h
    assert '<tr><td>~ 10h</td><td class="w">₩2,000</td><td class="w">₩3,000</td></tr>' in h
    assert '<tr><td>+1h</td><td class="w">+₩1,000</td><td class="w">+₩1,000</td></tr>' in h
    assert '₩10,000' not in h and '하루 최대' not in h             # M1 은 키오스크 변경 전까지 노출하지 않는다
    assert locker.apply(h, '/locker') == h                        # 멱등


def test_apply_m1_after_switch(monkeypatch):
    monkeypatch.setattr(locker, 'pricing', lambda: locker.M1_PRICING)
    h = locker.apply(_page(), '/locker')
    assert '<td>~ 2h</td><td class="w">₩1,000</td>' in h and '<td>22h – 24h</td><td class="w">₩10,000</td>' in h


def test_admin_preset_switch(monkeypatch):
    import admin_v2 as av
    saved = {}
    monkeypatch.setattr(av, 'get_actor', lambda r: {'name': 'm', 'role': 'MANAGER'})
    monkeypatch.setattr(av, 'need', lambda *a, **k: None)
    monkeypatch.setattr(av, '_setting_put', lambda k, v, by: saved.update({k: v}))
    monkeypatch.setattr(av, 'audit', lambda *a, **k: None)
    app = FastAPI()
    app.include_router(locker.locker_router)
    r = TestClient(app).put('/admin/api/locker/pricing', json={'preset': 'm1'})
    assert r.status_code == 200 and saved[locker.PRICING_KEY] == locker.M1_PRICING
    assert TestClient(app).put('/admin/api/locker/pricing', json={'preset': 'x'}).status_code == 400


def test_apply_menu_on_every_public_page(monkeypatch):
    monkeypatch.setenv('LOCKER_PUBLIC', '1')
    for f in sorted((ROOT / 'static').glob('*.html')):
        src = f.read_text(encoding='utf-8')
        if 'href="/mapdal-seoul">MAPDAL SEOUL</a></div>' not in src or '</html>' not in src:
            continue                      # 잘린 정적 파일(기존 결함)은 파이프라인 변환 대상이 아님
        h = locker.apply(src, '/' + f.stem)
        assert h.count('href="/locker">LOCKER</a></div>') == 1, f.name
        assert ('class="top active-page" href="/locker"' in h) is (f.stem == 'locker'), f.name


def test_public_status_api_exposes_numbers_only(monkeypatch):
    monkeypatch.setenv('LOCKER_PUBLIC', '1')
    k = {'name': '700', 'boxes': locker.parse_monitor(SAMPLE), 'ends': locker.overdue_ends(SAMPLE)}
    data = dict(locker.summarize([k], now=NOW), updated='2026-12-30 22:50')
    monkeypatch.setattr(locker, 'status_snapshot', lambda: data)
    monkeypatch.setattr(locker, 'pricing', lambda: locker.CURRENT_PRICING)
    app = FastAPI()
    app.include_router(locker.locker_router)
    r = TestClient(app).get('/api/locker/status')
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    j = r.json()
    assert j['ok'] is True and j['total']['free'] == 2
    assert j['kiosks'] == [{'name': '700', 'free': 2, 'short_free': 1, 'long_free': 1, 'total': 7}]
    assert '"no"' not in r.text and '701' not in r.text


def test_status_api_pending_before_first_refresh(monkeypatch):
    monkeypatch.setenv('LOCKER_PUBLIC', '1')
    monkeypatch.setattr(locker, 'status_snapshot', lambda: None)
    monkeypatch.setitem(locker._STATE, 'data', None)
    monkeypatch.setitem(locker._STATE, 'error', '')
    monkeypatch.setattr(locker, 'pricing', lambda: locker.DEFAULT_PRICING)
    app = FastAPI()
    app.include_router(locker.locker_router)
    j = TestClient(app).get('/api/locker/status').json()
    assert j['ok'] is False and j['pending'] is True


@pytest.mark.parametrize('preset', ['kiosk_now', 'm1'])
def test_locker_page_fully_translated(monkeypatch, preset):
    monkeypatch.setattr(locker, 'pricing', lambda: locker.PRESETS[preset])
    h = locker.apply(_page(), '/locker')
    legal = ('사업자등록번호', '대표:')                 # 다른 페이지와 같이 한국어 원문 유지
    keys = [k for k in i18n.extract(h) if not any(x in k for x in legal)]
    for lang in ('en', 'ja', 'zh'):
        d = i18n.load(lang)
        missing = [k for k in keys if i18n.norm(k) not in d]
        assert not missing, (lang, missing)


def test_space_page_says_332_not_404():
    src = (ROOT / 'static' / 'mapdal-seoul.html').read_text(encoding='utf-8')
    assert '404 물품보관함' not in src and '404칸' not in src
    assert '332 물품보관함' in src and '332칸' in src
    for lang in ('en', 'ja', 'zh'):
        d = json.loads((ROOT / 'i18n' / f'{lang}.json').read_text(encoding='utf-8'))
        assert '332 물품보관함' in d and '404 물품보관함' not in d


def test_locker_photos_exist_with_webp_and_no_exif():
    import re as _re
    h = _page()
    paths = sorted(set(_re.findall(r'/space/(locker-[a-z]+)\.jpg', h)))
    assert {'locker-building', 'locker-hall', 'locker-row', 'locker-kiosk', 'locker-entrance'} <= set(paths)
    for n in paths:
        jpg, webp = ROOT / 'static' / 'space' / f'{n}.jpg', ROOT / 'static' / 'space' / f'{n}.webp'
        assert jpg.exists() and webp.exists(), n
        assert jpg.stat().st_size < 400 * 1024, n           # 페이지 무게
        assert b'Exif\x00\x00' not in jpg.read_bytes()[:65536], n   # 촬영 위치·기기 정보(EXIF) 미포함


# ═══════════════════ 공개 전 미리보기 (소비자 비공개) ═══════════════════
TOKEN = 'pv-test-token-0123456789abcdef'


def test_closed_by_default_menu_only_on_locker_page(monkeypatch):
    monkeypatch.delenv('LOCKER_PUBLIC', raising=False)
    assert locker.is_public() is False
    for f in sorted((ROOT / 'static').glob('*.html')):
        src = f.read_text(encoding='utf-8')
        if 'href="/mapdal-seoul">MAPDAL SEOUL</a></div>' not in src or '</html>' not in src:
            continue
        h = locker.apply(src, '/' + f.stem)
        has = 'href="/locker">' in h
        assert has is (f.stem == 'locker'), f.name      # 다른 페이지에는 메뉴·푸터 링크가 없다


class _Req:
    def __init__(self, q=None, c=None):
        self.query_params, self.cookies = q or {}, c or {}


@pytest.mark.parametrize('env, q, c, ok, setc', [
    ({}, {}, {}, False, None),                                   # 토큰 미설정 → 링크 미리보기 불가
    ({'LOCKER_PREVIEW_TOKEN': TOKEN}, {}, {}, False, None),
    ({'LOCKER_PREVIEW_TOKEN': TOKEN}, {'pv': 'wrong'}, {}, False, None),
    ({'LOCKER_PREVIEW_TOKEN': TOKEN}, {'pv': TOKEN}, {}, True, TOKEN),
    ({'LOCKER_PREVIEW_TOKEN': TOKEN}, {}, {'mp_lk_pv': TOKEN}, True, None),
    ({'LOCKER_PREVIEW_TOKEN': TOKEN}, {}, {'mp_lk_pv': 'old'}, False, None),
    ({'LOCKER_PREVIEW_TOKEN': 'short'}, {'pv': 'short'}, {}, False, None),   # 짧은 토큰은 무효
    ({'LOCKER_PUBLIC': '1'}, {}, {}, True, None),
])
def test_preview_access(monkeypatch, env, q, c, ok, setc):
    import admin_v2 as av
    for k in ('LOCKER_PUBLIC', 'LOCKER_PREVIEW_TOKEN'):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(av, 'get_actor', lambda r: (_ for _ in ()).throw(PermissionError()))
    assert locker.preview_access(_Req(q, c)) == (ok, setc)


def test_preview_access_admin_session(monkeypatch):
    import admin_v2 as av
    monkeypatch.delenv('LOCKER_PUBLIC', raising=False)
    monkeypatch.delenv('LOCKER_PREVIEW_TOKEN', raising=False)
    monkeypatch.setattr(av, 'get_actor', lambda r: {'name': 'm', 'role': 'VIEWER'})
    assert locker.preview_access(_Req()) == (True, None)


@pytest.fixture
def site(tmp_path, monkeypatch):
    import hashlib
    import sqlite3
    import admin_v2 as av
    monkeypatch.setattr(av, 'BASE', str(tmp_path))
    monkeypatch.setattr(av, 'IS_PG', False)
    monkeypatch.setattr(av, 'ensure_ready', lambda: None)
    monkeypatch.setattr(av, 'STATIC_DIR', str(ROOT / 'static'))
    monkeypatch.setattr(locker, 'pricing', lambda: locker.CURRENT_PRICING)
    monkeypatch.setattr(locker, 'status_snapshot', lambda: None)
    monkeypatch.delenv('LOCKER_PUBLIC', raising=False)
    monkeypatch.setenv('LOCKER_PREVIEW_TOKEN', TOKEN)
    with sqlite3.connect(tmp_path / 'mapdal.db') as db:
        db.executescript("""
            CREATE TABLE admin_sessions(id TEXT PRIMARY KEY, admin_id TEXT, expires TEXT);
            CREATE TABLE admins(id TEXT PRIMARY KEY, name TEXT, role TEXT, active INTEGER, username TEXT);
            CREATE TABLE page_edits(path TEXT PRIMARY KEY, html TEXT, updated TEXT, by_admin TEXT);
        """)
        db.execute('INSERT INTO admin_sessions VALUES(?,?,?)',
                   (hashlib.sha256(b'owner-session').hexdigest(), '__master__', '9999-12-31'))
    app = FastAPI()
    app.include_router(locker.locker_router)
    app.include_router(av.admin_router)
    with TestClient(app) as c:
        yield c


# 운영에서는 app.clean_urls 가 /locker → /locker.html 로 바꿔 serve_site 에 넘긴다.
def test_site_closed_page_and_api_404_for_visitors(site):
    assert site.get('/locker.html').status_code == 404
    assert site.get('/locker.html?pv=wrong').status_code == 404
    assert site.get('/api/locker/status').status_code == 404
    r = site.get('/mapdal-seoul.html')
    assert r.status_code == 200 and 'MAPDAL SEOUL' in r.text and 'href="/locker">' not in r.text


def test_site_preview_link_sets_cookie_banner_noindex(site):
    r = site.get('/locker.html?pv=' + TOKEN)
    assert r.status_code == 200
    assert 'mp_lk_pv' in r.headers.get('set-cookie', '') and 'HttpOnly' in r.headers['set-cookie']
    assert r.headers.get('x-robots-tag') == 'noindex, nofollow'
    assert 'id="mpLockerPreview"' in r.text and '공개 전 미리보기' in r.text
    assert 'href="/locker">LOCKER</a></div>' in r.text and '₩2,000' in r.text
    site.cookies.set('mp_lk_pv', TOKEN)                         # 링크 한 번 열면 쿠키로 유지
    assert site.get('/locker.html').status_code == 200
    assert site.get('/api/locker/status').status_code == 200


def test_site_admin_session_can_preview(site):
    site.cookies.set('mp_sess', 'owner-session')
    assert site.get('/locker.html').status_code == 200
    assert site.get('/api/locker/status').status_code == 200


def test_site_public_has_no_banner_and_menu_everywhere(site, monkeypatch):
    monkeypatch.setenv('LOCKER_PUBLIC', '1')
    r = site.get('/locker.html')
    assert r.status_code == 200 and 'mpLockerPreview' not in r.text and 'x-robots-tag' not in r.headers
    assert 'href="/locker">LOCKER</a></div>' in site.get('/mapdal-seoul.html').text


def test_sitemap_lists_locker_only_when_public(monkeypatch):
    import admin_v2 as av
    monkeypatch.setattr(av, 'STATIC_DIR', str(ROOT / 'static'))
    monkeypatch.setattr(av, 'ensure_ready', lambda: (_ for _ in ()).throw(RuntimeError()))
    monkeypatch.setattr(av, '_drops_all', lambda: [])
    monkeypatch.setattr(av, 'rows', lambda *a, **k: [])
    monkeypatch.setattr(av, '_own_removed_pages', lambda: set())
    monkeypatch.delenv('LOCKER_PUBLIC', raising=False)
    av._sitemap_cache['xml'] = None
    assert '/locker<' not in av._sitemap_xml()
    monkeypatch.setenv('LOCKER_PUBLIC', '1')
    av._sitemap_cache['xml'] = None
    assert '/locker<' in av._sitemap_xml()
    av._sitemap_cache['xml'] = None
