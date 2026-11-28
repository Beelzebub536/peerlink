# PyInstaller build: one folder with PeerLink (window, no console) and peerlink-cli (console) sharing the same files.
# Build: uv run pyinstaller --noconfirm peerlink.spec  ->  dist/PeerLink/
import re

a = Analysis(
    ["packaging/entry.py"],
    datas=[("peerlink/dashboard.html", "peerlink"), ("peerlink/AGENT_GUIDE.md", "peerlink"),
           ("peerlink/sandbox.yaml", "peerlink")],
    hiddenimports=["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
                   "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on"],
    excludes=["tkinter", "hypothesis", "pytest", "_pytest", "PyQt6.QtQuick3D", "PyQt6.QtMultimedia",
              "PyQt6.QtBluetooth", "PyQt6.QtSensors", "PyQt6.QtSerialPort", "PyQt6.QtTest", "PyQt6.QtPdf"],
)

# Linux (Qt): keep only what QtWebEngineWidgets loads (checked with ldd); Qt otherwise ships ~470 MB.
QT_KEEP = {"Core", "DBus", "Gui", "Network", "OpenGL", "Positioning", "PrintSupport", "Qml", "QmlMeta", "QmlModels",
           "QmlWorkerScript", "Quick", "QuickWidgets", "WebChannel", "WebEngineCore", "WebEngineWidgets", "Widgets",
           "XcbQpa", "WaylandClient", "WlShellIntegration"}
QT_PLUGINS_DROP = ("egldeviceintegrations", "generic", "position", "printsupport", "networkinformation")


def wanted(dest: str) -> bool:
    d = dest.replace("\\", "/")
    if "PyQt6/Qt6/" not in d:
        return True
    lib = re.search(r"/lib/libQt6(\w+?)\.so", d)
    if lib:
        return lib.group(1) in QT_KEEP
    if "/Qt6/qml/" in d:
        return False
    if "/Qt6/translations/" in d:  # WebEngine needs one locale pack; the UI is English
        return d.endswith("qtwebengine_locales/en-US.pak")
    return not any(f"/plugins/{p}/" in d for p in QT_PLUGINS_DROP)


a.binaries = [b for b in a.binaries if wanted(b[0])]
a.datas = [x for x in a.datas if wanted(x[0])]

pyz = PYZ(a.pure)
gui = EXE(pyz, a.scripts, exclude_binaries=True, name="PeerLink", console=False)
cli = EXE(pyz, a.scripts, exclude_binaries=True, name="peerlink-cli", console=True)
coll = COLLECT(gui, cli, a.binaries, a.datas, name="PeerLink")
