"""Jobs that run on THIS machine when the paired peer asks: comfy, voice, sandbox, host, agent, download."""
import base64
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import store

MAX_RUNNING = 4
TIMEOUT_S = {"comfy": 3600, "voice": 900, "sandbox": 7200, "host": 600, "agent": 3600, "download": 6 * 3600}
APPROVAL_WAIT_S = 600
ACTIVE = ("queued", "running", "awaiting_approval")
SANDBOX = "peerlink-sandbox"
AGENT_CMDS = {  # task is in TASK.md, never on the command line (no shell-quoting injection on Windows)
    "claude": ["claude", "-p", "--permission-mode", "acceptEdits", "--output-format", "text"],
    "codex": ["codex", "exec", "--sandbox", "workspace-write", "--skip-git-repo-check"],
    "opencode": ["opencode", "run"],
}
AGENT_PROMPT = "Read TASK.md in the current folder and do that task. Write every output file into the current folder."
SAVED = ("id", "kind", "params", "status", "error", "outputs", "created", "started", "ended", "timeout_s", "progress")


@dataclass
class Job:
    kind: str
    params: dict
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "queued"  # awaiting_approval | queued | running | done | failed | cancelled
    error: str | None = None
    outputs: list = field(default_factory=list)
    created: float = field(default_factory=time.time)
    started: float | None = None
    ended: float | None = None
    timeout_s: int = 0
    progress: dict = field(default_factory=dict)
    cancel: threading.Event = field(default_factory=threading.Event)
    approved: threading.Event = field(default_factory=threading.Event)

    @property
    def log(self) -> Path:
        return store.JOBS / f"{self.id}.log"

    def set(self, status: str, error: str | None = None):
        self.status, self.error = status, error if error is not None else self.error
        if status == "running":
            self.started = time.time()
        if status in ("done", "failed", "cancelled"):
            self.ended = time.time()
        self.save()

    def save(self):
        store.write_json(store.JOBS / f"{self.id}.json", {k: getattr(self, k) for k in SAVED})

    def public(self, tail: int = 4000) -> dict:
        try:
            log = self.log.read_text(encoding="utf-8", errors="replace")[-tail:] if tail else ""
        except FileNotFoundError:
            log = ""
        elapsed = round((self.ended or time.time()) - self.started) if self.started else 0
        return {"id": self.id, "kind": self.kind, "status": self.status, "error": self.error,
                "outputs": self.outputs, "elapsed_s": elapsed, "timeout_s": self.timeout_s,
                "progress": self.progress, "log_tail": log,
                "params": {k: v for k, v in self.params.items() if k != "workflow"}}


JOBS: dict[str, Job] = {}
_lock = threading.Lock()


def policy_key(kind: str, params: dict) -> str:
    return f"agent:{params.get('agent')}" if kind == "agent" else kind


def load_saved():
    """Bring back jobs from before a restart; ones that were active can't be resumed."""
    for f in store.JOBS.glob("*.json"):
        d = store.read_json(f)
        if not isinstance(d, dict) or d.get("id") in JOBS:
            continue
        try:
            job = Job(**{k: d[k] for k in SAVED if k in d})
        except TypeError:  # unreadable leftover: skip it rather than refuse to start
            continue
        job.approved.set()
        if job.status in ACTIVE:
            job.set("failed", f"PeerLink restarted while this job was {job.status}; partial output may remain")
        JOBS[job.id] = job


def submit(kind: str, params: dict, needs_approval: bool) -> Job:
    if kind not in RUNNERS:
        raise ValueError(f"unknown job kind {kind}")
    want = params.get("timeout_s") or TIMEOUT_S[kind]
    if not isinstance(want, int) or want <= 0:
        raise ValueError("timeout_s must be a positive whole number of seconds")
    with _lock:
        running = sum(j.status in ACTIVE for j in JOBS.values())
        if running >= MAX_RUNNING:
            raise OverflowError(f"{running} jobs already active on this machine; wait or cancel one")
        job = Job(kind, params, timeout_s=min(want, store.MAX_TIMEOUT_S))
        JOBS[job.id] = job
    if needs_approval:
        job.set("awaiting_approval")
    else:
        job.approved.set()
        job.save()
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return job


def decide(job_id: str, ok: bool):
    """Only the local window / CLI calls this."""
    job = JOBS[job_id]
    if job.status != "awaiting_approval":
        return
    if ok:
        job.set("queued")
    else:
        job.set("cancelled", "denied by the user")
        job.cancel.set()
    job.approved.set()


def cancel(job_id: str):
    job = JOBS[job_id]
    job.cancel.set()
    job.approved.set()


def cancel_all():
    for j in list(JOBS.values()):
        if j.status in ACTIVE:
            cancel(j.id)


