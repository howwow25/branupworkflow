"""단계 칸 화면 — 업무가 제 단계 칸에 그려지는가.

진행 중인 일이 마감 칸에 묻히던 것을 고치는 화면이다. 오래 끈 진행중 업무가
장기지연 섹션으로 **사라지면 안 된다.**
"""
import inspect
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

import dashboard_html
import db
import stage_flow

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 8)


def _t(title, st=None, due=None):
    return {"title": title, "status": "진행중", "stage": st, "due_at": due}


def test_group_by_stage():
    tasks = [
        _t("대기·여유", None, "2026-12-30"),
        _t("대기·장기지연", None, "2026-11-20"),
        _t("진행·오래", "진행중", "2026-11-08"),
        _t("진행·마감없음", "진행중", None),
        _t("진행·급함", "진행중", "2026-12-09"),
        _t("보고", "보고결정", "2026-12-10"),
    ]
    g = dashboard_html.group_by_stage(tasks, TODAY)
    names = {k: [t["title"] for t, _ in v] for k, v in g.items()}
    assert names["waiting"] == ["대기·여유"]
    assert names["long_delayed"] == ["대기·장기지연"]
    # 급한 것 먼저, 마감 없음은 맨 뒤 — 오래 끈 진행중도 제 칸에 남는다
    assert names["doing"] == ["진행·오래", "진행·급함", "진행·마감없음"]
    assert names["report"] == ["보고"]


def _section(html, col):
    start = html.index(f'data-col="{col}"')
    nxt = html.find('<div class="column"', start + 1)
    return html[start: nxt if nxt != -1 else len(html)]


