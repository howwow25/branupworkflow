# 업무대시보드 접근 권한 (1단계) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 업무대시보드(watcher2)를 대문 로그인·출입 명단 없이는 열 수 없게 하고, 일반 직원은 남의 업무·프로젝트를 고칠 수 없게 하며, Ver1 을 닫는다.

**Architecture:** 대문에 「이 쿠키가 이 서비스를 쓸 수 있나」를 답하는 창구(`/api/auth/check`)를 하나 둔다. 업무대시보드는 모든 요청의 맨 앞에서 그 창구에 묻고(60초 캐시, `access.py`), 고치는 길마다 순수 함수 규칙(`permit.py`)으로 거른다. 화면은 아파치가 아니라 API 서버가 확인 후 내준다.

**Tech Stack:** portal = FastAPI + Next.js(vitest), branupworkflow = 표준 라이브러리 HTTP 서버 + SQLite + pytest, Apache 2.4.

**Spec:** `portal/docs/접근권한_설계.md` (승인 2026-12-17)

## Global Constraints

- 테스트는 portal venv 로: `D:\_work\bitbucket\Web_App\portal\backend\venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` (branupworkflow 는 그 폴더에서, portal 은 `portal\backend` 에서).
- git 은 `-c safe.directory=*` 를 붙인다. branupworkflow 는 **`watcher2` 브랜치**에 커밋. 부모 Web_App 저장소에는 커밋하지 않는다.
- 커밋 메시지는 한국어, 문제 먼저, 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- 쿠키 이름 `branup_sso`. 대문 내부 주소 `http://127.0.0.1:8003`. 로그인 화면 `/branup/portal/login`.
- 「관리자」 = 대문 역할 `ADMIN`. `roster.MANAGERS` 는 권한 판단에 쓰지 않는다.
- 담당자 비교는 쉼표로 쪼갠 뒤 **정확히 일치**. 특수값 `모두`, `미정`.
- 「127.0.0.1 에서 왔으니 통과」를 어떤 길에도 두지 않는다.
- 새 DB 칸을 더하지 않는다 — 등록한 사람은 `task_events` 의 `등록` 줄에서 읽는다 (ruling: 설계의 `created_by_uid` 칸 대신. 이 앱은 공유 DB 칸 추가로 사고가 난 이력이 있다, `docs/adr/0003`).

## Review Focus

1. 포털이 꺼져 있을 때 — 로그인 확인을 못 하면 **막는다**(503). 화면은 「잠시 뒤 다시」를 보인다. 통과시키면 안 된다.
2. 짝(업무대시보드 이름)이 없는 직원 — 보기는 되고 고치기는 전부 403, 관리자는 짝 없이도 전부 된다.
3. 담당자 `"이향석, 최유미"` 처럼 쉼표 목록, 그리고 `"이향"` 처럼 부분 문자열인 이름 — 부분 일치로 통과하면 안 된다.
4. `scope=following` 수정·삭제 — 그 회차를 고칠 수 있는 사람만, 이후 회차까지 번진다.
5. 반복 보충으로 생긴 회차(`auto`) — 등록 줄에 사람이 없으므로 같은 시리즈의 가장 이른 사람 등록 줄을 따른다.

---

### Task 1: 대문 — `GET /api/auth/check`

**Files:**
- Modify: `portal/backend/routers/auth.py`
- Test: `portal/backend/tests/test_auth_check.py`

**Interfaces:**
- Produces: `GET /api/auth/check?service=<code>` →
  200 `{"id": int, "name": str, "role": "ADMIN"|"BRANUP"|"CLIENT", "watcher_name": str|null}`,
  401 로그인 없음/정지 계정, 403 명단에 없음 또는 바이어, 422 `service` 빠짐.

