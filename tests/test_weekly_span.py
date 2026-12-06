"""주간리포트가 **기간**으로 보는가 — 장기 업무와 프로젝트가 「이번주」 에 잡히는가.

2026-12-06 에 들어온 지적:

    프로젝트 정보가 빠져 있고, 업무의 시작일 정보가 빠져 있어, 이번주 업무에
    포함됐으나 장기 업무나 프로젝트는 종료일만 체크해서 이번주에 업무가 없는
    것처럼 분석됐다.

원인은 셋이었다.

1. 「이번주」 를 **마감일**로만 갈랐다 — 2주 전에 착수해 3주 뒤 마감인 업무는
   「장기 과제」 로 가고 「이번주 진행중」 은 비었다.
2. 착수일(`start_at`)을 읽어 놓고 **리포트에 한 번도 안 찍었다.**
3. 개인 리포트가 프로젝트를 「참여자 칸에 이름이 있는 것」 만 읽었다 — 칸에 이름이
   없는 사람의 업무는 프로젝트를 잃고 「미지정」 으로 떨어졌다.

리포트는 내려받아 **읽히는**(사람이든 AI 든) 것이라, 표에 없는 것은 없는 것이 된다.
"""
import json
import os
import sys
import threading
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402
import api_server  # noqa: E402
from weekly_report import (  # noqa: E402
    generate_report, project_span, render_task_sections, classify_tasks, week_bucket,
)

TODAY = date.today()
WS = TODAY - timedelta(days=TODAY.weekday())       # 기준 주 월요일
WE = WS + timedelta(days=6)                         # 기준 주 일요일


def d(days):
    """오늘에서 며칠 떨어진 날 (문자열)."""
    return (TODAY + timedelta(days=days)).isoformat()


def t(*, start=None, due=None, status="진행중", **kw):
    return {"display_num": kw.get("num", 1), "title": kw.get("title", "업무"),
            "status": status, "start_at": start, "due_at": due,
            "priority": "중간", "project_id": kw.get("project_id")}


def bucket(task):
    return week_bucket(task, WS, WE, TODAY)


# ── 1. 기간으로 가른다 ────────────────────────────────────

def test_이미_착수한_장기_업무는_이번주다():
    """지적 그대로 — 2주 전 착수, 3주 뒤 마감."""
    assert bucket(t(start=d(-14), due=d(21))) == "this_week"


def test_착수했고_마감이_미정이어도_이번주다():
    assert bucket(t(start=d(-3), due=None)) == "this_week"


def test_다음주에_착수하면_다음주다():
    assert bucket(t(start=(WE + timedelta(days=2)).isoformat(), due=d(60))) == "next_week"


def test_한참_뒤에_착수하면_장기다():
    assert bucket(t(start=(WE + timedelta(days=20)).isoformat(), due=d(90))) == "long_term"


def test_착수일이_없으면_예전처럼_마감으로_가른다():
    """모르는 착수일을 지어내지 않는다 — 마감 3주 뒤면 여전히 장기다."""
    assert bucket(t(start=None, due=(WE + timedelta(days=21)).isoformat())) == "long_term"
    assert bucket(t(start=None, due=None)) == "long_term"


def test_마감이_지났으면_착수일과_무관하게_지연이다():
    assert bucket(t(start=d(-30), due=d(-1))) == "delayed"


# ── 2. 착수일이 표에 찍힌다 ──────────────────────────────

def _render(tasks):
    lines = []
    render_task_sections(lines, classify_tasks(tasks, WS, WE, TODAY), WS, WE)
    return "\n".join(lines)


def test_이번주_표에_착수일이_찍힌다():
    md = _render([t(start=d(-14), due=d(21), title="리뉴얼착수업무")])
    row = next(ln for ln in md.splitlines() if ln.startswith("| ") and "리뉴얼착수업무" in ln)
    assert d(-14) in row and d(21) in row


def test_이번주가_마감이_아니라_기간이라고_적는다():
    """안 적으면 읽는 쪽이 예전처럼 「이번주 마감」 으로 읽는다."""
    md = _render([t(start=d(-14), due=d(21))])
    assert "기준 주에 걸쳐 진행 중인 업무" in md


