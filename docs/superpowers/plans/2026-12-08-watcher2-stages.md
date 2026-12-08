# branup-watcher2 단계 보기 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 업무를 대기·진행중·보고/결정·완료 단계로 보이는 branup-watcher2 를, 기존 대시보드를 건드리지 않고 같은 업무 DB 위에 만든다.

**Architecture:** `watcher2` 브랜치에서 기존 코드를 고친다. 단계 계산은 순수 모듈 `stage.py`, 단계 이동은 `stage_flow.py`, 인스턴스 설정(역할·화면 폴더·짝 폴더)은 `role.py` 에 둔다. 서버 두 번째 폴더가 `BRANUP_ROLE=secondary` 로 떠서 반복 보충·텔레그램을 끄고, 자기 화면과 기존 화면을 함께 굽는다.

**Tech Stack:** Python 3.11 표준 라이브러리(http.server, sqlite3), 구운 정적 HTML+JS, PowerShell 5.1 배포, pytest(portal venv 의 파이썬으로 돌린다).

**Spec:** `docs/superpowers/specs/2026-12-08-watcher2-stages-design.md`

## Global Constraints

- 기존 `status` 값(`진행중`·`완료`·`보류`)의 뜻과 쓰는 곳을 바꾸지 않는다.
- 새 칸 `stage`·`started_at`·`report_to`·`report_at` 은 `SCHEMA_VERSION` 을 올리지 않고 `PRAGMA table_info(tasks)` 로 없을 때만 `ALTER` 한다.
- `stage` 가 비면 **대기**. 단계 값 표기는 정확히 `대기`·`진행중`·`보고결정`.
- 장기지연 = 마감 경과일 > 7 (`LONG_DELAY_DAYS = 7`, D+8 부터). 대기만 장기지연 섹션으로 뺀다.
- 기록 종류(`task_events.event_type`) 이름: `시작`, `시작 취소`, `보고 요청`, `보고 승인`, `보고 반려`, `보고 취소`. 포털 `NOTIFY` 에 없는 이름이라 개발 중 알림이 안 나간다.
- 역할 기본값은 `primary` — 환경변수 없이 돌면 지금과 똑같이 동작해야 한다.
- 서버 콘솔은 cp949 — `.ps1` 의 출력 문자열에 `—`·이모지를 쓰지 않는다. 한글 `.ps1` 은 BOM 으로 저장한다.
- 시험은 `..\portal\backend\venv\Scripts\python -m pytest` 로 돌린다.

## Review Focus

1. **기존 코드가 만든 업무**(텔레그램·반복·기존 화면, `stage` 없음)가 watcher2 에서 대기로 보이고 아무 버튼이나 눌러도 터지지 않아야 한다 → Task 1·2 시험.
2. **이름 짝이 없는 사람·포털이 응답 없음**일 때 승인·반려가 500 이 아니라 403 으로 막혀야 한다 → Task 4·5 시험.
3. **대상을 본인으로·명단 밖 이름으로·빈 값으로** 지정하면 400 → Task 2 시험.
4. **드랍존·완료 상태의 업무에 시작/요청**을 누르면 400, 단계 칸은 그대로 → Task 2 시험.
5. **환경변수 없이 돈 기존 인스턴스**는 `index.html` 을 지금 자리에 굽고 반복 보충을 한다 → Task 3 시험.

---

### Task 1: 단계 계산 (`stage.py`)

**Files:**
- Create: `stage.py`
- Test: `tests/test_stage.py`

**Interfaces:**
- Produces:
  - `WAITING, DOING, REPORT = "대기", "진행중", "보고결정"`; `LONG_DELAY_DAYS = 7`
  - `stage_of(task: dict) -> str` — `"완료"`·`"드랍존"`·`WAITING`·`DOING`·`REPORT`
  - `place(task: dict, today: date) -> Placement` — `Placement(column: str, overdue: int | None, delayed: bool, long_delayed: bool)`; `column` ∈ `"waiting"`, `"doing"`, `"report"`, `"long_delayed"`, `"done"`, `"dropzone"`; `overdue` = 마감 경과일(마감 없으면 None, 안 지났으면 0 이하)
  - `due_badge(overdue: int | None) -> tuple[str, str]` — (글자, css) : None→("미정","nodue"), >0→("D+n","delayed"), 0→("D-DAY","today"), -1..-3→("D-n","urgent"), -4..-7→("D-n","soon"), 그 밖→("D-n","ok")

