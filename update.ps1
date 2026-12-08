# branup 운영(branup-watcher) 업데이트 스크립트
# git pull -> dashboard rebuild -> api server restart -> 검증
# 대시보드: http://toffer.co.kr/branup/branup-watcher/
$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

# ── 관리자 권한 창인가 ──────────────────────────────────────
# 이 폴더는 관리자 권한으로만 쓸 수 있다. 계정이 Administrator 여도 창을
# '관리자 권한으로 실행' 하지 않으면(Medium) git·화면 굽기·서버 기동이 전부
# "Access denied" 로 막힌다. 2026-11-19 에 일반 창에서 돌려 git fetch 에서
# 멈췄고, 원인을 찾는 데 한참 걸렸다 — 처음부터 이유를 말하고 멈춘다.
$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '관리자 권한 창이 아닙니다. PowerShell 을 마우스 오른쪽 → 「관리자 권한으로 실행」 으로 연 창에서 다시 돌리세요.'
}

# ── 환경변수 ────────────────────────────────────────────────
# BRANUP_DATA_DIR 을 이 스크립트 폴더의 data 로 '명시 고정'한다.
#   운영 api_server 와 서빙되는 index.html 이 모두 <ScriptDir>\data\db\branup.db 를 기준으로 돈다.
#   과거엔 "머신 환경변수에 이미 있으니 건드리지 말자"고 비워뒀으나, 확인 결과
#   Machine/User 환경변수가 둘 다 비어 있었다. 그 상태에서 이 값이 없는 셸로 스크립트를
#   돌리면 dashboard_html.py 가 기본 폴백(빈 DB)으로 페이지를 굽고 api_server 도 빈 DB 를
#   읽어 "업무가 전부 사라진 것처럼" 보인다. → 셸 세션 유무와 무관하게 항상 고정한다.
#   (테스트 인스턴스는 <ScriptDir>\..\test\data 로 분리되어 서로 침범하지 않는다.)
$env:BRANUP_DATA_DIR = Join-Path $ScriptDir 'data'
# 셸에 남은 값을 쓰지 않고 **무조건** 정한다. 같은 창에서 Ver2(watcher2) 배포를
# 먼저 돌리면 8801·Ver2 주소·BRANUP_ROLE 이 창에 남는다 — 그대로 쓰면 이 서버가
# 8801 에 떠서 Ver2 API 를 죽이고 8800 은 빈다(2026-12-08 실제로 그랬다).
$env:BRANUP_API_PORT = '8800'
$env:BRANUP_API_BASE = '/branup/branup-watcher/api'
Remove-Item Env:BRANUP_ROLE, Env:BRANUP_WEB_DIR, Env:BRANUP_PEER_DIR, Env:BRANUP_PEER_PORT, Env:BRANUP_PEER_API_BASE -ErrorAction SilentlyContinue
$Port = [int]$env:BRANUP_API_PORT

Write-Host '[0/5] 적용되는 설정' -ForegroundColor Cyan
Write-Host "  BRANUP_DATA_DIR = $(if ($env:BRANUP_DATA_DIR) { $env:BRANUP_DATA_DIR } else { '(미설정 → 기본값: <스크립트 상위>\data)' })"
Write-Host "  BRANUP_API_PORT = $env:BRANUP_API_PORT"
Write-Host "  BRANUP_API_BASE = $env:BRANUP_API_BASE"

# ── git 을 **절대 사람에게 묻지 못하게** 실행한다 (portal/update.ps1 과 같다) ──
#
# 2026-12-06: `git fetch` 뒤 자동 정리(gc)가 옛 pack 을 지우려다 윈도 파일 잠금에
# 막혀 "Unlink of file ... failed. Should I try again? (y/n)" 을 물었다. 배포가 그
# 자리에서 멈추고 **API 는 옛 코드로 남는다.** 이 물음은 실패보다 나쁘다 — 실패는
# 끝나기라도 하지만, 이건 답을 기다리며 서 있다.
#
# 자동 정리를 끄고(저장소에 한 번 적어 두고, 명령마다 한 번 더), 빈 입력을 파이프로
# 주어 git 이 터미널을 못 보게 한다. 묻지 못하면 git 은 「아니오」 로 넘어간다.
git config --local gc.auto 0
git config --local maintenance.auto false
function Invoke-Git {
    param([Parameter(ValueFromRemainingArguments = $true)] [string[]] $GitArgs)
    '' | & git -c gc.auto=0 -c maintenance.auto=false @GitArgs
}

