import os
import tempfile
import time

_tmp = tempfile.mkdtemp(prefix="peerlink-test-")
os.environ["PEERLINK_HOME"] = os.path.join(_tmp, "home")
os.environ["PEERLINK_INBOX"] = os.path.join(_tmp, "inbox")
os.environ["PEERLINK_NO_NOTIFY"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from peerlink import server, store  # noqa: E402

store.setup()
store.ensure_identity()

TOKEN = "t" * 40


@pytest.fixture
def paired():
    store.write_json(store.PEER, {"name": "other", "ip": "127.0.0.1", "port": store.PORT, "cert": store.my_cert(),
                                  "fp": store.fingerprint(store.my_cert()), "token_in": TOKEN, "token_out": TOKEN})
    for f in (store.PAUSED, store.POLICY, store.SETTINGS):
        f.unlink(missing_ok=True)
    server.HEADLESS = False
    yield TestClient(server.app, client=("192.168.1.5", 5000), headers={"Authorization": f"Bearer {TOKEN}"})
    store.PEER.unlink(missing_ok=True)
    store.SETTINGS.unlink(missing_ok=True)


def wait(job_id, client, until=("done", "failed", "cancelled"), s=10):
    end = time.time() + s
    while time.time() < end:
        j = client.get(f"/jobs/{job_id}").json()
        if j["status"] in until:
            return j
        time.sleep(0.1)
    raise AssertionError(j)


def pytest_runtest_logreport(report):
    """On GitHub, turn each failure into a public annotation (job logs need a sign-in to read)."""
    if report.failed and os.environ.get("GITHUB_ACTIONS"):
        msg = str(report.longrepr)[-1500:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"\n::error title={report.nodeid}::{msg}")
