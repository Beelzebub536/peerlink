# PeerLink Public Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Permission modes, a headless server, the critique fixes, generic agent docs, and CI that builds `PeerLink.exe` and a Linux binary.

**Architecture:**
- Keep the existing modules (`store`, `jobs`, `server`, `mcp_server`, `app`, `cli`).
- Modes and settings live in `store`, and policy is resolved in one function.
- New job kinds plug into `jobs.RUNNERS`.
- The headless CLI reuses `server.serve`, `server.discovery_loop` and `server.connect`.

**Tech Stack:** Python ≥3.11, FastAPI/uvicorn, httpx, cryptography, mcp ≥2, pywebview, PyInstaller, pytest, hypothesis, ruff, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-28-public-release-design.md`

## Global Constraints
- Python >= 3.11. The code must run on Windows and Linux.
- Mode, policy, approvals, allowed folders and unpair can **never** be changed over HTTP.
- Time-limit cap: `MAX_TIMEOUT_S = 21600` (6 h).
- Safe actions: files, message, comfy, voice, sandbox, download, fs, agent:claude, agent:codex. Risky actions: host, agent:opencode.
- Pending pairs: at most 5, each waiting 60 s.

## Review Focus
- A headless machine in manual mode gets a host job: it must answer 403 "needs a click; this machine is headless" and must never hang. → Task 1 test.
- A download `dest` outside the allowed folders, a symlink pointing out of them, or a Windows drive path: refused. → Task 2 test.
- A server that ignores Range (answers 200 instead of 206) during a resumed download: restart from 0, never append to the partial file. → Task 2 test.
- A PowerShell command containing quotes or `$` must run unchanged. → Task 3 test (Windows only).
- PeerLink restarts during a job: `job_status` must return `failed` with the reason "PeerLink restarted", never 404. → Task 3 test.

---

### Task 1: Modes, settings, headless refusal
**Files:** Modify `peerlink/store.py`, `peerlink/server.py`, `peerlink/app.py`, `peerlink/dashboard.html`. Test: `tests/test_peerlink.py`.
**Produces:**
- `store.SAFE`, `store.RISKY`, `store.MODES_ = ("manual","locked","bypass")`.
- `store.mode() -> str` and `store.set_mode(m)`.
- `store.settings() -> dict`, with keys `comfy_url`, `voice_url`, `allowed_dirs: list[str]`, `mode`.
- `store.set_setting(k, v)`.
- `store.effective(action) -> "auto"|"approve"|"off"`: the per-action override wins, then the mode.
- `server.HEADLESS: bool`.
- [ ] Tests:
  - `test_mode_manual_host_needs_click`
  - `test_mode_locked_refuses_host`
  - `test_mode_bypass_runs_host`
  - `test_headless_manual_refuses_instead_of_waiting` (403, detail contains "headless")
  - `test_override_beats_mode`
- [ ] Implement:
  - Saved overrides only (the policy file now holds just overrides).
  - The window gets a mode picker and a settings panel (URLs, allowed folders).
  - Desktop notification when an approval is created: `notify-send` on Linux; on Windows a PowerShell `[System.Windows.Forms.NotifyIcon]` balloon. It is best-effort, and errors are ignored.

### Task 2: Download job and allowed folders
**Files:** Modify `peerlink/jobs.py`, `peerlink/store.py`, `peerlink/server.py`, `peerlink/mcp_server.py`. Test: `tests/test_peerlink.py`.
**Produces:**
- `store.allowed_path(p: str) -> Path`: resolves an absolute path, or an inbox-relative name, inside the inbox or an allowed folder; otherwise raises `ValueError`.
- `jobs.run_download(job)`.
- MCP tool `download(url, dest, sha256="", timeout_s=0)`.
- [ ] Tests:
  - `test_allowed_path_rejects_outside_and_symlink`
  - `test_download_resumes_with_range` (a local HTTP server with an http.server handler that supports Range)
  - `test_download_restarts_when_range_ignored`
  - `test_download_hash_mismatch_keeps_nothing`
- [ ] Implement:
  - Stream to `dest + ".part"`.
  - Send `Range: bytes=<size>-` when the partial file exists. A 206 reply appends; a 200 reply truncates and starts over.
  - Update `job.progress = {"bytes":…, "total":…}` as data arrives.
  - Check the SHA-256 if one was given, then `os.replace`.
  - Only http and https URLs are accepted.

### Task 3: Time limits, progress, PowerShell, persistence, fs tools, pairing queue
**Files:** Modify `peerlink/jobs.py`, `peerlink/server.py`, `peerlink/mcp_server.py`, `peerlink/app.py`. Test: `tests/test_peerlink.py`.
**Produces:**
- Job fields `started`, `ended`, `timeout_s`, `progress`; `public()` adds `elapsed_s`.
- `jobs.load_saved()`, called at startup.
- `host` params `shell in {"cmd","powershell","sh"}` and `timeout_s`.
- Endpoints `GET /fs/list?path=` and `GET /fs/hash?path=` (policy `fs`), and `GET /fs/ps` (a process list from `tasklist` on Windows or `ps -eo pid,comm,%cpu,%mem` on Linux).
- MCP tools `fs_list`, `fs_hash`, `fs_ps`.
- `server.pending_pairs: dict[id, req]`, with `Api.answer_pair(id, ok)`.
- [ ] Tests:
  - `test_timeout_capped_and_message_mentions_partial`
  - `test_status_has_elapsed`
  - `test_jobs_survive_restart`
  - `test_powershell_quotes_roundtrip` (skipped unless Windows)
  - `test_fs_list_inside_only`
  - `test_pair_queue_drops_oldest`
  - `test_approval_wait_and_timeout_messages_differ`
- [ ] Implement:
  - PowerShell runs as `["powershell","-NoProfile","-NonInteractive","-EncodedCommand", b64(utf-16-le)]`.
  - `sh` runs as `["sh","-c",cmd]`.
  - `cmd` keeps using shell=True (today's behaviour). On Linux it maps to `sh`.

### Task 4: Headless CLI
**Files:** Modify `peerlink/cli.py`. Test: `tests/test_cli.py`.
**Produces:**
- `peerlink serve`, `peerlink pair <ip> [port]`, `peerlink accept`, `peerlink mode [m]`, `peerlink allow <folder>`, `peerlink status`, `peerlink --version`.
- `peerlink accept` reads the pending pairs that `serve` writes to `~/.peerlink/pending_pairs.json`, and writes its answers to `~/.peerlink/pair_answers/<id>`. `serve` polls them, because it runs as a separate process.
- [ ] Tests:
  - `test_cli_mode_sets_and_prints`
  - `test_cli_allow_adds_folder`
  - `test_accept_file_handshake` (unit-level, using the files only)

### Task 5: Generic docs, agent setup guide, PyInstaller build
**Files:**
- Create: `AGENT_SETUP.md`, `peerlink.spec` (PyInstaller), `.gitignore`, `LICENSE` (MIT).
- Modify: `peerlink/AGENT_GUIDE.md`, `README.md`, `pyproject.toml` (version, dev dependencies: hypothesis, ruff, pyinstaller).
- [ ] The guide no longer mentions the owner's hardware.
- [ ] `AGENT_SETUP.md` covers install → start → pair → register MCP (Claude, Codex, opencode, Hermes, and a generic JSON block) → mode → first call → troubleshooting.
- [ ] Local check: `uv run pyinstaller peerlink.spec` builds `dist/PeerLink/PeerLink`, and `dist/PeerLink/PeerLink --version` prints the version.

### Task 6: CI/CD
**Files:** Create `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `tests/test_props.py`, `tests/test_e2e.py`.
- [ ] `test_props.py`:
  - Hypothesis: `inbox_path` never returns a path outside the inbox for any text.
  - `pair_code` is symmetric and always 6 digits.
- [ ] `test_e2e.py`: two `serve` subprocesses with separate homes and ports, then pair through `server.connect` plus a file answer, a file round trip, a bypass host job, and a download from a local server. Runs on both OSes.
- [ ] `ci.yml`: ruff, then a pytest matrix (ubuntu-latest and windows-latest × Python 3.11, 3.12, 3.13), then pip-audit.
- [ ] `release.yml`: on a `v*` tag, PyInstaller on both OSes, a `--version` smoke test, zip or tar.gz, SHA256SUMS, then `softprops/action-gh-release`.
