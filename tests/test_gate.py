"""모든 요청 앞의 문 (`api_server.APIHandler._gate`).

**빠짐없이** 가 요점이다. 이 앱의 모든 길을 표로 적어 두고, 로그인 없이·명단
없이·대문 고장일 때 하나도 통과하지 않는지 본다. 새 길을 더하면 이 표에도
더한다 — 문은 길마다 거는 것이 아니라 맨 앞에 하나라서 더하지 않아도 막히지만,
표에 있어야 「막힌다」를 시험이 증명한다.
"""
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import access
import api_server

pytestmark = pytest.mark.real_gate

ANSWERS = {
    "staff": (200, {"id": 3, "name": "최유미", "role": "BRANUP", "watcher_name": "최유미"}),
    "nope": (403, {"detail": "권한 없음"}),
    "boom": (500, {"detail": "고장"}),
}

PAGES = ["/", "/index.html", "/dashboard.html"]
ROUTES = [("GET", p) for p in PAGES] + [
    ("GET", "/api/me"),
    ("GET", "/api/projects"),
    ("GET", "/api/projects/x/tasks"),
    ("GET", "/api/task-events"),
    ("GET", "/api/tasks/list"),
    ("GET", "/api/tasks/completed"),
    ("GET", "/api/series/preview?freq=weekly&anchor=2026-12-17"),
    ("GET", "/api/weekly-report?assignee=x"),
    ("GET", "/api/reports/a.md"),
    ("GET", "/api/rooms/x"),
    ("GET", "/api/rooms/x/tasks"),
    ("GET", "/api/projects/x"),
    ("GET", "/api/tasks/x/card"),
    ("GET", "/api/tasks/x/files"),
    ("GET", "/api/projects/x/files"),
    ("GET", "/api/files/x"),
    ("GET", "/api/tasks/x"),
    ("GET", "/api/없는길"),
    ("POST", "/api/agent"),
    ("POST", "/api/projects"),
    ("POST", "/api/projects/x/tasks"),
    ("POST", "/api/tasks"),
    ("POST", "/api/rooms"),
    ("POST", "/api/tasks/x/series/stop"),
    ("POST", "/api/tasks/x/series/rename-mode"),
    ("POST", "/api/tasks/x/related"),
    ("POST", "/api/tasks/x/files"),
    ("POST", "/api/projects/x/files"),
    ("POST", "/api/projects/x/dropzone"),
    ("POST", "/api/projects/x/undropzone"),
] + [("POST", f"/api/tasks/x/{a}") for a in (
    "start", "unstart", "report", "approve", "reject", "report-cancel",
    "reopen-report", "complete", "uncomplete", "dropzone", "undropzone")] + [
    ("PATCH", "/api/tasks/x"),
    ("PATCH", "/api/projects/x"),
    ("DELETE", "/api/tasks/x"),
    ("DELETE", "/api/projects/x"),
    ("DELETE", "/api/tasks/x/related/1"),
    ("DELETE", "/api/files/x"),
]


class _Portal(BaseHTTPRequestHandler):
    def do_GET(self):
        code, body = ANSWERS.get(access.token(self.headers.get("Cookie")) or "",
                                 (401, {"detail": "로그인 필요"}))
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_open = urllib.request.build_opener(_NoRedirect).open


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture()
def base(monkeypatch):
    portal = _serve(_Portal)
    monkeypatch.setattr(access, "PORTAL_CHECK",
                        f"http://127.0.0.1:{portal.server_address[1]}/api/auth/check?service=watcher")
    access.clear_cache()
    monkeypatch.setattr(api_server.APIHandler, "_refresh_dashboard", lambda self: None)
    srv = _serve(api_server.APIHandler)
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    for s in (srv, portal):
        s.shutdown()
        s.server_close()
    access.clear_cache()


def _call(base, method, path, who=None, headers=None):
    h = dict(headers or {})
    if who:
        h["Cookie"] = f"branup_sso={who}"
    data = b"{}" if method in ("POST", "PATCH") else None
    if data:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(base + urllib.parse.quote(path, safe="/?=&"),
                                 method=method, data=data, headers=h)
    try:
        with _open(req) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


@pytest.mark.parametrize("method,path", ROUTES)
def test_쿠키없이는_어느_길도_못_간다(base, method, path):
    code, headers, _ = _call(base, method, path)
    if path in PAGES:
        assert code == 302
    else:
        assert code == 401


@pytest.mark.parametrize("method,path", ROUTES)
def test_명단에_없으면_어느_길도_403(base, method, path):
    code, _, _ = _call(base, method, path, who="nope")
    assert code == 403


@pytest.mark.parametrize("method,path", [("GET", "/"), ("GET", "/api/projects"),
                                         ("POST", "/api/tasks")])
def test_대문이_고장이면_503(base, method, path):
    code, _, _ = _call(base, method, path, who="boom")
    assert code == 503


def test_화면은_로그인으로_보내고_돌아올_자리를_붙인다(base):
    code, headers, _ = _call(base, "GET", "/")
    assert code == 302
    assert headers["Location"] == "/branup/portal/login?next=%2Fbranup%2Fbranup-watcher2%2F"


def test_명단에_없으면_화면은_한국어_안내(base):
    code, headers, body = _call(base, "GET", "/", who="nope")
    assert code == 403
    assert headers["Content-Type"].startswith("text/html")
    assert "권한이 없습니다" in body.decode("utf-8")


def test_통과하면_api_me(base):
    code, _, body = _call(base, "GET", "/api/me", who="staff")
    assert code == 200
    assert json.loads(body) == {"uid": 3, "name": "최유미", "role": "BRANUP",
                                "admin": False, "watcher_name": "최유미"}


def test_서비스_열쇠는_두_길만(base, monkeypatch):
    monkeypatch.setenv("BRANUP_SERVICE_KEY", "k-123")
    key = {"X-Branup-Service-Key": "k-123"}
    assert _call(base, "GET", "/api/tasks/list", headers=key)[0] == 200
    assert _call(base, "GET", "/api/task-events", headers=key)[0] == 200
    assert _call(base, "GET", "/api/projects", headers=key)[0] == 401
    assert _call(base, "POST", "/api/tasks", headers=key)[0] == 401
    assert _call(base, "GET", "/api/tasks/list",
                 headers={"X-Branup-Service-Key": "wrong"})[0] == 401


def test_서비스_열쇠는_아파치를_거쳐_오면_안_통한다(base, monkeypatch):
    """대문은 127.0.0.1:8801 로 **바로** 부른다. 아파치(바깥)를 거친 요청에는
    `X-Forwarded-For` 가 붙고, 손님은 그것을 지울 수 없다. 열쇠가 새어 나가도
    바깥에서 업무 목록을 받아 갈 수 없게 한다 (2026-12-18: 열쇠 값이 대화
    기록에 찍혔다)."""
    monkeypatch.setenv("BRANUP_SERVICE_KEY", "k-123")
    via_apache = {"X-Branup-Service-Key": "k-123", "X-Forwarded-For": "1.2.3.4"}
    assert _call(base, "GET", "/api/tasks/list", headers=via_apache)[0] == 401
    assert _call(base, "GET", "/api/task-events", headers=via_apache)[0] == 401


def test_CORS_별표가_없다(base):
    _, headers, _ = _call(base, "GET", "/api/projects", who="staff")
    assert "Access-Control-Allow-Origin" not in headers
    req = urllib.request.Request(base + "/api/projects", method="OPTIONS")
    with _open(req) as r:
        assert r.status == 204
        assert "Access-Control-Allow-Origin" not in dict(r.headers)
