"""시험은 **서버에 남은 watcher2 설정을 물려받지 않는다.**

update.ps1 은 env-defaults.ps1 로 BRANUP_ROLE 등을 정한 **뒤에** 시험을 돌린다.
그 값이 시험까지 내려오면 기존 인스턴스를 전제한 시험(주간리포트·에이전트 등)이
403 으로 깨지고, 배포가 「시험 실패」로 멈춘다(최종 검토 지적 1).
"""
import os

import role

LEAKY = ("BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR",
         "BRANUP_PEER_PORT", "BRANUP_PEER_API_BASE")


def test_두번째_인스턴스_설정이_없다():
    for k in LEAKY:
        assert k not in os.environ, k
    assert not role.is_secondary()
