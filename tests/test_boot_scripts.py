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
#: 인스턴스 값(데이터 폴더·포트·주소·작업 이름·브랜치)은 여기 한 곳에만 있다 (watcher2, 2026-12-08).
ENV = (ROOT / "deploy" / "env-defaults.ps1").read_text(encoding="utf-8-sig")


def _branch(name: str) -> str:
    """env-defaults.ps1 의 한 갈래 (watcher2 또는 기존)."""
    i = ENV.index("if ($InstanceName -eq 'branup-watcher2') {")
    j = ENV.index("} else {", i)
    k = ENV.index("$Port = [int]", j)
    return ENV[i:j] if name == "watcher2" else ENV[j:k]


def test_세_스크립트가_같은_값을_읽는다():
    """값을 스크립트마다 적으면 언젠가 한쪽만 고친다. 한 파일을 점-소싱한다."""
    assert ". (Join-Path $ScriptDir 'deploy\\env-defaults.ps1')" in UPDATE
    assert ". (Join-Path $PSScriptRoot 'env-defaults.ps1')" in START
    assert ". (Join-Path $PSScriptRoot 'env-defaults.ps1')" in REGISTER
    # 스크립트가 따로 값을 정하면 env-defaults 를 덮는다
    for script in (UPDATE, START):
        for var in ("BRANUP_DATA_DIR", "BRANUP_API_PORT", "BRANUP_API_BASE"):
            assert f"$env:{var} =" not in script, var


def test_데이터_폴더():
    # 기존: 이 폴더의 data 로 **무조건** 고정한다 — 셸에 다른 값이 남아 있어도 쓰지 않는다.
    assert "$env:BRANUP_DATA_DIR = Join-Path $InstanceRoot 'data'" in _branch("main")
    # watcher2: **기존 서비스의 DB 를 같이 쓴다.** 없으면 멈춘다 — 빈 DB 로 뜨면 업무가
    # 전부 사라진 것처럼 보인다.
    w2 = _branch("watcher2")
    assert "$env:BRANUP_DATA_DIR = Join-Path $PeerRoot 'data'" in w2
    assert "if (-not (Test-Path $PeerDb))" in w2
    assert "$InstanceRoot = Split-Path -Parent $PSScriptRoot" in ENV


def test_인스턴스마다_포트와_주소():
    main, w2 = _branch("main"), _branch("watcher2")
    assert "$env:BRANUP_API_PORT = '8800'" in main
    assert "$env:BRANUP_API_BASE = '/branup/branup-watcher/api'" in main
    assert "$env:BRANUP_API_PORT = '8801'" in w2
    assert "$env:BRANUP_API_BASE = '/branup/branup-watcher2/api'" in w2
    # 셸 값을 믿지 않는다 — 한 창에서 두 배포를 돌리면 앞의 포트가 남는다
    assert "if (-not $env:BRANUP_API_PORT)" not in ENV


def test_watcher2_의_역할():
    """2026-12-17 Ver1 을 닫았다 — watcher2 가 **주 인스턴스**다(반복 회차를 만들고
    Ver1 화면을 굽지 않는다). 화면은 자기 폴더에, DB 는 그대로 형제 폴더의 것."""
    w2 = _branch("watcher2")
    for line in ("$env:BRANUP_WEB_DIR = $InstanceRoot",
                 "$Branch = 'watcher2'"):
        assert line in w2, line
    assert "$env:BRANUP_ROLE = 'secondary'" not in w2
    assert "$env:BRANUP_PEER_DIR = $PeerRoot" not in w2
    # 같은 창에 남은 옛 값이 secondary 로 되돌리지 않게 지운다
    assert "foreach ($v in 'BRANUP_ROLE', 'BRANUP_PEER_DIR')" in w2
    # 기존 쪽은 그 값을 지운다 — 같은 창에서 watcher2 를 먼저 돌렸어도 기존이 watcher2 처럼 돌지 않게
    assert "'BRANUP_ROLE', 'BRANUP_WEB_DIR', 'BRANUP_PEER_DIR'" in _branch("main")
    assert "$Branch = 'main'" in _branch("main")


def test_배포는_자기_브랜치로_맞춘다():
    assert "Invoke-Git reset --hard \"origin/$Branch\"" in UPDATE
    assert "origin/main" not in UPDATE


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
    assert "$TaskName = 'Watcher-Startup'" in _branch("main")
    assert "$TaskName = 'Watcher2-Startup'" in _branch("watcher2")
    # 스크립트는 이름을 적지 않고 env-defaults 의 것을 쓴다
    assert not re.search(r"\$TaskName = '", REGISTER)
    assert "Get-ScheduledTask -TaskName $TaskName" in UPDATE, "배포 끝의 확인이 다른 이름을 본다"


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
              ROOT / "deploy" / "register-tasks.ps1", ROOT / "deploy" / "env-defaults.ps1"):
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
    """logs/ 는 웹이 내주는 폴더 안에 생긴다 — 2026-12-17 부터 두 폴더 다 통째로 막는다."""
    assert re.search(r"^logs/$", (ROOT / ".gitignore").read_text(encoding="utf-8"), re.M)
    for name in ("apache-branup-watcher.conf", "apache-branup-watcher2.conf"):
        conf = (ROOT / name).read_text(encoding="utf-8")
        assert re.search(r'<Directory "[^"]+">\s*Require all denied\s*</Directory>', conf), name