- [ ] **Step 1: 실패하는 시험** — `test_auth_check.py` (기존 `conftest.py` 의 사용자·로그인 픽스처를 쓴다):
  - `test_쿠키없으면_401`
  - `test_명단에_없으면_403` — `enforce_access=1` 서비스, 허용 줄 없음
  - `test_명단에_있으면_200_과_신원` — `body == {"id": u.id, "name": u.name, "role": "BRANUP", "watcher_name": <짝 이름 또는 None>}`
  - `test_관리자는_명단없이_200`
  - `test_손님은_적힌_서비스만` — `PORTAL_GUESTS` 에 적힌 code 200, 다른 code 403
  - `test_바이어는_403` — CLIENT 이고 손님 목록에 없음
- [ ] **Step 2:** 실행 → 404 로 실패 확인.
- [ ] **Step 3: 구현** `def check_service(service: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict`. 손님(`guest_services(email) is not None`)이면 `service in guests` 만 본다. 아니면 `INTERNAL_ROLES` 확인 후 `can_use_service(db, user, service)`. `watcher_name` 은 `core.plan.watcher_name(db, user.id)`.
- [ ] **Step 4:** 실행 → 통과. 전체 `pytest -q` 도 통과.
- [ ] **Step 5: 커밋** (portal).

### Task 2: 대문 — 로그인 뒤 원래 자리로 (`next`)

**Files:**
- Create: `portal/frontend/src/lib/next-url.ts`
- Create: `portal/frontend/src/lib/next-url.test.ts`
- Modify: `portal/frontend/src/app/login/page.tsx`

**Interfaces:**
- Produces: `export function safeNext(raw: string | null): string | null`

- [ ] **Step 1: 실패하는 시험** (vitest):
  - `/branup/branup-watcher2/` → 그대로
  - `/branup/branup-watcher2/?x=1#a` → 그대로
  - `https://toffer.co.kr:8080/` → 그대로, `https://toffer.co.kr/branup/manual/` → 그대로
  - `null`, `''`, `//evil.com/x`, `/\\evil.com`, `https://evil.com/`, `https://toffer.co.kr.evil.com/`, `http://toffer.co.kr/`(http), `javascript:alert(1)`, `/api/x`(branup 밖) → `null`
- [ ] **Step 2:** `npm test` → 실패.
- [ ] **Step 3:** 구현. 경로면 `/branup/` 로 시작하고 `//`·`\` 가 없어야 한다. 절대 주소면 `URL` 로 풀어 `protocol === 'https:'` 이고 `hostname === 'toffer.co.kr'` 이어야 한다. 로그인 성공 후 `const n = safeNext(new URLSearchParams(location.search).get('next'))`, 있으면 `location.assign(n)`, 없으면 지금처럼 `router.replace('/')`. 이미 로그인된 채로 `/login?next=` 에 오면(새로 고침 등) 바꾸지 않는다 — 로그인 단추를 누를 때만.
- [ ] **Step 4:** `npm test` · `npm run typecheck` 통과.
- [ ] **Step 5: 커밋** (portal).

### Task 3: 대문 — 업무대시보드를 Ver2 로 읽고 열쇠를 붙인다

**Files:**
- Modify: `portal/backend/core/config.py` (`WATCHER_API` 기본값 → `http://127.0.0.1:8801`, 새 `WATCHER_SERVICE_KEY: str = os.getenv("WATCHER_SERVICE_KEY", "")`)
- Modify: `portal/backend/core/watcher.py:76-90` (`_get` 이 키가 있으면 `X-Branup-Service-Key` 머리를 붙인다)
- Modify: `portal/deploy/migrate.py` `SERVICES` 의 watcher `description` → `"대기·진행중·보고/결정·완료로 보는 업무 현황"`; `portal/schema.sql` 씨앗도 같게.
- Modify: `portal/deploy/preflight.py` — `WATCHER_SERVICE_KEY` 가 비면 경고(멈추지는 않음).
- Test: `portal/backend/tests/test_portal_watcher*.py` 또는 새 `test_watcher_key.py`

