# PeerLink public release: design (2026-11-28)

## Why
PeerLink currently works only for the owner's laptop and PC. The goal is that anyone can double-click an installer, pair two machines, and let any MCP-capable agent (Claude Code, Codex, opencode, Hermes, …) running on a weak machine drive a strong machine, including one that is **headless** (no screen, nobody at it). The owner's own use (ComfyUI video, VoiceStudio voice) is the first real user.

## Goals
- A `PeerLink.exe` for Windows and a Linux binary, built and released by GitHub CI.
- Permission **modes** set in advance on the machine that runs the work. No reviewer model.
- A headless server mode, with pairing and mode changes from the command line.
- Fixes for the 2026-11-27 critique: long jobs, progress, clear timeout errors, PowerShell, jobs that survive a restart, read-only checks without a click, and pairing that a LAN device can't block.
- `AGENT_SETUP.md`: a guide any agent can follow from zero to a working pair.
- CI that tests the edge cases on Linux and Windows.

## Non-goals
- A reviewer or classifier model. The owner rejected it.
- "Approve similar actions for N minutes". A bad agent could slip a harmful command into that window.
- macOS builds, code signing, more than one peer, phone approvals.

## Anti-goals (failure even if it works)
- Any path where the agent or the remote side can approve its own request, or change the mode or policy, over the network.
- Setup that needs a terminal for a non-developer on Windows.

## Approaches considered
- **Distribution:**
  - A PyPI package (`uv tool install`) is easy for developers, but too hard for non-developers.
  - A PyInstaller one-folder app zipped in a GitHub Release builds natively on each OS runner. **Picked.**
  - Briefcase or Tauri: more polish, but a rewrite.
- **Headless approvals:**
  - (1) Rules set in advance. **Picked.**
  - (2) Approving on the calling machine. Rejected: the agent shares that machine's OS user and could approve itself.
  - (3) A phone app. Rejected for now: it adds an outside service.
  - (4) A reviewer model. Rejected by the owner.

## Design

### Modes (per machine, local only)
| mode | safe actions | risky actions |
|---|---|---|
| manual (default) | auto | approve (click) |
| locked | auto | off |
| bypass | auto | auto |

- **Safe:** files, message, comfy, voice, sandbox, download, agent:claude, agent:codex, fs (read-only).
- **Risky:** host, agent:opencode.
- A per-action override still exists (auto/approve/off) and wins over the mode.
- **Headless** (no window): `approve` is impossible, so those requests are refused with "needs a click; this machine is headless".
- The mode is changed only from the window (JS bridge) or the local command line (`peerlink mode <m>`), never over HTTP.

### Headless
- `peerlink serve`: server plus discovery, no window.
- `peerlink pair <ip>`: connects, prints the code, and waits for acceptance on the other side.
- `peerlink accept`: shows a pending request with its code and asks y/N in the terminal.
- `peerlink status` and `peerlink mode` are available too.
- **Windows autostart:** a Startup shortcut runs `PeerLink.exe serve` (hidden), or the windowed app if the user prefers.

### Critique fixes
1. **Download job:** `download(url, sha256?, dest)`.
   - `dest` is inside the inbox or an **allowed folder** that the user adds in the window or CLI (e.g. the ComfyUI models folder).
   - Downloads resume with an HTTP Range request from a `.part` file, check the hash, then rename. Default time limit: 6 hours.
2. **Time limits:** callers may pass `timeout_s`, capped at 6 h. The approval box shows it.
3. **Progress:** `job_status` adds `started`, `elapsed_s`, and for downloads `bytes`/`total`.
4. **Timeout message:** "killed after N s; partial output may remain in <folder>".
5. **PowerShell:** `host_run(command, why, shell="cmd"|"powershell"|"sh")`. PowerShell gets `-EncodedCommand` (base64 UTF-16LE), so no quoting is needed. The approval box shows the plain command.
6. **Persistence:** each job is saved to `~/.peerlink/jobs/<id>.json` whenever its status changes.
   - On start, jobs that were running are marked `failed: PeerLink restarted`, with their outputs kept.
   - Done jobs stay queryable.
7. **Read-only file checks:** `fs_list(path)`, `fs_hash(path)`, plus a process list. Paths must be inside the inbox or the allowed folders. Policy key `fs`, default auto.
8. **Pairing:** up to 5 pending requests at once, each waiting 60 s; a new one drops the oldest. Errors use distinct words: "nobody approved within 10 min" vs "time limit N s reached".

### UX
- The agent guide is generic: it says "call `peer_status`" instead of describing the owner's machines.
- `AGENT_SETUP.md` covers:
  1. download the release and install (Windows/Linux)
  2. start it (window or `serve`)
  3. pair
  4. register MCP: `peerlink install` for known agents, plus a generic JSON block for any MCP client
  5. set the mode
  6. a first call and troubleshooting
- **Settings in the window:** ComfyUI URL, VoiceStudio URL, allowed folders, mode.
- **Desktop notification** when an approval is waiting: `notify-send` on Linux, a PowerShell toast on Windows.

### CI/CD (GitHub Actions)
- **On every push and pull request:**
  - `ruff check`
  - `pytest` on ubuntu and windows with Python 3.11, 3.12 and 3.13
  - a Hypothesis property test for path checks and pair codes
  - a two-instance end-to-end test (pairing, files, host job, download from a local test server) on both OSes
  - `pip-audit`
- **On a `v*` tag:**
  - PyInstaller one-folder builds on windows-latest (zip with `PeerLink.exe`) and ubuntu-latest (tar.gz)
  - a smoke test that `PeerLink --version` runs
  - SHA256SUMS, then a GitHub Release with all of these

## Left to the builder (my calls)
- **Windows window engine:** PyInstaller bundles pywebview with EdgeChromium (WebView2 ships with Windows 11).
- **Linux build:** includes Qt WebEngine, so it is large (about 300 MB). Acceptable for now.
- **Allowed folders** are stored in `~/.peerlink/settings.json` along with the URLs.
- **Linux binary:** a plain tarball, not an AppImage, which is simpler.
