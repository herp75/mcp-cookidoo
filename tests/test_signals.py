"""
The stdio server stops at once on SIGTERM and SIGINT. In a container it runs as
PID 1, which Linux gives no default action for SIGTERM, so without a handler
`docker stop` would wait 10 s and then kill it. Outside a container an
unhandled SIGTERM ends the process by the signal (a negative return code), so
return code 0 shows that the server's own handler ran.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_stdio_server_exits_at_once_on_stop_signal(signum, tmp_path):
    # No Cookidoo credentials and a throwaway home: starting needs no login.
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    proc = subprocess.Popen(
        [sys.executable, "server.py"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        }
        proc.stdin.write((json.dumps(init) + "\n").encode())
        proc.stdin.flush()
        # Signal only once the server has answered, so the handler is installed.
        # stdin stays open, as with a real client: only the signal can end it.
        assert json.loads(proc.stdout.readline())["id"] == 1
        sent = time.monotonic()
        proc.send_signal(signum)
        code = proc.wait(timeout=10)
        assert code == 0, proc.stderr.read().decode()[-500:]
        assert time.monotonic() - sent < 2
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