Write-Host '[1/5] Pulling latest from GitHub...' -ForegroundColor Cyan
Invoke-Git fetch origin
if ($LASTEXITCODE -ne 0) { throw 'git fetch failed' }

Invoke-Git reset --hard origin/main
if ($LASTEXITCODE -ne 0) { throw 'git reset failed' }
Write-Host "  now at: $(git log --oneline -1)"

# 반복 업무의 날짜 계산(월말 당기기·윤년·방치 기간)은 눈으로 확인할 수 없다.
# 깨진 채로 올라가면 1월 31일 업무가 2월에 사라지는 것을 2월에 알게 된다.
# pytest 가 없는 서버에서는 배포를 막지 않고 경고만 한다 — 없는 개발 도구
# 때문에 운영 배포가 멈추면 안 된다. 있는데 실패하면 멈춘다.
Write-Host '[2/5] 시험 (반복 날짜 계산)...' -ForegroundColor Cyan
python -c "import pytest" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host '  [건너뜀] pytest 가 없습니다. 설치: python -m pip install pytest' -ForegroundColor Yellow
} else {
    python -m pytest
    if ($LASTEXITCODE -ne 0) { throw '시험 실패 - 배포를 멈춥니다. python -m pytest 로 확인하세요' }
}

Write-Host '[3/5] Building dashboard HTML...' -ForegroundColor Cyan
python dashboard_html.py
if ($LASTEXITCODE -ne 0) { throw 'dashboard_html.py failed' }

Write-Host "[4/5] Restarting API server (port $Port)..." -ForegroundColor Cyan
$apiScript = Join-Path $ScriptDir 'api_server.py'
if (-not (Test-Path $apiScript)) { throw "api_server.py not found: $apiScript" }