def _run(job: Job):
    if not job.approved.wait(APPROVAL_WAIT_S):
        job.set("cancelled", "nobody approved it within 10 minutes (it never started)")
    if job.status == "cancelled" or job.cancel.is_set():
        if job.status != "cancelled":
            job.set("cancelled", "cancelled before it started")
        store.audit(event="job_end", job=job.id, kind=job.kind, status=job.status)
        return
    job.set("running")
    try:
        RUNNERS[job.kind](job)
        if job.cancel.is_set():
            job.set("cancelled", "cancelled; partial output may remain")
        else:
            job.set("done")
    except Exception as e:  # report every failure to the caller instead of crashing the thread
        job.set("failed", str(e))
    store.audit(event="job_end", job=job.id, kind=job.kind, status=job.status, error=job.error)


def _timeout_error(job: Job, where: Path | str) -> TimeoutError:
    return TimeoutError(f"killed after its {job.timeout_s}s time limit; partial output may remain in {where}. "
                        f"Ask for a longer limit with timeout_s (max {store.MAX_TIMEOUT_S}).")


# ---- subprocess helper ---------------------------------------------------

def _kill_tree(proc: subprocess.Popen):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _exe(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"'{name}' is not installed on this machine")
    return path


def _proc(job: Job, args, cwd: Path, shell=False, on_cancel=None):
    cwd.mkdir(parents=True, exist_ok=True)
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {"start_new_session": True}
    with open(job.log, "ab") as log:
        proc = subprocess.Popen(args, cwd=cwd, shell=shell, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, **kw)
    deadline = time.time() + job.timeout_s
    while proc.poll() is None:
        if job.cancel.is_set() or time.time() > deadline:
            if on_cancel:
                on_cancel()
            _kill_tree(proc)
            proc.wait()
            if not job.cancel.is_set():
                raise _timeout_error(job, cwd)
            return
        time.sleep(0.3)
    with open(job.log, "a", encoding="utf-8") as log:
        log.write(f"\n[peerlink] exit code {proc.returncode}\n")
    if proc.returncode != 0:
        raise RuntimeError(f"exit code {proc.returncode}; see log_tail")


# ---- runners -------------------------------------------------------------

def host_args(command: str, shell: str = "") -> tuple[list[str] | str, bool]:
    """(args, use_shell). PowerShell gets the command base64-encoded, so no quoting rules apply."""
    shell = shell or ("cmd" if sys.platform == "win32" else "sh")
    if shell == "powershell":
        exe = shutil.which("powershell") or _exe("pwsh")
        return [exe, "-NoProfile", "-NonInteractive", "-EncodedCommand",
                base64.b64encode(command.encode("utf-16-le")).decode()], False
    if shell == "cmd" and sys.platform == "win32":
        return command, True
    if shell in ("sh", "cmd"):
        return [_exe("sh"), "-c", command], False
    raise ValueError("shell must be cmd, powershell or sh")


def run_host(job: Job):
    args, use_shell = host_args(job.params["command"], job.params.get("shell", ""))
    _proc(job, args, store.INBOX / "host", shell=use_shell)


def sandbox_compose(*args) -> list[str]:
    yaml = Path(__file__).with_name("sandbox.yaml")
    return ["docker", "compose", "-p", "peerlink", "-f", str(yaml), *args]


def sandbox_up() -> str:
    (store.INBOX / "sandbox" / ".home").mkdir(parents=True, exist_ok=True)  # the container's $HOME
    env = os.environ | {"PEERLINK_SANDBOX_DIR": str(store.INBOX / "sandbox")}
    if hasattr(os, "getuid"):  # Linux: Docker Desktop on Windows maps ownership itself
        env |= {"PEERLINK_UID": str(os.getuid()), "PEERLINK_GID": str(os.getgid())}
    r = subprocess.run(sandbox_compose("up", "-d"), env=env, capture_output=True, text=True, timeout=1800)
    if r.returncode:
        raise RuntimeError(f"could not start the Docker sandbox: {r.stderr.strip()[-500:]}")
    return "up"


def sandbox_running() -> bool:
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", SANDBOX],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "true"
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_sandbox(job: Job):
    if not sandbox_running():
        sandbox_up()
    pidfile = f"/tmp/peerlink-{job.id}.pid"  # noqa: S108 (inside the container, not on this machine)
    # setsid -w: own process group we can kill from outside, and docker exec still waits for it
    inner = f'echo $$ > {pidfile}; exec sh -c "$0"'
    args = ["docker", "exec", "-w", "/work", SANDBOX, "setsid", "-w", "sh", "-c", inner, job.params["command"]]

    def kill():
        subprocess.run(["docker", "exec", SANDBOX, "sh", "-c", f"kill -KILL -$(cat {pidfile})"], capture_output=True)

    _proc(job, args, store.INBOX / "sandbox", on_cancel=kill)


