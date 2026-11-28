"""State on disk: paths, JSON files, audit log, TLS identity, safe inbox paths."""
import datetime
import hashlib
import json
import os
import re
import socket
import ssl
import threading
import time
from pathlib import Path

HOME = Path(os.environ.get("PEERLINK_HOME", Path.home() / ".peerlink"))
INBOX = Path(os.environ.get("PEERLINK_INBOX", Path.home() / "peerlink-inbox"))
PORT = int(os.environ.get("PEERLINK_PORT", "7300"))

CERT, KEY = HOME / "cert.pem", HOME / "key.pem"
PEER, POLICY, PAUSED, SETTINGS = HOME / "peer.json", HOME / "policy.json", HOME / "paused", HOME / "settings.json"
AUDIT, MESSAGES, REQUESTS = HOME / "audit.jsonl", HOME / "messages.jsonl", HOME / "requests.jsonl"
JOBS = HOME / "jobs"

SAFE = ["files", "message", "comfy", "voice", "sandbox", "download", "fs", "agent:claude", "agent:codex"]
RISKY = ["host", "agent:opencode"]
ACTIONS = SAFE + RISKY
MODES = ("auto", "approve", "off")  # per-action override values
MACHINE_MODES = {"manual": "approve", "locked": "off", "bypass": "auto"}  # what RISKY actions get
DEFAULT_SETTINGS = {
    "mode": "manual",
    "comfy_url": os.environ.get("PEERLINK_COMFY_URL", "http://127.0.0.1:8188"),
    "voice_url": os.environ.get("PEERLINK_VOICE_URL", "http://127.0.0.1:3900"),
    "allowed_dirs": [],
}
MAX_TIMEOUT_S = 6 * 3600

_lock = threading.Lock()


def setup():
    for d in (HOME, JOBS):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    INBOX.mkdir(parents=True, exist_ok=True)


def _retry(fn, tries: int = 40):
    """Windows briefly locks a file another thread is reading or replacing; Linux never raises here."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05)


def read_json(path: Path, default=None):
    try:
        return json.loads(_retry(lambda: path.read_text(encoding="utf-8")))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data):
    # Unique temp name: two threads saving the same file must not share one.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    _retry(lambda: os.replace(tmp, path))


def append_jsonl(path: Path, rec: dict):
    rec = {"ts": datetime.datetime.now().isoformat(timespec="seconds")} | rec
    with _lock, open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def tail_jsonl(path: Path, n: int = 50) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-n:]
    except FileNotFoundError:
        return []
    return [json.loads(l) for l in lines if l.strip()]


def audit(**rec):
    append_jsonl(AUDIT, rec)


def settings() -> dict:
    saved = read_json(SETTINGS, {}) or {}
    s = DEFAULT_SETTINGS | {k: v for k, v in saved.items() if k in DEFAULT_SETTINGS}
    if s["mode"] not in MACHINE_MODES:
        s["mode"] = "manual"
    return s


def set_setting(key: str, value):
    """Local only (window or CLI). Never reachable over HTTP."""
    if key not in DEFAULT_SETTINGS:
        raise ValueError(f"unknown setting {key}")
    if key == "mode" and value not in MACHINE_MODES:
        raise ValueError(f"mode must be one of {list(MACHINE_MODES)}")
    if key == "allowed_dirs":
        value = [str(Path(d).expanduser().resolve()) for d in value]
        for d in value:
            if not Path(d).is_dir():
                raise ValueError(f"not a folder: {d}")
    write_json(SETTINGS, (read_json(SETTINGS, {}) or {}) | {key: value})


def mode() -> str:
    return settings()["mode"]


def overrides() -> dict:
    saved = read_json(POLICY, {}) or {}
    return {k: v for k, v in saved.items() if k in ACTIONS and v in MODES}


def effective(action: str) -> str:
    """auto | approve | off. A per-action override wins; otherwise safe = auto, risky = the machine mode."""
    if action in overrides():
        return overrides()[action]
    return "auto" if action in SAFE else MACHINE_MODES[mode()]


def policy() -> dict:
    return {a: effective(a) for a in ACTIONS}


def set_policy(action: str, value: str):
    """value: auto/approve/off, or 'default' to drop the override."""
    if action not in ACTIONS or value not in (*MODES, "default"):
        raise ValueError(f"bad policy {action}={value}")
    o = overrides()
    if value == "default":
        o.pop(action, None)
    else:
        o[action] = value
    write_json(POLICY, o)


def paused() -> bool:
    return PAUSED.exists()


def peer() -> dict | None:
    return read_json(PEER)


# ---- TLS identity -------------------------------------------------------

def ensure_identity():
    if CERT.exists() and KEY.exists():
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"peerlink-{socket.gethostname()}")])
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    # Self-signed CA cert: the peer pins it as its only trust anchor.
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, False, False, False), critical=True)
            .add_extension(ski, critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), critical=False)
            .sign(key, hashes.SHA256()))
    KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    os.chmod(KEY, 0o600)
    CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def my_cert() -> str:
    return CERT.read_text()


def fingerprint(cert_pem: str) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert_pem)).hexdigest()


def pair_code(fp_a: str, fp_b: str) -> str:
    """6 digits both screens show; a man-in-the-middle changes one fingerprint, so the codes differ."""
    h = hashlib.sha256("".join(sorted([fp_a, fp_b])).encode()).hexdigest()
    return f"{int(h, 16) % 10**6:06d}"


def client_ctx(peer_cert_pem: str) -> ssl.SSLContext:
    """Trust exactly the pinned peer cert, nothing else."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False  # IP changes on DHCP; the pinned cert is the identity
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=peer_cert_pem)
    return ctx


# ---- inbox paths ---------------------------------------------------------

_NAME = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")


def inbox_path(name: str) -> Path:
    """Resolve a relative name inside the inbox or raise ValueError."""
    if not _NAME.fullmatch(name) or any(p in (".", "..") for p in name.split("/")):
        raise ValueError(f"bad file name: {name!r} (use letters, digits, . _ - and / only)")
    root = INBOX.resolve()
    p = (root / name).resolve()
    if not p.is_relative_to(root):  # symlink escape
        raise ValueError(f"bad file name: {name!r}")
    return p


def allowed_path(path: str) -> Path:
    """A relative name goes in the inbox; an absolute path must be inside the inbox or an allowed folder."""
    if not Path(path).expanduser().is_absolute():
        return inbox_path(path)
    p = Path(path).expanduser().resolve()  # resolve() follows symlinks, so a link can't point outside
    roots = [INBOX.resolve(), *(Path(d).resolve() for d in settings()["allowed_dirs"])]
    if not any(p.is_relative_to(r) for r in roots):
        raise ValueError(f"{path} is outside the inbox and the allowed folders "
                         f"({', '.join(map(str, roots))}). The user can add a folder in PeerLink.")
    return p
