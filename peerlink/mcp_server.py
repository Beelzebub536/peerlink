"""MCP tools for Claude Code / Codex / opencode. Talks to the paired machine over pinned TLS."""
import hashlib
import os
import socket
import time
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer

from . import store

GUIDE = Path(__file__).with_name("AGENT_GUIDE.md").read_text(encoding="utf-8")
mcp = MCPServer("peerlink", instructions=GUIDE)


def _client(timeout: float = 60) -> httpx.Client:
    p = store.peer()
    if not p:
        raise RuntimeError("Not paired. Ask the user to open PeerLink on both machines and press Connect.")
    if store.paused():
        raise RuntimeError("PeerLink is paused on this machine (kill switch). Stop and tell the user.")
    host = _reachable(p)
    if ":" in host:
        host = f"[{host}]"
    return httpx.Client(base_url=f"https://{host}:{p['port']}", verify=store.client_ctx(p["cert"]),
                        headers={"Authorization": f"Bearer {p['token_out']}"}, timeout=timeout)


def _reachable(p: dict) -> str:
    """First known address (home Wi-Fi, then Tailscale) that accepts a connection."""
    addrs = list(dict.fromkeys([p["ip"], *p.get("addrs", [])]))
    for ip in addrs:
        try:
            socket.create_connection((ip, p["port"]), timeout=2).close()
            return ip
        except OSError:
            continue
    raise RuntimeError(f"Can't reach the other machine at {', '.join(addrs)}. Is it on, with PeerLink open? "
                       "Away from home, both machines need Tailscale running.")


def _call(method: str, path: str, timeout: float = 60, **kw):
    with _client(timeout) as c:
        try:
            r = c.request(method, path, **kw)
        except httpx.ConnectError as e:
            raise RuntimeError(f"Can't reach the other machine ({e}). Is it on and is PeerLink open there?")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail") or r.json().get("error")
        except ValueError:
            detail = r.text[:500]
        raise RuntimeError(f"{r.status_code}: {detail}")
    return r


def _job(**body) -> dict:
    return _call("POST", "/jobs", json={k: v for k, v in body.items() if v is not None}).json()


@mcp.tool()
def peer_status() -> dict:
    """The other machine: name, OS, GPUs, which services are up, policy, active jobs."""
    return _call("GET", "/status").json()


@mcp.tool()
def list_files() -> list:
    """Files in the other machine's inbox."""
    return _call("GET", "/files").json()


@mcp.tool()
def send_file(local_path: str, remote_name: str = "") -> dict:
    """Copy a file from this machine into the other machine's inbox (optionally under a folder, e.g. 'proj/a.png')."""
    src = Path(local_path).expanduser()
    if not src.is_file():
        raise RuntimeError(f"no such file: {src}")
    h = hashlib.sha256()
    with open(src, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)

    def body():
        with open(src, "rb") as f:
            yield from iter(lambda: f.read(1 << 20), b"")

    return _call("PUT", f"/files/{remote_name or src.name}", timeout=3600, content=body(),
                 headers={"X-SHA256": h.hexdigest(), "Content-Length": str(src.stat().st_size)}).json()


@mcp.tool()
def fetch_file(remote_name: str, local_dir: str = ".") -> str:
    """Download a file from the other machine's inbox into local_dir. Returns the local path."""
    dest = Path(local_dir).expanduser() / Path(remote_name).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    with _client(3600) as c, c.stream("GET", f"/files/{remote_name}") as r:
        if r.status_code >= 400:
            r.read()
            raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                h.update(chunk)
                f.write(chunk)
        want = r.headers.get("x-sha256", "")
    if h.hexdigest() != want:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("download corrupted (SHA-256 mismatch); try again")
    os.replace(tmp, dest)
    return str(dest)


@mcp.tool()
def comfy_run(workflow: dict | str, upload: list[str] | None = None, timeout_s: int = 0) -> dict:
    """Queue a ComfyUI workflow (API-format JSON dict, or inbox name of one) on the other machine.
    upload: inbox files to copy into ComfyUI's input folder first. Returns a job; poll job_status."""
    return _job(kind="comfy", workflow=workflow, upload=upload or [], timeout_s=timeout_s or None)


@mcp.tool()
def voice_list() -> list:
    """Voice profiles saved in VoiceStudio on the other machine."""
    return _call("GET", "/voices").json()


