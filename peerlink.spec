# PyInstaller build: one folder with PeerLink (window, no console) and peerlink-cli (console) sharing the same files.
# Build: uv run pyinstaller --noconfirm peerlink.spec  ->  dist/PeerLink/
a = Analysis(
    ["packaging/entry.py"],
    datas=[("peerlink/dashboard.html", "peerlink"), ("peerlink/AGENT_GUIDE.md", "peerlink"),
           ("peerlink/sandbox.yaml", "peerlink")],
    hiddenimports=["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
                   "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on"],
    excludes=["tkinter"],
)
pyz = PYZ(a.pure)
gui = EXE(pyz, a.scripts, exclude_binaries=True, name="PeerLink", console=False)
cli = EXE(pyz, a.scripts, exclude_binaries=True, name="peerlink-cli", console=True)
coll = COLLECT(gui, cli, a.binaries, a.datas, name="PeerLink")
