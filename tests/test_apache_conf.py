r"""아파치 설정이 **앱의 길**을 막지 않는가. (`apache-branup-watcher.conf`)

## 실제로 일어난 일 (2026-11-08)

쓰던 주간리포트가 갑자기 **403 Forbidden** 으로 죽었다. 파이썬 코드는 아무도
안 건드렸다. 원인은 전날 더한 아파치 한 줄이었다:

    <LocationMatch "^/branup/branup-watcher/.*(\.env|...|\.md|...)$">
        Require all denied

주간리포트는 `{이름}_{주}.md` 파일이고(`weekly_report.py`), 화면은 그것을

    /branup/branup-watcher/api/reports/이향석_2026-W45.md

로 받는다. **`/api/` 는 8800 포트의 앱으로 가는 프록시다.** `<Location*>` 은
디스크가 아니라 **주소 공간**에 걸리므로 프록시로 넘기기 **전에** 막는다.
소스 파일을 가리려던 규칙이 앱의 기능을 껐다.

같은 길의 `.txt` 는 404 였다 — 앱이 답했다는 뜻이다. **확장자 하나로
갈렸다.** 증상이 "권한 문제" 로 보여서 앱을 먼저 의심하게 된다.

## 그래서 규칙

막을 것이 **파일**이면 `<Directory>` · `<FilesMatch>` 로 막는다. 그 둘은
디스크 위의 파일에만 걸리고, 프록시로 넘어가는 주소에는 **구조적으로 닿을 수
없다.** 같은 일을 하면서 앱의 길을 밟지 않는다.

## 2026-12-17 Ver1 을 닫았다 (portal docs/접근권한_설계.md)

Ver1 주소는 전부 watcher2 로 넘기고(301) 폴더는 통째로 막는다. 구운 index.html
에는 로그인 없이 모든 업무가 들어 있었다. 위 규칙(주소 공간에 거는 차단 금지)은
그대로다 — 넘기는 규칙이 watcher2 의 길을 잡으면 안 된다.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONF = ROOT / "apache-branup-watcher.conf"
DIR = "C:/Bitnami/redmine-4.1.1-3/apache2/htdocs/branup/branup-watcher"

#: watcher2 화면이 실제로 부르는 주소들. Ver1 의 넘기기 규칙에 걸리면 안 된다.
APP_PATHS = (
    "/branup/branup-watcher2/",
    "/branup/branup-watcher2/api/reports/이향석_2026-W45.md",
    "/branup/branup-watcher2/api/files/565ea2c8-8fda-4070-83a5-5b48a827bfb1",
    "/branup/branup-watcher2/api/tasks/list",
)


def _conf() -> str:
    """**주석을 떼고** 돌려준다.

    이 설정에는 사고 기록이 주석으로 들어 있고, 거기에 사고를 낸 규칙이
    **글자 그대로** 적혀 있다. 떼지 않으면 시험이 설명문을 설정으로 읽고
    영원히 빨갛다 - 그러면 주석을 지우는 쪽으로 고치게 되는데, 그건 가장
    값진 것을 버리는 일이다.
    """
    return "\n".join(
        ln for ln in CONF.read_text(encoding="utf-8").splitlines()
        if not ln.lstrip().startswith("#")
    )


def test_설정_파일이_있다():
    # 이 시험이 아무것도 검사하지 않은 채 조용히 통과하면 안 된다.
    assert CONF.exists(), f"{CONF.name} 이 사라졌다 - 시험이 무의미해졌는지 보라"


def test_주소_공간에_거는_차단이_없다():
    """`<Location>` · `<LocationMatch>` 로는 막지 않는다 — 2026-11-08 의 사고 그 자체."""
    bad = re.findall(r"<Location(?:Match)?\b[^>]*>", _conf())
    assert not bad, (
        "주소 공간에 거는 차단이 있다: " + ", ".join(bad)
        + " — 파일을 막으려면 <Directory> 를 쓴다."
    )


def _redirect():
    m = re.search(r'^RedirectMatch\s+301\s+"([^"]+)"\s+"([^"]+)"', _conf(), re.M)
    assert m, "Ver1 → watcher2 넘기기가 없다"
    return m.group(1), m.group(2)


def test_Ver1_주소는_watcher2_로_넘어간다():
    pat, to = _redirect()
    for path, want in (("/branup/branup-watcher/", "/branup/branup-watcher2/"),
                       ("/branup/branup-watcher", "/branup/branup-watcher2"),
                       ("/branup/branup-watcher/index.html",
                        "/branup/branup-watcher2/index.html")):
        m = re.search(pat, path)
        assert m, path
        assert m.expand(to.replace("$1", r"\1")) == want


def test_넘기기가_watcher2_의_길을_잡지_않는다():
    pat, _ = _redirect()
    for p in [pat] + re.findall(r"RewriteRule\s+(\S+)", _conf()):
        for path in APP_PATHS:
            assert not re.search(p, path), f"규칙 {p!r} 이 {path!r} 를 잡는다"


def test_폴더는_통째로_막는다():
    """구운 화면·소스·비밀(`.telethon.env`, `*.session`) — 전부."""
    assert re.search(rf'<Directory "{re.escape(DIR)}">\s*Require all denied\s*</Directory>',
                     _conf()), "폴더 전체 차단이 없다"
    assert "<FilesMatch" not in _conf()