- [ ] **Step 1: 실패하는 시험** `test_열쇠를_머리에_싣는다` — `urlopen` 을 가로채 받은 `Request` 의 `X-branup-service-key` 가 설정값과 같음; `test_열쇠가_없으면_머리도_없다`; `test_기본_주소는_8801`.
- [ ] **Step 2:** 실패 확인. **Step 3:** 구현 (`urllib.request.Request(url, headers=...)`). **Step 4:** 전체 통과 (`test_deploy_scripts.py` 의 설명 문구 시험이 있으면 함께 고친다).
- [ ] **Step 5: 커밋** (portal).

### Task 4: 업무대시보드 — 대문에 묻는 문 (`access.py`)

**Files:**
- Create: `branupworkflow/access.py`
- Test: `branupworkflow/tests/test_access.py`

**Interfaces:**
- Consumes: Task 1 의 `/api/auth/check`.
- Produces:
  - `@dataclass(frozen=True) class Principal: uid: int; name: str; role: str; watcher_name: Optional[str]` 와 `Principal.admin -> bool` (`role == "ADMIN"`)
  - `class PortalDown(Exception)`
  - `def check(cookie_header: Optional[str]) -> Union[Principal, int]` — 통과면 `Principal`, 아니면 `401`/`403` (int). 포털이 답을 못 하면 `PortalDown`.
  - `def service_ok(key_header: Optional[str]) -> bool` — `hmac.compare_digest`, 환경변수 `BRANUP_SERVICE_KEY` 가 비면 언제나 False.
  - 상수 `PORTAL_CHECK = env BRANUP_PORTAL_CHECK or "http://127.0.0.1:8003/api/auth/check?service=watcher"`, `LOGIN_URL = env BRANUP_LOGIN_URL or "/branup/portal/login"`.
  - `def clear_cache() -> None`

- [ ] **Step 1: 실패하는 시험** — `test_stage_api.py` 의 가짜 포털 방식(쿠키 값 → 사람)으로 `/api/auth/check` 를 흉내:
  - `test_쿠키없으면_401` (포털에 묻지도 않는다 — 가짜 포털 호출 수 0)
  - `test_통과하면_Principal` — 필드 값 그대로, `admin` 판정
  - `test_403_을_돌려준다`
  - `test_포털이_꺼지면_PortalDown`, `test_포털_500_이면_PortalDown`
  - `test_답은_60초_캐시` — 같은 쿠키 두 번 → 포털 호출 1번; 401/403 도 캐시, PortalDown 은 캐시 안 함
  - `test_서비스키` — 빈 설정이면 어떤 값도 False, 맞는 값 True, 틀린 값 False
- [ ] **Step 2:** 실패 확인. **Step 3:** 구현 — `portal_login.py` 의 `token()` 과 캐시 방식을 그대로 따른다(같은 TTL 60, 최대 256). **Step 4:** 통과.
- [ ] **Step 5: 커밋** (watcher2).

### Task 5: 업무대시보드 — 모든 요청 앞의 문

**Files:**
- Modify: `branupworkflow/api_server.py` (`do_GET`/`do_POST`/`do_PATCH`/`do_DELETE` 첫 줄, `_cors_headers`, 새 `GET /api/me`)
- Test: `branupworkflow/tests/test_gate.py`; 기존 HTTP 시험들(`test_stage_api.py`, `test_actor_paths.py`, `test_delete.py` …)의 가짜 포털에 `/api/auth/check` 를 더한다.

**Interfaces:**
- Consumes: Task 4.
- Produces: `APIHandler._gate(self) -> Optional[Principal]` — 막았으면 응답을 이미 보내고 `None`. 통과면 `self.who = principal` 도 둔다(서비스 키 통과면 `self.who = None` 이고 반환값은 특별 값 `SERVICE`). `GET /api/me` → `{"uid","name","role","admin","watcher_name"}`.

