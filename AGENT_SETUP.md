# PeerLink setup guide for AI agents

You are an AI agent (Claude Code, Codex, opencode, Hermes, or any MCP client). Your user wants you on the **weak machine** (the "client") to use a **strong machine** (the "worker": big GPU, ComfyUI, and so on), maybe with nobody sitting at the worker. Follow these steps in order, run each command, and check its result before moving on. Ask the user only where a step says **USER**.

Download link pattern used below: `https://github.com/OWNER/peerlink/releases/latest/download/<file>`
(Replace `OWNER` with the GitHub account that publishes PeerLink. It's in the README you were given.)

---

## 0. What you need
- Two machines that can reach each other: the same home network, or both on Tailscale.
- Windows 10/11 or Linux (x86-64) on each one.
- Optional, on the worker:
  - Docker (Docker Desktop on Windows, Docker plus nvidia-container-toolkit on Linux) for `sandbox_run`.
  - ComfyUI and/or VoiceStudio for images, video and voice.

## 1. Install on BOTH machines

**Windows (PowerShell, no admin needed):**
```powershell
$d="$env:LOCALAPPDATA\Programs\PeerLink"; $z="$env:TEMP\PeerLink-windows.zip"
Invoke-WebRequest "https://github.com/OWNER/peerlink/releases/latest/download/PeerLink-windows.zip" -OutFile $z
Expand-Archive $z -DestinationPath $d -Force
& "$d\peerlink-cli.exe" --version
```
On Windows, the command is `"$d\peerlink-cli.exe"` everywhere this guide says `peerlink`.

**Linux:**
```bash
mkdir -p ~/.local/opt && curl -fsSL "https://github.com/OWNER/peerlink/releases/latest/download/PeerLink-linux.tar.gz" | tar -xz -C ~/.local/opt
ln -sf ~/.local/opt/PeerLink/peerlink-cli ~/.local/bin/peerlink && peerlink --version
```

**From source, on either OS, if you have `uv`:** `uv tool install git+https://github.com/OWNER/peerlink`. That gives you `peerlink`.

✅ It prints `PeerLink <version>`.

## 2. Register PeerLink with the agents on each machine
```bash
peerlink install            # client: start the window at login
peerlink install --headless # worker with no screen: start the server at login
```
- This registers the MCP server for Claude Code (plus a skill), Codex and opencode. It also prints a JSON block for any other MCP client, and adds the autostart shortcut.
- **Other agents (Hermes, Cursor, …):** add the printed `peerlink` stdio server, `command` plus `args: ["mcp"]`, to that agent's MCP config. For Hermes Agent that's the `mcp_servers:` section of its config file; check its docs for the exact path.
- **Windows, USER (once, PowerShell as Administrator):** run the two `New-NetFirewallRule` lines that `install` printed. Without them the other machine can't connect.

## 3. Start PeerLink
- **Machine with a screen:** open **PeerLink** from the apps / Start menu.
- **Headless worker:** run `peerlink serve`. After `install --headless` it starts at login by itself.

## 4. Pair (once)
The two machines must prove to each other that no one is in the middle, so this step needs someone on each side once. That can be the user, or an agent already running on each machine.

1. On the **client**, run `peerlink pair <worker-ip>`.
   - Find the worker's IP with `ipconfig` on Windows or `hostname -I` on Linux, or use its Tailscale `100.x` address.
   - It prints `Pairing code: 123456` and waits 60 s.
2. On the **worker**, within those 60 s, run `peerlink accept --code 123456` with the same code. With a window, the user can press **Accept** instead after checking the code.
3. ✅ The client prints `Paired with <worker>`.

If the worker has a window, the client can press **Connect** in its own window instead of running `pair`.

## 5. Choose what the worker allows (on the WORKER, locally)

| Command | Effect |
|---|---|
| `peerlink mode manual` | Default. Risky actions (real-OS commands, opencode) need a click in the window. **Headless: they are refused.** |
| `peerlink mode locked` | Risky actions are always refused. |
| `peerlink mode bypass` | Everything runs. Only if the user explicitly wants this. |
| `peerlink policy host auto` | Allow just real-OS commands, leaving the rest as the mode says. |
| `peerlink allow "D:\ComfyUI\models"` | Let `download` and the `fs_*` tools use that folder. |

**USER decides** mode and policy. Ask before choosing `bypass` or `policy host auto`. These can't be changed over the network, which is by design.

## 6. Check it works
Restart your agent session so it loads the MCP server, then call `peer_status`.
✅ You see the worker's name, GPU and services. Read `peerlink/AGENT_GUIDE.md` (the MCP server also sends it to you as instructions) for how to use each tool.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Can't reach the other machine` | Is the worker on, with PeerLink running? Windows firewall rules (step 2)? Same network or both on Tailscale? |
| `not paired or bad token` | Pair again (step 4). |
| `... running headless` / `locked` | Nobody can approve. Ask the user to run the `peerlink policy …` or `peerlink mode …` command the error names, on the worker. |
| `outside the inbox and the allowed folders` | Ask the user to run `peerlink allow <folder>` on the worker. |
| `could not start the Docker sandbox` | Docker isn't installed or running on the worker, or has no GPU support. |
| A tool you need doesn't exist | Call `request_capability`, then tell the user. |
| Check the worker's state | `peerlink status` on the worker. |
