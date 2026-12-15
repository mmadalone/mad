"""MAD Remote: the pieces the helper service, its tool and the tests all share.

Written spec: deck-docs/mad-remote-protocol.md. Test vectors:
tests/fixtures/mad-remote/protocol-v1.json (made with the openssl command line, not with this file).

Pure and standard library only. No sockets, no service, no systemd calls: those come in later slices.
What is here: the folders, the key and certificate, the pairing line, token hashing, the message shapes
and size limits, and the text of the systemd unit.

Rules this file keeps:
  * secrets (token, one-time code, private key) are compared in constant time, written to files that are
    0600 from the first byte, and never put in an exception, a repr or a log line;
  * bytes received from the network are never put in an exception either: an error carries a fixed
    code and a fixed reason word, nothing else;
  * the key folder is never under the launchers clone or under the MAD data root, because both are
    swept into backups.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import _running_the_test_suite, mad_paths

__all__ = [
    "PROTO", "PORT", "MAX_LINE_IN", "MAX_LINE_OUT", "PAIR_WINDOW_S", "PAIR_MAX_WRONG", "TICK_LIFETIME_S",
    "MadRemoteError", "ProtocolError", "PairingLineError",
    "config_dir", "run_dir", "key_path", "cert_path", "paired_path", "ctl_socket_path",
    "ensure_private_dir", "write_secret_file", "create_identity",
    "fingerprint_der", "fingerprint_pem", "new_token", "new_code", "new_tick", "valid_token", "valid_code",
    "valid_tick", "token_hash", "tokens_match", "secrets_match",
    "PairingLine", "build_pairing_line", "parse_pairing_line",
    "decode_line", "encode_message", "request_id", "parse_request", "Request",
    "reply_ok", "reply_error", "event", "ERROR_CODES", "CLOSING_CODES", "BYE_REASONS", "ACTION_METHODS",
    "unit_text", "UNIT_NAME", "CODE_FILES", "unit_dir", "unit_path", "tmp_base", "code_hash",
]

PROTO = 1
PORT = 17830
MAX_LINE_IN = 4096        # bytes a client may send per line, the LF not counted
MAX_LINE_OUT = 16384      # bytes the helper may send per line, the LF not counted
PAIR_WINDOW_S = 300       # how long `pair` keeps the listener open
PAIR_MAX_WRONG = 5        # wrong codes before the code is void
TICK_LIFETIME_S = 3       # how long a tick stays valid on the connection that got it

KEY_FILE = "tls.key"
CERT_FILE = "tls.crt"
PAIRED_FILE = "keys.json"   # holds the hash of the paired client's token; written by a later slice
SOCKET_FILE = "ctl.sock"
UNIT_NAME = "mad-remote-bridge.service"
# What the helper runs from. `ctl status` and `ctl ensure` compare the hash the helper took at its start with
# the same hash of the files now on disk: different means "the helper runs old code".
CODE_FILES = ("mad-remote-bridge.py", "lib/__init__.py", "lib/mad_paths.py", "lib/mad_remote.py",
              "lib/mad_remote_logind.py")
LINE_PREFIX = "MADR1"

# Methods that need a fresh tick, and the codes the protocol knows. See the spec, sections 6 and 7.
ACTION_METHODS = ("sleep", "shutdown_prepare", "shutdown_confirm", "screen")
CLOSING_CODES = ("auth_failed", "bad_proto", "login_required", "not_paired", "bad_code", "pair_used",
                 "pair_expired")
ERROR_CODES = CLOSING_CODES + (
    "bad_request", "unknown_method", "expired", "busy", "in_progress", "blocked", "not_allowed",
    "unsupported", "wrong_mode", "switching", "game_running", "game_just_ended", "job_running", "no_tv",
    "tv_settling", "bad_confirm", "failed")
BYE_REASONS = ("sleep", "shutdown", "reboot", "stopping", "bad_request", "timeout", "dropped", "paired",
               "unpaired")

_B64URL = r"[A-Za-z0-9_-]"
_TOKEN_RE = re.compile(_B64URL + r"{43}")
_CODE_RE = re.compile(_B64URL + r"{22}")     # one-time pairing code and tick: 16 random bytes
_FP_RE = re.compile(_B64URL + r"{43}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_CHECK_RE = re.compile(r"[0-9a-f]{8}")
_METHOD_RE = re.compile(r"[a-z][a-z_]{0,31}")
_CONFIRM_RE = re.compile(r"[A-Za-z0-9]{1,16}")
_MAX_ID = 2**31 - 1
_MAX_CLIENT = 64


class MadRemoteError(Exception):
    """Base class. Messages are fixed text: never a secret and never received bytes."""


class ProtocolError(MadRemoteError):
    """A line or message that breaks the spec. `reason` is a fixed word, safe to log."""

    def __init__(self, reason: str, code: str = "bad_request"):
        super().__init__(reason)
        self.reason = reason
        self.code = code


class PairingLineError(MadRemoteError):
    """A pairing line that does not parse. `reason` is a fixed word, never part of the line."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---- folders and files ------------------------------------------------------------------------------

