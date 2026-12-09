"""단계 API — 화면이 누르는 길을 실제 HTTP 로 부른다.

가짜 포털이 쿠키마다 다른 사람을 돌려준다. 승인·반려는 **대상 본인만**,
로그인을 모르면 막는다.
"""
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import api_server
import db
import portal_login

PEOPLE = {
    "owner": ({"id": 7, "name": "이향석"}, "이향석"),
    "boss": ({"id": 1, "name": "정경원"}, "정경원"),
    "other": ({"id": 3, "name": "최유미"}, "최유미"),
}


class _Portal(BaseHTTPRequestHandler):
    def do_GET(self):
        who = PEOPLE.get(portal_login.token(self.headers.get("Cookie")) or "")
        if not who:
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/api/auth/me":
            body = who[0]
        elif self.path == "/api/auth/watcher-name":
            body = {"watcher_name": who[1]}
        else:
            self.send_response(404)
            self.end_headers()
            return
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
    monkeypatch.setattr(portal_login, "PORTAL_ME", root + "/me")
    monkeypatch.setattr(portal_login, "PORTAL_WATCHER", root + "/watcher-name")
    portal_login.clear_cache()
    monkeypatch.setattr(api_server.APIHandler, "_refresh_dashboard",
                        lambda self: None)
    srv = _serve(api_server.APIHandler)
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    for s in (srv, portal):
        s.shutdown()
        s.server_close()
    portal_login.clear_cache()


@pytest.fixture()
def task():
    room = db.upsert_room("stage-api-room", "web", "단계 API 시험")
    return db.create_task(room["id"], title="API 업무", assignee="이향석")


def _post(base, path, body=None, who="owner"):
    headers = {"Content-Type": "application/json"}
    if who:
        headers["Cookie"] = f"branup_sso={who}"
    req = urllib.request.Request(
        base + path, method="POST",
        data=json.dumps(body or {}, ensure_ascii=False).encode("utf-8"),
        headers=headers)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _kinds(t):
    return [e["event_type"] for e in db.get_task_events(t["id"])]


def test_시작에서_승인까지(base, task):
    tid = task["id"]
    code, out = _post(base, f"/api/tasks/{tid}/start")
    assert code == 200 and out["stage"] == "진행중"
    code, out = _post(base, f"/api/tasks/{tid}/report",
                      {"to": "정경원", "note": "확인 부탁"})
    assert code == 200 and out["stage"] == "보고결정" and out["report_to"] == "정경원"
    code, out = _post(base, f"/api/tasks/{tid}/approve", {"note": "OK"}, who="boss")
    assert code == 200 and out["status"] == "완료"


