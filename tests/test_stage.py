"""단계 계산 — 무엇이 어느 칸에 가는가 (docs/superpowers/specs/2026-12-08-watcher2-stages-design.md).

마감일로만 묶으면 진행 중인 일이 「여유」 칸에 묻힌다. 칸은 **단계**로 정하고
마감은 카드의 표시로 남긴다.
"""
from datetime import date

import pytest

import stage

TODAY = date(2026, 12, 8)


def _t(status="진행중", st=None, due=None):
    return {"status": status, "stage": st, "due_at": due}


@pytest.mark.parametrize("task, want", [
    (_t(st=None), "대기"),                  # 기존 코드가 만든 업무 — 칸이 비었다
    (_t(st=""), "대기"),
    (_t(st="이상함"), "대기"),               # 모르는 값은 대기로 — 화면이 터지면 안 된다
    (_t(st="진행중"), "진행중"),
    (_t(st="보고결정"), "보고결정"),
    (_t(status="완료", st="보고결정"), "완료"),
    (_t(status="보류", st="진행중"), "드랍존"),
])
def test_stage_of(task, want):
    assert stage.stage_of(task) == want


@pytest.mark.parametrize("task, column, overdue, delayed, long_delayed", [
    # 대기만 장기지연 섹션으로 빠진다 (D+8 부터)
    (_t(st=None, due="2026-11-30"), "long_delayed", 8, True, True),
    (_t(st=None, due="2026-12-01"), "waiting", 7, True, False),
    # 진행중·보고결정은 오래 끌어도 제 칸에 남는다 — 진행 중인 일이 사라지면 안 된다
    (_t(st="진행중", due="2026-11-08"), "doing", 30, True, True),
    (_t(st="보고결정", due="2026-11-29"), "report", 9, True, True),
    (_t(st="진행중", due=None), "doing", None, False, False),
    (_t(st="진행중", due="2026-12-08T18:00:00"), "doing", 0, False, False),
    (_t(st=None, due="2026-12-10"), "waiting", -2, False, False),
    (_t(st=None, due="엉터리"), "waiting", None, False, False),
    (_t(status="완료", st="진행중", due="2026-01-01"), "done", 341, True, True),
    (_t(status="보류", st=None, due="2026-01-01"), "dropzone", 341, True, True),
])
def test_place(task, column, overdue, delayed, long_delayed):
    p = stage.place(task, TODAY)
    assert (p.column, p.overdue, p.delayed, p.long_delayed) == (
        column, overdue, delayed, long_delayed)


@pytest.mark.parametrize("overdue, want", [
    (None, ("미정", "nodue")),
    (3, ("D+3", "delayed")),
    (0, ("D-DAY", "today")),
    (-3, ("D-3", "urgent")),
    (-7, ("D-7", "soon")),
    (-8, ("D-8", "ok")),
])
def test_due_badge(overdue, want):
    assert stage.due_badge(overdue) == want
