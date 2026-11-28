import hashlib
import secrets
import socket
import sys
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from peerlink import jobs, server, store

from conftest import TOKEN, wait


# ---- store ----

@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a/../../x", "a//b", "", "a\\b", "C:x", ".", "a/./b"])
def test_inbox_rejects_bad_names(bad):
    with pytest.raises(ValueError):
        store.inbox_path(bad)


def test_inbox_rejects_symlink_escape(tmp_path):
    try:
        (store.INBOX / "link").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("no symlink permission (Windows)")
    with pytest.raises(ValueError):
        store.inbox_path("link/x")


def test_pair_code_same_on_both_sides():
    assert store.pair_code("aa", "bb") == store.pair_code("bb", "aa") != store.pair_code("aa", "bc")


def test_bad_policy_value_ignored():
    store.write_json(store.POLICY, {"host": "auto-yolo", "evil": "auto"})
    assert store.policy()["host"] == "approve" and "evil" not in store.policy()
    store.POLICY.unlink()


# ---- server guard ----

def test_no_token_401(paired):
    assert TestClient(server.app, client=("192.168.1.5", 1)).get("/status").status_code == 401


def test_wrong_token_401(paired):
    c = TestClient(server.app, client=("192.168.1.5", 1), headers={"Authorization": "Bearer nope"})
    assert c.get("/status").status_code == 401


def test_public_ip_refused(paired):
    c = TestClient(server.app, client=("8.8.8.8", 1), headers={"Authorization": f"Bearer {TOKEN}"})
    assert c.get("/status").status_code == 403


def test_paused_503(paired):
    store.PAUSED.touch()
    assert paired.get("/files").status_code == 503


def test_policy_off_403(paired):
    store.set_policy("sandbox", "off")
    assert paired.post("/jobs", json={"kind": "sandbox", "command": "ls"}).status_code == 403


def test_no_http_route_can_change_policy_or_approve():
    paths = {r.path for r in server.app.routes}
    assert not any(w in p for p in paths for w in ("policy", "approve", "pause", "unpair", "decide"))


# ---- files ----

def test_file_roundtrip(paired):
    data = secrets.token_bytes(5000)
    r = paired.put("/files/proj/a.bin", content=data, headers={"X-SHA256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 200, r.text
    got = paired.get("/files/proj/a.bin")
    assert got.content == data and got.headers["x-sha256"] == hashlib.sha256(data).hexdigest()
    assert {"name": "proj/a.bin", "bytes": 5000} in paired.get("/files").json()


def test_hash_mismatch_leaves_nothing(paired):
    r = paired.put("/files/bad.bin", content=b"hello", headers={"X-SHA256": "0" * 64})
    assert r.status_code == 400
    assert not list(store.INBOX.glob("*bad.bin*"))


def test_traversal_upload_refused(paired):
    r = paired.put("/files/..%2Fescape", content=b"x", headers={"X-SHA256": hashlib.sha256(b"x").hexdigest()})
    assert r.status_code in (400, 404)
    assert not (store.INBOX.parent / "escape").exists()


# ---- jobs ----

def test_host_job_needs_approval_then_runs(paired):
    j = paired.post("/jobs", json={"kind": "host", "command": "echo hi-from-host", "why": "test"}).json()
    assert j["status"] == "awaiting_approval"
    jobs.decide(j["id"], True)
    done = wait(j["id"], paired)
    assert done["status"] == "done" and "hi-from-host" in done["log_tail"]


def test_denied_job_never_runs(paired):
    marker = store.INBOX / "host" / "ran"
    j = paired.post("/jobs", json={"kind": "host", "command": f"touch {marker}", "why": "test"}).json()
    jobs.decide(j["id"], False)
    assert wait(j["id"], paired)["status"] == "cancelled"
    assert not marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="posix sleep")
def test_cancel_kills_running_job(paired):
    store.set_policy("host", "auto")
    j = paired.post("/jobs", json={"kind": "host", "command": "sleep 30", "why": "t"}).json()
    wait(j["id"], paired, until=("running",))
    paired.delete(f"/jobs/{j['id']}")
    assert wait(j["id"], paired)["status"] == "cancelled"


def test_unknown_agent_rejected(paired):
    assert paired.post("/jobs", json={"kind": "agent", "agent": "rm", "task": "x"}).status_code == 400


def test_failed_job_reports_error(paired):
    store.set_setting("mode", "bypass")
    j = paired.post("/jobs", json={"kind": "host", "command": "exit 3", "why": "t"}).json()
    done = wait(j["id"], paired)
    assert done["status"] == "failed" and "exit code 3" in done["error"]


# ---- real TLS with pinning ----

def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_tls_pinning_end_to_end(paired):
    import uvicorn
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, ssl_keyfile=str(store.KEY),
                                        ssl_certfile=str(store.CERT), log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    try:
        ok = httpx.get(f"https://127.0.0.1:{port}/hello", verify=store.client_ctx(store.my_cert()))
        assert ok.json()["fp"] == store.fingerprint(store.my_cert())
        # a different (attacker) cert must not be trusted
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        import datetime
        k = ec.generate_private_key(ec.SECP256R1())
        n = x509.Name([])
        other = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key())
                 .serial_number(1).not_valid_before(datetime.datetime(2020, 1, 1))
                 .not_valid_after(datetime.datetime(2040, 1, 1))
                 .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                 .sign(k, hashes.SHA256())).public_bytes(serialization.Encoding.PEM).decode()
        with pytest.raises(httpx.ConnectError):
            httpx.get(f"https://127.0.0.1:{port}/hello", verify=store.client_ctx(other))
    finally:
        srv.should_exit = True


# ---- Tailscale ----

TS_STATUS = '''{"Self": {"HostName": "laptop", "TailscaleIPs": ["100.101.1.1"]},
 "Peer": {"nodekey:a": {"HostName": "desktop", "Online": true, "TailscaleIPs": ["100.88.2.3", "fd7a:115c:a1e0::3"]},
          "nodekey:b": {"HostName": "phone", "Online": false, "TailscaleIPs": ["100.77.0.9"]}}}'''


def test_tailscale_peers_lists_online_ipv4_only():
    assert server.tailscale_peers(TS_STATUS) == [{"name": "desktop", "ip": "100.88.2.3"}]
    assert server.tailscale_peers("not json") == []


def test_tailscale_address_allowed_public_still_refused(paired):
    ok = TestClient(server.app, client=("100.88.2.3", 1), headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.get("/files").status_code == 200
    assert not server._private("100.128.0.1")  # just outside 100.64.0.0/10


def test_seen_remembers_both_routes_to_paired_peer(paired):
    fp = store.peer()["fp"]
    server._seen(fp, "other", "100.88.2.3", store.PORT, "tailscale")
    server._seen(fp, "other", "192.168.1.9", store.PORT, "wifi")
    p = store.peer()
    assert p["ip"] == "127.0.0.1" and {"100.88.2.3", "192.168.1.9"} <= set(p["addrs"])


def test_client_falls_back_to_next_address():
    from peerlink import mcp_server
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    try:
        p = {"ip": "127.0.0.2", "port": s.getsockname()[1], "addrs": ["127.0.0.1"]}
        assert mcp_server._reachable(p) == "127.0.0.1"
    finally:
        s.close()