- [ ] **Step 1: 실패하는 시험** — 표로 묶는다:
  - `stage_of({"status":"진행중","stage":None}) == "대기"`, `stage=""` 도 대기, `stage="진행중"`→진행중, `stage="보고결정"`→보고결정, `status="완료"`(stage 무엇이든)→"완료", `status="보류"`→"드랍존", 모르는 stage 값 `"이상함"`→대기
  - `place`: 대기·마감 D+8 → column `long_delayed`, long_delayed True; 대기·D+7 → `waiting`, delayed True, long False; 진행중·D+30 → `doing`, delayed True, long True; 보고결정·D+9 → `report`, long True; 진행중·마감 없음 → `doing`, overdue None, delayed False; 완료 → `done`; 보류 → `dropzone`
  - `due_badge` 의 여섯 경우
- [ ] **Step 2:** `python -m pytest tests/test_stage.py` → FAIL (모듈 없음)
- [ ] **Step 3:** `stage.py` 구현. 날짜는 `due_at[:10]` 을 `date.fromisoformat`, 못 읽으면 None 취급.
- [ ] **Step 4:** 시험 통과 확인
- [ ] **Step 5:** 커밋 `업무가 마감일로만 묶이던 것 — 단계 계산(stage.py)`

### Task 2: 단계 칸과 단계 이동 (`db.py`, `stage_flow.py`)

**Files:**
- Modify: `db.py` (`_ensure_schema` 뒤에 `_ensure_stage_columns` 호출 — `get_conn()` 의 `_SCHEMA_READY` 블록 안)
- Create: `stage_flow.py`
- Test: `tests/test_stage_flow.py`

**Interfaces:**
- Consumes: `stage.WAITING/DOING/REPORT`, `stage.stage_of`
- Produces (`stage_flow.py`):
  - `class StageError(ValueError)` — 사람에게 보일 한국어 메시지
  - `start(task_id, *, actor=None) -> dict`
  - `unstart(task_id, *, actor=None) -> dict`
  - `request_report(task_id, to: str, note: str = "", *, actor=None) -> dict`
  - `approve(task_id, note: str = "", *, actor=None) -> dict`
  - `reject(task_id, reason: str, *, actor=None) -> dict`
  - `cancel_report(task_id, *, actor=None) -> dict`
  - `before_complete(task_id, *, actor=None) -> None` — 보고결정 중이면 `보고 취소` 기록 + `stage=진행중`, `report_to/report_at` 비움. 완료 경로가 상태를 바꾸기 **전에** 부른다.
  - 모두 바뀐 업무 dict 를 돌려준다. 없는 업무는 `LookupError`.
- `db.py`: `_ensure_stage_columns(conn)` — 네 칸 중 없는 것만 `ALTER TABLE tasks ADD COLUMN <칸> TEXT`.

규칙(스펙 「단계가 바뀌는 길」 그대로):

| 함수 | 허용 단계 | 쓰는 값 | 기록 |
|---|---|---|---|
| start | 대기 | stage=진행중, started_at=now(비었을 때만) | `시작` |
| unstart | 진행중 | stage=대기 (started_at 유지) | `시작 취소` |
| request_report | 대기·진행중 | stage=보고결정, report_to, report_at=now, started_at=now(비었을 때만) | `보고 요청` {to, note} |
| approve | 보고결정 | `db.update_task(status="완료", closed_at=now)` 후 stage=진행중, report_to/at 비움 | `보고 승인` {note} (+ update_task 가 남기는 `완료`) |
| reject | 보고결정 | stage=진행중, report_to/at 비움 | `보고 반려` {reason} |
| cancel_report | 보고결정 | stage=진행중, report_to/at 비움 | `보고 취소` |

- 허용 단계가 아니면(완료·드랍존 포함) `StageError`.
- `request_report`: `to` 를 strip·NFC 정규화. 빈 값, 담당자 목록(`assignee` 를 `,` 로 나눈 것)에 든 이름, `roster.ROSTER - roster.RESIGNED` 밖 이름 → `StageError`.
- `reject`: 사유 strip 후 빈 값 → `StageError`.
- 칸 쓰기는 한 트랜잭션의 `UPDATE tasks SET ... , updated_at=now_iso()` (이 칸들은 `update_task` 허용 목록에 넣지 않는다 — 기존 화면의 PATCH 가 건드릴 길을 만들지 않는다). 기록은 `db.add_event(..., by=actor)`.