def run_agent(job: Job):
    agent = job.params["agent"]
    if agent not in AGENT_CMDS:
        raise ValueError(f"agent must be one of {list(AGENT_CMDS)}")
    ws = store.INBOX / "agents" / job.id
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "TASK.md").write_text(
        f"{job.params['task']}\n\n---\nWork mode: no teaching, just do the task. "
        "You were started by the AI agent on the user's other machine through PeerLink. "
        f"Files it sent are in {store.INBOX}. Work only in this folder: {ws}. "
        "If you need a tool or permission you don't have, say exactly which one and why in your final answer.\n",
        encoding="utf-8")
    cmd = AGENT_CMDS[agent]
    _proc(job, [_exe(cmd[0]), *cmd[1:], AGENT_PROMPT], ws)
    job.outputs = [f"agents/{job.id}/{p.name}" for p in sorted(ws.iterdir()) if p.is_file()]


def run_voice(job: Job):
    p = job.params
    form = {"text": p["text"], "speed": str(p.get("speed", 1.0)), "num_step": str(p.get("steps", 16))}
    for k in ("language", "profile_id", "instruct"):
        if p.get(k):
            form[k] = p[k]
    r = httpx.post(store.settings()["voice_url"] + "/generate", data=form, timeout=job.timeout_s)
    if r.status_code != 200:
        raise RuntimeError(f"VoiceStudio said {r.status_code}: {r.text[:300]}")
    out = store.inbox_path(f"voice/{job.id}.wav")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(r.content)
    job.outputs = [f"voice/{job.id}.wav"]


def run_comfy(job: Job):
    wf = job.params["workflow"]
    if isinstance(wf, str):  # name of an API-format workflow JSON in the inbox
        wf = json.loads(store.inbox_path(wf).read_text(encoding="utf-8"))
    with httpx.Client(base_url=store.settings()["comfy_url"], timeout=60) as c:
        for name in job.params.get("upload", []):
            path = store.inbox_path(name)
            with open(path, "rb") as f:
                c.post("/upload/image", files={"image": (path.name, f)}, data={"overwrite": "true"}).raise_for_status()
        r = c.post("/prompt", json={"prompt": wf, "client_id": job.id})
        if r.status_code != 200:
            raise RuntimeError(f"ComfyUI rejected the workflow: {r.text[:1000]}")
        pid = r.json()["prompt_id"]
        deadline = time.time() + job.timeout_s
        while True:
            if job.cancel.is_set() or time.time() > deadline:
                c.post("/queue", json={"delete": [pid]})
                c.post("/interrupt")
                if job.cancel.is_set():
                    return
                raise _timeout_error(job, "ComfyUI's queue (it was removed)")
            hist = c.get(f"/history/{pid}").json().get(pid)
            if hist:  # ComfyUI only adds a prompt to history once it has finished
                break
            time.sleep(2)
        if hist.get("status", {}).get("status_str") == "error":
            raise RuntimeError(f"ComfyUI error: {json.dumps(hist['status'].get('messages', []))[:1500]}")
        outdir = f"comfy/{job.id}"
        store.inbox_path(outdir).mkdir(parents=True, exist_ok=True)
        for node in hist.get("outputs", {}).values():
            for items in node.values():
                for it in items if isinstance(items, list) else []:
                    if not isinstance(it, dict) or "filename" not in it:
                        continue
                    data = c.get("/view", params={k: it.get(k, "") for k in ("filename", "subfolder", "type")}, timeout=600)
                    data.raise_for_status()
                    name = f"{outdir}/{Path(it['filename']).name}"
                    store.inbox_path(name).write_bytes(data.content)
                    job.outputs.append(name)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_download(job: Job):
    """Resumable: keeps <dest>.part between attempts; only renamed to dest once complete (and hash-checked)."""
    url = job.params["url"]
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs can be downloaded")
    dest = store.allowed_path(job.params["dest"])
    if dest.exists():
        raise FileExistsError(f"{dest} already exists; pick a new name (PeerLink never overwrites)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    deadline = time.time() + job.timeout_s
    with httpx.stream("GET", url, headers={"Range": f"bytes={have}-"} if have else {},
                      follow_redirects=True, timeout=60) as r:
        if r.status_code == 416 and have:  # the .part is already the whole file
            pass
        elif r.status_code in (200, 206):
            if r.status_code == 200:  # server ignored Range: start over, never append
                have = 0
            total = have + int(r.headers.get("content-length") or 0) or None
            job.progress = {"bytes": have, "total": total}
            with open(part, "ab" if have else "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    if job.cancel.is_set():
                        return  # keep .part so a retry resumes
                    if time.time() > deadline:
                        raise _timeout_error(job, part)
                    f.write(chunk)
                    job.progress["bytes"] += len(chunk)
        else:
            raise RuntimeError(f"download failed: HTTP {r.status_code}")
    want = (job.params.get("sha256") or "").lower()
    if want and sha256_file(part) != want:
        part.unlink()
        raise RuntimeError("SHA-256 mismatch; the partial file was deleted. Check the hash and retry.")
    os.replace(part, dest)
    job.progress = {"bytes": dest.stat().st_size, "total": dest.stat().st_size}
    job.outputs = [str(dest)]


RUNNERS = {"host": run_host, "sandbox": run_sandbox, "agent": run_agent, "voice": run_voice, "comfy": run_comfy,
           "download": run_download}
