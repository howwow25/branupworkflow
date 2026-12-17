"""누가 고치나 — 순수 함수.

## 왜 (2026-12-17)

일반 직원이 남의 업무를 고치고 지울 수 있었다. 관리자가 아니면 **남의 것은
보기만** 한다 (portal `docs/접근권한_설계.md`, 사용자 결정 2026-12-17).

| 사람 | 할 수 있는 것 |
|---|---|
| 관리자 (대문 `ADMIN`) | 전부 |
| 담당자에 내 이름 / 내가 등록해 지시한 업무 | 고치기 전부 |
| 담당자 `모두` 인 업무 | 진행·완료만 |
| 담당자 `미정` 인 업무 | 내 이름으로 가져가기만 |
| 프로젝트 | 그 프로젝트 담당자와 관리자만 |
| 방 등록·에이전트(텔레그램 중계) | 관리자만 |

## 「내 이름」

대문의 짝 표가 주는 **이 앱의 담당자 이름**(`Principal.watcher_name`)이다. 대문
이름과 다르게 적힐 수 있다. **짝이 없으면 아무 업무도 내 것이 아니다** — 대문
이름으로 대신 맞춰 보면 이름만 같은 다른 사람이 고친다. 관리자는 짝이 없어도 된다.

담당자는 **쉼표로 쪼갠 뒤 정확히 같은지** 본다. 부분 문자열로 보면 「최유」가
「최유미」의 업무를 고친다 (portal `CONTEXT.md` 「짝짓기」 경고와 같은 규칙).

## 「관리자」

대문 역할 `ADMIN` 하나다. `roster.MANAGERS` 의 이름 목록과 화면이 보내던
`_editor` 는 권한에 쓰지 않는다 — 이름은 몸통에 아무나 적어 보낼 수 있었다.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from access import Principal

EVERYONE = "모두"
UNASSIGNED = "미정"


def names(value: Optional[str]) -> List[str]:
    """`"이향석, 최유미"` → `["이향석", "최유미"]`."""
    return [n.strip() for n in (value or "").split(",") if n.strip()]


def _mine(p: Principal, value: Optional[str]) -> bool:
    return bool(p.watcher_name) and p.watcher_name in names(value)


def can_edit_task(p: Principal, task: Dict, creator_uid: Optional[int]) -> bool:
    if p.admin:
        return True
    if creator_uid is not None and creator_uid == p.uid:
        return True
    return _mine(p, task.get("assignee"))


def can_progress_task(p: Principal, task: Dict, creator_uid: Optional[int]) -> bool:
    """진행·보고·완료·연기 — 「모두」 업무는 누구나(짝이 있으면)."""
    if can_edit_task(p, task, creator_uid):
        return True
    return bool(p.watcher_name) and EVERYONE in names(task.get("assignee"))


def can_claim(p: Principal, task: Dict, updates: Dict) -> bool:
    """`미정` 업무를 **내 이름으로** 가져가는 것 하나만."""
    if not p.watcher_name or (task.get("assignee") or "").strip() != UNASSIGNED:
        return False
    if set(updates) != {"assignee"}:
        return False
    return str(updates.get("assignee") or "").strip() == p.watcher_name


def can_edit_project(p: Principal, project: Dict) -> bool:
    return p.admin or _mine(p, project.get("assignees"))


def can_manage_rooms(p: Principal) -> bool:
    return p.admin


def can_use_agent(p: Principal) -> bool:
    return p.admin


def can_read_weekly(p: Principal, assignee: str) -> bool:
    if p.admin:
        return True
    return bool(p.watcher_name) and (assignee or "").strip() == p.watcher_name
