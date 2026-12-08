# 업무 대시보드 API 를 띄운다 — 부팅 시 · 감시(5분마다) · 수동.
#
#   .\deploy\start-services.ps1                  이미 떠 있으면 아무것도 하지 않는다
#   .\deploy\start-services.ps1 -Force           무조건 죽이고 다시 띄운다 (update.ps1 을 쓰라)
#   .\deploy\start-services.ps1 -Python <경로>    파이썬을 지정한다 (부팅 작업이 넘긴다)
#
# ## 왜 생겼나 (2026-12-06)
#
# 이 API 는 `update.ps1` 이 `Start-Process` 로 한 번 띄울 뿐, **부팅 때 다시 켜는
# 장치가 없었다.** 사무실 이전 네트워크 공사 중 서버가 재부팅되자 API 만 꺼진 채
# 남았다. 화면(아파치가 내주는 index.html)은 멀쩡히 뜨는데 저장·신규가 전부
# 503 이었다 — 화면이 살아 있어 고장이 API 쪽이라는 것이 안 보인다.
#
# 다른 앱(포털·매뉴얼·발주·리뷰)은 `*-Startup` 부팅 작업이 있다. 같은 방식이다.
#
# ## 데이터 폴더는 반드시 고정한다
#
# `BRANUP_DATA_DIR` 이 비면 api_server 가 기본값(빈 DB)을 읽어 **업무가 전부 사라진
# 것처럼** 보인다 (update.ps1 의 「환경변수」 주석). 배포가 띄운 서버와 부팅이 띄운
# 서버가 **같은 값**을 써야 하므로 update.ps1 과 똑같이 정한다 —
# tests/test_boot_scripts.py 가 둘이 같은지 본다.
#
# ## 배포 중에는 비켜난다
#
# update.ps1 이 옛 서버를 죽인 직후의 빈틈에 이 스크립트가 들어오면 **같은 API 가
# 두 벌 뜬다**(윈도우는 같은 포트를 두 프로세스가 쥘 수 있다 — update.ps1 의
# SO_REUSEADDR 주석). 그 동안 update.ps1 이 잠금 파일을 둔다. 20분 넘게 남은 잠금은
# 무시한다 — 배포가 중간에 죽었을 때 감시가 영영 꺼져 있는 것이 더 나쁘다.
param(
    [switch]$Force,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$LogDir = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# ── update.ps1 과 같은 값 ─────────────────────────────────────
$env:BRANUP_DATA_DIR = Join-Path $Root 'data'
# 셸에 남은 값을 쓰지 않고 **무조건** 정한다. 같은 창에서 Ver2(watcher2) 배포를
# 먼저 돌리면 8801·Ver2 주소·BRANUP_ROLE 이 창에 남는다 — 그대로 쓰면 이 서버가
# 8801 에 떠서 Ver2 API 를 죽이고 8800 은 빈다(2026-12-08 실제로 그랬다).
$env:BRANUP_API_PORT = '8800'
$env:BRANUP_API_BASE = '/branup/branup-watcher/api'
Remove-Item Env:BRANUP_ROLE, Env:BRANUP_WEB_DIR, Env:BRANUP_PEER_DIR, Env:BRANUP_PEER_PORT, Env:BRANUP_PEER_API_BASE -ErrorAction SilentlyContinue
$Port = [int]$env:BRANUP_API_PORT
$apiScript = Join-Path $Root 'api_server.py'

$lock = Join-Path $LogDir 'updating.lock'
if (Test-Path $lock) {
    $age = (Get-Date) - (Get-Item $lock).LastWriteTime
    if ($age.TotalMinutes -lt 20) {
        Write-Host 'Deploy in progress - skip'
        exit 0
    }
    Write-Host 'Ignoring stale lock file' -ForegroundColor Yellow
}

function Test-Listening([int]$P) {
    $null -ne (Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue)
}

if ((Test-Listening $Port) -and -not $Force) {
    Write-Host "  API already running (port $Port)"
    exit 0
}

if ($Force) {
    # update.ps1 과 같은 기준으로 이 폴더의 api_server 만 죽인다.
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match [regex]::Escape($apiScript) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
}

# ── 파이썬 ────────────────────────────────────────────────────
# 부팅 작업은 등록할 때 찾은 절대경로를 넘긴다(register-tasks.ps1). 이름으로만
# 부르면 작업이 도는 환경의 PATH 에 기대게 된다.
if (-not $Python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $Python = $cmd.Source }
}
if (-not $Python -or -not (Test-Path $Python)) {
    throw "python 을 찾지 못했습니다 ($Python). register-tasks.ps1 을 다시 돌리세요."
}

$stamp = Get-Date -Format 'yyyyMMdd'
Start-Process $Python -ArgumentList "`"$apiScript`"" -WorkingDirectory $Root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir "api-$stamp.log") `
    -RedirectStandardError (Join-Path $LogDir "api-$stamp.err")

foreach ($i in 1..15) {
    Start-Sleep -Seconds 1
    if (Test-Listening $Port) {
        Write-Host "  API started (port $Port, $Python)" -ForegroundColor Green
        exit 0
    }
}
Write-Host "API did not start on port $Port - see logs\api-$stamp.err" -ForegroundColor Red
exit 1