규칙:
- 화면 경로(`/`, `/index.html`, `/dashboard.html`): 로그인 없음 → `302 Location: {LOGIN_URL}?next={quote("/branup/branup-watcher2/")}`; 403 → 짧은 한국어 HTML(「이 서비스를 쓸 권한이 없습니다. 관리자에게 요청하세요」, 대문 링크); PortalDown → 503 HTML.
- 그 밖(`/api/*`): 401·403·503 JSON `{"error": ...}`.
- 서비스 키: `GET /api/tasks/list` 와 `GET /api/task-events` **만**, 올바른 `X-Branup-Service-Key` 면 쿠키 없이 통과.
- `OPTIONS` 는 문 없이 204 그대로(데이터 없음). CORS `Access-Control-Allow-Origin: *` 를 지운다(세 곳: `_cors_headers`, `:355` 보고서 응답).
- `_actor()` 는 `self.who` 에서 `{"id": uid, "name": name}` 을 만든다 — 포털에 두 번 묻지 않는다.

- [ ] **Step 1: 실패하는 시험** `test_gate.py`:
  - `ROUTES` 표: 이 앱의 모든 경로(메서드, 경로) — Get 17 개, POST 19 개 + 단계 7 개, PATCH 2 개, DELETE 4 개 (계획 작성 시점 목록: 감사 보고서 §2). `test_쿠키없이_모든_경로_401_또는_302` 를 매개변수로.
  - `test_명단없는_직원은_모든_경로_403`
  - `test_화면은_로그인으로_302_하고_next_를_붙인다` — `Location` 이 `/branup/portal/login?next=%2Fbranup%2Fbranup-watcher2%2F`
  - `test_서비스키는_두_길만` — 키로 `/api/tasks/list`·`/api/task-events` 200, `/api/projects` 401, `POST /api/tasks` 401
  - `test_포털이_꺼지면_503`
  - `test_CORS_별표가_없다`
  - `test_api_me`
- [ ] **Step 2:** 실패 확인. **Step 3:** 구현. **Step 4:** 이 시험 + 전체 통과(기존 시험이 쿠키 없이 부르던 곳은 가짜 포털 쿠키를 싣게 고친다).
- [ ] **Step 5: 커밋** (watcher2).

### Task 6: 업무대시보드 — 누가 고치나 (`permit.py`)

**Files:**
- Create: `branupworkflow/permit.py`
- Modify: `branupworkflow/db.py` — 새 `def task_creator_uid(task_id: str) -> Optional[int]`
- Test: `branupworkflow/tests/test_permit.py`

**Interfaces:**
- Consumes: `Principal` (Task 4).
- Produces (모두 순수 함수, `task`/`project` 는 `dict`):
  - `names(value: Optional[str]) -> list[str]`
  - `can_edit_task(p: Principal, task: dict, creator_uid: Optional[int]) -> bool` — 관리자 / 짝 이름이 담당자에 있음 / `creator_uid == p.uid`
  - `can_progress_task(p, task, creator_uid) -> bool` — `can_edit_task` 이거나 (담당자에 `모두` 가 있고 짝 이름이 있음)
  - `can_claim(p, task, updates: dict) -> bool` — 담당자가 정확히 `미정` 이고, `updates` 의 키가 `{"assignee"}` 뿐이며 값이 짝 이름과 같음
  - `can_edit_project(p, project: dict) -> bool` — 관리자 / 짝 이름이 `assignees` 에 있음
  - `can_manage_rooms(p) -> bool`, `can_use_agent(p) -> bool` — 관리자만
  - `can_read_weekly(p, assignee: str) -> bool` — 관리자 / `assignee == 짝 이름`
  - `task_creator_uid`: 그 업무의 `등록` 줄 payload 의 `by_uid`. 그 줄이 `auto` 이거나 `by_uid` 가 없고 `series_id` 가 있으면, 같은 시리즈에서 `auto` 가 아닌 `등록` 줄 중 가장 이른 것의 `by_uid`. 없으면 `None`.

