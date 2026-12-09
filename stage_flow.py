"""단계 이동 — 시작 · 보고/결정 요청 · 승인 · 반려 · 취소.

```
          시작(담당자)               요청(대상 1명)
  대기 ─────────────────▶ 진행중 ─────────────────▶ 보고/결정
       ◀─────────────────        ◀── 반려(사유) ───┤
        되돌리기                  ◀── 요청 취소 ────┤
                                                    │ 승인(대상)
                                                    ▼
                                                   완료
```

규칙의 출처: docs/superpowers/specs/2026-12-08-watcher2-stages-design.md.

## 칸은 여기서만 쓴다

`stage`·`started_at`·`report_to`·`report_at` 은 `db.update_task` 의 허용 목록에
**넣지 않는다.** 기존 화면의 PATCH 가 이 칸을 건드릴 길을 만들지 않기 위해서다.
반대로 기존 코드가 `status` 만 바꿔도(드랍존·완료 취소) 이 칸은 그대로 남는다 —
그래서 드랍존을 해제하면 원래 단계로 돌아온다.

## 기록

단계가 바뀔 때마다 `task_events` 에 한 줄 남긴다. 이름은 포털 알림의 `NOTIFY` 에
없어서 전환 전까지는 알림이 나가지 않는다.
"""
from __future__ import annotations

import json
import unicodedata
from typing import Dict, Iterable, List, Optional

import db
import roster
from stage import DOING, REPORT, WAITING, stage_of

STARTED = "시작"
UNSTARTED = "시작 취소"
REQUESTED = "보고 요청"
APPROVED = "보고 승인"
REJECTED = "보고 반려"
CANCELLED = "보고 취소"
REOPENED = "완료 취소"


class StageError(ValueError):
    """사람에게 그대로 보여 줄 수 있는 거절 사유."""


def _norm(s: Optional[str]) -> str:
    return unicodedata.normalize("NFC", (s or "").strip())


def _load(task_id: str) -> Dict:
    t = db.get_task_by_id(task_id)
    if not t:
        raise LookupError(task_id)
    return t


def _need(t: Dict, *allowed: str) -> str:
    st = stage_of(t)
    if st not in allowed:
        raise StageError(f"지금 단계({st})에서는 할 수 없습니다")
    return st


@db._writer
def _set(task_id: str, **cols) -> Dict:
    sets = ", ".join(f"{k}=?" for k in cols) + ", updated_at=?"
    with db._db() as conn:
        conn.execute(f"UPDATE tasks SET {sets} WHERE id=?",
                     (*cols.values(), db.now_iso(), task_id))
        conn.commit()
    return _load(task_id)


def _clear_report() -> Dict:
    return {"stage": DOING, "report_to": None, "report_at": None}


def start(task_id: str, *, actor=None) -> Dict:
    t = _load(task_id)
    _need(t, WAITING)
    out = _set(task_id, stage=DOING,
               started_at=t.get("started_at") or db.now_iso())
    db.add_event(task_id, STARTED, {}, by=actor)
    return out


def unstart(task_id: str, *, actor=None) -> Dict:
    """잘못 누른 「시작」을 고친다. 시작 기록(`started_at`)은 지우지 않는다."""
    _need(_load(task_id), DOING)
    out = _set(task_id, stage=WAITING)
    db.add_event(task_id, UNSTARTED, {}, by=actor)
    return out


def _check_target(t: Dict, to: str) -> None:
    if not to:
        raise StageError("보고/결정 대상을 고르세요")
    staff = {_norm(n) for n in roster.ROSTER} - {_norm(n) for n in roster.RESIGNED}
    if to not in staff:
        raise StageError(f"직원 명단에 없는 이름입니다: {to}")
    owners = {_norm(a) for a in (t.get("assignee") or "").split(",")}
    if to in owners:
        raise StageError("담당자 본인은 대상이 될 수 없습니다")


def request_report(task_id: str, to: str, note: str = "", *, actor=None) -> Dict:
    t = _load(task_id)
    _need(t, WAITING, DOING)
    to = _norm(to)
    _check_target(t, to)
    now = db.now_iso()
    out = _set(task_id, stage=REPORT, report_to=to, report_at=now,
               started_at=t.get("started_at") or now)
    db.add_event(task_id, REQUESTED, {"to": to, "note": (note or "").strip()},
                 by=actor)
    return out


def reopen_report(task_id: str, to: str, note: str = "", *, actor=None) -> Dict:
    """완료 → 보고/결정. 완료를 취소하고 같은 자리에서 다시 요청한다.

    대상 검사를 **먼저** 한다 — 틀린 대상이면 완료 그대로 남아야 한다.
    """
    t = _load(task_id)
    if t.get("status") != "완료":
        raise StageError("완료된 업무만 보고/결정으로 되돌릴 수 있습니다")
    to = _norm(to)
    _check_target(t, to)
    db.update_task(task_id, status="진행중", closed_at=None, actor=actor)
    return request_report(task_id, to, note, actor=actor)


