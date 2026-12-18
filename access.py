"""문 — 이 요청을 들여보내도 되나.

## 왜 (2026-12-17)

이 앱은 로그인 없이 주소만 알면 업무를 보고·고치고·지우고·첨부를 내려받을 수
있었다. 대문(포털) 로그인과 출입 명단이 있는 사람만 들어오게 한다
(portal `docs/접근권한_설계.md`).

## 어떻게

대문의 `GET /api/auth/check?service=watcher` 에 **그 요청의 쿠키를 그대로 넘겨
묻는다.** 토큰을 여기서 풀지 않는다 — 정지·퇴사·출입 명단·관리자 여부를 모두
대문이 판단하므로, 같은 판단을 두 곳에 두지 않는다 (`portal_login.py` 와 같은 생각).

답은 셋이다.

- 200 → `Principal` (누구이고 관리자인지, 이 앱에서 쓰는 이름은 무엇인지)
- 401 → 로그인 안 됨, 403 → 명단에 없음
- 그 밖(대문이 꺼짐·고장) → `PortalDown`. **통과시키지 않는다** — 그때 들여보내면
  대문을 끄는 것만으로 문이 열린다.

## 서버끼리 읽는 길

대문 서버는 쿠키 없이 업무 목록을 읽는다. 그 길만 `X-Branup-Service-Key` 로
통과한다(`service_ok`). **「127.0.0.1 에서 왔으면 통과」는 쓰지 않는다** — 아파치가
바깥 요청도 127.0.0.1 에서 넘겨주므로 그러면 누구나 통과한다.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, Optional, Tuple, Union

log = logging.getLogger(__name__)

#: 대문 백엔드의 출입 확인. 공개 주소가 아니라 같은 서버의 내부 포트다.
PORTAL_CHECK = os.environ.get(
    "BRANUP_PORTAL_CHECK",
    "http://127.0.0.1:8003/api/auth/check?service=watcher")
#: 로그인 없는 사람을 보낼 곳. 로그인하면 `?next=` 로 돌아온다.
LOGIN_URL = os.environ.get("BRANUP_LOGIN_URL", "/branup/portal/login")
#: portal `core/config.py` 의 `COOKIE_NAME`.
COOKIE = os.environ.get("BRANUP_SSO_COOKIE", "branup_sso")
TIMEOUT = float(os.environ.get("BRANUP_PORTAL_TIMEOUT", "3"))

#: 같은 쿠키를 다시 묻지 않는 시간. 화면 하나 여는 데 요청이 여러 번 간다.
#: 짧게 둔다 — 정지된 계정이나 명단에서 뺀 사람이 길게 남으면 안 된다.
TTL = 60.0
_CACHE_MAX = 256


@dataclass(frozen=True)
class Principal:
    uid: int
    name: str
    role: str
    #: 이 앱의 담당자 이름(대문의 짝 표). 없으면 아무 업무도 「내 것」이 아니다.
    watcher_name: Optional[str]

    @property
    def admin(self) -> bool:
        return self.role == "ADMIN"


class PortalDown(Exception):
    """대문에 물었지만 답을 못 받았다 — 「들여보내지 마라」와 다르다."""


Answer = Union[Principal, int]
_cache: Dict[str, Tuple[float, Answer]] = {}
_lock = threading.Lock()


def token(cookie_header: Optional[str]) -> Optional[str]:
    """`Cookie:` 머리에서 통합 로그인 토큰만 꺼낸다.

    `;` 로 쪼개 이름을 맞춘다(대문 Starlette 와 같은 방식). `SimpleCookie` 는 못
    읽는 쿠키(JSON 값, `a[b]` 이름, 짝 안 맞는 따옴표)를 만나면 **그 뒤를 다
    버려서**, 같은 호스트의 다른 앱 쿠키 하나 때문에 로그인한 사람이 영영 401
    이었다(최종 검토 2026-12-17).
    """
    if not cookie_header:
        return None
    for part in cookie_header.split(";"):
        name, sep, value = part.partition("=")
        if sep and name.strip() == COOKIE:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            return value or None
    return None


def _ask(tok: str) -> Answer:
    req = urllib.request.Request(PORTAL_CHECK, headers={
        "Cookie": f"{COOKIE}={tok}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return e.code
        raise PortalDown(f"HTTP {e.code}") from e
    except (OSError, ValueError) as e:
        raise PortalDown(str(e)) from e

    uid, name, role = body.get("id"), body.get("name"), body.get("role")
    if not isinstance(uid, int) or not isinstance(name, str) or not isinstance(role, str):
        raise PortalDown("대문의 답 모양이 다릅니다")
    wn = body.get("watcher_name")
    wn = wn.strip() if isinstance(wn, str) and wn.strip() else None
    return Principal(uid=uid, name=name.strip(), role=role, watcher_name=wn)


def check(cookie_header: Optional[str]) -> Answer:
    """`Principal` 이면 들여보낸다. `401`/`403` 이면 막는다. 대문이 답을 못 하면 `PortalDown`."""
    tok = token(cookie_header)
    if not tok:
        return 401
    now = time.monotonic()
    with _lock:
        hit = _cache.get(tok)
        if hit and hit[0] > now:
            return hit[1]

    ans = _ask(tok)          # PortalDown 은 캐시하지 않고 그대로 올린다.
    with _lock:
        if len(_cache) >= _CACHE_MAX:
            for k in [k for k, (exp, _) in _cache.items() if exp <= now]:
                del _cache[k]
            if len(_cache) >= _CACHE_MAX:
                _cache.clear()
        _cache[tok] = (now + TTL, ans)
    return ans


_ENV_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


def _registry_value(name: str) -> str:
    """윈도 **시스템** 환경변수를 레지스트리에서 지금 읽는다. 없거나 못 읽으면 ""."""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _ENV_KEY) as k:
            value, _ = winreg.QueryValueEx(k, name)
        return str(value).strip()
    except OSError:
        return ""


def machine_key() -> str:
    """서비스 열쇠의 **지금** 시스템 값 (`[Environment]::SetEnvironmentVariable(…,'Machine')`)."""
    return _registry_value("BRANUP_SERVICE_KEY")


def service_ok(key_header: Optional[str]) -> bool:
    """대문 서버가 실어 보낸 열쇠가 맞나. 설정이 비면 **언제나 아니다.**

    시스템 값을 **요청마다** 읽는다. 2026-12-18 에 시스템 값과 포털 .env 가
    같았는데도 401 이었다 — 프로세스는 뜰 때의 환경을 평생 들고 가서, 열쇠를
    바꾸거나 열쇠 없는 창에서 띄우면 다시 띄우기 전까지 영영 모른다. 시스템
    값이 없을 때(리눅스·시험)만 프로세스 환경변수를 쓴다.
    """
    want = machine_key() or os.environ.get("BRANUP_SERVICE_KEY", "").strip()
    if not want or not key_header:
        return False
    return hmac.compare_digest(key_header.strip().encode("utf-8"), want.encode("utf-8"))


def clear_cache() -> None:
    with _lock:
        _cache.clear()