- [ ] **Step 1: 실패하는 시험** — 표 하나로:
  - 담당자 `"이향석, 최유미"` 에 짝 `최유미` → 수정 가능; 짝 `최유` → 불가(부분 일치 아님)
  - 짝 없음(`None`) + 관리자 아님 → 모든 `can_*` False; 짝 없음 + 관리자 → True
  - 남이 담당이지만 내가 등록 → `can_edit_task` True
  - 담당자 `모두` → `can_edit_task` False, `can_progress_task` True
  - 담당자 `미정`: `{"assignee": "최유미"}` → `can_claim` True; `{"assignee": "이향석"}` (짝이 최유미일 때) False; `{"assignee": "최유미", "title": "x"}` False
  - 프로젝트 `assignees` 에 이름 → True, 아니면 False
  - `task_creator_uid`: 사람 등록 → uid; 반복 회차(auto) → 시리즈 첫 사람 등록의 uid; 기록 없음 → None
- [ ] **Step 2:** 실패 확인. **Step 3:** 구현. **Step 4:** 통과.
- [ ] **Step 5: 커밋** (watcher2).

### Task 7: 업무대시보드 — 고치는 길마다 규칙을 건다

**Files:**
- Modify: `branupworkflow/api_server.py` (아래 표의 모든 처리기), `roster.py` (`MANAGERS` 를 지우거나 권한에서 떼고 주석)
- Test: `branupworkflow/tests/test_permit_api.py`

**Interfaces:**
- Consumes: Task 5 `self.who`, Task 6 함수들.
- Produces: 403 JSON `{"error": "담당자나 관리자만 고칠 수 있습니다"}` (프로젝트: 「프로젝트 담당자나 관리자만 …」, 관리자 전용: 「관리자만 할 수 있습니다」).

| 길 | 규칙 |
|---|---|
| `PATCH /api/tasks/<id>` | `can_edit_task`, 아니면 `can_claim`. `scope=following` 도 같은 판정 |
| `DELETE /api/tasks/<id>` (+following) | `can_edit_task` |
| `POST complete`·`uncomplete`·`dropzone`·`undropzone`·`start`·`unstart`·`report`·`report-cancel` | `can_progress_task` |
| `POST reopen-report` | `can_edit_task` |
| `POST approve`·`reject` | 지금 규칙(`may_decide`) 그대로 |
| `POST /api/tasks/<id>/series/stop`·`rename-mode` | `can_edit_task` |
| `POST /api/tasks/<id>/related`, `DELETE …/related/<n>` | `can_edit_task` |
| `POST /api/tasks/<id>/files` | `can_edit_task` |
| `DELETE /api/files/<id>` | 파일의 업무 → `can_edit_task`, 프로젝트 → `can_edit_project` |
| `POST /api/tasks`, `POST /api/projects`, `POST /api/projects/<id>/tasks` | 로그인·명단만 |
| `PATCH`/`DELETE /api/projects/<id>`, `POST …/files`, `…/dropzone`·`undropzone` | `can_edit_project` (`_editor` 검사 제거) |
| `POST /api/rooms` | `can_manage_rooms` |
| `POST /api/agent` | `can_use_agent` |
| `GET /api/weekly-report` | `can_read_weekly(p, assignee)` |

- [ ] **Step 1: 실패하는 시험** — 가짜 포털 사람: `admin`(ADMIN, 짝 이상원), `owner`(짝 이향석), `boss`(짝 정경원, 업무를 만들어 이향석에게 지시), `other`(짝 최유미), `nopair`(짝 없음). 표의 각 줄마다 「허용되는 사람 200/201, `other`·`nopair` 403」. 추가로 `test_미정_가져가기`, `test_모두_업무는_완료만`, `test_following_은_권한없으면_이후회차도_안바뀐다`, `test_빈_editor_로_프로젝트_상태를_못바꾼다`.
- [ ] **Step 2:** 실패 확인. **Step 3:** 구현 — 처리기마다 대상을 읽은 직후 한 줄로 판정. **Step 4:** 이 시험 + 전체 통과.
- [ ] **Step 5: 커밋** (watcher2).

### Task 8: 업무대시보드 — 구멍 막기와 Ver1 닫기 (서버 프로그램 쪽)

