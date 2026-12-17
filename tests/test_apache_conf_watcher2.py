"""watcher2 의 아파치 설정 (`apache-branup-watcher2.conf`).

기존 설정(`apache-branup-watcher.conf`)과 같은 규칙을 지킨다 — 파일은 `<Directory>`
로 막고 주소 공간(`<Location*>`)에는 걸지 않는다(test_apache_conf.py 의 2026-11-08 사고).
다른 점은 둘: API 프록시를 **이 파일이 직접** 건다(기존 것은 서버 설정에 있다),
그리고 서버의 허용 목록(`branup-security.conf`)이 이 폴더를 덮는지 모르므로
여기 차단이 **유일한 보호**일 수 있다.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONF = (ROOT / "apache-branup-watcher2.conf").read_text(encoding="utf-8")
LIVE = "\n".join(ln for ln in CONF.splitlines() if not ln.lstrip().startswith("#"))
DIR = "C:/Bitnami/redmine-4.1.1-3/apache2/htdocs/branup/branup-watcher2"


def test_화면도_api_도_8801_을_거친다():
    """2026-12-17 — 화면도 서버 프로그램이 로그인을 확인한 뒤 내준다(접근권한_설계.md).
    아파치가 구운 파일을 직접 내주면 로그인 없이 모든 업무가 보인다."""
    assert re.search(r'^ProxyPass\s+"/branup/branup-watcher2/"\s+"http://127\.0\.0\.1:8801/"',
                     LIVE, re.M)
    assert re.search(r'^ProxyPassReverse\s+"/branup/branup-watcher2/"\s+"http://127\.0\.0\.1:8801/"',
                     LIVE, re.M)
    # api/ 만 넘기던 옛 줄은 없다 — 남아 있으면 화면은 여전히 아파치가 내준다
    assert "/branup/branup-watcher2/api/" not in LIVE


def test_빗금_없는_주소는_빗금으로():
    assert re.search(r'^RedirectMatch\s+301\s+"\^/branup/branup-watcher2\$"\s+"/branup/branup-watcher2/"',
                     LIVE, re.M)


def test_기존_서비스의_길은_건드리지_않는다():
    assert "8800" not in LIVE
    assert "/branup/branup-watcher/" not in LIVE


def test_주소_공간에_거는_차단이_없다():
    assert "<Location" not in LIVE


def test_폴더는_통째로_막는다():
    """구운 화면·소스·비밀 — 아파치는 이 폴더의 어떤 파일도 직접 내주지 않는다.
    프록시로 넘기는 주소에는 <Directory> 가 닿지 않으니 앱의 길은 그대로다."""
    m = re.search(rf'<Directory "{re.escape(DIR)}">\s*Require all denied\s*</Directory>', LIVE)
    assert m, "폴더 전체 차단이 없다"
    assert "<FilesMatch" not in LIVE


def test_캐시_머리는_서버가_붙인다():
    """아파치가 파일을 내주지 않으니 Header 줄은 쓸모없다 — 서버 프로그램이 붙인다."""
    assert "Header set Cache-Control" not in LIVE
    src = (ROOT / "api_server.py").read_text(encoding="utf-8")
    assert '"Cache-Control", "no-cache, no-store, must-revalidate"' in src