- [ ] **Step 1: 실패하는 시험** (`tests/test_stage_flow.py`, `test_actor_paths.py` 처럼 `db.create_task` 로 만든다):
  - 옛 표에 칸이 없을 때 `get_conn()` 이 네 칸을 더한다 — 임시 DB 를 칸 없이 만들고 `_SCHEMA_READY=False` 로 되돌려 확인
  - 새로 만든 업무 `stage_of` == 대기
  - start → stage 진행중, started_at 채움, 기록 `시작`; 두 번째 start → StageError
  - unstart → 대기, started_at 그대로
  - request_report(to=명단의 다른 사람) → 보고결정, report_to, 기록 payload `to`; 대기에서 요청하면 started_at 도 채움
  - request_report: to="" / to=담당자 본인 / to="없는사람" → StageError, 단계 그대로
  - approve → status 완료, closed_at, stage 진행중, report_to None, 기록 `보고 승인`·`완료` 둘 다
  - reject(reason="") → StageError; reject("다시") → 진행중, 기록 payload `reason`
  - cancel_report → 진행중, 기록 `보고 취소`
  - before_complete: 보고결정 업무 → 진행중·report_to None·기록 `보고 취소`; 진행중 업무 → 아무 기록 없음
  - 드랍존(`update_task(status="보류")`) 업무에 start → StageError
  - **공존**: 보고결정 업무에 기존 길 `update_task(status="보류")` 후 `update_task(status="진행중")` → stage 여전히 보고결정
- [ ] **Step 2:** 실패 확인
- [ ] **Step 3:** `db._ensure_stage_columns`, `stage_flow.py` 구현
- [ ] **Step 4:** 이 시험과 전체 시험 통과
- [ ] **Step 5:** 커밋 `진행 중인 일을 기록할 곳이 없던 것 — 단계 칸과 단계 이동`

### Task 3: 인스턴스 역할 (`role.py`) — 화면 폴더·반복 보충·짝 굽기·바뀜 감지

**Files:**
- Create: `role.py`
- Modify: `dashboard_html.py:11-15,4246-4255` (출력 위치), `api_server.py` (`_refresh_dashboard`, `/api/tasks/list` 의 `backfill_series()`, 주간리포트 텔레그램 전송·`/api/agent` 텔레그램 길, `main()` 에서 감시 스레드)
- Test: `tests/test_role.py`

**Interfaces:**
- Produces (`role.py`, 모두 호출 때 `os.environ` 을 읽는다):
  - `is_secondary() -> bool` — `BRANUP_ROLE == "secondary"`
  - `web_dir(data_dir: Path) -> Path` — `BRANUP_WEB_DIR` 가 있으면 그것, 없으면 `data_dir.parent`
  - `peer_bake_command() -> tuple[list[str], dict] | None` — `BRANUP_PEER_DIR` 가 있으면 `([sys.executable, <peer>/dashboard_html.py], env)`, env 는 `BRANUP_DATA_DIR=<peer>/data`, `BRANUP_API_PORT=BRANUP_PEER_PORT 또는 "8800"`, `BRANUP_API_BASE=BRANUP_PEER_API_BASE 또는 "/branup/branup-watcher/api"`, `BRANUP_SKIP_BACKFILL=1`, 그리고 `BRANUP_ROLE`·`BRANUP_WEB_DIR`·`BRANUP_PEER_*` 는 **뺀다**
  - `db_fingerprint(conn) -> tuple` — `(MAX(tasks.updated_at), COUNT(tasks), MAX(task_events.created_at), COUNT(task_deletions))`
