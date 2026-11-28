"""Modes, headless, time limits, persistence, shells, allowed folders, download, pairing queue."""
import hashlib
import http.server
import secrets
import shutil
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from conftest import wait
from peerlink import jobs, server, store

HOST = {"kind": "host", "command": "echo x", "why": "t"}


# ---- modes ----

def test_bad_settings_file_falls_back_to_manual():
    store.write_json(store.SETTINGS, {"mode": "yolo"})
    assert store.mode() == "manual"
    store.SETTINGS.unlink()


def test_mode_manual_host_needs_click(paired):
    j = paired.post("/jobs", json=HOST).json()
    assert j["status"] == "awaiting_approval"
    jobs.decide(j["id"], False)


def test_mode_locked_refuses_host_but_not_safe_actions(paired):
    store.set_setting("mode", "locked")
    r = paired.post("/jobs", json=HOST)
    assert r.status_code == 403 and "locked" in r.json()["detail"]
    assert paired.get("/files").status_code == 200


def test_mode_bypass_runs_host(paired):
    store.set_setting("mode", "bypass")
    j = paired.post("/jobs", json=HOST).json()
    assert wait(j["id"], paired)["status"] == "done"


def test_headless_manual_refuses_instead_of_waiting(paired):
    server.HEADLESS = True
    r = paired.post("/jobs", json=HOST)
    assert r.status_code == 403 and "headless" in r.json()["detail"]


def test_override_beats_mode(paired):
    store.set_setting("mode", "bypass")
    store.set_policy("host", "off")
    assert paired.post("/jobs", json=HOST).status_code == 403
    store.set_policy("host", "default")
    assert store.effective("host") == "auto"
    store.POLICY.unlink()


def test_settings_reject_bad_values(tmp_path):
    for key, value in [("mode", "yolo"), ("allowed_dirs", [str(tmp_path / "missing")]), ("token_in", "x")]:
        with pytest.raises(ValueError):
            store.set_setting(key, value)


def test_no_http_route_can_change_mode_or_settings():
    paths = {r.path for r in server.app.routes}
    assert not any(w in p for p in paths for w in ("mode", "setting", "allow", "policy", "answer", "accept"))


# ---- time limits, progress, persistence ----

@pytest.mark.skipif(sys.platform == "win32", reason="posix sleep")
def test_timeout_capped_and_message_mentions_partial(paired):
    store.set_setting("mode", "bypass")
    r = paired.post("/jobs", json=HOST | {"command": "sleep 5", "timeout_s": 10**9}).json()
    assert r["timeout_s"] == store.MAX_TIMEOUT_S
    paired.delete(f"/jobs/{r['id']}")
    j = paired.post("/jobs", json=HOST | {"command": "sleep 5", "timeout_s": 1}).json()
    done = wait(j["id"], paired)
    assert done["status"] == "failed" and "partial output may remain" in done["error"]
    assert done["elapsed_s"] >= 1


def test_bad_timeout_rejected(paired):
    store.set_setting("mode", "bypass")
    assert paired.post("/jobs", json=HOST | {"timeout_s": -5}).status_code == 400
    assert paired.post("/jobs", json=HOST | {"timeout_s": "9"}).status_code == 400


def test_jobs_survive_restart(paired):
    job = jobs.Job("host", {"command": "x"}, status="running", started=time.time())
    job.save()
    jobs.load_saved()
    j = paired.get(f"/jobs/{job.id}").json()
    assert j["status"] == "failed" and "restarted" in j["error"]


def test_approval_wait_and_timeout_messages_differ():
    err = str(jobs._timeout_error(jobs.Job("host", {}, timeout_s=7), "/x"))
    assert "7s time limit" in err and "approved" not in err


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell on Windows")
def test_powershell_quotes_roundtrip(paired):
    store.set_setting("mode", "bypass")
    cmd = '$a = "it' + "'" + 's"; Write-Output "q:$a `"x`" & | <>"'
    j = paired.post("/jobs", json=HOST | {"command": cmd, "shell": "powershell"}).json()
    done = wait(j["id"], paired, s=60)
    assert done["status"] == "done", done
    assert 'q:it' + "'" + 's "x" & | <>' in done["log_tail"]


def test_sh_shell_passes_command_unchanged(paired):
    if not shutil.which("sh"):
        pytest.skip("no sh")
    store.set_setting("mode", "bypass")
    j = paired.post("/jobs", json=HOST | {"command": "printf '%s' \"a'b\"", "shell": "sh"}).json()
    assert "a'b" in wait(j["id"], paired)["log_tail"]


def test_bad_shell_rejected(paired):
    assert paired.post("/jobs", json=HOST | {"shell": "bash -c"}).status_code == 400


# ---- allowed folders and read-only fs tools ----

def test_allowed_path_rejects_outside_and_symlink(tmp_path):
    outside, allowed = tmp_path / "outside", tmp_path / "models"
    outside.mkdir()
    allowed.mkdir()
    with pytest.raises(ValueError):
        store.allowed_path(str(outside / "x"))
    store.set_setting("allowed_dirs", [str(allowed)])
    assert store.allowed_path(str(allowed / "a.bin")) == (allowed / "a.bin").resolve()
    with pytest.raises(ValueError):
        store.allowed_path(str(allowed / ".." / "outside" / "x"))
    try:
        (allowed / "escape").symlink_to(outside, target_is_directory=True)
    except OSError:
        pass  # Windows without symlink rights
    else:
        with pytest.raises(ValueError):
            store.allowed_path(str(allowed / "escape" / "x"))
    store.SETTINGS.unlink()


