"""PeerLink command line: the window app, a headless server, pairing, modes, and agent registration."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__, store

FROZEN = getattr(sys, "frozen", False)  # running from the PyInstaller build


def _exe(name: str) -> str | None:
    """Path of one of our own programs: next to us when frozen, else on PATH."""
    if FROZEN:
        p = Path(sys.executable).with_name(name + (".exe" if os.name == "nt" else ""))
        return str(p) if p.exists() else None
    return shutil.which(name)


def mcp_command() -> list[str]:
    exe = _exe("peerlink-cli") or _exe("peerlink")
    return [exe, "mcp"] if exe else [sys.executable, "-m", "peerlink", "mcp"]


def app_command(headless: bool) -> list[str]:
    if headless:
        return mcp_command()[:-1] + ["serve"]
    exe = _exe("PeerLink") or _exe("peerlink-app")
    return [exe] if exe else [sys.executable, "-m", "peerlink", "app"]


# ---- install -------------------------------------------------------------

def install(headless: bool):
    cmd, done = mcp_command(), []
    if shutil.which("claude"):
        subprocess.run(["claude", "mcp", "remove", "-s", "user", "peerlink"], capture_output=True)
        subprocess.run(["claude", "mcp", "add", "-s", "user", "peerlink", "--", *cmd], check=True, capture_output=True)
        skill = Path.home() / ".claude/skills/peerlink/SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        guide = Path(__file__).with_name("AGENT_GUIDE.md").read_text(encoding="utf-8")
        skill.write_text("---\nname: peerlink\ndescription: Use the user's other paired machine through the peerlink "
                         "MCP tools: send/fetch files, download models onto it, run ComfyUI or VoiceStudio there, run "
                         "GPU code in its sandbox, run approved commands, or ask an AI agent there for help.\n---\n\n"
                         + guide, encoding="utf-8")
        done.append("Claude Code (MCP + skill)")
    if shutil.which("codex"):
        subprocess.run(["codex", "mcp", "remove", "peerlink"], capture_output=True)
        subprocess.run(["codex", "mcp", "add", "peerlink", "--", *cmd], check=True, capture_output=True)
        done.append("Codex (MCP)")
    if shutil.which("opencode"):
        cfg = Path.home() / ".config/opencode/opencode.json"
        data = store.read_json(cfg, None) if cfg.exists() else {"$schema": "https://opencode.ai/config.json"}
        if data is None:
            print(f"! {cfg} is not plain JSON; add peerlink to its 'mcp' section by hand (see below).")
        else:
            data.setdefault("mcp", {})["peerlink"] = {"type": "local", "command": cmd, "enabled": True}
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(json.dumps(data, indent=2), encoding="utf-8")
            done.append("opencode (MCP)")
    shortcuts(headless)
    print("Registered for: " + (", ".join(done) or "no known agents found"))
    print("Any other MCP client (Hermes, Cursor, …): add this stdio server to its config:\n"
          + json.dumps({"peerlink": {"command": cmd[0], "args": cmd[1:]}}, indent=2))
    print(f"Added PeerLink to your apps menu and to startup ({'headless server' if headless else 'window'}).")
    if os.name == "nt":
        print("\nOnce, in PowerShell as Administrator, let your home network (and Tailscale) reach PeerLink:\n"
              f'  New-NetFirewallRule -DisplayName "PeerLink" -Direction Inbound -Protocol TCP -LocalPort {store.PORT} '
              "-RemoteAddress LocalSubnet,100.64.0.0/10 -Action Allow\n"
              f'  New-NetFirewallRule -DisplayName "PeerLink discovery" -Direction Inbound -Protocol UDP '
              f"-LocalPort {store.PORT} -RemoteAddress LocalSubnet -Action Allow")


def shortcuts(headless: bool):
    window, start_cmd = app_command(False), app_command(headless)
    if os.name == "nt":
        start = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs"
        for old in (start / "PeerLink.cmd", start / "Startup/PeerLink.cmd"):
            old.unlink(missing_ok=True)
        # Start menu only lists real .lnk files. Values go in via env vars, so odd paths can't break the script.
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:PL_LNK);$s.TargetPath=$env:PL_EXE;"
              "$s.Arguments=$env:PL_ARGS;$s.WindowStyle=[int]$env:PL_STYLE;$s.Description='PeerLink';$s.Save()")
        for lnk, c, style in ((start / "PeerLink.lnk", window, "1"),
                              (start / "Startup/PeerLink.lnk", start_cmd, "7" if headless else "1")):
            env = os.environ | {"PL_LNK": str(lnk), "PL_EXE": c[0], "PL_ARGS": subprocess.list2cmdline(c[1:]),
                                "PL_STYLE": style}
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)
    else:
        import shlex
        for d, c in ((Path.home() / ".local/share/applications", window), (Path.home() / ".config/autostart", start_cmd)):
            d.mkdir(parents=True, exist_ok=True)
            (d / "peerlink.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=PeerLink\nComment=Connect your machines\n"
                f"Exec={shlex.join(c)}\nIcon=network-workgroup\nTerminal=false\n", encoding="utf-8")


# ---- headless commands -----------------------------------------------------

def serve():
    from . import server
    server.start(headless=True)
    print(f"PeerLink {__version__} serving headless on port {store.PORT} (mode: {store.mode()}). Ctrl+C to stop.")
    print("Pair from the other machine, then run `peerlink accept` here.")
    server.serve()


def pair(ip: str, port: int):
    from . import server
    store.setup()
    store.ensure_identity()
    print(f"Pairing code: {server.code_for(ip, port)}")
    print("Accept on the other machine (window, or `peerlink accept --code <code>`). Waiting up to 60 s…")
    p = server.connect(ip, port)
    print(f"Paired with {p['name']} ({p['ip']}).")


def accept(code: str | None, reject: bool) -> int:
    from . import server
    pend = store.read_json(server.PENDING_FILE, []) or []
    if not pend:
        print("No pairing request is waiting. Is `peerlink serve` running here, and did the other side start pairing?")
        return 1
    server.ANSWERS.mkdir(parents=True, exist_ok=True)
    for r in pend:
        if code is not None:
            ok = r["code"] == code and not reject
        else:
            ok = input(f"{r['name']} ({r['ip']}) wants to connect. Code {r['code']}. "
                       "Does the other machine show the same code? [y/N] ").strip().lower() == "y"
        (server.ANSWERS / r["id"]).write_text("yes" if ok else "no", encoding="utf-8")
        print(("accepted " if ok else "rejected ") + r["name"])
    return 0


def status():
    store.setup()
    store.ensure_identity()
    p = store.peer()
    print(f"PeerLink {__version__}\nfingerprint {store.fingerprint(store.my_cert())[:16]}…\nmode        {store.mode()}"
          f"\npaired with {p['name'] + ' (' + p['ip'] + ')' if p else 'nobody'}\npaused      {store.paused()}"
          f"\nallowed     {', '.join(store.settings()['allowed_dirs']) or '(inbox only)'}\ninbox       {store.INBOX}")
    for a, v in store.policy().items():
        print(f"  {a:16} {v}{'  (override)' if a in store.overrides() else ''}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="peerlink", description="Pair two machines for you and your AI agents.")
    ap.add_argument("--version", action="version", version=f"PeerLink {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("app", help="open the window (default)")
    sub.add_parser("serve", help="run headless: no window, approvals impossible (use modes)")
    sub.add_parser("mcp", help="MCP server (stdio) for AI agents")
    i = sub.add_parser("install", help="register with Claude/Codex/opencode, add shortcuts and autostart")
    i.add_argument("--headless", action="store_true", help="start `serve` at login instead of the window")
    p = sub.add_parser("pair", help="pair with the machine at IP")
    p.add_argument("ip")
    p.add_argument("port", nargs="?", type=int, default=store.PORT)
    a = sub.add_parser("accept", help="answer pairing requests waiting on this headless machine")
    a.add_argument("--code", help="accept only the request showing this code (non-interactive)")
    a.add_argument("--reject", action="store_true")
    m = sub.add_parser("mode", help="show or set the mode for risky actions")
    m.add_argument("mode", nargs="?", choices=list(store.MACHINE_MODES))
    pol = sub.add_parser("policy", help="override one action: auto, approve, off, or default")
    pol.add_argument("action", choices=store.ACTIONS)
    pol.add_argument("value", choices=[*store.MODES, "default"])
    al = sub.add_parser("allow", help="let the other machine download into / look at a folder")
    al.add_argument("folder")
    al.add_argument("--remove", action="store_true")
    sub.add_parser("status", help="show this machine's PeerLink state")
    for name in ("pause", "resume", "unpair"):
        sub.add_parser(name)
    args = ap.parse_args(argv)

    store.setup()
    if args.cmd in (None, "app"):
        from .app import main as app
        app()
    elif args.cmd == "serve":
        serve()
    elif args.cmd == "mcp":
        from .mcp_server import main as mcp
        mcp()
    elif args.cmd == "install":
        install(args.headless)
    elif args.cmd == "pair":
        pair(args.ip, args.port)
    elif args.cmd == "accept":
        return accept(args.code, args.reject)
    elif args.cmd == "mode":
        if args.mode:
            store.set_setting("mode", args.mode)
            store.audit(event="setting", action="mode", mode=args.mode, by="cli")
        print(f"mode: {store.mode()}")
    elif args.cmd == "policy":
        store.set_policy(args.action, args.value)
        store.audit(event="policy", action=args.action, mode=args.value, by="cli")
        print(f"{args.action}: {store.effective(args.action)}")
    elif args.cmd == "allow":
        dirs = store.settings()["allowed_dirs"]
        folder = str(Path(args.folder).expanduser().resolve())
        new = [d for d in dirs if d != folder] if args.remove else list(dict.fromkeys([*dirs, folder]))
        store.set_setting("allowed_dirs", new)
        print("allowed folders: " + (", ".join(store.settings()["allowed_dirs"]) or "(none)"))
    elif args.cmd == "status":
        status()
    elif args.cmd == "pause":
        store.PAUSED.touch()
        print("paused: every request is refused")
    elif args.cmd == "resume":
        store.PAUSED.unlink(missing_ok=True)
        print("resumed")
    elif args.cmd == "unpair":
        store.PEER.unlink(missing_ok=True)
        print("unpaired")
    return 0


if __name__ == "__main__":
    sys.exit(main())