# 부팅 작업(Watcher-Startup)이 5분마다 포트를 본다. 옛 서버를 죽인 직후의 빈틈에
# 그것이 끼어들면 **같은 API 가 두 벌 뜬다.** 그 구간 동안만 잠금 파일을 둔다
# (deploy/start-services.ps1 이 보고 비켜난다). 아래 블록은 finally 로 잠금을
# 걷으려고 try 로 감쌌다 — 들여쓰기는 일부러 그대로 두었다.
$LogDir = Join-Path $ScriptDir 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Lock = Join-Path $LogDir 'updating.lock'
Set-Content -Path $Lock -Value $PID
try {

# ⚠️ 포트 기준 종료만으로는 부족하다.
# 윈도우의 SO_REUSEADDR 은 이미 LISTEN 중인 포트를 가로채는 것까지 허용해서
# api_server 프로세스가 같은 포트에 여러 개 공존할 수 있고, Get-NetTCPConnection 에는
# 그중 '승자' 하나만 보인다. 승자만 죽이면 뒤에 숨어 있던 옛 프로세스가 되살아나
# 새 코드를 배포해도 옛 API 가 응답한다 (실제로 2주 묵은 프로세스가 그렇게 살아남았다).
# → 포트 소유자 + api_server.py 를 실행 중인 파이썬 프로세스를 '모두' 찾아 종료한다.
$targets = @()
$targets += Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess

# 이 인스턴스의 api_server.py 프로세스 (테스트 인스턴스는 자기 폴더 절대경로로 뜨므로 제외됨)
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object {
        $cmd = $_.CommandLine
        $cmd -and $cmd -match 'api_server\.py' -and
        ($cmd -match [regex]::Escape($apiScript) -or $cmd -notmatch '[\\/][^\\/"]*api_server\.py')
    } | ForEach-Object { $targets += $_.ProcessId }

$targets = $targets | Sort-Object -Unique
if ($targets) {
    foreach ($procId in $targets) {
        try {
            Stop-Process -Id $procId -Force -ErrorAction Stop
            Write-Host "  Killed old API server (PID: $procId)"
        } catch {
            Write-Host "  Failed to kill PID $procId : $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    Start-Sleep -Seconds 1
} else {
    Write-Host "  No existing API server process found"
}

# 포트가 실제로 비었는지 확인 (안 비었으면 못 죽인 프로세스가 있다는 뜻)
$still = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($still) {
    $stillPids = ($still | Select-Object -ExpandProperty OwningProcess -Unique) -join ', '
    throw "포트 $Port 가 여전히 점유 중입니다 (PID: $stillPids). 관리자 권한으로 재실행하거나 해당 프로세스를 직접 종료하세요."
}

# ⚠️ Start-Process 는 Set-Location 을 따라가지 않는다.
# 상대경로('api_server.py')로 띄우면 엉뚱한 작업 디렉터리에서 파일을 못 찾아
# 새 서버가 조용히 안 뜨고, 옛 프로세스만 남는다 → 절대경로 + -WorkingDirectory 필수.
Start-Process python -ArgumentList $apiScript -WorkingDirectory $ScriptDir -WindowStyle Hidden
Start-Sleep -Seconds 2

$check = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $check) {
    throw "API server NOT listening on $Port - 기동 실패. 다음으로 원인 확인: python `"$apiScript`""
}
Write-Host "  New API server started (port $Port)" -ForegroundColor Green
} finally {
    Remove-Item $Lock -ErrorAction SilentlyContinue
}

Write-Host '[5/5] 배포 검증...' -ForegroundColor Cyan
# 살아있는 서버가 정말 최신 코드인지 확인한다.
# 존재하지 않는 업무 ID로 드랍존을 호출 → 데이터는 바뀌지 않고 라우팅 유무만 판별된다.
#   {"error":"task not found"} = 최신 코드 (엔드포인트 있음)
#   {"error":"not found"}      = 옛 코드   (엔드포인트 없음 = 재시작 실패)
# 404 응답이므로 Invoke-WebRequest 는 예외를 던진다. 본문을 꺼내 판별한다.
# (PowerShell 5.1 / 7 모두에서 동작하도록 두 경로를 모두 처리)
$probeUri = "http://127.0.0.1:$Port/api/tasks/__deploy_probe__/dropzone"
try {
    $body = (Invoke-WebRequest -Method POST -Uri $probeUri -TimeoutSec 5 -UseBasicParsing).Content
} catch {
    $body = $_.ErrorDetails.Message
    if (-not $body) {
        try {
            $stream = $_.Exception.Response.GetResponseStream()
            $body = (New-Object System.IO.StreamReader($stream)).ReadToEnd()
        } catch {
            $body = "(probe failed: $($_.Exception.Message))"
        }
    }
}

if ($body -match 'task not found') {
    Write-Host '  OK: 최신 코드가 서비스 중입니다.' -ForegroundColor Green
} else {
    Write-Host "  WARNING: 살아있는 서버가 옛 코드입니다. 응답: $body" -ForegroundColor Red
    Write-Host '  → 포트를 점유한 프로세스가 이 폴더의 api_server.py 가 아닐 수 있습니다:' -ForegroundColor Red
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object {
            Get-CimInstance Win32_Process -Filter "ProcessId=$_" |
                Select-Object ProcessId, CreationDate, CommandLine | Format-List
        }
}

# 여기서 띄운 API 는 이 창이 띄운 것이다. 부팅 작업이 없으면 **재부팅하면 API 가
# 올라오지 않는다** — 화면은 뜨고 저장만 안 되는 채로 (2026-12-06 사무실 이전 때).
if (-not (Get-ScheduledTask -TaskName 'Watcher-Startup' -ErrorAction SilentlyContinue)) {
    Write-Host ''
    Write-Host '  WARNING: 부팅 시 자동 기동(Watcher-Startup)이 등록되어 있지 않습니다.' -ForegroundColor Yellow
    Write-Host '           한 번만:  .\deploy\register-tasks.ps1' -ForegroundColor Yellow
}

Write-Host ''
Write-Host 'Update complete! Ctrl+Shift+R to refresh dashboard' -ForegroundColor Green
Write-Host '  대시보드: http://toffer.co.kr/branup/branup-watcher/'
