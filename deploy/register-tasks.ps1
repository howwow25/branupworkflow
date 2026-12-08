# 업무 대시보드 API 를 부팅 시 · 5분마다 띄우는 작업을 등록한다. (관리자 PowerShell)
#
#   .\deploy\register-tasks.ps1            등록 (지금 이 창의 계정으로)
#   .\deploy\register-tasks.ps1 -Remove    해제
#
# 등록하지 않으면 **서버가 재부팅될 때 API 가 올라오지 않는다** — 화면은 뜨고
# 저장만 안 되는 채로 아무도 모른다 (2026-12-06). update.ps1 이 끝에 확인한다.
#
# ## SYSTEM 이 아니라 이 계정으로 돈다
#
# 다른 앱의 부팅 작업은 SYSTEM 으로 돈다. 이 API 는 그렇게 하지 않는다 —
# 지금까지 update.ps1 을 돌리는 **관리자 계정**의 환경으로 떠 왔고, 그 환경에만
# 있는 것이 있다:
#
#   python      Anaconda(base) — 그 계정의 PATH 에 있다
#   TELEGRAM_*  텔레그램 중계용 값 — 그 계정의 환경변수일 수 있다
#
# SYSTEM 으로 띄우면 배포가 띄운 서버와 재부팅이 띄운 서버가 **다르게 돈다.**
# 그래서 이 창의 계정으로, 로그인하지 않아도 돌게(S4U, 비밀번호를 저장하지 않는다)
# 등록한다. 파이썬은 지금 이 창에서 찾은 절대경로를 넘긴다.
param([switch]$Remove)

$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
# 작업 이름은 폴더로 정해진다 - Watcher-Startup 또는 Watcher2-Startup (env-defaults.ps1).
. (Join-Path $PSScriptRoot 'env-defaults.ps1')

if (-not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '관리자 권한이 필요합니다. PowerShell 을 "관리자 권한으로 실행" 하세요.'
}

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed: $TaskName"
    exit 0
}

$script = Join-Path $Root 'deploy\start-services.ps1'
if (-not (Test-Path $script)) { throw "없습니다: $script" }

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { throw 'python 을 찾지 못했습니다. update.ps1 을 돌리는 창에서 다시 실행하세요.' }
$python = $py.Source

# **`$PSHOME` 의 실행 파일을 쓴다.** 이름으로 적으면 작업 환경의 PATH 에 기댄다.
$hostExe = @('pwsh.exe', 'powershell.exe') |
    ForEach-Object { Join-Path $PSHOME $_ } |
    Where-Object { Test-Path $_ } |
    Select-Object -First 1
if (-not $hostExe) { throw 'PowerShell 실행 파일을 찾지 못했습니다' }

$action = New-ScheduledTaskAction -Execute $hostExe `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -Python `"$python`"" `
    -WorkingDirectory $Root

# 부팅 직후 + 5분마다. start-services.ps1 은 이미 떠 있으면 아무것도 하지 않으므로
# 반복이 안전하다. 낮에 프로세스가 죽어도 5분 안에 다시 뜬다.
$atStartup = New-ScheduledTaskTrigger -AtStartup
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Minutes 5)

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask -TaskName $TaskName -Action $action `
    -Trigger @($atStartup, $repeat) -Principal $principal -Settings $settings -Force | Out-Null

Write-Host "Registered: $TaskName" -ForegroundColor Green
Write-Host "  at startup + every 5 min, as $user"
Write-Host "  python: $python"
Write-Host "  check:  Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo"
