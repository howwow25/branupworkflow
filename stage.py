"""업무의 **단계** — 화면이 업무를 어느 칸에 놓는가.

DB 를 모르는 순수 함수다. 업무 dict 와 오늘 날짜만 받는다.

## 왜 단계인가 (2026-12-08)

마감일로만 묶으면(지연 / 미정 / 오늘마감 / D-3 / D-7 / 여유) **누가 지금 무엇을
하고 있는지**가 화면에 없다. 진행 중인 일이 마감이 멀다는 이유로 「여유」 칸에
묻힌다. 칸은 단계로 정하고 마감은 카드의 표시로 남긴다.

## `status` 와 `stage` 는 다른 칸이다

`status` 는 기존 값(`진행중`·`완료`·`보류`) 그대로다. 지금 `진행중` 은 「끝나지
않은 모든 업무」의 기본값이라 「시작함」을 뜻하지 못한다. 단계는 `stage` 칸에
따로 둔다. **비면 대기** — 기존 화면·텔레그램·반복이 만드는 업무는 이 칸을
모르므로 비어서 들어온다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

WAITING, DOING, REPORT = "대기", "진행중", "보고결정"
DONE, DROPZONE = "완료", "드랍존"

#: 마감 경과일이 이 값을 넘으면 장기지연 (D+8 부터). dashboard_html 과 같은 값.
LONG_DELAY_DAYS = 7

_COLUMN = {WAITING: "waiting", DOING: "doing", REPORT: "report",
           DONE: "done", DROPZONE: "dropzone"}


@dataclass(frozen=True)
class Placement:
    column: str                 # waiting · doing · report · long_delayed · done · dropzone
    overdue: Optional[int]      # 마감 경과일. 마감 없음 = None, 안 지났으면 0 이하
    delayed: bool               # 마감이 지났다
    long_delayed: bool          # 마감이 LONG_DELAY_DAYS 를 넘게 지났다


def stage_of(task: dict) -> str:
    status = task.get("status")
    if status == "완료":
        return DONE
    if status == "보류":            # 보류 = 드랍존 (CONTEXT.md)
        return DROPZONE
    st = (task.get("stage") or "").strip()
    return st if st in (DOING, REPORT) else WAITING


def _due(task: dict) -> Optional[date]:
    raw = task.get("due_at")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def place(task: dict, today: date) -> Placement:
    st = stage_of(task)
    due = _due(task)
    overdue = (today - due).days if due else None
    delayed = overdue is not None and overdue > 0
    long_delayed = overdue is not None and overdue > LONG_DELAY_DAYS
    column = _COLUMN[st]
    # 장기지연 섹션으로 빼는 것은 **대기만**이다. 손대고 있는 일은 오래 끌어도
    # 제 칸에 남아야 한다 — 그게 이 화면을 만든 이유다.
    if st == WAITING and long_delayed:
        column = "long_delayed"
    return Placement(column, overdue, delayed, long_delayed)


def due_badge(overdue: Optional[int]) -> tuple[str, str]:
    """카드의 마감 배지 (글자, css). css 이름은 기존 화면의 `badge-*` 와 같다."""
    if overdue is None:
        return "미정", "nodue"
    if overdue > 0:
        return f"D+{overdue}", "delayed"
    if overdue == 0:
        return "D-DAY", "today"
    left = -overdue
    if left <= 3:
        return f"D-{left}", "urgent"
    if left <= 7:
        return f"D-{left}", "soon"
    return f"D-{left}", "ok"
