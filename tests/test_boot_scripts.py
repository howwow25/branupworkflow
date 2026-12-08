"""배포가 띄운 API 와 **재부팅이 띄운 API 가 같게** 도는가.

API 를 띄우는 길이 둘이다.

    update.ps1                    배포할 때 (관리자 창)
    deploy/start-services.ps1     부팅 시 · 5분마다 (Watcher-Startup 작업)

두 길이 다른 값을 쓰면 **재부팅한 날만** 다르게 돈다. 가장 나쁜 것이 데이터
폴더다 — `BRANUP_DATA_DIR` 이 어긋나면 API 가 빈 DB 를 읽어 업무가 전부 사라진
것처럼 보인다(update.ps1 의 「환경변수」 주석). 재부팅은 드물어서, 어긋난 것을
아는 날이 사고 나는 날이다. 그래서 글자로 견준다.

PowerShell 을 여기서 돌리지는 않는다 — 시험이 도는 곳(개발 PC·배포 중 서버)에서
작업을 등록하거나 서버를 띄우면 안 된다.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPDATE = (ROOT / "update.ps1").read_text(encoding="utf-8-sig")
START = (ROOT / "deploy" / "start-services.ps1").read_text(encoding="utf-8-sig")
REGISTER = (ROOT / "deploy" / "register-tasks.ps1").read_text(encoding="utf-8-sig")


def _default(script: str, var: str) -> str:
    """`$env:VAR = '값'` 의 값 (무조건 정한다 — 셸에 남은 값을 쓰지 않는다)."""
    m = re.search(r"^\$env:%s = '([^']*)'" % var, script, re.M)
    assert m, f"{var} 기본값을 못 찾았다"
    return m.group(1)


def test_데이터_폴더가_같다():
    # 둘 다 「스크립트 폴더\data」 로 **무조건** 고정한다 — 비어 있을 때만 채우는 것이
    # 아니다. 셸에 다른 값이 남아 있어도 그 값을 쓰지 않는다.
    assert "$env:BRANUP_DATA_DIR = Join-Path $ScriptDir 'data'" in UPDATE
    assert "$env:BRANUP_DATA_DIR = Join-Path $Root 'data'" in START
    # start-services 의 $Root 는 deploy 의 한 칸 위 = update.ps1 의 $ScriptDir 이다.
    assert "$Root = Split-Path -Parent $PSScriptRoot" in START


def test_포트와_API_주소_기본값이_같다():
    for var in ("BRANUP_API_PORT", "BRANUP_API_BASE"):
        assert _default(UPDATE, var) == _default(START, var), var


def test_띄우는_파일이_같다():
    assert "Join-Path $ScriptDir 'api_server.py'" in UPDATE
    assert "Join-Path $Root 'api_server.py'" in START


def test_잠금_파일_자리가_같다():
    """배포가 옛 서버를 죽인 빈틈에 감시가 끼어들면 API 가 두 벌 뜬다. 두 쪽이 같은
    파일을 봐야 비켜난다."""
    assert "Join-Path $ScriptDir 'logs'" in UPDATE and "'updating.lock'" in UPDATE
    assert "Join-Path $Root 'logs'" in START and "'updating.lock'" in START
    # 배포가 실패해도 잠금을 걷는다 — 남으면 20분 동안 감시가 꺼진다.
    assert re.search(r"\} finally \{\s*Remove-Item \$Lock", UPDATE)


def test_작업_이름이_같다():
    name = re.search(r"\$TaskName = '([^']+)'", REGISTER).group(1)
    assert name == "Watcher-Startup"
    assert f"Get-ScheduledTask -TaskName '{name}'" in UPDATE, "배포 끝의 확인이 다른 이름을 본다"


def test_부팅_작업은_SYSTEM_이_아니라_등록한_계정으로_돈다():
    """지금까지 API 는 관리자 계정의 환경(Anaconda python, TELEGRAM_*)으로 떠 왔다.
    SYSTEM 으로 돌리면 재부팅한 날만 다른 파이썬·다른 환경변수로 돈다."""
    assert "-LogonType S4U" in REGISTER
    assert "'SYSTEM'" not in REGISTER
    # 파이썬은 등록할 때 찾은 절대경로를 넘긴다.
    assert "-Python `\"$python`\"" in REGISTER


def test_한글이_든_ps1_은_BOM_으로_시작한다():
    """Windows PowerShell 5.1 은 BOM 없는 UTF-8 을 cp949 로 읽어 한글 문자열이
    깨진다. 부팅 작업은 `$PSHOME` 의 실행 파일로 돌아서 5.1 일 수 있다."""
    for p in (ROOT / "update.ps1", ROOT / "deploy" / "start-services.ps1",
              ROOT / "deploy" / "register-tasks.ps1"):
        assert p.read_bytes().startswith(b"\xef\xbb\xbf"), p.name


def test_배포의_git_은_사람에게_묻지_못한다():
    """2026-12-06: fetch 뒤 자동 정리가 윈도 파일 잠금에 막혀 「Should I try again?」
    을 묻고 배포가 그 자리에서 멈췄다 — API 는 옛 코드로 남았다. 자동 정리를 끄고
    빈 입력을 주어 터미널을 못 보게 한다 (portal/update.ps1 과 같은 방식)."""
    assert "git config --local gc.auto 0" in UPDATE
    assert "'' | & git -c gc.auto=0 -c maintenance.auto=false @GitArgs" in UPDATE
    # fetch · reset 이 맨 git 으로 다시 불리면 안 된다.
    for cmd in ("fetch", "reset"):
        assert not re.search(rf"^\s*git {cmd}\b", UPDATE, re.M), f"맨 git {cmd} 가 남았다"
        assert re.search(rf"^\s*Invoke-Git {cmd}\b", UPDATE, re.M), f"Invoke-Git {cmd} 가 없다"


def test_로그는_저장소와_웹에_나가지_않는다():
    """logs/ 는 웹이 내주는 폴더 안에 생긴다."""
    assert re.search(r"^logs/$", (ROOT / ".gitignore").read_text(encoding="utf-8"), re.M)
    conf = (ROOT / "apache-branup-watcher.conf").read_text(encoding="utf-8")
    assert "|logs|" in conf


def test_창에_남은_Ver2_설정을_쓰지_않는다():
    """같은 PowerShell 창에서 Ver2(watcher2) update.ps1 을 돌린 뒤 이것을 돌리면 창에
    BRANUP_API_PORT=8801 등이 남아 있다. 「비어 있을 때만 정한다」였던 탓에 Ver1 이
    8801 에 떠서 Ver2 API 를 죽이고 8800 은 비었다(2026-12-08 실제로 그랬다)."""
    for name, src in (("update.ps1", (ROOT / "update.ps1").read_text(encoding="utf-8-sig")),
                      ("start-services.ps1", (ROOT / "deploy" / "start-services.ps1").read_text(encoding="utf-8-sig"))):
        assert "if (-not $env:BRANUP_API_PORT)" not in src, name
        assert "$env:BRANUP_API_PORT = '8800'" in src, name
        for k in ("BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR"):
            assert f"Env:{k}" in src, (name, k)        # 지운다
    upd = (ROOT / "update.ps1").read_text(encoding="utf-8-sig")
    assert "if (-not $env:BRANUP_API_BASE)" not in upd
    assert "$env:BRANUP_API_BASE = '/branup/branup-watcher/api'" in upd
