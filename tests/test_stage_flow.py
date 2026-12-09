"""단계 이동 — 대기 → 진행중 → 보고/결정 → 완료 (stage_flow.py).

규칙은 스펙 「단계가 바뀌는 길」 그대로다. 기존 코드(드랍존·완료 취소)가
`status` 만 바꿔도 `stage` 가 남아야 한다 — 두 서비스가 같은 DB 를 쓴다.
"""
import sqlite3

import pytest

import db
import stage
import stage_flow
from stage_flow import StageError

ME = {"id": 7, "name": "이향석"}
BOSS = "정경원"


@pytest.fixture()
def task():
    room = db.upsert_room("stage-room", "web", "단계 시험")
    return db.create_task(room["id"], title="단계 업무", assignee="이향석",
                          due_at="2026-12-20")


def _row(t):
    return db.get_task_by_id(t["id"])


def _kinds(t):
    return [e["event_type"] for e in db.get_task_events(t["id"])]


def _last(t, kind):
    rows = [e for e in db.get_task_events(t["id"]) if e["event_type"] == kind]
    assert rows, f"「{kind}」 기록이 없다"
    return rows[-1]["payload"]


# ── 칸 ──────────────────────────────────────────────

def test_옛_표에_칸이_없으면_더한다(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT)")
    conn.commit()
    db._ensure_stage_columns(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    assert {"stage", "started_at", "report_to", "report_at"} <= cols
    db._ensure_stage_columns(conn)      # 두 번 불러도 괜찮다
    conn.close()


def test_실제_디비에도_칸이_있다(task):
    assert {"stage", "started_at", "report_to", "report_at"} <= set(_row(task))


def test_새_업무는_대기(task):
    assert stage.stage_of(_row(task)) == "대기"


# ── 시작 ─────────────────────────────────────────────

def test_시작(task):
    out = stage_flow.start(task["id"], actor=ME)
    assert out["stage"] == "진행중" and out["started_at"]
    assert "시작" in _kinds(task)
    assert _last(task, "시작").get("by") == ME["name"]
    with pytest.raises(StageError):
        stage_flow.start(task["id"])


def test_대기로_되돌려도_시작일은_남는다(task):
    first = stage_flow.start(task["id"])["started_at"]
    out = stage_flow.unstart(task["id"])
    assert out["stage"] == "대기" and out["started_at"] == first
    assert "시작 취소" in _kinds(task)
    with pytest.raises(StageError):
        stage_flow.unstart(task["id"])


def test_없는_업무():
    with pytest.raises(LookupError):
        stage_flow.start("없는-id")


# ── 보고/결정 요청 ─────────────────────────────────────

def test_요청(task):
    stage_flow.start(task["id"])
    out = stage_flow.request_report(task["id"], " 정경원 ", "단가 봐 주세요")
    assert out["stage"] == "보고결정"
    assert out["report_to"] == BOSS and out["report_at"]
    p = _last(task, "보고 요청")
    assert p["to"] == BOSS and p["note"] == "단가 봐 주세요"


def test_대기에서_요청하면_시작도_기록된다(task):
    out = stage_flow.request_report(task["id"], BOSS)
    assert out["stage"] == "보고결정" and out["started_at"]


@pytest.mark.parametrize("to", ["", "   ", "이향석", "없는사람", "김봉재", "모두"])
def test_대상이_틀리면_거절(task, to):
    with pytest.raises(StageError):
        stage_flow.request_report(task["id"], to)
    assert stage.stage_of(_row(task)) == "대기"


# ── 승인·반려·취소 ─────────────────────────────────────

def test_승인하면_완료(task):
    stage_flow.request_report(task["id"], BOSS)
    out = stage_flow.approve(task["id"], "좋습니다", actor={"id": 1, "name": BOSS})
    assert out["status"] == "완료" and out["closed_at"]
    assert out["stage"] == "진행중" and out["report_to"] is None
    assert _last(task, "보고 승인")["note"] == "좋습니다"
    assert "완료" in _kinds(task)


def test_반려는_사유가_있어야(task):
    stage_flow.request_report(task["id"], BOSS)
    with pytest.raises(StageError):
        stage_flow.reject(task["id"], "  ")
    out = stage_flow.reject(task["id"], "다시")
    assert out["stage"] == "진행중" and out["report_to"] is None
    assert _last(task, "보고 반려")["reason"] == "다시"


def test_요청_취소(task):
    stage_flow.request_report(task["id"], BOSS)
    out = stage_flow.cancel_report(task["id"])
    assert out["stage"] == "진행중" and out["report_to"] is None
    assert "보고 취소" in _kinds(task)


def test_보고결정이_아니면_승인할_수_없다(task):
    for fn in (stage_flow.approve, stage_flow.cancel_report):
        with pytest.raises(StageError):
            fn(task["id"])
    with pytest.raises(StageError):
        stage_flow.reject(task["id"], "사유")


def test_완료_전에_요청을_정리한다(task):
    stage_flow.request_report(task["id"], BOSS)
    stage_flow.before_complete(task["id"])
    row = _row(task)
    assert row["stage"] == "진행중" and row["report_to"] is None
    assert "보고 취소" in _kinds(task)


def test_보고결정이_아니면_완료_전_정리는_아무것도_안_한다(task):
    stage_flow.start(task["id"])
    before = _kinds(task)
    stage_flow.before_complete(task["id"])
    assert _kinds(task) == before


# ── 드랍존·완료와 기존 코드 ─────────────────────────────

def test_드랍존_업무는_시작할_수_없다(task):
    db.update_task(task["id"], status="보류")
    with pytest.raises(StageError):
        stage_flow.start(task["id"])
    with pytest.raises(StageError):
        stage_flow.request_report(task["id"], BOSS)


def test_기존_길로_드랍존을_오가도_단계가_남는다(task):
    stage_flow.request_report(task["id"], BOSS)
    db.update_task(task["id"], status="보류")
    db.update_task(task["id"], status="진행중")
    row = _row(task)
    assert row["stage"] == "보고결정" and row["report_to"] == BOSS


# ── 승인·반려는 대상 본인만 ─────────────────────────────

@pytest.mark.parametrize("report_to, actor, watcher, ok", [
    ("정경원", {"id": 1, "name": "정경원"}, "정경원", True),       # 짝 이름이 대상
    ("정경원", {"id": 1, "name": "대표님"}, "정경원", True),       # 포털 이름이 달라도 짝이 맞으면
    ("정경원", {"id": 1, "name": "정경원"}, "최유미", False),      # 짝이 다른 사람이면 포털 이름이 같아도 아니다
    ("정경원", {"id": 1, "name": "정경원"}, None, True),           # 짝이 없으면 포털 이름으로
    ("정경원", {"id": 1, "name": "최유미"}, None, False),
    ("정경원", None, "정경원", False),                             # 로그인을 모르면 막는다
    (None, {"id": 1, "name": "정경원"}, "정경원", False),          # 대상이 없다
])
def test_may_decide(report_to, actor, watcher, ok):
    assert stage_flow.may_decide({"report_to": report_to}, actor, watcher) is ok


def test_단계_이력(task_factory=None):
    room = db.upsert_room("stage-log-room", "web", "이력")
    t = db.create_task(room["id"], title="이력 업무", assignee="이향석")
    stage_flow.start(t["id"])
    stage_flow.request_report(t["id"], "정경원", "메모")
    stage_flow.reject(t["id"], "다시", actor={"id": 1, "name": "정경원"})
    logs = stage_flow.history([t["id"]])
    kinds = [e["type"] for e in logs[t["id"]]]
    assert kinds == ["보고 반려", "보고 요청", "시작"]
    assert logs[t["id"]][0] == {"type": "보고 반려", "at": logs[t["id"]][0]["at"],
                                "by": "정경원", "reason": "다시"}
    # 업무 생성·수정 같은 단계 밖 기록은 섞이지 않는다
    assert stage_flow.history(["없는-id"]) == {}


def _done_task(title):
    room = db.upsert_room("reopen-room", "web", "되돌리기")
    t = db.create_task(room["id"], title=title, assignee="이향석")
    stage_flow.start(t["id"])
    stage_flow.request_report(t["id"], "정경원")
    stage_flow.approve(t["id"], actor={"id": 1, "name": "정경원"})
    return t["id"]


def test_완료에서_보고결정으로_되돌린다():
    tid = _done_task("되돌릴 업무")
    assert db.get_task_by_id(tid)["status"] == "완료"
    out = stage_flow.reopen_report(tid, "정경원", "다시 봐 주세요")
    assert out["status"] == "진행중" and out["closed_at"] is None
    assert out["stage"] == "보고결정" and out["report_to"] == "정경원"
    assert stage_flow.history([tid])[tid][0]["type"] == "보고 요청"


def test_완료가_아니면_되돌릴_수_없다():
    room = db.upsert_room("reopen-room", "web", "되돌리기")
    t = db.create_task(room["id"], title="진행 업무", assignee="이향석")
    with pytest.raises(stage_flow.StageError):
        stage_flow.reopen_report(t["id"], "정경원")


def test_되돌릴_때도_대상_규칙():
    tid = _done_task("대상 규칙")
    with pytest.raises(stage_flow.StageError):
        stage_flow.reopen_report(tid, "이향석")      # 담당자 본인
    with pytest.raises(stage_flow.StageError):
        stage_flow.reopen_report(tid, "")
    assert db.get_task_by_id(tid)["status"] == "완료"   # 실패하면 완료 그대로


# ── 완료 → 진행중 (완료 취소) ───────────────────────────────
# 대기에서 바로 완료한 업무는 단계가 비어 있어, 완료만 풀면 대기 칸으로 떨어졌다.
# 완료 취소는 언제나 진행중 칸으로 돌아온다.

def test_완료를_진행중으로_되돌린다():
    tid = _done_task("승인된 업무")
    out = stage_flow.reopen(tid, actor={"id": 7, "name": "이향석"})
    assert out["status"] == "진행중" and out["closed_at"] is None
    assert stage.stage_of(out) == stage.DOING
    assert out["report_to"] is None
    assert stage_flow.history([tid])[tid][0]["type"] == "완료 취소"


def test_대기에서_바로_완료한_것도_진행중으로():
    room = db.upsert_room("reopen-room", "web", "되돌리기")
    t = db.create_task(room["id"], title="바로 끝낸 업무", assignee="이향석")
    db.update_task(t["id"], status="완료", closed_at=db.now_iso())
    out = stage_flow.reopen(t["id"])
    assert stage.stage_of(out) == stage.DOING
    assert out["started_at"]          # 시작일이 없으면 지금으로 채운다


def test_완료가_아니면_완료_취소할_수_없다(task):
    with pytest.raises(StageError):
        stage_flow.reopen(task["id"])
