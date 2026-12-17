"""Ver1 을 닫으면서 함께 막는 구멍들 (2026-12-17, portal docs/접근권한_설계.md)."""
import re
import subprocess
import urllib.error
import urllib.request
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import api_server

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def base(monkeypatch):
    monkeypatch.setattr(api_server.APIHandler, "_refresh_dashboard", lambda self: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), api_server.APIHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _code(url):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_보고서_이름으로_폴더_밖을_못_읽는다(base):
    reports = Path(api_server.DATA_DIR) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / "ok.md").write_text("# ok", encoding="utf-8")
    (Path(api_server.DATA_DIR) / "secret.md").write_text("비밀", encoding="utf-8")
    assert _code(base + "/api/reports/ok.md") == 200
    assert _code(base + "/api/reports/..%5Csecret.md") == 400
    assert _code(base + "/api/reports/..%2Fsecret.md") == 400
    assert _code(base + "/api/reports/a%5C..%5C..%5Csecret.md") == 400


def test_서버는_127_에만_묶인다():
    src = (ROOT / "api_server.py").read_text(encoding="utf-8")
    assert '("0.0.0.0", PORT)' not in src
    assert 'os.environ.get("BRANUP_BIND", "127.0.0.1")' in src


def test_시험_인스턴스는_8802():
    src = (ROOT / "update-test.ps1").read_text(encoding="utf-8")
    assert "8801" not in src
    assert '$env:BRANUP_API_PORT = "8802"' in src


def test_텔레그램_비밀이_저장소에_없다():
    out = subprocess.run(["git", "-c", "safe.directory=*", "ls-files"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.split()
    leaked = [f for f in out if f.endswith((".session", ".telethon.env")) or f == ".telethon.env"]
    assert leaked == []
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert re.search(r"^\.telethon\.env$", ignore, re.M)
    assert re.search(r"^\*\.session$", ignore, re.M)
