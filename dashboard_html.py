#!/usr/bin/env python3
"""
HTML 대시보드 생성기 — 진행중 + 완료(주/월) + 담당자 필터 + 모달 편집 + 에이전트 보드
"""
import sys
import os
import json
from pathlib import Path
from datetime import datetime, timedelta

DATA_DIR = os.environ.get("BRANUP_DATA_DIR",
    str(Path(__file__).parent.parent / "data"))
sys.path.insert(0, str(Path(__file__).parent))
import role as _role
import stage as _stage
from datetime import date as _date
#: 구운 화면을 둘 폴더. 기본은 지금 자리(데이터 폴더의 부모)다. watcher2 는 데이터
#: 폴더를 기존 서비스와 공유하므로 따로 준다 — 안 그러면 기존 화면을 덮어쓴다(role.py).
WEB_DIR = _role.web_dir(Path(DATA_DIR))
OUTPUT_PATH = WEB_DIR / "dashboard.html"
API_PORT = os.environ.get("BRANUP_API_PORT", "8800")
API_BASE = os.environ.get("BRANUP_API_BASE", "")

#: 포털(대문) API 가 붙는 자리. **이 앱에는 인증이 없으므로** 누가 보고 있는지는
#: 포털에 물어서만 알 수 있다.
#:
#: 둘은 같은 호스트(`toffer.co.kr`)에 있어서 포털의 로그인 쿠키가 이 화면에도
#: 그대로 온다. 그리고 **같은 출처**라 CORS 도 없다. 그래서 물어보는 일이
#: 한 줄로 끝난다.
#:
#: 비워 두면 화면이 `/branup/portal/api` 로 짐작한다 — `API_BASE` 가 자기
#: 위치에서 API 를 찾아내는 것과 같은 방식이다.

sys.path.insert(0, str(Path(__file__).parent))
from roster import ROSTER, ALL_HANDS, RESIGNED
import os as _os_dash
if _os_dash.environ.get("BRANUP_API_URL"):
    from branup_api import get_active_tasks, get_completed_tasks, get_projects
    def get_task_file_counts():
        return {}
    def get_dropzone_tasks():
        return []
    # 원격 API 모드에는 DB 가 없다. 반복 보충은 DB 를 가진 쪽이 한다.
    def backfill_series():
        return 0
    def get_all_series():
        return []
else:
    from db import (get_active_tasks, get_completed_tasks, get_projects,
                    get_task_file_counts, get_dropzone_tasks,
                    backfill_series, get_all_series)
from recurrence import FREQ_LABEL, WINDOW, series_label

#: 모달이 읽는 칸. 구워 낸 HTML 안의 `TASKS_DATA` 에 이만큼만 들어간다.
#:
#: ⚠️ **칸을 더할 때 여기도 더해야 한다.** `openModal` 은 먼저 이 JSON 으로
#: 칸을 채우고 그 다음 `GET /api/tasks/<id>` 로 덮어쓴다. 여기서 빠뜨리면
#: 팝업을 연 순간 그 칸이 **빈칸으로 번쩍였다가** 채워지고, API 가 죽어
#: 있으면 **영구히 빈칸**이다. 화면 코드에는 아무 잘못이 없어서 찾기 어렵다.
#: 실제로 `start_at` 이 이 목록에서 빠져 그 모양이 났다.
#: 목록을 따로 뽑아 둔 이유는 `tests/test_start_at.py` 가 지키게 하려는 것이다.
MODAL_FIELDS = [
    "id", "title", "status", "summary", "feedback", "start_at", "due_at",
    "assignee", "priority", "created_at", "updated_at", "closed_at",
    "display_num", "related_tasks", "project_id", "series_id", "series_seq",
    # 단계 (stage.py) — 모달이 단계 버튼을 고르려면 있어야 한다
    "stage", "started_at", "report_to", "report_at",
]


def dday(due_str):
    if not due_str: return None
    try:
        from datetime import timezone, timedelta
        KST = timezone(timedelta(hours=9))
        due_date = datetime.strptime(due_str[:10], "%Y-%m-%d").date()
        return (due_date - datetime.now(KST).date()).days
    except Exception:
        return None


# 지연 경과일이 이 값을 넘으면 '장기지연'으로 분류 (D+8 이상)
LONG_DELAY_DAYS = 7


def group_tasks(tasks):
    groups = {"delayed": [], "long_delayed": [], "today": [], "d3": [], "d7": [], "upcoming": [], "no_due": []}
    for t in tasks:
        dd = dday(t.get("due_at"))
        if dd is None:                  groups["no_due"].append((t, None))
        elif dd < -LONG_DELAY_DAYS:     groups["long_delayed"].append((t, dd))
        elif dd < 0:                    groups["delayed"].append((t, dd))
        elif dd == 0:                   groups["today"].append((t, dd))
        elif dd <= 3:                   groups["d3"].append((t, dd))
        elif dd <= 7:                   groups["d7"].append((t, dd))
        else:                           groups["upcoming"].append((t, dd))
    return groups


def group_by_stage(tasks, today):
    """활성 업무를 단계 칸으로 묶는다 (stage.py).

    키: waiting · doing · report · long_delayed. 값은 `(업무, Placement)` 목록이고
    칸 안에서는 **마감이 급한 것부터**(경과일 큰 것 먼저), 마감 없음은 맨 뒤다.
    """
    out = {"waiting": [], "doing": [], "report": [], "long_delayed": []}
    for t in tasks:
        p = _stage.place(t, today)
        if p.column in out:
            out[p.column].append((t, p))
    for items in out.values():
        items.sort(key=lambda x: (x[1].overdue is None,
                                  -(x[1].overdue if x[1].overdue is not None else 0),
                                  x[0].get("display_num") or 0))
    return out


def _short_day(iso):
    """'2026-12-05T..' → '12/05'. 못 읽으면 빈 글자."""
    if not isinstance(iso, str) or len(iso) < 10:
        return ""
    return iso[5:7] + "/" + iso[8:10]


def _script_json(obj) -> str:
    """`<script>` 안에 박을 JSON. `<` 를 `\\u003c` 로 바꾼다 — 업무 글에 `</script>`
    가 있으면 JSON 이 거기서 끊기고 뒤의 글이 스크립트로 돈다. JS 가 읽는 값은 같다."""
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")


def _mini(task_id, action, label, cls="mini-move", fn="cardMove"):
    return (f'<button class="{cls}" onclick="{fn}(event, \'{task_id}\', \'{action}\')">'
            f'{label}</button>')


def mini_moves(t):
    """카드 아래 칸 이동 버튼 — 카드에서 바로 옆 칸으로 옮긴다(참고 UI, 2026-12-08).

    보고/결정 칸에서 완료로 가는 것은 **승인**이다. 대상 본인 카드에서만
    보이고(`.card.is-mine .mini-approve`), 서버도 대상만 받는다.
    """
    tid = esc(str(t.get("id", "")))
    st = _stage.stage_of(t)
    # 옮길 수 있는 칸(2026-12-08 사용자 확정):
    #   대기 → 진행중 / 진행중 → 대기·보고결정·완료 / 보고결정 → 진행중·완료 / 완료 → 보고결정
    #   완료 → 진행중 은 2026-12-09 추가.
    if st == _stage.DONE:
        btns = [_mini(tid, "uncomplete", "← 진행중"),
                _mini(tid, "reopen-report", "← 보고/결정", fn="cardReportAsk")]
    elif st == _stage.WAITING:
        btns = [_mini(tid, "start", "진행중 →")]
    elif st == _stage.DOING:
        btns = [_mini(tid, "unstart", "← 대기"),
                _mini(tid, "report", "보고/결정 →", fn="cardReportAsk"),
                _mini(tid, "complete", "완료 →")]
    elif st == _stage.REPORT:
        btns = [_mini(tid, "report-cancel", "← 진행중"),
                _mini(tid, "approve", "완료 →", cls="mini-move mini-approve")]
    else:
        return ""
    return '<div class="mini-moves" onclick="event.stopPropagation()">' + "".join(btns) + "</div>"


def render_stage_card(t, p, task_lookup=None, project_lookup=None, file_counts=None):
    """단계 칸의 카드. 기존 카드에 지연·장기지연 표시와 시작일·대상을 더한다."""
    chips = []
    if p.long_delayed:
        chips.append('<span class="stage-chip long">장기지연</span>')
    elif p.delayed:
        chips.append('<span class="stage-chip late">지연</span>')
    st = _stage.stage_of(t)
    if st == _stage.DOING and t.get("started_at"):
        chips.append(f'<span class="stage-chip info">▶ 시작 {_short_day(t["started_at"])}</span>')
    if st == _stage.REPORT:
        chips.append(f'<span class="stage-chip report">→ {esc(t.get("report_to") or "")}'
                     f' · 요청 {_short_day(t.get("report_at"))}</span>')
    cls = "is-delayed" if p.delayed else ""
    dd = -p.overdue if p.overdue is not None else None
    return render_card(t, dd, task_lookup, project_lookup, file_counts,
                       extra_cls=cls, extra_html="".join(chips), foot_html=mini_moves(t))


def card_payload(task_id):
    """업무 한 장 — 화면이 페이지를 통째로 다시 받지 않고 카드만 바꿔 끼운다.

    `{"task": 모달 데이터, "column": 들어갈 칸, "html": 카드}`. 칸은 단계 보드의
    waiting·doing·report·done7 과 장기지연(long_delayed)·드랍존(dropzone).
    업무가 없으면 None.
    """
    from db import get_task_by_id, get_task_by_display_num, get_series
    import stage_flow as _stage_flow
    t = get_task_by_id(task_id)
    if not t:
        return None
    t = dict(t)
    if t.get("series_id"):
        s = get_series(t["series_id"])
        if s:
            t["_series_label"] = series_label(t.get("series_seq") or 1, s["total_count"])
    task_lookup = {}
    for rn in (t.get("related_tasks") or "").split(","):
        rn = rn.strip()
        if rn.isdigit():
            r = get_task_by_display_num(int(rn))
            if r:
                task_lookup[int(rn)] = r
    project_lookup = {p["id"]: p for p in get_projects()}
    file_counts = get_task_file_counts()
    if t.get("status") == "완료":
        try:
            cd = datetime.strptime((t.get("closed_at") or "")[:10], "%Y-%m-%d").date()
        except ValueError:
            cd = _date.today()
        col = "done7"
        html = render_completed_card(t, cd, "최근 7일", task_lookup, project_lookup,
                                     file_counts, foot_html=mini_moves(t))
    elif t.get("status") == "보류":
        col = "dropzone"
        html = render_card(t, dday(t.get("due_at")), task_lookup, project_lookup,
                           file_counts, extra_cls="dz")
    else:
        p = _stage.place(t, _date.today())
        col = p.column
        html = render_stage_card(t, p, task_lookup, project_lookup, file_counts)
    data = {k: t.get(k) for k in MODAL_FIELDS}
    data["stage_log"] = _stage_flow.history([task_id]).get(task_id, [])
    return {"task": data, "column": col, "html": html}


def dday_label(dd):
    if dd is None: return "미정"
    if dd < 0:     return f"D+{abs(dd)}"
    if dd == 0:    return "D-DAY"
    return f"D-{dd}"


def dday_class(dd):
    if dd is None: return "nodue"
    if dd < 0:     return "delayed"
    if dd == 0:    return "today"
    if dd <= 3:    return "urgent"
    if dd <= 7:    return "soon"
    return "ok"


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def render_card(t, dd, task_lookup=None, project_lookup=None, file_counts=None, extra_cls="", extra_html="", foot_html=""):
    title = esc(t.get("title", ""))
    assignee = esc(t.get("assignee") or "미정")
    due = t.get("due_at", "")
    due_str = due[:10] if due else "미정"
    label = dday_label(dd)
    css = dday_class(dd)
    num = t.get("display_num", "?")
    task_id = t.get("id", "")
    prio = t.get("priority", "중간")
    prio_icon = {"긴급": "🔥", "높음": "⭐", "중간": "", "낮음": "➖"}.get(prio, "")
    prio_html = f'<span class="prio-icon">{prio_icon}</span>' if prio_icon else ""

    # ── 프로젝트 태그 ──
    project_html = ""
    pid = t.get("project_id", "")
    if pid and project_lookup:
        proj = project_lookup.get(pid)
        if proj:
            project_html = f'<span class="project-tag">📁 {esc(proj.get("title", ""))}</span>'

    # ── 연관업무 칩 ──
    related_html = ""
    related = t.get("related_tasks", "").strip()
    if related and task_lookup:
        chips = []
        for rn in related.split(","):
            rn = rn.strip()
            if not rn: continue
            rtask = task_lookup.get(int(rn)) if rn.isdigit() else None
            if rtask:
                rcss = dday_class(dday(rtask.get("due_at")))
                if rtask.get("status") == "완료":
                    rcss = "done"
                chips.append(f'<span class="rel-chip badge-{rcss}" onclick="openRelatedTask({rn},event)" title="#{rn} {esc(rtask.get("title",""))[:20]}">#{rn}</span>')
            else:
                chips.append(f'<span class="rel-chip badge-nodue" onclick="openRelatedTask({rn},event)">#{rn}</span>')
        if chips:
            related_html = '<div class="rel-chips">' + "".join(chips) + '</div>'

    file_html = '<span class="attach-icon" title="첨부파일 있음">📎</span>' if (file_counts and file_counts.get(task_id)) else ""

    # ── 반복 회차 ──
    recur_html = ""
    if t.get("_series_label"):
        recur_html = (f'<span class="recur-chip" title="반복 업무">'
                      f'🔁 {esc(t["_series_label"])}</span>')

    cls = f"card {extra_cls}".strip()
    report_attr = (f' data-report-to="{esc(t.get("report_to") or "")}"'
                   if t.get("report_to") and _stage.stage_of(t) == _stage.REPORT else "")
    return f"""<div class="{cls}" data-assignee="{assignee}" data-priority="{prio}" data-task-id="{task_id}"{report_attr} onclick="openModal('{task_id}')">
    <span class="dday badge-{css}">#{num}</span>{prio_html}{file_html}{related_html}{project_html}
    <div class="title">{title}</div>
    <div class="meta">
        <span class="dday badge-{css}">{label}</span>
        <span class="assignee">👤 {assignee}</span>
        <span class="due">📅 {due_str}</span>
        {recur_html}
    </div>
    {'<div class="stage-chips">' + extra_html + '</div>' if extra_html else ''}
    {foot_html}
</div>"""


def week_range(w):
    today = datetime.now().date()
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(weeks=w - 1)
    return start, start + timedelta(days=6)


def month_range(m):
    today = datetime.now().date()
    first = today.replace(day=1)
    for _ in range(m - 1):
        first = (first - timedelta(days=1)).replace(day=1)
    if m == 1:
        return first, today
    next_first = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, next_first - timedelta(days=1)


def group_completed(tasks):
    weeks = {}
    months = {}
    for t in tasks:
        closed = t.get("closed_at", "")
        if not closed: continue
        try:
            closed_date = datetime.strptime(closed[:10], "%Y-%m-%d").date()
        except Exception:
            continue
        for w in range(1, 5):
            ws, we = week_range(w)
            if ws <= closed_date <= we:
                weeks.setdefault(w, []).append((t, closed_date))
                break
        for m in range(1, 5):
            ms, me = month_range(m)
            if ms <= closed_date <= me:
                months.setdefault(m, []).append((t, closed_date))
                break
    return weeks, months


def render_completed_card(t, closed_date, label, task_lookup=None, project_lookup=None, file_counts=None, foot_html=""):
    title = esc(t.get("title", ""))
    assignee = esc(t.get("assignee") or "미정")
    closed_str = closed_date.strftime("%m/%d")
    task_id = t.get("id", "")
    prio = t.get("priority", "") or ""
    num = t.get("display_num", "?")
    prio_icon = {"긴급": "🔥", "높음": "⭐", "중간": "", "낮음": "➖"}.get(prio, "")
    prio_html = f'<span class="prio-icon">{prio_icon}</span>' if prio_icon else ""

    # ── 프로젝트 태그 ──
    project_html = ""
    pid = t.get("project_id", "")
    if pid and project_lookup:
        proj = project_lookup.get(pid)
        if proj:
            project_html = f'<span class="project-tag">📁 {esc(proj.get("title", ""))}</span>'

    # ── 연관업무 칩 ──
    related_html = ""
    related = t.get("related_tasks", "").strip()
    if related and task_lookup:
        chips = []
        for rn in related.split(","):
            rn = rn.strip()
            if not rn: continue
            rtask = task_lookup.get(int(rn)) if rn.isdigit() else None
            if rtask:
                rcss = dday_class(dday(rtask.get("due_at")))
                if rtask.get("status") == "완료":
                    rcss = "done"
                chips.append(f'<span class="rel-chip badge-{rcss}" onclick="openRelatedTask({rn},event)" title="#{rn} {esc(rtask.get("title",""))[:20]}">#{rn}</span>')
            else:
                chips.append(f'<span class="rel-chip badge-nodue" onclick="openRelatedTask({rn},event)">#{rn}</span>')
        if chips:
            related_html = '<div class="rel-chips">' + "".join(chips) + '</div>'

    file_html = '<span class="attach-icon" title="첨부파일 있음">📎</span>' if (file_counts and file_counts.get(task_id)) else ""

    return f"""<div class="card done" data-assignee="{assignee}" data-priority="{prio}" data-task-id="{task_id}" onclick="openModal('{task_id}')">
    <span class="dday badge-done">#{num}</span>{prio_html}{file_html}{related_html}{project_html}
    <div class="title">{title}</div>
    <div class="meta">
        <span class="assignee">👤 {assignee}</span>
        <span class="due">✅ {closed_str} 완료</span>
    </div>
    {foot_html}
</div>"""


