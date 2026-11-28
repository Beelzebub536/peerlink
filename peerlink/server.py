"""HTTPS API the paired peer calls, plus pairing and LAN discovery. All checks happen here."""
import asyncio
import hmac
import hashlib
import ipaddress
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import threading
import time

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import jobs, store

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
OPEN_PATHS = {"/hello", "/pair"}
MAX_MESSAGE = 20_000

HEADLESS = False  # set by `peerlink serve`: nobody can click Approve
# pairing requests waiting for the user (window: answer_pair; headless: `peerlink accept` writes ANSWERS/<id>)
pending_pairs: dict[str, dict] = {}
MAX_PENDING, PAIR_WAIT_S = 5, 60
PENDING_FILE, ANSWERS = store.HOME / "pending_pairs.json", store.HOME / "pair_answers"
discovered: dict[str, dict] = {}  # fp -> {name, ip, port, seen, via}
TAILNET = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]


def _private(ip: str) -> bool:
    """Home LAN or Tailscale (whose 100.x addresses Python doesn't call private)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private or a.is_loopback or a.is_link_local or any(a in n for n in TAILNET)


def tailscale_peers(status_json: str | None = None) -> list[dict]:
    """Online devices on the user's tailnet: [{name, ip}]. Empty if Tailscale isn't installed or running."""
    if status_json is None:
        exe = shutil.which("tailscale") or (r"C:\Program Files\Tailscale\tailscale.exe" if os.name == "nt" else None)
        if not exe or not os.path.exists(exe):
            return []
        try:
            status_json = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
    try:
        peers = (json.loads(status_json).get("Peer") or {}).values()
    except ValueError:
        return []
    return [{"name": p.get("HostName", "?"), "ip": ip} for p in peers if p.get("Online")
            for ip in (p.get("TailscaleIPs") or [])[:1] if "." in ip]


def _probe_tailnet():
    """Ask each online tailnet device whether it runs PeerLink. Pairing still needs the code check."""
    import ssl
    my_fp = store.fingerprint(store.my_cert())
    for d in tailscale_peers():
        try:
            cert = ssl.get_server_certificate((d["ip"], store.PORT), timeout=2)
            r = httpx.get(f"https://{d['ip']}:{store.PORT}/hello", verify=store.client_ctx(cert), timeout=3).json()
        except (OSError, httpx.HTTPError, ValueError):
            continue
        if r.get("fp") == store.fingerprint(cert) != my_fp:
            _seen(r["fp"], str(r.get("name", d["name"]))[:64], d["ip"], store.PORT, "tailscale")


def _seen(fp: str, name: str, ip: str, port: int, via: str):
    discovered[fp] = {"name": name, "ip": ip, "port": port, "seen": time.time(), "via": via}
    p = store.peer()
    if p and p["fp"] == fp:  # remember every route to the paired machine; the client tries them in turn
        addrs = list(dict.fromkeys([ip, *p.get("addrs", [p["ip"]])]))[:6]
        if addrs != p.get("addrs"):
            store.write_json(store.PEER, p | {"addrs": addrs})


@app.middleware("http")
async def guard(request: Request, call_next):
    ip = request.client.host if request.client else ""
    path = request.url.path
    if not _private(ip):
        return JSONResponse({"error": "LAN only"}, 403)
    if path not in OPEN_PATHS:
        p = store.peer()
        auth = request.headers.get("authorization", "")
        if not p or not hmac.compare_digest(auth.encode(), f"Bearer {p['token_in']}".encode()):
            store.audit(event="denied", ip=ip, path=path, reason="bad token")
            return JSONResponse({"error": "not paired or bad token"}, 401)
        if store.paused():
            return JSONResponse({"error": "the user paused PeerLink on this machine (kill switch)"}, 503)
    resp = await call_next(request)
    if path != "/hello":
        store.audit(event="request", ip=ip, method=request.method, path=path, status=resp.status_code)
    return resp


def _allow(action: str) -> bool:
    """True = run now, False = needs the user's click; raises if switched off or nobody can click."""
    mode = store.effective(action)
    if mode == "off":
        raise HTTPException(403, f"'{action}' is switched off on this machine (mode: {store.mode()}). "
                                 "Ask the user to allow it in PeerLink.")
    if mode == "approve" and HEADLESS:
        raise HTTPException(403, f"'{action}' needs a click in the PeerLink window, but this machine is running "
                                 f"headless. Ask the user to run `peerlink policy {action} auto` or "
                                 "`peerlink mode bypass` on it.")
    return mode == "auto"