- `dashboard_html.py`: `OUTPUT_PATH`·`index_path` 를 `role.web_dir(Path(DATA_DIR))` 아래로. `dashboard.html` 도 거기에.
- `api_server.py`:
  - secondary 면 `/api/tasks/list` 와 굽기 전 `backfill_series()` 를 부르지 않는다. 반복 업무 **새로 만들기**(`:1140` 근처)는 그대로 둔다.
  - `_refresh_dashboard` 는 자기 굽기 뒤 `peer_bake_command()` 가 있으면 그것도 띄운다(같은 `_BAKING` 목록으로 겹침 방지).
  - secondary 면 주간리포트 텔레그램 전송과 `/api/agent` 의 텔레그램 길은 `{"error": "기존 대시보드에서 하세요"}` 403.
  - secondary 면 `main()` 이 데몬 스레드를 띄워 60초마다 `db_fingerprint` 를 보고 바뀌었으면 `_refresh_dashboard` 와 같은 굽기를 한다(자기 화면만).

- [ ] **Step 1: 실패하는 시험**:
  - 환경변수 없음 → `is_secondary()` False, `web_dir(p) == p.parent`, `peer_bake_command()` None
  - `BRANUP_WEB_DIR=X` → `web_dir == X`
  - `BRANUP_PEER_DIR=P` → 명령의 스크립트가 `P/dashboard_html.py`, env 의 `BRANUP_DATA_DIR == P/data`, `BRANUP_ROLE` 없음, `BRANUP_WEB_DIR` 없음, `BRANUP_SKIP_BACKFILL == "1"`
  - `db_fingerprint` 가 업무 하나 고치면 바뀐다
  - 굽기 출력: `BRANUP_WEB_DIR` 를 임시 폴더로 주고 `dashboard_html.py` 를 서브프로세스로 돌리면 거기에 `index.html` 이 생기고 `DATA_DIR.parent/index.html` 은 안 생긴다
  - secondary 에서 `GET /api/tasks/list` 가 `backfill_series` 를 부르지 않는다(`monkeypatch` 로 세는 함수로 바꿔 0 회), primary 에서는 1 회
- [ ] **Step 2:** 실패 확인
- [ ] **Step 3:** 구현
- [ ] **Step 4:** 전체 시험 통과
- [ ] **Step 5:** 커밋 `watcher2 가 기존 화면을 덮어쓰고 반복을 두 번 채울 수 있던 것 — 인스턴스 역할`

### Task 4: 승인자 본인 확인 — 포털 짝 이름

**Files:**
- Modify (portal 저장소, master): `portal/backend/routers/auth.py` — `GET /api/auth/watcher-name` → `{"watcher_name": str | null}` (`current_user`, `core.plan.watcher_name(db, user.id)`). `MeOut` 에 얹지 않는다(파일의 기존 원칙).
- Test (portal): `portal/backend/tests/test_watcher_name.py` — 짝 있으면 이름, 없으면 null, 로그인 없으면 401
- Modify: `branupworkflow/portal_login.py` — `PORTAL_WATCHER = env BRANUP_PORTAL_WATCHER 또는 PORTAL_ME 의 "/me" 를 "/watcher-name" 으로 바꾼 주소`; `watcher_name(cookie_header) -> str | None` (토큰별 캐시, 404·연결 실패면 None)
- Create in `stage_flow.py`: `may_decide(task: dict, actor: dict | None, watcher: str | None) -> bool` — actor None → False; `report_to` 가 `watcher` 와 같거나(짝이 있을 때), 짝이 None 이면 `actor["name"]` 과 같을 때 True. 비교는 strip·NFC.
- Test: `tests/test_stage_flow.py` 에 `may_decide` 표 시험 추가

- [ ] **Step 1:** 포털 시험 작성 → 실패 → 구현 → 통과 → portal 전체 `pytest -q` 통과 → portal 커밋·푸시 `업무대시보드가 승인자 본인을 알 길이 없던 것 — /api/auth/watcher-name`
- [ ] **Step 2:** `may_decide` 표 시험(짝=report_to → True, 짝이 다른 이름 → False even if 포털 이름 == report_to, 짝 None·포털 이름 == report_to → True, actor None → False) → 실패 → 구현 → 통과
- [ ] **Step 3:** `portal_login.watcher_name` 시험(가짜 포털로 200·404·401) → 실패 → 구현 → 통과
- [ ] **Step 4:** 커밋 `승인·반려를 대상 본인만 하게 — 포털 짝 이름으로 확인`

### Task 5: 단계 API

**Files:**
- Modify: `api_server.py` (`do_POST` 라우팅, 완료 핸들러 `:573`, 명령창 완료 `:1687` 근처)
- Test: `tests/test_stage_api.py` (`test_actor_paths.py` 의 가짜 포털·`base` 고정물 모양을 따르고, 가짜 포털은 `/api/auth/watcher-name` 도 답한다)