def test_착수일이_없으면_빈칸이_아니라_대시다():
    md = _render([t(start=None, due=d(1), title="착수 미정")])
    row = next(ln for ln in md.splitlines() if ln.startswith("| ") and "착수 미정" in ln)
    assert "| — |" in row


def test_칸_수가_구분선과_맞는다():
    md = _render([t(start=d(-14), due=d(21)), t(start=None, due=d(-2)),
                  t(due=d(1), status="완료") | {"closed_at": d(0)}])
    lines = md.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("|---"):
            assert lines[i - 1].count("|") == ln.count("|")
            j = i + 1
            while j < len(lines) and lines[j].startswith("| "):
                assert lines[j].count("|") == ln.count("|"), lines[j]
                j += 1


# ── 3. 프로젝트 정보 ─────────────────────────────────────

PROJ = {"id": "p1", "title": "리뉴얼 프로젝트", "status": "진행", "description": "홈페이지 전면 개편\n2단계로 진행",
        "start_date": d(-30), "expected_end_date": d(40), "assignees": "강경철"}


def test_기준_주에_걸친_프로젝트라고_적는다():
    assert project_span(PROJ, WS, WE, TODAY) == "🔄 기준 주 진행 중"


def test_프로젝트_머리에_기간_설명_진척이_찍힌다():
    out = generate_report({"assignee": "강경철", "week_start": WS.isoformat(),
                           "week_end": WE.isoformat(),
                           "tasks": [t(start=d(-14), due=d(21), project_id="p1"),
                                     t(due=d(-5), status="완료", project_id="p1") | {"closed_at": d(-6)}],
                           "projects": [PROJ]})
    md = out["md_content"]
    assert "## 📁 리뉴얼 프로젝트" in md
    assert f"{d(-30)} ~ {d(40)}" in md
    assert "🔄 기준 주 진행 중" in md
    assert "(완료 1건)" in md
    assert "> 홈페이지 전면 개편" in md and "> 2단계로 진행" in md
    assert "기준 주 진행 중인 프로젝트:** 1개" in md


def test_맡은_업무가_없는_참여_프로젝트도_보인다():
    out = generate_report({"assignee": "강경철", "week_start": WS.isoformat(),
                           "week_end": WE.isoformat(),
                           "tasks": [t(due=d(1))], "projects": [PROJ]})
    md = out["md_content"]
    assert "참여 프로젝트 (맡은 업무 없음)" in md and "리뉴얼 프로젝트" in md


# ── 4. 서버가 프로젝트를 빠뜨리지 않는다 (끝에서 끝까지) ─────

@pytest.fixture()
def base():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), api_server.APIHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_참여자_칸에_이름이_없어도_업무가_든_프로젝트는_읽힌다(base):
    """지적의 「프로젝트 정보가 빠져 있다」 — 이 사람은 프로젝트 참여자 칸에 없지만
    그 프로젝트에 업무를 맡고 있다."""
    room = db.upsert_room("span-room", "web", "기간 시험")
    proj = db.create_project(room["id"], "참여자칸에없는프로젝트", description="설명",
                             status="진행", start_date=d(-30), expected_end_date=d(40),
                             assignees="다른사람")
    db.create_task(room["id"], title="장기로맡은업무", assignee="기간시험직원",
                   start_at=d(-14), due_at=d(21), project_id=proj["id"])

    q = f"assignee={urllib.parse.quote('기간시험직원')}&week_start={WS}&week_end={WE}"
    with urllib.request.urlopen(f"{base}/api/weekly-report?{q}", timeout=60) as r:
        body = json.loads(r.read())
    md = (Path(os.environ["BRANUP_DATA_DIR"]) / "reports" / body["filename"]).read_text(encoding="utf-8")

    assert "## 📁 참여자칸에없는프로젝트" in md, "업무가 프로젝트를 잃고 미지정으로 떨어졌다"
    assert "프로젝트 미지정 업무" not in md
    this_week = md.split("### 🔄 이번주 진행중")[1].split("###")[0]
    assert "장기로맡은업무" in this_week, "장기 업무가 이번주에서 빠졌다"