def _under(path: Path, parent: Path) -> bool:
    try:
        return path.resolve().is_relative_to(parent.resolve())
    except (OSError, ValueError):
        return True   # cannot tell: refuse


def config_dir() -> Path:
    """Where the key, the certificate and the paired client's hash live (0700).

    $MAD_REMOTE_DIR overrides it. Under the test runner the override is REQUIRED, so no test can reach the
    real folder. Never under the launchers clone or the MAD data root: both go into backups."""
    env = os.environ.get("MAD_REMOTE_DIR")
    if env:
        p = Path(env).expanduser()
        if not p.is_absolute():      # the service and the tool run in different folders
            raise MadRemoteError("MAD_REMOTE_DIR must be absolute")
    elif _running_the_test_suite():
        raise MadRemoteError("test run without MAD_REMOTE_DIR")
    else:
        p = _xdg_config_base() / "mad-remote"
    launchers = Path(__file__).resolve().parent.parent
    if _under(p, launchers) or _under(p, mad_paths.data_root()):
        raise MadRemoteError("key folder would be inside a folder that is backed up")
    return p


def run_dir() -> Path:
    """Runtime folder for the local socket ($XDG_RUNTIME_DIR/mad-remote). $MAD_REMOTE_RUN_DIR overrides it."""
    env = os.environ.get("MAD_REMOTE_RUN_DIR")
    if env:
        return Path(env).expanduser()
    if _running_the_test_suite():
        raise MadRemoteError("test run without MAD_REMOTE_RUN_DIR")
    base = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    return Path(base) / "mad-remote"


def _xdg_config_base() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    return Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".config"


def unit_dir() -> Path:
    """Where the systemd user unit file goes. $MAD_REMOTE_UNIT_DIR overrides it; the test runner must set it."""
    env = os.environ.get("MAD_REMOTE_UNIT_DIR")
    if env:
        return Path(env).expanduser()
    if _running_the_test_suite():
        raise MadRemoteError("test run without MAD_REMOTE_UNIT_DIR")
    return _xdg_config_base() / "systemd" / "user"


def unit_path() -> Path:
    return unit_dir() / UNIT_NAME


def tmp_base() -> Path:
    """Where `unpair` and `disable` move things to (rule 5: never delete). $MAD_REMOTE_TMP_DIR overrides it;
    the test runner must set it."""
    env = os.environ.get("MAD_REMOTE_TMP_DIR")
    if env:
        return Path(env).expanduser()
    if _running_the_test_suite():
        raise MadRemoteError("test run without MAD_REMOTE_TMP_DIR")
    return Path.home() / "Downloads" / "_TMP"


def code_hash(launchers_dir) -> str:
    """A short hash (16 hex) of the files the helper runs from. A missing file counts as its own value."""
    h = hashlib.sha256()
    root = Path(launchers_dir)
    for name in CODE_FILES:
        h.update(name.encode("ascii") + b"\0")
        try:
            h.update((root / name).read_bytes())
        except OSError:
            h.update(b"-missing-")
        h.update(b"\0")
    return h.hexdigest()[:16]


def key_path() -> Path:
    return config_dir() / KEY_FILE


def cert_path() -> Path:
    return config_dir() / CERT_FILE


def paired_path() -> Path:
    return config_dir() / PAIRED_FILE


def ctl_socket_path() -> Path:
    return run_dir() / SOCKET_FILE