**Files:**
- Modify: `api_server.py:345-348` (보고서 이름), `api_server.py:1886-1889` (`0.0.0.0` → `127.0.0.1`, 환경변수 `BRANUP_BIND` 로 바꿀 수 있게)
- Modify: `deploy/env-defaults.ps1` — watcher2 분기에서 `BRANUP_ROLE`·`BRANUP_PEER_DIR` 를 **두지 않는다**(지운다), `BRANUP_DATA_DIR`·`BRANUP_WEB_DIR`·`8801`·`API_BASE` 는 그대로. 새로 `BRANUP_SERVICE_KEY` 는 서버 환경변수에서만 읽는다(파일에 값을 적지 않는다).
- Modify: `dashboard_html.py:1040-1050` — 「← Ver1」 단추 제거.
- Modify: `update-test.ps1` — 시험 인스턴스 포트 8801 → 8802.
- Modify: `.gitignore` + `git rm --cached .telethon.env telethon_session.session debug_session.session` (서버의 파일은 그대로 남는다 — `git rm --cached` 만).
- Test: `tests/test_role.py`, `tests/test_ver_switch.py`, `tests/test_boot_scripts.py`, `tests/test_test_env.py` 를 새 사실에 맞게; 새 `tests/test_reports_path.py`.

- [ ] **Step 1: 실패하는 시험**:
  - `test_보고서_이름에_역슬래시_거부` — `GET /api/reports/..%5C..%5Cx.md` → 400, `/api/reports/a%2Fb.md` → 400, 정상 이름 200
  - `test_서버는_127_에만_묶인다` — `main()` 이 만드는 서버 주소(또는 상수) 확인
  - `test_watcher2_는_주_인스턴스다` — env-defaults 문자열에 `BRANUP_ROLE = 'secondary'` 가 없음, `BRANUP_PEER_DIR` 를 지움
  - `test_Ver1_단추가_없다`
  - `test_시험_인스턴스는_8802`
  - `test_비밀파일이_저장소에_없다` — `git ls-files` 에 `.telethon.env`·`*.session` 없음
- [ ] **Step 2:** 실패 확인. **Step 3:** 구현. **Step 4:** 전체 통과.
- [ ] **Step 5: 커밋** (watcher2).

### Task 9: 업무대시보드 — 화면

**Files:**
- Modify: `branupworkflow/dashboard_html.py` (`<script>` 맨 앞, 업무 창 여는 함수)
- Test: `branupworkflow/tests/test_page_access.py` (구운 HTML 문자열 검사 — `test_stage_page.py` 방식)

규칙:
- `window.fetch` 를 감싼다: 응답 401 → `location.href = '/branup/portal/login?next=' + encodeURIComponent(location.pathname + location.search)`; 403 → 서버의 `error` 를 `alert` 로 한 번 보인다(본문은 `clone()` 으로 읽어 원래 처리기도 그대로 받게).
- 로드 때 `API + '/me'` 를 한 번 읽어 `ME` 에 둔다. 업무 창을 열 때 `ME.admin` 이 아니고 짝 이름이 담당자에 없으면 입력칸을 읽기 전용으로, 수정·삭제·파일 단추를 숨긴다. 「지시한 사람」은 화면이 모르므로 숨기지 않고 서버 403 이 막는다(설계가 맡긴 판단: 숨김 vs 흐림 → 숨김).
- 이미 대문에 `/auth/me` 를 묻는 코드(`dashboard_html.py:2557-2600`)는 `API + '/me'` 로 바꿔 한 번만 묻는다.

- [ ] **Step 1: 실패하는 시험** — 구운 HTML 에 `window.fetch` 감싸기, `'/branup/portal/login?next='`, `API + '/me'` 가 있음; `/branup/portal/api/auth/me` 호출이 더는 없음.
- [ ] **Step 2–4:** 실패 확인 → 구현 → 통과. headless Edge 로 `file://` 가 아닌 로컬 서버(가짜 포털 + api_server)에서 한 번 띄워 콘솔 오류가 없는지 본다.
- [ ] **Step 5: 커밋** (watcher2).

