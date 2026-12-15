#!/usr/bin/env python3
"""Reference client for the MAD Remote protocol v1 (deck-docs/mad-remote-protocol.md).

Written from the spec alone, on purpose WITHOUT lib/mad_remote.py, so the tests cross-check the spec. Python 3.11,
standard library only. The Remote driver (step 1b) starts from this file.

  mad_remote_client.py pair 'MADR1:...' STATE_FILE     pair, save the new token in STATE_FILE (0600)
  mad_remote_client.py call STATE_FILE METHOD [key=value ...]    log in, ping, then run METHOD
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import ssl
import struct
import sys

TICKED = ("sleep", "shutdown_prepare", "shutdown_confirm", "screen")


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def connect(host, port, fp):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE   # trust the pin, not names or dates
    raw = socket.create_connection((host, port), timeout=3)
    raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 5000)
    s = ctx.wrap_socket(raw)
    der = s.getpeercert(True)
    if not der or not hmac.compare_digest(b64(hashlib.sha256(der).digest()), fp):
        s.close()   # nothing has been written yet
        sys.exit("wrong Deck or paired again")
    return s, s.makefile("rwb")


class Conn:
    def __init__(self, host, port, fp):
        self.sock, self.f, self.n = (*connect(host, port, fp), 0)

    def call(self, method, **params):
        self.n += 1
        try:
            self.f.write(json.dumps({"id": self.n, "method": method, "params": params}).encode() + b"\n")
            self.f.flush()
            while (line := self.f.readline(16386)).endswith(b"\n"):    # events may come first: match by id only
                m = json.loads(line)
                if m.get("id") == self.n:
                    return m
                if m.get("event") == "bye":
                    sys.exit("goodbye: " + m["data"]["reason"])
            sys.exit("connection closed or line too long")
        except TimeoutError:        # no polite close: a reset takes back what is still queued
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.sock.close()
            sys.exit("no answer")


def save(path, state):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # 0600 from the first byte
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)


def pair(line, path):
    p = line.strip().split(":")
    body = ":".join(p[:5])
    if len(p) != 6 or p[0] != "MADR1" or not p[2].isdigit() or hashlib.sha256(body.encode()).hexdigest()[:8] != p[5]:
        sys.exit("bad pairing line")
    state = {"host": p[1], "port": int(p[2]), "fp": p[3], "token": secrets.token_urlsafe(32)}
    c = Conn(state["host"], state["port"], state["fp"])   # the pin is checked before anything is written
    save(path, state)
    r = c.call("pair", code=p[4], token_sha256=hashlib.sha256(state["token"].encode()).hexdigest())
    c.sock.close()
    if not r["ok"]:
        os.unlink(path)       # made a moment ago, and its token was refused. Kept after a time-out: it may work
        sys.exit("failed: " + r["error"]["code"])
    print("paired")


def call(path, method, args):
    with open(path) as f:
        st = json.load(f)
    c = Conn(st["host"], st["port"], st["fp"])
    r = c.call("login", proto=1, token=st["token"], client="reference/1")
    if r["ok"]:
        params = dict(x.split("=", 1) for x in args)
        if method in TICKED:
            params["tick"] = c.call("ping")["tick"]   # a fresh tick, right before the action
        r = c.call(method, **params)
    print(json.dumps(r))
    c.sock.close()


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) == 3 and a[0] == "pair":
        pair(a[1], a[2])
    elif len(a) >= 3 and a[0] == "call":
        call(a[1], a[2], a[3:])
    else:
        sys.exit(__doc__)
