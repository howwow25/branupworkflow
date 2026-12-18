"""문 — 이 요청을 들여보내도 되나 (`access.py`).

대문의 `GET /api/auth/check?service=watcher` 에 묻는다. 가짜 대문이 쿠키 값마다
다른 답을 준다.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import access

pytestmark = pytest.mark.real_gate

ANSWERS = {
    "staff": (200, {"id": 3, "name": "최유미", "role": "BRANUP", "watcher_name": "최유미"}),
    "boss": (200, {"id": 1, "name": "관리자", "role": "ADMIN", "watcher_name": None}),
    "nope": (403, {"detail": "권한 없음"}),
    "boom": (500, {"detail": "고장"}),
}
CALLS = []


class _Portal(BaseHTTPRequestHandler):
    def do_GET(self):
        CALLS.append(self.path)
        tok = access.token(self.headers.get("Cookie"))
        code, body = ANSWERS.get(tok or "", (401, {"detail": "로그인 필요"}))
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


@pytest.fixture()
def portal(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Portal)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(access, "PORTAL_CHECK",
                        f"http://127.0.0.1:{srv.server_address[1]}/api/auth/check?service=watcher")
    access.clear_cache()
    CALLS.clear()
    yield srv
    srv.shutdown()
    srv.server_close()
    access.clear_cache()


def test_쿠키없으면_401_이고_대문에_묻지도_않는다(portal):
    assert access.check(None) == 401
    assert access.check("other=1") == 401
    assert CALLS == []


def test_통과하면_Principal(portal):
    p = access.check("branup_sso=staff")
    assert p == access.Principal(uid=3, name="최유미", role="BRANUP", watcher_name="최유미")
    assert p.admin is False
    assert access.check("branup_sso=boss").admin is True
    assert CALLS[0] == "/api/auth/check?service=watcher"


def test_대문이_모르는_쿠키는_401(portal):
    assert access.check("branup_sso=stranger") == 401


def test_명단에_없으면_403(portal):
    assert access.check("branup_sso=nope") == 403


def test_대문이_500_이면_PortalDown(portal):
    with pytest.raises(access.PortalDown):
        access.check("branup_sso=boom")


def test_대문이_꺼져_있으면_PortalDown(portal, monkeypatch):
    monkeypatch.setattr(access, "PORTAL_CHECK", "http://127.0.0.1:1/api/auth/check?service=watcher")
    monkeypatch.setattr(access, "TIMEOUT", 0.5)
    with pytest.raises(access.PortalDown):
        access.check("branup_sso=staff")


def test_답은_60초_캐시한다(portal):
    access.check("branup_sso=staff")
    access.check("branup_sso=staff")
    access.check("branup_sso=nope")
    access.check("branup_sso=nope")
    assert len(CALLS) == 2


def test_고장은_캐시하지_않는다(portal):
    for _ in range(2):
        with pytest.raises(access.PortalDown):
            access.check("branup_sso=boom")
    assert len(CALLS) == 2


def test_서비스_열쇠(monkeypatch):
    monkeypatch.setenv("BRANUP_SERVICE_KEY", "")
    assert access.service_ok("") is False
    assert access.service_ok(None) is False
    monkeypatch.setenv("BRANUP_SERVICE_KEY", "k-123")
    assert access.service_ok("k-123") is True
    assert access.service_ok("k-124") is False
    assert access.service_ok(None) is False


def test_서비스_열쇠는_요청마다_시스템_값을_읽는다(monkeypatch):
    """2026-12-18: 두 열쇠(시스템·포털 .env)가 같았는데도 401 이었다. 업무대시보드가
    **뜰 때의 환경**만 들고 있어서, 열쇠를 바꾸거나 열쇠 없는 창에서 띄우면 다시
    띄우기 전까지 영영 모른다. 시스템 값을 요청마다 읽으면 띄운 순서와 상관없다."""
    monkeypatch.setenv("BRANUP_SERVICE_KEY", "old")          # 뜰 때 들고 온 값
    monkeypatch.setattr(access, "machine_key", lambda: "new")  # 지금 시스템 값
    assert access.service_ok("new") is True
    assert access.service_ok("old") is False


def test_시스템_값이_없으면_환경변수를_쓴다(monkeypatch):
    monkeypatch.setattr(access, "machine_key", lambda: "")
    monkeypatch.setenv("BRANUP_SERVICE_KEY", "k-123")
    assert access.service_ok("k-123") is True


def test_시스템_값을_못_읽어도_올리지_않는다():
    assert access._registry_value("BRANUP_NO_SUCH_VALUE_8f3a") == ""


def test_다른_쿠키가_깨져_있어도_토큰을_찾는다():
    """SimpleCookie 는 못 읽는 쿠키를 만나면 그 뒤를 다 버린다 — 대문(Starlette)은 읽는다."""
    assert access.token('pref={"x":1}; branup_sso=abc') == "abc"
    assert access.token('a[b]=1; branup_sso=abc; c=d') == "abc"
    assert access.token('x="unbalanced; branup_sso=abc') == "abc"
    assert access.token("branup_sso=") is None
    assert access.token("other=1") is None
