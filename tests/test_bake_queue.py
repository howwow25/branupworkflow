"""굽는 중에 들어온 변경이 화면에서 빠지지 않는다.

굽기 프로세스가 이미 돌고 있으면 새로 띄우지 않고 건너뛰었다. 그런데 도는
굽기는 **시작할 때** DB 를 읽으므로, 그 뒤에 들어온 변경은 다음 변경이 올
때까지 화면에 안 나왔다 — 카드를 옮겼는데 새로고침해도 그대로인 것처럼 보였다.
이제 끝나면 한 번 더 굽는다(여러 번 와도 한 번).
"""
import sys
import time

import api_server


def test_굽는_중의_변경은_끝난_뒤_한_번_더_굽는다(monkeypatch):
    started = []
    real = api_server.subprocess_popen if hasattr(api_server, "subprocess_popen") else None
    import subprocess
    orig = subprocess.Popen

    def counting(cmd, **kw):
        started.append(time.monotonic())
        return orig(cmd, **kw)
    monkeypatch.setattr(subprocess, "Popen", counting)

    running = []
    cmd = [sys.executable, "-c", "import time; time.sleep(0.4)"]
    for _ in range(3):                      # 굽는 중에 변경 세 번
        api_server._spawn_bake(running, cmd, {})
    assert len(started) == 1
    deadline = time.monotonic() + 5
    while len(started) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.8)
    assert len(started) == 2                # 한 번 더 — 세 번이 아니라
    for p in running:
        p.wait()
