"""업무 글이 화면의 스크립트를 끊지 않는다.

화면은 업무를 `<script>` 안의 JSON 으로 박고, 업무 간트에 제목을 HTML 로 넣는다.
제목에 `</script>` 나 태그를 쓰면 거기서 끊기고 뒤의 글이 **모든 사람의 화면에서**
스크립트로 돌았다. 업무 API 에는 로그인이 없다 (2026-12-08 watcher2 검토 중 발견).
"""
import dashboard_html
import db


def test_업무_글이_스크립트로_돌지_않는다():
    room = db.upsert_room("escape-room", "web", "escape")
    bad = "</script><script>window.__pwned=1</script>"
    db.create_task(room["id"], title="제목" + bad, assignee="이향석", summary=bad,
                   start_at="2026-12-01", due_at="2026-12-31")
    html = dashboard_html.render()
    assert "<script>window.__pwned" not in html
