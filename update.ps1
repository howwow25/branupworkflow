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
# 데이터 폴더·포트·주소·작업 이름·브랜치는 deploy\env-defaults.ps1 한 곳에서 정한다.
# 이 폴더가 branup-watcher2 면 watcher2 로(기존 DB 를 같이 쓰는 두 번째 서비스),
# 아니면 기존 업무 대시보드로 돈다. 왜 셸 값을 믿지 않는지도 거기 적었다.
. (Join-Path $ScriptDir 'deploy\env-defaults.ps1')

Write-Host '[0/5] 적용되는 설정' -ForegroundColor Cyan
Write-Host "  BRANUP_DATA_DIR = $(if ($env:BRANUP_DATA_DIR) { $env:BRANUP_DATA_DIR } else { '(미설정 → 기본값: <스크립트 상위>\data)' })"
Write-Host "  BRANUP_API_PORT = $env:BRANUP_API_PORT"
Write-Host "  BRANUP_API_BASE = $env:BRANUP_API_BASE"
Write-Host "  instance        = $InstanceName (branch $Branch, role $(if ($env:BRANUP_ROLE) { $env:BRANUP_ROLE } else { 'primary' }))"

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

Invoke-Git reset --hard "origin/$Branch"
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

# 이 인스턴스의 api_server.py 프로세스 — **이 폴더의 절대경로로 뜬 것만.**
# 상대경로('python api_server.py')로 뜬 것은 어느 폴더 것인지 알 수 없다. 같은
# 서버에 기존(8800)과 watcher2(8801)가 함께 있으므로 그것을 죽이면 남의 API 를
# 죽일 수 있다. 상대경로로 뜬 이 인스턴스는 포트 소유자로 위에서 이미 잡힌다.
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object {
        $cmd = $_.CommandLine
        $cmd -and $cmd -match [regex]::Escape($apiScript)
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
# 살아있는 서버가 정말 최신 코드인지, 로그인 없는 요청을 막는지 확인한다.
# /api/me 를 쿠키 없이 부른다 — 문(_gate)은 쿠키가 없으면 대문에 묻지 않고 바로 401.
#   401 = 최신 코드 (문이 있고 막는다)
#   404 = 옛 코드   (/api/me 가 없다 = 재시작 실패)
#   200 = 로그인 없이 열려 있다 — 있어서는 안 된다
# 상태 코드로만 판별한다. 본문의 한글은 PowerShell 판마다 글자가 깨질 수 있다.
# 401/404 는 Invoke-WebRequest 가 예외를 던지므로 예외에서 코드를 꺼낸다
# (PowerShell 5.1 / 7 모두 $_.Exception.Response.StatusCode 가 있다).
$probeUri = "http://127.0.0.1:$Port/api/me"
$status = 0
$body = ''
try {
    $r = Invoke-WebRequest -Uri $probeUri -TimeoutSec 5 -UseBasicParsing
    $status = [int]$r.StatusCode
    $body = $r.Content
} catch {
    if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
    $body = $_.ErrorDetails.Message
    if (-not $body) { $body = "(probe failed: $($_.Exception.Message))" }
}

if ($status -eq 401) {
    Write-Host '  OK: 최신 코드가 서비스 중이고, 로그인 없는 요청을 막습니다.' -ForegroundColor Green
} elseif ($status -eq 200) {
    Write-Host "  WARNING: 로그인 없이 내 정보가 열립니다. 응답: $body" -ForegroundColor Red
} else {
    Write-Host "  WARNING: 살아있는 서버가 옛 코드입니다. 응답($status): $body" -ForegroundColor Red
    Write-Host '  → 포트를 점유한 프로세스가 이 폴더의 api_server.py 가 아닐 수 있습니다:' -ForegroundColor Red
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object {
            Get-CimInstance Win32_Process -Filter "ProcessId=$_" |
                Select-Object ProcessId, CreationDate, CommandLine | Format-List
        }
}

# 대문(포털)이 업무를 읽을 수 있나 — 대문이 쓰는 **그 길**(열쇠 + /api/task-events)
# 을 똑같이 불러 본다. 읽기만 하는 길이다(/api/tasks/list 는 반복 회차를 채우는
# 쓰기 부작용이 있어 부르지 않는다). 열쇠가 어긋나면 업무대시보드 화면은 멀쩡하고
# 포털의 오늘 계획과 업무 알림만 **조용히** 빈다 (2026-12-18).
if (-not $env:BRANUP_SERVICE_KEY) {
    Write-Host '  WARNING: 서비스 열쇠(BRANUP_SERVICE_KEY)가 없습니다 — 포털의 오늘 계획이 업무를 못 읽습니다.' -ForegroundColor Red
    Write-Host "           넣기:  [Environment]::SetEnvironmentVariable('BRANUP_SERVICE_KEY','<포털 WATCHER_SERVICE_KEY 와 같은 값>','Machine')" -ForegroundColor Red
} else {
    $keyStatus = 0
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/task-events?limit=1" -TimeoutSec 5 -UseBasicParsing `
            -Headers @{ 'X-Branup-Service-Key' = $env:BRANUP_SERVICE_KEY }
        $keyStatus = [int]$r.StatusCode
    } catch {
        if ($_.Exception.Response) { $keyStatus = [int]$_.Exception.Response.StatusCode }
    }
    if ($keyStatus -eq 200) {
        Write-Host '  OK: 서비스 열쇠로 업무를 읽을 수 있습니다 (포털 .env 의 WATCHER_SERVICE_KEY 도 같은 값이어야 합니다).' -ForegroundColor Green
    } else {
        Write-Host "  WARNING: 서비스 열쇠로 업무를 읽지 못했습니다 ($keyStatus) — 포털의 오늘 계획이 업무를 못 읽습니다." -ForegroundColor Red
    }
}

# 여기서 띄운 API 는 이 창이 띄운 것이다. 부팅 작업이 없으면 **재부팅하면 API 가
# 올라오지 않는다** — 화면은 뜨고 저장만 안 되는 채로 (2026-12-06 사무실 이전 때).
if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
    Write-Host ''
    Write-Host "  WARNING: 부팅 시 자동 기동($TaskName)이 등록되어 있지 않습니다." -ForegroundColor Yellow
    Write-Host '           한 번만:  .\deploy\register-tasks.ps1' -ForegroundColor Yellow
}

Write-Host ''
Write-Host 'Update complete! Ctrl+Shift+R to refresh dashboard' -ForegroundColor Green
Write-Host "  대시보드: $DashboardUrl"