def test_배포가_다른_인스턴스의_API_를_죽이지_않는다():
    """상대경로로 뜬 api_server.py 를 폴더와 상관없이 죽이던 절 — 이제 같은 서버에
    운영 인스턴스가 둘이라, 손으로 띄운 8800 을 watcher2 배포가 죽일 수 있다."""
    assert "-notmatch '[\\\\/][^\\\\/\"]*api_server\\.py'" not in UPDATE


def test_pytest_ini_는_영문만_쓴다():
    # 서버의 pytest 는 이 파일을 윈도우 기본 인코딩(cp949)으로 읽는다.
    # 한글이 한 글자라도 있으면 시험이 시작도 못 하고 update.ps1 이 배포를 멈춘다.
    raw = (ROOT / "pytest.ini").read_bytes()
    assert raw.isascii(), "pytest.ini 에 영문이 아닌 글자가 있습니다"

def test_배포_검증은_로그인_없는_요청이_막히면_최신으로_본다():
    # 문(_gate)이 생긴 뒤로는 쿠키 없는 요청이 길을 찾기 전에 401 로 막힌다.
    # 옛 검증은 「task not found」 만 최신으로 봐서, 잘 올라간 서버를 옛 코드라고 했다
    # (2026-12-17 배포). 이제는 /api/me 를 쿠키 없이 불러 401 이면 최신이다.
    src = (ROOT / "update.ps1").read_text(encoding="utf-8")
    step = src[src.index("[5/5]"):]
    assert "/api/me" in step
    assert re.search(r"-eq\s+401", step), "401 을 최신 코드로 봐야 합니다"
    assert "task not found" not in step

def test_열쇠는_어느_창에서_띄워도_시스템_값을_읽는다():
    # 2026-12-18: 열쇠를 시스템 환경변수에 넣은 **그 창**에서 update.ps1 을 돌려
    # 서버가 열쇠 없이 떴다 — 창은 자기가 열릴 때의 환경을 들고 있다. 포털의 오늘
    # 계획이 업무를 하나도 못 읽었다. 배포와 재부팅이 같은 값으로 뜨도록
    # env-defaults.ps1 이 시스템 값을 다시 읽어 넣는다.
    src = (ROOT / "deploy" / "env-defaults.ps1").read_text(encoding="utf-8")
    assert "GetEnvironmentVariable('BRANUP_SERVICE_KEY', 'Machine')" in src


def test_배포_검증은_포털이_업무를_읽을_수_있는지_본다():
    # 열쇠가 어긋나면 화면은 멀쩡하고 포털만 조용히 빈다. 배포 끝에서 대문이
    # 쓰는 그 길(열쇠 + /api/task-events)을 똑같이 불러 본다.
    src = (ROOT / "update.ps1").read_text(encoding="utf-8")
    step = src[src.index("[5/5]"):]
    assert "X-Branup-Service-Key" in step
    assert "/api/task-events" in step

def test_로그를_파일로_받아도_서버가_뜬다(tmp_path):
    """2026-12-30: 정전 뒤 재부팅에서 API 가 5분마다 떴다가 바로 죽어 밤새 503 이었다.
    부팅 작업은 출력을 파일로 받는데, 한글 윈도의 파일 출력은 cp949 라 시작 안내의
    이모지를 못 써서 죽었다. 배포는 파일로 받지 않아 멀쩡했다 — 그래서 여기서는
    부팅 작업과 같은 조건(파일 + cp949)으로 진짜 서버를 띄운다."""
    import os
    import socket
    import subprocess
    import sys
    import time

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONUTF8", "BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR")}
    env.update(PYTHONIOENCODING="cp949", BRANUP_API_PORT=str(port),
               BRANUP_BIND="127.0.0.1", BRANUP_DATA_DIR=str(tmp_path / "data"))
    out, err = tmp_path / "api.log", tmp_path / "api.err"
    with out.open("wb") as o, err.open("wb") as e:
        p = subprocess.Popen([sys.executable, str(ROOT / "api_server.py")],
                             cwd=ROOT, env=env, stdout=o, stderr=e)
        try:
            up = False
            for _ in range(75):
                if p.poll() is not None:
                    break
                with socket.socket() as c:
                    c.settimeout(0.2)
                    if c.connect_ex(("127.0.0.1", port)) == 0:
                        up = True
                        break
                time.sleep(0.2)
            time.sleep(0.5)  # 포트를 연 **다음** 안내를 찍다 죽었다
            alive = p.poll() is None
        finally:
            p.kill()
            p.wait()
    assert up and alive, err.read_text(encoding="utf-8", errors="replace")
    assert "API 서버 시작" in out.read_text(encoding="utf-8"), "안내가 로그에 바로 남아야 한다"