def reopen(task_id: str, *, actor=None) -> Dict:
    """완료 → 진행중 (완료 취소).

    대기에서 바로 완료한 업무는 단계가 비어 있어, 완료만 풀면 대기 칸으로
    떨어졌다. 완료 취소는 언제나 진행중 칸으로 돌아온다. 시작일이 없으면 지금.
    """
    t = _load(task_id)
    if t.get("status") != "완료":
        raise StageError("완료된 업무만 진행중으로 되돌릴 수 있습니다")
    db.update_task(task_id, status="진행중", closed_at=None, actor=actor)
    out = _set(task_id, started_at=t.get("started_at") or db.now_iso(),
               **_clear_report())
    db.add_event(task_id, REOPENED, {}, by=actor)
    return out


def approve(task_id: str, note: str = "", *, actor=None) -> Dict:
    """승인 = 완료. 단계는 진행중으로 둔다 — 완료 취소 때 이미 결정된 일이
    다시 대상 앞에 쌓이지 않게."""
    _need(_load(task_id), REPORT)
    db.add_event(task_id, APPROVED, {"note": (note or "").strip()}, by=actor)
    _set(task_id, **_clear_report())
    db.update_task(task_id, status="완료", closed_at=db.now_iso(), actor=actor)
    return _load(task_id)


def reject(task_id: str, reason: str, *, actor=None) -> Dict:
    _need(_load(task_id), REPORT)
    reason = (reason or "").strip()
    if not reason:
        raise StageError("반려 사유를 적어 주세요")
    out = _set(task_id, **_clear_report())
    db.add_event(task_id, REJECTED, {"reason": reason}, by=actor)
    return out


def cancel_report(task_id: str, *, actor=None) -> Dict:
    _need(_load(task_id), REPORT)
    out = _set(task_id, **_clear_report())
    db.add_event(task_id, CANCELLED, {}, by=actor)
    return out


def before_complete(task_id: str, *, actor=None) -> None:
    """완료 버튼(승인이 아닌 길)으로 끝낼 때. 걸려 있던 요청은 취소로 남긴다."""
    t = db.get_task_by_id(task_id)
    if t and stage_of(t) == REPORT:
        _set(task_id, **_clear_report())
        db.add_event(task_id, CANCELLED, {"why": "완료 처리"}, by=actor)


_LOG_KINDS = (STARTED, UNSTARTED, REQUESTED, APPROVED, REJECTED, CANCELLED,
              REOPENED)
_LOG_KEEP = 8


def history(task_ids: Iterable[str]) -> Dict[str, List[Dict]]:
    """업무별 단계 이력 — **최근 것 먼저**, 업무마다 최대 8줄.

    반려 사유·요청 메모는 `task_events` 에만 있다. 화면에 안 보이면 반려된
    사람이 왜 돌아왔는지 모른다. 한 줄은 `{"type", "at"}` 에 있는 것만
    `by`·`to`·`note`·`reason` 을 붙인다. 이력이 없는 업무는 키가 없다.
    """
    ids = [i for i in dict.fromkeys(task_ids) if i]
    if not ids:
        return {}
    marks = ",".join("?" * len(_LOG_KINDS))
    out: Dict[str, List[Dict]] = {}
    with db._db() as conn:
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            rows = conn.execute(
                f"SELECT task_id, event_type, payload, created_at FROM task_events "
                f"WHERE event_type IN ({marks}) AND task_id IN ({','.join('?' * len(chunk))}) "
                f"ORDER BY created_at DESC, rowid DESC",
                (*_LOG_KINDS, *chunk)).fetchall()
            for r in rows:
                lines = out.setdefault(r[0], [])
                if len(lines) >= _LOG_KEEP:
                    continue
                try:
                    body = json.loads(r[2] or "{}")
                except ValueError:
                    body = {}
                line = {"type": r[1], "at": r[3]}
                for k in ("by", "to", "note", "reason"):
                    v = body.get(k) if isinstance(body, dict) else None
                    if isinstance(v, str) and v.strip():
                        line[k] = v.strip()
                lines.append(line)
    return out


def may_decide(task: Dict, actor: Optional[Dict], watcher: Optional[str]) -> bool:
    """이 사람이 승인·반려할 수 있는가 — **대상 본인만.**

    `watcher` 는 포털 짝 표의 업무 앱 이름(`portal_login.watcher_name`). 짝이 있으면
    그것으로만 비교한다 — 포털 이름이 우연히 같아도 짝이 다른 사람이면 아니다.
    짝이 없으면 포털 이름으로. 로그인을 모르면 막는다.
    """
    target = _norm(task.get("report_to"))
    if not actor or not target:
        return False
    who = _norm(watcher) if watcher else _norm(actor.get("name"))
    return who == target
