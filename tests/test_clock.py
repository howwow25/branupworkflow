"""기록 시각이 **늘 앞의 기록보다 뒤**인가 — 시계가 거친 서버에서도.

2026-12-06 서버에서 배포하다 시험 둘이 깨졌다(개발 PC 에서는 통과).

    test_since_는_그_뒤에_쌓인_것만_준다     이어서 만든 업무의 기록이 빠짐
    test_완료와_완료_취소가_남는다           「완료」 가 「등록」 보다 앞에 나옴

윈도 서버의 시계는 **약 15.6ms 마다** 바뀐다. 그 안에 쌓인 기록은 같은 시각을
받는다. 개발 PC 는 크롬 같은 프로그램이 시계를 1ms 로 당겨 두어 드러나지 않았다.

같은 시각이면 둘이 망가진다.

1. **순서** — `ORDER BY created_at, id` 인데 id 가 무작위라 뒤섞인다.
2. **포털 알림이 빠진다** — 포털은 「마지막으로 본 시각 **보다 뒤**」 를 읽어
   간다(`events_since`). 같은 시각에 쌓인 다음 기록은 영영 안 읽힌다. 업무를
   만들자마자 담당자를 바꾸면 그 알림이 안 간다 — 시험만의 문제가 아니다.

그래서 `now_iso()` 가 **같은 프로세스 안에서는** 앞 값보다 늘 뒤를 준다. 이
시험은 시계를 한 값에 얼려 서버보다 나쁜 경우를 만든다.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402

FROZEN = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone(timedelta(hours=9)))


@pytest.fixture()
def frozen(monkeypatch):
    """시계가 움직이지 않는다 — 거친 시계의 한 틱 안에서 일어나는 일."""
    monkeypatch.setattr(db, "_clock", lambda: FROZEN)
    monkeypatch.setattr(db, "_last_ts", None)


@pytest.fixture()
def room():
    return db.upsert_room("clock-room", "web", "시계 시험")


def test_시계가_멈춰도_시각이_겹치지_않는다(frozen):
    got = [db.now_iso() for _ in range(5)]
    assert len(set(got)) == 5
    assert got == sorted(got), "글자 순서가 시간 순서와 같아야 한다 — DB 가 글자로 정렬한다"


def test_시계가_뒤로_가도_앞서지_않는다(monkeypatch):
    """서버 시계를 맞추면(NTP) 잠깐 뒤로 갈 수 있다. 그래도 순서는 지킨다."""
    monkeypatch.setattr(db, "_last_ts", None)
    monkeypatch.setattr(db, "_clock", lambda: FROZEN)
    a = db.now_iso()
    monkeypatch.setattr(db, "_clock", lambda: FROZEN - timedelta(seconds=2))
    assert db.now_iso() > a


def test_같은_틱에_쌓인_기록도_포털이_읽어_간다(frozen, room):
    a = db.create_task(room["id"], title="먼저", actor="전대박")
    mark = db.get_task_events(a["id"])[0]["created_at"]
    b = db.create_task(room["id"], title="나중", actor="전대박")
    assert b["id"] in {e["task_id"] for e in db.events_since(mark)}


def test_같은_틱에_쌓인_기록도_순서가_맞다(frozen, room):
    t = db.create_task(room["id"], title="완료할 것")
    db.update_task(t["id"], status="완료", closed_at=db.now_iso())
    db.update_task(t["id"], status="진행중", closed_at=None)
    kinds = [e["event_type"] for e in db.get_task_events(t["id"])]
    assert kinds == ["등록", "완료", "완료 취소"]


def test_소수점_자리가_늘_같다():
    """`isoformat()` 은 마이크로초가 0 이면 소수점을 통째로 뺀다. 그러면 같은 초의
    두 값을 글자로 견줄 때 자리가 어긋난다. 늘 여섯 자리로 쓴다."""
    s = db.now_iso()
    assert len(s.split("T")[1].split("+")[0]) == len("10:00:00.000000")