def ensure_private_dir(path) -> Path:
    """Create `path` (and parents) if missing and make sure it is ours and 0700. A symlink is refused."""
    p = Path(path)
    if p.is_symlink():
        raise MadRemoteError("folder is a symlink")
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = p.stat()
    if st.st_uid != os.getuid():
        raise MadRemoteError("folder belongs to another user")
    if st.st_mode & 0o077:
        p.chmod(0o700)
    return p


def _fsync_path(path) -> None:
    """Put a file's content, or a folder's names, on the disk before going on."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_secret_file(path, data: bytes) -> None:
    """Write `data` to `path` so that no byte of it is ever readable by anyone else.

    The temp file is created with O_EXCL and mode 0600 (a umask can only narrow that), written, synced and
    moved over `path` in one step. The folder is made 0700 first."""
    p = Path(path)
    ensure_private_dir(p.parent)
    tmp = p.with_name("%s.new-%s" % (p.name, secrets.token_hex(6)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)    # our own half-written temp file, never user data
        except OSError:
            pass
        raise
    try:
        _fsync_path(p.parent)     # else a power cut in the next seconds could bring the old file back
    except OSError:
        pass                      # the new file is in place: that is not a failure


def create_identity(directory=None) -> str:
    """Make the helper's private key and self-signed P-256 certificate with the openssl command line.

    Refuses to overwrite: if either file exists it raises FileExistsError. Both files are pre-created 0600
    in a private scratch folder inside the key folder, so openssl never creates a wider file, then linked
    into place (no-clobber). Returns the certificate's fingerprint (see fingerprint_der)."""
    d = ensure_private_dir(directory if directory is not None else config_dir())
    key, crt = d / KEY_FILE, d / CERT_FILE
    if key.exists() or crt.exists():
        raise FileExistsError("identity already exists")
    exe = shutil.which("openssl")
    if not exe:
        raise MadRemoteError("openssl not found")
    work = Path(tempfile.mkdtemp(prefix=".new-", dir=d))
    try:
        tk, tc = work / "k", work / "c"
        for t in (tk, tc):
            os.close(os.open(t, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        r = subprocess.run(
            [exe, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", str(tk), "-out", str(tc), "-subj", "/CN=mad-remote-bridge", "-days", "36500",
             "-sha256"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
        if r.returncode != 0:
            raise MadRemoteError("openssl failed")
        fp = fingerprint_pem(tc.read_text())
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(tc), str(tk))   # complete, and a pair
        for t in (tk, tc):
            _fsync_path(t)        # first the content, then the names: never an empty key after a power cut
        os.link(tk, key)
        os.link(tc, crt)
        _fsync_path(d)
        return fp
    finally:
        shutil.rmtree(work, ignore_errors=True)   # our own scratch folder


# ---- fingerprint, token, code, tick -------------------------------------------------------------------

def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def fingerprint_der(der: bytes) -> str:
    """Base64url (no padding) of the SHA-256 of a certificate in DER form: 43 characters."""
    return _b64url(hashlib.sha256(der).digest())


def fingerprint_pem(pem_text: str) -> str:
    try:
        return fingerprint_der(ssl.PEM_cert_to_DER_cert(pem_text))
    except ValueError:
        raise MadRemoteError("not a certificate") from None


def new_token() -> str:
    """A client's long-lived secret: 32 random bytes as 43 base64url characters."""
    return _b64url(secrets.token_bytes(32))


def new_code() -> str:
    """A one-time pairing code: 16 random bytes as 22 base64url characters."""
    return _b64url(secrets.token_bytes(16))


new_tick = new_code     # a tick has the same shape


def valid_token(s) -> bool:
    return isinstance(s, str) and _TOKEN_RE.fullmatch(s) is not None


def valid_code(s) -> bool:
    return isinstance(s, str) and _CODE_RE.fullmatch(s) is not None


valid_tick = valid_code


def token_hash(token: str) -> str:
    """Lowercase hex SHA-256 of the token's 43 ASCII characters. This is all the Deck stores."""
    if not valid_token(token):
        raise MadRemoteError("not a token")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def secrets_match(a, b) -> bool:
    """Constant-time equality of two secret strings (any text)."""
    if not (isinstance(a, str) and isinstance(b, str)):
        return False
    return hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def tokens_match(token, stored_hash) -> bool:
    """True if `token` hashes to `stored_hash`. Malformed input is just False, never an exception."""
    if not (valid_token(token) and isinstance(stored_hash, str) and _HEX64_RE.fullmatch(stored_hash)):
        return False
    return hmac.compare_digest(token_hash(token).encode("ascii"), stored_hash.encode("ascii"))


# ---- pairing line -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PairingLine:
    host: str
    port: int
    fp: str
    code: str = field(repr=False)   # the one-time code stays out of repr

    def __str__(self) -> str:
        return "PairingLine(%s:%d)" % (self.host, self.port)


def _line_check(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:8]


def build_pairing_line(host: str, port: int, fp: str, code: str) -> str:
    """MADR1:<ipv4>:<port>:<fp>:<code>:<check>. check = first 8 hex chars of SHA-256 of the text before it."""
    try:
        addr = ipaddress.IPv4Address(host)
    except ValueError:
        raise PairingLineError("bad_address") from None
    if not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        raise PairingLineError("bad_port")
    if not (isinstance(fp, str) and _FP_RE.fullmatch(fp)):
        raise PairingLineError("bad_fp")
    if not valid_code(code):
        raise PairingLineError("bad_code")
    body = ":".join((LINE_PREFIX, str(addr), str(port), fp, code))
    return body + ":" + _line_check(body)


def parse_pairing_line(text: str) -> PairingLine:
    """Strict parse. Only leading and trailing whitespace is forgiven. Errors carry a reason word only."""
    if not isinstance(text, str):
        raise PairingLineError("bad_fields")
    s = text.strip()
    if not s.isascii() or not s.isprintable():
        raise PairingLineError("bad_chars")
    parts = s.split(":")
    if len(parts) != 6:
        raise PairingLineError("bad_fields")
    prefix, host, port, fp, code, check = parts
    if prefix != LINE_PREFIX:
        raise PairingLineError("bad_prefix")
    try:
        addr = ipaddress.IPv4Address(host)
    except ValueError:
        raise PairingLineError("bad_address") from None
    if str(addr) != host:
        raise PairingLineError("bad_address")
    if not (port.isascii() and port.isdigit() and port == str(int(port)) and 1 <= int(port) <= 65535):
        raise PairingLineError("bad_port")
    if not _FP_RE.fullmatch(fp):
        raise PairingLineError("bad_fp")
    if not _CODE_RE.fullmatch(code):
        raise PairingLineError("bad_code")
    if not _CHECK_RE.fullmatch(check):
        raise PairingLineError("bad_check")
    body = s[: s.rindex(":")]
    if not hmac.compare_digest(check.encode("ascii"), _line_check(body).encode("ascii")):
        raise PairingLineError("bad_check")
    return PairingLine(host, int(port), fp, code)


# ---- messages -----------------------------------------------------------------------------------------

def _no_constant(_name):
    raise ValueError("constant")


def decode_line(raw: bytes) -> dict:
    """One received line (the LF already cut off) to a dict. Raises ProtocolError(reason) on any problem.

    Reasons: too_long, trailing_cr, bad_utf8, bad_json, not_object. Nothing of `raw` is kept in the error."""
    if not isinstance(raw, (bytes, bytearray)):
        raise ProtocolError("bad_json")
    if len(raw) > MAX_LINE_IN:
        raise ProtocolError("too_long")
    if raw.endswith(b"\r"):
        raise ProtocolError("trailing_cr")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise ProtocolError("bad_utf8") from None
    try:
        obj = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise ProtocolError("bad_json") from None
    if not isinstance(obj, dict):
        raise ProtocolError("not_object")
    return obj


def encode_message(obj: dict) -> bytes:
    """A message to one line of ASCII JSON ending in LF. Raises ProtocolError("too_long") past 16384 bytes."""
    try:
        body = json.dumps(obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError):
        raise ProtocolError("bad_json") from None
    if len(body) > MAX_LINE_OUT:
        raise ProtocolError("too_long")
    return body + b"\n"


@dataclass(frozen=True)
class Request:
    id: int
    method: str
    params: dict = field(repr=False)   # may hold a token: kept out of repr
    tick: str | None = None            # a well-formed tick from params, else None (the action says `expired`)


def _bad_shape():
    return ProtocolError("bad_shape")


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def request_id(obj: dict) -> int | None:
    """The id of a decoded request if it is usable, else None. With one, a badly shaped request gets an error
    reply; without one there is nothing to answer to, so the Deck says bye `bad_request` and closes."""
    rid = obj.get("id")
    return rid if _is_int(rid) and 0 <= rid <= _MAX_ID else None


def parse_request(obj: dict, local: bool = False) -> Request:
    """Check the shape of a request the spec defines and return it. Unknown methods pass (the caller answers
    unknown_method). Raises ProtocolError("bad_shape"). Unknown fields are ignored.

    `local` is for the Unix socket only: there `login` needs no token (the peer's uid is the credential)."""
    rid = request_id(obj)
    if rid is None:
        raise _bad_shape()
    method = obj.get("method")
    if not isinstance(method, str) or not _METHOD_RE.fullmatch(method):
        raise _bad_shape()
    params = obj.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise _bad_shape()
    if method == "login":
        client = params.get("client", "")
        if not _is_int(params.get("proto")) or not (local or valid_token(params.get("token"))):
            raise _bad_shape()
        if not isinstance(client, str) or len(client) > _MAX_CLIENT or not client.isprintable():
            raise _bad_shape()
    elif method == "pair":
        if not valid_code(params.get("code")):
            raise _bad_shape()
        h = params.get("token_sha256")
        if not (isinstance(h, str) and _HEX64_RE.fullmatch(h)):
            raise _bad_shape()
    elif method == "screen":
        if params.get("target") not in ("tv", "deck"):
            raise _bad_shape()
    elif method == "shutdown_confirm":
        c = params.get("confirm")
        if not (isinstance(c, str) and _CONFIRM_RE.fullmatch(c)):
            raise _bad_shape()
    tick = params.get("tick")
    return Request(rid, method, params, tick if valid_tick(tick) else None)


def reply_ok(rid: int, tick: str, result: dict | None = None) -> dict:
    return {"id": rid, "ok": True, "tick": tick, "result": {} if result is None else result}


def reply_error(rid: int, tick: str, code: str, message: str = "", **extra) -> dict:
    if code not in ERROR_CODES:
        raise MadRemoteError("unknown error code")
    err = {"code": code, "message": message}
    err.update(extra)
    return {"id": rid, "ok": False, "tick": tick, "error": err}


def event(name: str, data: dict | None = None) -> dict:
    return {"event": name, "data": {} if data is None else data}


# ---- systemd unit -------------------------------------------------------------------------------------

def _unit_quote(s: str) -> str:
    """Quote one ExecStart word: backslash and quote escaped, % and $ doubled so systemd leaves them alone."""
    if any(c in s for c in "\n\r\0"):
        raise MadRemoteError("bad character in path")
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"%s"' % s


def unit_text(launchers_dir) -> str:
    """Text of ~/.config/systemd/user/mad-remote-bridge.service for the clone at `launchers_dir`.

    The service script itself is built in a later slice; this only renders the unit that will start it."""
    root = str(launchers_dir)
    if not os.path.isabs(root):
        raise MadRemoteError("launchers folder must be absolute")
    script = _unit_quote(os.path.join(root, "mad-remote-bridge.py"))
    doc = root.replace("%", "%%")
    if any(c in doc for c in "\n\r\0 "):
        doc = ""
    lines = [
        "[Unit]",
        "Description=MAD Remote bridge",
    ]
    if doc:
        lines.append("Documentation=file://%s/deck-docs/mad-remote-protocol.md" % doc)
    lines += [
        "ConditionPathExists=%E/mad-remote/tls.crt",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=notify",
        "NotifyAccess=main",
        "ExecStart=/usr/bin/python3 " + script,
        "Restart=always",
        "RestartSec=3",
        "RestartSteps=6",             # a start that can never work: 3 s at first, then up to a minute apart,
        "RestartMaxDelaySec=60",      # or the failures would push everything else out of the 50 MB journal.
                                      # The helper sends RESTART_RESET=1 after a minute, so it starts over at 3 s
        "TimeoutStartSec=30",
        "TimeoutStopSec=5",
        "WatchdogSec=60",
        "WatchdogSignal=SIGKILL",
        "OOMPolicy=continue",
        "MemoryHigh=192M",
        "MemoryMax=256M",
        "TasksMax=64",
        "UMask=0077",
        "RuntimeDirectory=mad-remote",
        "RuntimeDirectoryMode=0700",
        "Environment=PYTHONDONTWRITEBYTECODE=1",
        "Environment=PYTHONUNBUFFERED=1",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)
