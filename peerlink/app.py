"""The PeerLink window. Approvals, policy, pause and unpair exist ONLY here (pywebview JS bridge), never over HTTP."""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import jobs, server, store


class Api:
    def state(self):
        p = store.peer()
        now = time.time()
        return {
            "me": server.hello(),
            "peer": p and {k: p[k] for k in ("name", "ip", "port", "fp")},
            "discovered": [d | {"fp": fp} for fp, d in server.discovered.items()
                           if now - d["seen"] < 15 and not (p and p["fp"] == fp)],
            "pending_pairs": [{k: r[k] for k in ("id", "name", "ip", "code")} for r in server.pending_pairs.values()
                              if r["ok"] is None],
            "approvals": [j.public(0) for j in jobs.JOBS.values() if j.status == "awaiting_approval"],
            "jobs": [j.public(300) for j in sorted(jobs.JOBS.values(), key=lambda j: -j.created)[:20]],
            "audit": store.tail_jsonl(store.AUDIT, 40)[::-1],
            "messages": store.tail_jsonl(store.MESSAGES, 20)[::-1],
            "requests": store.tail_jsonl(store.REQUESTS, 20)[::-1],
            "policy": store.policy(),
            "overrides": store.overrides(),
            "settings": store.settings(),
            "paused": store.paused(),
            "inbox": str(store.INBOX),
        }

    def code_for(self, ip, port):
        return server.code_for(ip, int(port))

    def connect(self, ip, port):
        try:
            server.connect(ip, int(port))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def answer_pair(self, pair_id, ok):
        server.answer_pair(pair_id, ok)

    def approve(self, job_id, ok):
        jobs.decide(job_id, bool(ok))
        store.audit(event="approval", job=job_id, approved=bool(ok), by="user")

    def cancel(self, job_id):
        jobs.cancel(job_id)

    def set_policy(self, action, value):
        store.set_policy(action, value)
        store.audit(event="policy", action=action, mode=value, by="user")

    def set_setting(self, key, value):
        try:
            store.set_setting(key, value)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        store.audit(event="setting", action=key, mode=str(value), by="user")
        return {"ok": True}

    def pick_folder(self):
        import webview
        got = webview.windows[0].create_file_dialog(webview.FileDialog.FOLDER)
        return got[0] if got else None

    def set_paused(self, on):
        if on:
            store.PAUSED.touch()
            jobs.cancel_all()
        else:
            store.PAUSED.unlink(missing_ok=True)
        store.audit(event="pause", on=bool(on), by="user")

    def unpair(self):
        store.PEER.unlink(missing_ok=True)
        jobs.cancel_all()
        store.audit(event="unpaired", by="user")

    def open_inbox(self):
        path = str(store.INBOX)
        if sys.platform == "win32":
            os.startfile(path)  # noqa: S606 (opens a folder in Explorer)
        else:
            subprocess.Popen(["xdg-open", path])


def main():
    import webview

    server.start(headless=False)
    threading.Thread(target=server.serve, daemon=True).start()
    threading.Thread(target=_sandbox_best_effort, daemon=True).start()
    html = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
    webview.create_window("PeerLink", html=html, js_api=Api(), width=1000, height=760, min_size=(760, 560))
    webview.start(gui="qt" if sys.platform == "linux" else None)


def _sandbox_best_effort():
    try:
        jobs.sandbox_up()
    except Exception as e:  # Docker missing or not started: sandbox jobs will report it
        store.audit(event="sandbox_unavailable", error=str(e)[:300])
