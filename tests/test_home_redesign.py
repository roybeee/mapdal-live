"""2026-12 홈 리디자인 — 정적 홈 마커 보존 · 관리자 홈 블록 기본 삽입 위치 · 번역 사전."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import admin_v2 as admin
import i18n

ROOT = Path(__file__).resolve().parents[1]
HOME = (ROOT / "static" / "mapdal_home_mockup_v1.html").read_text(encoding="utf-8")


def test_home_keeps_admin_and_sync_markers():
    # 관리자 히어로 캐러셀(/api/hero) · 배포 동기화 가드(img_m) · 홈 블록 마커가 그대로 있어야 한다.
    assert 'id="mzHero"' in HOME and 'fetch("/api/hero"' in HOME
    assert "img_m" in HOME
    found = admin._homeblocks_found(HOME)
    assert {"space", "kfood", "journal"} <= set(found)
    # 블록 스팬은 서로 겹치지 않는다(재배치 시 마크업이 깨지지 않음).
    spans = sorted(found.values())
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))
    s, e = found["space"]
    chunk = HOME[s:e]
    assert chunk.count("<div") == chunk.count("</div>")
    assert 'id="floorView"' in chunk


def test_home_live_bar_replaces_static_ticker():
    # 날짜가 박힌 고정 티커 대신 /api/drops 기반 라이브 바 · 드롭 보드를 쓴다.
    assert 'class="ticker-track"' not in HOME
    assert 'id="mpLive"' in HOME and 'id="mpBoardRows"' in HOME
    assert "/api/drops?status=" in HOME
    assert "07.11 SAT" not in HOME


def test_default_blocks_wrap_space_without_collections(monkeypatch):
    monkeypatch.setattr(admin, "homeblocks_conf", lambda: {"blocks": [], "is_default": True})
    monkeypatch.setattr(admin, "_home_drops_html", lambda: '<section id="drops-home">D</section>')
    monkeypatch.setattr(admin, "_home_kpop_html", lambda: '<section id="kpop-home">K</section>')
    out = admin._homeblocks_apply(HOME, "/home")
    i_d, i_s, i_k = (out.find('<section id="drops-home">'), out.find('<div class="floor-sec" id="space">'),
                     out.find('<section id="kpop-home">'))
    assert -1 not in (i_d, i_s, i_k)
    assert i_d < i_s < i_k < out.find('<section id="kfood">') < out.find('<section id="journal"')
    # 멱등 — 다시 적용해도 중복 삽입되지 않는다.
    again = admin._homeblocks_apply(out, "/home")
    assert again.count('id="drops-home"') == 1 and again.count('id="kpop-home"') == 1


def test_default_blocks_noop_when_nothing_to_insert(monkeypatch):
    monkeypatch.setattr(admin, "homeblocks_conf", lambda: {"blocks": [], "is_default": True})
    monkeypatch.setattr(admin, "_home_drops_html", lambda: "")
    monkeypatch.setattr(admin, "_home_kpop_html", lambda: "")
    assert admin._homeblocks_apply(HOME, "/home") == HOME


def test_saved_block_order_still_applies(monkeypatch):
    conf = {"is_default": False, "blocks": [{"id": "journal", "on": True}, {"id": "space", "on": True},
                                            {"id": "kfood", "on": False}]}
    monkeypatch.setattr(admin, "homeblocks_conf", lambda: conf)
    monkeypatch.setattr(admin, "_home_drops_html", lambda: "")
    monkeypatch.setattr(admin, "_home_kpop_html", lambda: "")
    out = admin._homeblocks_apply(HOME, "/home")
    assert out.find('<section id="journal"') < out.find('id="space"')
    assert '<section id="kfood">' not in out


def test_new_korean_copy_is_translated():
    texts = set()
    body = HOME.split("<body>", 1)[1]
    body = re.sub(r"<script\b.*?</script>|<style\b.*?</style>", "", body, flags=re.S)
    for t in re.findall(r">([^<>]+)<", body):
        t = i18n.norm(t)
        if re.search(r"[가-힣]", t):
            texts.add(t)
    for lang in i18n.LANGS:
        d = json.loads((ROOT / "i18n" / ("%s.json" % lang)).read_text(encoding="utf-8"))
        d = {i18n.norm(k) for k in d}
        missing = sorted(t for t in texts if t not in d)
        assert not missing, (lang, missing)
