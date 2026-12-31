#!/usr/bin/env python3
"""
브랜업 대시보드용 간단한 REST API 서버
표준 라이브러리만 사용. http.server 기반.

엔드포인트:
  GET   /api/tasks/<id>           → task 상세 JSON
  PATCH  /api/tasks/<id>          → task 필드 업데이트 (JSON body)
  DELETE /api/tasks/<id>          → task 삭제
  POST   /api/tasks/<id>/complete → task 완료 처리
  POST   /api/tasks/<id>/dropzone   → task 드랍존(연기) 처리, status='보류'
  POST   /api/tasks/<id>/undropzone → task 드랍존 해제, status='진행중'
  POST   /api/tasks/<id>/series/stop → 반복 중단 ({"delete_future": bool})
  POST   /api/tasks/<id>/series/rename-mode → 이름 자동 변경 ({"on": bool})
  GET    /api/series/preview      → 회차의 날짜·제목 미리보기
  POST   /api/agent               → 자연어 에이전트 명령어 처리

단계(watcher2, stage_flow.py) — 모두 POST, 결과는 고친 업무 JSON:
  /api/tasks/<id>/start          → 대기 → 진행중 (started_at 기록)
  /api/tasks/<id>/unstart        → 진행중 → 대기 (잘못 누른 것 되돌리기)
  /api/tasks/<id>/report         → 보고/결정 요청 ({"to": 이름, "note"})
  /api/tasks/<id>/approve        → 승인 → 완료 ({"note"}) — 대상 본인만, 아니면 403
  /api/tasks/<id>/reject         → 반려 → 진행중 ({"reason"} 필수) — 대상 본인만
  /api/tasks/<id>/report-cancel  → 요청 취소 → 진행중
  /api/tasks/<id>/reopen-report  → 완료 → 보고/결정 ({"to", "note"}) — 완료 취소 후 다시 요청
  GET /api/tasks/<id>/card       → {"task", "column", "html"} — 카드 한 장(화면이 제자리에서 옮김)
  잘못된 요청(대상이 담당자·퇴사자 등)은 400.

두 번째 인스턴스(BRANUP_ROLE=secondary, role.py):
  반복 회차를 만들지 않고, /api/agent 는 403(주간리포트는 만든다). 고칠 때마다
  기존 화면도 다시 굽고, 60초마다 DB 가 바뀌었는지 보고 자기 화면을 굽는다.

반복 업무(docs/adr/0001):
  POST /api/tasks 에 `recurrence` 가 있으면 시리즈를 만들고 창을 채운다.
  PATCH /api/tasks/<id> 에 `scope: "following"` 이면 이후 회차까지 고친다.
  창 보충은 GET /api/tasks/list 가 부른다 — 이 앱엔 스케줄러가 없다.
  `recurrence.auto_rename` 이면 제목의 기간 표시를 회차마다 고친다
  ("10월 3주" → "10월 4주"). 그 정규식은 recurrence.py 에만 있다 —
  화면은 /api/series/preview 로 물어본다.
"""
import json
import os
import sys
import re
import threading
from pathlib import Path
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import date
from urllib.parse import urlparse, unquote, quote, parse_qs

DATA_DIR = os.environ.get("BRANUP_DATA_DIR",
    str(Path(__file__).parent.parent / "data"))

sys.path.insert(0, str(Path(__file__).parent))
from db import (get_conn, get_task_by_id, update_task, now_iso,
                get_active_tasks, get_completed_tasks,
                create_task, get_room_by_chat_id, upsert_room,
                get_task_by_display_num,
                get_projects, get_project_by_id, create_project,
                update_project, delete_project, get_tasks_by_project,
                add_file, get_files_by_task, get_files_by_project,
                get_file_by_id, get_file_path, delete_file,
                get_file_size_sum,
                create_series, get_series, get_series_tasks, stop_series,
                apply_series_following, backfill_series, today_kst,
                set_series_auto_rename, delete_task_following,
                delete_task, events_since, add_event, task_creator_uid)
from recurrence import FREQS, WINDOW, first_open_seq, nth_due, relabel
from roster import ROSTER, RESIGNED
import access
import permit
import portal_login
import role
import stage_flow


PORT = int(os.environ.get("BRANUP_API_PORT", "8800"))

#: 브라우저에서 바로 열어도 되는 첨부. **그림만** — SVG 는 스크립트를 품을 수
#: 있어서 뺀다.
#: 사람이 여는 화면의 공개 주소. 로그인하고 돌아올 자리다. API 주소에서 센다 —
#: `BRANUP_API_BASE` 는 env-defaults.ps1 이 인스턴스마다 정한다.
PUBLIC_BASE = (os.environ.get("BRANUP_API_BASE", "/branup/branup-watcher2/api")
               .rstrip("/").rsplit("/api", 1)[0] + "/")

INLINE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

# 굽기 프로세스 겹침 방지 (_refresh_dashboard)
_BAKE_LOCK = threading.Lock()
_BAKING = []
_PEER_BAKING = []
_STAGE_ACTIONS = ("start", "unstart", "report", "approve", "reject",
                  "report-cancel", "reopen-report")    # 짝(기존 서비스) 화면 굽기. 따로 세야 내 굽기가 밀리지 않는다


def _spawn_bake(running: list, cmd: list, env: dict) -> None:
    """굽기 한 벌. 변경 하나에 프로세스 하나를 띄운다. 연달아 바뀌면 프로세스가
    그만큼 쌓여 같은 DB 를 함께 읽느라 서로를 느리게 만든다 — 이미 굽고 있으면
    건너뛴다. 어차피 나중에 굽는 쪽이 최신 DB 를 읽는다."""
    import subprocess
    with _BAKE_LOCK:
        alive = [p for p in running if p.poll() is None]
        running[:] = alive
        if alive:
            # 굽는 중이면 그 굽기는 이미 DB 를 읽었다 — 지금 변경이 빠진다.
            # 끝나면 **한 번 더** 굽는다(여러 번 와도 한 번).
            key = id(running)
            if key not in _BAKE_AGAIN:
                _BAKE_AGAIN.add(key)
                threading.Thread(target=_bake_after, args=(running, alive[-1], cmd, env),
                                 daemon=True).start()
            return
    try:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        with _BAKE_LOCK:
            running.append(proc)
    except Exception as e:
        # 굽기는 덤이다 — 실패해도 저장은 끝났다. 로그(api-날짜.err)에만 남긴다.
        print(f"[refresh] 화면 굽기를 띄우지 못함: {e}", file=sys.stderr)


_BAKE_AGAIN: set = set()


def _bake_after(running: list, proc, cmd: list, env: dict) -> None:
    try:
        proc.wait()
    except Exception:
        pass
    with _BAKE_LOCK:
        _BAKE_AGAIN.discard(id(running))
    _spawn_bake(running, cmd, env)


def refresh_pages() -> None:
    _spawn_bake(
        _BAKING,
        [sys.executable, str(Path(__file__).parent / "dashboard_html.py")],
        {**os.environ, "BRANUP_DATA_DIR": DATA_DIR,
         "BRANUP_API_PORT": str(PORT),
         "BRANUP_API_BASE": os.environ.get("BRANUP_API_BASE", ""),
         # 굽기는 읽기만 한다. 반복 보충은 이 서버가 한다 —
         # 두 프로세스가 같은 DB 에 쓰면 잠금으로 부딪친다.
         "BRANUP_SKIP_BACKFILL": "1"})
    peer = role.peer_bake_command()
    if peer:
        _spawn_bake(_PEER_BAKING, *peer)


def watch_for_changes(interval: float = 60.0) -> None:
    """watcher2 전용. 기존 서비스가 바꾼 것을 알아채 내 화면을 다시 굽는다.

    기존 코드는 고칠 수 없으므로 알려 주지 않는다. 지문(role.db_fingerprint)이
    바뀌면 굽는다 — 내가 바꾼 것도 걸리지만 한 번 더 구울 뿐이다.
    """
    import time
    last = None
    while True:
        try:
            fp = role.db_fingerprint(get_conn())
            if last is not None and fp != last:
                refresh_pages()
            last = fp
        except Exception as e:
            print(f"[watch] DB 확인 실패: {e}", file=sys.stderr)
        time.sleep(interval)


def parse_text(text):
    """자연어 텍스트에서 제목/담당/마감/내용 추출"""
    title, assignee, due, priority, content = None, None, None, None, None

    # 내용 추출 (제일 먼저 — 줄바꿈 포함할 수 있으므로)
    m = re.search(r'내용\s*[:：]\s*(.+?)(?:\n(?:제목|담당|마감|우선|피드백)\s*[:：]|$)', text, re.IGNORECASE | re.DOTALL)
    if m:
        content = m.group(1).strip()

    # 제목 추출
    m = re.search(r'제목\s*[:：]\s*(.+?)(?:\n|담당|마감|우선|내용|$)', text, re.IGNORECASE)
    if m:
        title = m.group(1).strip()

    # 담당자 추출
    m = re.search(r'담당(?:자)?\s*[:：]\s*(.+?)(?:\n|마감|제목|우선|내용|$)', text, re.IGNORECASE)
    if m:
        assignee = m.group(1).strip()

    # 우선순위 추출
    m = re.search(r'우선(?:순위)?\s*[:：]\s*(긴급|높음|중간|낮음)', text, re.IGNORECASE)
    if m:
        priority = m.group(1)

    # 마감 추출 및 날짜 변환
    m = re.search(r'마감\s*[:：]\s*(.+?)(?:\n|제목|담당|내용|$)', text, re.IGNORECASE)
    if m:
        raw_due = m.group(1).strip()
        if re.match(r'\d{4}-\d{2}-\d{2}', raw_due):
            due = raw_due[:10]
        else:
            dm = re.search(r'(\d{1,2})[/.](\d{1,2})', raw_due)
            if dm:
                from datetime import datetime, timezone, timedelta
                month, day = int(dm.group(1)), int(dm.group(2))
                year = datetime.now(timezone(timedelta(hours=9))).year
                try:
                    due = f"{year}-{month:02d}-{day:02d}"
                except Exception:
                    due = None

    # 제목이 없으면 첫 줄 사용
    if not title:
        lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
        for line in lines:
            if not re.match(r'(업무지시|담당|마감|제목)', line):
                title = line[:50]
                break
        if not title and lines:
            title = lines[0][:50]

    return title, assignee, due, priority, content


