"""화면이 로그인·권한을 따른다 (2026-12-17, portal docs/접근권한_설계.md).

- 401 이면 대문 로그인으로 보내고 돌아올 자리를 `next` 로 넘긴다.
- 403 이면 서버가 말한 까닭을 보인다.
- 나는 누구인가는 이 서버의 `/api/me` 한 곳에서 — 대문에 따로 묻지 않는다.
- 관리자 판단은 서버가 준 `ME.admin` 으로. 이름 목록(`roster.MANAGERS`)과
  필터 단추 글자(`_editor`)는 쓰지 않는다 — 아무나 고를 수 있었다.
"""
import re

import dashboard_html


def _html():
    return dashboard_html.render()


def _script(html):
    return html[html.index("<script>"):]


def test_fetch_를_감싸_401_은_로그인으로():
    s = _script(_html())
    assert "window.fetch = function" in s
    assert "'/branup/portal/login?next=' + encodeURIComponent(location.pathname + location.search)" in s
    # 다른 스크립트보다 먼저 — 처음 부르는 fetch 부터 걸려야 한다
    assert s.index("window.fetch = function") < s.index("fetch(url + '/agent'")


def test_403_은_서버의_까닭을_보인다():
    s = _script(_html())
    assert "r.status === 403" in s
    assert ".clone().json()" in s


def test_나는_누구는_이_서버의_me_로():
    s = _script(_html())
    assert "API + '/me'" in s
    assert "/auth/me" not in s
    assert "/auth/watcher-name" not in s


def test_관리자_이름목록과_editor_를_쓰지_않는다():
    h = _html()
    assert "_editor" not in h
    assert not re.search(r"var managers\s*=", h)


def test_업무창은_서버가_준_can_으로_잠근다():
    s = _script(_html())
    assert "function applyTaskPermission(" in s
    assert "task.can" in s
    assert "applyTaskPermission(modalEl, task)" in s


def test_프로젝트창은_ME_admin_이나_담당자일_때만_고친다():
    s = _script(_html())
    assert "function canEditProject(" in s
    assert "ME.admin" in s


def _fn(s, name):
    i = s.index("function " + name + "(")
    j = s.index("\nfunction ", i + 1)
    return s[i:j]


def test_모두_업무_완료는_고친_것이_있을_때만_저장한다():
    """완료 버튼이 늘 전체 저장(PATCH)을 먼저 보내, 진행만 되는 사람에게 가짜 403 경고가 떴다."""
    f = _fn(_script(_html()), "completeTask")
    assert "taskEditsDirty(" in f


def test_가져가기는_담당자만_보낸다():
    """가져가기(ro + claim)는 담당자 하나만, 범위 없이 보낸다 — 날짜 형식 차이로 막히지
    않게, 「이후 모두」로 남의 회차까지 번지지 않게."""
    s = _script(_html())
    f = _fn(s, "doSaveTask")
    assert "classList.contains('ro')" in f
    assert "data = {{ assignee: data.assignee }}".replace("{{", "{").replace("}}", "}") in f
    g = _fn(s, "saveTask")
    assert "classList.contains('ro')" in g
