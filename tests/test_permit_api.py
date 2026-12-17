"""고치는 길마다 규칙이 걸렸나 — 실제 HTTP 로.

문(`_gate`)을 열어 두지 않는다(`real_gate`). 가짜 대문이 쿠키마다 다른 사람을
돌려준다. 열린 문(conftest)은 모두를 관리자로 들여보내서 권한 버그를 가린다.
"""
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import access
import api_server
import db
import portal_login

pytestmark = pytest.mark.real_gate

PEOPLE = {
    "admin": {"id": 1, "name": "관리자", "role": "ADMIN", "watcher_name": "이상원"},
    "boss": {"id": 2, "name": "정경원", "role": "BRANUP", "watcher_name": "정경원"},
    "owner": {"id": 7, "name": "이향석", "role": "BRANUP", "watcher_name": "이향석"},
    "other": {"id": 3, "name": "최유미", "role": "BRANUP", "watcher_name": "최유미"},
    "nopair": {"id": 5, "name": "짝없음", "role": "BRANUP", "watcher_name": None},
}


class _Portal(BaseHTTPRequestHandler):
    def do_GET(self):
        who = PEOPLE.get(access.token(self.headers.get("Cookie")) or "")
        if not who:
            self.send_response(401)
            self.end_headers()
            return
        if self.path.startswith("/api/auth/check"):
            body = who
        elif self.path == "/api/auth/watcher-name":
            body = {"watcher_name": who["watcher_name"]}
        else:
            body = {"id": who["id"], "name": who["name"]}
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture()
def base(monkeypatch):
    portal = _serve(_Portal)
    root = f"http://127.0.0.1:{portal.server_address[1]}/api/auth"
    monkeypatch.setattr(access, "PORTAL_CHECK", root + "/check?service=watcher")
    monkeypatch.setattr(portal_login, "PORTAL_ME", root + "/me")
    monkeypatch.setattr(portal_login, "PORTAL_WATCHER", root + "/watcher-name")
    access.clear_cache()
    portal_login.clear_cache()
    monkeypatch.setattr(api_server.APIHandler, "_refresh_dashboard", lambda self: None)
    srv = _serve(api_server.APIHandler)
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    for s in (srv, portal):
        s.shutdown()
        s.server_close()
    access.clear_cache()
    portal_login.clear_cache()


def call(base, method, path, who, body=None):
    h = {"Cookie": f"branup_sso={who}"}
    data = None
    if method in ("POST", "PATCH"):
        data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.fixture()
def room():
    return db.upsert_room("permit-api-room", "web", "권한 API 시험")


@pytest.fixture()
def ordered(room):
    """정경원이 이향석에게 지시한 업무."""
    return db.create_task(room["id"], title="지시받은 일", assignee="이향석",
                          actor={"id": 2, "name": "정경원"})


@pytest.fixture()
def everyone(room):
    return db.create_task(room["id"], title="다 같이", assignee="모두",
                          actor={"id": 1, "name": "관리자"})


@pytest.fixture()
def unassigned(room):
    return db.create_task(room["id"], title="아직 아무도", assignee="미정",
                          actor={"id": 1, "name": "관리자"})


@pytest.fixture()
def project(room):
    return db.create_project(room["id"], "권한 프로젝트", assignees="이향석")


@pytest.mark.parametrize("who,want", [
    ("owner", 200), ("boss", 200), ("admin", 200), ("other", 403), ("nopair", 403)])
def test_업무_고치기(base, ordered, who, want):
    assert call(base, "PATCH", f"/api/tasks/{ordered['id']}", who, {"title": "새 제목"}) == want


@pytest.mark.parametrize("who,want", [("other", 403), ("nopair", 403), ("owner", 200)])
def test_업무_지우기(base, ordered, who, want):
    assert call(base, "DELETE", f"/api/tasks/{ordered['id']}", who) == want


@pytest.mark.parametrize("action", [
    "start", "complete", "dropzone", "report-cancel", "unstart", "uncomplete", "undropzone"])
def test_남의_업무는_진행도_못한다(base, ordered, action):
    assert call(base, "POST", f"/api/tasks/{ordered['id']}/{action}", "other") == 403


@pytest.mark.parametrize("path", [
    "related", "files", "series/stop", "series/rename-mode", "reopen-report"])
def test_남의_업무_딸린_것도_못한다(base, ordered, path):
    assert call(base, "POST", f"/api/tasks/{ordered['id']}/{path}", "other") == 403


def test_남의_연관업무_지우기도_못한다(base, ordered):
    assert call(base, "DELETE", f"/api/tasks/{ordered['id']}/related/1", "other") == 403


def test_모두_업무는_완료만(base, everyone):
    assert call(base, "PATCH", f"/api/tasks/{everyone['id']}", "other", {"title": "x"}) == 403
    assert call(base, "POST", f"/api/tasks/{everyone['id']}/complete", "other") == 200
    assert call(base, "POST", f"/api/tasks/{everyone['id']}/complete", "nopair") == 403


def test_미정_가져가기(base, unassigned):
    tid = unassigned["id"]
    assert call(base, "PATCH", f"/api/tasks/{tid}", "other", {"assignee": "이향석"}) == 403
    assert call(base, "PATCH", f"/api/tasks/{tid}", "other",
                {"assignee": "최유미", "title": "다른 제목"}) == 403
    # 화면은 저장할 때 칸을 통째로 보낸다 — 바뀐 것이 담당자뿐이면 가져가기다.
    assert call(base, "PATCH", f"/api/tasks/{tid}", "other",
                {"assignee": "최유미", "title": "아직 아무도"}) == 200
    assert db.get_task_by_id(tid)["assignee"] == "최유미"