class APIHandler(BaseHTTPRequestHandler):
    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _cors_headers(self):
        """다른 출처에 열어 주지 않는다 (2026-12-17).

        전에는 `Access-Control-Allow-Origin: *` 였다. 화면과 API 는 같은 출처
        (`toffer.co.kr/branup/branup-watcher2/`)라 CORS 가 필요 없고, 열어 두면 남의
        사이트의 스크립트가 이 API 를 읽을 길이 생긴다. 부르는 자리가 많아 함수는
        남겨 둔다.
        """

    def _refresh_dashboard(self):
        """DB 변경 후 대시보드 HTML 재생성 (dashboard_html.py가 index.html도 함께 생성)

        watcher2(secondary)면 기존 서비스의 화면도 기존 설정으로 굽는다 — 기존
        화면은 구워 둔 정적 파일이라 이쪽에서 바꾼 것이 안 보인다(role.py).
        """
        refresh_pages()

    def _parse_body(self):
        """몸통은 **한 번만** 읽힌다(소켓). 권한 판단(`_authorize`)과 처리기가 같은
        몸통을 보도록 읽은 것을 들고 있는다."""
        if hasattr(self, "_body_cache"):
            return self._body_cache
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            self._body_cache = {}
            return self._body_cache
        raw = self.rfile.read(length)
        self._body_cache = json.loads(raw.decode("utf-8"))
        return self._body_cache

    def _extract_task_id(self):
        parsed = urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "tasks":
            task_id = parts[2]
            return task_id, parts[3] if len(parts) > 3 else None
        return None, None

    # ── 문 (2026-12-17, access.py) ─────────────────────────────
    #
    # 모든 요청이 **길을 고르기 전에** 여기를 지난다. 길마다 거는 것이 아니라
    # 맨 앞에 하나라서, 길을 새로 더해도 막히지 않은 길이 생기지 않는다.

    #: 쿠키 없이 대문 서버가 열쇠로 읽는 길. **이 둘뿐이다** (portal core/watcher.py).
    SERVICE_PATHS = frozenset({"/api/tasks/list", "/api/task-events"})
    PAGE_PATHS = frozenset({"/", "/index.html", "/dashboard.html"})

    def _gate(self, method: str) -> bool:
        """들여보내면 True(그리고 `self.who`), 막았으면 응답을 보내고 False."""
        self.who = None
        path = urlparse(self.path).path
        page = method == "GET" and path in self.PAGE_PATHS
        # 열쇠는 대문이 127.0.0.1 로 **바로** 부를 때만 통한다. 아파치를 거친
        # 요청에는 `X-Forwarded-For` 가 붙고 손님은 그것을 지울 수 없다 — 열쇠가
        # 새어도 바깥에서 업무 목록을 받아 가지 못한다.
        if (method == "GET" and path in self.SERVICE_PATHS
                and not self.headers.get("X-Forwarded-For")
                and access.service_ok(self.headers.get("X-Branup-Service-Key"))):
            return True
        try:
            ans = access.check(self.headers.get("Cookie"))
        except access.PortalDown:
            self._deny(page, 503, "로그인을 확인하지 못했습니다 — 잠시 뒤 다시 열어 주세요")
            return False
        if isinstance(ans, access.Principal):
            self.who = ans
            return True
        if ans == 401 and page:
            self.send_response(302)
            self.send_header("Location", f"{access.LOGIN_URL}?next={quote(PUBLIC_BASE, safe='')}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        if ans == 401:
            self._deny(False, 401, "로그인이 필요합니다")
        else:
            self._deny(page, 403, "이 서비스를 쓸 권한이 없습니다. 관리자에게 요청하세요")
        return False

    def _deny(self, page: bool, code: int, msg: str) -> None:
        if not page:
            self._send_json({"error": msg}, code)
            return
        body = (
            "<!doctype html><meta charset='utf-8'><title>업무대시보드</title>"
            "<body style='font-family:sans-serif;padding:40px;line-height:1.7'>"
            f"<p>{msg}</p><p><a href='/branup/'>대문으로</a></p>"
        ).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self._gate("GET") and self._authorize("GET"):
            self._route_GET()

    def do_POST(self):
        if self._gate("POST") and self._authorize("POST"):
            self._route_POST()

    def do_PATCH(self):
        if self._gate("PATCH") and self._authorize("PATCH"):
            self._route_PATCH()

    def do_DELETE(self):
        if self._gate("DELETE") and self._authorize("DELETE"):
            self._route_DELETE()

    # ── 누가 고치나 (2026-12-17, permit.py) ─────────────────────
    #
    # 문을 지난 뒤, 길을 고르기 **전에** 한곳에서 거른다. 처리기마다 흩어 두면 하나를
    # 빠뜨려도 아무도 모른다. 그래서 **표에 없는 쓰기 길은 관리자만** 이다 — 새 길을
    # 더하고 여기 적는 것을 잊으면 열리는 것이 아니라 닫힌다.
    #
    # 대상이 없으면(지워졌거나 잘못된 번호) 막지 않고 넘긴다 — 처리기가 404 를 준다.

    _MSG_TASK = "담당자나 관리자만 고칠 수 있습니다"
    _MSG_PROJECT = "프로젝트 담당자나 관리자만 고칠 수 있습니다"
    _MSG_ADMIN = "관리자만 할 수 있습니다"
    #: 「모두」 업무에서 누구나(짝이 있으면) 할 수 있는 것 — 진행·보고·완료·연기.
    _PROGRESS = frozenset({"start", "unstart", "report", "report-cancel", "complete",
                           "uncomplete", "dropzone", "undropzone"})
    #: 고치기 권한이 필요한 업무 아래 길.
    _EDIT = frozenset({"reopen-report", "related", "files", "series"})

    def _authorize(self, method: str) -> bool:
        who = self.who
        parsed = urlparse(self.path)
        parts = [unquote(p) for p in parsed.path.strip("/").split("/")]
        if who is None:
            # 열쇠로 들어온 대문 서버 — 문이 두 GET 길에만 열어 줬다.
            return method == "GET"
        if method == "GET":
            if parts == ["api", "weekly-report"]:
                assignee = (parse_qs(parsed.query).get("assignee", [""])[0] or "")
                return self._allow(permit.can_read_weekly(who, assignee), self._MSG_TASK)
            # 만들어 둔 리포트 파일도 같은 규칙 — 이름이 `{담당자}_{주}.md`, 전체는 `전체_…`.
            # 여기를 빼면 위 검사는 이름만 알면 돌아갈 수 있다(최종 검토 2026-12-17).
            if len(parts) == 3 and parts[:2] == ["api", "reports"] and not who.admin:
                owner = parts[2].rsplit("_", 1)[0] if "_" in parts[2] else ""
                return self._allow(permit.can_read_weekly(who, owner), self._MSG_TASK)
            return True
        if who.admin:
            return True

        n = len(parts)
        if n < 2 or parts[0] != "api":
            return self._allow(False, self._MSG_ADMIN)
        head = parts[1]

        # 만들기는 누구나 — 남에게 지시하는 것도 된다.
        if method == "POST" and n == 2 and head in ("tasks", "projects"):
            return True
        if method == "POST" and n == 4 and head == "projects" and parts[3] == "tasks":
            return True
        if head == "agent":
            return self._allow(permit.can_use_agent(who), self._MSG_ADMIN)
        if head == "rooms":
            return self._allow(permit.can_manage_rooms(who), self._MSG_ADMIN)

        if head == "projects" and n >= 3 and (
                (method in ("PATCH", "DELETE") and n == 3)
                or (method == "POST" and n == 4
                    and parts[3] in ("files", "dropzone", "undropzone"))):
            proj = get_project_by_id(parts[2])
            return proj is None or self._allow(permit.can_edit_project(who, proj),
                                               self._MSG_PROJECT)

        if head == "files" and method == "DELETE" and n == 3:
            rec = get_file_by_id(parts[2])
            if rec is None:
                return True
            if rec.get("task_id"):
                task = get_task_by_id(rec["task_id"])
                return task is None or self._allow(self._may_edit(who, task), self._MSG_TASK)
            proj = get_project_by_id(rec.get("project_id") or "")
            return proj is None or self._allow(permit.can_edit_project(who, proj),
                                               self._MSG_PROJECT)

        if head == "tasks" and n >= 3:
            task = get_task_by_id(parts[2])
            if task is None:
                return True
            action = parts[3] if n > 3 else None
            if method == "PATCH" and action is None:
                if self._may_edit(who, task):
                    return True
                body = self._parse_body()
                # 가져가기는 **이 회차만**. scope=following 이면 처리기가 이후 회차(남의
                # 것)의 담당자까지 나로 바꾼다(최종 검토 2026-12-17).
                if body.get("scope") == "following":
                    return self._allow(False, self._MSG_TASK)
                changed = {k: v for k, v in body.items()
                           if k != "scope" and str(task.get(k) or "") != str(v or "")}
                return self._allow(permit.can_claim(who, task, changed), self._MSG_TASK)
            if method == "DELETE" and (action is None or action == "related"):
                return self._allow(self._may_edit(who, task), self._MSG_TASK)
            if method == "POST" and action in ("approve", "reject"):
                return True        # 대상 본인만 — 처리기가 may_decide 로 본다
            if method == "POST" and action in self._PROGRESS:
                return self._allow(
                    permit.can_progress_task(who, task, task_creator_uid(task["id"])),
                    self._MSG_TASK)
            if method == "POST" and action in self._EDIT:
                return self._allow(self._may_edit(who, task), self._MSG_TASK)

        return self._allow(False, self._MSG_ADMIN)

    @staticmethod
    def _may_edit(who, task) -> bool:
        return permit.can_edit_task(who, task, task_creator_uid(task["id"]))

    def _allow(self, ok: bool, msg: str) -> bool:
        if not ok:
            self._send_json({"error": msg}, 403)
        return ok

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def _route_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        # 대시보드 HTML 서빙
        if path == "/" or path == "/dashboard.html" or path == "/index.html":
            # 구운 화면의 자리는 role.web_dir — watcher2 는 데이터 폴더를 기존과
            # 공유하므로 거기 dashboard.html 은 **기존 화면**이다.
            dashboard_path = role.web_dir(Path(DATA_DIR)) / "dashboard.html"
            if dashboard_path.exists():
                html = dashboard_path.read_text(encoding="utf-8")
                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                # 대시보드 HTML 은 절대 캐시하지 않음 — 캐시되면 완료처리 등 상태 변경이
                # 반영 안 된 옛 페이지가 보이고, ?_=타임스탬프 URL 과 결과가 달라짐
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Expires", "0")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._send_json({"error": "dashboard not found"}, 404)
            return

        # /api/me → 들어온 사람 (화면이 「고칠 수 있나」를 미리 가르는 데 쓴다)
        if path == "/api/me":
            w = self.who
            self._send_json(None if w is None else {
                "uid": w.uid, "name": w.name, "role": w.role,
                "admin": w.admin, "watcher_name": w.watcher_name})
            return

        # /api/projects → 프로젝트 목록
        if path == "/api/projects":
            projects = get_projects()
            self._send_json(projects)
            return

        # /api/projects/<id>/tasks → 프로젝트별 업무
        m = re.match(r'^/api/projects/([^/]+)/tasks$', path)
        if m:
            tasks = get_tasks_by_project(unquote(m.group(1)))
            self._send_json(tasks)
            return

        # /api/tasks/list → 전체 활성 업무
        # /api/task-events?since=&limit= → 포털이 알림을 보내려고 읽어 간다.
        #
        # ⚠️ 쓰기 부작용이 **없다.** `/api/tasks/list` 는 반복 보충을 돌리므로
        # 포털이 그걸 주기적으로 부르면 아무도 안 보는 사이에 회차가 생긴다.
        if path == "/api/task-events":
            q = parse_qs(urlparse(self.path).query)
            self._send_json({
                "events": events_since(
                    (q.get("since", [""])[0] or None),
                    int(q.get("limit", ["200"])[0] or 200)),
            })
            return

        if path == "/api/tasks/list":
            # 반복업무 창을 여기서 채운다. 스케줄러가 없는 앱이라 "화면을 볼 때"
            # 가 유일하게 믿을 수 있는 시점이다 (docs/adr/0001).
            # watcher2 는 하지 않는다 — 한 서비스만 회차를 만든다(role.py).
            made = 0 if role.is_secondary() else backfill_series()
            tasks = get_active_tasks()
            self._send_json(tasks)
            # 새 회차가 생겼으면 정적 HTML 도 다시 굽는다. 안 그러면 새로고침
            # 했을 때 **다음 변경이 있을 때까지 옛 화면**이 보인다.
            # 응답을 보낸 뒤에 한다 — 사람을 기다리게 할 일이 아니다.
            if made:
                self._refresh_dashboard()
            return

        # /api/tasks/completed → 전체 완료 업무
        if path == "/api/tasks/completed":
            tasks = get_completed_tasks()
            self._send_json(tasks)
            return

        # /api/series/preview → 반복 회차의 날짜·제목 미리보기
        if path == "/api/series/preview":
            self._handle_series_preview(parse_qs(urlparse(self.path).query))
            return

        # /api/weekly-report?assignee=강경철 → 주간리포트 요청
        if path == "/api/weekly-report":
            self._handle_weekly_report()
            return

        # /api/reports/<filename> → 리포트 md 파일 다운로드
        m = re.match(r'^/api/reports/([^/]+\.md)$', path)
        if m:
            filename = unquote(m.group(1))
            reports_dir = (Path(DATA_DIR) / "reports").resolve()
            filepath = (reports_dir / filename).resolve()
            # %5C(\) · %2F(/) 로 감싼 ../ 가 data 폴더 밖 파일을 내려받지 못하게 (2026-12-17)
            if ("/" in filename or "\\" in filename or ".." in filename
                    or filepath.parent != reports_dir):
                self._send_json({"error": "잘못된 파일 이름입니다"}, 400)
                return
            if filepath.exists():
                self.send_response(200)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Disposition",
                                 f"attachment; filename*=UTF-8''{quote(filename)}")
                self.send_header("Content-Length", str(filepath.stat().st_size))
                self.end_headers()
                with open(filepath, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self._send_json({"error": "파일을 찾을 수 없습니다"}, 404)
            return

        # /api/rooms/<chat_id> → room 조회
        m = re.match(r'^/api/rooms/([^/]+)$', path)
        if m:
            room = get_room_by_chat_id(unquote(m.group(1)))
            if room:
                self._send_json(room)
            else:
                self._send_json({"error": "not found"}, 404)
            return

        # /api/rooms/<room_id>/tasks → room별 업무
        m = re.match(r'^/api/rooms/([^/]+)/tasks$', path)
        if m:
            tasks = get_tasks_by_room(unquote(m.group(1)))
            self._send_json(tasks)
            return

        # /api/projects/<id> → 프로젝트 상세
        m = re.match(r'^/api/projects/([^/]+)$', path)
        if m:
            proj = get_project_by_id(unquote(m.group(1)))
            if proj:
                self._send_json(proj)
            else:
                self._send_json({"error": "project not found"}, 404)
            return

        # /api/tasks/<id>/card → 카드 한 장(화면이 제자리에서 옮긴다)
        m = re.match(r'^/api/tasks/([^/]+)/card$', path)
        if m:
            import dashboard_html
            out = dashboard_html.card_payload(unquote(m.group(1)))
            if out is None:
                self._send_json({"error": "task not found"}, 404)
            else:
                self._send_json(out)
            return

        # /api/tasks/<id>/files → 업무 파일 목록
        m = re.match(r'^/api/tasks/([^/]+)/files$', path)
        if m:
            task_id = unquote(m.group(1))
            task = get_task_by_id(task_id)
            if not task:
                self._send_json({"error": "task not found"}, 404)
                return
            files = get_files_by_task(task_id)
            self._send_json(files)
            return

        # /api/projects/<id>/files → 프로젝트 파일 목록
        m = re.match(r'^/api/projects/([^/]+)/files$', path)
        if m:
            project_id = unquote(m.group(1))
            proj = get_project_by_id(project_id)
            if not proj:
                self._send_json({"error": "project not found"}, 404)
                return
            files = get_files_by_project(project_id)
            self._send_json(files)
            return

        # /api/files/<id> → 파일 다운로드
        m = re.match(r'^/api/files/([^/]+)$', path)
        if m:
            file_id = unquote(m.group(1))
            file_rec = get_file_by_id(file_id)
            if not file_rec:
                self._send_json({"error": "file not found"}, 404)
                return
            filepath = get_file_path(file_rec)
            if not filepath.exists():
                self._send_json({"error": "file missing"}, 404)
                return
            fname = file_rec.get("original_name") or "download"
            mime = file_rec.get("mime_type") or "application/octet-stream"
            # `?inline=1` — 업무내용에 붙여 넣은 이미지를 눌렀을 때 **새 탭에서
            # 원본 크기로 보이게** 한다. 그림 파일만 허락한다: SVG 나 HTML 을
            # inline 으로 내주면 이 출처에서 스크립트가 돈다.
            inline = (parse_qs(parsed.query).get("inline") == ["1"]
                      and mime in INLINE_MIMES)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Disposition",
                f"{'inline' if inline else 'attachment'}; "
                f"filename*=UTF-8''{quote(fname, safe='')}")
            self._cors_headers()
            self.send_header("Content-Length", str(filepath.stat().st_size))
            self.end_headers()
            # 큰 파일을 한 번에 메모리로 올리지 않고 청크 스트리밍 — 프록시 타임아웃 방지.
            # 클라이언트/프록시가 중간에 끊으면 조용히 종료(스택트레이스로 워커가 죽지 않게).
            try:
                with open(filepath, "rb") as fobj:
                    while True:
                        chunk = fobj.read(64 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return

        task_id, _ = self._extract_task_id()
        if not task_id:
            self._send_json({"error": "not found"}, 404)
            return

        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return

        # 단계 이력 — 반려 사유를 반려된 사람이 봐야 한다.
        task = {**task, "stage_log": stage_flow.history([task_id]).get(task_id, [])}
        # 화면이 단추를 숨길지 정한다(보기만). 막는 것은 _authorize 다.
        if self.who is not None:
            creator = task_creator_uid(task_id)
            task["can"] = {
                "edit": permit.can_edit_task(self.who, task, creator),
                "progress": permit.can_progress_task(self.who, task, creator),
                "claim": permit.can_claim(self.who, task,
                                          {"assignee": self.who.watcher_name or ""}),
            }
        self._send_json(task)

    def _actor(self) -> "dict | None":
        """고친 사람 — **로그인한 직원** `{"id", "name"}`. 모르면 None.

        화면이 보내는 이름은 믿지 않는다. 문(`_gate`)이 대문에 물어 정한
        `self.who` 에서 꺼낸다 — 같은 요청에서 대문에 두 번 묻지 않는다. 그래서
        길을 새로 만들어도 `actor=self._actor()` 만 넘기면 화면 쪽은 손댈 것이 없다.

        알림에서 "본인이 바꾼 것" 을 빼는 데 쓴다. 누가 고칠 수 있나는 `permit.py`.
        """
        w = getattr(self, "who", None)
        if w is None or not w.name:
            return None
        return {"id": w.uid, "name": w.name}

    def _route_PATCH(self):
        path = urlparse(self.path).path

        # /api/projects/<id> → 프로젝트 수정 (권한 체크 포함)
        m = re.match(r'^/api/projects/([^/]+)$', path)
        if m:
            self._handle_project_patch(unquote(m.group(1)))
            return

        task_id, _ = self._extract_task_id()
        if not task_id:
            self._send_json({"error": "not found"}, 404)
            return

        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return

        body = self._parse_body()
        allowed = {"title", "assignee", "start_at", "due_at", "summary", "priority", "feedback", "related_tasks", "project_id"}
        updates = {k: v for k, v in body.items() if k in allowed}
        if not updates:
            self._send_json({"error": "no valid fields"}, 400)
            return

        update_task(task_id, actor=self._actor(), **updates)

        # scope='following' → 반복 시리즈의 틀과 **이후 회차**에도 반영한다.
        # 마감일·피드백·연관업무는 회차마다 다른 것이라 번지지 않는다
        # (apply_series_following 이 걸러낸다).
        followed = 0
        if body.get("scope") == "following" and task.get("series_id"):
            followed = apply_series_following(
                task["series_id"], task.get("series_seq") or 0, updates)

        task = get_task_by_id(task_id)
        self._refresh_dashboard()
        if followed:
            task = dict(task)
            task["following_updated"] = followed
        self._send_json(task)

    def _route_DELETE(self):
        parts = urlparse(self.path).path.strip("/").split("/")

        # /api/projects/<id> → 프로젝트 삭제
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "projects":
            self._handle_project_delete(parts[2])
            return

        # /api/tasks/<id>/related/<display_num> → 연관업무 삭제
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "tasks" and parts[3] == "related":
            self._handle_remove_related(parts[2], parts[4])
            return

        # /api/files/<id> → 파일 삭제
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "files":
            self._handle_file_delete(parts[2])
            return

        task_id, _ = self._extract_task_id()
        if not task_id:
            self._send_json({"error": "not found"}, 404)
            return

        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return

        # ?scope=following → 이 회차와 이후 회차를 지우고 반복을 멈춘다.
        # 멈추지 않으면 보충이 곧바로 새 회차를 만들어, 지운 사람 눈에는
        # 아무 일도 일어나지 않은 것처럼 보인다.
        scope = (parse_qs(urlparse(self.path).query).get("scope", [""])[0] or "")
        if scope == "following" and task.get("series_id"):
            res = delete_task_following(task_id, actor=self._actor())
            self._refresh_dashboard()
            self._send_json({"deleted": True, "id": task_id,
                             "removed": res.get("deleted", 0),
                             "stopped": res.get("stopped", False)})
            return

        # 지우는 문은 하나다 — `task_events` 를 먼저 치워야 외래키로
        # 터지지 않는다 (db.py 의 `_drop_tasks` 에 전말이 있다).
        removed = delete_task(task_id, actor=self._actor())
        self._refresh_dashboard()
        self._send_json({"deleted": True, "id": task_id, "removed": removed})

    def _route_POST(self):
        parts = urlparse(self.path).path.strip("/").split("/")

        # /api/agent → 에이전트 명령어
        if len(parts) >= 2 and parts[0] == "api" and parts[1] == "agent":
            self._handle_agent()
            return

        # /api/projects → 프로젝트 생성
        if len(parts) == 2 and parts[0] == "api" and parts[1] == "projects":
            self._handle_project_create()
            return

        # /api/projects/<id>/tasks → 프로젝트에 업무 추가
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "tasks":
            self._handle_project_task_create(parts[2])
            return

        # /api/tasks → 새 업무 생성
        if len(parts) == 2 and parts[0] == "api" and parts[1] == "tasks":
            self._handle_create()
            return

        # /api/rooms → room 생성/조회
        if len(parts) == 2 and parts[0] == "api" and parts[1] == "rooms":
            self._handle_rooms_create()
            return

        # /api/tasks/<id>/series/stop → 반복 중단
        if (len(parts) == 5 and parts[0] == "api" and parts[1] == "tasks"
                and parts[3] == "series" and parts[4] == "stop"):
            self._handle_series_stop(unquote(parts[2]))
            return

        # /api/tasks/<id>/series/rename-mode → 이름 자동 변경 켜기/끄기
        if (len(parts) == 5 and parts[0] == "api" and parts[1] == "tasks"
                and parts[3] == "series" and parts[4] == "rename-mode"):
            self._handle_series_rename_mode(unquote(parts[2]))
            return

        # /api/tasks/<id>/related → 연관업무 추가
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "tasks" and parts[3] == "related":
            self._handle_add_related(parts[2])
            return

        # /api/tasks/<id>/files → 업무 파일 업로드
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "tasks" and parts[3] == "files":
            self._handle_file_upload(task_id=unquote(parts[2]))
            return

        # /api/projects/<id>/files → 프로젝트 파일 업로드
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "files":
            self._handle_file_upload(project_id=unquote(parts[2]))
            return

        # /api/projects/<id>/dropzone · /undropzone (드랍존 처리 / 해제)
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects" and parts[3] in ("dropzone", "undropzone"):
            self._handle_project_dropzone(unquote(parts[2]), parts[3] == "dropzone")
            return

        # /api/tasks/<id>/start · unstart · report · approve · reject · report-cancel
        task_id, action = self._extract_task_id()
        if task_id and action in _STAGE_ACTIONS:
            self._handle_stage(unquote(task_id), action)
            return

        # /api/tasks/<id>/complete
        if not task_id or action != "complete":
            # /api/tasks/<id>/uncomplete 시도
            if task_id and action == "uncomplete":
                self._handle_uncomplete(task_id)
                return
            # /api/tasks/<id>/dropzone · /undropzone (연기 처리 / 연기 취소)
            if task_id and action in ("dropzone", "undropzone"):
                self._handle_dropzone(task_id, action == "dropzone")
                return
            self._send_json({"error": "not found"}, 404)
            return

        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return

        ts = now_iso()
        actor = self._actor()
        # 보고/결정이 걸려 있으면 취소로 남긴다 — 승인이 아닌 길로 끝냈다.
        stage_flow.before_complete(task_id, actor=actor)
        update_task(task_id, status="완료", closed_at=ts, actor=actor)
        task = get_task_by_id(task_id)
        self._refresh_dashboard()
        self._send_json(task)

    def _handle_stage(self, task_id, action):
        """단계 이동 (stage_flow.py). 승인·반려는 대상 본인만."""
        body = (self._parse_body()
                if action in ("report", "approve", "reject", "reopen-report") else {})
        actor = self._actor()
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return
        if action in ("approve", "reject"):
            try:
                watcher = portal_login.watcher_name(self.headers.get("Cookie"))
            except portal_login.PortalUnavailable:
                self._send_json({"error": "포털에서 본인 확인을 못 했습니다 — 잠시 뒤 다시"}, 403)
                return
            if not stage_flow.may_decide(task, actor, watcher):
                self._send_json({"error": "보고/결정 대상만 처리할 수 있습니다"}, 403)
                return
        try:
            if action == "start":
                out = stage_flow.start(task_id, actor=actor)
            elif action == "unstart":
                out = stage_flow.unstart(task_id, actor=actor)
            elif action == "report":
                out = stage_flow.request_report(
                    task_id, str(body.get("to") or ""),
                    str(body.get("note") or ""), actor=actor)
            elif action == "approve":
                out = stage_flow.approve(task_id, str(body.get("note") or ""),
                                         actor=actor)
            elif action == "reject":
                out = stage_flow.reject(task_id, str(body.get("reason") or ""),
                                        actor=actor)
            elif action == "reopen-report":
                out = stage_flow.reopen_report(
                    task_id, str(body.get("to") or ""),
                    str(body.get("note") or ""), actor=actor)
            else:
                out = stage_flow.cancel_report(task_id, actor=actor)
        except stage_flow.StageError as e:
            self._send_json({"error": str(e)}, 400)
            return
        except LookupError:
            self._send_json({"error": "task not found"}, 404)
            return
        self._refresh_dashboard()
        self._send_json(out)

    # ── 파일 업로드/삭제 핸들러 ──────────────────────────

    def _parse_multipart(self):
        """multipart/form-data 파싱 → {filename: (data, content_type)}"""
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            return {}
        # boundary 추출
        boundary = None
        for part in content_type.split(";"):
            part = part.strip()
            if part.startswith("boundary="):
                boundary = part[9:]
        if not boundary:
            return {}
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        # multipart 파싱
        result = {}
        raw = b"--" + boundary.encode() + b"\r\n" + body + b"\r\n--" + boundary.encode() + b"--"
        # 간단한 수동 파싱 (cgi.FieldStorage는 wsgi 전용이므로)
        parts = body.split(b"--" + boundary.encode())
        for part in parts:
            if b"Content-Disposition" not in part:
                continue
            headers_end = part.find(b"\r\n\r\n")
            if headers_end == -1:
                continue
            headers_raw = part[:headers_end].decode("utf-8", errors="replace")
            data = part[headers_end + 4:]
            if data.endswith(b"\r\n"):
                data = data[:-2]
            # filename 추출
            filename = None
            for line in headers_raw.split("\r\n"):
                if "filename=" in line:
                    import re
                    m = re.search(r'filename="([^"]*)"', line)
                    if m:
                        filename = m.group(1)
            if filename and data:
                result[filename] = data
        return result

    def _handle_file_upload(self, task_id=None, project_id=None):
        """POST /api/tasks/<id>/files 또는 /api/projects/<id>/files"""
        LIMITS = {
            "file": 20 * 1024 * 1024,      # 20MB per file
            "task": 50 * 1024 * 1024,      # 50MB per task
            "project": 200 * 1024 * 1024,  # 200MB per project
        }

        # 소유자 확인
        if task_id:
            owner = get_task_by_id(task_id)
            if not owner:
                self._send_json({"error": "task not found"}, 404)
                return
            current_total = get_file_size_sum(task_id=task_id)
            max_total = LIMITS["task"]
        elif project_id:
            owner = get_project_by_id(project_id)
            if not owner:
                self._send_json({"error": "project not found"}, 404)
                return
            current_total = get_file_size_sum(project_id=project_id)
            max_total = LIMITS["project"]
        else:
            self._send_json({"error": "task_id or project_id required"}, 400)
            return

        files = self._parse_multipart()
        if not files:
            self._send_json({"error": "no files uploaded"}, 400)
            return

        uploaded = []
        errors = []
        for filename, data in files.items():
            size = len(data)
            # 개별 파일 크기 제한
            if size > LIMITS["file"]:
                errors.append(f"{filename}: {size/1024/1024:.1f}MB (20MB 제한 초과)")
                continue
            # 총량 제한 체크
            if current_total + size > max_total:
                limit_mb = max_total / 1024 / 1024
                errors.append(f"{filename}: 총량 {limit_mb:.0f}MB 제한 초과")
                continue
            # MIME 추정
            ext = Path(filename).suffix.lower()
            mime_map = {
                ".pdf": "application/pdf",
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".xls": "application/vnd.ms-excel",
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".doc": "application/msword",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ".ppt": "application/vnd.ms-powerpoint",
                ".zip": "application/zip", ".hwp": "application/haansofthwp",
            }
            mime = mime_map.get(ext, "application/octet-stream")
            rec = add_file(task_id=task_id, project_id=project_id,
                          original_name=filename, file_data=data, mime_type=mime)
            current_total += size
            uploaded.append(rec)

        self._send_json({"uploaded": uploaded, "errors": errors})

    def _handle_file_delete(self, file_id):
        """DELETE /api/files/<id>"""
        rec = get_file_by_id(unquote(file_id))
        if not rec:
            self._send_json({"error": "file not found"}, 404)
            return
        delete_file(unquote(file_id))
        self._send_json({"deleted": True, "file_id": file_id,
                         "original_name": rec["original_name"]})

    # ── 주간리포트 요청 처리 ──────────────────────────

    def _handle_weekly_report(self):
        """GET /api/weekly-report?assignee=강경철&week_start=2026-06-15&week_end=2026-06-21 → Hermes에 분석 요청 (비동기)"""
        # watcher2 도 만든다 (2026-12-10, Ver2 로 옮기면서). 예전에는 「텔레그램을
        # 두 번 보낸다」 며 403 이었지만 텔레그램 전송은 아래에서 꺼져 있다 —
        # 리포트는 내려받는 파일이고, 두 서비스가 같은 data/reports 를 쓴다.
        from urllib.parse import parse_qs

        API_BASE = os.environ.get("BRANUP_API_BASE", "")
        report = None
        gen_error = None      # 리포트 생성 실패 사유 (클라이언트에 그대로 돌려준다)

        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        assignee = qs.get("assignee", [None])[0]
        week_start_str = qs.get("week_start", [None])[0]
        week_end_str = qs.get("week_end", [None])[0]

        if not assignee:
            self._send_json({"error": "assignee 파라미터가 필요합니다"}, 400)
            return

        # ── 기준 주 범위 결정 (파라미터 없으면 이번주) ──
        from datetime import datetime, timezone, timedelta
        KST = timezone(timedelta(hours=9))
        today = datetime.now(KST).date()

        if week_start_str and week_end_str:
            try:
                monday = datetime.strptime(week_start_str, "%Y-%m-%d").date()
                sunday = datetime.strptime(week_end_str, "%Y-%m-%d").date()
            except ValueError:
                self._send_json({"error": "날짜 형식이 올바르지 않습니다 (YYYY-MM-DD)"}, 400)
                return
        else:
            monday = today - timedelta(days=today.weekday())
            sunday = monday + timedelta(days=6)

        # ── 업무 조회 (All이면 전체, 아니면 해당 직원) ──
        conn = get_conn()
        is_all = assignee in ("All", "전체")

        if is_all:
            rows = conn.execute(
                """SELECT display_num, title, status, summary, start_at, due_at, assignee,
                          priority, created_at, closed_at, project_id, feedback, related_tasks
                   FROM tasks
                   WHERE status NOT IN ('보류')
                   ORDER BY due_at ASC"""
            ).fetchall()
            # 모든 프로젝트 조회
            proj_rows = conn.execute(
                "SELECT * FROM projects ORDER BY start_date ASC"
            ).fetchall()
            # 직원 목록 (고정 roster + 데이터에 남아있는 legacy 담당자)
            # 다중 담당자는 쉼표로 저장되므로 분해해서 개인 단위로 집계한다
            member_rows = conn.execute(
                "SELECT DISTINCT assignee FROM tasks WHERE assignee IS NOT NULL AND assignee != '' AND status NOT IN ('보류')"
            ).fetchall()
            extra = set()
            for r in member_rows:
                for a in r["assignee"].split(","):
                    a = a.strip()
                    if a and a not in ("모두", "미정") and a not in ROSTER and a not in RESIGNED:
                        extra.add(a)
            members = ROSTER + sorted(extra)
        else:
            rows = conn.execute(
                """SELECT display_num, title, status, summary, start_at, due_at, assignee,
                          priority, created_at, closed_at, project_id, feedback, related_tasks
                   FROM tasks
                   WHERE assignee LIKE ?
                     AND status NOT IN ('보류')
                   ORDER BY due_at ASC""",
                (f"%{assignee}%",)
            ).fetchall()
            # 참여자로 이름이 올라 있는 프로젝트 **와, 이 사람의 업무가 들어 있는
            # 프로젝트**. 예전에는 앞의 것만 읽어서, 참여자 칸에 이름이 없는 사람의
            # 업무는 프로젝트를 잃고 「미지정」 으로 떨어졌다 (2026-12-06).
            proj_rows = conn.execute(
                """SELECT * FROM projects
                   WHERE assignees LIKE ?
                      OR id IN (SELECT project_id FROM tasks
                                WHERE assignee LIKE ? AND status NOT IN ('보류')
                                  AND project_id IS NOT NULL)
                   ORDER BY start_date ASC""",
                (f"%{assignee}%", f"%{assignee}%")
            ).fetchall()
            members = None

        projects = [dict(r) for r in proj_rows]

        tasks = []
        for r in rows:
            t = dict(r)
            due = t.get("due_at", "")
            closed = t.get("closed_at", "")
            try:
                if due:
                    d = datetime.strptime(due[:10], "%Y-%m-%d").date()
                    if monday <= d <= sunday:
                        t["_in_week"] = True
                    else:
                        t["_in_week"] = False
                elif closed:
                    d = datetime.strptime(closed[:10], "%Y-%m-%d").date()
                    if monday <= d <= sunday:
                        t["_in_week"] = True
                    else:
                        t["_in_week"] = False
                else:
                    t["_in_week"] = False
            except Exception:
                t["_in_week"] = False
            tasks.append(t)

        # ── 직원이 참여한 프로젝트 목록 조회 (이미 위에서 처리됨) ──

        # ── JSON 페이로드 구성 ──
        payload = {
            "assignee": assignee,
            "week_start": monday.isoformat(),
            "week_end": sunday.isoformat(),
            "total": len(tasks),
            "tasks": tasks,
            "projects": projects
        }
        if is_all and members:
            payload["members"] = members

        # ── Hermes로 리포트 전송 (로컬에서 weekly_report.py 실행 후 결과만 전송) ──
        import subprocess
        import tempfile
        from datetime import datetime as dt_now

        log_dir = Path(DATA_DIR) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "telethon_weekly.log"

        # ── 그룹챗 ID (브랜업 그룹) ──
        group_chat_id = os.environ.get("BRANUP_GROUP_CHAT_ID", "51271702")

        try:
            # 1. 페이로드 임시파일 저장
            tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                              delete=False, encoding="utf-8")
            tmp.write(json.dumps(payload, ensure_ascii=False))
            payload_file = tmp.name
            tmp.close()

            # 2. weekly_report.py 실행 → .md 리포트 생성
            report_script = os.path.join(os.path.dirname(__file__), "weekly_report.py")
            report_result = subprocess.run(
                [sys.executable, report_script, "--file", payload_file],
                capture_output=True, text=True, encoding="utf-8", timeout=30,
                env={**os.environ.copy(), "PYTHONIOENCODING": "utf-8"}
            )

            # stderr 로깅
            if report_result.stderr:
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"\n[{dt_now.now().isoformat()}] weekly_report STDERR:\n{report_result.stderr}\n")

            stdout = report_result.stdout.strip()
            if not stdout:
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"[ERROR] weekly_report returned empty stdout (rc={report_result.returncode})\n")
                raise RuntimeError(f"weekly_report returned empty stdout (rc={report_result.returncode})")

            report = json.loads(stdout)

            if report.get("ok"):
                # md_content = report.get("md_content", "")
                # # 3. .md 내용을 텔레그램으로 전송 (길이 제한 체크) — 주석처리: 브라우저 다운로드로 대체
                # bridge_script = os.path.join(os.path.dirname(__file__), "telethon_bridge.py")
                # env = os.environ.copy()
                # tg_map = {}
                # for key, val in os.environ.items():
                #     if key.startswith("BRANUP_TG_"):
                #         name = key[len("BRANUP_TG_"):]
                #         tg_map[name] = val
                # targets = [(group_chat_id, "그룹챗")]
                # if not is_all and assignee in tg_map:
                #     targets.append((tg_map[assignee], f"{assignee}님 DM"))
                # def send_to(chat_id, label):
                #     if len(md_content) < 3800:
                #         msg = f"📊 *{assignee} 주간리포트*\n{md_content}"
                #         with open(log_file, "a", encoding="utf-8") as lf:
                #             lf.write(f"\n[{dt_now.now().isoformat()}] sending as msg to {label} ({chat_id}) ({len(md_content)} chars)\n")
                #             subprocess.Popen(...)
                #     else:
                #         report_path = report.get("report_path")
                #         with open(log_file, "a", encoding="utf-8") as lf:
                #             lf.write(f"\n[{dt_now.now().isoformat()}] sending as file to {label} ({chat_id}): {report_path}\n")
                #             subprocess.Popen(...)
                # for chat_id, label in targets:
                #     send_to(chat_id, label)
                pass  # 텔레그램 전송 비활성화 — 브라우저에서 직접 다운로드
            else:
                gen_error = report.get("error") or "weekly_report 가 ok=false 를 반환"
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"[ERROR] report generation failed: {report}\n")

            # 임시파일 정리
            try:
                os.unlink(payload_file)
            except Exception:
                pass

        except Exception as e:
            gen_error = f"{type(e).__name__}: {e}"
            try:
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"[ERROR] {e}\n")
            except Exception:
                pass

        # ── 백업: 요청 파일로도 저장 ──
        try:
            requests_dir = Path(DATA_DIR) / "weekly_requests"
            requests_dir.mkdir(parents=True, exist_ok=True)
            ts = dt_now.now().strftime("%Y%m%d_%H%M%S")
            req_file = requests_dir / f"{ts}_{assignee}.json"
            req_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

        # ── 응답 ──
        # 예전에는 생성이 실패해도 무조건 ok=True 를 돌려줘서, 화면에는 "생성 완료!"
        # 토스트가 뜨는데 다운로드만 조용히 안 되는 상태가 됐다. 실패는 실패로 알린다.
        filename = report.get("filename") if report else None
        if not filename:
            self._send_json({
                "ok": False,
                "error": f"리포트 생성 실패 ({gen_error or '원인 미상'}) — 서버 로그: {log_file}"
            }, 500)
            return

        # 생성됐다고 했는데 실제 파일이 없으면 다운로드 단계에서 404 가 난다.
        # weekly_report.py 와 api_server.py 의 DATA_DIR 이 어긋난 경우가 대표적이라
        # 여기서 미리 잡아 어느 경로를 봤는지까지 알려준다.
        expected = Path(DATA_DIR) / "reports" / filename
        if not expected.exists():
            self._send_json({
                "ok": False,
                "error": f"리포트는 생성됐으나 다운로드 경로에 파일이 없습니다: {expected} "
                         f"(생성 위치: {report.get('report_path')})"
            }, 500)
            return

        self._send_json({
            "ok": True,
            "message": f"📊 {'브랜업 전체' if is_all else assignee + '님'} 주간리포트 생성 완료!",
            "filename": filename
        })

    # ── 에이전트 명령어 처리 ──────────────────────────

    def _handle_dropzone(self, task_id, to_dropzone):
        """POST /api/tasks/<id>/dropzone     → 드랍존(연기)으로 이동, status='보류'
           POST /api/tasks/<id>/undropzone   → 드랍존 해제, status='진행중' 복원"""
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return

        if to_dropzone:
            if task.get("status") == "완료":
                self._send_json({"error": "완료된 업무는 드랍존으로 보낼 수 없습니다"}, 400)
                return
            update_task(task_id, status="보류")
        else:
            if task.get("status") != "보류":
                self._send_json({"error": "드랍존 업무만 해제할 수 있습니다"}, 400)
                return
            update_task(task_id, status="진행중")

        task = get_task_by_id(task_id)
        self._refresh_dashboard()
        self._send_json(task)

    def _handle_project_dropzone(self, project_id, to_dropzone):
        """POST /api/projects/<id>/dropzone     → 드랍존으로 이동, status='보류'
           POST /api/projects/<id>/undropzone   → 드랍존 해제, status='진행' 복원
           업무 드랍존과 동일하게 상태변경 권한 제한 없이 누구나 가능하다."""
        project = get_project_by_id(project_id)
        if not project:
            self._send_json({"error": "project not found"}, 404)
            return

        if to_dropzone:
            if project.get("status") == "완료":
                self._send_json({"error": "완료된 프로젝트는 드랍존으로 보낼 수 없습니다"}, 400)
                return
            update_project(project_id, status="보류")
        else:
            if project.get("status") != "보류":
                self._send_json({"error": "드랍존 프로젝트만 해제할 수 있습니다"}, 400)
                return
            update_project(project_id, status="진행")

        project = get_project_by_id(project_id)
        self._refresh_dashboard()
        self._send_json(project)

    def _handle_uncomplete(self, task_id):
        """POST /api/tasks/<id>/uncomplete → 완료 취소, 진행중으로 복원"""
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return

        if task.get("status") != "완료":
            self._send_json({"error": "완료된 업무만 취소할 수 있습니다"}, 400)
            return

        # 진행중 칸으로 돌린다 — 상태만 풀면 대기에서 바로 완료한 업무가 대기로 떨어진다
        task = stage_flow.reopen(task_id, actor=self._actor())
        self._refresh_dashboard()
        self._send_json(task)

    def _handle_create(self):
        """POST /api/tasks → 새 업무 생성.

        `recurrence: {"freq": "주"|"월"|"년", "count": 숫자|null}` 이 있으면
        업무 하나가 아니라 **반복 시리즈**를 만들고 창(최대 4개)을 채운다.
        `count` 가 null 이면 마감없음이다.
        """
        body = self._parse_body()
        title = body.get("title", "").strip()
        if not title:
            self._send_json({"error": "제목은 필수입니다"}, 400)
            return

        room = get_room_by_chat_id("dashboard")
        if not room:
            room = upsert_room("dashboard", "web", "대시보드")

        rec = body.get("recurrence") or None
        if not rec:
            task = create_task(
                room["id"],
                title=title,
                summary=body.get("summary") or title,
                start_at=body.get("start_at") or None,
                due_at=body.get("due_at"),
                assignee=body.get("assignee"),
                priority=body.get("priority", "중간"),
                project_id=body.get("project_id"),
                # 만든 사람. 포털이 "남이 나에게 지시한 업무" 만 알리는 데 쓴다.
                actor=self._actor(),
            )
            self._refresh_dashboard()
            self._send_json(task)
            return

        # ── 반복 ────────────────────────────────────────
        freq = (rec.get("freq") or "").strip()
        if freq not in FREQS:
            self._send_json(
                {"error": f"반복 주기는 {' · '.join(FREQS)} 중 하나입니다"}, 400)
            return

        count = rec.get("count")
        if count in ("", None):
            count = None                      # 마감없음
        else:
            try:
                count = int(count)
            except (TypeError, ValueError):
                self._send_json({"error": "반복 횟수가 숫자가 아닙니다"}, 400)
                return
            if count < 1:
                self._send_json({"error": "반복 횟수는 1 이상입니다"}, 400)
                return

        # 기준 날짜가 없으면 다음 회차를 계산할 수가 없다. 오늘로 채운다.
        anchor = (body.get("due_at") or "")[:10] or today_kst()

        # 이름 자동 변경을 켰는데 제목에 고칠 기간 표시가 없으면 **지금** 막는다.
        # 조용히 넘기면 사람은 켜진 줄 알고, 몇 주 뒤에 제목이 그대로인 것을
        # 발견한다. 그때는 이미 회차가 쌓여 있다.
        auto_rename = bool(rec.get("auto_rename"))
        if auto_rename:
            try:
                probe = relabel(title, date.fromisoformat(anchor))
            except ValueError:
                probe = None
            if not probe:
                self._send_json(
                    {"error": "제목에 고칠 기간 표시가 없습니다. "
                              "'10월 3주' · '10월' · '2026년' 처럼 제목에 "
                              "기간을 적어 주세요 (예: [재무리뷰] 10월 3주)"}, 400)
                return

        # 만들 회차가 있는지는 **시리즈를 만들기 전에** 본다. 전에는 만든 뒤
        # "업무가 0개면 다 쓴 것" 으로 보고 시리즈를 지웠는데, 보충이 잠금으로
        # 한 번 실패해도 같은 길로 들어와 **방금 만든 시리즈를 지웠다.**
        try:
            start = first_open_seq(date.fromisoformat(anchor), freq, date.fromisoformat(today_kst()))
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        if count is not None and start > count:
            self._send_json(
                {"error": "만들 회차가 없습니다 — 마감일이 과거이고 횟수를 "
                          "이미 다 썼습니다. 마감일이나 횟수를 확인하세요"}, 400)
            return

        # 착수일은 **간격으로** 넘긴다. 사람이 적은 것은 1회차의 날짜이지만
        # 뜻한 것은 "마감 며칠 전에 손댄다" 이다. 날짜를 그대로 저장하면
        # 모든 회차가 1회차의 착수일을 갖는다.
        #
        # 마감일보다 **뒤**인 착수일은 받지 않는다 — 간격이 음수가 되어
        # 회차마다 "마감 뒤에 시작" 이 복제된다. 오타일 가능성이 훨씬 높다.
        start_lead = None
        start_raw = (body.get("start_at") or "")[:10]
        if start_raw:
            try:
                gap = (date.fromisoformat(anchor) - date.fromisoformat(start_raw)).days
            except ValueError:
                self._send_json({"error": "착수일이 날짜가 아닙니다"}, 400)
                return
            if gap < 0:
                self._send_json(
                    {"error": "착수일이 마감일보다 뒤입니다. 반복 업무는 "
                              "회차마다 이 간격을 그대로 쓰므로 먼저 고쳐 "
                              "주세요"}, 400)
                return
            start_lead = gap

        try:
            series = create_series(
                room["id"], freq=freq, anchor_date=anchor, total_count=count,
                title=title, summary=body.get("summary") or title,
                assignee=body.get("assignee"),
                priority=body.get("priority", "중간"),
                project_id=body.get("project_id"),
                auto_rename=auto_rename, start_lead=start_lead)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return

        backfill_series()
        rows = get_series_tasks(series["id"])
        if not rows:
            # 여기까지 왔으면 만들 회차는 있었는데 보충이 실패한 것이다.
            # 시리즈는 남겨 둔다 — 다음에 목록을 열면 스스로 채워진다.
            self._send_json(
                {"error": "반복은 등록됐지만 업무를 만들지 못했습니다. "
                          "목록을 새로 고치면 나타납니다"}, 503)
            return

        # 반복으로 지시한 것도 **한 번은** 알려야 한다. 회차는 전부
        # `backfill_series()` 가 만들어 `auto` 라서 「등록」 알림이 안 나간다 —
        # 그게 맞다(월간 반복 하나가 여섯 통이 된다). 대신 **시리즈 한 건에
        # 한 줄**을 남겨 포털이 한 통만 보낸다.
        #
        # 기록은 첫 회차에 붙인다. `task_events.task_id` 가 `tasks` 를 가리키는
        # 외래키라 업무 없는 기록을 남길 자리가 없다.
        first = dict(rows[0])
        add_event(first["id"], "반복 등록",
                  {"assignee": body.get("assignee"), "freq": freq,
                   "count": count, "created": len(rows)},
                  by=self._actor())
        first["series"] = {
            "id": series["id"], "freq": freq, "total_count": count,
            "created": len(rows), "window": WINDOW,
            "auto_rename": auto_rename,
        }
        self._refresh_dashboard()
        self._send_json(first)

    def _handle_series_stop(self, task_id):
        """POST /api/tasks/<id>/series/stop → 반복을 멈춘다.

        body `{"delete_future": true}` 면 **오늘보다 뒤**인 미완료 회차를
        지운다. 지난 기록과 완료분은 건드리지 않는다.
        """
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return
        if not task.get("series_id"):
            self._send_json({"error": "반복 업무가 아닙니다"}, 400)
            return

        body = self._parse_body()
        s = stop_series(task["series_id"], bool(body.get("delete_future")))
        self._refresh_dashboard()
        self._send_json({"stopped": True, "series_id": task["series_id"],
                         "removed": s.get("removed", 0)})

    def _handle_series_rename_mode(self, task_id):
        """POST /api/tasks/<id>/series/rename-mode → 이름 자동 변경 켜기/끄기.

        body `{"on": true|false}`. 켜면 아직 오지 않은 회차의 이름을 바로
        맞춘다 — 다음 회차를 기다리게 하면 켠 줄 모른다.
        """
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return
        if not task.get("series_id"):
            self._send_json({"error": "반복 업무가 아닙니다"}, 400)
            return
        s = get_series(task["series_id"])
        if not s:
            self._send_json({"error": "반복 설정을 찾을 수 없습니다"}, 404)
            return

        on = bool(self._parse_body().get("on"))
        if on:
            try:
                probe = relabel(s["title"], date.fromisoformat(s["anchor_date"][:10]))
            except ValueError:
                probe = None
            if not probe:
                self._send_json(
                    {"error": f"반복 제목 '{s['title']}' 에 고칠 기간 표시가 "
                              "없습니다. 제목을 '10월 3주' 처럼 고친 뒤 "
                              "'이 업무와 이후 모두' 로 저장하고 다시 켜 주세요"},
                    400)
                return

        fixed = set_series_auto_rename(task["series_id"], on)
        self._refresh_dashboard()
        self._send_json({"auto_rename": on, "renamed": fixed,
                         "series_id": task["series_id"]})

    def _handle_series_preview(self, qs):
        """GET /api/series/preview?title=&due=&freq=&count=&rename=1

        회차의 날짜와 제목을 미리 보여 준다. 화면이 같은 정규식을 따로 들고
        있으면 서버와 어긋나므로, **계산은 서버만 한다.**
        """
        title = (qs.get("title", [""])[0] or "").strip()
        freq = (qs.get("freq", [""])[0] or "").strip()
        due = (qs.get("due", [""])[0] or "")[:10] or today_kst()
        rename = (qs.get("rename", ["0"])[0] or "0") in ("1", "true", "True")
        try:
            total = int(qs.get("count", [""])[0])
        except (TypeError, ValueError):
            total = None

        if freq not in FREQS:
            self._send_json({"ok": False,
                             "reason": f"반복 주기는 {' · '.join(FREQS)} 중 하나입니다"})
            return
        try:
            anchor = date.fromisoformat(due)
        except ValueError:
            self._send_json({"ok": False, "reason": "마감일이 날짜가 아닙니다"})
            return
        if rename and not relabel(title or "", anchor):
            self._send_json({"ok": False, "found": False,
                             "reason": "제목에 고칠 기간 표시가 없습니다 — "
                                       "'10월 3주' · '10월' · '2026년' 처럼 적어 주세요"})
            return

        items = []
        for seq in range(1, WINDOW + 1):
            if total is not None and seq > total:
                break
            d = nth_due(anchor, freq, seq)
            name = title
            if rename:
                name = relabel(title, d) or title
            items.append({"seq": seq, "due": d.isoformat(), "title": name})
        self._send_json({"ok": True, "found": True, "items": items})

    # ── 프로젝트 핸들러 ────────────────────────────────

    def _handle_project_create(self):
        """POST /api/projects → 프로젝트 생성"""
        body = self._parse_body()
        title = body.get("title", "").strip()
        if not title:
            self._send_json({"error": "제목은 필수입니다"}, 400)
            return

        room = get_room_by_chat_id("dashboard")
        if not room:
            room = upsert_room("dashboard", "web", "대시보드")

        proj = create_project(
            room["id"],
            title=title,
            description=body.get("description", ""),
            status=body.get("status", "계획"),
            start_date=body.get("start_date"),
            expected_end_date=body.get("expected_end_date"),
            assignees=body.get("assignees", ""),
        )
        self._refresh_dashboard()
        self._send_json(proj)

    def _handle_project_patch(self, project_id):
        """PATCH /api/projects/<id> → 프로젝트 수정 (권한 체크)"""
        proj = get_project_by_id(project_id)
        if not proj:
            self._send_json({"error": "project not found"}, 404)
            return

        body = self._parse_body()
        # 누가 고치나는 `_authorize` 가 이미 봤다 — 그 프로젝트 담당자와 관리자만
        # (2026-12-17). 전에는 몸통의 `_editor` 이름을 믿었고 비면 통과했다.

        update_project(project_id, **{k: v for k, v in body.items()
                       if k in {"title", "description", "status", "start_date", "expected_end_date", "assignees"}})
        proj = get_project_by_id(project_id)
        self._refresh_dashboard()
        self._send_json(proj)

    def _handle_project_delete(self, project_id):
        """DELETE /api/projects/<id> → 프로젝트 삭제"""
        proj = get_project_by_id(project_id)
        if not proj:
            self._send_json({"error": "project not found"}, 404)
            return
        delete_project(project_id)
        self._refresh_dashboard()
        self._send_json({"deleted": True, "id": project_id})

    def _handle_project_task_create(self, project_id):
        """POST /api/projects/<id>/tasks → 프로젝트에 업무 추가"""
        proj = get_project_by_id(project_id)
        if not proj:
            self._send_json({"error": "project not found"}, 404)
            return

        body = self._parse_body()
        title = body.get("title", "").strip()
        if not title:
            self._send_json({"error": "제목은 필수입니다"}, 400)
            return

        room = get_room_by_chat_id("dashboard")
        if not room:
            room = upsert_room("dashboard", "web", "대시보드")

        task = create_task(
            room["id"],
            title=title,
            summary=body.get("summary") or title,
            start_at=body.get("start_at") or None,
            due_at=body.get("due_at"),
            assignee=body.get("assignee"),
            priority=body.get("priority", "중간"),
            project_id=project_id,
            actor=self._actor(),
        )
        self._refresh_dashboard()
        self._send_json(task)

    def _handle_rooms_create(self):
        """POST /api/rooms → room 생성"""
        body = self._parse_body()
        room = upsert_room(
            body.get("chat_id", ""),
            body.get("chat_type", "supergroup"),
            body.get("name", "브랜업"),
        )
        self._send_json(room)

    def _handle_add_related(self, task_id):
        """POST /api/tasks/<id>/related → 연관업무 추가"""
        body = self._parse_body()
        display_num = body.get("display_num")
        if not display_num:
            self._send_json({"error": "display_num required"}, 400)
            return
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return
        related = get_task_by_display_num(int(display_num))
        if not related:
            self._send_json({"error": f"#{display_num} 업무가 없습니다"}, 404)
            return
        current = (task.get("related_tasks") or "").strip()
        nums = [n.strip() for n in current.split(",") if n.strip()]
        if str(display_num) not in nums:
            nums.append(str(display_num))
        update_task(task_id, related_tasks=",".join(nums))

        # ── 상호참조: 연결된 업무에도 현재 업무 추가 ──
        my_num = str(task.get("display_num", ""))
        their_current = (related.get("related_tasks") or "").strip()
        their_nums = [n.strip() for n in their_current.split(",") if n.strip()]
        if my_num and my_num not in their_nums:
            their_nums.append(my_num)
            update_task(related["id"], related_tasks=",".join(their_nums))

        self._refresh_dashboard()
        self._send_json(get_task_by_id(task_id))

    def _handle_remove_related(self, task_id, display_num):
        """DELETE /api/tasks/<id>/related/<display_num> → 연관업무 삭제"""
        task = get_task_by_id(task_id)
        if not task:
            self._send_json({"error": "task not found"}, 404)
            return
        current = (task.get("related_tasks") or "").strip()
        nums = [n.strip() for n in current.split(",") if n.strip()]
        nums = [n for n in nums if n != str(display_num)]
        update_task(task_id, related_tasks=",".join(nums))

        # ── 상호참조: 연결된 업무에서도 현재 업무 삭제 ──
        my_num = str(task.get("display_num", ""))
        other = get_task_by_display_num(int(display_num))
        if other and my_num:
            their_current = (other.get("related_tasks") or "").strip()
            their_nums = [n.strip() for n in their_current.split(",") if n.strip()]
            their_nums = [n for n in their_nums if n != my_num]
            update_task(other["id"], related_tasks=",".join(their_nums))

        self._refresh_dashboard()
        self._send_json(get_task_by_id(task_id))

    def _handle_agent(self):
        if role.is_secondary():
            # watcher2 는 텔레그램을 쓰지 않는다 — 두 서비스가 같은 방에 보내면 두 번 간다.
            self._send_json({"error": "기존 대시보드에서 하세요"}, 403)
            return
        body = self._parse_body()
        text = body.get("text", "").strip()
        assignee_filter = body.get("assignee", "")

        if not text:
            self._send_json({
                "type": "help",
                "message": (
                    "🤖 **브랜업 에이전트 명령어**\n\n"
                    "**업무 등록:**\n"
                    "`업무지시 제목:XXX 담당:XXX 마감:YYYY-MM-DD`\n\n"
                    "**업무 조회:**\n"
                    "`업무 보여줘` / `전체 업무` / `내 업무`\n\n"
                    "**업무 완료/삭제:**\n"
                    "`N번 완료` / `N번 삭제`\n\n"
                    "💡 카드 클릭 → 모달에서 상세 편집 가능"
                )
            })
            return

        # ── Telethon 중계 (실제 계정으로 Hermes DM에 전달) ──
        api_id = os.environ.get("TELEGRAM_API_ID", "")
        api_hash = os.environ.get("TELEGRAM_API_HASH", "")
        phone = os.environ.get("TELEGRAM_PHONE", "")
        if api_id and api_hash and phone:
            try:
                import subprocess
                script = os.path.join(os.path.dirname(__file__), "telethon_bridge.py")
                env = os.environ.copy()
                proc = subprocess.run(
                    [sys.executable, script, "--msg", text, "--timeout", "120"],
                    env=env,
                    capture_output=True, text=True, timeout=180,
                    cwd=os.path.dirname(__file__)
                )
                result = json.loads(proc.stdout.strip())
                if result.get("ok") and result.get("response"):
                    self._send_json({
                        "type": "hermes_response",
                        "message": result["response"]
                    })
                    return
                elif result.get("ok") and result.get("response") is None:
                    self._send_json({
                        "type": "no_response",
                        "message": f"⏰ Hermes 응답 대기 시간 초과\n> {text[:80]}"
                    })
                    return
            except Exception:
                pass  # 실패 시 로컬 처리로 폴백

        # ── 로컬 처리 (폴백) ──
        result = self._process_command(text, assignee_filter)
        self._send_json(result)

    def _process_command(self, text, assignee_filter):
        # ── 완료: "N번 완료", "N번 업무 완료" ──
        m = re.search(r'(\d+)\s*번\s*(업무\s*)?완료', text)
        if m:
            return self._complete_task(int(m.group(1)))

        # ── 삭제: "N번 삭제", "N번 지워" ──
        m = re.search(r'(\d+)\s*번\s*(업무\s*)?(삭제|지워)', text)
        if m:
            return self._delete_task(int(m.group(1)))

        # ── #N 업무 마감 변경 ──
        m = re.search(r'#(\d+)\s*(?:번\s*)?(?:업무\s*)?마감[은를]?\s*(.+?)(?:로|으로)?\s*(?:변경|수정)', text, re.IGNORECASE)
        if m:
            return self._update_field(int(m.group(1)), "마감", m.group(2).strip())

        # ── #N 내용추가 / #N 내용 / #N 피드백 ──
        m = re.search(r'#(\d+)\s*(?:번\s*)?(?:업무\s*)?(내용추가|내용|피드백)\s*[:：]\s*(.+)', text, re.IGNORECASE | re.DOTALL)
        if m:
            display_num = int(m.group(1))
            field = m.group(2)
            value = m.group(3).strip()
            return self._update_field(display_num, field, value)

        # ── 조회 ──
        list_patterns = [
            r'업무\s*(보여|리스트|목록|조회|현황)',
            r'전체\s*업무',
            r'리스트\s*업',
            r'모든\s*업무',
            r'업무\s*확인',
        ]
        is_list = any(re.search(p, text) for p in list_patterns)

        # "내 업무" 감지
        m_my = re.search(r'(내|나의)\s*업무', text)

        if m_my or is_list:
            tasks = get_active_tasks()
            if m_my and assignee_filter:
                tasks = [t for t in tasks
                         if t.get("assignee") and assignee_filter in t.get("assignee", "")]
            elif m_my:
                pass  # assignee_filter 없으면 전체 반환 (클라이언트에서 표시)

            count = len(tasks)
            if count == 0:
                return {
                    "type": "list",
                    "message": "📋 진행 중인 업무가 없습니다.",
                    "data": {"tasks": [], "count": 0}
                }

            # 담당자별 그룹
            from collections import defaultdict
            groups = defaultdict(list)
            for t in tasks:
                a = t.get("assignee") or "미정"
                groups[a].append(t)

            lines = [f"📋 **진행 중 업무 {count}건**\n"]
            for a, items in sorted(groups.items()):
                lines.append(f"👤 *{a}* ({len(items)}건)")
                for t in items:
                    due = t.get("due_at", "")[:10] if t.get("due_at") else "미정"
                    lines.append(f"  #{t['display_num']} {t['title']} | 마감: {due}")
                lines.append("")

            return {
                "type": "list",
                "message": "\n".join(lines),
                "data": {"tasks": tasks, "count": count}
            }

        # ── 등록: "업무지시", "업무 등록" 등 ──
        register_patterns = [
            r'업무\s*(지시|등록|추가|생성|만들)',
            r'등록\s*(해|하)',
            r'새\s*업무',
        ]
        is_register = any(re.search(p, text) for p in register_patterns)

        # 제목:XXX 담당:XXX 패턴 감지
        has_fields = bool(re.search(r'제목\s*[:：]', text)) or \
                     bool(re.search(r'담당\s*[:：]', text))

        if is_register or has_fields:
            title, assignee, due, priority, content = parse_text(text)
            if not title:
                return {
                    "type": "error",
                    "message": "❌ 제목을 추출할 수 없습니다.\n`제목:XXX 담당:XXX 마감:YYYY-MM-DD` 형식으로 입력해주세요."
                }

            room = get_room_by_chat_id("dashboard")
            if not room:
                room = upsert_room("dashboard", "web", "대시보드")

            task = create_task(
                room["id"],
                title=title,
                summary=content or title,
                due_at=due,
                assignee=assignee,
                priority=priority or "중간",
            )

            due_str = due or "미정"
            a_str = assignee or "미정"
            p_str = priority or "중간"
            return {
                "type": "register",
                "message": (
                    f"📋 **#{task['display_num']} 등록 완료!**\n"
                    f"제목: {title}\n"
                    f"담당: {a_str}\n"
                    f"마감: {due_str}\n"
                    f"우선순위: {p_str}"
                ),
                "data": {
                    "id": task["id"],
                    "display_num": task["display_num"],
                    "title": title,
                    "assignee": a_str,
                    "due_at": due_str,
                }
            }

        # ── 도움말 ──
        return {
            "type": "help",
            "message": (
                "🤖 **브랜업 에이전트 명령어**\n\n"
                "**업무 등록:**\n"
                "`업무지시 제목:XXX 담당:XXX 마감:YYYY-MM-DD`\n\n"
                "**업무 조회:**\n"
                "`업무 보여줘` / `전체 업무` / `내 업무`\n\n"
                "**업무 완료/삭제:**\n"
                "`N번 완료` / `N번 삭제`\n\n"
                "💡 카드 클릭 → 모달에서 상세 편집 가능"
            )
        }

    def _update_field(self, display_num, field, value):
        """#N 내용추가 / #N 내용 / #N 피드백 처리"""
        conn = get_conn()
        row = conn.execute(
            "SELECT * FROM tasks WHERE display_num=?", (display_num,)
        ).fetchone()
        if not row:
            return {
                "type": "error",
                "message": f"❌ #{display_num} 업무를 찾을 수 없습니다."
            }
        task = dict(row)

        if field == "내용추가":
            current = task.get("summary") or ""
            new_summary = (current + "\n" + value).strip()
            update_task(task["id"], summary=new_summary)
            self._refresh_dashboard()
            return {
                "type": "update",
                "message": f"📝 #{display_num} '{task['title']}' 내용 추가 완료\n> {value}"
            }
        elif field == "내용":
            update_task(task["id"], summary=value)
            self._refresh_dashboard()
            return {
                "type": "update",
                "message": f"📝 #{display_num} '{task['title']}' 내용 수정 완료\n> {value}"
            }
        elif field == "마감":
            update_task(task["id"], due_at=value, actor=self._actor())
            self._refresh_dashboard()
            return {
                "type": "update",
                "message": f"📅 #{display_num} '{task['title']}' 마감 변경 완료\n> {value}"
            }
        elif field == "피드백":
            update_task(task["id"], feedback=value)
            self._refresh_dashboard()
            return {
                "type": "update",
                "message": f"💬 #{display_num} '{task['title']}' 피드백 저장 완료\n> {value}"
            }
        return {"type": "error", "message": "알 수 없는 필드"}

    def _complete_task(self, display_num):
        conn = get_conn()
        row = conn.execute(
            "SELECT * FROM tasks WHERE display_num=?", (display_num,)
        ).fetchone()
        if not row:
            return {
                "type": "error",
                "message": f"❌ #{display_num} 업무를 찾을 수 없습니다."
            }
        task = dict(row)
        if task["status"] == "완료":
            return {
                "type": "error",
                "message": f"⚠️ #{display_num} '{task['title']}' 이미 완료된 업무입니다."
            }

        ts = now_iso()
        stage_flow.before_complete(task["id"], actor=self._actor())
        update_task(task["id"], status="완료", closed_at=ts,
                    actor=self._actor())
        return {
            "type": "complete",
            "message": f"✅ #{display_num} '{task['title']}' 완료 처리되었습니다!",
            "data": {"display_num": display_num}
        }

    def _delete_task(self, display_num):
        conn = get_conn()
        row = conn.execute(
            "SELECT * FROM tasks WHERE display_num=?", (display_num,)
        ).fetchone()
        if not row:
            return {
                "type": "error",
                "message": f"❌ #{display_num} 업무를 찾을 수 없습니다."
            }
        task = dict(row)
        delete_task(task["id"], actor=self._actor())
        return {
            "type": "delete",
            "message": f"🗑 #{display_num} '{task['title']}' 삭제되었습니다.",
            "data": {"display_num": display_num}
        }

    def log_message(self, format, *args):
        """조용한 로그"""
        pass