def notify(title: str, text: str):
    """Best-effort desktop notification so a hidden window doesn't miss an approval."""
    if os.environ.get("PEERLINK_NO_NOTIFY"):
        return
    try:
        if os.name == "nt":
            ps = ("Add-Type -AssemblyName System.Windows.Forms;$n=New-Object System.Windows.Forms.NotifyIcon;"
                  "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                  "$n.ShowBalloonTip(10000,$env:PL_T,$env:PL_B,'Info');Start-Sleep 11;$n.Dispose()")
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                             env=os.environ | {"PL_T": title, "PL_B": text[:200]})  # text via env: no quoting
        elif shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", "PeerLink", title, text[:200]])
    except OSError:
        pass


# ---- open endpoints ------------------------------------------------------

@app.get("/hello")
def hello():
    return {"peerlink": 1, "name": socket.gethostname(), "fp": store.fingerprint(store.my_cert())}


def _publish_pending():
    store.write_json(PENDING_FILE, [{k: r[k] for k in ("id", "name", "ip", "code")} for r in pending_pairs.values()])


def answer_pair(pair_id: str, ok: bool):
    """Local only (window). Headless answers arrive as files in ANSWERS."""
    if pair_id in pending_pairs:
        pending_pairs[pair_id]["ok"] = bool(ok)


def _file_answer(req: dict):
    f = ANSWERS / req["id"]
    if f.exists():
        req["ok"] = f.read_text(encoding="utf-8").strip() == "yes"
        f.unlink(missing_ok=True)


@app.post("/pair")
async def pair(request: Request):
    body = await request.json()
    cert, token = str(body.get("cert", "")), str(body.get("token", ""))
    try:
        their_fp = store.fingerprint(cert)
    except ValueError:
        raise HTTPException(400, "bad cert")
    if len(token) < 32:
        raise HTTPException(400, "bad token")
    req = {"id": secrets.token_hex(6), "name": str(body.get("name", "?"))[:64], "ip": request.client.host,
           "port": int(body.get("port", store.PORT)), "cert": cert, "token": token,
           "code": store.pair_code(store.fingerprint(store.my_cert()), their_fp), "ok": None}
    # One waiting request per address, at most MAX_PENDING: a noisy device can't block other pairings.
    for old in [r for r in pending_pairs.values() if r["ip"] == req["ip"]]:
        old["ok"] = False
    while len([r for r in pending_pairs.values() if r["ok"] is None]) >= MAX_PENDING:
        next(r for r in pending_pairs.values() if r["ok"] is None)["ok"] = False
    pending_pairs[req["id"]] = req
    _publish_pending()
    notify("PeerLink pairing request", f"{req['name']} ({req['ip']}) wants to connect. Code {req['code']}")
    try:
        end = time.time() + PAIR_WAIT_S
        while req["ok"] is None and time.time() < end:
            _file_answer(req)
            await asyncio.sleep(0.3)
    finally:
        pending_pairs.pop(req["id"], None)
        _publish_pending()
    if not req["ok"]:
        store.audit(event="pair_rejected", ip=req["ip"], name=req["name"])
        raise HTTPException(403, "rejected on the other machine")
    my_token = secrets.token_urlsafe(32)
    store.write_json(store.PEER, {"name": req["name"], "ip": req["ip"], "port": req["port"], "cert": cert,
                                  "fp": their_fp, "token_in": my_token, "token_out": token})
    store.audit(event="paired", ip=req["ip"], name=req["name"])
    return {"token": my_token, "name": socket.gethostname()}


# ---- authenticated endpoints --------------------------------------------

def _gpus() -> list[str]:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                            "--format=csv,noheader"], capture_output=True, text=True, timeout=10)
        return [l.strip() for l in r.stdout.splitlines() if l.strip()]
    except (OSError, subprocess.TimeoutExpired):
        return []


def _up(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2).status_code < 500
    except httpx.HTTPError:
        return False


@app.get("/status")
def status():
    return {"name": socket.gethostname(), "os": platform.platform(), "gpus": _gpus(),
            "comfyui": _up(store.settings()["comfy_url"] + "/system_stats"),
            "voicestudio": _up(store.settings()["voice_url"] + "/profiles"),
            "mode": store.mode(), "headless": HEADLESS, "allowed_dirs": store.settings()["allowed_dirs"],
            "sandbox": jobs.sandbox_running(), "agents": [a for a in jobs.AGENT_CMDS if shutil.which(a)],
            "policy": store.policy(), "inbox": str(store.INBOX),
            "disk_free_gb": round(shutil.disk_usage(store.INBOX).free / 1e9, 1),
            "active_jobs": [j.public(0) for j in jobs.JOBS.values() if j.status in ("queued", "running", "awaiting_approval")]}