def test_following_은_권한없으면_이후회차도_안바뀐다(base, room):
    s = db.create_series(room["id"], freq=next(iter(db.FREQS)), anchor_date="2026-12-01",
                         total_count=3, title="반복", assignee="이향석")
    one = db.create_task(room["id"], title="반복 1", assignee="이향석",
                         series_id=s["id"], series_seq=1, auto=True)
    two = db.create_task(room["id"], title="반복 2", assignee="이향석",
                         series_id=s["id"], series_seq=2, auto=True)
    assert call(base, "PATCH", f"/api/tasks/{one['id']}?scope=following", "other",
                {"title": "바꿈", "scope": "following"}) == 403
    assert db.get_task_by_id(two["id"])["title"] == "반복 2"


def test_새_업무는_누구나(base):
    assert call(base, "POST", "/api/tasks", "other", {"title": "내가 만든 일",
                                                       "assignee": "이향석"}) == 200


@pytest.mark.parametrize("who,want", [("owner", 200), ("admin", 200), ("other", 403)])
def test_프로젝트_고치기(base, project, who, want):
    assert call(base, "PATCH", f"/api/projects/{project['id']}", who,
                {"description": "설명"}) == want


def test_빈_editor_로_프로젝트_상태를_못바꾼다(base, project):
    assert call(base, "PATCH", f"/api/projects/{project['id']}", "other",
                {"status": "완료", "_editor": ""}) == 403


@pytest.mark.parametrize("path", ["files", "dropzone", "undropzone"])
def test_남의_프로젝트_딸린_것(base, project, path):
    assert call(base, "POST", f"/api/projects/{project['id']}/{path}", "other") == 403


def test_남의_프로젝트_지우기(base, project):
    assert call(base, "DELETE", f"/api/projects/{project['id']}", "other") == 403


def test_방과_에이전트는_관리자만(base):
    assert call(base, "POST", "/api/rooms", "other", {"chat_id": "x"}) == 403
    assert call(base, "POST", "/api/agent", "other", {"text": ""}) == 403
    assert call(base, "POST", "/api/agent", "admin", {"text": ""}) == 200


def test_남의_주간보고는_못_받는다(base):
    assert call(base, "GET", "/api/weekly-report?assignee=%EC%9D%B4%ED%96%A5%EC%84%9D",
                "other") == 403


def test_표에_없는_쓰기_길은_관리자만(base):
    assert call(base, "POST", "/api/nothing-here", "other") == 403
    assert call(base, "POST", "/api/nothing-here", "admin") == 404


@pytest.mark.parametrize("who,want", [
    ("admin", {"edit": True, "progress": True, "claim": False}),
    ("boss", {"edit": True, "progress": True, "claim": False}),     # 지시한 사람
    ("owner", {"edit": True, "progress": True, "claim": False}),
    ("other", {"edit": False, "progress": False, "claim": False}),
    ("nopair", {"edit": False, "progress": False, "claim": False}),
])
def test_업무_상세에_can_이_붙는다(base, ordered, who, want):
    req = urllib.request.Request(base + f"/api/tasks/{ordered['id']}",
                                 headers={"Cookie": f"branup_sso={who}"})
    with urllib.request.urlopen(req) as r:
        assert json.loads(r.read())["can"] == want


@pytest.mark.parametrize("fixture,who,want", [
    ("everyone", "other", {"edit": False, "progress": True, "claim": False}),
    ("unassigned", "other", {"edit": False, "progress": False, "claim": True}),
    ("unassigned", "nopair", {"edit": False, "progress": False, "claim": False}),
])
def test_모두_미정_업무의_can(base, request, fixture, who, want):
    task = request.getfixturevalue(fixture)
    req = urllib.request.Request(base + f"/api/tasks/{task['id']}",
                                 headers={"Cookie": f"branup_sso={who}"})
    with urllib.request.urlopen(req) as r:
        assert json.loads(r.read())["can"] == want


# ── 최종 검토 뒤 고친 것 (2026-12-17) ─────────────────────────

def test_가져가기에_이후_모두를_붙여_남의_회차를_못_가져간다(base, room):
    """미정 회차를 가져가며 scope=following 을 붙이면 이후 회차(남의 것)까지 내 것이 됐다."""
    first = db.create_task(room["id"], title="반복", assignee="미정",
                           actor={"id": 1, "name": "관리자"})
    assert call(base, "PATCH", f"/api/tasks/{first['id']}", "other",
                {"assignee": "최유미", "scope": "following"}) == 403
    assert call(base, "PATCH", f"/api/tasks/{first['id']}", "other",
                {"assignee": "최유미", "scope": "this"}) == 200


@pytest.mark.parametrize("who,name,want", [
    ("other", "이향석_2026-W45.md", 403),
    ("owner", "이향석_2026-W45.md", 200),
    ("owner", "전체_2026-W45.md", 403),
    ("admin", "전체_2026-W45.md", 200),
    ("nopair", "이향석_2026-W45.md", 403),
])
def test_리포트_파일도_본인_것만(base, who, name, want):
    """/api/weekly-report 만 막고 /api/reports/<이름>.md 는 누구나 내려받았다."""
    from pathlib import Path
    reports = Path(api_server.DATA_DIR) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / name).write_text("# r", encoding="utf-8")
    from urllib.parse import quote
    assert call(base, "GET", "/api/reports/" + quote(name), who) == want