def render_gantt(projects, tasks):
    """엑셀 스타일 프로젝트 간트차트 - 2단 헤더(월 병합+일 개별) + 빨간 오늘선"""
    if not projects:
        return ""

    today = datetime.now().date()
    DAY_W = 32
    LABEL_W = 180

    # ── 날짜 범위 (프로젝트 start_date / expected_end_date) ──
    dates_set = set()
    proj_start = None
    proj_end = None
    for p in projects:
        for k in ("start_date", "expected_end_date"):
            v = p.get(k, "")
            if v:
                try:
                    d = datetime.strptime(v[:10], "%Y-%m-%d").date()
                    dates_set.add(d)
                    if k == "start_date" and (proj_start is None or d < proj_start):
                        proj_start = d
                    if k == "expected_end_date" and (proj_end is None or d > proj_end):
                        proj_end = d
                except Exception:
                    pass

    if not dates_set:
        start_date = today - timedelta(days=45)
        end_date = today + timedelta(days=45)
    else:
        if proj_start:
            start_date = proj_start - timedelta(days=2)
        else:
            start_date = min(dates_set) - timedelta(days=3)
        if proj_end:
            end_date = proj_end + timedelta(days=5)
        else:
            end_date = max(dates_set) + timedelta(days=7)
        if today < start_date:
            start_date = today - timedelta(days=5)
        if today > end_date:
            end_date = today + timedelta(days=5)
        span = (end_date - start_date).days
        if span < 90:
            mid = start_date + (end_date - start_date) // 2
            start_date = mid - timedelta(days=45)
            end_date = mid + timedelta(days=45)

    date_list = []
    d = start_date
    while d <= end_date:
        date_list.append(d)
        d += timedelta(days=1)

    total_days = len(date_list)
    total_width = total_days * DAY_W

    # ── 월 헤더 ──
    month_cells = []
    month_colors = ["#1c2533", "#1e2840"]
    mi = 0
    i = 0
    while i < total_days:
        m_key = date_list[i].strftime("%Y-%m")
        j = i
        while j < total_days and date_list[j].strftime("%Y-%m") == m_key:
            j += 1
        span = j - i
        label = f"{date_list[i].year}년 {date_list[i].month}월"
        bg = month_colors[mi % 2]
        month_cells.append(
            f'<div class="tg-month-cell" style="flex:0 0 {span * DAY_W}px;background:{bg}">'
            f'{label}</div>')
        i = j
        mi += 1
    month_row = "".join(month_cells)

    # ── 일 헤더 ──
    day_cells = []
    for dt in date_list:
        cls = "tg-day-cell"
        if dt == today:
            cls += " tg-today-col"
        elif dt.weekday() == 6:
            cls += " tg-sunday"
        elif dt.weekday() == 5:
            cls += " tg-saturday"
        day_cells.append(f'<div class="{cls}">{dt.day}</div>')
    day_row = "".join(day_cells)

    # ── 프로젝트 행 ──
    status_color = {"계획": "#8b949e", "진행": "#58a6ff", "완료": "#3fb950", "지연": "#f85149", "보류": "#484f5a"}
    proj_rows = []
    for p in projects:
        sd_str = p.get("start_date", "")
        ed_str = p.get("expected_end_date", "")
        sd = None
        ed = None
        try:
            if sd_str: sd = datetime.strptime(sd_str[:10], "%Y-%m-%d").date()
            if ed_str: ed = datetime.strptime(ed_str[:10], "%Y-%m-%d").date()
        except Exception:
            pass
        if not sd:
            continue

        left_offset = max(0, (sd - start_date).days) * DAY_W
        if ed:
            bar_width = max(DAY_W * 2, (ed - sd).days * DAY_W + DAY_W)
        else:
            bar_width = max(DAY_W * 2, (today - sd).days * DAY_W + DAY_W)

        color = status_color.get(p.get("status", "계획"), "#8b949e")
        title = p.get("title", "")
        pstatus = p.get("status", "계획")
        pid = p.get("id", "")
        task_count = sum(1 for t in tasks if t.get("project_id") == pid)

        proj_rows.append(f'''<div class="tg-task-row" onclick="filterByProject('{pid}')" ondblclick="openProjectModal('{pid}')" title="{title} · {pstatus} · 업무 {task_count}건">
    <div class="tg-label-cell" title="{title}">📁 {title}</div>
    <div class="tg-bar-area" style="width:{total_width}px">
        <div class="tg-bar" style="left:{left_offset}px;width:{bar_width}px;background:{color};border-radius:6px;opacity:0.85">
            {task_count}건
        </div>
    </div>
</div>''')

    if not proj_rows:
        return ""

    # ── 오늘 라인 ──
    today_line_html = ""
    if start_date <= today <= end_date:
        today_offset = LABEL_W + ((today - start_date).days * DAY_W) + (DAY_W // 2)
        today_str = today.strftime("%m/%d")
        today_line_html = f'<div class="tg-today-line" style="left:{today_offset}px"><span class="tg-today-label">{today_str}</span></div>'

    return f'''<div class="tg-section" id="ganttSection">
    <div class="section-title" style="display:flex;justify-content:space-between;align-items:center">
        <span>📊 프로젝트 <span style="font-weight:400;font-size:12px;color:#8b949e">{start_date} ~ {end_date}</span></span>
        <button class="filter-btn" onclick="openProjectModal()" style="font-size:11px">＋</button>
    </div>
    <div class="tg-container">
        <div class="tg-scroll-area">
            {today_line_html}
            <div class="tg-header-row tg-month-row">
                <div class="tg-label-cell tg-label-header">📁 프로젝트</div>
                {month_row}
            </div>
            <div class="tg-header-row tg-day-row">
                <div class="tg-label-cell tg-label-header"></div>
                {day_row}
            </div>
            {"".join(proj_rows)}
        </div>
    </div>
</div>'''


def generate_task_gantt(tasks, completed, projects=None):
    """엑셀 스타일 업무 간트차트 - 월 병합 헤더 + 일별 칸 + 빨간 오늘선 (일 칸 중앙)"""
    all_ts = tasks + completed
    if not all_ts:
        return '<div class="tg-empty">날짜 정보가 있는 업무가 없습니다</div>'

    today = datetime.now().date()
    DAY_W = 32  # 하루 칸 너비 (px)
    LABEL_W = 180  # 좌측 업무명 너비 (px)

    # ── 프로젝트 시작일·종료예정일도 날짜 범위에 포함 ──
    dates_set = set()
    for t in all_ts:
        # ⚠️ `start_at` 을 빼면 **착수일이 등록일보다 앞선 업무**의 막대가
        # 왼쪽으로 잘린다. 간트는 여기 모인 날짜로만 창을 잡는데, 막대는
        # 착수일부터 그리기 때문이다(`:519-524`).
        for k in ("created_at", "start_at", "due_at", "closed_at"):
            v = t.get(k, "")
            if v:
                try:
                    dates_set.add(datetime.strptime(v[:10], "%Y-%m-%d").date())
                except Exception:
                    pass

    # 프로젝트 일정 추가
    proj_start = None
    proj_end = None
    if projects:
        for p in projects:
            for k in ("start_date", "expected_end_date"):
                v = p.get(k, "")
                if v:
                    try:
                        d = datetime.strptime(v[:10], "%Y-%m-%d").date()
                        dates_set.add(d)
                        if k == "start_date" and (proj_start is None or d < proj_start):
                            proj_start = d
                        if k == "expected_end_date" and (proj_end is None or d > proj_end):
                            proj_end = d
                    except Exception:
                        pass

    if not dates_set:
        start_date = today - timedelta(days=45)
        end_date = today + timedelta(days=45)
    else:
        # 프로젝트 시작일이 있으면 그걸 기준으로 타임라인 시작
        if proj_start and proj_start < min(dates_set):
            start_date = proj_start - timedelta(days=2)
        else:
            start_date = min(dates_set) - timedelta(days=3)
        # 프로젝트 종료예정일이 있으면 그걸 기준으로 타임라인 종료
        if proj_end and proj_end > max(dates_set):
            end_date = proj_end + timedelta(days=5)
        else:
            end_date = max(dates_set) + timedelta(days=7)
        # 오늘이 범위 밖이면 보정
        if today < start_date:
            start_date = today - timedelta(days=5)
        if today > end_date:
            end_date = today + timedelta(days=5)
        # ── 최소 3달(90일) 범위 보장 ──
        span = (end_date - start_date).days
        if span < 90:
            mid = start_date + (end_date - start_date) // 2
            start_date = mid - timedelta(days=45)
            end_date = mid + timedelta(days=45)

    date_list = []
    d = start_date
    while d <= end_date:
        date_list.append(d)
        d += timedelta(days=1)

    total_days = len(date_list)
    total_width = total_days * DAY_W

    # ── 월 헤더 (병합 - 엑셀 스타일) ──
    month_cells = []
    month_colors = ["#1c2533", "#1e2840"]  # 월별 교차 배경
    mi = 0
    i = 0
    while i < total_days:
        m_key = date_list[i].strftime("%Y-%m")
        j = i
        while j < total_days and date_list[j].strftime("%Y-%m") == m_key:
            j += 1
        span = j - i
        label = f"{date_list[i].year}년 {date_list[i].month}월"
        bg = month_colors[mi % 2]
        month_cells.append(
            f'<div class="tg-month-cell" style="flex:0 0 {span * DAY_W}px;background:{bg}">'
            f'{label}</div>')
        i = j
        mi += 1

    month_row = "".join(month_cells)

    # ── 일 헤더 (엑셀 셀 그리드) ──
    day_cells = []
    for d in date_list:
        cls = "tg-day-cell"
        if d == today:
            cls += " tg-today-col"
        elif d.weekday() == 6:
            cls += " tg-sunday"
        elif d.weekday() == 5:
            cls += " tg-saturday"
        # 오늘은 하이라이트 + 빨간 좌우 보더
        day_cells.append(f'<div class="{cls}">{d.day}</div>')
    day_row = "".join(day_cells)

    # ── 업무 행 ──
    task_rows = []
    for t in all_ts:
        start_str = t.get("start_at") or ""
        created_str = t.get("created_at", "")
        due_str = t.get("due_at", "")
        closed_str = t.get("closed_at", "")
        status = t.get("status", "진행중")

        s_date = None
        e_date = None

        # 막대의 왼쪽 끝은 **착수일**이다. 없으면 등록일로 돌아간다 — 착수일이
        # 생기기 전에 등록된 업무가 간트에서 사라지지 않게.
        #
        # 전에는 등록일만 썼다. 그래서 9월에 등록해 12월에 하기로 한 업무가
        # 9월부터 뻗은 막대로 보였고, 막대 길이가 일의 크기와 아무 상관이 없었다.
        for cand in (start_str, created_str):
            if not cand:
                continue
            try:
                s_date = datetime.strptime(cand[:10], "%Y-%m-%d").date()
                break
            except Exception:
                pass
        if status == "완료" and closed_str:
            try:
                e_date = datetime.strptime(closed_str[:10], "%Y-%m-%d").date()
            except Exception:
                pass
        elif due_str:
            try:
                e_date = datetime.strptime(due_str[:10], "%Y-%m-%d").date()
            except Exception:
                pass

        if not s_date and not e_date:
            continue
        if not s_date:
            s_date = e_date
        if not e_date:
            e_date = s_date

        if s_date > end_date or e_date < start_date:
            continue

        left_offset = max(0, (s_date - start_date).days) * DAY_W
        bar_width = max(DAY_W, ((min(e_date, end_date) - max(s_date, start_date)).days + 1) * DAY_W)

        dd = (e_date - today).days
        if status == "완료":
            bar_cls = "tg-bar-done"
        elif dd is not None and dd < 0:
            bar_cls = "tg-bar-delayed"
        elif dd is not None and dd == 0:
            bar_cls = "tg-bar-today-due"
        elif dd is not None and dd <= 3:
            bar_cls = "tg-bar-urgent"
        else:
            bar_cls = "tg-bar-normal"

        # 제목·담당자는 사람이 적은 글이다 — HTML 로 그대로 넣으면 `<` 가 태그가 된다.
        title = esc(t.get("title") or "")
        num = t.get("display_num", "?")
        assignee = esc((t.get("assignee") or "미정").split(",")[0].strip())
        task_id = t.get("id", "")

        task_rows.append(f'''<div class="tg-task-row" onclick="openModal('{task_id}')">
    <div class="tg-label-cell" title="#{num} {title}">#{num} {title}</div>
    <div class="tg-bar-area" style="width:{total_width}px">
        <div class="tg-bar {bar_cls}" style="left:{left_offset}px;width:{bar_width}px"
             title="#{num} | {assignee} | {s_date} → {e_date}">
            {title}
        </div>
    </div>
</div>''')

    if not task_rows:
        return '<div class="tg-empty">날짜 정보가 있는 업무가 없습니다</div>'

    # ── 오늘 빨간선 (일 칸 중앙) + 날짜 라벨 ──
    today_line_html = ""
    if start_date <= today <= end_date:
        today_offset = LABEL_W + ((today - start_date).days * DAY_W) + (DAY_W // 2)
        today_str = today.strftime("%m/%d")
        today_line_html = f'<div class="tg-today-line" style="left:{today_offset}px"><span class="tg-today-label">{today_str}</span></div>'

    return f'''<div class="tg-section" id="taskGanttView" style="display:none">
    <div class="section-title" style="display:flex;justify-content:space-between;align-items:center">
        <span>📊 업무 간트 <span style="font-weight:400;font-size:12px;color:#8b949e">{start_date} ~ {end_date}</span></span>
        <button class="filter-btn" onclick="switchToView('kanban')" style="font-size:11px">📋 칸반 보기</button>
    </div>
    <div class="tg-container">
        <div class="tg-scroll-area">
            {today_line_html}
            <div class="tg-header-row tg-month-row">
                <div class="tg-label-cell tg-label-header"></div>
                {month_row}
            </div>
            <div class="tg-header-row tg-day-row">
                <div class="tg-label-cell tg-label-header">📋 업무</div>
                {day_row}
            </div>
            {"".join(task_rows)}
        </div>
    </div>
</div>'''


def render():
    # 화면을 굽기 전에 반복업무 창을 채운다. 이 앱엔 스케줄러가 없어서
    # "화면을 볼 때" 가 유일하게 믿을 수 있는 시점이다 (docs/adr/0001).
    # update.ps1 처럼 이 스크립트만 돌려도 창이 채워진다.
    #
    # 단, **api_server 가 띄운 경우는 건너뛴다.** 굽기는 별도 프로세스라
    # 여기서 쓰면 같은 SQLite 에 쓰는 프로세스가 둘이 되어 잠금으로 부딪친다
    # (실제로 "database is locked" 로 요청이 죽었다). API 서버는 자기 쪽에서
    # 이미 보충하므로 잃는 것이 없다.
    # watcher2(secondary)는 회차를 만들지 않는다 — 한 서비스만 한다(role.py).
    if not _os_dash.environ.get("BRANUP_SKIP_BACKFILL") and not _role.is_secondary():
        backfill_series()
    tasks = get_active_tasks()
    groups = group_tasks(tasks)
    today = _date.today()
    sgroups = group_by_stage(tasks, today)
    completed = get_completed_tasks()
    c_weeks, c_months = group_completed(completed)
    projects = get_projects()
    active_projects = [p for p in projects if p.get("status") not in ("완료", "보류")]
    completed_projects = [p for p in projects if p.get("status") == "완료"]
    dropped_projects = [p for p in projects if p.get("status") == "보류"]
    file_counts = get_task_file_counts()
    dropzone = get_dropzone_tasks()

    # ── 반복 회차 꼬리표를 업무에 붙여 둔다 ──
    # 카드가 "🔁 3/10회" 를 적으려면 시리즈의 총 횟수를 알아야 하는데, 그건
    # task_series 에 있다. render_card 의 인자를 늘리는 대신 업무 dict 에
    # 달아 둔다 (밑줄로 시작하므로 아래 JSON 키 목록에는 들어가지 않는다).
    series_all = {s["id"]: s for s in get_all_series()}
    for _t in tasks + completed + dropzone:
        _sid = _t.get("series_id")
        if _sid and _sid in series_all:
            _t["_series_label"] = series_label(
                _t.get("series_seq") or 1, series_all[_sid]["total_count"])

    total = len(tasks)
    delayed_count = sum(1 for t in tasks if _stage.place(t, today).delayed)
    long_delayed_count = len(sgroups["long_delayed"])
    waiting_count = len(sgroups["waiting"])
    doing_count = len(sgroups["doing"])
    report_count = len(sgroups["report"])
    today_count = len(groups["today"])
    nodue_count = len(groups["no_due"])
    d3_count = len(groups["d3"])
    d7_count = len(groups["d7"])
    upcoming_count = len(groups["upcoming"])
    done_count = len(completed)
    dropzone_count = len(dropzone)

    # 고정 직원 명단(roster) + 데이터에 실제로 등장한 담당자 합집합
    # → 업무가 아직 없는 직원도 필터바·담당자 드롭다운에 항상 노출된다
    all_assignees = set(ROSTER)
    all_assignees.add(ALL_HANDS)
    for t in tasks:
        for a in (t.get("assignee") or "미정").split(","):
            all_assignees.add(a.strip())
    for t in completed:
        for a in (t.get("assignee") or "미정").split(","):
            all_assignees.add(a.strip())
    all_assignees -= set(RESIGNED)  # 퇴사자는 버튼에서 숨김 (과거 업무 이력은 유지)
    sorted_assignees = sorted(all_assignees, key=lambda x: (x == "미정", x == "모두", x))

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 업무 담당자 명단. 포털에서 받은 이름이 여기에 있는지 화면이 본다 — 없으면
    # 그 사람에게 업무를 맡길 수 없으니 관리자가 알아야 한다. `미정`·`모두` 는
    # 사람이 아니라서 담당자 필터가 아니라 **명단(ROSTER)** 에서 뽑는다.
    actor_names = sorted(set(ROSTER) - set(RESIGNED))
    roster_json = _script_json(actor_names)

    # ── 모든 업무 데이터를 JSON으로 내장 (API 없는 환경에서도 모달 조회 가능) ──
    all_tasks = {t["id"]: {k: t.get(k) for k in MODAL_FIELDS}
                 for t in tasks + completed + dropzone}
    # 단계 이력(반려 사유·요청 메모). 이력이 있는 업무에만 붙인다.
    import stage_flow as _stage_flow
    for _tid, _log in _stage_flow.history(all_tasks).items():
        all_tasks[_tid]["stage_log"] = _log
    tasks_json = _script_json(all_tasks)

    # ── 반복 시리즈 JSON (멈춘 것까지. 모달이 "3/10회" 를 적어야 한다) ──
    series_json = json.dumps(
        {s["id"]: {"freq": s["freq"], "total_count": s["total_count"],
                   "anchor_date": s["anchor_date"],
                   "stopped_at": s["stopped_at"],
                   "auto_rename": bool(s["auto_rename"])}
         for s in series_all.values()}, ensure_ascii=False)

    # ── 프로젝트 데이터 JSON ──
    projects_json = _script_json({p["id"]: p for p in projects})

    # ── display_num → task lookup (연관업무 색상 표시용) ──
    task_lookup = {}
    for t in tasks + completed + dropzone:
        dn = t.get("display_num")
        if dn:
            task_lookup[dn] = t

    # ── project_id → project lookup (카드에 프로젝트명 표시용) ──
    project_lookup = {p["id"]: p for p in projects}

    # 칸은 **단계**다 (stage.py). 마감은 카드의 배지로 남는다.
    # 완료 칸은 최근 7일만 — 전체 완료 목록은 아래 접이식 섹션에 그대로 있다.
    done7 = []
    for _t in completed:
        _c = (_t.get("closed_at") or "")[:10]
        try:
            _cd = datetime.strptime(_c, "%Y-%m-%d").date()
        except ValueError:
            continue
        if (today - _cd).days < 7:
            done7.append((_t, _cd))
    stage_columns = [
        ("⬜ 대기", "waiting", sgroups["waiting"]),
        ("▶ 진행중", "doing", sgroups["doing"]),
        ("🗣 보고/결정", "report", sgroups["report"]),
    ]
    # ── 간트차트 ──
    gantt_html = render_gantt(active_projects, tasks)
    task_gantt_html = generate_task_gantt(tasks, completed, projects)

    # ── 프로젝트 필터 칩 ──
    proj_filter_html = '<button class="filter-btn proj active" onclick="filterByProject(null)">📊 전체</button>'
    proj_options = ''
    for p in active_projects:
        title = esc(p.get("title", ""))
        pid = p.get("id", "")
        task_count = sum(1 for t in tasks if t.get("project_id") == pid)
        proj_filter_html += f'<button class="filter-btn proj" onclick="filterByProject(\'{pid}\')" ondblclick="openProjectModal(\'{pid}\')" title="{title} · 업무 {task_count}건 (클릭: 업무 필터 · 더블클릭: 상세)">{title[:10]}{"…" if len(title)>10 else ""} <span class="proj-cnt">{task_count}</span></button>'
        proj_options += f'<option value="{pid}">{esc(title)} ({task_count}건)</option>'

    # ── 완료된 프로젝트 (접이식 섹션) ──
    completed_projects_html = ""
    if completed_projects:
        cp_rows = "".join(
            f'<button class="filter-btn proj-done" onclick="openProjectModal(\'{esc(p.get("id",""))}\')" '
            f'title="{esc(p.get("title",""))} · 완료">'
            f'{esc(p.get("title","")[:10])}{"…" if len(p.get("title","")) > 10 else ""}</button>'
            for p in completed_projects)
        completed_projects_html = (
            '<details class="completed-projects"><summary>✅ 완료된 프로젝트 '
            f'<span class="count">{len(completed_projects)}</span></summary>'
            f'<div class="proj-done-list">{cp_rows}</div></details>')

    # ── 드랍된 프로젝트 (접이식 섹션, 완료된 프로젝트 다음) ──
    dropped_projects_html = ""
    if dropped_projects:
        dp_rows = "".join(
            f'<button class="filter-btn proj-drop" onclick="openProjectModal(\'{esc(p.get("id",""))}\')" '
            f'title="{esc(p.get("title",""))} · 드랍존">'
            f'{esc(p.get("title","")[:10])}{"…" if len(p.get("title","")) > 10 else ""}</button>'
            for p in dropped_projects)
        dropped_projects_html = (
            '<details class="dropped-projects"><summary>📥 드랍된 프로젝트 '
            f'<span class="count">{len(dropped_projects)}</span></summary>'
            f'<div class="proj-done-list">{dp_rows}</div></details>')

    col_html = ""
    for title, key, items in stage_columns:
        cards = "".join(render_stage_card(t, p, task_lookup, project_lookup, file_counts)
                        for t, p in items)
        if not cards:
            cards = '<div class="empty">없음</div>'
        col_html += f"""<div class="column" data-col="{key}">
    <div class="col-header">{title} <span class="count">{len(items)}</span></div>
    {cards}
</div>"""
    done7.sort(key=lambda x: x[1], reverse=True)
    d7_cards = "".join(render_completed_card(t, cd, "최근 7일", task_lookup, project_lookup, file_counts,
                                             foot_html=mini_moves(t))
                       for t, cd in done7) or '<div class="empty">없음</div>'
    col_html += f"""<div class="column" data-col="done7">
    <div class="col-header">✅ 완료 <span class="col-hint">최근 7일</span> <span class="count">{len(done7)}</span></div>
    {d7_cards}
</div>"""

    filter_btns = '<button class="filter-btn urgent" onclick="filterAssignee(\'긴급\')">🔥 긴급</button>'
    filter_btns += '<button class="filter-btn active" onclick="filterAssignee(\'ALL\')">ALL</button>'
    for a in sorted_assignees:
        if a == '모두':
            continue
        filter_btns += f'<button class="filter-btn" onclick="filterAssignee(\'{a}\')">{a}</button>'

    completed_html = ""
    if completed:
        completed_html += '<div class="divider">✅ 완료된 업무</div>'
        week_labels = {1: "W1 · 이번주", 2: "W2 · 지난주", 3: "W3 · 2주전", 4: "W4 · 3주전"}
        has_weeks = any(c_weeks.get(w) for w in range(1, 5))
        if has_weeks:
            completed_html += '<div class="section-title">📅 주 단위</div><div class="board">'
            for w in range(1, 5):
                items = c_weeks.get(w, [])
                cards = "".join(render_completed_card(t, cd, week_labels[w], task_lookup, project_lookup, file_counts) for t, cd in items)
                if not cards:
                    cards = '<div class="empty">없음</div>'
                completed_html += f"""<div class="column" data-col="week-{w}">
    <div class="col-header">{week_labels[w]} <span class="count">{len(items)}</span></div>
    {cards}
</div>"""
            completed_html += '</div>'

        month_labels = {1: "M1 · 이번달", 2: "M2 · 지난달", 3: "M3 · 2달전", 4: "M4 · 3달전"}
        has_months = any(c_months.get(m) for m in range(1, 5))
        if has_months:
            completed_html += '<div class="section-title">📆 월 단위</div><div class="board">'
            for m in range(1, 5):
                items = c_months.get(m, [])
                cards = "".join(render_completed_card(t, cd, month_labels[m], task_lookup, project_lookup, file_counts) for t, cd in items)
                if not cards:
                    cards = '<div class="empty">없음</div>'
                completed_html += f"""<div class="column" data-col="month-{m}">
    <div class="col-header">{month_labels[m]} <span class="count">{len(items)}</span></div>
    {cards}
</div>"""
            completed_html += '</div>'

    if completed_html:
        completed_html = f'<div id="completedSection">{completed_html}</div>'

    # ── 장기지연 (접이식 섹션, 완료된 업무 다음) ──
    long_delayed_html = ""
    if sgroups["long_delayed"]:
        # 대기 업무만 온다 — 손대고 있는 일은 제 칸에 남는다 (stage.place).
        ld_cards = "".join(render_stage_card(t, p, task_lookup, project_lookup, file_counts)
                           for t, p in sgroups["long_delayed"])
        long_delayed_html = f"""<details class="long-delayed-section" id="longDelayedSection">
<summary>⏳ 장기지연 <span class="count" id="ld-count">{long_delayed_count}</span>
<span class="ld-hint">시작하지 않은 채 마감 후 {LONG_DELAY_DAYS}일 초과</span></summary>
<div class="board">
<div class="column" data-col="long_delayed">
    <div class="col-header">⏳ 장기지연 <span class="count">{long_delayed_count}</span></div>
    {ld_cards}
</div>
</div>
</details>"""

    # ── 드랍존 (접이식 섹션, 장기지연 다음) — 연기/보류된 업무 ──
    dropzone_html = ""
    if dropzone:
        dz_cards = "".join(
            render_card(t, dday(t.get("due_at")), task_lookup, project_lookup, file_counts, extra_cls="dz")
            for t in dropzone)
        dropzone_html = f"""<details class="dropzone-section" id="dropzoneSection">
<summary>📥 드랍존 <span class="count" id="dz-count">{dropzone_count}</span>
<span class="dz-hint">연기된 업무 · 마감 집계에서 제외</span></summary>
<div class="board">
<div class="column" data-col="dropzone">
    <div class="col-header">📥 드랍존 <span class="count">{dropzone_count}</span></div>
    {dz_cards}
</div>
</div>
</details>"""

    # Ver1 을 닫아(2026-12-17) Ver1·Ver2 를 오가는 단추는 없다.
    ver_switch_html = ""

    # 주간리포트는 두 화면 다 만든다 — 내려받는 파일이다 (2026-12-10, Ver2 로 옮기면서).
    weekly_btn_html = ('<button class="weekly-report-btn" id="weeklyReportBtn" '
                       'onclick="requestWeeklyReport()" title="선택 직원의 주간리포트 생성">'
                       '📊 주간리포트</button>')
    # 에이전트는 텔레그램을 쓴다(role.py) — 두 서비스가 같은 방에 보내지 않게 Ver1 만.
    if _role.is_secondary():
        agent_fab_html = ""
    else:
        agent_fab_html = ('<button class="agent-fab" id="agentFab" onclick="toggleAgent()" '
                          'title="에이전트 보드">🤖</button>')

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>브랜업 대시보드</title>
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<meta http-equiv="Expires" content="0">
<meta http-equiv="refresh" content="600">
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    background: #0f1117;
    color: #e1e4e8;
    min-height: 100vh;
    padding-bottom: 80px;
}}
.header {{
    background: linear-gradient(135deg, #1a1c2e 0%, #16181d 100%);
    padding: 24px 32px;
    border-bottom: 1px solid #2a2d3a;
}}
.header h1 {{ font-size: 24px; font-weight: 700; }}
.search-box {{ display: inline-flex; gap: 6px; align-items: center; }}
.search-input {{ background: #0f1117; border: 1px solid #30363d; color: #c9d1d9; border-radius: 6px; padding: 9px 18px; font-size: 20px; width: 330px; outline: none; }}
.search-input:focus {{ border-color: #58a6ff; }}
.search-input::placeholder {{ color: #6e7681; }}
.search-btn, .search-clear {{ background: none; border: 1px solid #30363d; color: #c9d1d9; cursor: pointer; font-size: 22px; padding: 8px 14px; border-radius: 6px; line-height: 1; }}
.search-btn:hover {{ background: #21262d; border-color: #58a6ff; color: #58a6ff; }}
.search-clear:hover {{ background: #21262d; border-color: #da3633; color: #f85149; }}
.card.search-hidden {{ display: none; }}
.attach-icon {{ font-size: 12px; margin-left: 3px; vertical-align: middle; }}
.header .sub {{ color: #8b949e; font-size: 13px; margin-top: 4px; }}
.header .refresh-btn {{ background: none; border: 1px solid #30363d; color: #c9d1d9; cursor: pointer; font-size: 18px; padding: 2px 8px; border-radius: 6px; margin-left: 10px; vertical-align: middle; }}
.header .refresh-btn:hover {{ background: #21262d; border-color: #58a6ff; color: #58a6ff; }}
/* 남의 업무는 보기만 (2026-12-17) — applyTaskPermission 이 붙인다. 파일 목록처럼
   나중에 그려지는 것도 가려야 해서 class 로 숨긴다. 막는 것은 서버다(403). */
.modal.ro .modal-btn-delete, .modal.ro .recur-stop-btn, .modal.ro .file-dropzone,
.modal.ro .file-del, .modal.ro .related-input, .modal.ro .related-input + button,
.modal.ro.noclaim .modal-btn-save,
.modal.noprog .modal-btn-complete, .modal.noprog .modal-btn-uncomplete,
.modal.noprog .modal-btn-dropzone, .modal.noprog .modal-btn-undropzone,
.modal.noprog .stage-actions .btn-stage:not(.ok):not(.no) {{ display: none !important; }}
.modal.ro .summary-view {{ cursor: default; }}
.modal .ro-note {{ margin: 0 0 10px; padding: 6px 10px; font-size: 12px; color: #8b949e;
    background: #161b22; border: 1px solid #2a2d3a; border-radius: 6px; }}
.filters {{
    display: flex; gap: 8px; padding: 12px 32px;
    background: #16181d; border-bottom: 1px solid #2a2d3a;
    flex-wrap: wrap; align-items: center;
}}
.filter-btn {{
    padding: 6px 16px;
    border-radius: 20px; border: 1px solid #2a2d3a;
    background: #1c1f2a; color: #8b949e;
    font-size: 12px; font-weight: 600;
    cursor: pointer; transition: all 0.2s;
}}
.filter-btn:hover {{ border-color: #58a6ff; color: #e1e4e8; }}
.filter-btn.active {{
    background: #58a6ff; color: #000;
    border-color: #58a6ff;
}}
.filter-btn.urgent {{
    border-color: #da3633; color: #f85149;
}}
.filter-btn.urgent:hover {{ border-color: #f85149; background: rgba(248,81,73,0.1); }}
.filter-btn.urgent.active {{
    background: #da3633; color: #fff; border-color: #da3633;
}}
.stats {{
    display: flex; gap: 16px; padding: 16px 32px;
    background: #16181d; border-bottom: 1px solid #2a2d3a;
    flex-wrap: wrap;
}}
.stat {{
    background: #1c1f2a; border-radius: 8px; padding: 12px 20px;
    min-width: 100px; text-align: center;
}}
.stat .num {{ font-size: 28px; font-weight: 800; color: #58a6ff; }}
.stat .label {{ font-size: 11px; color: #8b949e; margin-top: 2px; text-transform: uppercase; }}
.stat.danger .num {{ color: #f85149; }}
.stat.warn .num {{ color: #d2991d; }}
.stat.done .num {{ color: #3fb950; }}
.stat.drop .num {{ color: #a371f7; }}
/* 통계 카드 클릭 = 해당 카테고리만 보기 */
.stat {{ cursor: pointer; border: 1px solid transparent; transition: background .15s, border-color .15s; }}
.stat:hover {{ background: #232735; border-color: #3a4050; }}
.stat.cat-active {{ border-color: #58a6ff; background: #232b3a; }}
.stat.cat-active .label {{ color: #58a6ff; font-weight: 700; }}
.cat-clear-btn {{
    align-self: center; margin-left: 4px;
    background: none; border: 1px solid #30363d; color: #8b949e;
    border-radius: 6px; padding: 6px 12px; font-size: 12px; cursor: pointer;
}}
.cat-clear-btn:hover {{ border-color: #58a6ff; color: #58a6ff; }}
.weekly-report-btn {{
    display: none;
    padding: 8px 16px;
    background: #238636; color: #fff;
    border: none; border-radius: 8px;
    font-size: 13px; font-weight: 600; cursor: pointer;
    white-space: nowrap;
    transition: background .2s;
}}
.weekly-report-btn:hover {{ background: #2ea043; }}
.weekly-report-btn.active {{ display: inline-block; }}
.board {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
    gap: 16px;
    padding: 24px 32px;
}}
.column {{
    background: #16181d;
    border-radius: 12px;
    border: 1px solid #2a2d3a;
    overflow: hidden;
}}
.col-header {{
    padding: 12px 16px;
    font-weight: 700; font-size: 14px;
    border-bottom: 1px solid #2a2d3a;
    background: #1c1f2a;
    display: flex; justify-content: space-between; align-items: center;
}}
.count {{
    background: #2a2d3a;
    padding: 2px 10px; border-radius: 10px;
    font-size: 12px; font-weight: 600;
}}
.card {{
    background: #1c1f2a;
    margin: 8px 12px; padding: 14px;
    border-radius: 8px; border: 1px solid #2a2d3a;
    transition: border-color 0.2s, opacity 0.2s;
    cursor: pointer;
}}
.card:hover {{ border-color: #58a6ff; }}
.card.done {{ border-color: #1a3a2a; }}
.card.done:hover {{ border-color: #3fb950; }}
.card.hidden {{ display: none; }}
.card .title {{
    font-size: 13px; line-height: 1.5; margin: 8px 0; color: #e1e4e8;
}}
.rel-chips {{
    display: inline-flex; gap: 3px; margin-left: auto; float: right;
    flex-wrap: wrap; max-width: 50%;
}}
.rel-chip {{
    display: inline-block; padding: 1px 6px; border-radius: 8px;
    font-size: 10px; font-weight: 700; cursor: pointer;
    opacity: 0.85; transition: opacity 0.15s;
}}
.rel-chip:hover {{ opacity: 1; }}
.card .meta {{
    display: flex; justify-content: space-between;
    font-size: 11px; color: #8b949e;
    margin-top: 8px; padding-top: 8px; border-top: 1px solid #2a2d3a;
}}
.empty {{
    padding: 32px; text-align: center; color: #484f5a; font-size: 13px;
}}
.badge-delayed {{ background: #f85149; color: #fff; }}
.badge-today {{ background: #f0883e; color: #fff; }}
.badge-urgent {{ background: #d2991d; color: #000; }}
.badge-soon {{ background: #3fb950; color: #000; }}
.badge-ok {{ background: #58a6ff; color: #000; }}
.badge-nodue {{ background: #484f5a; color: #ccc; }}
.badge-done {{ background: #1a3a2a; color: #3fb950; }}
.prio-icon {{
    font-size: 14px; margin-left: 4px;
    vertical-align: middle;
}}
.project-tag {{
    display: inline-block; margin-left: 6px;
    padding: 1px 6px; border-radius: 4px;
    font-size: 10px; font-weight: 600;
    background: rgba(63,185,80,0.12); color: #3fb950;
    border: 1px solid rgba(63,185,80,0.2);
    vertical-align: middle; max-width: 140px;
    overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}}
/* 반복 회차. 눈에 띄되 마감일(D-day)보다 조용해야 한다 — 급한 것은 날짜다. */
.recur-chip {{
    display: inline-block; padding: 1px 6px; border-radius: 4px;
    font-size: 10px; font-weight: 600;
    background: rgba(163,113,247,0.12); color: #a371f7;
    border: 1px solid rgba(163,113,247,0.25);
    vertical-align: middle; white-space: nowrap;
}}
/* 생성 모달의 반복 칸 */
.recur-box {{
    margin-top: 6px; padding: 8px 10px;
    background: #0f1117; border: 1px solid #2a2d3a; border-radius: 6px;
}}
.recur-box.hidden {{ display: none; }}
.recur-row {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
.recur-row select, .recur-row input[type=number] {{
    padding: 6px 10px; background: #161922; border: 1px solid #2a2d3a;
    border-radius: 6px; color: #e1e4e8; font-size: 13px;
}}
.recur-row input[type=number] {{ width: 72px; }}
.recur-row input:disabled {{ opacity: .4; }}
.recur-check {{ display: flex; align-items: center; gap: 6px; font-size: 12px; cursor: pointer; }}
.recur-hint {{ font-size: 11px; color: #8b949e; margin-top: 6px; line-height: 1.5; }}
.recur-preview {{
    margin-top: 8px; font-size: 11px; line-height: 1.7; color: #8b949e;
    border-top: 1px dashed #2a2d3a; padding-top: 7px;
}}
.recur-preview.hidden {{ display: none; }}
.recur-preview b {{ color: #c9b6f5; font-weight: 600; }}
.recur-preview .bad {{ color: #e3b341; }}
.recur-info {{
    margin-top: 6px; padding: 8px 10px; font-size: 12px; line-height: 1.6;
    background: rgba(163,113,247,0.08); border: 1px solid rgba(163,113,247,0.2);
    border-radius: 6px; color: #c9b6f5;
}}
.recur-stop-btn {{
    /* 체크박스 라벨이 inline-flex 라 기본값이면 같은 줄로 붙어 겹친다. */
    display: block; margin-top: 10px; padding: 5px 10px;
    font-size: 11px; font-weight: 600;
    background: #30363d; color: #e1e4e8; border: 1px solid #484f5a;
    border-radius: 6px; cursor: pointer;
}}
.recur-stop-btn:hover {{ background: #3d444d; }}
.scope-ask {{
    margin-top: 8px; padding: 10px; border-radius: 6px;
    background: rgba(210,153,29,0.1); border: 1px solid rgba(210,153,29,0.3);
    font-size: 12px; line-height: 1.6; color: #e3b341;
}}
.scope-ask button {{
    margin: 8px 6px 0 0; padding: 6px 12px; font-size: 12px; font-weight: 600;
    border: none; border-radius: 6px; cursor: pointer;
}}
.scope-this {{ background: #1f6feb; color: #fff; }}
.scope-following {{ background: #8957e5; color: #fff; }}
.scope-cancel {{ background: #30363d; color: #e1e4e8; }}
.dday {{
    display: inline-block; padding: 2px 8px;
    border-radius: 4px; font-size: 11px;
    font-weight: 700; letter-spacing: 0.5px;
}}
.divider {{
    padding: 24px 32px 0;
    font-size: 20px; font-weight: 800;
    color: #3fb950;
    border-top: 2px solid #1a3a2a;
    margin-top: 8px;
}}
.section-title {{
    padding: 16px 32px 0;
    font-size: 13px; color: #8b949e;
    font-weight: 600; letter-spacing: 1px;
}}
.footer {{
    text-align: center; padding: 24px;
    color: #484f5a; font-size: 11px;
}}
/* ── 모달 ── */
.modal-overlay {{
    display: none;
    position: fixed; top: 0; left: 0; right: 0; bottom: 0;
    background: rgba(0,0,0,0.7);
    z-index: 1000;
    justify-content: center; align-items: center;
    /* 모달은 overlay 의 flex 자식이라 둘 이상 열리면 나란히 놓인다.
       넓어진 뒤에는 셋만 열려도 화면을 가장자리까지 꽉 채우므로
       여백과 간격을 둔다 - 모자라면 flex 가 알아서 줄여 준다. */
    padding: 16px; gap: 16px;
}}
.modal-overlay.active {{ display: flex; }}
.modal {{
    background: #16181d;
    border: 1px solid #2a2d3a;
    border-radius: 16px;
    width: 90%; max-width: 520px;
    max-height: 85vh; overflow-y: auto;
    box-shadow: 0 20px 60px rgba(0,0,0,0.5);
}}
/* 업무·프로젝트 상세는 내용이 많아 520px 에서는 글이 줄바꿈으로 뭉친다.
   지금 크기를 최소로 두고 창 넓이의 1/3 까지 늘린다.
   min-width: 520px 가 아니라 max() 인 이유: CSS 는 min-width 를 max-width 보다
   나중에 적용하므로, min-width 를 쓰면 폭 400px 짜리 화면에서도 520px 를
   밀어붙여 가로 스크롤이 생긴다. max() 는 max-width 에 지므로 안전하다. */
.modal.wide {{
    width: max(520px, 50vw);
    max-width: 92%;
}}
.modal-header {{
    padding: 20px 24px 12px;
    display: flex; justify-content: space-between; align-items: flex-start;
}}
.modal-header h2 {{ font-size: 18px; color: #e1e4e8; }}
.modal-close {{
    background: none; border: none; color: #8b949e;
    font-size: 24px; cursor: pointer; padding: 0 4px;
    line-height: 1;
}}
.modal-close:hover {{ color: #f85149; }}
.modal-share {{
    background: none; border: none; color: #8b949e;
    font-size: 16px; cursor: pointer; padding: 0 8px;
    line-height: 1; margin-left: auto;
}}
.modal-share:hover {{ color: #58a6ff; }}
.modal-share.copied {{ color: #3fb950; }}
.modal-body {{ padding: 0 24px 24px; }}
.modal-field {{
    margin-bottom: 16px;
}}
.modal-field label {{
    display: block; font-size: 11px; color: #8b949e;
    margin-bottom: 6px; text-transform: uppercase;
    letter-spacing: 0.5px;
}}
/* 체크박스 줄은 위 두 규칙(label display:block, input width:100%)에 그대로
   걸린다 — 체크박스가 한 줄을 통째로 먹고 글자가 아래로 떨어졌다.
   .recur-check 만으로는 특이성에서 져서 여기서 다시 쓴다. */
.modal-field label.recur-check {{
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 12px; color: #e1e4e8; margin-bottom: 0;
    text-transform: none; letter-spacing: normal;
    white-space: nowrap; cursor: pointer; vertical-align: middle;
}}
.modal-field .recur-check input[type="checkbox"] {{
    width: auto; min-width: 0; flex: 0 0 auto;
    padding: 0; margin: 0;
}}
.modal-field .recur-row select {{ width: auto; padding: 6px 10px; }}
.modal-field .recur-row input[type="number"] {{ width: 72px; padding: 6px 10px; }}
.modal-field input, .modal-field textarea, .modal-field select {{
    width: 100%; padding: 10px 14px;
    background: #0f1117;
    border: 1px solid #2a2d3a;
    border-radius: 8px; color: #e1e4e8;
    font-size: 14px; font-family: inherit;
}}
.modal-field input:focus, .modal-field textarea:focus, .modal-field select:focus {{
    outline: none; border-color: #58a6ff;
}}
.modal-field select[multiple] {{
    min-height: 110px;
    padding: 6px 8px;
}}
.modal-field select[multiple] option {{
    padding: 5px 10px; border-radius: 4px; margin: 1px 0;
}}
.modal-field select[multiple] option:checked {{
    background: linear-gradient(135deg, #1f6feb, #58a6ff);
    color: #fff;
}}
.modal-field textarea {{
    resize: vertical; min-height: 80px;
}}
/* 업무 '내용' 입력칸: 기본 높이를 2배로 (내용 있으면 JS 로 자동 확장) */
.modal-field textarea.edit-summary {{ min-height: 160px; }}
/* 업무 '내용' 보기 칸. 붙여 넣은 이미지·파일 링크가 그려진다. 누르면 입력칸으로
   바뀐다 (저장되는 값은 입력칸의 글자 그대로다). */
.summary-view {{
    min-height: 160px; padding: 10px 12px; box-sizing: border-box;
    background: #0f1117; border: 1px solid #2a2d3a; border-radius: 8px;
    color: #e1e4e8; font-size: 13px; line-height: 1.6;
    white-space: pre-wrap; word-break: break-word; cursor: text;
}}
.summary-view:hover {{ border-color: #3a3f52; }}
.summary-view .sv-empty {{ color: #6e7681; }}
.summary-view img.sv-img {{
    display: block; max-width: 100%; max-height: 420px; margin: 6px 0;
    border: 1px solid #2a2d3a; border-radius: 6px; cursor: zoom-in;
}}
.summary-view a.sv-file {{
    color: #58a6ff; text-decoration: none; background: #161b22;
    border: 1px solid #1f3a5f; border-radius: 4px; padding: 1px 6px;
}}
.summary-view a.sv-file:hover {{ text-decoration: underline; }}
.summary-view a.sv-link {{ color: #58a6ff; text-decoration: underline; word-break: break-all; }}
.summary-view .sv-gone {{ color: #8b949e; font-style: italic; }}
/* ── 날짜 입력 달력 아이콘 ──
   다크 배경(#0f1117)에 브라우저 기본 달력 아이콘이 검정으로 그려져 안 보였다.
   color-scheme: dark 로 드롭다운 달력 패널까지 다크로 맞추고,
   아이콘은 밝은 SVG 로 직접 교체한다. (업무/프로젝트 신규·상세 팝업 공통) */
input[type="date"] {{
    color-scheme: dark;
}}
input[type="date"]::-webkit-calendar-picker-indicator {{
    width: 17px; height: 17px;
    margin-left: 4px;
    cursor: pointer;
    opacity: 1;
    border-radius: 4px;
    background-repeat: no-repeat;
    background-position: center;
    background-size: 17px 17px;
    background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23e1e4e8' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><rect x='3' y='4' width='18' height='18' rx='2'/><line x1='16' y1='2' x2='16' y2='6'/><line x1='8' y1='2' x2='8' y2='6'/><line x1='3' y1='10' x2='21' y2='10'/></svg>");
}}
input[type="date"]::-webkit-calendar-picker-indicator:hover {{
    background-color: #2a2d3a;
    background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%2358a6ff' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><rect x='3' y='4' width='18' height='18' rx='2'/><line x1='16' y1='2' x2='16' y2='6'/><line x1='8' y1='2' x2='8' y2='6'/><line x1='3' y1='10' x2='21' y2='10'/></svg>");
}}
/* ── 파일 첨부 ── */
.file-dropzone {{
    border: 2px dashed #2a2d3a; border-radius: 8px;
    padding: 16px; text-align: center;
    cursor: pointer; transition: border-color .2s;
    background: #0d1117; margin-bottom: 10px;
}}
.file-dropzone:hover, .file-dropzone.dragover {{
    border-color: #1f6feb; background: #161b22;
}}
.file-dropzone span {{
    color: #8b949e; font-size: 12px;
}}
.file-list {{ display: flex; flex-direction: column; gap: 6px; }}
.file-item {{
    display: flex; align-items: center; gap: 8px;
    background: #0f1117; border: 1px solid #1a2a3a;
    border-radius: 6px; padding: 8px 10px;
}}
.file-icon {{ font-size: 16px; flex-shrink: 0; }}
.file-name {{
    flex: 1; color: #58a6ff; font-size: 12px;
    text-decoration: none; overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap;
}}
.file-name:hover {{ text-decoration: underline; }}
.file-size {{
    color: #8b949e; font-size: 11px; flex-shrink: 0;
}}
.file-del {{
    color: #f85149; cursor: pointer; font-size: 14px;
    flex-shrink: 0; padding: 2px 6px; border-radius: 4px;
}}
.file-del:hover {{ background: #3a1a1a; }}
.file-empty {{
    color: #484f5a; font-size: 12px; text-align: center;
    padding: 10px;
}}
.file-limit-info {{
    color: #484f5a; font-size: 11px; margin-top: 6px;
    text-align: right;
}}
.modal-actions {{
    display: flex; gap: 10px; margin-top: 20px;
    flex-wrap: wrap;
}}
.modal-actions.top {{ margin: 4px 0 14px; padding-bottom: 14px; border-bottom: 1px solid #2a2d3a; }}
.modal-actions.top button {{ padding: 7px 14px; }}
/* 카드 아래 칸 이동 버튼 */
/* 단계 보드: auto-fill 은 넓은 화면에 빈 칸 자리를 남겨 카드 4개가 좁게 붙는다.
   auto-fit 은 빈 자리를 접어 네 칸이 폭을 나눠 갖는다(좁은 화면은 그대로 줄바꿈).
   아주 넓은 화면에서 요약 카드가 길게 늘어나지 않도록 칸은 최대 500px.
   칸 최대를 minmax(…, 500px) 로 주면 auto-fit 이 칸 수를 500 기준으로 세어 1728 폭에서
   넷째 칸이 아래로 떨어진다 — 그래서 보드 전체 폭을 4×500 + 틈 3×16 + 좌우 여백 64 로 묶는다. */
.stage-board {{ grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); max-width: 2112px; box-sizing: border-box; }}
.card.just-moved {{ animation: justMoved 1.2s ease-out; }}
@keyframes justMoved {{ 0% {{ box-shadow: 0 0 0 2px #58a6ff; }} 100% {{ box-shadow: 0 0 0 0 transparent; }} }}
.mini-moves {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }}
.mini-move {{ padding: 4px 10px; font-size: 12px; font-weight: 600; color: #c9d1d9;
    background: #232734; border: 1px solid #30363d; border-radius: 6px; cursor: pointer; }}
.mini-move:hover {{ border-color: #58a6ff; color: #fff; }}
.mini-move:disabled {{ opacity: .45; cursor: not-allowed; }}
.mini-approve {{ display: none; color: #3fb950; border-color: #238636; }}
.card.is-mine .mini-approve {{ display: inline-block; }}
.card-report-ask {{ display: flex; gap: 6px; margin-top: 8px; }}
.card-report-ask select {{ flex: 1; min-width: 0; padding: 4px 6px; background: #0f1117;
    color: #e1e4e8; border: 1px solid #30363d; border-radius: 6px; font-size: 12px; }}
.modal-actions button {{
    padding: 10px 20px; border-radius: 8px;
    font-size: 13px; font-weight: 600;
    cursor: pointer; border: 1px solid #2a2d3a;
    transition: all 0.15s;
}}
.btn-save {{
    background: #238636; color: #fff; border-color: #238636;
}}
.btn-save:hover {{ background: #2ea043; }}
.btn-complete {{
    background: #1a3a2a; color: #3fb950; border-color: #3fb950;
}}
.btn-complete:hover {{ background: #1f4a33; }}
.btn-delete {{
    background: #3a1a1a; color: #f85149; border-color: #f85149;
}}
.btn-delete:hover {{ background: #4a1f1f; }}
.btn-uncomplete {{
    background: #1a2a3a; color: #58a6ff; border-color: #58a6ff;
}}
.btn-uncomplete:hover {{ background: #1f344a; }}
.btn-cancel {{
    background: #1c1f2a; color: #8b949e;
}}
.btn-cancel:hover {{ color: #e1e4e8; }}
.btn-save.disabled, .btn-complete.disabled, .btn-delete.disabled, .btn-uncomplete.disabled {{
    filter: grayscale(1);
    opacity: 0.35;
    cursor: not-allowed;
    pointer-events: none;
}}
.modal-status {{
    font-size: 12px; color: #8b949e; margin-bottom: 16px;
    padding: 8px 12px; background: #1c1f2a; border-radius: 8px;
}}
.modal-status strong {{ color: #e1e4e8; }}
.toast {{
    position: fixed; bottom: 100px; left: 50%; transform: translateX(-50%);
    background: #238636; color: #fff; padding: 12px 24px;
    border-radius: 8px; font-size: 13px; font-weight: 600;
    z-index: 2000; opacity: 0; transition: opacity 0.3s;
    pointer-events: none;
}}
.toast.show {{ opacity: 1; }}
.toast.error {{ background: #f85149; }}

/* ── 생성 FAB ── */
.create-fab {{
    position: fixed; bottom: 96px; right: 24px;
    width: 56px; height: 56px;
    border-radius: 50%; border: none;
    background: linear-gradient(135deg, #3fb950, #238636);
    color: #fff; font-size: 24px; font-weight: 700;
    cursor: pointer; z-index: 500;
    box-shadow: 0 4px 20px rgba(63,185,80,0.3);
    transition: all 0.2s;
    display: flex; align-items: center; justify-content: center;
}}
.create-fab:hover {{
    transform: scale(1.08);
    box-shadow: 0 6px 28px rgba(63,185,80,0.5);
}}
.create-fab.active {{
    background: #f85149; transform: rotate(45deg);
}}
.create-menu {{
    position: fixed; bottom: 160px; right: 24px;
    display: flex; flex-direction: column; gap: 8px;
    z-index: 499; opacity: 0; pointer-events: none;
    transition: opacity 0.2s;
}}
.create-menu.open {{
    opacity: 1; pointer-events: auto;
}}
.create-menu button {{
    padding: 10px 20px; border-radius: 8px;
    border: 1px solid #2a2d3a;
    background: #1c1f2a; color: #e1e4e8;
    font-size: 13px; font-weight: 600;
    cursor: pointer; text-align: left;
    white-space: nowrap; transition: all 0.15s;
}}
.create-menu button:hover {{
    border-color: #58a6ff; background: #1f2937;
}}

/* ── 에이전트 보드 ── */
.agent-fab {{
    position: fixed; bottom: 24px; right: 24px;
    width: 56px; height: 56px;
    border-radius: 50%; border: none;
    background: linear-gradient(135deg, #58a6ff, #3fb950);
    color: #fff; font-size: 26px;
    cursor: pointer; z-index: 500;
    box-shadow: 0 4px 20px rgba(88,166,255,0.3);
    transition: all 0.2s;
    display: flex; align-items: center; justify-content: center;
}}
.agent-fab:hover {{
    transform: scale(1.08);
    box-shadow: 0 6px 28px rgba(88,166,255,0.5);
}}
.agent-fab.active {{
    background: #f85149;
    transform: rotate(45deg);
}}
.agent-panel {{
    position: fixed; bottom: 0; left: 0; right: 0;
    background: #16181d;
    border-top: 2px solid #2a2d3a;
    z-index: 600;
    max-height: 0;
    overflow: hidden;
    transition: max-height 0.3s ease;
    display: flex; flex-direction: column;
}}
.agent-panel.open {{
    max-height: 420px;
}}
.agent-messages {{
    flex: 1; overflow-y: auto;
    padding: 16px 20px;
    display: flex; flex-direction: column;
    gap: 10px;
    min-height: 60px;
    max-height: 280px;
}}
.agent-msg {{
    padding: 10px 14px; border-radius: 12px;
    font-size: 13px; line-height: 1.6;
    max-width: 92%;
    animation: fadeIn 0.2s ease;
}}
@keyframes fadeIn {{ from {{ opacity: 0; transform: translateY(8px); }} to {{ opacity: 1; transform: translateY(0); }} }}
.agent-msg.user {{
    align-self: flex-end;
    background: #1f6feb; color: #fff;
    border-bottom-right-radius: 4px;
}}
.agent-msg.bot {{
    align-self: flex-start;
    background: #1c1f2a; color: #e1e4e8;
    border-bottom-left-radius: 4px;
    white-space: pre-wrap;
    word-break: break-word;
}}
.agent-msg.bot strong {{ color: #58a6ff; }}
.agent-input-area {{
    display: flex; gap: 8px; padding: 12px 20px;
    border-top: 1px solid #2a2d3a;
    background: #0f1117;
}}
.agent-input {{
    flex: 1; padding: 10px 14px;
    background: #1c1f2a; border: 1px solid #2a2d3a;
    border-radius: 8px; color: #e1e4e8;
    font-size: 14px; font-family: inherit;
}}
.agent-input:focus {{ outline: none; border-color: #58a6ff; }}
.agent-input::placeholder {{ color: #484f5a; }}
.agent-send {{
    padding: 10px 18px;
    background: #238636; color: #fff;
    border: none; border-radius: 8px;
    font-size: 14px; font-weight: 600;
    cursor: pointer; transition: all 0.15s;
}}
.agent-send:hover {{ background: #2ea043; }}
.agent-chips {{
    display: flex; gap: 6px; padding: 8px 20px 12px;
    flex-wrap: wrap;
}}
.agent-chip {{
    padding: 5px 12px;
    border-radius: 14px; border: 1px solid #2a2d3a;
    background: #1c1f2a; color: #8b949e;
    font-size: 11px; cursor: pointer;
    transition: all 0.15s;
    white-space: nowrap;
}}
.agent-chip:hover {{
    border-color: #58a6ff; color: #e1e4e8;
    background: #1f2937;
}}
.agent-typing {{
    align-self: flex-start;
    color: #484f5a; font-size: 12px;
    padding: 8px 14px;
}}
/* ── 간트차트 ── */
.gantt-section {{
    margin: 16px 32px 0; background: #16181d;
    border-radius: 12px; border: 1px solid #2a2d3a;
    overflow: hidden;
}}
.gantt-header {{
    padding: 12px 16px; display: flex;
    justify-content: space-between; align-items: center;
    border-bottom: 1px solid #2a2d3a;
}}
.gantt-title {{ font-weight: 700; font-size: 14px; color: #e1e4e8; }}
.gantt-refresh {{
    background: #1f6feb; color: #fff; border: none;
    border-radius: 6px; padding: 4px 12px;
    cursor: pointer; font-size: 14px; font-weight: 700;
}}
.gantt-refresh:hover {{ background: #388bfd; }}
.gantt-chart {{
    padding: 8px 16px; position: relative;
    min-height: 40px;
}}
.gantt-grid {{ position: absolute; top: 0; left: 0; right: 0; bottom: 0; pointer-events: none; z-index: 0; }}
.gantt-grid-week {{ position: absolute; top: 0; bottom: 0; }}
.gantt-today-line {{
    position: absolute; top: 0; bottom: 0;
    width: 3px; background: #f85149;
    opacity: 0.9; z-index: 15; pointer-events: none;
    box-shadow: 0 0 8px rgba(248,81,73,0.5);
}}
.gantt-today-label {{
    position: absolute; top: -16px; left: -14px;
    font-size: 10px; color: #f85149; font-weight: 800;
    white-space: nowrap;
    background: #0d1117; padding: 1px 4px; border-radius: 3px;
    border: 1px solid rgba(248,81,73,0.3);
}}
.gantt-ticks {{ position: relative; height: 40px; z-index: 1; margin-bottom: 4px; }}
.gantt-tick-day {{ position: absolute; top: 0; height: 100%; width: 1px; background: #21262d; z-index: 0; }}
.gantt-tick-day.month {{ background: #30363d; }}
.gantt-tick-month-label {{ position: absolute; top: 0; transform: translateX(-8px); z-index: 2; font-size: 11px; color: #58a6ff; font-weight: 700; }}
.gantt-tick-date-label {{ position: absolute; top: 18px; transform: translateX(-50%); z-index: 2; font-size: 9px; color: #8b949e; white-space: nowrap; }}
.gantt-row {{
    display: flex; align-items: center; gap: 8px;
    padding: 4px 0; cursor: pointer;
}}
.gantt-label {{
    width: auto; min-width: 120px; max-width: 200px;
    font-size: 12px; color: #ffffff;
    text-align: right; flex-shrink: 0;
    overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}}
.gantt-count {{
    font-size: 10px; color: #484f5a;
    background: #1c1f2a; border-radius: 4px;
    padding: 0 4px; min-width: 18px; text-align: center;
}}
.gantt-bar-wrap {{
    flex: 1; height: 18px; position: relative;
    background: #0f1117; border-radius: 4px;
}}
.gantt-bar {{
    position: absolute; top: 2px; height: 14px;
    border-radius: 3px; min-width: 6px;
    transition: opacity 0.15s;
}}
.gantt-range {{
    display: flex; justify-content: space-between;
    padding: 4px 16px 8px; font-size: 10px; color: #484f5a;
    border-top: 1px solid #2a2d3a;
}}
/* ── 업무 간트차트 (tg-*) ── */
.tg-section {{
    padding: 0 0 24px 0;
}}
.tg-container {{
    overflow-x: auto;
    margin: 12px 32px 0;
    border: 1px solid #30363d;
    border-radius: 12px;
    background: #0f1117;
    max-height: 70vh;
}}
.tg-scroll-area {{
    position: relative;
    display: inline-block;
    min-width: 100%;
}}
.tg-header-row {{
    display: flex; flex-wrap: nowrap;
    position: sticky; z-index: 10;
    background: #16181d;
}}
.tg-month-row {{
    top: 0; z-index: 11;
    border-bottom: 2px solid #30363d;
    box-shadow: 0 1px 3px rgba(0,0,0,0.3);
}}
.tg-day-row {{
    top: 28px; z-index: 10;
    border-bottom: 2px solid #30363d;
}}
.tg-label-cell {{
    flex: 0 0 180px;
    position: sticky; left: 0;
    background: #1c1f2a; z-index: 12;
    padding: 6px 12px;
    font-size: 13px; font-weight: 600; color: #e1e4e8;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    border-right: 2px solid #30363d;
    display: flex; align-items: center;
}}
.tg-label-header {{
    background: #16181d; z-index: 13;
    font-size: 12px; color: #8b949e;
    justify-content: center;
    border-bottom: 2px solid #30363d;
}}
.tg-month-cell {{
    flex: 0 0 auto;
    padding: 5px 0; text-align: center;
    font-size: 12px; font-weight: 700; color: #c9d1d9;
    border-right: 1px solid #21262d;
    white-space: nowrap;
    text-shadow: 0 1px 2px rgba(0,0,0,0.5);
}}
.tg-day-cell {{
    flex: 0 0 32px;
    padding: 2px 0; text-align: center;
    font-size: 10px; font-weight: 500; color: #8b949e;
    border-right: 1px solid #21262d;
    background: #16181d; line-height: 20px;
    transition: background 0.15s;
}}
.tg-day-cell.tg-today-col {{
    background: rgba(248,81,73,0.12);
    color: #f85149; font-weight: 800;
    border-left: 1px solid rgba(248,81,73,0.3);
    border-right: 1px solid rgba(248,81,73,0.3);
    box-shadow: inset 0 0 8px rgba(248,81,73,0.08);
}}
.tg-day-cell.tg-sunday {{ color: #484f5a; border-right-color: #1c2128; }}
.tg-day-cell.tg-saturday {{ color: #3a4a6a; }}
.tg-today-line {{
    position: absolute; top: 0; bottom: 0;
    width: 3px; background: #f85149;
    z-index: 20; pointer-events: none;
    box-shadow: 0 0 10px rgba(248,81,73,0.5);
}}
.tg-today-line::before {{
    content: '▼';
    position: absolute; top: -2px; left: -5px;
    font-size: 10px; color: #f85149; line-height: 1;
}}
.tg-today-label {{
    position: absolute; top: -16px; left: -14px;
    font-size: 10px; color: #f85149; font-weight: 800;
    white-space: nowrap;
    background: #0f1117; padding: 1px 4px; border-radius: 3px;
    border: 1px solid rgba(248,81,73,0.3);
}}
.tg-task-row {{
    display: flex; flex-wrap: nowrap;
    border-bottom: 1px solid #202433;
    cursor: pointer;
}}
.tg-task-row .tg-label-cell {{
    background: #0f1117;
    font-size: 12px; font-weight: 400; color: #c9d1d9;
    overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}}
.tg-bar-area {{
    position: relative;
    min-height: 32px;
}}
.tg-bar {{
    position: absolute; top: 4px; height: 24px;
    border-radius: 4px; padding: 0 8px;
    font-size: 10px; line-height: 24px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    font-weight: 600; cursor: pointer;
    transition: filter 0.15s, transform 0.1s;
    color: #fff; text-shadow: 0 1px 2px rgba(0,0,0,0.4);
}}
.tg-bar-normal {{ background: #1f6feb; }}
.tg-bar-done {{ background: #238636; opacity: 0.7; }}
.tg-bar-delayed {{ background: #da3633; }}
.tg-bar-today-due {{ background: #d2991d; }}
.tg-bar-urgent {{ background: #f0883e; }}
.tg-empty {{
    padding: 40px; text-align: center;
    color: #484f5a; font-size: 14px;
}}
/* ── 뷰 토글 ── */
.view-toggle {{
    display: flex; gap: 4px;
    padding: 0 32px; margin-top: 12px;
}}
.view-toggle-btn {{
    padding: 6px 16px;
    border-radius: 8px 8px 0 0;
    border: 1px solid #2a2d3a; border-bottom: none;
    background: #1c1f2a; color: #8b949e;
    font-size: 12px; font-weight: 600;
    cursor: pointer; transition: all 0.15s;
}}
.view-toggle-btn:hover {{ color: #e1e4e8; background: #1f2937; }}
.view-toggle-btn.active {{
    background: #16181d; color: #58a6ff;
    border-color: #2a2d3a;
}}
/* ── 프로젝트 필터 ── */
.filter-btn.proj {{ border-color: #3fb950; color: #3fb950; }}
.filter-btn.proj:hover {{ border-color: #3fb950; background: rgba(63,185,80,0.1); }}
.filter-btn.proj.active {{ background: #3fb950; color: #000; border-color: #3fb950; }}
.proj-cnt {{ font-size: 9px; opacity: 0.7; }}
/* ── 프로젝트 모달 ── */
.project-modal .modal-body label {{ font-size: 11px; color: #8b949e; display: block; margin-bottom: 4px; }}
.project-modal input, .project-modal textarea, .project-modal select {{
    width: 100%; padding: 8px 12px; margin-bottom: 12px;
    background: #0f1117; border: 1px solid #2a2d3a;
    border-radius: 6px; color: #e1e4e8; font-size: 13px;
}}
.project-modal input:focus, .project-modal textarea:focus, .project-modal select:focus {{
    outline: none; border-color: #58a6ff;
}}
/* 프로젝트 '설명' 입력칸: 기본 높이를 2배로 (내용 있으면 JS 로 자동 확장) */
.project-modal .proj-desc {{ min-height: 140px; resize: vertical; }}
.project-modal .btn-row {{
    display: flex; gap: 8px; margin-top: 12px;
}}
.project-modal .btn-row button {{
    padding: 8px 16px; border-radius: 6px;
    font-size: 13px; font-weight: 600; cursor: pointer;
    border: 1px solid #2a2d3a;
}}
.project-modal .btn-primary {{
    background: #238636; color: #fff; border-color: #238636;
}}
.project-modal .btn-primary:hover {{ background: #2ea043; }}
.project-modal .btn-danger {{
    background: #3a1a1a; color: #f85149; border-color: #f85149;
}}
.project-modal .btn-danger:hover {{ background: #4a1f1f; }}
.completed-projects {{
    margin: 8px 0 16px; border: 1px solid #2a2d3a; border-radius: 8px;
    background: #11141c; padding: 4px 12px;
}}
.completed-projects summary {{
    cursor: pointer; padding: 8px 4px; font-size: 13px; font-weight: 600;
    color: #8b949e; list-style: none; user-select: none;
}}
.completed-projects summary::-webkit-details-marker {{ display: none; }}
.completed-projects summary:hover {{ color: #e1e4e8; }}
.completed-projects .count {{
    background: #2a2d3a; color: #8b949e; border-radius: 10px;
    padding: 1px 8px; font-size: 11px; margin-left: 4px;
}}
.proj-done-list {{ display: flex; flex-wrap: wrap; gap: 8px; padding: 4px 0 10px; }}
/* 완료된 프로젝트 칩 — 프로젝트 리스트 칩과 동일한 라운드/외곽선, 색만 회색(완료/보관) */
.filter-btn.proj-done {{ border-color: #8b949e; color: #8b949e; }}
.filter-btn.proj-done:hover {{ border-color: #8b949e; background: rgba(139,148,158,0.12); }}
/* 드랍된 프로젝트 — 완료된 프로젝트와 동일한 접이식, 드랍존 보라 계열 */
.dropped-projects {{
    margin: 8px 0 16px; border: 1px solid #2a2d3a; border-radius: 8px;
    background: #11141c; padding: 4px 12px;
}}
.dropped-projects summary {{
    cursor: pointer; padding: 8px 4px; font-size: 13px; font-weight: 600;
    color: #8b949e; list-style: none; user-select: none;
}}
.dropped-projects summary::-webkit-details-marker {{ display: none; }}
.dropped-projects summary:hover {{ color: #e1e4e8; }}
.dropped-projects .count {{
    background: #2a2d3a; color: #8b949e; border-radius: 10px;
    padding: 1px 8px; font-size: 11px; margin-left: 4px;
}}
.filter-btn.proj-drop {{ border-color: #8957e5; color: #a371f7; }}
.filter-btn.proj-drop:hover {{ border-color: #a371f7; background: rgba(163,113,247,0.12); }}
/* 장기지연 — 완료된 업무 다음에 오는 접이식 섹션 */
.long-delayed-section {{
    margin: 16px 32px 0; border: 1px solid #5a2a2a; border-radius: 8px;
    background: #17121380;
}}
.long-delayed-section summary {{
    cursor: pointer; padding: 12px 16px; font-size: 15px; font-weight: 700;
    color: #d98b86; list-style: none; user-select: none;
}}
.long-delayed-section summary::-webkit-details-marker {{ display: none; }}
.long-delayed-section summary:hover {{ color: #f85149; }}
.long-delayed-section summary::before {{ content: '▶ '; font-size: 11px; }}
.long-delayed-section[open] summary::before {{ content: '▼ '; }}
.long-delayed-section .count {{
    background: #5a2a2a; color: #f0b0ac; border-radius: 10px;
    padding: 1px 8px; font-size: 11px; margin-left: 4px;
}}
.long-delayed-section .ld-hint {{ font-size: 11px; font-weight: 400; color: #8b949e; margin-left: 8px; }}
.long-delayed-section .board {{ padding: 0 16px 16px; }}
/* 드랍존 — 연기(보류)된 업무, 장기지연 다음에 오는 접이식 섹션 */
.dropzone-section {{
    margin: 16px 32px 0; border: 1px solid #4a3a6a; border-radius: 8px;
    background: #16121f80;
}}
.dropzone-section summary {{
    cursor: pointer; padding: 12px 16px; font-size: 15px; font-weight: 700;
    color: #a371f7; list-style: none; user-select: none;
}}
.dropzone-section summary::-webkit-details-marker {{ display: none; }}
.dropzone-section summary:hover {{ color: #c297ff; }}
.dropzone-section summary::before {{ content: '▶ '; font-size: 11px; }}
.dropzone-section[open] summary::before {{ content: '▼ '; }}
.dropzone-section .count {{
    background: #3a2a5a; color: #c297ff; border-radius: 10px;
    padding: 1px 8px; font-size: 11px; margin-left: 4px;
}}
.dropzone-section .dz-hint {{ font-size: 11px; font-weight: 400; color: #8b949e; margin-left: 8px; }}
.dropzone-section .board {{ padding: 0 16px 16px; }}
.card.dz {{ opacity: .75; }}
.card.dz:hover {{ opacity: 1; }}
.btn-dropzone {{
    padding: 10px 18px; background: #4a3a6a; color: #d7c3ff;
    border: none; border-radius: 8px; font-size: 13px; font-weight: 600; cursor: pointer;
}}
.btn-dropzone:hover {{ background: #5c4880; }}
.btn-dropzone.disabled {{ opacity: .4; cursor: not-allowed; }}
/* 단계 (stage.py) */
.stage-chips {{ display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }}
.stage-chip {{ font-size: 11px; padding: 1px 6px; border-radius: 4px; background: #21262d; color: #8b949e; }}
.stage-chip.late {{ background: #4a1d1d; color: #ff7b72; }}
.stage-chip.long {{ background: #da3633; color: #fff; font-weight: 700; }}
.stage-chip.report {{ background: #3b2e0e; color: #e3b341; }}
.card.cat-hidden {{ display: none !important; }}
.card.is-mine {{ box-shadow: 0 0 0 2px #e3b341; }}
.stat.mine .num {{ color: #e3b341; }}
.col-hint {{ font-size: 11px; color: #6e7681; font-weight: 400; }}
.secondary-note {{ font-size: 12px; color: #6e7681; padding: 0 8px; }}
.stage-actions {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin: 10px 0; }}
.stage-actions:empty {{ display: none; }}
.stage-now {{ font-size: 13px; color: #8b949e; margin-right: 4px; }}
.stage-log {{ flex-basis: 100%; list-style: none; margin: 4px 0 0; padding: 6px 8px; font-size: 12px; color: #8b949e; border-left: 2px solid #30363d; }}
.stage-log li {{ margin: 2px 0; }}
.stage-log b {{ color: #f0883e; font-weight: 600; }}
.stage-log-at {{ font-variant-numeric: tabular-nums; margin-right: 4px; }}
.btn-stage {{ background: #1f6feb; color: #fff; border: 0; border-radius: 6px; padding: 6px 12px; cursor: pointer; font-size: 13px; }}
.btn-stage.report {{ background: #9e6a03; }}
.btn-stage.ok {{ background: #238636; }}
.btn-stage.no {{ background: #da3633; }}
.btn-stage.ghost {{ background: #30363d; }}
.btn-stage:disabled {{ opacity: .4; cursor: not-allowed; }}
.report-ask {{ display: flex; gap: 6px; width: 100%; }}
.report-ask select, .report-ask input {{ background: #0f1117; color: #c9d1d9; border: 1px solid #30363d; border-radius: 6px; padding: 5px 8px; }}
.report-ask input {{ flex: 1; }}
</style>
</head>
<body>
<div class="header">
    <h1>📊 브랜업 대시보드<span id="whoami"></span> <button class="refresh-btn" onclick="forceRefresh()" title="강력 새로고침">🔄</button>{ver_switch_html}</h1>
    <div class="sub">마지막 갱신: {now_str} | 진행 <span id="hdr-active">{total}</span>건 · 완료 <span id="hdr-done">{done_count}</span>건</div>
</div>
<div class="filters">{filter_btns}{weekly_btn_html}<span class="search-box"><input type="text" id="searchInput" class="search-input" placeholder="업무 검색..." onkeydown="if(event.key==='Enter')runSearch()" oninput="if(!this.value)clearSearch()"><button class="search-btn" onclick="runSearch()" title="검색">🔍</button><button class="search-clear" onclick="clearSearch()" title="검색 해제" style="display:none">✕</button></span></div>
<div class="stats" id="statsRow">
    <div class="stat" id="stat-waiting" onclick="filterCategory('waiting')" title="대기 업무만 보기">
        <div class="num">{waiting_count}</div>
        <div class="label">대기</div>
    </div>
    <div class="stat" id="stat-doing" onclick="filterCategory('doing')" title="진행중 업무만 보기">
        <div class="num">{doing_count}</div>
        <div class="label">진행중</div>
    </div>
    <div class="stat warn" id="stat-report" onclick="filterCategory('report')" title="보고/결정 업무만 보기">
        <div class="num">{report_count}</div>
        <div class="label">보고/결정</div>
    </div>
    <div class="stat danger" id="stat-delayed" onclick="filterCategory('delayed')" title="마감이 지난 업무만 보기 (단계 무관)">
        <div class="num">{delayed_count}</div>
        <div class="label">지연</div>
    </div>
    <div class="stat done" id="stat-done" onclick="filterCategory('done')" title="완료된 업무만 보기">
        <div class="num">{done_count}</div>
        <div class="label">완료</div>
    </div>
    <div class="stat danger" id="stat-longdelayed" onclick="filterCategory('long_delayed')" title="장기지연 업무만 보기">
        <div class="num">{long_delayed_count}</div>
        <div class="label">장기지연</div>
    </div>
    <div class="stat drop" id="stat-dropzone" onclick="filterCategory('dropzone')" title="드랍존(연기) 업무만 보기">
        <div class="num">{dropzone_count}</div>
        <div class="label">드랍존</div>
    </div>
    <div class="stat mine" id="stat-mine" onclick="filterCategory('mine')" title="내가 승인·반려할 보고/결정" style="display:none">
        <div class="num">0</div>
        <div class="label">내가 처리할 결정</div>
    </div>
    <button class="cat-clear-btn" id="catClearBtn" onclick="filterCategory(null)" style="display:none">✕ 전체 보기</button>
</div>
<div class="view-toggle">
    <button class="view-toggle-btn active" id="btnKanban" onclick="switchToView('kanban')">📋 칸반</button>
    <button class="view-toggle-btn" id="btnGantt" onclick="switchToView('gantt')">📊 업무 간트</button>
</div>
<div id="kanbanView">
{gantt_html}
<div class="filters" id="projFilters">{proj_filter_html}</div>
{completed_projects_html}
{dropped_projects_html}
<div class="board stage-board">
{col_html}
</div>
{completed_html}
{long_delayed_html}
{dropzone_html}
</div><!-- #kanbanView -->
{task_gantt_html}

<!-- ── 모달 ── -->
<div class="modal-overlay" id="modalOverlay" onclick="closeModal(event)"></div>
<div class="toast" id="toast"></div>

<!-- ── 에이전트 보드 ── -->
<button class="create-fab" id="createFab" onclick="toggleCreateMenu()" title="새로 만들기">＋</button>
<div class="create-menu" id="createMenu">
    <button onclick="openCreateModal();toggleCreateMenu()">📋 새 업무</button>
    <button onclick="openProjectModal();toggleCreateMenu()">📊 새 프로젝트</button>
</div>
{agent_fab_html}
<div class="agent-panel" id="agentPanel">
    <div class="agent-messages" id="agentMessages">
        <div class="agent-msg bot">🤖 무엇을 도와드릴까요?
<span style="color:#8b949e;font-size:11px">업무 등록 · 조회 · 완료 · 삭제</span></div>
    </div>
    <div class="agent-chips" id="agentChips">
        <span class="agent-chip" onclick="sendAgent('전체 업무')">📋 전체 업무</span>
        <span class="agent-chip" onclick="quickRegister()">➕ 등록</span>
        <span class="agent-chip" onclick="sendAgent('5번 완료')" style="display:none" id="chipComplete">✅ 완료예시</span>
    </div>
    <div class="agent-input-area">
        <input type="text" class="agent-input" id="agentInput"
               placeholder="예: 업무지시 제목:리서치 담당:전경표 마감:2026-06-15"
               onkeydown="if(event.key==='Enter')sendAgent()">
        <button class="agent-send" onclick="sendAgent()">전송</button>
    </div>
</div>

<div class="footer">브랜업 대시보드 · {now_str} · 10분 자동갱신</div>
<script>
// ── 로그인·권한 (2026-12-17, 포털 docs/접근권한_설계.md) ──
// 모든 요청은 서버가 대문 쿠키로 확인한다. 401(로그인 안 됨·만료)이면 대문
// 로그인으로 보내고 돌아올 자리를 next 로 넘긴다. 403 이면 서버가 말한 까닭을
// 보인다 — 본문은 clone() 으로 읽어 원래 처리기도 그대로 받는다.
// 다른 스크립트보다 먼저 둔다: 처음 부르는 fetch 부터 걸려야 한다.
(function() {{
    var origFetch = window.fetch.bind(window);
    var leaving = false;
    window.fetch = function(input, init) {{
        return origFetch(input, init).then(function(r) {{
            if (r.status === 401 && !leaving) {{
                leaving = true;
                location.href = '/branup/portal/login?next=' + encodeURIComponent(location.pathname + location.search);
            }} else if (r.status === 403) {{
                r.clone().json()
                    .then(function(b) {{ alert((b && b.error) || '권한이 없습니다'); }})
                    .catch(function() {{ alert('권한이 없습니다'); }});
            }}
            return r;
        }});
    }};
}})();

var TASKS_DATA = {tasks_json};
var PROJECTS_DATA = {projects_json};
var SERIES_DATA = {series_json};
var RECUR_WINDOW = {WINDOW};
var API_BASE = '{API_BASE}';
// ⚠️ 굽기 때 `BRANUP_API_BASE` 가 비어 있으면 여기서 **직접 찾아낸다.**
//
// 전에는 `window.location.origin + '/api'` 로 되돌아갔다. 이 화면은 뿌리가
// 아니라 `/branup/branup-watcher/` 아래에 얹혀 있어서, 그 값은 늘 **한 칸
// 위의 없는 주소**(`toffer.co.kr/api`)를 가리켰다. 페이지는 멀쩡히 뜨고
// API 만 전부 404 가 나므로, 화면이 깨진 게 아니라 **아무것도 저장되지 않는**
// 모양이 된다 — 굽기를 `update.ps1` 밖에서 한 번만 돌려도 이렇게 된다.
//
// 이 페이지가 놓인 폴더가 곧 API 가 붙는 자리다. 거기서 센다.
var API = API_BASE || ((window.location.protocol === 'file:' || window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost') ? 'http://127.0.0.1:{API_PORT}/api' : (window.location.origin + window.location.pathname.replace(/\\/[^\\/]*$/, '') + '/api'));
var currentTaskId = null;
var isStaticHost = false;
var currentProjectId = null;
var modalMode = 'edit';  // 'edit' or 'create'

// 페이지 로드 시 API 연결 확인 → 연결 안 되면 Mac Mini API로 폴백
(function() {{
    function tryAPI(url, callback) {{
        fetch(url + '/agent', {{ method: 'OPTIONS' }})
            .then(function(r) {{
                if (r.status === 204) callback(url);
                else throw new Error('no api');
            }})
            .catch(function() {{ callback(null); }});
    }}

    tryAPI(API, function(ok) {{
        if (ok) return;  // 기본 API 정상
        // 폴백: 같은 호스트의 8800 포트
        var fallback = window.location.protocol + '//' + window.location.hostname + ':8800/api';
        tryAPI(fallback, function(ok2) {{
            if (ok2) {{
                API = ok2;
                return;
            }}
            // 최종 폴백: Mac Mini
            tryAPI('http://192.168.45.98:{API_PORT}/api', function(ok3) {{
                if (ok3) {{
                    API = ok3;
                    return;
                }}
                // 모두 안 되면 비활성화
                isStaticHost = true;
                document.querySelectorAll('.btn-save, .btn-complete, .btn-delete, .btn-uncomplete, .btn-dropzone').forEach(function(btn) {{
                    btn.classList.add('disabled');
                }});
            }});
        }});
    }});
}})();

function forceRefresh() {{
    // 현재 필터 상태 저장
    var activeBtn = document.querySelector('.filter-btn.active');
    if (activeBtn) {{
        sessionStorage.setItem('branup_filter', activeBtn.textContent.trim());
    }}
    // API 서버가 같은 호스트의 다른 포트거나 로컬이면 API 서버의 대시보드로 리디렉션
    if (API.indexOf(':{API_PORT}') !== -1) {{
        window.location.href = API.replace('/api', '/index.html');
        return;
    }}
    var url = new URL(window.location.href);
    url.searchParams.set('_', Date.now());
    window.location.href = url.toString();
}}

// ── 검색 ── (현재 필터 위에서 카드 텍스트 일치 여부로 .search-hidden 토글)
function runSearch() {{
    var inp = document.getElementById('searchInput');
    var q = ((inp && inp.value) || '').trim().toLowerCase();
    var clearBtn = document.querySelector('.search-clear');
    if (!q) {{ clearSearch(); return; }}
    // 작업(저장/완료/삭제) 후 새로고침해도 검색이 유지되도록 검색어 보존
    sessionStorage.setItem('branup_search', (inp.value || '').trim());
    var matched = 0;
    document.querySelectorAll('.card').forEach(function(card) {{
        if (card.textContent.toLowerCase().indexOf(q) !== -1) {{
            card.classList.remove('search-hidden');
            matched++;
        }} else {{
            card.classList.add('search-hidden');
        }}
    }});
    if (clearBtn) clearBtn.style.display = '';
    updateCounts();
    // 검색 결과가 접혀 있는 장기지연·드랍존 섹션에 있으면 자동으로 펼쳐준다
    document.querySelectorAll('.long-delayed-section, .dropzone-section').forEach(function(sec) {{
        if (!sec.open && sec.querySelectorAll('.card:not(.hidden):not(.search-hidden)').length > 0) {{
            sec.open = true;
            sec.setAttribute('data-auto-open', '1');
        }}
    }});
    if (matched === 0) showToast('검색 결과가 없습니다: ' + q, true);
}}

function clearSearch() {{
    var inp = document.getElementById('searchInput');
    if (inp) inp.value = '';
    sessionStorage.removeItem('branup_search');
    document.querySelectorAll('.card.search-hidden').forEach(function(card) {{
        card.classList.remove('search-hidden');
    }});
    // 검색 때문에 자동으로 펼쳤던 섹션은 다시 접는다 (카테고리 필터로 편 것은 유지)
    document.querySelectorAll('[data-auto-open]').forEach(function(sec) {{
        sec.removeAttribute('data-auto-open');
        var key = (sec.id === 'dropzoneSection') ? 'dropzone' : 'long_delayed';
        if (currentCategory !== key) sec.open = false;
    }});
    var clearBtn = document.querySelector('.search-clear');
    if (clearBtn) clearBtn.style.display = 'none';
    updateCounts();
}}

function countVisible(col) {{
    return col.querySelectorAll('.card:not(.hidden):not(.search-hidden):not(.cat-hidden)').length;
}}

// 완료 업무 총계 (현재 직원/프로젝트/검색 필터 반영, TASKS_DATA 기준)
// 완료 카드는 주/월 보드에 중복 렌더링되고 4개월 초과분은 아예 안 그려지므로
// DOM 이 아니라 전체 데이터에서 세어야 총 완료 수(필터 반영)가 정확하다.
function countCompleted() {{
    var proj = currentProjectId || null;
    var f = sessionStorage.getItem('branup_filter');
    var q = (sessionStorage.getItem('branup_search') || '').trim().toLowerCase();
    var n = 0;
    for (var tid in TASKS_DATA) {{
        var t = TASKS_DATA[tid];
        if (!t || t.status !== '완료') continue;
        if (proj) {{
            if (t.project_id !== proj) continue;
        }} else if (f && f !== 'ALL') {{
            if (f === '긴급') {{
                if ((t.priority || '') !== '긴급') continue;
            }} else {{
                var parts = (t.assignee || '').split(/,\\s*/);
                if (parts.indexOf(f) === -1 && parts.indexOf('모두') === -1) continue;
            }}
        }}
        if (q) {{
            var hay = ((t.title||'') + ' ' + (t.summary||'') + ' ' + (t.feedback||'') + ' ' + (t.assignee||'') + ' ' + (t.display_num||'')).toLowerCase();
            if (hay.indexOf(q) === -1) continue;
        }}
        n++;
    }}
    return n;
}}

function updateCounts() {{
    // 칸반 컬럼 key → 상단 통계 카드 id
    var statMap = {{
        'waiting': 'stat-waiting',
        'doing': 'stat-doing',
        'report': 'stat-report',
        'long_delayed': 'stat-longdelayed',
        'dropzone': 'stat-dropzone'
    }};
    // 접이식 섹션 summary 배지
    var summaryMap = {{ 'long_delayed': 'ld-count', 'dropzone': 'dz-count' }};

    document.querySelectorAll('.column[data-col]').forEach(function(col) {{
        var key = col.getAttribute('data-col');
        var cnt = countVisible(col);
        var badge = col.querySelector('.count');
        if (badge) badge.textContent = cnt;

        if (statMap[key]) {{
            var el = document.getElementById(statMap[key]);
            if (el) el.querySelector('.num').textContent = cnt;
        }}
        if (summaryMap[key]) {{
            var sm = document.getElementById(summaryMap[key]);
            if (sm) sm.textContent = cnt;
        }}
    }});

    // 진행중 합계: 완료(.done)·드랍존(.dz) 카드는 제외
    var activeTotal = document.querySelectorAll('.card:not(.done):not(.dz):not(.hidden):not(.search-hidden)').length;
    var doneTotal = countCompleted();

    var elDone = document.getElementById('stat-done');
    if (elDone) elDone.querySelector('.num').textContent = doneTotal;

    var hdrActive = document.getElementById('hdr-active');
    if (hdrActive) hdrActive.textContent = activeTotal;
    var hdrDone = document.getElementById('hdr-done');
    if (hdrDone) hdrDone.textContent = doneTotal;

    // 지연: 칸이 아니라 카드 표시다(단계 무관, 장기지연 섹션 포함). 드랍존은 뺀다.
    var elLate = document.getElementById('stat-delayed');
    if (elLate) elLate.querySelector('.num').textContent =
        document.querySelectorAll('.card.is-delayed:not(.dz):not(.hidden):not(.search-hidden)').length;
    markMine();
}}

// ── 내가 처리할 결정 ──
// 대상 이름은 업무 앱 이름이다. 이 서버의 /api/me 가 대문 짝 표로 알려 준다(askWhoami).
// 짝이 없으면 포털 이름으로 — 서버의 승인 검사(stage_flow.may_decide)와 같은 규칙.
var MY_WATCHER = null;

// 직원 필터에 이 카드를 보일까 — 담당자(공동·「모두」 포함) **또는** 보고/결정 대상.
// 담당자가 아니어도 대상자 필터에 보여야 대상자가 승인·반려할 수 있다.
// data-report-to 는 보고/결정 단계일 때만 붙으므로, 대상자가 완료·진행중으로
// 넘기면 표시가 빠지고 대상자 필터에서도 사라진다.
function cardMatchesPerson(card, name) {{
    var a = (card.getAttribute('data-assignee') || '').split(/,\\s*/);
    if (a.indexOf(name) !== -1 || a.indexOf('모두') !== -1) return true;
    return card.getAttribute('data-report-to') === name;
}}

function markMine() {{
    var n = 0;
    document.querySelectorAll('.card[data-report-to]').forEach(function(c) {{
        var mine = !!MY_WATCHER && c.getAttribute('data-report-to') === MY_WATCHER;
        c.classList.toggle('is-mine', mine);
        if (mine && !c.classList.contains('hidden') && !c.classList.contains('search-hidden')) n++;
    }});
    var el = document.getElementById('stat-mine');
    if (el) {{
        el.querySelector('.num').textContent = n;
        el.style.display = (MY_WATCHER && document.querySelector('.card.is-mine')) ? '' : 'none';
    }}
}}

// ── 카테고리 필터: 통계 카드 클릭 → 해당 항목 리스트만 표시 ──
// 직원/프로젝트 필터(.hidden)·검색(.search-hidden)과 독립적으로 동작하며,
// 카드가 아니라 "컬럼/섹션" 단위로 표시를 껐다 켠다 (통계 숫자는 그대로 유지).
var COLUMN_CATS = ['waiting', 'doing', 'report'];
// 칸이 아니라 카드에 붙은 표시로 거르는 것 — 보드는 그대로 두고 카드만 감춘다.
var CARD_CATS = {{ 'delayed': 'is-delayed', 'mine': 'is-mine' }};
var currentCategory = null;

function filterCategory(cat) {{
    // 같은 항목을 다시 클릭하면 해제 (직원 필터는 그대로 유지)
    if (cat && cat === currentCategory) cat = null;
    currentCategory = cat;

    if (cat) sessionStorage.setItem('branup_category', cat);
    else sessionStorage.removeItem('branup_category');

    // 통계 카드 활성 표시
    document.querySelectorAll('.stat').forEach(function(s) {{ s.classList.remove('cat-active'); }});
    var statIds = {{
        'waiting': 'stat-waiting', 'doing': 'stat-doing', 'report': 'stat-report',
        'delayed': 'stat-delayed', 'mine': 'stat-mine',
        'done': 'stat-done', 'long_delayed': 'stat-longdelayed', 'dropzone': 'stat-dropzone'
    }};
    if (cat && statIds[cat]) {{
        var st = document.getElementById(statIds[cat]);
        if (st) st.classList.add('cat-active');
    }}
    var clearBtn = document.getElementById('catClearBtn');
    if (clearBtn) clearBtn.style.display = cat ? '' : 'none';

    // 칸반 보드: 해당 컬럼만 남기고 숨김. 컬럼형 카테고리가 아니면 보드 전체를 숨김
    var mainBoard = document.querySelector('#kanbanView > .board');
    var isColumnCat = cat && COLUMN_CATS.indexOf(cat) !== -1;
    var cardCls = cat ? CARD_CATS[cat] : null;
    if (mainBoard) {{
        mainBoard.style.display = (!cat || isColumnCat || cardCls) ? '' : 'none';
        mainBoard.querySelectorAll('.column[data-col]').forEach(function(col) {{
            var key = col.getAttribute('data-col');
            var show = !cat || key === cat || (cardCls && key !== 'done7');
            col.style.display = show ? '' : 'none';
        }});
    }}
    document.querySelectorAll('.card').forEach(function(c) {{
        c.classList.toggle('cat-hidden', !!cardCls && !c.classList.contains(cardCls));
    }});

    // 완료된 업무 / 장기지연 / 드랍존 섹션
    var sections = [
        ['done', document.getElementById('completedSection')],
        ['long_delayed', document.getElementById('longDelayedSection')],
        ['dropzone', document.getElementById('dropzoneSection')]
    ];
    sections.forEach(function(pair) {{
        var key = pair[0], el = pair[1];
        if (!el) return;
        // 지연은 장기지연 섹션에도 있다 — 같이 보인다
        var show = !cat || key === cat || (cat === 'delayed' && key === 'long_delayed');
        el.style.display = show ? '' : 'none';
        // 선택된 접이식 섹션은 자동으로 펼친다
        if (el.tagName === 'DETAILS') el.open = (cat === key) || (cat === 'delayed' && key === 'long_delayed');
    }});

    updateCounts();
}}

function filterAssignee(name) {{
    // 직원 필터 선택 시 프로젝트 필터는 전체로 전환
    if (currentProjectId) {{
        filterByProject(null);
    }}

    sessionStorage.setItem('branup_filter', name);
    document.querySelectorAll('.filter-btn').forEach(function(btn) {{
        btn.classList.remove('active');
    }});
    event.target.classList.add('active');

    // ── 주간리포트 버튼 표시/숨김 ──
    var weeklyBtn = document.getElementById('weeklyReportBtn');
    if (weeklyBtn) {{
        if (name === '긴급') {{
            weeklyBtn.classList.remove('active');
        }} else {{
            weeklyBtn.classList.add('active');
            // 선택된 직원 이름 저장 (ALL이면 'All')
            weeklyBtn.setAttribute('data-assignee', name === 'ALL' ? 'All' : name);
        }}
    }}

    document.querySelectorAll('.card').forEach(function(card) {{
        if (name === 'ALL') {{
            card.classList.remove('hidden');
        }} else if (name === '긴급') {{
            var p = card.getAttribute('data-priority');
            if (p === '긴급') {{
                card.classList.remove('hidden');
            }} else {{
                card.classList.add('hidden');
            }}
        }} else {{
            card.classList.toggle('hidden', !cardMatchesPerson(card, name));
        }}
    }});

    updateCounts();
}}

function filterByProject(projectId) {{
    currentProjectId = projectId;
    // 프로젝트 선택 상태 저장 (업무 추가 후 페이지 새로고침 시 복원)
    if (projectId) {{
        sessionStorage.setItem('branup_project', projectId);
    }} else {{
        sessionStorage.removeItem('branup_project');
    }}

    // 프로젝트 필터 버튼 active 토글
    document.querySelectorAll('.filter-btn.proj').forEach(function(btn) {{
        btn.classList.remove('active');
    }});
    if (projectId) {{
        var btns = document.querySelectorAll('.filter-btn.proj');
        for (var i = 0; i < btns.length; i++) {{
            if (btns[i].getAttribute('onclick').indexOf("'" + projectId + "'") !== -1) {{
                btns[i].classList.add('active');
                break;
            }}
        }}
    }} else {{
        var first = document.querySelector('.filter-btn.proj');
        if (first) first.classList.add('active');
    }}

    // 프로젝트 전체일 때만 assignee 필터 적용
    var assigneeFilter = null;
    if (!projectId) {{
        var activeAssigneeBtn = document.querySelector('.filter-btn:not(.proj):not(.urgent).active');
        if (activeAssigneeBtn) assigneeFilter = activeAssigneeBtn.textContent.trim();
    }}

    // 카드 필터링
    document.querySelectorAll('.card').forEach(function(card) {{
        var show = true;
        if (projectId) {{
            var tid = card.getAttribute('data-task-id');
            var task = TASKS_DATA[tid];
            if (!task || task.project_id !== projectId) show = false;
        }}
        if (show && assigneeFilter && assigneeFilter !== 'ALL') {{
            if (!cardMatchesPerson(card, assigneeFilter)) show = false;
        }}
        if (show) {{
            card.classList.remove('hidden');
        }} else {{
            card.classList.add('hidden');
        }}
    }});

    updateCounts();
}}

// ── 누가 보고 있나 — 이 서버의 /api/me (2026-12-17) ──
//
// 서버가 대문 쿠키로 이미 확인한 사람을 돌려준다 — 대문에 따로 묻지 않는다.
// {{uid, name, role, admin, watcher_name}}. watcher_name 은 대문의 짝 표가 주는
// 이 앱의 담당자 이름이다.
//
// ⚠️ **업무를 바꾼 사람도, 고칠 수 있는지도 서버가 정한다.** 화면은 이름을
// 실어 보내지 않는다 — 2026-11-12 에 완료처리 버튼이 이름을 빠뜨려 본인에게
// 알림이 갔다. ME 는 단추를 보일지 정하는 데만 쓴다. 막는 것은 서버(403)다.
var ROSTER_NAMES = {roster_json};
var ME = null;

function showWhoami(name) {{
    var el = document.getElementById('whoami');
    if (el) el.textContent = ' - ' + name;
    document.title = '브랜업 대시보드 - ' + name;
}}

function askWhoami() {{
    fetch(API + '/me', {{ credentials: 'same-origin' }})
        .then(function(r) {{ return r.ok ? r.json() : null; }})
        .then(function(me) {{
            if (!me || !me.name) return;
            ME = me;
            showWhoami(me.name);
            MY_WATCHER = me.watcher_name || me.name;
            markMine();
            // 짝이 없으면 아무 업무도 내 것이 아니다(보기만). 숨기지 말고 말해 준다.
            if (!me.admin && (!me.watcher_name || ROSTER_NAMES.indexOf(me.watcher_name) === -1)) {{
                var h1 = document.getElementById('whoami');
                if (h1) {{
                    h1.textContent = ' - ' + me.name + ' ⚠️';
                    h1.title = '업무대시보드 담당자 이름과 짝지어지지 않아 보기만 됩니다 — '
                        + '관리자에게 짝짓기를 요청하세요';
                }}
            }}
        }})
        .catch(function() {{ /* 못 읽었다. 제목에 이름이 안 뜰 뿐이다 */ }});
}}

// 현지 날짜를 `YYYY-MM-DD` 로.
//
// ⚠️ **`toISOString()` 을 쓰면 안 된다.** 그것은 UTC 로 바꾼 뒤 자르므로,
// 한국(UTC+9)에서는 **오전 9시 전에 어제 날짜가 나온다.** 아침에 업무를
// 등록하면 마감일이 어제로 들어가 곧바로 지연으로 뜨고, "미래 회차" 판정은
// 하루가 밀려 **오늘 마감인 회차까지 삭제 대상에 들어간다.**
function localDate(d) {{
    var p = function(n) {{ return (n < 10 ? '0' : '') + n; }};
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}}

function showToast(msg, isError) {{
    var t = document.getElementById('toast');
    t.textContent = msg;
    t.className = 'toast ' + (isError ? 'error' : '');
    setTimeout(function() {{ t.classList.add('show'); }}, 10);
    setTimeout(function() {{ t.classList.remove('show'); }}, 2500);
}}

// ── 주간리포트 요청 (주 선택 모달) ──
function requestWeeklyReport() {{
    var btn = document.getElementById('weeklyReportBtn');
    var assignee = btn.getAttribute('data-assignee');
    if (!assignee) {{
        showToast('직원을 먼저 선택하세요', true);
        return;
    }}

    // ── 최근 6주 목록 생성 ──
    var today = new Date();
    var dayOfWeek = today.getDay();          // 0=일,1=월,...,6=토
    var daysFromMonday = dayOfWeek === 0 ? 6 : dayOfWeek - 1;
    var thisMonday = new Date(today);
    thisMonday.setDate(today.getDate() - daysFromMonday);
    thisMonday.setHours(0,0,0,0);

    function fmtDate(d) {{
        return (d.getMonth()+1) + '/' + d.getDate();
    }}
    function isoDate(d) {{
        var y = d.getFullYear();
        var m = String(d.getMonth()+1).padStart(2,'0');
        var day = String(d.getDate()).padStart(2,'0');
        return y + '-' + m + '-' + day;
    }}
    function getDayLabel(d) {{
        var days = ['일','월','화','수','목','금','토'];
        return days[d.getDay()];
    }}

    var weeks = [];
    for (var i = -2; i <= 3; i++) {{
        var mon = new Date(thisMonday);
        mon.setDate(thisMonday.getDate() + i * 7);
        var sun = new Date(mon);
        sun.setDate(mon.getDate() + 6);
        var ws = isoDate(mon);
        var we = isoDate(sun);
        var label = fmtDate(mon) + '(' + getDayLabel(mon) + ') ~ ' + fmtDate(sun) + '(' + getDayLabel(sun) + ')';
        var tag = '';
        if (i === 0) tag = ' [이번주]';
        else if (i === -1) tag = ' [지난주]';
        else if (i === 1) tag = ' [다음주]';
        weeks.push({{week_start: ws, week_end: we, label: label, tag: tag, isCurrent: (i===0)}});
    }}

    // ── 모달 생성 ──
    var modal = createModalEl();
    modal.querySelector('.modal-title').textContent = '📊 주간리포트 기준 주 선택';
    modal.querySelector('.modal-status').textContent = assignee === 'All' ? '📊 브랜업 전체 주간리포트' : assignee + '님 리포트';

    var body = modal.querySelector('.modal-body');
    // 업무 칸은 **전부** 숨긴다. 하나씩 골라 숨기면 업무 창에 칸이 늘 때마다
    // 여기 새어 나온다 — 반복·연관업무 칸이 그렇게 주 선택 창에 떴다 (2026-12-10).
    Array.from(body.children).forEach(function(c) {{ c.style.display = 'none'; }});
    // 누구의 리포트인지는 남긴다 (위의 `.modal-status` 가 본문 안이라 같이 숨었다).
    var who = document.createElement('div');
    who.textContent = assignee === 'All' ? '📊 브랜업 전체 주간리포트' : assignee + '님 리포트';
    who.style.cssText = 'font-size:13px;color:#8b949e;padding:2px 0 4px';
    body.appendChild(who);

    // 주 버튼 컨테이너
    var container = document.createElement('div');
    container.style.cssText = 'display:flex;flex-direction:column;gap:8px;padding:8px 0;';

    weeks.forEach(function(w) {{
        (function(wk) {{
        var row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;gap:10px;padding:10px 14px;background:#161b22;border:1px solid #2a2d3a;border-radius:8px;cursor:pointer;transition:background .15s,border-color .15s';
        if (wk.isCurrent) row.style.borderColor = '#58a6ff';
        row.onmouseenter = function() {{ this.style.background = '#1c2129'; }};
        row.onmouseleave = function() {{
            this.style.background = '#161b22';
            if (wk.isCurrent) this.style.borderColor = '#58a6ff';
        }};

        var radio = document.createElement('div');
        radio.style.cssText = 'width:18px;height:18px;border-radius:50%;border:2px solid ' + (wk.isCurrent ? '#58a6ff' : '#484f5e') + ';display:flex;align-items:center;justify-content:center;flex-shrink:0';
        if (wk.isCurrent) {{
            radio.innerHTML = '<div style="width:9px;height:9px;border-radius:50%;background:#58a6ff"></div>';
        }}

        var textDiv = document.createElement('div');
        textDiv.style.flex = '1';
        textDiv.innerHTML = '<span style="font-size:14px;color:#e1e4e8;font-weight:600">' + wk.label + '</span>' +
                           (wk.tag ? '<span style="font-size:11px;color:#8b949e;margin-left:6px">' + wk.tag + '</span>' : '');

        row.appendChild(radio);
        row.appendChild(textDiv);

        row.onclick = function() {{
            closeModal(modal);
            doRequestWeeklyReport(assignee, wk.week_start, wk.week_end, wk.label);
        }};

        container.appendChild(row);
        }})(w);
    }});

    body.appendChild(container);

    // 저장/완료/삭제 버튼 숨김
    var actions = modal.querySelector('.modal-actions');
    body.appendChild(actions);   // 업무 모달은 버튼이 위에 있다 — 이 창은 목록 아래로
    actions.classList.remove('top');
    actions.style.display = '';
    // 업무 버튼도 전부 숨긴다 — 단계 버튼·업무 창의 취소까지 남아 「취소」 가 둘 떴다.
    Array.from(actions.children).forEach(function(b) {{ b.style.display = 'none'; }});
    // 취소 버튼 추가
    var cancelBtn = document.createElement('button');
    cancelBtn.textContent = '취소';
    cancelBtn.style.cssText = 'padding:8px 20px;background:#2a2d3a;color:#e1e4e8;border:none;border-radius:8px;font-size:13px;cursor:pointer;font-weight:600';
    cancelBtn.onclick = function() {{ closeModal(modal); }};
    actions.appendChild(cancelBtn);

    document.getElementById('modalOverlay').appendChild(modal);
    document.getElementById('modalOverlay').classList.add('active');
    modalStack.push({{ taskId: '__weekly__', el: modal }});
}}

function doRequestWeeklyReport(assignee, week_start, week_end, label) {{
    var btn = document.getElementById('weeklyReportBtn');
    btn.textContent = '⏳ 생성 중...';
    btn.disabled = true;

    fetch(API + '/weekly-report?assignee=' + encodeURIComponent(assignee) +
          '&week_start=' + encodeURIComponent(week_start) +
          '&week_end=' + encodeURIComponent(week_end))
        .then(function(r) {{ return r.json(); }})
        .then(function(data) {{
            if (!data.ok) {{
                showToast(data.error || '요청 실패', true);
                return;
            }}
            if (!data.filename) {{
                showToast('리포트는 생성됐지만 파일명을 받지 못했습니다', true);
                return;
            }}
            showToast('📊 ' + label + ' 리포트 생성 완료!');

            // 자동 다운로드 (fetch + Blob 방식으로 HTTP 경고 우회)
            var url = API + '/reports/' + encodeURIComponent(data.filename);
            fetch(url)
                .then(function(r) {{
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    return r.blob();
                }})
                .then(function(blob) {{
                    var objUrl = URL.createObjectURL(blob);
                    var a = document.createElement('a');
                    a.href = objUrl;
                    a.download = data.filename;
                    a.rel = 'noopener';
                    document.body.appendChild(a);
                    a.click();
                    document.body.removeChild(a);
                    // 클릭 직후 revoke 하면 브라우저가 저장을 시작하기 전에 blob 이
                    // 사라져 다운로드가 조용히 취소되는 경우가 있다. 넉넉히 미룬다.
                    setTimeout(function() {{ URL.revokeObjectURL(objUrl); }}, 60000);
                }})
                .catch(function(err) {{
                    // 자동 다운로드가 막히거나 실패해도 수동으로 받을 길은 남긴다
                    showToast('다운로드 실패(' + err.message + '). 새 탭으로 엽니다', true);
                    window.open(url, '_blank');
                }});
        }})
        .catch(function(err) {{
            showToast('API 연결 실패: ' + err.message, true);
        }})
        .finally(function() {{
            btn.textContent = '📊 주간리포트';
            btn.disabled = false;
        }});
}}

// ── 모달 ──
var modalStack = [];
var MODAL_Z_BASE = 1000;

function createModalEl() {{
    var div = document.createElement('div');
    div.className = 'modal';
    div.style.zIndex = MODAL_Z_BASE + modalStack.length * 10;
    div.onclick = function(e) {{ e.stopPropagation(); }};
    div.innerHTML =
        '<div class="modal-header">' +
        '<h2 class="modal-title"></h2>' +
        '<button class="modal-share" title="링크 복사" style="display:none" onclick="copyShareLink(this)">🔗</button>' +
        '<button class="modal-close" onclick="closeModal(this.parentElement.parentElement)">&times;</button>' +
        '</div>' +
        '<div class="modal-body">' +
        '<div class="modal-status modal-meta"></div>' +
        // 단계·저장 버튼은 제목 바로 위 — 긴 모달 끝까지 내리지 않고 누른다(2026-12-08).
        '<div class="stage-actions"></div>' +
        '<div class="modal-actions top">' +
        '<button class="btn-save modal-btn-save" onclick="saveTask(this)">💾 저장</button>' +
        '<button class="btn-save modal-btn-create" onclick="createTask()" style="display:none">➕ 추가</button>' +
        '<button class="btn-complete modal-btn-complete" onclick="completeTask(this)">✅ 완료 처리</button>' +
        '<button class="btn-dropzone modal-btn-dropzone" onclick="dropzoneTask(this)">📥 드랍존</button>' +
        '<button class="btn-dropzone modal-btn-undropzone" onclick="undropzoneTask(this)" style="display:none">↩ 드랍존취소</button>' +
        '<button class="btn-delete modal-btn-delete" onclick="deleteTask(this)">🗑 삭제</button>' +
        '<button class="btn-uncomplete modal-btn-uncomplete" onclick="uncompleteTask(this)" style="display:none">↩ 완료취소</button>' +
        '<button class="btn-cancel" onclick="closeModal(this.parentElement.parentElement.parentElement)">취소</button>' +
        '</div>' +
        '<div class="scope-ask" style="display:none"></div>' +
        '<div class="modal-field"><label>제목</label><input type="text" class="edit-title" placeholder="업무 제목" oninput="recurPreviewSoon(this)"></div>' +
        '<div class="modal-field"><label>담당자</label><select class="edit-assignee" multiple size="5">' +
        '{''.join(f'<option value="{a}">{a}</option>' for a in sorted_assignees)}' +
        '</select><div style="font-size:10px;color:#8b949e;margin-top:3px">Ctrl+클릭: 다중 선택 | 선택 없으면 미정</div></div>' +
        '<div class="modal-field"><label>착수일</label><input type="date" class="edit-start">' +
        '<div style="font-size:10px;color:#8b949e;margin-top:3px">손대기 시작할 날. 비워 두면 아무 때나 하는 일입니다</div></div>' +
        '<div class="modal-field"><label>마감일</label><input type="date" class="edit-due" onchange="recurPreviewSoon(this)"></div>' +
        '<div class="modal-field recur-field">' +
        '<label class="recur-check"><input type="checkbox" class="edit-recur" onchange="toggleRecur(this)"> 🔁 반복</label>' +
        '<div class="recur-box hidden">' +
        '<div class="recur-row">' +
        '<select class="edit-recur-freq" onchange="refreshRecurPreview(this)"><option value="주">주마다</option><option value="월">월마다</option><option value="년">년마다</option></select>' +
        '<input type="number" class="edit-recur-count" min="1" max="999" value="12" oninput="recurPreviewSoon(this)"><span style="font-size:12px;color:#8b949e">회</span>' +
        '<label class="recur-check"><input type="checkbox" class="edit-recur-forever" onchange="toggleForever(this)"> 마감없음</label>' +
        '</div>' +
        '<label class="recur-check" style="margin-top:8px"><input type="checkbox" class="edit-recur-rename" onchange="refreshRecurPreview(this)"> 주기마다 이름 자동 변경</label>' +
        '<div class="recur-hint">위 <b>마감일</b>이 1회차입니다. 미래 업무는 <b>최대 ' + RECUR_WINDOW + '개</b>만 미리 만들고, 하나가 끝나거나 날짜가 지나면 하나가 더 생깁니다.</div>' +
        '<div class="recur-preview"></div>' +
        '</div></div>' +
        '<div class="modal-field recur-info-field" style="display:none">' +
        '<div class="recur-info"></div>' +
        '<label class="recur-check" style="margin-top:8px"><input type="checkbox" class="series-rename-toggle" onchange="toggleSeriesRename(this)"> 주기마다 이름 자동 변경</label>' +
        '<button type="button" class="recur-stop-btn" onclick="stopSeries(this)">🔁 반복 중단</button>' +
        '</div>' +
        '<div class="modal-field content-field"><label>📝 내용</label>' +
        '<div class="summary-view" onclick="editSummary(this, event)" title="눌러서 편집"></div>' +
        '<textarea class="edit-summary" placeholder="업무 내용... (이미지·파일을 붙여 넣으면 첨부됩니다)" rows="4" oninput="autoGrowField(this)" onpaste="pasteIntoSummary(event, this)" onblur="viewSummary(this)"></textarea></div>' +
        '<div class="modal-field feedback-field" style="display:none"><label>💬 피드백</label><textarea class="edit-feedback" placeholder="완료 후기, 결과, 특이사항 등..."></textarea></div>' +
        '<div class="modal-field"><label>우선순위</label><select class="edit-priority">' +
        '<option value="긴급">🔴 긴급</option><option value="높음">🟠 높음</option><option value="중간" selected>🟡 중간</option><option value="낮음">🟢 낮음</option>' +
        '</select></div>' +
        '<div class="modal-field"><label>📁 프로젝트</label><select class="edit-project"><option value="">없음</option>{proj_options}</select></div>' +
        '<div class="modal-field"><label>🔗 연관업무</label>' +
        '<div class="related-tasks" style="display:flex;flex-wrap:wrap;gap:6px;min-height:28px;align-items:center"></div>' +
        '<div style="display:flex;gap:6px;margin-top:8px">' +
        '<input type="number" class="related-input" placeholder="업무번호" onkeydown="if(event.key===&quot;Enter&quot;)addRelatedTask(this)" style="width:90px;padding:6px 10px;background:#0f1117;border:1px solid #2a2d3a;border-radius:6px;color:#e1e4e8;font-size:13px">' +
        '<button onclick="addRelatedTask(this)" style="padding:6px 12px;background:#1f6feb;color:#fff;border:none;border-radius:6px;font-size:12px;cursor:pointer;font-weight:600">추가</button>' +
        '</div></div>' +
        '<div class="modal-field file-section">' +
        '<label>📎 첨부파일</label>' +
        '<div class="file-dropzone" onclick="this.querySelector(\\'input\\').click()" ondragover="event.preventDefault();this.classList.add(\\'dragover\\')" ondragleave="this.classList.remove(\\'dragover\\')" ondrop="event.preventDefault();this.classList.remove(\\'dragover\\');var inp=this.querySelector(\\'input\\');inp.files=event.dataTransfer.files;inp.onchange()">' +
        '<span>클릭 또는 드래그로 파일 추가</span>' +
        '<input type="file" class="file-input" multiple onchange="uploadModalFiles(this)" style="display:none">' +
        '</div>' +
        '<div class="file-list"></div>' +
        '<div class="file-limit-info"></div>' +
        '</div>' +
        '</div>';
    return div;
}}

function getModal() {{
    if (modalStack.length === 0) return null;
    return modalStack[modalStack.length - 1];
}}

// 텍스트영역 자동 높이: 내용이 있으면 다 보이게(스크롤 없이) + 편집용 여유 20%.
// 내용이 없으면 CSS 기본 높이(2배)로 되돌린다. 숨겨진 필드는 건너뛴다.
function autoGrowField(ta) {{
    if (!ta || ta.offsetParent === null) return;
    ta.style.height = 'auto';
    ta.style.height = (ta.value.trim() ? Math.ceil(ta.scrollHeight * 1.2) : ta.scrollHeight) + 'px';
}}

function populateModal(modalEl, task) {{
    modalEl.querySelector('.modal-title').textContent = '#' + task.display_num + ' 업무 상세';
    modalEl.querySelector('.edit-title').value = task.title || '';
    modalEl.querySelector('.edit-start').value = task.start_at ? task.start_at.slice(0,10) : '';
    modalEl.querySelector('.edit-due').value = task.due_at ? task.due_at.slice(0,10) : '';
    modalEl.querySelector('.edit-summary').value = task.summary || task.title || '';
    modalEl.querySelector('.edit-feedback').value = task.feedback || '';
    autoGrowField(modalEl.querySelector('.edit-summary'));
    viewSummary(modalEl.querySelector('.edit-summary'));
    modalEl.querySelector('.edit-priority').value = task.priority || '중간';
    modalEl.querySelector('.edit-project').value = task.project_id || '';
    modalEl.querySelector('.modal-meta').innerHTML =
        '<strong>단계:</strong> ' + stageName(task) +
        ' &nbsp;|&nbsp; <strong>생성:</strong> ' + (task.created_at ? task.created_at.slice(0,16).replace('T',' ') : '-') +
        ' &nbsp;|&nbsp; <strong>수정:</strong> ' + (task.updated_at ? task.updated_at.slice(0,16).replace('T',' ') : '-') +
        (task.closed_at ? ' | <strong>완료:</strong> ' + task.closed_at.slice(0,16).replace('T',' ') : '');

    var sel = modalEl.querySelector('.edit-assignee');
    for (var i = 0; i < sel.options.length; i++) {{ sel.options[i].selected = false; }}
    var names = (task.assignee || '').split(',').map(function(s) {{ return s.trim(); }});
    for (var n = 0; n < names.length; n++) {{
        if (!names[n]) continue;
        var found = false;
        for (var i = 0; i < sel.options.length; i++) {{
            if (sel.options[i].value === names[n]) {{ sel.options[i].selected = true; found = true; break; }}
        }}
        if (!found) {{ var opt = document.createElement('option'); opt.value = names[n]; opt.textContent = names[n]; opt.selected = true; sel.appendChild(opt); }}
    }}

    var feedbackField = modalEl.querySelector('.feedback-field');
    feedbackField.style.display = (task.status === '완료') ? '' : 'none';
    var isDone = (task.status === '완료');
    var isDrop = (task.status === '보류');   // 보류 = 드랍존
    var btnComplete = modalEl.querySelector('.modal-btn-complete');
    btnComplete.style.display = isDone ? 'none' : '';
    var btnUncomplete = modalEl.querySelector('.modal-btn-uncomplete');
    btnUncomplete.style.display = isDone ? '' : 'none';
    // 드랍존: 일반 업무면 "드랍존", 드랍존 업무면 "드랍존취소". 완료 업무엔 둘 다 숨김
    var btnDrop = modalEl.querySelector('.modal-btn-dropzone');
    btnDrop.style.display = (!isDone && !isDrop) ? '' : 'none';
    var btnUndrop = modalEl.querySelector('.modal-btn-undropzone');
    btnUndrop.style.display = isDrop ? '' : 'none';

    // ── 반복 ──
    // 저장 범위를 물을 때 '무엇이 바뀌었나' 를 알아야 하므로 원본을 붙여 둔다.
    modalEl._origTask = task;
    modalEl.querySelector('.recur-field').style.display = 'none';
    hideScopeAsk(modalEl);
    renderRecurInfo(modalEl, task);

    // 연관업무 렌더링
    renderRelatedButtonsInModal(modalEl, task.related_tasks || '');

    // 단계 버튼 (시작 · 보고/결정)
    renderStageActions(modalEl, task);

    // 첨부파일 렌더링
    renderFiles(modalEl, task.id);

    if (isStaticHost) {{
        modalEl.querySelectorAll('.btn-save, .btn-complete, .btn-delete, .btn-uncomplete, .btn-dropzone, .recur-stop-btn').forEach(function(btn) {{ btn.classList.add('disabled'); }});
        modalEl.querySelector('.series-rename-toggle').disabled = true;
    }}

    applyTaskPermission(modalEl, task);
}}

// ── 남의 업무는 보기만 (2026-12-17) ──
// 서버가 업무 상세에 붙여 주는 task.can = {{edit, progress, claim}} 을 따른다
// (permit.py 와 같은 규칙 — 「내가 지시한 업무」는 화면이 모르므로 서버가 센다).
// 구운 자료(TASKS_DATA)나 저장 응답에는 can 이 없다 — 그때는 이전 상태를 둔다.
// 숨기는 것은 편의일 뿐이고, 막는 것은 서버(403)다.
function applyTaskPermission(modalEl, task) {{
    var can = task.can;
    if (!can) return;
    var edit = !!can.edit, progress = edit || !!can.progress, claim = !!can.claim;
    modalEl.classList.toggle('ro', !edit);
    modalEl.classList.toggle('noclaim', !claim);
    modalEl.classList.toggle('noprog', !progress);
    modalEl.querySelectorAll('.edit-title, .edit-start, .edit-due, .edit-summary, .edit-feedback, ' +
                             '.edit-priority, .edit-project, .series-rename-toggle')
        .forEach(function(el) {{ el.disabled = !edit; }});
    // 「미정」 업무는 담당자를 나로 바꾸는 것만 된다
    modalEl.querySelector('.edit-assignee').disabled = !(edit || claim);
    var note = modalEl.querySelector('.ro-note');
    if (!edit && !note) {{
        note = document.createElement('div');
        note.className = 'ro-note';
        modalEl.querySelector('.modal-body').insertBefore(note, modalEl.querySelector('.modal-body').firstChild);
    }}
    if (note) {{
        note.style.display = edit ? 'none' : '';
        note.textContent = claim ? '👀 담당자가 정해지지 않은 업무입니다 — 담당자를 나로 바꿔 저장하면 가져옵니다.'
            : progress ? '👀 「모두」 업무입니다 — 진행·완료만 할 수 있습니다.'
            : '👀 다른 사람의 업무라 보기만 됩니다.';
    }}
}}

function openModal(taskId) {{
    // 이미 열려있으면 포커스만
    for (var i = 0; i < modalStack.length; i++) {{
        if (modalStack[i].taskId === taskId) {{
            var existing = modalStack[i].el;
            existing.style.zIndex = MODAL_Z_BASE + modalStack.length * 10;
            return;
        }}
    }}

    var local = TASKS_DATA[taskId];
    var modalEl = createModalEl();
    modalEl.classList.add('wide');
    modalEl.setAttribute('data-task-id', taskId);
    modalEl.querySelector('.modal-share').style.display = '';
    document.getElementById('modalOverlay').appendChild(modalEl);
    document.getElementById('modalOverlay').classList.add('active');
    modalStack.push({{ taskId: taskId, el: modalEl }});

    if (local) populateModal(modalEl, local);

    fetch(API + '/tasks/' + taskId)
        .then(function(r) {{ return r.json(); }})
        .then(function(task) {{
            if (!task.error && modalEl.parentNode) populateModal(modalEl, task);
        }}).catch(function() {{}});
}}

function closeModal(el) {{
    if (el === undefined) {{
        // closeModal() 호출 시 최상단 모달 닫기
        if (modalStack.length === 0) return;
        el = modalStack[modalStack.length - 1].el;
    }}
    if (typeof el === 'object' && el.classList && el.classList.contains('modal')) {{
        // el이 모달 div인 경우
    }} else if (el && el.target === document.getElementById('modalOverlay')) {{
        // overlay 클릭 → 최상단 모달 닫기
        if (modalStack.length === 0) return;
        el = modalStack[modalStack.length - 1].el;
    }} else {{
        return;
    }}

    el.remove();
    modalStack = modalStack.filter(function(m) {{ return m.el !== el; }});
    if (modalStack.length === 0) {{
        document.getElementById('modalOverlay').classList.remove('active');
        currentTaskId = null;
    }} else {{
        currentTaskId = modalStack[modalStack.length - 1].taskId;
    }}
}}

// ── 새 업무 생성 ──
function openCreateModal() {{
    var modalEl = createModalEl();
    modalEl.classList.add('wide');   // 상세와 같은 서식이므로 넓이도 같이 간다
    document.getElementById('modalOverlay').appendChild(modalEl);
    document.getElementById('modalOverlay').classList.add('active');
    modalStack.push({{ taskId: null, el: modalEl }});

    modalEl.querySelector('.modal-title').textContent = '✨ 새 업무';
    modalEl.querySelector('.edit-title').value = '';
    // 착수일·마감일 모두 **오늘**로 채운다.
    //
    // 전에는 착수일을 비워 뒀다 — "오늘로 채우면 등록하는 모든 업무가 오늘
    // 할 일로 올라와 정말 오늘 손대야 하는 일이 묻힌다" 는 이유였다. 실제로
    // 일어난 일은 그 반대였다: **아무도 안 채웠다.** 빈 착수일은 어느 날에도
    // 안 올라오므로, 안 채운 업무는 포털의 하루 계획에서 **영영 안 보인다.**
    // 묻히는 쪽이 안 보이는 쪽보다 낫다 — 묻힌 것은 미루면 되지만 안 보이는
    // 것은 미룰 수조차 없다.
    //
    // ⚠️ 그래서 **착수일을 뒤로 미루는 일이 일상이 된다.** 오늘 못 할 일은
    // 날짜를 옮겨 둬야 목록이 쓸모를 유지한다. `toISOString()` 이 아니라
    // 현지 날짜를 쓴다 — UTC 로 바꾸면 한국에서 오전 9시 전에는 **어제**가
    // 들어간다.
    var todayStr = localDate(new Date());
    modalEl.querySelector('.edit-start').value = todayStr;
    modalEl.querySelector('.edit-due').value = todayStr;
    modalEl.querySelector('.edit-summary').value = '';
    modalEl.querySelector('.edit-feedback').value = '';
    showSummaryEditor(modalEl.querySelector('.edit-summary'), false);
    modalEl.querySelector('.edit-priority').value = '중간';
    modalEl.querySelector('.modal-meta').style.display = 'none';
    modalEl.querySelector('.content-field').style.display = '';
    modalEl.querySelector('.feedback-field').style.display = 'none';
    modalEl.querySelector('.modal-btn-save').style.display = 'none';
    modalEl.querySelector('.modal-btn-complete').style.display = 'none';
    modalEl.querySelector('.modal-btn-dropzone').style.display = 'none';
    modalEl.querySelector('.modal-btn-undropzone').style.display = 'none';
    modalEl.querySelector('.modal-btn-delete').style.display = 'none';
    modalEl.querySelector('.modal-btn-create').style.display = '';
    modalEl.querySelector('.stage-actions').innerHTML = '';

    // 반복 입력은 '새 업무' 에서만 받는다. 기존 업무는 상세 모달에서 설정을
    // 읽기만 하고 멈출 수만 있다 (renderRecurInfo).
    modalEl.querySelector('.recur-field').style.display = '';
    modalEl.querySelector('.recur-info-field').style.display = 'none';
    modalEl.querySelector('.edit-recur').checked = false;
    modalEl.querySelector('.edit-recur-forever').checked = false;
    modalEl.querySelector('.edit-recur-rename').checked = false;
    modalEl.querySelector('.edit-recur-count').disabled = false;
    modalEl.querySelector('.edit-recur-count').value = 12;
    modalEl.querySelector('.edit-recur-freq').value = '주';
    modalEl.querySelector('.recur-box').classList.add('hidden');
    modalEl.querySelector('.recur-preview').innerHTML = '';
    hideScopeAsk(modalEl);

    var sel = modalEl.querySelector('.edit-assignee');
    for (var i = 0; i < sel.options.length; i++) {{ sel.options[i].selected = false; }}
    var activeBtn = document.querySelector('.filter-btn:not(.proj).active');
    var filterName = activeBtn ? activeBtn.textContent.trim() : '';
    var validAssignees = {json.dumps(ROSTER + [ALL_HANDS], ensure_ascii=False)};
    if (validAssignees.indexOf(filterName) !== -1) {{
        for (var i = 0; i < sel.options.length; i++) {{
            if (sel.options[i].value === filterName) {{ sel.options[i].selected = true; break; }}
        }}
    }}

    // 현재 선택된 프로젝트를 기본값으로 설정
    if (currentProjectId) {{
        var projSel = modalEl.querySelector('.edit-project');
        if (projSel) {{ projSel.value = currentProjectId; }}
    }}
    renderRelatedButtonsInModal(modalEl, '');
}}

// ── 다중 담당자 값 가져오기 ──
function getAssigneeValue(modalEl) {{
    var sel = modalEl ? modalEl.querySelector('.edit-assignee') : document.getElementById('editAssignee');
    var names = [];
    for (var i = 0; i < sel.options.length; i++) {{
        if (sel.options[i].selected && sel.options[i].value) names.push(sel.options[i].value);
    }}
    return names.join(', ');
}}

function createTask() {{
    var m = getModal();
    if (!m) return;
    var modalEl = m.el;
    var title = modalEl.querySelector('.edit-title').value.trim();
    if (!title) {{ showToast('제목은 필수입니다', true); return; }}
    var rec = getRecurrence(modalEl);
    if (rec === 'bad') {{ showToast('반복 횟수는 1 이상이어야 합니다', true); return; }}
    var data = {{
        title: title,
        assignee: getAssigneeValue(modalEl),
        start_at: modalEl.querySelector('.edit-start').value || null,
        due_at: modalEl.querySelector('.edit-due').value || null,
        summary: modalEl.querySelector('.edit-summary').value.trim(),
        priority: modalEl.querySelector('.edit-priority').value,
        project_id: modalEl.querySelector('.edit-project').value || null
    }};
    if (rec) data.recurrence = rec;
    fetch(API + '/tasks', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(data)
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(task) {{
        if (task.error) {{ showToast('등록 실패: ' + task.error, true); return; }}
        if (task.series) {{
            showToast('🔁 #' + task.display_num + ' 등록 완료! ' + task.series.freq +
                      '마다 · 앞으로 ' + task.series.created + '개를 만들어 뒀습니다' +
                      (task.series.auto_rename ? ' (이름 자동 변경)' : ''));
        }} else {{
        showToast('✨ #' + task.display_num + ' 등록 완료!');
        }}
        // 직원 필터 상태 저장
        var ab = document.querySelector('.filter-btn:not(.proj).active');
        if (ab) sessionStorage.setItem('branup_filter', ab.textContent.trim());
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 실패', true); }});
}}

// ── 반복 ────────────────────────────────────────────────
// 날짜 계산은 서버(recurrence.py)만 한다. 여기서는 입력을 모으고 결과를
// 보여 주기만 한다 — 양쪽이 따로 계산하면 화면과 저장된 값이 어긋난다.

function toggleRecur(cb) {{
    var modalEl = cb.closest('.modal');
    modalEl.querySelector('.recur-box').classList.toggle('hidden', !cb.checked);
    if (cb.checked) {{
        // 기준 날짜가 없으면 다음 회차를 계산할 수가 없다. 오늘로 채운다.
        var due = modalEl.querySelector('.edit-due');
        if (!due.value) {{
            due.value = localDate(new Date());
            showToast('반복은 마감일이 기준입니다 — 오늘로 넣었습니다');
        }}
    }}
    refreshRecurPreview(cb);
}}

function toggleForever(cb) {{
    cb.closest('.recur-row').querySelector('.edit-recur-count').disabled = cb.checked;
    refreshRecurPreview(cb);
}}

function getRecurrence(modalEl) {{
    var cb = modalEl.querySelector('.edit-recur');
    if (!cb || !cb.checked) return null;
    var freq = modalEl.querySelector('.edit-recur-freq').value;
    var rename = modalEl.querySelector('.edit-recur-rename').checked;
    if (modalEl.querySelector('.edit-recur-forever').checked) {{
        return {{ freq: freq, count: null, auto_rename: rename }};
    }}
    var count = parseInt(modalEl.querySelector('.edit-recur-count').value, 10);
    if (!count || count < 1) return 'bad';
    return {{ freq: freq, count: count, auto_rename: rename }};
}}

// ── 미리보기 ────────────────────────────────────────────
// 날짜도 제목도 **서버가 계산한 것만** 보여 준다. 화면이 같은 정규식을 따로
// 들고 있으면 언젠가 어긋나고, 그때 사람은 화면을 믿는다.

var recurPreviewTimer = null;

function recurPreviewSoon(el) {{
    var modalEl = el.closest('.modal');
    if (!modalEl) return;
    if (recurPreviewTimer) clearTimeout(recurPreviewTimer);
    recurPreviewTimer = setTimeout(function() {{
        refreshRecurPreview(modalEl.querySelector('.edit-recur') || el);
    }}, 350);
}}

function refreshRecurPreview(el) {{
    var modalEl = el.closest('.modal');
    if (!modalEl) return;
    var box = modalEl.querySelector('.recur-preview');
    var on = modalEl.querySelector('.edit-recur');
    // 반복 입력 자체가 숨겨진 상세 모달에서는 아무 일도 하지 않는다.
    if (!box || !on || modalEl.querySelector('.recur-field').style.display === 'none'
        || !on.checked) {{
        if (box) box.innerHTML = '';
        return;
    }}
    var rec = getRecurrence(modalEl);
    if (!rec || rec === 'bad') {{ box.innerHTML = ''; return; }}
    var q = '?title=' + encodeURIComponent(modalEl.querySelector('.edit-title').value.trim()) +
            '&due=' + encodeURIComponent(modalEl.querySelector('.edit-due').value || '') +
            '&freq=' + encodeURIComponent(rec.freq) +
            '&rename=' + (rec.auto_rename ? '1' : '0') +
            (rec.count ? '&count=' + rec.count : '');
    fetch(API + '/series/preview' + q)
    .then(function(r) {{ return r.json(); }})
    .then(function(res) {{
        if (!res.ok) {{
            box.innerHTML = '<span class="bad">⚠️ ' + (res.reason || '미리보기를 만들 수 없습니다') + '</span>';
            return;
        }}
        var lines = res.items.map(function(it) {{
            return it.due + ' &nbsp; <b>' + escapeHtml(it.title || '(제목 없음)') + '</b>';
        }});
        box.innerHTML = '이렇게 만들어집니다:<br>' + lines.join('<br>');
    }})
    .catch(function() {{ box.innerHTML = ''; }});
}}

function escapeHtml(s) {{
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
                    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}}

function toggleSeriesRename(cb) {{
    var modalEl = cb.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    var want = cb.checked;
    cb.disabled = true;
    fetch(API + '/tasks/' + m.taskId + '/series/rename-mode', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ on: want }})
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(res) {{
        cb.disabled = false;
        if (res.error) {{
            cb.checked = !want;          // 서버가 거절했다. 화면을 되돌린다.
            showToast(res.error, true);
            return;
        }}
        showToast(res.auto_rename
            ? (res.renamed ? ('이름 자동 변경 켬 — 다음 업무 ' + res.renamed + '개의 이름을 맞췄습니다')
                           : '이름 자동 변경 켬')
            : '이름 자동 변경 끔');
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{
        cb.disabled = false; cb.checked = !want;
        showToast('⚠️ API 서버 연결 필요', true);
    }});
}}

function hideScopeAsk(modalEl) {{
    var box = modalEl ? modalEl.querySelector('.scope-ask') : null;
    if (box) {{ box.style.display = 'none'; box.innerHTML = ''; }}
}}

function hideScopeAskFrom(el) {{ hideScopeAsk(el.closest('.modal')); }}

function renderRecurInfo(modalEl, task) {{
    // 반복 설정은 읽기 전용으로 보여 준다. 주기를 중간에 바꾸면 이미 만든
    // 회차를 어떻게 할지가 애매해진다 — 멈추고 새로 만드는 쪽이 분명하다.
    var field = modalEl.querySelector('.recur-info-field');
    var s = task.series_id ? SERIES_DATA[task.series_id] : null;
    if (!s) {{ field.style.display = 'none'; return; }}
    var total = s.total_count ? (s.total_count + '회') : '마감없음';
    var txt = '🔁 <b>' + s.freq + '마다</b> · ' + total +
              ' · 이 업무는 <b>' + (task.series_seq || 1) + '회차</b>';
    if (s.stopped_at) txt += '<br><small>이 반복은 멈춰 있습니다 — 새 회차가 생기지 않습니다.</small>';
    modalEl.querySelector('.recur-info').innerHTML = txt;
    var toggle = modalEl.querySelector('.series-rename-toggle');
    toggle.checked = !!s.auto_rename;
    toggle.disabled = false;
    // 멈춘 반복은 새 회차를 만들지 않으니 이름을 고칠 일도 없다.
    toggle.closest('label').style.display = s.stopped_at ? 'none' : '';
    modalEl.querySelector('.recur-stop-btn').style.display = s.stopped_at ? 'none' : '';
    field.style.display = '';
}}

function stopSeries(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    // 지울 개수를 먼저 보여 준다. 그냥 "미래 업무를 지울까요?" 라고만 물으면
    // **지금 보고 있는 이 업무가 거기 들어간다는 것**을 모르고 누른다.
    var orig = modalEl._origTask || {{}};
    var today = localDate(new Date());
    var future = [];
    for (var k in TASKS_DATA) {{
        if (!hasOwn(TASKS_DATA, k)) continue;
        var t = TASKS_DATA[k];
        if (t.series_id === orig.series_id && t.status !== '완료' &&
            t.due_at && t.due_at.slice(0,10) > today) future.push(t);
    }}
    var mine = future.some(function(t) {{ return t.id === orig.id; }});
    var box = modalEl.querySelector('.scope-ask');
    box.innerHTML = '반복을 멈춥니다. 아직 오지 않은 업무 <b>' + future.length +
        '개</b>는 어떻게 할까요?<br>' +
        '<small>지난 업무와 완료한 업무는 그대로 남습니다.' +
        (mine ? ' <b>지금 보고 있는 이 업무도 그 ' + future.length +
                '개에 들어갑니다 — 지우면 함께 사라집니다.</b>' : '') +
        '</small><br>' +
        '<button class="scope-this" onclick="doStopSeries(this,false)">남겨 두기</button>' +
        (future.length
            ? '<button class="scope-following" onclick="doStopSeries(this,true)">' +
              future.length + '개 지우기</button>'
            : '') +
        '<button class="scope-cancel" onclick="hideScopeAskFrom(this)">취소</button>';
    box.style.display = '';
}}

function doStopSeries(btnEl, deleteFuture) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    hideScopeAsk(modalEl);
    fetch(API + '/tasks/' + m.taskId + '/series/stop', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ delete_future: !!deleteFuture }})
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(res) {{
        if (res.error) {{ showToast('중단 실패: ' + res.error, true); return; }}
        showToast(res.removed
            ? ('🔁 반복을 멈추고 미래 업무 ' + res.removed + '개를 지웠습니다')
            : '🔁 반복을 멈췄습니다');
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

// 시리즈의 '틀' 에 해당하는 값들. 이것들을 고쳤을 때만 범위를 묻는다.
var TEMPLATE_FIELDS = ['title', 'summary', 'assignee', 'priority', 'project_id'];

function collectTaskEdits(modalEl) {{
    var data = {{
        title: modalEl.querySelector('.edit-title').value.trim(),
        assignee: getAssigneeValue(modalEl),
        start_at: modalEl.querySelector('.edit-start').value || null,
        due_at: modalEl.querySelector('.edit-due').value || null,
        summary: modalEl.querySelector('.edit-summary').value.trim(),
        feedback: modalEl.querySelector('.edit-feedback').value.trim(),
        priority: modalEl.querySelector('.edit-priority').value,
        project_id: modalEl.querySelector('.edit-project').value || null
    }};
    if (!data.title) {{ showToast('제목은 필수입니다', true); return null; }}
    return data;
}}

function saveTask(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    var data = collectTaskEdits(modalEl);
    if (!data) return;

    // 마감일·피드백·연관업무는 회차마다 다른 것이라 묻지 않는다. 틀을 고쳤을
    // 때만 묻는다 — 늘 물으면 사람은 읽지 않고 아무 버튼이나 누른다.
    var orig = modalEl._origTask || {{}};
    var changed = false;
    for (var i = 0; i < TEMPLATE_FIELDS.length; i++) {{
        var k = TEMPLATE_FIELDS[i];
        if ((data[k] || '') !== (orig[k] || '')) {{ changed = true; break; }}
    }}
    var s = orig.series_id ? SERIES_DATA[orig.series_id] : null;
    // 가져가기(보기만 + 미정)는 이 회차만 — 묻지 않는다(applyTaskPermission)
    if (modalEl.classList.contains('ro')) changed = false;
    if (s && changed) {{
        var box = modalEl.querySelector('.scope-ask');
        box.innerHTML = '반복 업무입니다. 고친 내용을 어디까지 반영할까요?<br>' +
            '<small>완료한 회차는 바뀌지 않습니다.</small><br>' +
            '<button class="scope-this" onclick="doSaveTask(this,&#39;this&#39;)">이 업무만</button>' +
            '<button class="scope-following" onclick="doSaveTask(this,&#39;following&#39;)">이 업무와 이후 모두</button>' +
            '<button class="scope-cancel" onclick="hideScopeAskFrom(this)">취소</button>';
        box.style.display = '';
        return;
    }}
    doSaveTask(btnEl, 'this');
}}

function doSaveTask(btnEl, scope) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    hideScopeAsk(modalEl);
    var data = collectTaskEdits(modalEl);
    if (!data) return;
    // 가져가기는 담당자 하나만, 이 회차만 보낸다 — 다른 칸은 날짜 형식 차이만으로도
    // 「바꿨다」로 읽혀 서버가 막는다(permit.can_claim).
    if (modalEl.classList.contains('ro')) {{ data = {{ assignee: data.assignee }}; scope = 'this'; }}
    data.scope = scope || 'this';
    fetch(API + '/tasks/' + m.taskId, {{
        method: 'PATCH', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(data)
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(task) {{
        if (task.error) {{ showToast('저장 실패: ' + task.error, true); return; }}
        showToast(task.following_updated
            ? ('저장 완료! 이후 ' + task.following_updated + '개에도 반영했습니다')
            : '저장 완료!');
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

// ── 단계 (stage_flow.py) ──
// 대기 → 시작 → 진행중 → 보고/결정 요청 → 대상이 승인(완료) 또는 반려(진행중).
function stageName(task) {{
    if (task.status === '완료') return '완료';
    if (task.status === '보류') return '드랍존';
    return (task.stage === '진행중' || task.stage === '보고결정') ? task.stage : '대기';
}}

function shortDay(iso) {{
    return iso ? String(iso).slice(5, 10).replace('-', '/') : '';
}}

function escHtml(s) {{
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}}

function renderStageActions(modalEl, task) {{
    var box = modalEl.querySelector('.stage-actions');
    if (!box) return;
    var st = stageName(task);
    var id = task.id;
    var h = '';
    if (st === '대기' || st === '진행중') {{
        h += '<span class="stage-now">단계: <b>' + st + '</b>' +
             (task.started_at ? ' · 시작 ' + shortDay(task.started_at) : '') + '</span>';
        h += st === '대기'
            ? '<button class="btn-stage" onclick="stageAction(\\'' + id + '\\', \\'start\\')">▶ 시작</button>'
            : '<button class="btn-stage ghost" onclick="stageAction(\\'' + id + '\\', \\'unstart\\')">⏸ 대기로</button>';
        h += '<button class="btn-stage report" onclick="showReportAsk(this)">🗣 보고/결정 요청</button>';
        var owners = String(task.assignee || '').split(',').map(function(x) {{ return x.trim(); }});
        var opts = ROSTER_NAMES.filter(function(n) {{ return owners.indexOf(n) === -1; }})
            .map(function(n) {{ return '<option>' + escHtml(n) + '</option>'; }}).join('');
        h += '<div class="report-ask" style="display:none">' +
             '<select class="report-to"><option value="">대상 선택</option>' + opts + '</select>' +
             '<input class="report-note" placeholder="메모 (선택)">' +
             '<button class="btn-stage report" onclick="sendReport(this, \\'' + id + '\\')">요청 보내기</button></div>';
    }} else if (st === '보고결정') {{
        h += '<span class="stage-now">보고/결정: <b>→ ' + escHtml(task.report_to) + '</b>' +
             (task.report_at ? ' · 요청 ' + shortDay(task.report_at) : '') + '</span>';
        if (MY_WATCHER && MY_WATCHER === task.report_to) {{
            h += '<button class="btn-stage ok" onclick="approveTask(\\'' + id + '\\')">✔ 승인</button>';
            h += '<button class="btn-stage no" onclick="rejectTask(\\'' + id + '\\')">✖ 반려</button>';
        }}
        h += '<button class="btn-stage ghost" onclick="stageAction(\\'' + id + '\\', \\'report-cancel\\')">↩ 요청 취소</button>';
    }}
    box.innerHTML = h + renderStageLog(task.stage_log);
    if (isStaticHost) box.querySelectorAll('button').forEach(function(b) {{ b.disabled = true; }});
}}

// 단계 이력 — 반려 사유가 보여야 반려된 사람이 무엇을 고칠지 안다.
function renderStageLog(log) {{
    if (!log || !log.length) return '';
    var rows = log.map(function(e) {{
        var who = e.by ? escHtml(e.by) + ' · ' : '';
        var extra = '';
        if (e.to) extra += ' → ' + escHtml(e.to);
        if (e.reason) extra += ' — <b>' + escHtml(e.reason) + '</b>';
        if (e.note) extra += ' — ' + escHtml(e.note);
        return '<li><span class="stage-log-at">' + escHtml(shortDay(e.at)) + '</span> ' +
               who + escHtml(e.type) + extra + '</li>';
    }}).join('');
    return '<ul class="stage-log">' + rows + '</ul>';
}}

function showReportAsk(btn) {{
    var ask = btn.parentElement.querySelector('.report-ask');
    if (ask) ask.style.display = (ask.style.display === 'none') ? '' : 'none';
}}

function sendReport(btn, id) {{
    var ask = btn.parentElement;
    var to = ask.querySelector('.report-to').value;
    if (!to) {{ showToast('보고/결정 대상을 고르세요', true); return; }}
    stageAction(id, 'report', {{ to: to, note: ask.querySelector('.report-note').value }},
                to + '님께 보고/결정을 요청했습니다');
}}

function approveTask(id) {{
    var note = prompt('승인합니다. 메모가 있으면 적어 주세요 (선택)', '');
    if (note === null) return;
    stageAction(id, 'approve', {{ note: note }}, '승인했습니다 — 완료 처리되었습니다');
}}

function rejectTask(id) {{
    var reason = prompt('반려 사유를 적어 주세요', '');
    if (reason === null) return;
    if (!reason.trim()) {{ showToast('반려 사유를 적어 주세요', true); return; }}
    stageAction(id, 'reject', {{ reason: reason }}, '반려했습니다 — 진행중으로 돌아갑니다');
}}

// ── 바뀐 카드 한 장만 받아 제자리에서 옮긴다 ──
// 예전에는 바꿀 때마다 0.5초 기다렸다 페이지(1MB 넘음)를 통째로 다시 받았고, 서버가
// 새 화면을 굽기 전에 도착하면 옛 화면이 그대로 보였다. 이제 /tasks/<id>/card 로
// 카드 한 장만 받는다. 페이지는 서버가 뒤에서 굽는다 — 다음에 열 때 맞는다.
function refreshCard(id, okMsg, opts) {{
    opts = opts || {{}};
    return fetch(API + '/tasks/' + id + '/card', {{ credentials: 'same-origin' }})
    .then(function(r) {{ return r.json(); }})
    .then(function(p) {{
        if (p.error || !applyCard(id, p)) {{ forceRefresh(); return; }}
        if (okMsg) showToast(okMsg);
        var m = modalStack.find(function(x) {{ return x.taskId === id; }});
        if (m) {{
            if (opts.closeModal) closeModal(m.el);
            else populateModal(m.el, Object.assign({{}}, p.task));
        }}
    }})
    .catch(function() {{ forceRefresh(); }});
}}

function applyCard(id, p) {{
    var target = document.querySelector('.column[data-col="' + p.column + '"]');
    if (!target) return false;          // 접이식 섹션이 아직 없는 칸 → 통째로 다시
    TASKS_DATA[id] = p.task;
    var tmp = document.createElement('div');
    tmp.innerHTML = p.html.trim();
    var card = tmp.firstElementChild;
    var old = document.querySelectorAll('.column[data-col] .card[data-task-id="' + id + '"]');
    var froms = [];
    old.forEach(function(c) {{ froms.push(c.parentElement); c.remove(); }});
    var header = target.querySelector('.col-header');
    var empty = target.querySelector('.empty');
    if (empty) empty.remove();
    if (header && header.nextSibling) target.insertBefore(card, header.nextSibling);
    else target.appendChild(card);
    froms.forEach(function(col) {{
        if (col && !col.querySelector('.card') && !col.querySelector('.empty')) {{
            var e = document.createElement('div');
            e.className = 'empty';
            e.textContent = '없음';
            col.appendChild(e);
        }}
    }});
    applyFiltersToCard(card);
    markMine();
    updateCounts();
    card.classList.add('just-moved');
    setTimeout(function() {{ card.classList.remove('just-moved'); }}, 1200);
    return true;
}}

function removeCard(id) {{
    document.querySelectorAll('.column[data-col] .card[data-task-id="' + id + '"]').forEach(function(c) {{ c.remove(); }});
    delete TASKS_DATA[id];
    updateCounts();
}}

// 새로 끼운 카드에도 지금 걸린 필터(직원·프로젝트·검색·통계 카드)를 그대로 건다.
function applyFiltersToCard(card) {{
    var show = true;
    if (typeof currentProjectId !== 'undefined' && currentProjectId) {{
        var t = TASKS_DATA[card.getAttribute('data-task-id')];
        if (!t || t.project_id !== currentProjectId) show = false;
    }}
    var name = sessionStorage.getItem('branup_filter') || 'ALL';
    var btn = document.querySelector('.filter-btn:not(.proj).active');
    if (btn) name = btn.textContent.trim();
    if (show && name.indexOf('긴급') !== -1) {{
        show = card.getAttribute('data-priority') === '긴급';
    }} else if (show && name !== 'ALL') {{
        show = cardMatchesPerson(card, name);
    }}
    card.classList.toggle('hidden', !show);
    var inp = document.getElementById('searchInput');
    var q = ((inp && inp.value) || '').trim().toLowerCase();
    card.classList.toggle('search-hidden', !!q && card.textContent.toLowerCase().indexOf(q) === -1);
    var cardCls = (typeof currentCategory !== 'undefined' && currentCategory) ? CARD_CATS[currentCategory] : null;
    card.classList.toggle('cat-hidden', !!cardCls && !card.classList.contains(cardCls));
}}

// ── 카드 미니 버튼: 모달을 열지 않고 칸을 옮긴다 ──
var CARD_MOVE_MSG = {{
    'start': '진행중으로 옮겼습니다', 'unstart': '대기로 옮겼습니다',
    'report-cancel': '보고/결정 요청을 취소했습니다 — 진행중으로 돌아갑니다',
    'complete': '완료 처리되었습니다', 'uncomplete': '완료를 취소했습니다 — 진행중으로 돌아갑니다'
}};

function cardMove(ev, id, action) {{
    ev.stopPropagation();
    if (isStaticHost) {{ showToast('⚠️ API 서버 연결 필요', true); return; }}
    if (action === 'approve') {{ approveTask(id); return; }}
    if (action === 'complete' && !confirm('완료 처리할까요?')) return;
    if (action === 'uncomplete' && !confirm('완료를 취소하고 진행중으로 되돌릴까요?')) return;
    stageAction(id, action, {{}}, CARD_MOVE_MSG[action]);
}}

function cardReportAsk(ev, id, action) {{
    action = action || 'report';
    ev.stopPropagation();
    if (isStaticHost) {{ showToast('⚠️ API 서버 연결 필요', true); return; }}
    var card = ev.target.closest('.card');
    var open = card.querySelector('.card-report-ask');
    if (open) {{ open.remove(); return; }}
    var task = TASKS_DATA[id] || {{}};
    var owners = String(task.assignee || card.getAttribute('data-assignee') || '')
        .split(',').map(function(x) {{ return x.trim(); }});
    var box = document.createElement('div');
    box.className = 'card-report-ask';
    box.onclick = function(e) {{ e.stopPropagation(); }};
    var sel = document.createElement('select');
    sel.add(new Option('보고/결정 대상', ''));
    ROSTER_NAMES.forEach(function(n) {{ if (owners.indexOf(n) === -1) sel.add(new Option(n, n)); }});
    // 직전에 요청했던 사람을 미리 고른다 (완료 → 보고/결정 때 특히)
    var last = (task.stage_log || []).find(function(e) {{ return e.to; }});
    if (last && owners.indexOf(last.to) === -1) sel.value = last.to;
    var go = document.createElement('button');
    go.className = 'mini-move';
    go.textContent = '요청';
    go.onclick = function(e) {{
        e.stopPropagation();
        if (!sel.value) {{ showToast('보고/결정 대상을 고르세요', true); return; }}
        stageAction(id, action, {{ to: sel.value, note: '' }},
                    (action === 'reopen-report' ? '완료를 취소하고 ' : '') + sel.value + '님께 보고/결정을 요청했습니다');
    }};
    box.appendChild(sel);
    box.appendChild(go);
    card.querySelector('.mini-moves').after(box);
    sel.focus();
}}

// 상세창에서 고친 것이 있나 — 저장 전 값(_origTask)과 견준다.
// 놓치면 고친 내용이 버려지고, 잘못 「고쳤다」 하면 같은 값을 한 번 더 저장할 뿐이다.
// 그래서 애매하면 「고쳤다」 쪽으로 기운다. 담당자는 쉼표 띄어쓰기, 날짜는 시각을 무시한다.
function taskEditsDirty(data, orig) {{
    function norm(k, v) {{
        v = String(v == null ? '' : v).trim();
        if (k === 'assignee') return v.split(',').map(function(x) {{ return x.trim(); }}).filter(Boolean).join(',');
        if (k === 'start_at' || k === 'due_at') return v.slice(0, 10);
        return v;
    }}
    for (var k in data) {{
        if (!Object.prototype.hasOwnProperty.call(data, k)) continue;
        if (norm(k, data[k]) !== norm(k, orig[k])) return true;
    }}
    return false;
}}

// 이 업무의 상세창이 열려 있고 고친 것이 있으면 먼저 저장한다(이 업무만).
// 대상자가 담당자·내용을 고치고 「승인」을 누르면 고친 것이 버려졌다(2026-12-09).
// 저장에 실패하면 단계는 바꾸지 않는다 — 고친 것이 사라진 채 넘어가면 안 된다.
function saveOpenEdits(id) {{
    var m = (typeof modalStack !== 'undefined' ? modalStack : []).filter(function(x) {{
        return x.taskId === id && x.el && x.el.querySelector('.edit-title');
    }}).pop();
    if (!m) return Promise.resolve(true);
    var data = collectTaskEdits(m.el);
    if (!data) return Promise.resolve(false);           // 제목이 비었다 — 토스트는 이미 떴다
    if (!taskEditsDirty(data, m.el._origTask || {{}})) return Promise.resolve(true);
    data.scope = 'this';
    return fetch(API + '/tasks/' + id, {{
        method: 'PATCH', credentials: 'same-origin',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(data)
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(task) {{
        if (task.error) {{ showToast('고친 내용 저장 실패: ' + task.error, true); return false; }}
        m.el._origTask = Object.assign({{}}, m.el._origTask || {{}}, task);
        return true;
    }});
}}

function stageAction(id, action, body, okMsg) {{
    saveOpenEdits(id)
    .then(function(ok) {{
        if (!ok) return null;
        return fetch(API + '/tasks/' + id + '/' + action, {{
            method: 'POST', credentials: 'same-origin',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify(body || {{}})
        }}).then(function(r) {{ return r.json(); }});
    }})
    .then(function(task) {{
        if (!task) return;
        if (task.error) {{ showToast(task.error, true); return; }}
        refreshCard(id, okMsg || '바꿨습니다');
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function completeTask(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    if (!confirm('정말 완료 처리하시겠습니까?')) return;

    // 먼저 변경 내용 저장
    var data = {{
        title: modalEl.querySelector('.edit-title').value.trim(),
        assignee: getAssigneeValue(modalEl),
        start_at: modalEl.querySelector('.edit-start').value || null,
        due_at: modalEl.querySelector('.edit-due').value || null,
        summary: modalEl.querySelector('.edit-summary').value.trim(),
        feedback: modalEl.querySelector('.edit-feedback').value.trim(),
        priority: modalEl.querySelector('.edit-priority').value,
        project_id: modalEl.querySelector('.edit-project').value || null
    }};
    if (!data.title) {{ showToast('제목은 필수입니다', true); return; }}

    // 고친 것이 있을 때만 저장한다 — 「모두」 업무는 진행·완료만 되는 사람이 누르므로,
    // 늘 저장부터 보내면 서버가 403 을 주고 가짜 「권한 없음」 경고가 떴다(2026-12-17).
    var save = taskEditsDirty(data, modalEl._origTask || {{}})
        ? fetch(API + '/tasks/' + m.taskId, {{
              method: 'PATCH', headers: {{ 'Content-Type': 'application/json' }},
              body: JSON.stringify(data)
          }}).then(function(r) {{ return r.json(); }})
        : Promise.resolve(null);
    save
    .then(function() {{
        return fetch(API + '/tasks/' + m.taskId + '/complete', {{ method: 'POST' }});
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(task) {{
        if (task.error) {{ showToast('완료 처리 실패', true); return; }}
        refreshCard(m.taskId, '완료 처리되었습니다!', {{ closeModal: true }});
    }}).catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function dropzoneTask(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    if (!confirm('이 업무를 드랍존(연기)으로 보내시겠습니까?\\n마감 집계와 주간리포트에서 제외됩니다.')) return;
    patchTaskDropzone(m.taskId, 'dropzone', '드랍존으로 보냈습니다!');
}}

function undropzoneTask(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    if (!confirm('드랍존에서 꺼내 일반 업무로 되돌리시겠습니까?')) return;
    patchTaskDropzone(m.taskId, 'undropzone', '드랍존에서 해제되었습니다!');
}}

function patchTaskDropzone(taskId, action, okMsg) {{
    saveOpenEdits(taskId)
    .then(function(ok) {{
        if (!ok) return null;
        return fetch(API + '/tasks/' + taskId + '/' + action, {{ method: 'POST' }})
            .then(function(r) {{ return r.json(); }});
    }})
    .then(function(task) {{
        if (!task) return;
        if (task.error) {{ showToast('오류: ' + task.error, true); return; }}
        refreshCard(taskId, okMsg, {{ closeModal: true }});
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function uncompleteTask(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    if (!confirm('완료를 취소하고 진행중으로 되돌리시겠습니까?')) return;
    saveOpenEdits(m.taskId)
    .then(function(ok) {{
        if (!ok) return null;
        return fetch(API + '/tasks/' + m.taskId + '/uncomplete', {{ method: 'POST' }})
            .then(function(r) {{ return r.json(); }});
    }})
    .then(function(task) {{
        if (!task) return;
        if (task.error) {{ showToast('완료취소 실패', true); return; }}
        refreshCard(m.taskId, '완료가 취소되었습니다!', {{ closeModal: true }});
    }}).catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function deleteTask(btnEl) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;

    // 반복 업무는 "이 하나" 와 "여기서부터 끝" 이 전혀 다른 일이다. 저장할
    // 때처럼 범위를 묻는다 — 되돌릴 수 없으므로 숫자까지 보여 준다.
    var orig = modalEl._origTask || {{}};
    var s = orig.series_id ? SERIES_DATA[orig.series_id] : null;
    if (s) {{
        var seq = orig.series_seq || 0;
        var later = 0;
        for (var k in TASKS_DATA) {{
            if (!hasOwn(TASKS_DATA, k)) continue;
            var t = TASKS_DATA[k];
            if (t.series_id === orig.series_id && (t.series_seq || 0) > seq
                && t.status !== '완료') later++;
        }}
        var box = modalEl.querySelector('.scope-ask');
        box.innerHTML = '🔁 반복 업무입니다. 어디까지 지울까요?<br>' +
            '<small><b>이 업무만</b> — 대신 다음 회차 하나가 새로 생깁니다.<br>' +
            '<b>이 업무와 이후 모두</b> — ' +
            (later ? ('이후 ' + later + '개를 함께 지우고 ') : '') +
            '반복을 멈춥니다. 완료한 회차는 남습니다.</small><br>' +
            '<button class="scope-this" onclick="doDeleteTask(this,&#39;this&#39;)">이 업무만</button>' +
            '<button class="scope-following" onclick="doDeleteTask(this,&#39;following&#39;)">이 업무와 이후 모두</button>' +
            '<button class="scope-cancel" onclick="hideScopeAskFrom(this)">취소</button>';
        box.style.display = '';
        return;
    }}

    if (!confirm('정말 삭제하시겠습니까?')) return;
    doDeleteTask(btnEl, 'this');
}}

function doDeleteTask(btnEl, scope) {{
    var modalEl = btnEl.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) return;
    hideScopeAsk(modalEl);
    var url = API + '/tasks/' + m.taskId + (scope === 'following' ? '?scope=following' : '');
    fetch(url, {{ method: 'DELETE' }})
    .then(function(r) {{ return r.json(); }})
    .then(function(data) {{
        if (data.error) {{ showToast('삭제 실패: ' + data.error, true); return; }}
        showToast(data.stopped
            ? ('🔁 ' + (data.removed || 1) + '개를 지우고 반복을 멈췄습니다')
            : '삭제 완료!');
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }}).catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

// ── 연관업무 ──

function renderRelatedButtons(relatedStr) {{
    // 하위 호환: 기존 static modal
    renderRelatedButtonsInModal(null, relatedStr);
}}

function renderRelatedButtonsInModal(modalEl, relatedStr) {{
    var container = modalEl ? modalEl.querySelector('.related-tasks') : document.getElementById('relatedTasks');
    if (!container) return;
    container.innerHTML = '';
    var nums = (relatedStr || '').split(',').map(function(s) {{ return s.trim(); }}).filter(Boolean);
    if (nums.length === 0) {{
        container.innerHTML = '<span style="color:#484f5a;font-size:12px">연관업무 없음</span>';
        return;
    }}
    for (var i = 0; i < nums.length; i++) {{
        var btn = document.createElement('span');
        btn.textContent = '#' + nums[i];
        btn.style.cssText = 'display:inline-block;padding:4px 10px;background:#1f6feb;color:#fff;border-radius:14px;font-size:12px;font-weight:600;cursor:pointer;transition:all 0.15s';
        btn.onmouseenter = function() {{ this.style.background = '#58a6ff'; }};
        btn.onmouseleave = function() {{ this.style.background = '#1f6feb'; }};
        btn.onclick = (function(num) {{ return function(e) {{ openRelatedTask(num, e); }}; }})(nums[i]);
        btn.oncontextmenu = (function(num) {{ return function(e) {{ e.preventDefault(); removeRelatedTask(num, modalEl); }}; }})(nums[i]);
        btn.title = '클릭: 열기 | 우클릭: 연결해제';
        container.appendChild(btn);
    }}
}}

function addRelatedTask(btnEl) {{
    var modalEl = btnEl ? btnEl.closest('.modal') : null;
    var input = modalEl ? modalEl.querySelector('.related-input') : document.getElementById('relatedInput');
    var num = parseInt(input.value, 10);
    if (!num || num < 1) {{ showToast('올바른 업무번호를 입력하세요', true); return; }}
    var m = modalEl ? modalStack.find(function(x) {{ return x.el === modalEl; }}) : null;
    var taskId = m ? m.taskId : currentTaskId;
    if (!taskId) return;
    fetch(API + '/tasks/' + taskId + '/related', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ display_num: num }})
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(task) {{
        if (task.error) {{ showToast(task.error, true); return; }}
        renderRelatedButtonsInModal(modalEl, task.related_tasks || '');
        input.value = '';
        showToast('#' + num + ' 연결됨');
    }}).catch(function() {{ showToast('연결 실패', true); }});
}}

function removeRelatedTask(displayNum, modalEl) {{
    if (!modalEl) modalEl = null;
    var m = modalEl ? modalStack.find(function(x) {{ return x.el === modalEl; }}) : null;
    var taskId = m ? m.taskId : currentTaskId;
    if (!taskId) return;
    if (!confirm('#' + displayNum + ' 연결을 해제하시겠습니까?')) return;
    fetch(API + '/tasks/' + taskId + '/related/' + displayNum, {{ method: 'DELETE' }})
    .then(function(r) {{ return r.json(); }})
    .then(function(task) {{
        if (task.error) {{ showToast(task.error, true); return; }}
        renderRelatedButtonsInModal(modalEl, task.related_tasks || '');
        showToast('#' + displayNum + ' 연결 해제됨');
    }}).catch(function() {{ showToast('해제 실패', true); }});
}}

function openRelatedTask(displayNum, event) {{
    event.stopPropagation();
    // TASKS_DATA에서 display_num으로 찾기
    var task = null;
    for (var tid in TASKS_DATA) {{
        if (TASKS_DATA[tid].display_num == displayNum) {{
            task = TASKS_DATA[tid];
            break;
        }}
    }}
    if (task) {{
        openModal(task.id);
        return;
    }}
    // 없으면 API로 다시 시도 (완료된 업무 등)
    fetch(API + '/tasks/list')
        .then(function(r) {{ return r.json(); }})
        .then(function(tasks) {{
            for (var i = 0; i < tasks.length; i++) {{
                if (tasks[i].display_num == displayNum) {{
                    openModal(tasks[i].id);
                    return;
                }}
            }}
            showToast('#' + displayNum + ' 업무를 찾을 수 없습니다', true);
        }})
        .catch(function() {{
            showToast('#' + displayNum + ' 업무를 찾을 수 없습니다', true);
        }});
}}

// ── 업무내용: 보기 / 편집 · 붙여넣기 첨부 ───────────────────
//
// 저장되는 값은 **글자 그대로**다. 붙여 넣은 파일은 첨부파일로 올리고 본문에
// 표시를 남긴다 — 그림은 `![이름](file:ID)`, 그 밖은 `[이름](file:ID)`.
// HTML 로 저장하지 않는 이유: 검색·명령창·템플릿이 이 값을 글자로 쓴다.
//
// `file:ID` 는 주소가 아니라 첨부 번호다. API 주소가 바뀌어도 본문은 그대로다.
var SV_TOKEN = /(!?)\\[([^\\]\\n]*)\\]\\(file:([A-Za-z0-9_-]+)\\)/g;
var SV_INLINE_EXT = ['png', 'jpg', 'jpeg', 'gif', 'webp'];

// 본문의 주소를 눌러 열 수 있게 한다. `http(s)://` 와 `www.` 로 시작하는 것만
// 본다 — `javascript:` 같은 것은 처음부터 링크가 되지 않는다.
var SV_URL = /(?:https?:\\/\\/|www\\.)[^\\s<>"']+/gi;
// 문장 끝의 문장부호는 주소가 아니다 (`https://a.com.` 의 마침표).
var SV_URL_TRAIL = /[.,;:!?'"\\]}}>」』、。]$/;

function svLinkify(text) {{
    var out = '', last = 0, mt;
    SV_URL.lastIndex = 0;
    while ((mt = SV_URL.exec(text)) !== null) {{
        var url = mt[0], trail = '';
        // 닫는 괄호는 주소 안에 여는 괄호가 있을 때만 주소의 것이다
        // (위키 주소 `.../Foo_(bar)` 와 `(https://a.com)` 을 함께 맞춘다).
        while (SV_URL_TRAIL.test(url) ||
               (url.slice(-1) === ')' && url.split('(').length < url.split(')').length)) {{
            trail = url.slice(-1) + trail;
            url = url.slice(0, -1);
        }}
        var href = /^www\\./i.test(url) ? 'https://' + url : url;
        out += escapeHtml(text.slice(last, mt.index)) +
               '<a class="sv-link" href="' + escapeHtml(href) +
               '" target="_blank" rel="noopener noreferrer">' + escapeHtml(url) + '</a>' +
               escapeHtml(trail);
        last = mt.index + mt[0].length;
    }}
    return out + escapeHtml(text.slice(last));
}}

function renderSummaryHtml(text) {{
    var out = '', last = 0, mt;
    SV_TOKEN.lastIndex = 0;
    while ((mt = SV_TOKEN.exec(text)) !== null) {{
        out += svLinkify(text.slice(last, mt.index));
        var name = escapeHtml(mt[2] || '첨부파일');
        var url = API + '/files/' + encodeURIComponent(mt[3]);
        if (mt[1]) {{
            out += '<a href="' + url + '?inline=1" target="_blank" rel="noopener">' +
                   '<img class="sv-img" src="' + url + '" alt="' + name + '" ' +
                   'onerror="svImgGone(this)"></a>';
        }} else {{
            out += '<a class="sv-file" href="' + url + '">📎 ' + name + '</a>';
        }}
        last = SV_TOKEN.lastIndex;
    }}
    return out + svLinkify(text.slice(last));
}}

// 첨부를 지웠는데 본문에 표시가 남은 경우. 깨진 그림 대신 말로 알린다.
function svImgGone(img) {{
    var span = document.createElement('span');
    span.className = 'sv-gone';
    span.textContent = '(삭제된 이미지: ' + (img.getAttribute('alt') || '') + ')';
    var a = img.closest('a');
    (a || img).replaceWith(span);
}}

function viewSummary(ta) {{
    if (!ta) return;
    // 붙여 넣은 파일이 올라가는 중에는 입력칸을 닫지 않는다.
    if ((+ta.dataset.uploading || 0) > 0) return;
    var view = ta.parentElement.querySelector('.summary-view');
    if (!view) return;
    view.innerHTML = ta.value.trim()
        ? renderSummaryHtml(ta.value)
        : '<span class="sv-empty">눌러서 내용 입력 · 이미지나 파일을 붙여 넣으면 첨부됩니다</span>';
    view.style.display = '';
    ta.style.display = 'none';
}}

function showSummaryEditor(ta, focus) {{
    var view = ta.parentElement.querySelector('.summary-view');
    if (view) view.style.display = 'none';
    ta.style.display = '';
    autoGrowField(ta);
    if (focus) ta.focus();
}}

function editSummary(view, ev) {{
    // 링크·그림을 누른 것은 편집이 아니다.
    if (ev && ev.target.closest('a')) return;
    // 보기만 되는 업무(applyTaskPermission)
    var m = view.closest('.modal');
    if (m && m.classList.contains('ro')) return;
    showSummaryEditor(view.parentElement.querySelector('.edit-summary'), true);
}}

// 화면 캡처는 이름이 늘 `image.png` 다. 같은 이름이 여럿이면 첨부 목록에서
// 구별이 안 되므로 시각을 붙인다.
function svPastedName(f, i) {{
    var name = f.name || '';
    if (name && !/^image\\.(png|jpe?g|gif|webp)$/i.test(name)) return name;
    var ext = ((f.type || '').split('/')[1] || 'png').replace('jpeg', 'jpg');
    var d = new Date(), p = function(n) {{ return (n < 10 ? '0' : '') + n; }};
    return '붙여넣기_' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' +
           p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds()) +
           (i ? '_' + (i + 1) : '') + '.' + ext;
}}

function pasteIntoSummary(ev, ta) {{
    var files = ev.clipboardData && ev.clipboardData.files;
    if (!files || files.length === 0) return;      // 글자 붙여넣기는 그대로
    ev.preventDefault();

    var modalEl = ta.closest('.modal');
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    if (!m || !m.taskId) {{
        showToast('파일은 업무를 등록한 뒤에 붙여 넣을 수 있습니다', true);
        return;
    }}

    // 커서 자리에 「올리는 중」 표시를 먼저 넣는다. 올라가는 동안 계속 써도
    // 표시를 찾아 바꾸므로 자리가 어긋나지 않는다.
    var jobs = [], insert = '';
    for (var i = 0; i < files.length; i++) {{
        var f = files[i];
        var name = svPastedName(f, i);
        if (f.size > 20 * 1024 * 1024) {{
            showToast(name + ': 20MB 제한 초과', true);
            continue;
        }}
        var ext = name.split('.').pop().toLowerCase();
        var isImg = (f.type || '').indexOf('image/') === 0 && SV_INLINE_EXT.indexOf(ext) >= 0;
        var mark = '⏳ 업로드 중: ' + name + ' #' + Math.random().toString(36).slice(2, 7);
        jobs.push({{ file: f, name: name, isImg: isImg, mark: mark }});
        insert += isImg ? '\\n' + mark + '\\n' : mark + ' ';
    }}
    if (!jobs.length) return;

    var s = ta.selectionStart, e = ta.selectionEnd;
    ta.value = ta.value.slice(0, s) + insert + ta.value.slice(e);
    ta.selectionStart = ta.selectionEnd = s + insert.length;
    autoGrowField(ta);
    ta.dataset.uploading = (+ta.dataset.uploading || 0) + jobs.length;

    var done = 0, ok = 0;
    jobs.forEach(function(job) {{
        // 한 통에 한 파일. 서버가 파일 이름으로 묶으므로 여럿을 한 번에 보내면
        // 어느 결과가 어느 표시인지 맞출 수 없다.
        var fd = new FormData();
        fd.append('file_0', new File([job.file], job.name, {{ type: job.file.type }}));
        fetch(API + '/tasks/' + m.taskId + '/files', {{ method: 'POST', body: fd }})
            .then(function(r) {{ return r.json(); }})
            .then(function(res) {{
                var rec = res.uploaded && res.uploaded[0];
                if (!rec) throw new Error((res.errors && res.errors[0]) || res.error || '업로드 실패');
                var label = (rec.original_name || job.name).replace(/[\\[\\]\\n]/g, ' ');
                var token = (job.isImg ? '!' : '') + '[' + label + '](file:' + rec.id + ')';
                ta.value = ta.value.replace(job.mark, token);
                ok++;
            }})
            .catch(function(err) {{
                ta.value = ta.value.replace(job.mark, '');
                showToast(job.name + ': ' + ((err && err.message) || '업로드 실패'), true);
            }})
            .then(function() {{
                ta.dataset.uploading = Math.max(0, (+ta.dataset.uploading || 0) - 1);
                autoGrowField(ta);
                if (++done < jobs.length) return;
                renderFiles(modalEl, m.taskId);
                if (ok) showToast(ok + '개 첨부 완료 — 저장을 눌러야 본문에 남습니다');
                if (document.activeElement !== ta) viewSummary(ta);
            }});
    }});
}}

// ── 파일 첨부 ──

function renderFiles(modalEl, taskId) {{
    var list = modalEl.querySelector('.file-list');
    var limit = modalEl.querySelector('.file-limit-info');
    if (!list || !taskId) return;

    fetch(API + '/tasks/' + taskId + '/files')
        .then(function(r) {{ return r.json(); }})
        .then(function(files) {{
            var totalSize = 0;
            list.innerHTML = '';
            for (var i = 0; i < files.length; i++) {{
                var f = files[i];
                totalSize += f.file_size;
                var sizeStr = f.file_size < 1024*1024
                    ? (f.file_size / 1024).toFixed(1) + 'KB'
                    : (f.file_size / 1024 / 1024).toFixed(1) + 'MB';
                var icon = '📄';
                var ext = (f.original_name || '').split('.').pop().toLowerCase();
                if (['png','jpg','jpeg','gif','webp','svg'].indexOf(ext) >= 0) icon = '🖼';
                else if (ext === 'pdf') icon = '📕';
                else if (['xlsx','xls','csv'].indexOf(ext) >= 0) icon = '📊';
                else if (['docx','doc'].indexOf(ext) >= 0) icon = '📝';
                else if (['zip','rar','7z'].indexOf(ext) >= 0) icon = '📦';
                else if (ext === 'hwp') icon = '📋';
                list.innerHTML += '<div class="file-item">' +
                    '<span class="file-icon">' + icon + '</span>' +
                    '<a class="file-name" href="' + API + '/files/' + f.id + '">' + f.original_name + '</a>' +
                    '<span class="file-size">' + sizeStr + '</span>' +
                    '<span class="file-del" onclick="deleteModalFile(this, \\'' + f.id + '\\')" title="삭제">✕</span>' +
                    '</div>';
            }}
            if (files.length === 0) {{
                list.innerHTML = '<div class="file-empty">첨부된 파일이 없습니다</div>';
            }}
            var limitMB = 50;
            var usedMB = (totalSize / 1024 / 1024).toFixed(1);
            limit.textContent = '용량: ' + usedMB + 'MB / ' + limitMB + 'MB';
        }}).catch(function() {{}});
}}

function uploadModalFiles(inputEl) {{
    var modalEl = inputEl.closest('.modal');
    if (!modalEl) return;
    var m = modalStack.find(function(x) {{ return x.el === modalEl; }});
    var taskId = m ? m.taskId : null;
    if (!taskId) return;

    var files = inputEl.files;
    if (!files || files.length === 0) return;

    var formData = new FormData();
    var totalSize = 0;
    for (var i = 0; i < files.length; i++) {{
        if (files[i].size > 20 * 1024 * 1024) {{
            showToast(files[i].name + ': 20MB 제한 초과', true);
            inputEl.value = '';
            return;
        }}
        formData.append('file_' + i, files[i]);
        totalSize += files[i].size;
    }}

    showToast('업로드 중...');
    fetch(API + '/tasks/' + taskId + '/files', {{
        method: 'POST',
        body: formData
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(result) {{
        inputEl.value = '';
        if (result.errors && result.errors.length > 0) {{
            showToast(result.errors.join('\\n'), true);
        }}
        if (result.uploaded && result.uploaded.length > 0) {{
            showToast(result.uploaded.length + '개 파일 업로드 완료');
        }}
        renderFiles(modalEl, taskId);
    }}).catch(function() {{
        showToast('업로드 실패', true);
        inputEl.value = '';
    }});
}}

function deleteModalFile(el, fileId) {{
    if (!confirm('파일을 삭제하시겠습니까?')) return;
    var modalEl = el.closest('.modal');
    var m = modalEl ? modalStack.find(function(x) {{ return x.el === modalEl; }}) : null;
    var taskId = m ? m.taskId : null;
    fetch(API + '/files/' + fileId, {{ method: 'DELETE' }})
        .then(function(r) {{ return r.json(); }})
        .then(function(res) {{
            if (res.error) {{ showToast(res.error, true); return; }}
            showToast('파일 삭제됨');
            if (modalEl && taskId) renderFiles(modalEl, taskId);
        }}).catch(function() {{ showToast('삭제 실패', true); }});
}}

// ── 프로젝트 파일 ──

function renderProjectFiles(modalEl, projectId) {{
    var list = modalEl.querySelector('.file-list');
    var limit = modalEl.querySelector('.file-limit-info');
    if (!list || !projectId) return;

    fetch(API + '/projects/' + projectId + '/files')
        .then(function(r) {{ return r.json(); }})
        .then(function(files) {{
            var totalSize = 0;
            list.innerHTML = '';
            for (var i = 0; i < files.length; i++) {{
                var f = files[i];
                totalSize += f.file_size;
                var sizeStr = f.file_size < 1024*1024
                    ? (f.file_size / 1024).toFixed(1) + 'KB'
                    : (f.file_size / 1024 / 1024).toFixed(1) + 'MB';
                var icon = '📄';
                var ext = (f.original_name || '').split('.').pop().toLowerCase();
                if (['png','jpg','jpeg','gif','webp','svg'].indexOf(ext) >= 0) icon = '🖼';
                else if (ext === 'pdf') icon = '📕';
                else if (['xlsx','xls','csv'].indexOf(ext) >= 0) icon = '📊';
                else if (['docx','doc'].indexOf(ext) >= 0) icon = '📝';
                else if (['zip','rar','7z'].indexOf(ext) >= 0) icon = '📦';
                else if (ext === 'hwp') icon = '📋';
                list.innerHTML += '<div class="file-item">' +
                    '<span class="file-icon">' + icon + '</span>' +
                    '<a class="file-name" href="' + API + '/files/' + f.id + '">' + f.original_name + '</a>' +
                    '<span class="file-size">' + sizeStr + '</span>' +
                    '<span class="file-del" onclick="deleteProjectFile(this, \\'' + f.id + '\\')" title="삭제">✕</span>' +
                    '</div>';
            }}
            if (files.length === 0) {{
                list.innerHTML = '<div class="file-empty">첨부된 파일이 없습니다</div>';
            }}
            var limitMB = 200;
            var usedMB = (totalSize / 1024 / 1024).toFixed(1);
            limit.textContent = '용량: ' + usedMB + 'MB / ' + limitMB + 'MB';
        }}).catch(function() {{}});
}}

function uploadProjectFiles(inputEl) {{
    var modalEl = inputEl.closest('.modal');
    if (!modalEl) return;
    var projectId = modalEl.getAttribute('data-project-id');
    if (!projectId) return;

    var files = inputEl.files;
    if (!files || files.length === 0) return;

    var formData = new FormData();
    for (var i = 0; i < files.length; i++) {{
        if (files[i].size > 20 * 1024 * 1024) {{
            showToast(files[i].name + ': 20MB 제한 초과', true);
            inputEl.value = '';
            return;
        }}
        formData.append('file_' + i, files[i]);
    }}

    showToast('업로드 중...');
    fetch(API + '/projects/' + projectId + '/files', {{
        method: 'POST',
        body: formData
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(result) {{
        inputEl.value = '';
        if (result.errors && result.errors.length > 0) {{
            showToast(result.errors.join('\\n'), true);
        }}
        if (result.uploaded && result.uploaded.length > 0) {{
            showToast(result.uploaded.length + '개 파일 업로드 완료');
        }}
        renderProjectFiles(modalEl, projectId);
    }}).catch(function() {{
        showToast('업로드 실패', true);
        inputEl.value = '';
    }});
}}

function deleteProjectFile(el, fileId) {{
    if (!confirm('파일을 삭제하시겠습니까?')) return;
    var modalEl = el.closest('.modal');
    var projectId = modalEl ? modalEl.getAttribute('data-project-id') : null;
    fetch(API + '/files/' + fileId, {{ method: 'DELETE' }})
        .then(function(r) {{ return r.json(); }})
        .then(function(res) {{
            if (res.error) {{ showToast(res.error, true); return; }}
            showToast('파일 삭제됨');
            if (modalEl && projectId) renderProjectFiles(modalEl, projectId);
        }}).catch(function() {{ showToast('삭제 실패', true); }});
}}

// ── 뷰 토글 (칸반 ↔ 업무간트) ──
function switchToView(view) {{
    var kanban = document.getElementById('kanbanView');
    var taskGantt = document.getElementById('taskGanttView');
    var btnKanban = document.getElementById('btnKanban');
    var btnGantt = document.getElementById('btnGantt');

    if (view === 'kanban') {{
        if (kanban) kanban.style.display = '';
        if (taskGantt) taskGantt.style.display = 'none';
        if (btnKanban) btnKanban.classList.add('active');
        if (btnGantt) btnGantt.classList.remove('active');
    }} else {{
        if (kanban) kanban.style.display = 'none';
        if (taskGantt) taskGantt.style.display = '';
        if (btnKanban) btnKanban.classList.remove('active');
        if (btnGantt) btnGantt.classList.add('active');
    }}
}}

// ── 에이전트 보드 ──
var agentOpen = false;

function toggleAgent() {{
    agentOpen = !agentOpen;
    var panel = document.getElementById('agentPanel');
    var fab = document.getElementById('agentFab');
    if (agentOpen) {{
        panel.classList.add('open');
        fab.classList.add('active');
        fab.textContent = '✕';
        document.getElementById('agentInput').focus();
    }} else {{
        panel.classList.remove('open');
        fab.classList.remove('active');
        fab.textContent = '🤖';
    }}
}}

function toggleCreateMenu() {{
    var menu = document.getElementById('createMenu');
    var fab = document.getElementById('createFab');
    menu.classList.toggle('open');
    fab.classList.toggle('active');
}}

function addAgentMsg(text, type) {{
    var msgs = document.getElementById('agentMessages');
    var div = document.createElement('div');
    div.className = 'agent-msg ' + type;
    div.innerHTML = text.replace(/\\n/g, '<br>').replace(/\\*\\*(.+?)\\*\\*/g, '<strong>$1</strong>').replace(/\\*(.+?)\\*/g, '<em>$1</em>');
    msgs.appendChild(div);
    msgs.scrollTop = msgs.scrollHeight;
}}

function sendAgent(text) {{
    var input = document.getElementById('agentInput');
    var msg = text || input.value.trim();
    if (!msg) return;

    if (!text) {{
        input.value = '';
        input.focus();
    }}

    // 패널 열기
    if (!agentOpen) toggleAgent();

    // 사용자 메시지
    addAgentMsg(msg, 'user');

    // 타이핑 표시
    var typing = document.createElement('div');
    typing.className = 'agent-typing';
    typing.textContent = '🤖 입력 중...';
    var msgs = document.getElementById('agentMessages');
    msgs.appendChild(typing);
    msgs.scrollTop = msgs.scrollHeight;

    // API 호출 (180초 타임아웃)
    var controller = new AbortController();
    var timeoutId = setTimeout(function() {{ controller.abort(); }}, 180000);
    fetch(API + '/agent', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ text: msg }}),
        signal: controller.signal
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(data) {{
        clearTimeout(timeoutId);
        msgs.removeChild(typing);
        addAgentMsg(data.message || '처리 완료', 'bot');

        // 등록/완료/삭제는 자동 새로고침
        if (data.type === 'register' || data.type === 'complete' || data.type === 'delete') {{
            setTimeout(function() {{ forceRefresh(); }}, 800);
        }}
    }})
    .catch(function(e) {{
        clearTimeout(timeoutId);
        msgs.removeChild(typing);
        if (e.name === 'AbortError') {{
            addAgentMsg('⏰ 요청 시간 초과 (180초)\\n잠시 후 다시 시도해주세요.', 'bot');
        }} else {{
            addAgentMsg('❌ API 서버 연결 실패\\n(' + API + ')', 'bot');
        }}
    }});
}}

function quickRegister() {{
    var input = document.getElementById('agentInput');
    input.value = '업무지시 제목: 담당: 마감: 우선순위:중간 내용: ';
    if (!agentOpen) toggleAgent();
    input.focus();
    input.setSelectionRange(5, 5);
}}

// ── 페이지 로드 시 필터 복원 ──
(function() {{
    // 프로젝트 필터 우선 복원
    var savedProject = sessionStorage.getItem('branup_project');
    if (savedProject) {{
        currentProjectId = savedProject;
        document.querySelectorAll('.filter-btn.proj').forEach(function(btn) {{
            btn.classList.remove('active');
            if (btn.getAttribute('onclick').indexOf("'" + savedProject + "'") !== -1) {{
                btn.classList.add('active');
            }}
        }});
        document.querySelectorAll('.card').forEach(function(card) {{
            var tid = card.getAttribute('data-task-id');
            var task = TASKS_DATA[tid];
            if (task && task.project_id === savedProject) {{
                card.classList.remove('hidden');
            }} else {{
                card.classList.add('hidden');
            }}
        }});
        updateCounts();
        return;  // 프로젝트 선택 중이면 assignee 필터 무시
    }}

    // 프로젝트 전체일 때만 assignee 필터 복원
    var saved = sessionStorage.getItem('branup_filter');
    if (saved && saved !== 'ALL') {{
        document.querySelectorAll('.filter-btn').forEach(function(btn) {{
            btn.classList.remove('active');
            if (btn.textContent.trim() === saved) {{
                btn.classList.add('active');
            }}
        }});
        document.querySelectorAll('.card').forEach(function(card) {{
            if (saved === '긴급') {{
                var p = card.getAttribute('data-priority');
                if (p === '긴급') {{
                    card.classList.remove('hidden');
                }} else {{
                    card.classList.add('hidden');
                }}
            }} else {{
                card.classList.toggle('hidden', !cardMatchesPerson(card, saved));
            }}
        }});
        updateCounts();
    }}
}})();

// ── 검색어 복원 (필터 복원 후, 그 위에 검색 적용) ──
(function() {{
    var sq = sessionStorage.getItem('branup_search');
    if (!sq) return;
    var inp = document.getElementById('searchInput');
    if (inp) {{ inp.value = sq; runSearch(); }}
}})();

// ── 카테고리 필터 복원 (저장/완료/드랍존 등 작업 후 새로고침돼도 유지) ──
(function() {{
    var cat = sessionStorage.getItem('branup_category');
    if (!cat) return;
    currentCategory = null;   // filterCategory 의 토글 로직에 걸리지 않도록 초기화
    filterCategory(cat);
}})();

// ── 프로젝트 모달 ──
// 프로젝트를 고칠 수 있나 — 관리자(대문 ADMIN)이거나 프로젝트 담당자(정확히 같은 이름).
// 서버의 permit.can_edit_project 와 같은 규칙. ME 를 아직 모르면 막지 않는다(서버가 막는다).
function canEditProject(proj) {{
    if (!ME) return true;
    if (ME.admin) return true;
    if (!ME.watcher_name) return false;
    return String(proj.assignees || '').split(',').map(function(s) {{ return s.trim(); }})
        .indexOf(ME.watcher_name) !== -1;
}}

function openProjectModal(projectId) {{
    var modalEl = document.createElement('div');
    modalEl.className = 'modal project-modal wide';
    modalEl.style.zIndex = MODAL_Z_BASE + modalStack.length * 10 + 100;
    modalEl.onclick = function(e) {{ e.stopPropagation(); }};

    var proj = projectId ? (PROJECTS_DATA[projectId] || {{}}) : {{}};
    var isEdit = !!projectId;
    var title = proj.title || '';
    var desc = proj.description || '';
    var status = proj.status || '계획';
    var sd = proj.start_date ? proj.start_date.slice(0,10) : '';
    var ed = proj.expected_end_date ? proj.expected_end_date.slice(0,10) : '';
    var assignees = proj.assignees || '';

    var statusOpts = ['계획','진행','완료','지연','보류'].map(function(s) {{
        return '<option value="' + s + '"' + (status === s ? ' selected' : '') + '>' + s + '</option>';
    }}).join('');

    modalEl.innerHTML =
        '<div class="modal-header">' +
        '<h2 class="modal-title">' + (isEdit ? '프로젝트 상세' : '새 프로젝트') + '</h2>' +
        (isEdit ? '<button class="modal-share" title="링크 복사" onclick="copyShareLink(this)">🔗</button>' : '') +
        '<button class="modal-close" onclick="closeModal(this.parentElement.parentElement)">&times;</button>' +
        '</div>' +
        '<div class="modal-body">' +
        '<label>제목</label><input type="text" class="proj-title" value="' + title + '" placeholder="프로젝트명">' +
        '<label>설명</label><textarea class="proj-desc" rows="3" placeholder="프로젝트 설명..." oninput="autoGrowField(this)">' + desc + '</textarea>' +
        '<label>상태</label><select class="proj-status">' + statusOpts + '</select>' +
        '<label>시작일</label><input type="date" class="proj-start" value="' + sd + '">' +
        '<label>예상 종료일</label><input type="date" class="proj-end" value="' + ed + '">' +
        '<label>담당자</label><input type="text" class="proj-assignees" value="' + assignees + '" placeholder="쉼표로 구분">' +
        '<div class="modal-field file-section" style="margin-top:12px">' +
        '<label>📎 첨부파일</label>' +
        '<div class="file-dropzone" onclick="this.querySelector(\\'input\\').click()" ondragover="event.preventDefault();this.classList.add(\\'dragover\\')" ondragleave="this.classList.remove(\\'dragover\\')" ondrop="event.preventDefault();this.classList.remove(\\'dragover\\');var inp=this.querySelector(\\'input\\');inp.files=event.dataTransfer.files;inp.onchange()">' +
        '<span>클릭 또는 드래그로 파일 추가</span>' +
        '<input type="file" class="file-input" multiple onchange="uploadProjectFiles(this)" style="display:none">' +
        '</div>' +
        '<div class="file-list"></div>' +
        '<div class="file-limit-info"></div>' +
        '</div>' +
        (isEdit ? '<div style="margin-top:12px"><button onclick="addProjectTaskFromModal(this)" style="padding:8px 16px;background:#1f6feb;color:#fff;border:none;border-radius:6px;font-size:13px;font-weight:600;cursor:pointer;width:100%">➕ 하위 업무 추가</button></div>' : '') +
        '<div class="btn-row">' +
        '<button class="btn-primary" onclick="saveProjectFromModal(this)">💾 ' + (isEdit ? '저장' : '생성') + '</button>' +
        (isEdit && status !== '완료' && status !== '보류' ? '<button class="btn-complete" onclick="completeProjectFromModal(this)">✅ 완료처리</button>' : '') +
        (isEdit && status === '완료' ? '<button class="btn-uncomplete" onclick="uncompleteProjectFromModal(this)">↩ 완료취소</button>' : '') +
        (isEdit && status !== '완료' && status !== '보류' ? '<button class="btn-dropzone" onclick="dropzoneProjectFromModal(this)">📥 드랍존</button>' : '') +
        (isEdit && status === '보류' ? '<button class="btn-dropzone" onclick="undropzoneProjectFromModal(this)">↩ 드랍존취소</button>' : '') +
        (isEdit ? '<button class="btn-danger" onclick="deleteProjectFromModal(this)">🗑 삭제</button>' : '') +
        '<button class="btn-cancel" style="background:#1c1f2a;color:#8b949e" onclick="closeModal(this.closest(&apos;.modal&apos;))">취소</button>' +
        '</div></div>';

    modalEl.setAttribute('data-project-id', projectId || '');

    document.getElementById('modalOverlay').appendChild(modalEl);
    document.getElementById('modalOverlay').classList.add('active');
    modalStack.push({{ taskId: null, el: modalEl }});

    autoGrowField(modalEl.querySelector('.proj-desc'));
    if (isEdit) {{
        renderProjectFiles(modalEl, projectId);
        if (!canEditProject(proj)) {{
            // 보기만 — 하위 업무 추가는 누구나 된다(업무 등록과 같다)
            modalEl.classList.add('ro');
            modalEl.querySelectorAll('.proj-title, .proj-desc, .proj-status, .proj-start, .proj-end, .proj-assignees')
                .forEach(function(el) {{ el.disabled = true; }});
            modalEl.querySelectorAll('.btn-row .btn-primary, .btn-row .btn-complete, .btn-row .btn-uncomplete, ' +
                                     '.btn-row .btn-dropzone, .btn-row .btn-danger')
                .forEach(function(el) {{ el.style.display = 'none'; }});
        }}
    }}
}}

function saveProject(projectId, modalEl) {{
    var data = {{
        title: modalEl.querySelector('.proj-title').value.trim(),
        description: modalEl.querySelector('.proj-desc').value.trim(),
        status: modalEl.querySelector('.proj-status').value,
        start_date: modalEl.querySelector('.proj-start').value || null,
        expected_end_date: modalEl.querySelector('.proj-end').value || null,
        assignees: modalEl.querySelector('.proj-assignees').value.trim()
    }};
    if (!data.title) {{ showToast('제목은 필수입니다', true); return; }}

    var method = projectId ? 'PATCH' : 'POST';
    var url = projectId ? (API + '/projects/' + projectId) : (API + '/projects');

    fetch(url, {{
        method: method, headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(data)
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(result) {{
        if (result.error) {{ showToast('오류: ' + result.error, true); return; }}
        showToast(projectId ? '프로젝트 저장 완료!' : '프로젝트 생성 완료!');
        // 직원 필터 상태 저장 + 프로젝트 전체 전환
        var ab = document.querySelector('.filter-btn:not(.proj).active');
        if (ab) sessionStorage.setItem('branup_filter', ab.textContent.trim());
        filterByProject(null);
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function saveProjectFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var projectId = modalEl.getAttribute('data-project-id') || '';
    saveProject(projectId, modalEl);
}}

function deleteProject(projectId, modalEl) {{
    if (!confirm('프로젝트를 삭제하시겠습니까?\\n하위 업무는 프로젝트에서 해제됩니다.')) return;
    fetch(API + '/projects/' + projectId, {{ method: 'DELETE' }})
    .then(function(r) {{ return r.json(); }})
    .then(function(result) {{
        if (result.error) {{ showToast('삭제 실패: ' + result.error, true); return; }}
        showToast('프로젝트 삭제 완료!');
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function deleteProjectFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var projectId = modalEl.getAttribute('data-project-id');
    if (!projectId) {{ showToast('프로젝트 ID 없음', true); return; }}
    deleteProject(projectId, modalEl);
}}

function addProjectTask(projectId, modalEl) {{
    var title = prompt('업무 제목을 입력하세요:');
    if (!title || !title.trim()) return;
    fetch(API + '/projects/' + projectId + '/tasks', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ title: title.trim() }})
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(result) {{
        if (result.error) {{ showToast('추가 실패: ' + result.error, true); return; }}
        showToast('업무 추가 완료! #' + result.display_num);
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

function addProjectTaskFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var projectId = modalEl.getAttribute('data-project-id');
    if (!projectId) {{ showToast('프로젝트 ID 없음', true); return; }}
    addProjectTask(projectId, modalEl);
}}

// ── 프로젝트 완료처리 / 완료취소 ──
function completeProjectFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var pid = modalEl.getAttribute('data-project-id');
    if (!pid || !confirm('이 프로젝트를 완료 처리하시겠습니까?')) return;
    patchProjectStatus(pid, '완료', modalEl, '완료 처리되었습니다!');
}}

function uncompleteProjectFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var pid = modalEl.getAttribute('data-project-id');
    if (!pid || !confirm('완료를 취소하고 진행중으로 되돌리시겠습니까?')) return;
    patchProjectStatus(pid, '진행', modalEl, '완료가 취소되었습니다!');
}}

function patchProjectStatus(pid, status, modalEl, okMsg) {{
    // 누가 할 수 있는지는 서버가 정한다 — 프로젝트 담당자와 관리자(대문 ADMIN).
    // 전에는 상단 필터 단추 글자를 이름 목록과 견줬다 — 아무나 그 단추를 누를 수 있었다.
    var editor = ((document.querySelector('.filter-btn:not(.proj):not(.urgent).active') || {{}}).textContent || '').trim();
    fetch(API + '/projects/' + pid, {{
        method: 'PATCH', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ status: status }})
    }})
    .then(function(r) {{ return r.json(); }})
    .then(function(res) {{
        if (res.error) {{ showToast('오류: ' + res.error, true); return; }}
        // 완료처리 후 새로고침해도 본인(이상원/이향석) 필터 선택이 유지되도록 보존
        try {{ sessionStorage.setItem('branup_filter', editor); }} catch(e) {{}}
        showToast(okMsg);
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

// ── 프로젝트 드랍존 / 드랍존취소 (업무 드랍존과 동일: 상태변경 권한 제한 없이 누구나) ──
function dropzoneProjectFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var pid = modalEl.getAttribute('data-project-id');
    if (!pid || !confirm('이 프로젝트를 드랍존으로 보내시겠습니까?')) return;
    patchProjectDropzone(pid, 'dropzone', modalEl, '드랍존으로 보냈습니다!');
}}

function undropzoneProjectFromModal(btn) {{
    var modalEl = btn.closest('.modal');
    var pid = modalEl.getAttribute('data-project-id');
    if (!pid || !confirm('드랍존에서 해제하고 진행중으로 되돌리시겠습니까?')) return;
    patchProjectDropzone(pid, 'undropzone', modalEl, '드랍존에서 해제되었습니다!');
}}

function patchProjectDropzone(pid, action, modalEl, okMsg) {{
    fetch(API + '/projects/' + pid + '/' + action, {{ method: 'POST' }})
    .then(function(r) {{ return r.json(); }})
    .then(function(res) {{
        if (res.error) {{ showToast('오류: ' + res.error, true); return; }}
        showToast(okMsg);
        closeModal(modalEl);
        setTimeout(function() {{ forceRefresh(); }}, 500);
    }})
    .catch(function() {{ showToast('⚠️ API 서버 연결 필요', true); }});
}}

// ── 공유 링크 ──────────────────────────────────────────────
// 상세 팝업의 🔗 를 누르면 "이 팝업을 바로 여는 주소"를 클립보드에 복사한다.
// 주소는 하드코딩하지 않고 현재 페이지에서 만든다 → 운영/테스트/로컬 각자 맞는 링크가 나온다.
function buildShareLink(kind, id) {{
    return window.location.origin + window.location.pathname +
           '?' + kind + '=' + encodeURIComponent(id);
}}

// 운영은 http:// 라서 보안 컨텍스트가 아니고, 그때 navigator.clipboard 는 아예 없다.
// 그것만 쓰면 운영에서 조용히 실패하므로 textarea + execCommand 로 떨어진다.
// 보안 컨텍스트라도 권한이 거부될 수 있으니, 실패하면 같은 폴백으로 한 번 더 받는다.
function writeClipboard(text) {{
    if (window.isSecureContext && window.navigator && navigator.clipboard) {{
        return navigator.clipboard.writeText(text).catch(function() {{
            return legacyCopy(text);
        }});
    }}
    return legacyCopy(text);
}}

function legacyCopy(text) {{
    return new Promise(function(resolve, reject) {{
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ta.setSelectionRange(0, ta.value.length);
        var ok = false;
        try {{ ok = document.execCommand('copy'); }} catch (e) {{ ok = false; }}
        document.body.removeChild(ta);
        if (ok) resolve(); else reject(new Error('execCommand copy 실패'));
    }});
}}

function copyShareLink(btn) {{
    var modalEl = btn.closest('.modal');
    if (!modalEl) return;

    var taskId = modalEl.getAttribute('data-task-id');
    var projectId = modalEl.getAttribute('data-project-id');
    var link, label;
    if (taskId) {{
        link = buildShareLink('task', taskId); label = '업무';
    }} else if (projectId) {{
        link = buildShareLink('project', projectId); label = '프로젝트';
    }} else {{
        return;
    }}

    writeClipboard(link).then(function() {{
        btn.classList.add('copied');
        btn.textContent = '✅';
        showToast('🔗 ' + label + ' 링크를 복사했습니다');
        setTimeout(function() {{
            btn.classList.remove('copied');
            btn.textContent = '🔗';
        }}, 1500);
    }}).catch(function() {{
        window.prompt('자동 복사가 안 됩니다. 아래 주소를 복사하세요 (Ctrl+C)', link);
    }});
}}

// ── 링크로 들어온 경우 해당 상세를 자동으로 연다 ──
// 'constructor' 같은 프로토타입 키가 데이터인 척하지 않도록 직접 가진 키만 본다.
function hasOwn(obj, key) {{
    return Object.prototype.hasOwnProperty.call(obj, key);
}}

// 스냅샷에 없는 업무는 API로 확인한다. API 주소는 페이지 로드 직후 자동탐지로
// 바뀔 수 있어서, 첫 시도가 실패하면 잠시 뒤 한 번만 더 해본다.
function openTaskFromApi(taskId, canRetry) {{
    function retryOrFail(msg) {{
        if (canRetry) {{
            setTimeout(function() {{ openTaskFromApi(taskId, false); }}, 1500);
        }} else {{
            showToast(msg, true);
        }}
    }}
    fetch(API + '/tasks/' + encodeURIComponent(taskId))
        .then(function(r) {{ return r.json(); }})
        .then(function(task) {{
            if (task && !task.error) openModal(taskId);
            else retryOrFail('링크의 업무를 찾을 수 없습니다 (#' + taskId + ')');
        }})
        .catch(function() {{ retryOrFail('링크의 업무를 열지 못했습니다 (API 연결 실패)'); }});
}}

function openFromLink() {{
    var params = new URLSearchParams(window.location.search);
    var taskId = params.get('task');
    var projectId = params.get('project');
    if (!taskId && !projectId) return;

    // 주소에서 지운다. forceRefresh() 가 현재 주소를 그대로 들고 다시 열기 때문에,
    // 남겨두면 저장·완료할 때마다 이 팝업이 멋대로 다시 뜬다.
    // 복사 링크는 주소가 아니라 origin+pathname 으로 만들므로 영향이 없다.
    if (window.history && window.history.replaceState) {{
        window.history.replaceState(null, '', window.location.pathname);
    }}

    if (taskId) {{
        if (hasOwn(TASKS_DATA, taskId)) openModal(taskId);
        else openTaskFromApi(taskId, true);
        return;
    }}

    if (hasOwn(PROJECTS_DATA, projectId)) openProjectModal(projectId);
    else showToast('링크의 프로젝트를 찾을 수 없습니다', true);
}}
window.addEventListener('load', openFromLink);
// 포털에 "누가 보고 있나" 를 묻는다. 실패해도 화면은 그대로 돈다.
window.addEventListener('load', askWhoami);
</script>
<!--
  브랜업 포털로 돌아가는 홈 단추. (portal/docs/홈버튼.md)

  조각은 포털 저장소에 있고 여섯 앱이 그 하나를 함께 쓴다. 모양이나 자리를
  바꿀 일이 생기면 포털만 고치면 여기도 함께 바뀐다 - 그래서 여기에는 복붙한
  코드를 두지 않는다.

  전에는 개별 서비스에 들어오면 포털로 돌아갈 길이 뒤로가기뿐이었다.
-->
<script src="https://toffer.co.kr/branup/portal/home.js" async></script>
</body>
</html>"""
    return html


if __name__ == "__main__":
    html = render()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(html, encoding="utf-8")
    # 웹 서빙용 index.html도 함께 생성
    index_path = WEB_DIR / "index.html"
    index_path.write_text(html, encoding="utf-8")
    # 콘솔 인코딩(cp949 등)이 이모지를 못 찍어도 종료코드가 0이 되도록 보호
    # (update.ps1/update-test.ps1 이 $LASTEXITCODE 로 빌드 성공을 판정하므로 중요)
    try:
        print(f"✅ HTML 대시보드 생성 완료: {OUTPUT_PATH}")
        print(f"   웹 서빙: {index_path}")
    except UnicodeEncodeError:
        print("HTML dashboard generated:", OUTPUT_PATH)
        print("  web serving:", index_path)