def test_fs_list_and_hash_inside_only(paired, tmp_path):
    (store.INBOX / "fsx.txt").write_text("hi")
    assert "fsx.txt" in [e["name"] for e in paired.get("/fs/list").json()["entries"]]
    assert paired.get("/fs/list", params={"path": str(tmp_path)}).status_code == 400
    h = paired.get("/fs/hash", params={"path": "fsx.txt"}).json()
    assert h["sha256"] == hashlib.sha256(b"hi").hexdigest()
    assert paired.get("/fs/ps").status_code == 200


# ---- download ----

@pytest.fixture
def file_server():
    """/data honours Range; /norange always sends the whole file with 200."""
    data = secrets.token_bytes(300_000)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            rng = self.headers.get("Range")
            if self.path == "/data" and rng:
                start = int(rng.split("=")[1].rstrip("-"))
                if start >= len(data):
                    self.send_response(416)
                    self.end_headers()
                    return
                self.send_response(206)
                body = data[start:]
            else:
                self.send_response(200)
                body = data
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (store.INBOX / "dl").mkdir(exist_ok=True)
    yield f"http://127.0.0.1:{srv.server_address[1]}", data
    srv.shutdown()


def test_download_resumes_with_range(paired, file_server):
    url, data = file_server
    (store.INBOX / "dl" / "a.bin.part").write_bytes(data[:1000])
    j = paired.post("/jobs", json={"kind": "download", "url": url + "/data", "dest": "dl/a.bin",
                                   "sha256": hashlib.sha256(data).hexdigest()}).json()
    done = wait(j["id"], paired)
    assert done["status"] == "done", done
    assert (store.INBOX / "dl" / "a.bin").read_bytes() == data
    assert done["progress"]["bytes"] == len(data)


def test_download_restarts_when_range_ignored(paired, file_server):
    url, data = file_server
    (store.INBOX / "dl" / "b.bin.part").write_bytes(b"garbage")
    j = paired.post("/jobs", json={"kind": "download", "url": url + "/norange", "dest": "dl/b.bin"}).json()
    assert wait(j["id"], paired)["status"] == "done"
    assert (store.INBOX / "dl" / "b.bin").read_bytes() == data


def test_download_hash_mismatch_keeps_nothing(paired, file_server):
    url, _ = file_server
    j = paired.post("/jobs", json={"kind": "download", "url": url + "/data", "dest": "dl/c.bin",
                                   "sha256": "0" * 64}).json()
    done = wait(j["id"], paired)
    assert done["status"] == "failed" and "mismatch" in done["error"]
    assert not list((store.INBOX / "dl").glob("c.bin*"))


def test_download_refuses_bad_dest_and_scheme(paired, tmp_path):
    r = paired.post("/jobs", json={"kind": "download", "url": "http://x/y", "dest": str(tmp_path / "z")})
    assert r.status_code == 400
    j = paired.post("/jobs", json={"kind": "download", "url": "file:///etc/passwd", "dest": "dl/p"}).json()
    assert wait(j["id"], paired)["status"] == "failed"


def test_download_never_overwrites(paired, file_server):
    url, _ = file_server
    (store.INBOX / "keep.bin").write_bytes(b"mine")
    j = paired.post("/jobs", json={"kind": "download", "url": url + "/data", "dest": "keep.bin"}).json()
    assert wait(j["id"], paired)["status"] == "failed"
    assert (store.INBOX / "keep.bin").read_bytes() == b"mine"


# ---- pairing queue ----

def test_pair_queue_one_per_ip_and_capped(monkeypatch):
    monkeypatch.setattr(server, "PAIR_WAIT_S", 1)
    body = {"cert": store.my_cert(), "token": "k" * 40, "name": "x"}
    results, peak = [], []

    def ask(ip):
        results.append(TestClient(server.app, client=(ip, 1)).post("/pair", json=body).status_code)

    threads = [threading.Thread(target=ask, args=(f"192.168.1.{i % 6}",)) for i in range(8)]
    for t in threads:
        t.start()
        time.sleep(0.05)
        peak.append(len([r for r in server.pending_pairs.values() if r["ok"] is None]))
    for t in threads:
        t.join()
    assert max(peak) <= server.MAX_PENDING
    assert results == [403] * 8  # nobody accepted
    assert server.pending_pairs == {} and store.read_json(server.PENDING_FILE) == []


def test_pair_file_answer_accepts(monkeypatch):
    """Headless `peerlink accept` answers by writing ANSWERS/<id>."""
    body = {"cert": store.my_cert(), "token": "k" * 40, "name": "cli"}
    out = {}
    t = threading.Thread(target=lambda: out.update(r=TestClient(server.app, client=("192.168.9.9", 1)).post("/pair", json=body)))
    t.start()
    for _ in range(50):
        pend = store.read_json(server.PENDING_FILE) or []
        if pend:
            break
        time.sleep(0.05)
    server.ANSWERS.mkdir(exist_ok=True)
    (server.ANSWERS / pend[0]["id"]).write_text("yes")
    t.join()
    assert out["r"].status_code == 200 and store.peer()["name"] == "cli"
    store.PEER.unlink()


def test_fs_off_blocks_default_listing(paired):
    store.set_policy("fs", "off")
    assert paired.get("/fs/list").status_code == 403
    store.POLICY.unlink()


def test_corrupt_saved_job_is_skipped():
    (store.JOBS / "bad.json").write_text('{"kind": 1}')
    (store.JOBS / "worse.json").write_text("[1,2]")
    jobs.load_saved()  # must not raise
