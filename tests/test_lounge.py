"""SEUNG SU LOUNGE 물품보관함 현황(lounge.py) — 화면 해석·공개 범위·장애 처리."""
import re
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import i18n
import lounge

PAGE = ROOT / 'static' / 'seung-su-lounge.html'


def monitor(boxes, net='온라인'):
    out = ['<div>네트워크: <strong>\r\n\t%s</strong></div><script>' % net]
    for i, (no, h, img, cmt) in enumerate(boxes):
        out.append('$("#locker-%s").css({"left":"%dpx","top":"0px","width":"86.25px","height":"%spx"});' % (no, i * 90, h))
        if img:
            out.append('$("#locker-img-%s").attr("src","./img/%s");' % (no, img))
        out.append('$("#comment-%s").html("%s");' % (no, cmt))
    return '\n'.join(out) + '</script>'


HTML = monitor([('0', '431.1', None, 'DB장애'),
                ('101', '107.1', 'locker_box_blue.png', ''),
                ('102', '107.1', 'locker_box_red.png', '사용중<br>시간초과'),
                ('125', '143.1', 'locker_box_red.png', '고장<br>시간초과'),
                ('126', '143.1', 'locker_box_new.png', '')])


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv('SLOCKER_ID', 'tester')
    monkeypatch.setenv('SLOCKER_PW', 'secret-value')
    monkeypatch.setattr(lounge, '_ST', {'kiosks': None, 'at': 0.0, 'updated': '', 'fail': 0, 'next': 0.0, 'running': False})
    monkeypatch.setattr(lounge, '_spawn', lounge._refresh)          # 테스트에서는 동기 실행
    app = FastAPI()
    app.include_router(lounge.lounge_router)
    return TestClient(app)


def test_parse_states_and_sizes():
    k = lounge.parse_monitor(HTML, '100')
    assert [b[:3] for b in k['boxes']] == [['101', 'free', 'S'], ['102', 'used', 'S'], ['125', 'down', 'L'], ['126', 'used', 'L']]
    assert (k['total'], k['free'], k['used'], k['down'], k['small'], k['large'], k['online']) == (4, 1, 2, 1, [1, 2], [0, 2], True)
    assert lounge.parse_monitor(HTML.replace('온라인', '오프라인'), '100')['online'] is False


def test_parse_rejects_login_and_unknown_pages():
    with pytest.raises(lounge.SessionExpired):
        lounge.parse_monitor('<input name="mb_password">', '100')
    with pytest.raises(lounge.LoungeError):
        lounge.parse_monitor('<html></html>', '100')


def test_only_read_urls():
    assert set(lounge._URLS) == {'home', 'login', 'monitor'}
    assert not any('_Socket' in u for u in lounge._URLS.values())


def test_public_payload_has_no_private_fields(api, monkeypatch):
    monkeypatch.setattr(lounge._CLIENT, 'fetch', lambda: [lounge.parse_monitor(HTML, '100')])
    api.get('/api/lounge/status')
    r = api.get('/api/lounge/status')
    d = r.json()
    assert d['state'] == 'ok' and d['sum']['free'] == 1 and r.headers['cache-control'] == 'no-store'
    assert set(d['kiosks'][0]) == {'id', 'online', 'total', 'free', 'used', 'down', 'small', 'large', 'panel', 'boxes'}
    assert 'secret-value' not in r.text and 'tester' not in r.text and '시간초과' not in r.text


def test_failure_backs_off_and_keeps_last_good(api, monkeypatch):
    calls = []

    def boom():
        calls.append(1)
        raise OSError('down')
    monkeypatch.setattr(lounge._CLIENT, 'fetch', boom)
    for _ in range(5):
        assert api.get('/api/lounge/status').json()['kiosks'] == []
    assert len(calls) == 1
    lounge._ST.update(kiosks=[lounge.parse_monitor(HTML, '100')], at=lounge.time.monotonic() - 120, updated='x')
    assert api.get('/api/lounge/status').json()['state'] == 'ok'
    lounge._ST['at'] -= lounge._EXPIRE
    assert api.get('/api/lounge/status').json()['state'] == 'unavailable'


def test_login_rejected_is_not_repeated(monkeypatch):
    c = lounge.Client()
    logins = []
    monkeypatch.setattr(c, 'login', lambda: logins.append(1))
    monkeypatch.setattr(c, '_open', lambda key, data=None: '<input name="mb_password">')
    with pytest.raises(lounge.SessionExpired):
        c.fetch()
    assert len(logins) == 1


def test_unconfigured_is_unavailable(api, monkeypatch):
    monkeypatch.delenv('SLOCKER_PW')
    assert api.get('/api/lounge/status').json()['state'] == 'unavailable'


def test_nav_link_added_once():
    src = (ROOT / 'static' / 'shipping.html').read_text(encoding='utf-8')
    once = lounge.nav_apply(src)
    assert once.count('href="/seung-su-lounge"') == 2 and lounge.nav_apply(once) == once
    page = PAGE.read_text(encoding='utf-8')
    assert lounge.nav_apply(page).replace(lounge._NAV_CSS, '') == page


def test_page_is_translated():
    main = re.search(r'<main.*?</main>', PAGE.read_text(encoding='utf-8'), re.S).group(0)
    js = re.search(r'<script id="mpLoungeJs">.*?</script>', PAGE.read_text(encoding='utf-8'), re.S).group(0)
    for lang in i18n.LANGS:
        assert [k for k in i18n.extract(main + js) if k not in i18n.load(lang)] == []