**Interfaces:**
- Consumes: Task 2 의 함수들, Task 4 의 `may_decide`, `portal_login.watcher_name`
- Produces (모두 POST, JSON 응답 = 바뀐 업무 dict, 실패는 `{"error": 메시지}`):
  - `/api/tasks/<id>/start`, `/api/tasks/<id>/unstart`
  - `/api/tasks/<id>/report` body `{"to": str, "note": str}`
  - `/api/tasks/<id>/approve` body `{"note": str}`
  - `/api/tasks/<id>/reject` body `{"reason": str}`
  - `/api/tasks/<id>/report-cancel`
  - 상태 코드: 없는 업무 404, `StageError` 400, approve/reject 에서 `may_decide` False 403 (`"보고/결정 대상만 처리할 수 있습니다"`)
  - 성공하면 `_refresh_dashboard()`
- 기존 `/complete` 와 명령창 완료는 상태를 바꾸기 전에 `stage_flow.before_complete` 를 부른다.

- [ ] **Step 1: 실패하는 시험**: start→진행중; report(to 다른 직원)→보고결정; 대상 쿠키로 approve→완료; 다른 사람 쿠키로 approve→403·단계 그대로; 쿠키 없이 reject→403; reject 사유 없음→400; 없는 업무→404; 보고결정 업무에 `/complete`→완료 + 기록 `보고 취소`; `/api/tasks/list` 응답에 `stage`·`report_to` 키가 있다
- [ ] **Step 2:** 실패 확인
- [ ] **Step 3:** 구현
- [ ] **Step 4:** 전체 시험 통과
- [ ] **Step 5:** 커밋 `시작·보고/결정을 누를 길이 없던 것 — 단계 API`

### Task 6: 화면 — 단계 칸·카드·타일·버튼

**Files:**
- Modify: `dashboard_html.py` (`MODAL_FIELDS` 에 `stage`, `started_at`, `report_to`, `report_at` 추가; `render()` 의 `group_tasks`·`columns`·숫자 타일; `render_card`; 장기지연 섹션; 모달 버튼·JS; secondary 면 주간리포트 보내기·에이전트 버튼을 숨기고 안내)
- Test: `tests/test_stage_page.py`

**Interfaces:**
- Consumes: `stage.place`, `stage.due_badge`, `role.is_secondary`, Task 5 API 주소
- Produces: `group_by_stage(tasks: list[dict], today: date) -> dict[str, list[tuple[dict, Placement]]]` (키: `waiting`, `doing`, `report`, `long_delayed`) — 칸 안은 `overdue` 큰 것(급한 것) 먼저, 마감 없음은 맨 뒤

화면 결정(스펙 「화면」):
- 칸 네 개 순서: `⬜ 대기`, `▶ 진행중`, `🗣 보고/결정`, `✅ 완료(최근 7일)` — 완료 칸은 `closed_at` 이 오늘 포함 7일 안인 완료 업무. 기존 완료 접이식 섹션·드랍존 섹션은 그대로.
- 장기지연 섹션은 `group_by_stage(...)["long_delayed"]` (대기만).
- 카드: 기존 카드에 마감 배지(`due_badge`), `delayed` 면 빨간 `지연` 칩, `long_delayed` 면 `장기지연` 칩, 진행중이면 `▶ 시작 MM/DD`, 보고결정이면 `→ 대상 · 요청 MM/DD`.
- 숫자 타일: 대기, 진행중, 보고/결정, 지연(단계 무관 마감 지난 미완료), 장기지연, 드랍존, 그리고 `내가 처리할 결정 n` — 화면이 `/auth/watcher-name`(포털)으로 짝 이름을 받아 `report_to` 가 그 이름인 카드 수를 센다. 누르면 그 카드만 보이는 필터.
- 모달 버튼(단계에 맞게만 보인다): 대기 `▶ 시작`·`🗣 보고/결정 요청`; 진행중 `⏸ 대기로`·`🗣 보고/결정 요청`; 보고결정 `✔ 승인`·`✖ 반려`(대상 본인에게만 보임)·`↩ 요청 취소`. 요청은 대상 선택(`ROSTER_NAMES` 에서 담당자 뺀 목록) + 메모 입력을 모달 안에 펼쳐서, 반려는 `prompt` 로 사유를 받는다. 응답 오류는 `showToast(error, true)`.
- 상세 이력에 새 기록 종류가 이름 그대로 보이면 된다(기존 이력 렌더러 사용).

