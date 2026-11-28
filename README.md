# PeerLink

**Let your AI agent use your other computer.** Pair two machines once. After that, Claude Code, Codex, opencode, Hermes, or any MCP agent on one machine can use the other machine's GPU, ComfyUI, VoiceStudio, files and AI agents. It works with a window or headless, on Windows and Linux, over your home network or Tailscale.

The worker machine decides what is allowed. An agent can never approve its own request or change those rules over the network.

## What an agent can do on the other machine

| Tool | Default |
|---|---|
| Send / fetch / list files (inbox only) | auto |
| `download` a URL into the inbox or a folder you allow (resumes, checks the hash) | auto |
| `fs_list` / `fs_hash` / `fs_ps` read-only checks | auto |
| `comfy_run` (ComfyUI), `voice_run` (VoiceStudio) | auto |
| `sandbox_run`: GPU Docker container that sees only one folder | auto |
| `ask_agent`: start Claude or Codex there | auto |
| `ask_agent`: start opencode there | follows the mode |
| `host_run`: real OS command (cmd, PowerShell or sh) | follows the mode |

**Modes** (risky actions only):
- **Manual:** ask me in the window. This is the default.
- **Locked:** refuse.
- **Bypass:** allow everything.

Any single action can be set to auto, approve or off. A headless machine can't ask, so in Manual mode risky actions are refused there.

## Install

Download the latest release for your system from [Releases](https://github.com/Beelzebub536/peerlink/releases/latest):
- **Windows:** `PeerLink-windows.zip`. Unzip it and run `PeerLink.exe`.
- **Linux:** `PeerLink-linux.tar.gz`. Extract it and run `PeerLink`, or `peerlink-cli serve` for headless.

Then, once on each machine, register it with your agents:
```bash
peerlink-cli install
```
On Windows, run the two firewall lines it prints in an Administrator PowerShell.

Agents can do the whole setup themselves: point yours at **[AGENT_SETUP.md](AGENT_SETUP.md)**.

## Connect
Open PeerLink on both machines. The other one shows up under **Connection**.
1. Press **Connect**.
2. Check that both screens show the same 6-digit code.
3. Press **Accept** on the other machine.

**Headless:**
1. On the client, run `peerlink-cli pair <ip>`.
2. On the worker, run `peerlink-cli accept --code <code>`.

**Away from home:** install [Tailscale](https://tailscale.com/download) on both machines with the same account. PeerLink finds the other machine through it automatically.

## Everyday controls

| | Window | Command line |
|---|---|---|
| Mode | "What the other machine may do here" | `peerlink-cli mode manual\|locked\|bypass` |
| One action | the select next to it | `peerlink-cli policy host auto` |
| Folders it may use | Settings → Add folder | `peerlink-cli allow <folder>` |
| Kill switch | **Pause everything** | `peerlink-cli pause` / `resume` |
| Forget the other machine | **Unpair** | `peerlink-cli unpair` |
| State | the whole window | `peerlink-cli status` |

Agents list the tools they wish they had under **Tool requests from agents** in the window, and they tell you in chat as well.

## Security
- Pairing compares a 6-digit code made from both machines' certificate fingerprints, which catches a man in the middle.
- After pairing, each call is checked three ways:
  - TLS against the pinned certificate (no certificate authority involved)
  - a random token, compared in constant time
  - the source address must be your private network or Tailscale
- Mode, policy, approvals and allowed folders can be changed only on that machine, never over the network.
- Files stay inside `~/peerlink-inbox` and folders you allow. Uploads and downloads are hash-checked, and nothing is ever overwritten.
- Every request is logged to `~/.peerlink/audit.jsonl` and shown in the window.
- **Limit:** an agent running on a machine as your own user could edit that machine's `~/.peerlink/` files. Your OS user account is the trust boundary.

Details: [docs/design.md](docs/design.md).

## Develop
```bash
uv sync && uv run pytest && uv run ruff check .
```
```bash
uv run pyinstaller --noconfirm peerlink.spec
```
The second command builds the release folder at `dist/PeerLink/`. CI tests on Linux and Windows with Python 3.11–3.13. Pushing a `v*` tag publishes a release.

MIT licensed.