@pytest.fixture()
def baked(tmp_path):
    room = db.upsert_room("page-room", "web", "화면 시험")
    soon = (date.today() + timedelta(days=5)).isoformat()
    doing = db.create_task(room["id"], title="진행중인일XYZ", assignee="이향석",
                           due_at=soon)
    stage_flow.start(doing["id"])
    rep = db.create_task(room["id"], title="결정기다림XYZ", assignee="이향석",
                         due_at=soon)
    stage_flow.request_report(rep["id"], "정경원")
    db.create_task(room["id"], title="아직안함XYZ", assignee="이향석", due_at=soon)

    def bake(**extra):
        web = tmp_path / ("web-" + "-".join(extra) if extra else "web")
        web.mkdir(exist_ok=True)
        env = {**os.environ, "BRANUP_WEB_DIR": str(web),
               "BRANUP_SKIP_BACKFILL": "1", "PYTHONIOENCODING": "utf-8", **extra}
        env.pop("BRANUP_API_URL", None)
        r = subprocess.run([sys.executable, str(ROOT / "dashboard_html.py")],
                           env=env, capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
        return (web / "index.html").read_text(encoding="utf-8")
    return bake


def test_업무가_제_단계_칸에_그려진다(baked):
    html = baked()
    for col in ("waiting", "doing", "report", "done7"):
        assert f'data-col="{col}"' in html
    assert "진행중인일XYZ" in _section(html, "doing")
    assert "결정기다림XYZ" in _section(html, "report")
    assert "아직안함XYZ" in _section(html, "waiting")
    assert 'data-report-to="정경원"' in _section(html, "report")
    for gone in ('data-col="today"', 'data-col="d3"', 'data-col="upcoming"'):
        assert gone not in html


def test_watcher2_는_에이전트만_감추고_주간리포트는_둔다(baked):
    """에이전트는 텔레그램을 쓰므로 Ver1 만 한다. 주간리포트는 내려받는 파일이라
    Ver2 에서도 만든다 (2026-12-10)."""
    assert 'id="weeklyReportBtn"' in baked()
    html = baked(BRANUP_ROLE="secondary")
    assert 'id="weeklyReportBtn"' in html
    assert "주간리포트는 기존 대시보드에서" not in html
    assert 'class="agent-fab' not in html


def test_주_선택_창은_업무_칸을_전부_숨긴다():
    """업무 창을 빌려 쓰므로 칸을 골라 숨기면 새 칸(반복·연관업무)과 단계 버튼이
    새어 나온다 — 실제로 Ver2 에서 「취소」 가 둘 떴다 (2026-12-10)."""
    import dashboard_html
    src = inspect.getsource(dashboard_html)
    fn = src[src.index("function requestWeeklyReport()"):src.index("function doRequestWeeklyReport(")]
    assert "Array.from(body.children).forEach" in fn
    assert "Array.from(actions.children).forEach" in fn
    assert ".edit-title').parentElement.style.display" not in fn


def test_단계_버튼의_따옴표가_살아_있다(baked):
    """구운 f-문자열이 `\'` 를 `'` 로 먹으면 onclick 이 깨져 버튼이 안 눌린다
    (2026-12-08 실제로 그랬다 — 시험은 통과하고 화면만 죽었다)."""
    html = baked()
    assert r"""onclick="stageAction(\'' + id + '\', \'start\')">""" in html
    assert r"""onclick="approveTask(\'' + id + '\')">""" in html
    assert r"""onclick="stageAction('' + id""" not in html


def test_모달_머리는_단계를_보인다(baked):
    """`status` 는 끝나지 않은 업무면 늘 「진행중」이라, 보고/결정 중인 업무도
    「상태: 진행중」으로 보였다."""
    html = baked()
    assert "'<strong>단계:</strong> ' + stageName(task)" in html
    assert "'<strong>상태:</strong> ' + (task.status" not in html


def test_모달이_단계_이력을_그린다():
    """반려 사유가 화면에 보여야 반려된 사람이 고칠 수 있다(설계 118~121줄)."""
    src = (ROOT / "dashboard_html.py").read_text(encoding="utf-8")
    assert "stage_log" in src
    m = src.split("function renderStageLog", 1)
    assert len(m) == 2, "renderStageLog 가 없다"
    body = m[1].split("\n}}", 1)[0]
    assert "escHtml(e.reason" in body and "escHtml(e.note" in body


def test_내장_JSON_이_스크립트를_끊지_않는다():
    """업무 글에 `</script>` 가 있으면 화면에 박힌 JSON 이 거기서 끊기고 뒤의 글이
    스크립트로 돈다. 제목·내용은 원래 그랬고, 반려 사유·메모가 더해졌다."""
    room = db.upsert_room("xss-room", "web", "xss")
    bad = "</script><script>window.__pwned=1</script>"
    t = db.create_task(room["id"], title="제목" + bad, assignee="이향석", summary=bad)
    stage_flow.request_report(t["id"], "정경원", bad)
    stage_flow.reject(t["id"], bad, actor={"id": 1, "name": "정경원"})
    html = dashboard_html.render()
    assert "<script>window.__pwned" not in html


def _card(section, title):
    """칸 안에서 `title` 이 든 카드 한 장의 HTML."""
    i = section.index(title)
    start = section.rfind('<div class="card', 0, i)
    nxt = section.find('<div class="card', i)
    return section[start: nxt if nxt != -1 else len(section)]


def test_요약_카드에_칸_이동_버튼(baked):
    """카드에서 바로 다른 칸으로 옮긴다(2026-12-08 사용자 요청, 참고 UI).
    버튼은 카드를 눌러 모달이 뜨는 것과 겹치지 않게 event 를 받는다."""
    room = db.upsert_room("page-room", "web", "화면 시험")
    done = db.create_task(room["id"], title="방금끝남XYZ", assignee="이향석")
    db.update_task(done["id"], status="완료", closed_at=db.now_iso())
    html = baked()

    # 2026-12-08 사용자 확정: 대기→진행중 / 진행중→대기·보고결정·완료 /
    # 보고결정→진행중·완료(승인) / 완료→보고결정
    wait = _card(_section(html, "waiting"), "아직안함XYZ")
    assert "'start')" in wait
    assert "cardReportAsk(" not in wait and "'complete')" not in wait

    doing = _card(_section(html, "doing"), "진행중인일XYZ")
    assert "'unstart')" in doing and "cardReportAsk(event, '" in doing
    assert "'complete')" in doing
    assert "'start')" not in doing

    rep = _card(_section(html, "report"), "결정기다림XYZ")
    assert "'report-cancel')" in rep
    assert 'class="mini-move mini-approve"' in rep    # 대상 본인에게만 보인다(JS)
    assert "'complete')" not in rep                    # 승인 없이 완료로 건너뛰지 않는다

    fin = _card(_section(html, "done7"), "방금끝남XYZ")
    assert "'reopen-report')" in fin and "cardReportAsk(event, '" in fin
    assert "'uncomplete')" in fin and "← 진행중" in fin     # 완료 → 진행중 (2026-12-09)


def test_네_칸이_화면_폭을_채운다(baked):
    """auto-fill 은 넓은 화면에 빈 칸 자리를 남겨 카드 4개가 좁게 붙었다.
    단계 보드는 auto-fit — 빈 자리를 접고 네 칸이 폭을 나눠 갖는다."""
    html = baked()
    assert '<div class="board stage-board">' in html
    assert ".stage-board {{ grid-template-columns: repeat(auto-fit".replace("{{", "{") in html


def test_단계_칸은_500px_보다_넓어지지_않는다(baked):
    """아주 넓은 화면에서 요약 카드가 길게 늘어나 읽기 어려웠다 — 칸 최대 500px."""
    html = baked()
    rule = html.split(".stage-board {", 1)[1].split("}", 1)[0]
    # 4칸 × 500 + 틈 3 × 16 + 좌우 여백 2 × 32 = 2112
    assert "max-width: 2112px" in rule and "box-sizing: border-box" in rule
    # 칸 최대를 500px 로 박으면 auto-fit 이 1728 폭에서 넷째 칸을 줄바꿈시킨다
    assert "minmax(280px, 500px)" not in rule


def test_카드_이동_스크립트가_있다(baked):
    html = baked()
    for fn in ("function cardMove(", "function cardReportAsk("):
        assert fn in html, fn
    # 승인 미니 버튼은 대상 본인 카드에서만 보인다
    assert ".card.is-mine .mini-approve" in html


def test_모달_단계_버튼과_저장_줄이_제목_위에(baked):
    """하단의 두 줄(▶ 시작 … / 💾 저장 … 취소)을 「제목」 바로 위로 올렸다."""
    html = baked()
    body = html[html.index("function createModalEl"):]
    title = body.index("<label>제목</label>")
    assert body.index('<div class="stage-actions"></div>') < title
    assert body.index('<div class="modal-actions') < title
    assert body.index("modal-btn-save") < title and body.index('class="btn-cancel"') < title


def _js_fn(html, name):
    i = html.index(f"function {name}(")
    return html[i: html.index("\n}\n", i)]


def test_옮긴_뒤_페이지를_통째로_다시_받지_않는다(baked):
    """카드·상세창에서 단계를 바꾸면 1.3MB 페이지를 다시 받았다(0.5초 기다린 뒤).
    이제 바뀐 카드 한 장만 받아 제자리에서 옮긴다."""
    html = baked()
    for fn in ("stageAction", "completeTask", "patchTaskDropzone", "uncompleteTask"):
        body = _js_fn(html, fn)
        assert "refreshCard(" in body, fn
        assert "forceRefresh" not in body, fn
    assert "function applyCard(" in html and "/card'" in html


def test_상세창은_브라우저_폭의_절반():
    src = (ROOT / "dashboard_html.py").read_text(encoding="utf-8")
    css = src[src.index(".modal.wide {{"):]
    assert "width: max(520px, 50vw);" in css[:200]


def test_Ver1_Ver2_오가는_버튼(baked):
    """새로고침 버튼 옆에서 두 화면을 오간다(2026-12-08 사용자 요청)."""
    v1 = baked()
    assert 'class="ver-switch" href="/branup/branup-watcher2/"' in v1 and "Ver2 →</a>" in v1
    v2 = baked(BRANUP_ROLE="secondary")
    assert 'class="ver-switch" href="/branup/branup-watcher/"' in v2 and "← Ver1</a>" in v2


# ── 직원 필터: 담당자 OR 보고/결정 대상 ──────────────────────────
# 담당자가 아니어도 보고/결정 대상이면 그 사람 필터에 보여야 대상자가 처리할 수 있다.
# 대상자가 승인(완료)·반려(진행중)하면 단계가 바뀌어 data-report-to 가 빠지고
# 대상자 필터에서 사라진다.

def _matcher_js(html):
    start = html.index("function cardMatchesPerson(")
    depth, i = 0, html.index("{", start)
    while True:
        if html[i] == "{":
            depth += 1
        elif html[i] == "}":
            depth -= 1
            if depth == 0:
                return html[start:i + 1]
        i += 1


def _run_matcher(html, cases):
    import json, shutil
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = _matcher_js(html) + """
function fake(a) { return { getAttribute: function(k) { return a.hasOwnProperty(k) ? a[k] : null; } }; }
var cases = %s;
console.log(JSON.stringify(cases.map(function(c) { return cardMatchesPerson(fake(c[0]), c[1]); })));
""" % json.dumps(cases, ensure_ascii=False)
    r = subprocess.run([node, "-e", js], capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    return json.loads(r.stdout.decode("utf-8"))


def test_직원_필터는_담당자_또는_보고결정_대상을_보인다(baked):
    html = baked()
    got = _run_matcher(html, [
        [{"data-assignee": "이향석"}, "이향석"],                              # 담당자
        [{"data-assignee": "이향석, 노수민"}, "노수민"],                       # 공동 담당
        [{"data-assignee": "모두"}, "정경원"],                                # 모두
        [{"data-assignee": "이향석", "data-report-to": "정경원"}, "정경원"],   # 보고/결정 대상
        [{"data-assignee": "이향석", "data-report-to": "정경원"}, "이향석"],   # 담당자는 여전히
        [{"data-assignee": "이향석"}, "정경원"],                              # 단계가 바뀌면 사라짐
        [{"data-assignee": "이향석", "data-report-to": "정경원"}, "노수민"],   # 남의 것
        [{}, "정경원"],
    ])
    assert got == [True, True, True, True, True, False, False, False]


def test_직원_필터_네_곳이_같은_판단을_쓴다(baked):
    """버튼 클릭·프로젝트 해제·새 카드 끼우기·새로고침 복원 — 한 곳만 고치면
    상황에 따라 대상자 카드가 보였다 안 보였다 한다."""
    html = baked()
    assert html.count("cardMatchesPerson(card, ") >= 4
    rest = html.replace(_matcher_js(html), "")
    # 카드(data-assignee)를 직접 보고 담당자만 따지는 옛 판단이 남아 있으면 안 된다
    assert "includes('모두')" not in rest
    assert "a.indexOf('모두')" not in rest


def test_보고결정이_끝나면_대상_표시가_빠진다(baked):
    html = baked()
    assert 'data-report-to="정경원"' in _section(html, "report")
    for col in ("waiting", "doing", "done7"):
        assert "data-report-to=" not in _section(html, col)


# ── 상세창에서 고친 내용은 단계를 바꾸기 전에 저장한다 ─────────────
# 대상자가 담당자·내용을 고치고 「승인」을 누르면 고친 것이 버려졌다(2026-12-09).

def _js_func(html, name):
    start = html.index("function " + name + "(")
    depth, i = 0, html.index("{", start)
    while True:
        if html[i] == "{":
            depth += 1
        elif html[i] == "}":
            depth -= 1
            if depth == 0:
                return html[start:i + 1]
        i += 1


def test_고친_내용이_있는지_가린다(baked):
    import json, shutil
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    html = baked()
    orig = {"title": "보고서", "assignee": "이향석, 노수민", "start_at": None,
            "due_at": "2026-12-20", "summary": "요약", "feedback": None,
            "priority": "보통", "project_id": None}
    same = {"title": "보고서", "assignee": "이향석,노수민", "start_at": None,
            "due_at": "2026-12-20", "summary": "요약", "feedback": "",
            "priority": "보통", "project_id": None}
    cases = [
        [same, orig],
        [dict(same, assignee="정경원"), orig],          # 담당자 변경
        [dict(same, summary="요약\n추가한 내용"), orig],  # 내용 추가
        [dict(same, feedback="의견"), orig],
        [dict(same, due_at="2026-12-21"), orig],
        [dict(same, due_at="2026-12-20"), dict(orig, due_at="2026-12-20T09:00:00")],
    ]
    js = _js_func(html, "taskEditsDirty") + """
console.log(JSON.stringify(%s.map(function(c) { return taskEditsDirty(c[0], c[1]); })));
""" % json.dumps(cases, ensure_ascii=False)
    r = subprocess.run([node, "-e", js], capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert json.loads(r.stdout.decode("utf-8")) == [False, True, True, True, True, False]


def test_단계를_바꾸기_전에_저장한다(baked):
    html = baked()
    # 승인·반려·시작·보고 요청·요청 취소는 모두 stageAction 을 지난다
    assert "saveOpenEdits(id)" in _js_func(html, "stageAction")
    assert "saveOpenEdits(" in _js_func(html, "uncompleteTask")
    assert "saveOpenEdits(" in _js_func(html, "patchTaskDropzone")
