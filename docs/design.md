# PeerLink design (2026-11-26)

Two machines on one home LAN (Linux laptop with VoiceStudio, Windows PC with ComfyUI). The same app runs on both.

## Pieces
- **App** (`peerlink-app`): a native window (pywebview) with an HTTPS server and LAN discovery running in the same process.
- **MCP server** (`peerlink mcp`): tools for Claude Code, Codex and opencode. It calls the other machine directly.
- **Sandbox**: a Docker container `peerlink-sandbox` with the GPU. No ports, and it can only see `~/peerlink-inbox/sandbox`.

## Security model
- Enforcement happens on the **receiving** machine. A caller can't skip it, even with the token.
- **Pairing:**
  1. The machines find each other with a UDP broadcast.
  2. Pressing Connect sends this machine's certificate to the other one.
  3. Both screens show a 6-digit code made from both certificate fingerprints, and you accept on the other machine.
  4. Each side saves the other's certificate (pinned) plus a random token.
- **Every call:** TLS checked against the pinned certificate (no CA), plus a bearer token checked in constant time, plus a check that the source is a private IP or a Tailscale address (`100.64.0.0/10`).
- **Away from home:** Tailscale carries the traffic; PeerLink finds tailnet devices with `tailscale status --json` and remembers every address of the paired peer, trying them in order. The pairing code and pinning are unchanged, so Tailscale is only a road, not trusted with identity.
- **Modes** (risky actions = `host`, `agent:opencode`): manual (click), locked (refused) and bypass (allowed). Safe actions are auto. A per-action override (`auto`/`approve`/`off`) wins over the mode. When **headless**, `approve` is refused, because nobody can click. Full details are in `docs/superpowers/specs/2026-11-28-public-release-design.md`.
  - Policy, approvals, pause and unpair are available **only in the window** (the pywebview JS bridge), never over HTTP. A remote caller can't approve its own command.
- **Files** go only into `~/peerlink-inbox`. The path is checked, the upload is hash-checked, it's written to a temp file and then renamed, and the disk-space check runs before writing.
- **Pause** (kill switch) rejects all incoming calls with 503, refuses outgoing MCP calls, and kills running jobs.
- Every incoming request goes to `~/.peerlink/audit.jsonl`.

## Actions
`files`, `message`, `comfy` (ComfyUI API at :8188), `voice` (VoiceStudio `/generate` at :3900), `sandbox` (docker exec), `host` (real shell, approval required), `agent:<claude|codex|opencode>` (headless agent in `~/peerlink-inbox/agents/<job>`).

## Known limits
- An agent running **on the receiving machine itself**, as the same OS user, could edit `~/.peerlink/policy.json`. The OS user is the trust boundary.
- One peer only, which is enough for two machines.
