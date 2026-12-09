"""
Password protection for using the studio from other devices (phones, tablets, other computers).

This computer itself never needs the password. Every other device must sign in. A request that
came through a proxy or tunnel (Tailscale Serve, Cloudflare, ...) counts as another device even
though it arrives from 127.0.0.1.
"""
import hashlib
import ipaddress
import json
import secrets
import socket
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

import core

FILE = core.ROOT / "access.json"
MIN_LEN = 6
FORWARD_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded",
                   "X-Real-IP", "CF-Connecting-IP", "Tailscale-User-Login")
MAX_FAILS, FAIL_WINDOW = 8, 15 * 60   # per device address
_fails, _lock = {}, threading.Lock()


def _load():
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d):
    FILE.write_text(json.dumps(d, indent=2), encoding="utf-8")


def secret_key():
    """Signs the sign-in cookie. Made once and kept, so devices stay signed in after a restart."""
    d = _load()
    if not d.get("secret"):
        d["secret"] = secrets.token_hex(32)
        _save(d)
    return d["secret"]


def has_password():
    return bool(_load().get("hash"))


def set_password(pw):
    pw = (pw or "").strip()
    if len(pw) < MIN_LEN:
        raise ValueError(f"The password needs at least {MIN_LEN} characters.")
    d = _load()
    d["hash"] = generate_password_hash(pw)
    d["secret"] = d.get("secret") or secrets.token_hex(32)
    _save(d)


def version():
    """Changes with the password: a new password signs every device out."""
    return hashlib.sha256(_load().get("hash", "").encode()).hexdigest()[:16]


def check(pw):
    h = _load().get("hash")
    return bool(h) and check_password_hash(h, pw or "")


def is_local(req):
    try:
        loop = ipaddress.ip_address(req.remote_addr or "").is_loopback
    except ValueError:
        loop = False
    return loop and not any(h in req.headers for h in FORWARD_HEADERS)


def can_try(ip):
    now = time.time()
    with _lock:
        recent = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        _fails[ip] = recent
        return len(recent) < MAX_FAILS


def failed(ip):
    with _lock:
        _fails.setdefault(ip, []).append(time.time())


def cleared(ip):
    with _lock:
        _fails.pop(ip, None)


def addresses(port):
    """Addresses other devices can open: home Wi-Fi first, then Tailscale (100.x)."""
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:   # sends nothing
            s.connect(("10.255.255.255", 1))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        ips.update(i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    good = [ip for ip in ips if not ip.startswith(("127.", "169.254."))]
    good.sort(key=lambda ip: (ip.startswith("100."), ip))
    return [f"http://{ip}:{port}" for ip in good]
