"""인스턴스 역할 — 같은 DB 를 쓰는 두 번째 서비스(watcher2)가 기존을 건드리지 않는가.

환경변수가 없으면 **지금과 똑같이** 돌아야 한다(기존 서비스는 이 값을 모른다).
"""
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import api_server
import db
import role

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR",
              "BRANUP_PEER_PORT", "BRANUP_PEER_API_BASE"):
        monkeypatch.delenv(k, raising=False)


def test_기본값은_지금과_같다(tmp_path):
    assert role.is_secondary() is False
    assert role.web_dir(tmp_path / "data") == tmp_path
    assert role.peer_bake_command() is None


def test_화면_폴더를_따로_줄_수_있다(monkeypatch, tmp_path):
    monkeypatch.setenv("BRANUP_WEB_DIR", str(tmp_path / "web"))
    assert role.web_dir(tmp_path / "data") == tmp_path / "web"


def test_짝_굽기는_기존_설정으로(monkeypatch, tmp_path):
    peer = tmp_path / "branup-watcher"
    monkeypatch.setenv("BRANUP_ROLE", "secondary")
    monkeypatch.setenv("BRANUP_WEB_DIR", str(tmp_path / "w2"))
    monkeypatch.setenv("BRANUP_PEER_DIR", str(peer))
    cmd, env = role.peer_bake_command()
    assert Path(cmd[-1]) == peer / "dashboard_html.py"
    assert Path(env["BRANUP_DATA_DIR"]) == peer / "data"
    assert env["BRANUP_API_PORT"] == "8800"
    assert env["BRANUP_API_BASE"] == "/branup/branup-watcher/api"
    assert env["BRANUP_SKIP_BACKFILL"] == "1"
    # 내 설정이 새어 들어가면 기존 화면이 watcher2 처럼 구워진다
    for k in ("BRANUP_ROLE", "BRANUP_WEB_DIR", "BRANUP_PEER_DIR"):
        assert k not in env


def test_디비_지문은_업무가_바뀌면_바뀐다():
    room = db.upsert_room("role-room", "web", "역할 시험")
    t = db.create_task(room["id"], title="지문")
    conn = db.get_conn()
    before = role.db_fingerprint(conn)
    db.update_task(t["id"], title="지문2")
    assert role.db_fingerprint(db.get_conn()) != before


def test_굽기는_화면_폴더에만_쓴다(tmp_path):
    data = tmp_path / "data"
    web = tmp_path / "web"
    web.mkdir()
    env = {**os.environ, "BRANUP_DATA_DIR": str(data),
           "BRANUP_WEB_DIR": str(web), "BRANUP_SKIP_BACKFILL": "1",
           "PYTHONIOENCODING": "utf-8"}
    env.pop("BRANUP_API_URL", None)
    r = subprocess.run([sys.executable, str(ROOT / "dashboard_html.py")],
                       env=env, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert (web / "index.html").exists()
    assert (web / "dashboard.html").exists()
    assert not (tmp_path / "index.html").exists()
    assert not (data / "dashboard.html").exists()


# ── 반복 보충은 기존 서비스만 ───────────────────────────

@pytest.fixture()
def base(monkeypatch):
    monkeypatch.setattr(api_server.APIHandler, "_refresh_dashboard",
                        lambda self: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), api_server.APIHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _count_backfill(monkeypatch):
    calls = []
    monkeypatch.setattr(api_server, "backfill_series",
                        lambda: calls.append(1) or 0)
    return calls


def _get(url):
    with urllib.request.urlopen(url) as r:
        return json.loads(r.read().decode("utf-8"))


def test_기존_서비스는_목록에서_반복을_채운다(monkeypatch, base):
    calls = _count_backfill(monkeypatch)
    _get(base + "/api/tasks/list")
    assert len(calls) == 1


def test_watcher2_는_목록에서_반복을_채우지_않는다(monkeypatch, base):
    calls = _count_backfill(monkeypatch)
    monkeypatch.setenv("BRANUP_ROLE", "secondary")
    _get(base + "/api/tasks/list")
    assert calls == []


def test_watcher2_는_텔레그램_길을_막는다(monkeypatch, base):
    monkeypatch.setenv("BRANUP_ROLE", "secondary")
    req = urllib.request.Request(
        base + "/api/agent", method="POST", data='{"text":"1번 완료"}'.encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403


def test_watcher2_도_주간리포트를_만든다(monkeypatch, base):
    """2026-12-10 — Ver2 로 옮기면서 주간리포트도 Ver2 에서 만든다. 텔레그램으로
    보내지 않고 내려받는 파일이라(api_server 의 전송은 꺼져 있다) 두 서비스가
    같은 방에 두 번 보낼 일이 없다."""
    monkeypatch.setenv("BRANUP_ROLE", "secondary")
    body = _get(base + "/api/weekly-report?assignee=" + urllib.parse.quote("강경철"))
    assert body["ok"] is True
    assert body["filename"].endswith(".md")
    with urllib.request.urlopen(
            base + "/api/reports/" + urllib.parse.quote(body["filename"])) as r:
        assert r.status == 200


def test_api_가_내주는_화면도_화면_폴더에서(monkeypatch, base, tmp_path):
    """watcher2 의 데이터 폴더는 기존 것이다 — 거기 dashboard.html 은 **기존 화면**이다."""
    (tmp_path / "dashboard.html").write_text("WATCHER2-PAGE", encoding="utf-8")
    monkeypatch.setenv("BRANUP_WEB_DIR", str(tmp_path))
    with urllib.request.urlopen(base + "/") as r:
        assert r.read().decode("utf-8") == "WATCHER2-PAGE"


def test_watcher2_는_굽기에서도_반복을_채우지_않는다(monkeypatch):
    """배포(update.ps1)는 굽기를 직접 돌린다 — 그때도 회차를 만들면 안 된다."""
    import dashboard_html
    calls = []
    monkeypatch.setattr(dashboard_html, "backfill_series",
                        lambda: calls.append(1) or 0)
    monkeypatch.delenv("BRANUP_SKIP_BACKFILL", raising=False)
    monkeypatch.setenv("BRANUP_ROLE", "secondary")
    dashboard_html.render()
    assert calls == []
    monkeypatch.delenv("BRANUP_ROLE")
    dashboard_html.render()
    assert calls == [1]
