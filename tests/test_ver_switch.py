"""「← Ver1 / Ver2 →」 단추는 없다 — Ver1 을 닫았다 (2026-12-17)."""
import dashboard_html


def test_Ver1_Ver2_단추가_없다(monkeypatch):
    for role in ("", "secondary"):
        monkeypatch.setenv("BRANUP_ROLE", role)
        assert 'class="ver-switch"' not in dashboard_html.render()
