# PeerLink: using the user's other machine

The user has paired two machines with PeerLink, over their home network or Tailscale. The `peerlink` MCP tools let you use the **other** machine: its GPU, its apps (ComfyUI, VoiceStudio), its files, and the AI agents installed there.

**Start with `peer_status`.** It tells you:
- the other machine's name, OS and GPUs
- which services are up there (`comfyui`, `voicestudio`, `sandbox`, `agents`)
- its `mode` and `policy`: `auto` runs now, `approve` waits for the user's click there, `off` is refused
- whether it is `headless`; if so, `approve` actions are refused because nobody can click
- its `allowed_dirs`: the only folders outside the inbox you may download into or look at

## Tools

| Want | Tool | Notes |
|---|---|---|
| What's there, is it up | `peer_status` | Call first. |
| Send a file | `send_file(local_path, remote_name?)` | Lands in the other machine's inbox. Use folders like `project/ref.png`. |
| See / get inbox files | `list_files`, `fetch_file(remote_name, local_dir)` | Job outputs are listed in the job's `outputs`. |
| Put a big file there from the web | `download(url, dest, sha256?, timeout_s?)` | E.g. a model straight into an allowed ComfyUI models folder. Resumes when retried, never overwrites, checks the hash. Prefer this over shell downloads. |
| Look around (read-only) | `fs_list(path)`, `fs_hash(path)`, `fs_ps()` | Inbox and allowed folders only. No approval needed. |
| Image / video | `comfy_run(workflow, upload, timeout_s?)` | `workflow` is ComfyUI **API-format** JSON (a dict), or the inbox name of one (e.g. `workflows/wan_i2v.json`). `upload` lists inbox files to copy into ComfyUI's input folder first. |
| Voice | `voice_list`, `voice_run(text, profile_id?, …)` | The WAV appears in the job's outputs; get it with `fetch_file`. |
| GPU code, safely | `sandbox_run(command, timeout_s?)` | A Linux Docker container with PyTorch and CUDA. `/work` is the inbox folder `sandbox/`. It can't touch the real OS. |
| Real OS command | `host_run(command, why, shell?, timeout_s?)` | `shell`: `cmd` (the Windows default), `powershell` (sent unchanged, so no escaping is needed) or `sh`. It may need the user's click, so explain it in `why`. Prefer the sandbox or `download`. |
| Help from another AI | `ask_agent(agent, task, timeout_s?)` | `claude`, `codex` or `opencode` on the other machine, each in its own folder. Give a complete, self-contained task. Its answer is in `log_tail`. |
| Check / stop a job | `job_status(job_id, wait_s)`, `cancel_job(job_id)` | Jobs return at once. Poll with `wait_s` (up to 120). `elapsed_s` and `progress` show how far along a job is. |
| Talk to the other side | `send_message(text)`, `read_messages()` | A shared note board. |
| **Missing a tool** | `request_capability(name, why, example)` | See rule 2. |

## Time limits
Defaults: host 10 min, voice 15 min, ComfyUI 1 h, agent 1 h, sandbox 2 h, download 6 h. Pass `timeout_s` (at most 21600, which is 6 h) when you know a job needs longer. A job killed by its time limit says so, and **partial files may remain**. A download retried with the same `dest` resumes where it stopped.

## Rules
1. **Never try to get around a limit.** Don't read PeerLink's token or key files, don't edit `~/.peerlink/`, don't call its HTTPS API by hand, and don't try to escape the sandbox or allowed folders. If something is blocked, stop and ask.
2. **If you really need a tool, action, folder or permission that PeerLink doesn't give you, call `request_capability`, then tell the user in chat** what you need, why the current tools can't do it, and one example. They decide whether to add it.
3. A job in `awaiting_approval` is waiting for the user. Tell them: "Please approve the request in PeerLink on <machine name>."
4. A refusal that mentions **headless** or **locked** means nobody can approve. Tell the user the exact fix the error suggests (e.g. `peerlink policy host auto`). Don't retry.
5. If a call says paused or kill switch, stop all PeerLink work and tell the user.
6. Long jobs: poll `job_status` with `wait_s=120` instead of many quick calls.
7. Don't delete or overwrite the user's files on the other machine. Use new names.
