"""Two real PeerLink processes on this machine: pair over TLS from the CLI, then use the agent tools."""
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest

from peerlink import store


def _port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _env(tmp, name, port):
    return os.environ | {"PEERLINK_HOME": str(tmp / name / "home"), "PEERLINK_INBOX": str(tmp / name / "inbox"),
                         "PEERLINK_PORT": str(port), "PYTHONUTF8": "1"}


def _cli(env, *args, **kw):
    return subprocess.run([sys.executable, "-m", "peerlink", *args], env=env, capture_output=True, text=True,
                          timeout=120, **kw)


@pytest.fixture
def two_nodes(tmp_path):
    pa, pb = _port(), _port()
    ea, eb = _env(tmp_path, "a", pa), _env(tmp_path, "b", pb)
    assert _cli(eb, "mode", "bypass").returncode == 0
    procs = [subprocess.Popen([sys.executable, "-m", "peerlink", "serve"], env=e, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) for e in (ea, eb)]
    try:
        for port in (pa, pb):
            for _ in range(150):
                try:
                    httpx.get(f"https://127.0.0.1:{port}/hello", verify=False, timeout=1)  # noqa: S501 (probe only)
                    break
                except httpx.HTTPError:
                    time.sleep(0.1)
            else:
                pytest.fail(f"server on {port} did not start")
        yield ea, eb, pb, tmp_path
    finally:
        for p in procs:
            p.kill()
            p.wait()


def test_pair_from_cli_then_use_tools(two_nodes):
    ea, eb, pb, tmp = two_nodes
    pairing = subprocess.Popen([sys.executable, "-m", "peerlink", "pair", "127.0.0.1", str(pb)], env=ea,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    pending = tmp / "b" / "home" / "pending_pairs.json"
    for _ in range(100):
        got = store.read_json(pending) or []
        if got:
            break
        time.sleep(0.1)
    assert got, "pairing request never reached the worker"
    assert _cli(eb, "accept", "--code", got[0]["code"]).returncode == 0
    out, _ = pairing.communicate(timeout=60)
    assert pairing.returncode == 0 and "Paired with" in out and got[0]["code"] in out

    # a tiny web server for the download tool
    payload = os.urandom(50_000)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    (tmp / "hello.txt").write_text("hi from a")
    (tmp / "payload.bin").write_bytes(payload)
    script = f"""
import json, hashlib
from peerlink import mcp_server as m
payload = open({str(tmp / "payload.bin")!r}, "rb").read()
r = {{}}
r["status"] = m.peer_status()["mode"]
r["sent"] = m.send_file({str(tmp / "hello.txt")!r}, "e2e/hello.txt")["bytes"]
j = m.host_run("echo e2e-ok", "e2e test", timeout_s=60)
r["host"] = m.job_status(j["id"], 60)
d = m.download("http://127.0.0.1:{web.server_address[1]}/f", "e2e/dl.bin", hashlib.sha256(payload).hexdigest())
r["dl"] = m.job_status(d["id"], 60)["status"]
r["fetched"] = open(m.fetch_file("e2e/dl.bin", {str(tmp / "got")!r}), "rb").read() == payload
r["listed"] = sorted(f["name"] for f in m.list_files() if f["name"].startswith("e2e/"))
try:
    m.fetch_file("../../etc/passwd", {str(tmp)!r})
    r["escape"] = "NOT BLOCKED"
except Exception as e:
    r["escape"] = "blocked"
print(json.dumps(r))
"""
    (tmp / "client.py").write_text(script, encoding="utf-8")
    res = subprocess.run([sys.executable, str(tmp / "client.py")], env=ea, capture_output=True, text=True, timeout=180)
    web.shutdown()
    assert res.returncode == 0, res.stderr[-2000:]
    r = json.loads(res.stdout.strip().splitlines()[-1])
    assert r["status"] == "bypass" and r["sent"] == 9
    assert r["host"]["status"] == "done" and "e2e-ok" in r["host"]["log_tail"]
    assert r["dl"] == "done" and r["fetched"] is True
    assert r["listed"] == ["e2e/dl.bin", "e2e/hello.txt"]
    assert r["escape"] == "blocked"


def test_unpaired_caller_is_refused(two_nodes):
    _, _, pb, _ = two_nodes
    r = httpx.get(f"https://127.0.0.1:{pb}/status", verify=False, headers={"Authorization": "Bearer x" * 10})  # noqa: S501
    assert r.status_code == 401