### Task 10: 아파치 — 화면도 서버 프로그램을 거치게, Ver1 은 넘기기

**Files:**
- Modify: `branupworkflow/apache-branup-watcher2.conf` — `ProxyPass "/branup/branup-watcher2/" "http://127.0.0.1:8801/"` (+Reverse) 하나로; 폴더 `<Directory …/branup-watcher2>` 는 `Require all denied`(구운 파일을 아파치가 직접 못 내준다); `Cache-Control` 블록은 서버가 머리를 붙이므로 지운다.
- Modify: `branupworkflow/apache-branup-watcher.conf` — `RedirectMatch 301 "^/branup/branup-watcher/(.*)$" "/branup/branup-watcher2/$1"`, 폴더 `<Directory …/branup-watcher>` 전체 `Require all denied`. **이 파일은 Ver1 의 8800 프록시를 담고 있지 않다** — 서버 설정의 그 줄을 지우는 것은 사용자 손작업 목록에 넣는다.
- Test: `tests/test_apache_conf_watcher2.py`, `tests/test_apache_conf.py`

- [ ] **Step 1: 실패하는 시험** — watcher2: 뿌리 ProxyPass 가 있고 `api/` 만 넘기는 줄은 없음, 폴더 `Require all denied`, `<Location` 없음 유지. watcher: 301 줄, 폴더 전체 거부.
- [ ] **Step 2–4.** **Step 5: 커밋** (watcher2). **main 브랜치에도** Ver1 폴더의 아파치 파일이 있다면 서버는 watcher2 폴더의 파일을 `Include` 하도록 손작업에 적는다 — main 브랜치는 더 고치지 않는다.

### Task 11: 문서와 배포 손작업

**Files:**
- Modify: `portal/docs/접근권한_설계.md` — 「Ruling」 반영: 등록한 사람은 `task_events` 에서 읽음(칸 추가 안 함), `auth/check` 는 204+머리 대신 200 JSON.
- Modify: `branupworkflow/README.md` 의 watcher2 표 (Ver1 닫힘), `CONTEXT.md` 에 「관리자」「지시한 사람」「가져가기」 낱말.
- Modify: `portal/CONTEXT.md` — 「업무대시보드에는 로그인이 없다」 류 문장을 고친다(ADR 0011 은 기록이라 그대로, 끝에 「2026-12-17 이후 로그인 있음」 한 줄).

- [ ] **Step 1:** 문서 수정. **Step 2:** 두 저장소 전체 시험 통과 확인. **Step 3: 커밋, push** (portal master, branupworkflow watcher2).
- [ ] **Step 4: 배포 전 확인 (서버 DB, 사용자에게 보임):** 대문 `ADMIN` 명단, `watcher` 서비스 허용 명단, 업무대시보드 짝이 없는 직원.
- [ ] **Step 5: 사용자 손작업 (한 줄씩, 관리자 PowerShell 새 창):**
  1. 두 `.env`/환경변수에 같은 `WATCHER_SERVICE_KEY` / `BRANUP_SERVICE_KEY` 값 넣기
  2. Ver1 끄기: `Watcher-Startup` 작업 사용 안 함 + 8800 프로세스 중지 — **Ver2 를 주 인스턴스로 올리기 전에** (반복 회차가 두 곳에서 생기지 않게)
  3. `cd …\branup-watcher2; .\update.ps1`, `cd C:\apps\portal; .\update.ps1`
  4. 아파치 설정 반영 + 서버 설정의 Ver1 8800 프록시 줄 삭제, `httpd -t`, 재시작
  5. 텔레그램 비밀값 새로 발급
- [ ] **Step 6: 배포 후 바깥 확인:** 시크릿 창(쿠키 없음)으로 `/branup/branup-watcher2/` → 로그인 화면, `/branup/branup-watcher2/api/projects` → 401, `/branup/branup-watcher/` → watcher2 로 넘어감.
