"""포털에 「이 사람의 업무대시보드 이름」을 묻는다 (`portal_login.watcher_name`).

승인·반려의 본인 확인에만 쓴다. 포털이 모르면(404 — 아직 배포 전, 연결 실패)
None 이고, 그러면 포털 이름으로 비교한다(stage_flow.may_decide).
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import portal_login

GOOD = "good"


class _Portal(BaseHTTPRequestHandler):
    mode = "ok"

    def do_GET(self):
        tok = portal_login.token(self.headers.get("Cookie"))
        if self.path != "/api/auth/watcher-name" or self.mode == "404":
            self.send_response(404)
            self.end_headers()
            return
        if tok != GOOD:
            self.send_response(401)
            self.end_headers()
            return
        body = json.dumps({"watcher_name": "정경원"}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture()
def portal(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Portal)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(portal_login, "PORTAL_WATCHER",
                        f"http://127.0.0.1:{srv.server_address[1]}/api/auth/watcher-name")
    _Portal.mode = "ok"
    yield _Portal
    srv.shutdown()
    srv.server_close()


def test_짝_이름(portal):
    assert portal_login.watcher_name(f"branup_sso={GOOD}") == "정경원"


def test_로그인_아님(portal):
    assert portal_login.watcher_name("branup_sso=bad") is None


def test_쿠키_없음(portal):
    assert portal_login.watcher_name(None) is None


def test_포털이_아직_모른다(portal):
    portal.mode = "404"
    assert portal_login.watcher_name(f"branup_sso={GOOD}") is None


def test_포털이_꺼졌다(monkeypatch):
    monkeypatch.setattr(portal_login, "PORTAL_WATCHER", "http://127.0.0.1:9/x")
    assert portal_login.watcher_name(f"branup_sso={GOOD}") is None


def test_기본_주소는_me_옆():
    assert portal_login.PORTAL_WATCHER.endswith("/api/auth/watcher-name")
