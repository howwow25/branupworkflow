"""새로고침 버튼 옆에 새 대시보드(Ver2)로 가는 버튼 (2026-12-08 사용자 요청)."""
import dashboard_html


def test_Ver2_로_가는_버튼():
    html = dashboard_html.render()
    assert 'class="ver-switch" href="/branup/branup-watcher2/"' in html
    i = html.index('class="refresh-btn"')
    assert html.index('class="ver-switch"') > i     # 새로고침 옆
