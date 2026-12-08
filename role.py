"""이 인스턴스가 무엇인가 — 기존 서비스(primary) 또는 watcher2(secondary).

## 왜 (2026-12-08)

watcher2 는 기존 업무 대시보드와 **같은 업무 DB** 를 쓰는 두 번째 서비스다
(docs/superpowers/specs/2026-12-08-watcher2-stages-design.md). 같은 코드가
두 폴더에서 돌므로, 둘이 서로를 해치지 않게 하는 설정이 여기 모인다.

- 화면을 굽는 자리 — 데이터 폴더를 공유하므로 그대로 두면 기존 `index.html` 을
  **덮어쓴다.**
- 반복 회차 보충 · 텔레그램 — 한 서비스만 한다.
- 짝 굽기 — 기존 화면은 구워 둔 정적 파일이라 watcher2 에서 바꾼 것이 안 보인다.
  watcher2 가 기존 폴더의 굽기를 기존 설정으로 한 번 더 돌린다.

**환경변수가 없으면 지금과 똑같다.** 기존 서비스는 이 값들을 모른다. 값은 부를
때마다 읽는다(시험이 바꿔 끼울 수 있게).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

#: 짝(기존 서비스)에게 넘기지 않을 내 설정.
_MINE = ("BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR",
         "BRANUP_PEER_PORT", "BRANUP_PEER_API_BASE")


def is_secondary() -> bool:
    return os.environ.get("BRANUP_ROLE", "").strip().lower() == "secondary"


def web_dir(data_dir: Path) -> Path:
    """구운 `index.html`·`dashboard.html` 을 둘 폴더. 기본은 데이터 폴더의 부모(지금 자리)."""
    raw = os.environ.get("BRANUP_WEB_DIR", "").strip()
    return Path(raw) if raw else Path(data_dir).parent


def peer_bake_command() -> Optional[tuple[list[str], dict]]:
    """기존 서비스의 화면을 기존 설정 그대로 굽는 명령. 짝이 없으면 None."""
    raw = os.environ.get("BRANUP_PEER_DIR", "").strip()
    if not raw:
        return None
    peer = Path(raw)
    env = {k: v for k, v in os.environ.items() if k not in _MINE}
    env.update({
        "BRANUP_DATA_DIR": str(peer / "data"),
        "BRANUP_API_PORT": os.environ.get("BRANUP_PEER_PORT", "8800"),
        "BRANUP_API_BASE": os.environ.get("BRANUP_PEER_API_BASE",
                                          "/branup/branup-watcher/api"),
        # 굽기는 읽기만 한다. 반복 보충은 기존 서비스가 한다.
        "BRANUP_SKIP_BACKFILL": "1",
    })
    return [sys.executable, str(peer / "dashboard_html.py")], env


def db_fingerprint(conn) -> tuple:
    """DB 가 바뀌었는지 알아볼 값. 기존 서비스가 바꾼 것을 watcher2 가 알아채는 데 쓴다.

    기존 코드는 고칠 수 없으므로 알려 주지 않는다 — 그래서 이쪽이 들여다본다.
    """
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    out = [one("SELECT MAX(updated_at) FROM tasks"),
           one("SELECT COUNT(*) FROM tasks"),
           one("SELECT MAX(created_at) FROM task_events")]
    try:
        out.append(one("SELECT COUNT(*) FROM task_deletions"))
    except Exception:
        out.append(None)
    return tuple(out)