@mcp.tool()
def voice_run(text: str, profile_id: str = "", language: str = "", instruct: str = "",
              speed: float = 1.0, steps: int = 16) -> dict:
    """Make speech with VoiceStudio on the other machine. steps: 8 draft, 16 balanced, 32 quality.
    instruct: style like 'whisper', 'excited', 'narrator'. Output WAV appears in the job's outputs."""
    return _job(kind="voice", text=text, profile_id=profile_id, language=language,
                instruct=instruct, speed=speed, steps=steps)


@mcp.tool()
def sandbox_run(command: str, timeout_s: int = 0) -> dict:
    """Run a shell command in the GPU Docker sandbox on the other machine (cwd /work = inbox 'sandbox/').
    timeout_s: time limit (default 2 h, max 6 h)."""
    return _job(kind="sandbox", command=command, timeout_s=timeout_s or None)


@mcp.tool()
def host_run(command: str, why: str, shell: str = "", timeout_s: int = 0) -> dict:
    """Run a command on the other machine's REAL OS (may need the user's approval there). Say clearly why.
    shell: 'cmd' (Windows default), 'powershell' (passed as-is, no quoting needed) or 'sh' (Linux default).
    timeout_s: time limit (default 10 min, max 6 h). For big files use download() instead."""
    return _job(kind="host", command=command, why=why, shell=shell, timeout_s=timeout_s or None)


@mcp.tool()
def ask_agent(agent: str, task: str, timeout_s: int = 0) -> dict:
    """Start an AI agent ('claude', 'codex' or 'opencode') on the other machine with a self-contained task.
    Its final answer is in job_status(...).log_tail."""
    return _job(kind="agent", agent=agent, task=task, timeout_s=timeout_s or None)


@mcp.tool()
def download(url: str, dest: str, sha256: str = "", timeout_s: int = 0) -> dict:
    """Download a URL straight onto the other machine (e.g. a model into ComfyUI/models).
    dest: inbox-relative name, or an absolute path inside a folder the user allowed (see peer_status.allowed_dirs).
    Resumes if retried after a failure; never overwrites; checks sha256 if given. Default limit 6 h."""
    return _job(kind="download", url=url, dest=dest, sha256=sha256, timeout_s=timeout_s or None)


@mcp.tool()
def fs_list(path: str = "") -> dict:
    """Read-only: list a folder on the other machine (inbox, or an allowed folder). No approval needed."""
    return _call("GET", "/fs/list", params={"path": path}).json()


@mcp.tool()
def fs_hash(path: str) -> dict:
    """Read-only: size and SHA-256 of a file on the other machine (inbox or allowed folders)."""
    return _call("GET", "/fs/hash", params={"path": path}, timeout=1800).json()


@mcp.tool()
def fs_ps() -> dict:
    """Read-only: running processes on the other machine (to see if something is busy)."""
    return _call("GET", "/fs/ps").json()


@mcp.tool()
def job_status(job_id: str, wait_s: int = 0) -> dict:
    """Status of a job. wait_s (max 120): wait until it finishes or the time is up."""
    end = time.time() + min(max(wait_s, 0), 120)
    while True:
        j = _call("GET", f"/jobs/{job_id}").json()
        if j["status"] in ("done", "failed", "cancelled") or time.time() >= end:
            return j
        time.sleep(3)


@mcp.tool()
def cancel_job(job_id: str) -> dict:
    """Stop a job on the other machine."""
    return _call("DELETE", f"/jobs/{job_id}").json()


@mcp.tool()
def send_message(text: str) -> dict:
    """Leave a message for the AI agent / user on the other machine."""
    return _call("POST", "/message", json={"text": text}).json()


@mcp.tool()
def read_messages(n: int = 20) -> list:
    """Messages the other machine sent to this one (newest last)."""
    return store.tail_jsonl(store.MESSAGES, n)


@mcp.tool()
def request_capability(name: str, why: str, example: str) -> str:
    """Ask the user to add a tool/action/permission PeerLink doesn't have. Only for things you truly need."""
    store.append_jsonl(store.REQUESTS, {"name": name, "why": why, "example": example})
    return ("Logged in the PeerLink window. Now tell the user in chat: what you need, why the current tools "
            "can't do it, and the example. Then wait for them, or continue with what you can do.")


def main():
    store.setup()
    mcp.run()
