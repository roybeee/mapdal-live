import json
from pathlib import Path

import growth

ROOT = Path(__file__).resolve().parent.parent


def test_newsletter_band_has_no_first_order_coupon_copy():
    assert '10%' not in growth._NL_BAND
    assert '첫 주문 10% 쿠폰을 바로 드립니다' not in growth._NL_BAND
    assert '>언제든 수신거부</div>' in growth._NL_BAND


def test_newsletter_unsubscribe_copy_translated():
    for lang in ('en', 'ja', 'zh'):
        data = json.loads((ROOT / 'i18n' / f'{lang}.json').read_text(encoding='utf-8'))
        assert data.get('언제든 수신거부')
        assert '구독하면 첫 주문 10% 쿠폰을 바로 드립니다 · 언제든 수신거부' not in data
