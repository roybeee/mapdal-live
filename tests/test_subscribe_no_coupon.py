"""뉴스레터(하단 구독) 가입은 쿠폰을 발급하지 않는다 — 매장 QR(/visit) 쿠폰은 유지."""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import growth  # noqa: E402


@pytest.fixture
def env(monkeypatch):
    calls = {'issued': [], 'mails': [], 'inserts': []}
    monkeypatch.setattr(growth, 'ensure', lambda: True)
    monkeypatch.setattr(growth, 'rate_limit', lambda *a, **k: None)
    monkeypatch.setattr(growth, '_one', lambda *a, **k: None)
    monkeypatch.setattr(growth, '_run', lambda sql, args=(): calls['inserts'].append(args))
    monkeypatch.setattr(growth, '_ensure_flusher', lambda: None)
    monkeypatch.setattr(growth, '_country', lambda req: 'KR')

    def fake_issue(*a, **k):
        calls['issued'].append(a)
        return 'HOME-TEST1'
    monkeypatch.setattr(growth, 'issue_coupon', fake_issue)
    monkeypatch.setattr(growth, 'welcome_mail', lambda *a: calls['mails'].append(a))

    class SyncThread:
        def __init__(self, target, args=(), daemon=None):
            self.t, self.a = target, args

        def start(self):
            self.t(*self.a)
    monkeypatch.setattr(growth.threading, 'Thread', SyncThread)
    app = FastAPI()
    app.include_router(growth.growth_router)
    with TestClient(app) as c:
        yield c, calls


def post(c, source):
    return c.post('/api/contacts', json={'email': 'fan@example.com', 'consent': True, 'lang': 'ko', 'source': source})


def test_footer_subscribe_issues_no_coupon_and_no_welcome_mail(env):
    c, calls = env
    r = post(c, 'footer')
    assert r.status_code == 200
    assert r.json().get('ok') is True
    assert not r.json().get('coupon')
    assert calls['issued'] == []
    assert calls['mails'] == []
    assert len(calls['inserts']) == 1          # 연락처는 저장된다
    assert calls['inserts'][0][11] is None     # coupon 컬럼 비움


def test_store_qr_subscribe_still_gets_coupon(env):
    c, calls = env
    r = post(c, 'qr:seongsu-1f')
    assert r.json().get('coupon') == 'HOME-TEST1'
    assert len(calls['issued']) == 1
    assert len(calls['mails']) == 1


def test_footer_band_script_has_no_coupon_message():
    assert '첫 주문 쿠폰' not in growth._NL_BAND
    assert 'mp_cp' not in growth._NL_BAND
