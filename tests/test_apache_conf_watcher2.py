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


def test_api_는_8801_로_간다():
    assert re.search(r'^ProxyPass\s+"/branup/branup-watcher2/api/"\s+"http://127\.0\.0\.1:8801/api/"',
                     LIVE, re.M)
    assert re.search(r'^ProxyPassReverse\s+"/branup/branup-watcher2/api/"\s+"http://127\.0\.0\.1:8801/api/"',
                     LIVE, re.M)


def test_기존_서비스의_길은_건드리지_않는다():
    assert "8800" not in LIVE
    assert "/branup/branup-watcher/" not in LIVE


def test_주소_공간에_거는_차단이_없다():
    assert "<Location" not in LIVE


def test_소스와_비밀_파일을_막는다():
    assert f'<Directory "{DIR}">' in LIVE
    m = re.search(r'<FilesMatch "\\.\(([^)]*)\)\$">\s*Require all denied', LIVE)
    assert m, "확장자 차단이 없다"
    for ext in ("env", "session", "py", "ps1", "md", "db", "log"):
        assert ext in m.group(1).split("|"), ext
    dm = re.search(r'<DirectoryMatch "\^C:/Bitnami/redmine-4\\.1\\.1-3/apache2/htdocs/branup/branup-watcher2/\(([^)]*)\)', LIVE)
    assert dm, "폴더 차단이 없다"
    for d in ("db", "files", "tests", "docs", "logs", "deploy", r"\.git", "data"):
        assert d in dm.group(1).split("|"), d


def test_구운_화면은_캐시하지_않게():
    assert 'Header set Cache-Control "no-cache, must-revalidate"' in LIVE