def test_대상이_아니면_승인할_수_없다(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    code, out = _post(base, f"/api/tasks/{tid}/approve", {}, who="other")
    assert code == 403 and "대상" in out["error"]
    code, _ = _post(base, f"/api/tasks/{tid}/approve", {}, who="owner")
    assert code == 403
    assert db.get_task_by_id(tid)["stage"] == "보고결정"


def test_로그인을_모르면_반려할_수_없다(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    code, _ = _post(base, f"/api/tasks/{tid}/reject", {"reason": "x"}, who=None)
    assert code == 403


def test_반려는_사유가_있어야(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    code, _ = _post(base, f"/api/tasks/{tid}/reject", {"reason": " "}, who="boss")
    assert code == 400
    code, out = _post(base, f"/api/tasks/{tid}/reject", {"reason": "다시"}, who="boss")
    assert code == 200 and out["stage"] == "진행중"


def test_되돌리기와_요청_취소(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/start")
    code, out = _post(base, f"/api/tasks/{tid}/unstart")
    assert code == 200 and out["stage"] == "대기"
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    code, out = _post(base, f"/api/tasks/{tid}/report-cancel")
    assert code == 200 and out["stage"] == "진행중"


def test_틀린_요청은_400(base, task):
    code, out = _post(base, f"/api/tasks/{task['id']}/report", {"to": "이향석"})
    assert code == 400 and out["error"]
    code, _ = _post(base, f"/api/tasks/{task['id']}/unstart")
    assert code == 400


def test_없는_업무는_404(base):
    assert _post(base, "/api/tasks/missing-id/start")[0] == 404


def test_보고결정_중_완료하면_요청이_취소된다(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    code, out = _post(base, f"/api/tasks/{tid}/complete")
    assert code == 200 and out["status"] == "완료" and out["report_to"] is None
    assert "보고 취소" in _kinds(task)


def test_명령창_완료도_요청을_취소한다(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    _post(base, "/api/agent", {"text": f"{task['display_num']}번 완료"})
    assert db.get_task_by_id(tid)["status"] == "완료"
    assert "보고 취소" in _kinds(task)


def test_목록에_단계가_실린다(base, task):
    with urllib.request.urlopen(base + "/api/tasks/list") as r:
        rows = json.loads(r.read().decode("utf-8"))
    mine = [t for t in rows if t["id"] == task["id"]][0]
    assert "stage" in mine and "report_to" in mine


def test_짝을_확인할_수_없으면_승인을_막는다(base, task, monkeypatch):
    """포털 /me 는 캐시로 알지만 /watcher-name 이 고장 — 이름이 같아도 403."""
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})

    def boom(_cookie):
        raise portal_login.PortalUnavailable("down")
    monkeypatch.setattr(portal_login, "watcher_name", boom)
    code, out = _post(base, f"/api/tasks/{tid}/approve", {}, who="boss")
    assert code == 403 and "포털" in out["error"]
    assert db.get_task_by_id(tid)["stage"] == "보고결정"


def _get(base, path):
    with urllib.request.urlopen(base + path) as r:
        return json.loads(r.read().decode("utf-8"))


def test_반려_사유가_업무_상세에_보인다(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원", "note": "봐 주세요"})
    _post(base, f"/api/tasks/{tid}/reject", {"reason": "숫자 다시"}, who="boss")
    log = _get(base, f"/api/tasks/{tid}")["stage_log"]
    assert [e["type"] for e in log] == ["보고 반려", "보고 요청"]   # 최근 것 먼저
    assert log[0]["reason"] == "숫자 다시" and log[0]["by"] == "정경원"
    assert log[1]["to"] == "정경원" and log[1]["note"] == "봐 주세요"


def test_완료에서_보고결정으로_되돌리는_길(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    _post(base, f"/api/tasks/{tid}/approve", {}, who="boss")
    code, _ = _post(base, f"/api/tasks/{tid}/reopen-report", {})
    assert code == 400
    code, out = _post(base, f"/api/tasks/{tid}/reopen-report", {"to": "정경원"})
    assert code == 200 and out["status"] == "진행중" and out["stage"] == "보고결정"


def _get_json(base, path):
    try:
        with urllib.request.urlopen(base + path) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_카드_한_장을_돌려준다(base, task):
    """카드를 옮길 때 페이지를 통째로 다시 받지 않고 이 한 장만 받아 바꿔 끼운다."""
    tid = task["id"]
    code, out = _get_json(base, f"/api/tasks/{tid}/card")
    assert code == 200 and out["column"] == "waiting"
    assert 'data-task-id="' + tid + '"' in out["html"] and "API 업무" in out["html"]
    assert "'start')" in out["html"]
    assert out["task"]["id"] == tid and "stage_log" in out["task"]

    _post(base, f"/api/tasks/{tid}/start")
    assert _get_json(base, f"/api/tasks/{tid}/card")[1]["column"] == "doing"
    _post(base, f"/api/tasks/{tid}/report", {"to": "정경원"})
    out = _get_json(base, f"/api/tasks/{tid}/card")[1]
    assert out["column"] == "report" and 'data-report-to="정경원"' in out["html"]
    _post(base, f"/api/tasks/{tid}/approve", {}, who="boss")
    out = _get_json(base, f"/api/tasks/{tid}/card")[1]
    assert out["column"] == "done7" and "'reopen-report')" in out["html"]


def test_드랍존_카드와_없는_업무(base, task):
    tid = task["id"]
    _post(base, f"/api/tasks/{tid}/dropzone")
    assert _get_json(base, f"/api/tasks/{tid}/card")[1]["column"] == "dropzone"
    assert _get_json(base, "/api/tasks/no-such-id/card")[0] == 404


def test_완료_취소는_진행중_칸으로(base, task):
    tid = task["id"]
    db.update_task(tid, status="완료", closed_at=db.now_iso())   # 대기에서 바로 완료
    code, out = _post(base, f"/api/tasks/{tid}/uncomplete")
    assert code == 200 and out["status"] == "진행중"
    assert _get_json(base, f"/api/tasks/{tid}/card")[1]["column"] == "doing"