@app.get("/files")
def list_files():
    _allow("files")
    root = store.INBOX.resolve()
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and len(out) < 1000:
            out.append({"name": p.relative_to(root).as_posix(), "bytes": p.stat().st_size})
    return out


@app.get("/files/{name:path}")
def get_file(name: str):
    _allow("files")
    try:
        p = store.inbox_path(name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not p.is_file():
        raise HTTPException(404, "no such file in the inbox")
    return FileResponse(p, headers={"X-SHA256": jobs.sha256_file(p)})


@app.put("/files/{name:path}")
async def put_file(name: str, request: Request):
    if not _allow("files"):
        raise HTTPException(403, "file uploads are set to 'approve'; only auto/off are supported for files")
    try:
        dest = store.inbox_path(name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    want = request.headers.get("x-sha256", "").lower()
    size = int(request.headers.get("content-length") or 0)
    if not want or not size:
        raise HTTPException(400, "X-SHA256 and Content-Length headers are required")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if size > shutil.disk_usage(dest.parent).free - 1_000_000_000:  # keep 1 GB free
        raise HTTPException(507, "not enough disk space on this machine")
    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.part")
    h, got = hashlib.sha256(), 0
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                got += len(chunk)
                if got > size:
                    raise HTTPException(400, "body longer than Content-Length")
                h.update(chunk)
                f.write(chunk)
        if got != size or h.hexdigest() != want:
            raise HTTPException(400, "upload incomplete or SHA-256 mismatch; nothing was saved")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return {"saved": dest.relative_to(store.INBOX.resolve()).as_posix(), "bytes": got}


@app.post("/message")
async def message(request: Request):
    _allow("message")
    text = str((await request.json()).get("text", ""))[:MAX_MESSAGE]
    store.append_jsonl(store.MESSAGES, {"from": store.peer()["name"], "text": text})
    return {"ok": True}


JOB_FIELDS = {
    "host": {"command", "why", "shell"}, "sandbox": {"command"}, "agent": {"agent", "task"},
    "voice": {"text", "profile_id", "language", "instruct", "speed", "steps"}, "comfy": {"workflow", "upload"},
    "download": {"url", "dest", "sha256"},
}


@app.post("/jobs")
async def new_job(request: Request):
    body = await request.json()
    kind = body.pop("kind", None)
    if kind not in JOB_FIELDS:
        raise HTTPException(400, f"kind must be one of {list(JOB_FIELDS)}")
    params = {k: v for k, v in body.items() if k in JOB_FIELDS[kind] | {"timeout_s"}}
    if kind == "agent" and params.get("agent") not in jobs.AGENT_CMDS:
        raise HTTPException(400, f"agent must be one of {list(jobs.AGENT_CMDS)}")
    if params.get("shell") not in (None, "", "cmd", "powershell", "sh"):
        raise HTTPException(400, "shell must be cmd, powershell or sh")
    for k in ("command", "task", "text", "url", "dest"):
        if k in JOB_FIELDS[kind] and not isinstance(params.get(k), str):
            raise HTTPException(400, f"'{k}' (string) is required")
    if kind == "download":
        try:
            store.allowed_path(params["dest"])  # refuse up front, not after approval
        except ValueError as e:
            raise HTTPException(400, str(e))
    auto = _allow(jobs.policy_key(kind, params))
    try:
        job = jobs.submit(kind, params, needs_approval=not auto)
    except OverflowError as e:
        raise HTTPException(429, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not auto:
        notify("PeerLink: approval needed", f"{kind}: {params.get('command') or params.get('task') or ''}")
    store.audit(event="job_start", job=job.id, kind=kind, status=job.status,
                detail=params.get("command") or params.get("task") or params.get("text"))
    return job.public()


@app.get("/jobs/{job_id}")
def job_status(job_id: str):
    if job_id not in jobs.JOBS:
        raise HTTPException(404, "unknown job id")
    return jobs.JOBS[job_id].public()


@app.delete("/jobs/{job_id}")
def job_cancel(job_id: str):
    if job_id not in jobs.JOBS:
        raise HTTPException(404, "unknown job")
    jobs.cancel(job_id)
    return {"ok": True}


def _fs_path(path: str):
    _allow("fs")
    try:
        return store.allowed_path(path)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/fs/list")
def fs_list(path: str = ""):
    """Read-only listing inside the inbox or allowed folders."""
    p = _fs_path(path or str(store.INBOX.resolve()))
    if not p.is_dir():
        raise HTTPException(404, f"not a folder: {p}")
    out = []
    for c in sorted(p.iterdir())[:2000]:
        try:
            st = c.stat()
        except OSError:
            continue
        out.append({"name": c.name, "dir": c.is_dir(), "bytes": st.st_size, "modified": int(st.st_mtime)})
    return {"path": str(p), "entries": out}


@app.get("/fs/hash")
def fs_hash(path: str):
    p = _fs_path(path)
    if not p.is_file():
        raise HTTPException(404, f"not a file: {p}")
    return {"path": str(p), "bytes": p.stat().st_size, "sha256": jobs.sha256_file(p)}


@app.get("/fs/ps")
def fs_ps():
    """Running processes (names and memory only), to see whether e.g. ComfyUI is busy."""
    _allow("fs")
    cmd = ["tasklist", "/fo", "csv", "/nh"] if os.name == "nt" else ["ps", "-eo", "pid,comm,%cpu,%mem", "--sort=-%mem"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HTTPException(500, str(e))
    return {"processes": out.splitlines()[:200]}


@app.get("/voices")
def voices():
    _allow("voice")
    try:
        return httpx.get(store.settings()["voice_url"] + "/profiles", timeout=10).json()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"VoiceStudio is not reachable on this machine (is the app open?): {e}")


# ---- pairing (client side) and discovery --------------------------------

def connect(ip: str, port: int) -> dict:
    """Pair with the machine at ip:port. Blocks until the user accepts there (or 2 min)."""
    import ssl
    cert = ssl.get_server_certificate((ip, port), timeout=5)
    token = secrets.token_urlsafe(32)
    r = httpx.post(f"https://{ip}:{port}/pair", verify=store.client_ctx(cert), timeout=130,
                   json={"name": socket.gethostname(), "port": store.PORT, "cert": store.my_cert(), "token": token})
    if r.status_code != 200:
        raise RuntimeError(r.json().get("detail", r.text))
    store.write_json(store.PEER, {"name": r.json()["name"], "ip": ip, "port": port, "cert": cert,
                                  "fp": store.fingerprint(cert), "token_in": token, "token_out": r.json()["token"]})
    store.audit(event="paired", ip=ip, name=r.json()["name"])
    return store.peer()


def code_for(ip: str, port: int) -> str:
    import ssl
    cert = ssl.get_server_certificate((ip, port), timeout=5)
    return store.pair_code(store.fingerprint(store.my_cert()), store.fingerprint(cert))


def discovery_loop():
    """Announce ourselves by UDP broadcast and listen for the other machine."""
    me = json.dumps({"peerlink": 1, "name": socket.gethostname(), "port": store.PORT,
                     "fp": store.fingerprint(store.my_cert())}).encode()
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    rx.bind(("", store.PORT))
    rx.settimeout(3)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    my_fp, last, last_ts = store.fingerprint(store.my_cert()), 0.0, 0.0
    while True:
        if time.time() - last_ts > 15:
            last_ts = time.time()
            threading.Thread(target=_probe_tailnet, daemon=True).start()
        if time.time() - last > 3:
            last = time.time()
            try:
                tx.sendto(me, ("255.255.255.255", store.PORT))
            except OSError:
                pass
        try:
            data, (ip, _) = rx.recvfrom(2048)
            msg = json.loads(data)
            fp = str(msg["fp"])
            if fp != my_fp and _private(ip):
                _seen(fp, str(msg["name"])[:64], ip, int(msg["port"]), "wifi")
        except (OSError, ValueError, KeyError, TypeError):
            pass


def start(headless: bool):
    """Shared startup for the window app and `peerlink serve`."""
    global HEADLESS
    HEADLESS = headless
    store.setup()
    store.ensure_identity()
    jobs.load_saved()
    _publish_pending()
    threading.Thread(target=discovery_loop, daemon=True).start()


def serve():
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=store.PORT, ssl_keyfile=str(store.KEY), ssl_certfile=str(store.CERT),
                log_level="warning")
