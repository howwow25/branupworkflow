"""누가 고치나 (`permit.py`) — 순수 함수, 그리고 등록한 사람 찾기(`db.task_creator_uid`).

규칙 (portal docs/접근권한_설계.md, 사용자 결정 2026-12-17):
관리자 → 전부. 담당자에 내 이름 / 내가 등록(지시)한 업무 → 고침.
`모두` 업무 → 진행·완료만. `미정` 업무 → 내 이름으로 가져가기만.
프로젝트 → 그 프로젝트 담당자와 관리자만.
"""
import db
import permit
from access import Principal

ADMIN = Principal(uid=1, name="관리자", role="ADMIN", watcher_name=None)
YUMI = Principal(uid=3, name="최유미", role="BRANUP", watcher_name="최유미")
YU = Principal(uid=4, name="최유", role="BRANUP", watcher_name="최유")
NOPAIR = Principal(uid=5, name="짝없음", role="BRANUP", watcher_name=None)


def _t(assignee):
    return {"id": "t", "assignee": assignee}


def test_이름_쪼개기():
    assert permit.names("이향석, 최유미 ,") == ["이향석", "최유미"]
    assert permit.names(None) == []
    assert permit.names("") == []


def test_담당자에_내_이름이_있으면_고친다():
    assert permit.can_edit_task(YUMI, _t("이향석, 최유미"), None) is True


def test_부분_이름은_내_것이_아니다():
    assert permit.can_edit_task(YU, _t("이향석, 최유미"), None) is False


def test_짝이_없으면_아무것도_못_고친다():
    t = _t("짝없음")
    assert permit.can_edit_task(NOPAIR, t, None) is False
    assert permit.can_progress_task(NOPAIR, _t("모두"), None) is False
    assert permit.can_claim(NOPAIR, _t("미정"), {"assignee": "짝없음"}) is False
    assert permit.can_edit_project(NOPAIR, {"assignees": "짝없음"}) is False
    assert permit.can_read_weekly(NOPAIR, "짝없음") is False


def test_짝이_없어도_등록한_사람은_고친다():
    assert permit.can_edit_task(NOPAIR, _t("이향석"), 5) is True


def test_관리자는_짝_없이도_전부():
    assert permit.can_edit_task(ADMIN, _t("이향석"), None) is True
    assert permit.can_edit_project(ADMIN, {"assignees": ""}) is True
    assert permit.can_manage_rooms(ADMIN) and permit.can_use_agent(ADMIN)
    assert permit.can_read_weekly(ADMIN, "아무나") is True


def test_남이_담당이어도_내가_지시했으면_고친다():
    assert permit.can_edit_task(YUMI, _t("이향석"), 3) is True
    assert permit.can_edit_task(YUMI, _t("이향석"), 7) is False


def test_모두_업무는_진행만():
    assert permit.can_edit_task(YUMI, _t("모두"), None) is False
    assert permit.can_progress_task(YUMI, _t("모두"), None) is True
    assert permit.can_progress_task(YUMI, _t("이향석"), None) is False


def test_미정_업무는_내_이름으로_가져가기만():
    t = _t("미정")
    assert permit.can_claim(YUMI, t, {"assignee": "최유미"}) is True
    assert permit.can_claim(YUMI, t, {"assignee": " 최유미 "}) is True
    assert permit.can_claim(YUMI, t, {"assignee": "이향석"}) is False
    assert permit.can_claim(YUMI, t, {"assignee": "최유미", "title": "x"}) is False
    assert permit.can_claim(YUMI, _t("이향석"), {"assignee": "최유미"}) is False
    assert permit.can_edit_task(YUMI, t, None) is False


def test_프로젝트는_그_담당자와_관리자만():
    assert permit.can_edit_project(YUMI, {"assignees": "이향석,최유미"}) is True
    assert permit.can_edit_project(YUMI, {"assignees": "이향석"}) is False
    assert permit.can_edit_project(YUMI, {"assignees": None}) is False


def test_방과_에이전트는_관리자만():
    assert permit.can_manage_rooms(YUMI) is False
    assert permit.can_use_agent(YUMI) is False


def test_주간보고는_본인것만():
    assert permit.can_read_weekly(YUMI, "최유미") is True
    assert permit.can_read_weekly(YUMI, "이향석") is False


# ── 등록한 사람 ──────────────────────────────────────────────

def _room():
    return db.upsert_room("permit-room", "web", "권한 시험")


def test_사람이_등록한_업무는_그_사람():
    t = db.create_task(_room()["id"], title="지시", assignee="이향석",
                       actor={"id": 3, "name": "최유미"})
    assert db.task_creator_uid(t["id"]) == 3


def test_기록이_없으면_None():
    t = db.create_task(_room()["id"], title="모름", assignee="이향석")
    assert db.task_creator_uid(t["id"]) is None


def test_반복_회차는_반복을_등록한_사람():
    room = _room()
    s = db.create_series(room["id"], freq=next(iter(db.FREQS)),
                         anchor_date="2026-12-01", total_count=3, title="반복",
                         assignee="이향석")
    first = db.create_task(room["id"], title="반복 1", assignee="이향석",
                           series_id=s["id"], series_seq=1, auto=True)
    second = db.create_task(room["id"], title="반복 2", assignee="이향석",
                            series_id=s["id"], series_seq=2, auto=True)
    db.add_event(first["id"], "반복 등록", {"assignee": "이향석"},
                 by={"id": 9, "name": "정경원"})
    assert db.task_creator_uid(second["id"]) == 9
    assert db.task_creator_uid(first["id"]) == 9