- [ ] **Step 1: 실패하는 시험**: `group_by_stage` — 대기·진행중·보고결정·장기지연(대기 D+8) 분류와 진행중 D+30 이 doing 에 남음, 정렬; 굽기 서브프로세스로 만든 `index.html` 에 `data-col="waiting"`·`"doing"`·`"report"`·`"done7"` 칸이 있고, 진행중 업무 제목이 `data-col="doing"` 칸 안에 있다; secondary 굽기 결과에 주간리포트 보내기 버튼이 없다
- [ ] **Step 2:** 실패 확인
- [ ] **Step 3:** 구현
- [ ] **Step 4:** 전체 시험 통과 + 로컬에서 `BRANUP_ROLE=secondary` 로 API 를 띄워 화면을 열고(가능하면 headless 캡처) 시작→요청→승인 한 바퀴를 손으로 확인
- [ ] **Step 5:** 커밋 `진행 중인 일이 마감 칸에 묻히던 것 — 단계 칸 화면`

### Task 7: 배포 — 두 번째 폴더로 띄우기

**Files:**
- Create: `deploy/env-defaults.ps1` (BOM) — 폴더 이름이 `branup-watcher2` 면: `BRANUP_ROLE=secondary`, `BRANUP_API_PORT=8801`, `BRANUP_API_BASE=/branup/branup-watcher2/api`, `BRANUP_DATA_DIR=<형제 branup-watcher>\data`, `BRANUP_WEB_DIR=<이 폴더>`, `BRANUP_PEER_DIR=<형제 branup-watcher>`, `$TaskName='Watcher2-Startup'`, `$Branch='watcher2'`. 그 밖: 지금 값(`<이 폴더>\data`, 8800, `/branup/branup-watcher/api`, `Watcher-Startup`, `main`). 이미 정해진 환경변수는 덮지 않는 지금 규칙은 포트·주소에만 유지.
- Modify: `update.ps1` (환경변수 블록을 `. .\deploy\env-defaults.ps1` 로, `reset --hard origin/$Branch`, 작업 이름 경고에 `$TaskName`), `deploy/start-services.ps1`, `deploy/register-tasks.ps1` (같은 파일을 읽는다)
- Create: `apache-branup-watcher2.conf` (기존 conf 를 본떠 경로·포트만 바꿈: 프록시 `/branup/branup-watcher2/api` → `http://localhost:8801/api`, 캐시 헤더, `logs|deploy|data` 막기)
- Modify: `tests/test_boot_scripts.py` (두 스크립트가 `env-defaults.ps1` 을 읽는지, 데이터 폴더 규칙이 거기 한 곳에만 있는지), `tests/test_apache_conf.py` (watcher2 conf 도 같은 규칙 검사), `README.md` (watcher2 설치 절차)

- [ ] **Step 1:** 시험 고치기 → 실패 확인
- [ ] **Step 2:** 구현 (ps1 는 BOM, 출력 문자열 ASCII/한글만)
- [ ] **Step 3:** 전체 시험 통과 + `powershell -NoProfile -Command "[ScriptBlock]::Create((Get-Content deploy\env-defaults.ps1 -Raw))"` 로 구문 확인
- [ ] **Step 4:** 커밋 `watcher2 를 서버에 띄울 방법이 없던 것 — 두 번째 폴더 배포`

### Task 8: 마무리

- [ ] `CONTEXT.md` 에 용어 추가: **단계**(대기·진행중·보고/결정), **시작**(실제 착수 기록, 착수일과 구별), **보고/결정 대상**. `api_server.py` 머리 주석의 엔드포인트 목록 갱신, `_actor()` 주석의 「권한 판단에 쓰지 않는다」를 「승인·반려에만 쓴다」로.
- [ ] 바뀐 파일에서 TODO·skip·빈 분기 검사
- [ ] 전체 시험, 새 리뷰어(가장 강한 모델)로 브랜치 전체 검토, 지적 반영
- [ ] `git push origin watcher2`, 사용자에게 서버 설치 명령 안내