class BranupServer(ThreadingHTTPServer):
    """ThreadingHTTPServer: 요청마다 별도 스레드 → 파일 다운로드 등 느린 요청이
    다른 요청을 막아 Apache 프록시가 타임아웃(Error reading from remote server)나는 것 방지.

    allow_reuse_address(SO_REUSEADDR)는 윈도우에서 의미가 다르다. 리눅스는 TIME_WAIT
    소켓만 재사용하지만, 윈도우는 '이미 LISTEN 중인 포트를 가로채는 것'까지 허용한다.
    그래서 옛 서버가 살아있어도 새 서버가 조용히 바인딩에 성공하고, 두 프로세스가 같은
    포트에 공존한다. netstat/Get-NetTCPConnection 에는 승자 하나만 보이므로 포트 기준으로
    종료해도 뒤에 숨은 옛 프로세스가 남아, 새 코드를 배포해도 옛 API가 응답하게 된다.
    (실제로 운영에서 옛 프로세스가 2주간 살아남아 드랍존 API가 404를 냈다.)
    윈도우에서는 꺼서 중복 기동이 'address already in use'로 즉시 드러나게 한다.
    리눅스(deploy.sh)는 재시작 시 TIME_WAIT 때문에 바인딩이 막히지 않도록 기존 동작 유지.
    """
    allow_reuse_address = (os.name != "nt")


def _utf8_output():
    """로그를 파일로 받을 때 한글 윈도는 cp949 로 쓴다 — 이모지 한 글자에 서버가 죽는다.

    부팅 작업(deploy/start-services.ps1)만 파일로 받아서, 배포 때는 멀쩡하고
    재부팅한 날만 안 떴다(2026-12-30). 줄마다 내보내 로그도 바로 보이게 한다.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:      # pythonw 로 띄우면 없다
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


def main():
    _utf8_output()
    # 바깥은 Apache 만 통한다 — 0.0.0.0 으로 열면 내부망에서 포트로 바로 붙어 문을 돌아간다.
    bind = os.environ.get("BRANUP_BIND", "127.0.0.1")
    server = BranupServer((bind, PORT), APIHandler)
    if role.is_secondary():
        threading.Thread(target=watch_for_changes, daemon=True).start()
    print(f"🔌 브랜업 API 서버 시작: http://{bind}:{PORT}")
    print(f"   대시보드: http://localhost:{PORT}")
    print(f"   엔드포인트: /api/tasks/* | /api/agent")
    print(f"   종료: Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 서버 종료")
        server.server_close()


if __name__ == "__main__":
    main()
