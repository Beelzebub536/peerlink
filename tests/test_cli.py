import threading
import time

import pytest
from fastapi.testclient import TestClient

from peerlink import __version__, cli, server, store


def test_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_cli_mode_sets_and_prints(capsys):
    assert cli.main(["mode", "locked"]) == 0
    assert store.mode() == "locked" and "locked" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["mode", "yolo"])
    cli.main(["mode", "manual"])


def test_cli_policy_and_status(capsys):
    cli.main(["policy", "host", "off"])
    assert store.effective("host") == "off"
    cli.main(["status"])
    assert "(override)" in capsys.readouterr().out
    cli.main(["policy", "host", "default"])


def test_cli_allow_adds_and_removes_folder(tmp_path):
    cli.main(["allow", str(tmp_path)])
    cli.main(["allow", str(tmp_path)])  # no duplicates
    assert store.settings()["allowed_dirs"] == [str(tmp_path.resolve())]
    cli.main(["allow", "--remove", str(tmp_path)])
    assert store.settings()["allowed_dirs"] == []


def test_cli_accept_with_code_handshake():
    body = {"cert": store.my_cert(), "token": "k" * 40, "name": "laptop"}
    out = {}
    t = threading.Thread(target=lambda: out.update(
        r=TestClient(server.app, client=("192.168.7.7", 1)).post("/pair", json=body)))
    t.start()
    for _ in range(60):
        pend = store.read_json(server.PENDING_FILE) or []
        if pend:
            break
        time.sleep(0.05)
    assert cli.main(["accept", "--code", "000000" if pend[0]["code"] != "000000" else "111111"]) == 0  # wrong code
    t.join()
    assert out["r"].status_code == 403 and store.peer() is None


def test_cli_accept_nothing_waiting():
    store.write_json(server.PENDING_FILE, [])
    assert cli.main(["accept", "--code", "123456"]) == 1


def test_pause_resume_unpair():
    cli.main(["pause"])
    assert store.paused()
    cli.main(["resume"])
    assert not store.paused()
