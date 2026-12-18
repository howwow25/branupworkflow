"""시험이 **운영 DB 를 건드리지 않게** 한다.

`db` 는 가져오는 순간 `DATA_DIR` 로 경로를 정하고 그 뒤로 안 바꾼다. 그래서
환경변수는 **어떤 시험 파일보다 먼저** 정해져야 하는데, 파일마다 각자
정하면 **먼저 들어온 파일이 이긴다** — 뒤에 온 파일은 환경변수만 바꾸고
`db.DB_PATH` 는 그대로라, "내가 정한 곳을 쓰고 있나" 검사가 깨진다.
(실제로 그렇게 깨졌다. 2026-11-04.)

conftest 는 시험 모듈보다 먼저 들어오므로 여기가 그 자리다. 각 파일은
`os.environ["BRANUP_DATA_DIR"]` 를 **읽기만** 한다.

portal 쪽에서 시험 파일 17개가 운영 디렉터리에 남은 사고가 있었다 —
같은 실수를 막는다.
"""
import os
import tempfile

os.environ["BRANUP_DATA_DIR"] = tempfile.mkdtemp(prefix="branup_test_")
#: 반복 보충은 시험이 **직접 부를 때만** 돌아야 한다. 켜 두면 아무 함수나
#: 부를 때 회차가 생겨, 세는 시험이 이유 없이 흔들린다.
os.environ["BRANUP_SKIP_BACKFILL"] = "1"
#: watcher2 설정은 지운다. update.ps1 이 env-defaults.ps1 로 정한 **뒤에** 시험을
#: 돌리므로, 남겨 두면 기존 인스턴스를 전제한 시험이 403 으로 깨져 배포가 멈춘다.
for _k in ("BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR",
           "BRANUP_PEER_PORT", "BRANUP_PEER_API_BASE"):
    os.environ.pop(_k, None)


# ── 문(access.check) ──────────────────────────────────────────
#
# 2026-12-17 부터 모든 요청이 대문에 「들여보내도 되나」를 묻는다(access.py).
# 문을 시험하는 파일(`real_gate` 표시)이 아니면 **문을 열어 둔다** — 그 시험들은
# 문이 생기기 전부터 있던 것이고, 묻는 것은 저마다의 동작이다.
#
# 열린 문은 그 요청의 쿠키를 그 파일의 가짜 대문(`/api/auth/me`)에 물어 같은 사람을
# **관리자로** 들여보낸다. 쿠키가 없거나 가짜 대문이 없으면 이름 없는 관리자다 —
# `_actor()` 가 None 이 되어 「바꾼 사람 모름」을 보는 시험이 그대로 돈다.
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_machine_key(monkeypatch):
    """서비스 열쇠는 시험마다 환경변수로 정한다. 이 PC 의 시스템 환경변수에
    `BRANUP_SERVICE_KEY` 가 있으면 그 값이 이겨 시험이 PC 마다 달라진다."""
    import access
    monkeypatch.setattr(access, "machine_key", lambda: "")


@pytest.fixture(autouse=True)
def _open_gate(request, monkeypatch):
    if request.node.get_closest_marker("real_gate"):
        return
    import access
    import portal_login

    def _check(cookie_header):
        who = portal_login.actor(cookie_header) if cookie_header else None
        if who:
            return access.Principal(uid=who["id"], name=who["name"], role="ADMIN",
                                    watcher_name=None)
        return access.Principal(uid=0, name="", role="ADMIN", watcher_name=None)

    monkeypatch.setattr(access, "check", _check)
