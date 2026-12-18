# 이 폴더가 어느 인스턴스인가 - 기존 업무 대시보드(branup-watcher) 또는 watcher2.
#
#   update.ps1 과 deploy\start-services.ps1 · deploy\register-tasks.ps1 이 **점-소싱**한다.
#   값은 여기 한 곳에만 둔다 - 배포가 띄운 서버와 재부팅이 띄운 서버가 같게 돌아야 한다
#   (tests/test_boot_scripts.py).
#
# ## watcher2 (2026-12-08)
#
# 같은 저장소의 watcher2 브랜치를 htdocs\branup\branup-watcher2 에 clone 해 둔 것이다.
# **업무 DB 는 기존 것을 같이 쓴다** - 데이터 폴더가 형제 branup-watcher\data 다.
# 화면은 자기 폴더에 굽는다(BRANUP_WEB_DIR).
#
# 2026-12-17 Ver1 을 닫았다(포털 docs/접근권한_설계.md) - watcher2 가 이제 **주 인스턴스**다.
# 반복 보충과 텔레그램을 맡고(BRANUP_ROLE 없음), Ver1 화면은 굽지 않는다(BRANUP_PEER_DIR 없음).
# 기존 8800 서버(Watcher-Startup)는 끄고 써야 반복 회차가 두 번 생기지 않는다.
#
# ## 포트와 주소는 셸 값을 믿지 않는다
#
# 예전에는 셸에 이미 있으면 그대로 썼다. 인스턴스가 둘이 되면서 **한 관리자 창에서
# 기존 update.ps1 을 돌린 뒤 watcher2 의 update.ps1 을 돌리면** 앞의 8800 이 남아
# watcher2 가 기존 API 를 죽이고 그 포트를 잡는다. 그래서 폴더로만 정한다.
#
# 이 파일이 정하는 PowerShell 변수: $InstanceRoot $InstanceName $Port $TaskName $Branch $DashboardUrl

$InstanceRoot = Split-Path -Parent $PSScriptRoot
$InstanceName = Split-Path -Leaf $InstanceRoot

if ($InstanceName -eq 'branup-watcher2') {
    $PeerRoot = Join-Path (Split-Path -Parent $InstanceRoot) 'branup-watcher'
    $PeerDb = Join-Path $PeerRoot 'data\db\branup.db'
    if (-not (Test-Path $PeerDb)) {
        throw "기존 업무 DB 가 없습니다: $PeerDb  (watcher2 는 기존 branup-watcher 의 DB 를 같이 씁니다)"
    }
    # 같은 창에 남은 옛 값이 secondary 로 되돌리지 않게 지운다
    foreach ($v in 'BRANUP_ROLE', 'BRANUP_PEER_DIR') {
        Remove-Item "Env:$v" -ErrorAction SilentlyContinue
    }
    $env:BRANUP_DATA_DIR = Join-Path $PeerRoot 'data'
    $env:BRANUP_WEB_DIR = $InstanceRoot
    $env:BRANUP_API_PORT = '8801'
    $env:BRANUP_API_BASE = '/branup/branup-watcher2/api'
    $TaskName = 'Watcher2-Startup'
    $Branch = 'watcher2'
    $DashboardUrl = 'http://toffer.co.kr/branup/branup-watcher2/'
} else {
    # 기존 서비스. 데이터 폴더는 이 폴더의 data 로 **무조건** 고정한다 - 비면 dashboard_html
    # 이 기본 폴백(빈 DB)으로 굽고 api_server 도 빈 DB 를 읽어 업무가 전부 사라진 것처럼
    # 보인다(2026-11 확인: Machine/User 환경변수가 둘 다 비어 있었다).
    $env:BRANUP_DATA_DIR = Join-Path $InstanceRoot 'data'
    foreach ($v in 'BRANUP_ROLE', 'BRANUP_WEB_DIR', 'BRANUP_PEER_DIR') {
        Remove-Item "Env:$v" -ErrorAction SilentlyContinue
    }
    $env:BRANUP_API_PORT = '8800'
    $env:BRANUP_API_BASE = '/branup/branup-watcher/api'
    $TaskName = 'Watcher-Startup'
    $Branch = 'main'
    $DashboardUrl = 'http://toffer.co.kr/branup/branup-watcher/'
}
$Port = [int]$env:BRANUP_API_PORT

# ## 서비스 열쇠는 시스템 값을 다시 읽는다 (2026-12-18)
#
# 대문(포털)이 업무 목록을 읽을 때 싣는 열쇠다 - 포털 .env 의 WATCHER_SERVICE_KEY 와
# 같아야 한다. 시스템 환경변수(Machine)에 넣지만, **이미 열려 있던 창은 그 값을
# 모른다** - 창은 자기가 열릴 때의 환경을 들고 있다. 그 창에서 update.ps1 을 돌려
# 서버가 열쇠 없이 떴고, 포털의 오늘 계획이 업무를 하나도 못 읽었다.
# 재부팅 작업은 시스템 값을 읽으므로, 여기서도 같은 값을 읽어 둘을 맞춘다.
$MachineServiceKey = [Environment]::GetEnvironmentVariable('BRANUP_SERVICE_KEY', 'Machine')
if ($MachineServiceKey) { $env:BRANUP_SERVICE_KEY = $MachineServiceKey }
