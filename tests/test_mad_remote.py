"""MAD Remote, slice 2: the shared module, the written protocol's vectors, the reference client, the test
isolation and the backup rule.

The vectors in tests/fixtures/mad-remote/protocol-v1.json were made with the openssl command line (the
commands are written in the file), NOT with lib/mad_remote.py, so these tests check the code against
the outside world. The reference client (tools/mad_remote_client.py) is deliberately independent of lib/, so
the TLS tests below cross-check the spec itself.

Nothing here touches the real key folder, the real HOME, the login manager or any service, and nothing
needs python-gobject. Never call deck-backup.sh --list-items from a test: it writes files.

Run:  python3 -m unittest tests.test_mad_remote -v
"""
from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import controllers_map, emu_map, system_map           # noqa: E402
from lib import mad_remote as mr                                # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "mad-remote" / "protocol-v1.json"
CLIENT = ROOT / "tools" / "mad_remote_client.py"
SPEC = ROOT / "deck-docs" / "mad-remote-protocol.md"
VECTORS = json.loads(FIXTURE.read_text(encoding="utf-8"))
THROWAWAY = VECTORS["throwaway_test_material"]
HAVE_OPENSSL = shutil.which("openssl") is not None


def _load_client():
    spec = importlib.util.spec_from_file_location("mad_remote_client_under_test", CLIENT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _canon(o) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _vector_bytes(v: dict) -> bytes:
    if "hex" in v:
        return bytes.fromhex(v["hex"])
    if "pad" in v:
        text = json.dumps(v["pad"]["template"], separators=(",", ":"))
        extra = v["pad"]["total_bytes"] - len(text.encode()) + len("@PAD@")
        return text.replace("@PAD@", "a" * extra).encode()
    return v["text"].encode("utf-8")


class Isolation(unittest.TestCase):
    """No test can reach the real key folder."""

    def test_the_suite_redirects_both_folders(self):
        tmp = os.path.realpath(tempfile.gettempdir())
        for var in ("MAD_REMOTE_DIR", "MAD_REMOTE_RUN_DIR"):
            p = os.path.realpath(os.environ[var])
            self.assertTrue(p.startswith(tmp + os.sep), var)
            self.assertIn("mad-remote-test-", p)
        self.assertEqual(mr.config_dir(), Path(os.environ["MAD_REMOTE_DIR"]))
        self.assertEqual(mr.run_dir(), Path(os.environ["MAD_REMOTE_RUN_DIR"]))
        real = Path.home() / ".config" / "mad-remote"
        self.assertNotEqual(mr.config_dir(), real)
        self.assertNotEqual(mr.key_path().parent, real)

    def test_without_the_redirect_the_test_runner_gets_an_error_not_the_real_folder(self):
        env = {k: v for k, v in os.environ.items() if k not in ("MAD_REMOTE_DIR", "MAD_REMOTE_RUN_DIR")}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(mr.MadRemoteError):
                mr.config_dir()
            with self.assertRaises(mr.MadRemoteError):
                mr.run_dir()

    def test_the_key_folder_is_never_inside_a_backed_up_folder(self):
        with mock.patch.dict(os.environ, {"MAD_REMOTE_DIR": str(ROOT / "keys")}):
            with self.assertRaises(mr.MadRemoteError):
                mr.config_dir()
        data_root = mr.mad_paths.data_root()
        with mock.patch.dict(os.environ, {"MAD_REMOTE_DIR": str(data_root / "storage" / "mad-remote")}):
            with self.assertRaises(mr.MadRemoteError):
                mr.config_dir()

    def test_a_relative_key_folder_is_refused(self):
        with mock.patch.dict(os.environ, {"MAD_REMOTE_DIR": "keys"}):
            with self.assertRaises(mr.MadRemoteError):
                mr.config_dir()

    def test_default_paths_follow_the_plan_outside_the_test_runner(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("MAD_REMOTE_DIR", "MAD_REMOTE_RUN_DIR", "XDG_CONFIG_HOME")}
        env["XDG_RUNTIME_DIR"] = "/run/user/1000"
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(mr, "_running_the_test_suite", return_value=False):
            self.assertEqual(mr.config_dir(), Path.home() / ".config" / "mad-remote")
            self.assertEqual(mr.ctl_socket_path(), Path("/run/user/1000/mad-remote/ctl.sock"))


class VectorFile(unittest.TestCase):
    def test_every_vector_is_frozen_and_none_changed(self):
        sets = ("token_hash", "token_shape", "pairing_valid", "pairing_invalid", "decode", "request",
                "conversation")
        seen = set()
        for name in sets:
            for v in VECTORS[name]:
                key = name + "/" + v["id"]
                self.assertNotIn(key, seen, "duplicate id")
                seen.add(key)
                self.assertEqual(VECTORS["frozen_sha256"].get(key),
                                 hashlib.sha256(_canon(v).encode()).hexdigest(),
                                 key + ": vectors are append-only, add a new id instead of editing")
        self.assertEqual(seen, set(VECTORS["frozen_sha256"]), "a vector was removed or has no hash")

    def test_the_crypto_commands_are_written_down(self):
        cmds = VECTORS["provenance"]["commands"]
        for k in ("throwaway_cert_and_key", "fingerprint_b64url", "token_hash", "pairing_check",
                  "random_token", "random_code", "frozen_vector_hash"):
            self.assertIn("openssl", cmds[k])
        self.assertIn("THROWAWAY", THROWAWAY["warning"])
        self.assertNotIn("PRIVATE KEY", FIXTURE.read_text(encoding="utf-8"))

    def test_fingerprint_vectors(self):
        fp = THROWAWAY["fingerprint_b64url"]
        self.assertEqual(mr.fingerprint_pem(THROWAWAY["cert_pem"]), fp)
        der = ssl.PEM_cert_to_DER_cert(THROWAWAY["cert_pem"])
        self.assertEqual(hashlib.sha256(der).hexdigest(), THROWAWAY["cert_der_sha256_hex"])
        self.assertEqual(THROWAWAY["cert_sha256_hex_colons"].replace(":", "").lower(),
                         THROWAWAY["cert_der_sha256_hex"])
        self.assertEqual(len(fp), 43)
        self.assertEqual(mr.parse_pairing_line(THROWAWAY["pairing_line"]).fp, fp)
        self.assertEqual(mr.parse_pairing_line(THROWAWAY["pairing_line"]).code, THROWAWAY["pairing_code"])

    def test_token_vectors(self):
        for v in VECTORS["token_hash"]:
            self.assertEqual(mr.token_hash(v["token"]), v["sha256_hex"], v["id"])
            self.assertTrue(mr.tokens_match(v["token"], v["sha256_hex"]), v["id"])
        a, b = VECTORS["token_hash"][:2]
        self.assertFalse(mr.tokens_match(a["token"], b["sha256_hex"]))
        for v in VECTORS["token_shape"]:
            self.assertEqual(mr.valid_token(v["token"]), v["valid"], v["id"])
            if not v["valid"]:
                self.assertFalse(mr.tokens_match(v["token"], a["sha256_hex"]), v["id"])
                with self.assertRaises(mr.MadRemoteError):
                    mr.token_hash(v["token"])

    def test_pairing_lines(self):
        for v in VECTORS["pairing_valid"]:
            p = mr.parse_pairing_line(v["line"])
            self.assertEqual((p.host, p.port, p.fp, p.code), (v["host"], v["port"], v["fp"], v["code"]), v["id"])
            self.assertEqual(mr.build_pairing_line(v["host"], v["port"], v["fp"], v["code"]), v["line"], v["id"])
            self.assertEqual(v["line"].rsplit(":", 1)[1], v["check"])
            self.assertEqual(mr.parse_pairing_line("  " + v["line"] + "\n").port, v["port"])
        for v in VECTORS["pairing_invalid"]:
            with self.assertRaises(mr.PairingLineError, msg=v["id"]) as cm:
                mr.parse_pairing_line(v["line"])
            self.assertEqual(cm.exception.reason, v["reason"], v["id"])

    def test_build_refuses_bad_parts(self):
        ok = VECTORS["pairing_valid"][0]
        args = (ok["host"], ok["port"], ok["fp"], ok["code"])
        for i, bad in ((0, "192.168.2.256"), (1, 0), (1, 65536), (1, True), (2, ok["fp"][:-1]),
                       (3, ok["code"][:-1])):
            a = list(args)
            a[i] = bad
            with self.assertRaises(mr.PairingLineError):
                mr.build_pairing_line(*a)

    def test_decode_vectors(self):
        for v in VECTORS["decode"]:
            raw = _vector_bytes(v)
            if v.get("pad"):
                self.assertEqual(len(raw), v["pad"]["total_bytes"], v["id"])
            if v.get("ok"):
                self.assertIsInstance(mr.decode_line(raw), dict, v["id"])
            else:
                with self.assertRaises(mr.ProtocolError, msg=v["id"]) as cm:
                    mr.decode_line(raw)
                self.assertEqual(cm.exception.reason, v["reason"], v["id"])
                self.assertEqual(cm.exception.code, "bad_request")

    def test_request_vectors(self):
        for v in VECTORS["request"]:
            if "reason" in v:
                with self.assertRaises(mr.ProtocolError, msg=v["id"]) as cm:
                    mr.parse_request(v["obj"])
                self.assertEqual(cm.exception.reason, v["reason"], v["id"])
            else:
                r = mr.parse_request(v["obj"])
                self.assertEqual((r.id, r.method), (v["obj"]["id"], v["method"]), v["id"])
                self.assertEqual(r.tick, v.get("tick"), v["id"])

    def test_conversations_are_well_formed_and_use_known_codes(self):
        ids = set()
        for c in VECTORS["conversation"]:
            ids.add(c["id"])
            last = -1.0
            for s in c["steps"]:
                self.assertGreaterEqual(s["at_s"], last, c["id"])
                last = s["at_s"]
                send = s["send"]
                if "raw_pad" not in send:
                    text = _canon(send).replace("<code>", THROWAWAY["pairing_code"])
                    text = re.sub(r"<tick:[a-z0-9:]+>", THROWAWAY["pairing_code"], text)
                    text = text.replace("<other code>", "A" * 22)
                    mr.parse_request(mr.decode_line(text.encode()))
                exp = s["expect"]
                for k in ("code", "not_code"):
                    if k in exp:
                        self.assertIn(exp[k], mr.ERROR_CODES, c["id"])
                if "bye" in exp:
                    self.assertIn(exp["bye"], mr.BYE_REASONS, c["id"])
        for need in ("login_good", "tick_missing", "tick_3_1_s_old_expired", "pair_code_reused",
                     "pair_five_wrong_codes_void_it", "line_4097_bytes"):
            self.assertIn(need, ids)

    def test_every_error_code_and_bye_reason_is_in_the_spec(self):
        spec = SPEC.read_text(encoding="utf-8")
        for code in mr.ERROR_CODES:
            self.assertIn("`%s`" % code, spec, code)
        for reason in mr.BYE_REASONS:
            self.assertIn("`%s`" % reason, spec, reason)
        for c in mr.CLOSING_CODES:
            self.assertIn("`%s`*" % c, spec, c)
        self.assertTrue(set(mr.CLOSING_CODES) <= set(mr.ERROR_CODES))


class Messages(unittest.TestCase):
    def test_limits_and_encoding(self):
        self.assertEqual((mr.MAX_LINE_IN, mr.MAX_LINE_OUT, mr.PORT, mr.PROTO), (4096, 16384, 17830, 1))
        pad = len(json.dumps({"x": ""}, separators=(",", ":")))
        ok = mr.encode_message({"x": "a" * (mr.MAX_LINE_OUT - pad)})
        self.assertEqual(len(ok), mr.MAX_LINE_OUT + 1)          # the LF is not counted
        self.assertTrue(ok.endswith(b"\n") and ok.count(b"\n") == 1)
        with self.assertRaises(mr.ProtocolError):
            mr.encode_message({"x": "a" * (mr.MAX_LINE_OUT - pad + 1)})
        self.assertEqual(mr.encode_message({"n": "café\n"}), b'{"n":"caf\\u00e9\\n"}\n')
        with self.assertRaises(mr.ProtocolError):
            mr.encode_message({"x": float("nan")})
        with self.assertRaises(mr.ProtocolError):
            mr.encode_message({"x": object()})

    def test_replies(self):
        t = mr.new_tick()
        self.assertTrue(mr.valid_tick(t) and len(t) == 22)
        self.assertEqual(mr.reply_ok(3, t), {"id": 3, "ok": True, "tick": t, "result": {}})
        e = mr.reply_error(3, t, "expired", "too late", supported=[1])
        self.assertEqual(e["error"], {"code": "expired", "message": "too late", "supported": [1]})
        self.assertFalse(e["ok"])
        with self.assertRaises(mr.MadRemoteError):
            mr.reply_error(3, t, "made_up")
        self.assertEqual(mr.event("bye", {"reason": "sleep"}), {"event": "bye", "data": {"reason": "sleep"}})

    def test_random_values_have_the_right_shape(self):
        self.assertEqual(len({mr.new_token() for _ in range(20)}), 20)
        self.assertTrue(all(mr.valid_token(mr.new_token()) for _ in range(20)))
        self.assertTrue(all(mr.valid_code(mr.new_code()) for _ in range(20)))
        self.assertFalse(mr.valid_token(None) or mr.valid_code(5))

    def test_secrets_match_is_plain_equality_and_never_raises(self):
        self.assertTrue(mr.secrets_match("abc", "abc"))
        self.assertFalse(mr.secrets_match("abc", "abd"))
        self.assertFalse(mr.secrets_match("abc", None))
        self.assertTrue(mr.secrets_match("café", "café"))
        self.assertFalse(mr.tokens_match(None, None))
        self.assertFalse(mr.secrets_match("\ud800", "abc"))     # JSON can carry a lone surrogate


class RequestRules(unittest.TestCase):
    def test_only_the_local_socket_logs_in_without_a_token(self):
        obj = {"id": 1, "method": "login", "params": {"proto": 1}}
        with self.assertRaises(mr.ProtocolError):
            mr.parse_request(obj)
        self.assertEqual(mr.parse_request(obj, local=True).method, "login")
        with self.assertRaises(mr.ProtocolError):
            mr.parse_request({"id": 1, "method": "login", "params": {}}, local=True)   # proto still needed

    def test_request_id_says_whether_a_bad_request_can_be_answered(self):
        self.assertEqual(mr.request_id({"id": 7, "method": 5}), 7)
        for bad in ({}, {"id": "7"}, {"id": True}, {"id": 7.0}, {"id": -1}, {"id": 2**31}, {"id": None}):
            self.assertIsNone(mr.request_id(bad), bad)


class NothingSecretLeaks(unittest.TestCase):
    TOKEN = VECTORS["token_hash"][0]["token"]
    CODE = THROWAWAY["pairing_code"]

    def _texts(self, exc) -> str:
        return str(exc) + repr(exc) + repr(getattr(exc, "args", ()))

    def test_errors_from_received_bytes_hold_no_bytes(self):
        login = json.dumps({"id": 1, "method": "login", "params": {"proto": 1, "token": self.TOKEN}})
        bad = (login + " trailing").encode(), (login + "\r").encode(), (b"\xff" + login.encode()), \
            json.dumps({"id": 1, "method": "login", "params": {"proto": True, "token": self.TOKEN}}).encode()
        for raw in bad:
            try:
                mr.parse_request(mr.decode_line(raw))
            except mr.ProtocolError as e:
                self.assertNotIn(self.TOKEN, self._texts(e))
                self.assertNotIn("login", self._texts(e))
            else:
                self.fail("should have failed")

    def test_pairing_errors_and_objects_hide_the_code(self):
        line = VECTORS["pairing_valid"][0]["line"]
        bad = line[:-1] + ("0" if line[-1] != "0" else "1")
        with self.assertRaises(mr.PairingLineError) as cm:
            mr.parse_pairing_line(bad)
        self.assertNotIn(self.CODE, self._texts(cm.exception))
        p = mr.parse_pairing_line(line)
        self.assertNotIn(p.code, repr(p) + str(p))
        r = mr.parse_request(mr.decode_line(json.dumps(
            {"id": 1, "method": "login", "params": {"proto": 1, "token": self.TOKEN}}).encode()))
        self.assertNotIn(self.TOKEN, repr(r) + str(r))
        with self.assertRaises(mr.MadRemoteError) as cm2:
            mr.token_hash(self.TOKEN + "!")
        self.assertNotIn(self.TOKEN, self._texts(cm2.exception))


class SecretFiles(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="mad-remote-files-"))
        self.addCleanup(shutil.rmtree, self.t, True)

    def test_folder_is_0700_and_a_wide_one_is_fixed(self):
        d = self.t / "a" / "b"
        mr.ensure_private_dir(d)
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        wide = self.t / "wide"
        wide.mkdir(mode=0o755)
        os.chmod(wide, 0o755)
        mr.ensure_private_dir(wide)
        self.assertEqual(stat.S_IMODE(wide.stat().st_mode), 0o700)

    def test_a_symlinked_folder_is_refused(self):
        real = self.t / "real"
        real.mkdir()
        link = self.t / "link"
        link.symlink_to(real)
        with self.assertRaises(mr.MadRemoteError):
            mr.ensure_private_dir(link)

    def test_secret_file_is_0600_from_the_first_byte_even_with_umask_zero(self):
        opened = []
        real_open = os.open

        def spy(path, flags, mode=0o777, *a, **k):
            opened.append((str(path), mode))
            return real_open(path, flags, mode, *a, **k)

        old = os.umask(0)
        try:
            with mock.patch.object(os, "open", side_effect=spy):
                mr.write_secret_file(self.t / "d" / "keys.json", b"{}")
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE((self.t / "d" / "keys.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.t / "d").stat().st_mode), 0o700)
        self.assertEqual([m for p, m in opened if "keys.json" in p], [0o600])
        self.assertEqual(os.listdir(self.t / "d"), ["keys.json"])
        mr.write_secret_file(self.t / "d" / "keys.json", b"new")        # replaces, still 0600
        self.assertEqual((self.t / "d" / "keys.json").read_bytes(), b"new")
        self.assertEqual(stat.S_IMODE((self.t / "d" / "keys.json").stat().st_mode), 0o600)

    def test_everything_is_on_the_disk_before_it_gets_its_name(self):
        order = []
        real_sync, real_link, real_replace = os.fsync, os.link, os.replace

        def sync(fd):
            order.append("sync " + os.path.basename(os.readlink("/proc/self/fd/%d" % fd)))
            return real_sync(fd)

        with mock.patch.object(os, "fsync", sync), \
                mock.patch.object(os, "link", lambda a, b: (order.append("name " + b.name), real_link(a, b))), \
                mock.patch.object(os, "replace", lambda a, b: (order.append("name " + b.name), real_replace(a, b))):
            if HAVE_OPENSSL:
                mr.create_identity(self.t / "id")
                self.assertEqual(order, ["sync k", "sync c", "name tls.key", "name tls.crt", "sync id"])
            del order[:]
            mr.write_secret_file(self.t / "d" / "keys.json", b"{}")
        self.assertTrue(order[0].startswith("sync keys.json.new-"), order)
        self.assertEqual(order[1:], ["name keys.json", "sync d"])

    def test_a_folder_that_cannot_be_synced_is_no_failure(self):
        with mock.patch.object(mr, "_fsync_path", side_effect=OSError("boom")):
            mr.write_secret_file(self.t / "d" / "keys.json", b"new")
        self.assertEqual((self.t / "d" / "keys.json").read_bytes(), b"new")

    def test_failed_write_leaves_no_temp_file(self):
        with mock.patch.object(os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                mr.write_secret_file(self.t / "d" / "keys.json", b"x")
        self.assertEqual(os.listdir(self.t / "d"), [])

    @unittest.skipUnless(HAVE_OPENSSL, "openssl not installed")
    def test_identity_is_made_by_openssl_into_files_that_were_0600_first(self):
        d = self.t / "id"
        real_run = subprocess.run
        seen = {}

        def spy(cmd, *a, **k):
            out = Path(cmd[cmd.index("-keyout") + 1])
            seen["key_mode"] = stat.S_IMODE(out.stat().st_mode)         # before openssl writes into it
            seen["dir_mode"] = stat.S_IMODE(out.parent.parent.stat().st_mode)
            return real_run(cmd, *a, **k)

        with mock.patch.object(mr.subprocess, "run", side_effect=spy):
            fp = mr.create_identity(d)
        self.assertEqual(seen, {"key_mode": 0o600, "dir_mode": 0o700})
        self.assertEqual(sorted(os.listdir(d)), ["tls.crt", "tls.key"])
        for name in os.listdir(d):
            self.assertEqual(stat.S_IMODE((d / name).stat().st_mode), 0o600, name)
        # the fingerprint equals what the openssl command line says about the same file
        hexfp = subprocess.run(["openssl", "x509", "-in", str(d / "tls.crt"), "-noout", "-fingerprint",
                                "-sha256"], capture_output=True, text=True, check=True).stdout
        want = bytes.fromhex(hexfp.strip().split("=")[1].replace(":", ""))
        self.assertEqual(fp, mr._b64url(want))
        subj = subprocess.run(["openssl", "x509", "-in", str(d / "tls.crt"), "-noout", "-subject"],
                              capture_output=True, text=True, check=True).stdout
        self.assertIn("CN=mad-remote-bridge", subj.replace(" ", ""))     # OpenSSL before 3.2 prints "CN = ..."
        curve = subprocess.run(["openssl", "ec", "-in", str(d / "tls.key"), "-noout", "-text"],
                               capture_output=True, text=True, check=True).stdout
        self.assertIn("prime256v1", curve)
        with self.assertRaises(FileExistsError):
            mr.create_identity(d)
        self.assertEqual(sorted(os.listdir(d)), ["tls.crt", "tls.key"])

    @unittest.skipUnless(HAVE_OPENSSL, "openssl not installed")
    def test_default_identity_lands_in_the_redirected_folder(self):
        d = self.t / "redirected"
        with mock.patch.dict(os.environ, {"MAD_REMOTE_DIR": str(d)}):
            mr.create_identity()
            self.assertTrue(mr.key_path().is_file() and mr.cert_path().is_file())
            self.assertEqual(mr.key_path().parent, d)


class FakeDeck:
    """A tiny TLS server on loopback that speaks just enough of the protocol for the reference client."""

    def __init__(self, certfile, keyfile, expect_hash=None):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(certfile, keyfile)
        self.ctx, self.expect_hash = ctx, expect_hash
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.srv.settimeout(10)
        self.port = self.srv.getsockname()[1]
        self.received = []          # every line the client sent
        self.versions = []
        self.ticks = []
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.close()
        self.thread.join(5)

    def _run(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        conn.settimeout(5)
        tls = None
        try:
            tls = self.ctx.wrap_socket(conn, server_side=True)
            self.versions.append(tls.version())
            f = tls.makefile("rwb")
            issued, tick_ok = None, None
            while True:
                line = f.readline(5000)
                if not line:
                    return
                self.received.append(line)
                req = json.loads(line)
                p = req.get("params", {})
                method = req["method"]
                tick = mr.new_tick()
                if method == "login":
                    rep = {"id": req["id"], "ok": p["token"] != "x", "tick": tick, "result": {"proto": 1}}
                elif method == "pair":
                    ok = p["code"] == THROWAWAY["pairing_code"]
                    self.stored_hash = p["token_sha256"]
                    rep = {"id": req["id"], "ok": ok, "tick": tick, "result": {}}
                    if not ok:
                        rep.update(error={"code": "bad_code", "message": ""})
                elif method == "sleep":
                    tick_ok = p.get("tick") == issued
                    self.ticks.append(tick_ok)
                    rep = {"id": req["id"], "ok": bool(tick_ok), "tick": tick, "result": {}}
                else:
                    rep = {"id": req["id"], "ok": True, "tick": tick, "result": {}}
                issued = tick
                f.write(json.dumps(rep).encode() + b"\n")
                f.flush()
        except (OSError, ssl.SSLError, ValueError):
            return
        finally:
            (tls or conn).close()


@unittest.skipUnless(HAVE_OPENSSL, "openssl not installed")
class ReferenceClient(unittest.TestCase):
    """The independent client against a fake Deck with its own freshly made certificate."""

    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="mad-remote-client-"))
        self.addCleanup(shutil.rmtree, self.t, True)
        self.fp = mr.create_identity(self.t / "id")
        self.cl = _load_client()

    def deck(self):
        d = FakeDeck(self.t / "id" / "tls.crt", self.t / "id" / "tls.key")
        self.addCleanup(d.close)
        return d

    def test_right_pin_connects_over_tls_1_3_and_speaks_the_envelope(self):
        d = self.deck()
        c = self.cl.Conn("127.0.0.1", d.port, self.fp)
        r = c.call("ping")
        self.assertTrue(r["ok"] and mr.valid_tick(r["tick"]))
        c.sock.close()
        self.assertEqual(d.versions, ["TLSv1.3"])
        self.assertEqual(json.loads(d.received[0]), {"id": 1, "method": "ping", "params": {}})
        self.assertLessEqual(len(d.received[0]), mr.MAX_LINE_IN)

    def test_wrong_pin_closes_before_a_single_byte_is_written(self):
        d = self.deck()
        wrong = self.fp[:-1] + ("A" if self.fp[-1] != "A" else "B")
        with self.assertRaises(SystemExit) as cm:
            self.cl.Conn("127.0.0.1", d.port, wrong)
        self.assertIn("wrong Deck", str(cm.exception))
        d.thread.join(5)
        self.assertEqual(d.received, [])

    def test_pair_checks_the_pin_before_writing_the_state_file(self):
        d = self.deck()
        state = self.t / "state.json"
        other = "A" * 43
        line = mr.build_pairing_line("127.0.0.1", d.port, other, THROWAWAY["pairing_code"])
        with self.assertRaises(SystemExit):
            self.cl.pair(line, str(state))
        d.thread.join(5)
        self.assertFalse(state.exists())
        self.assertEqual(d.received, [])

    def test_pair_then_call_with_a_fresh_tick(self):
        d = self.deck()
        state = self.t / "state.json"
        line = mr.build_pairing_line("127.0.0.1", d.port, self.fp, THROWAWAY["pairing_code"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.cl.pair(line, str(state))
        self.assertEqual(out.getvalue().strip(), "paired")
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        st = json.loads(state.read_text())
        self.assertTrue(mr.valid_token(st["token"]))
        self.assertEqual(d.stored_hash, mr.token_hash(st["token"]))
        self.assertNotIn(st["token"], b"".join(d.received).decode())      # only the hash was sent
        d.thread.join(5)
        d2 = self.deck()
        st["port"] = d2.port
        state.write_text(json.dumps(st))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.cl.call(str(state), "sleep", [])
        reply = json.loads(out.getvalue())
        self.assertTrue(reply["ok"])
        self.assertEqual(d2.ticks, [True])
        methods = [json.loads(x)["method"] for x in d2.received]
        self.assertEqual(methods, ["login", "ping", "sleep"])
        self.assertNotIn(st["token"], out.getvalue())

    def test_pair_refuses_a_bad_line_and_never_overwrites_the_state_file(self):
        state = self.t / "state.json"
        state.write_text("keep")
        good = VECTORS["pairing_valid"][0]["line"]
        for bad in (good[:-1] + ("0" if good[-1] != "0" else "1"), "MADR1:x", "hello"):
            with self.assertRaises(SystemExit):
                self.cl.pair(bad, str(state))
        self.assertEqual(state.read_text(), "keep")

    def test_client_is_independent_and_python_3_11(self):
        src = CLIENT.read_text()
        tree = ast.parse(src, feature_version=(3, 11))
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                mods.add((n.module or "").split(".")[0])
        self.assertTrue(mods <= set(sys.stdlib_module_names), mods)
        self.assertNotIn("lib", mods)
        self.assertTrue(os.access(CLIENT, os.X_OK))
        self.assertLessEqual(len(src.splitlines()), 112)


class RealIdentityHandshake(unittest.TestCase):
    @unittest.skipUnless(HAVE_OPENSSL, "openssl not installed")
    def test_certificate_made_by_the_module_completes_a_pinned_tls_1_3_handshake(self):
        t = Path(tempfile.mkdtemp(prefix="mad-remote-tls-"))
        self.addCleanup(shutil.rmtree, t, True)
        fp = mr.create_identity(t / "id")
        d = FakeDeck(t / "id" / "tls.crt", t / "id" / "tls.key")
        self.addCleanup(d.close)
        cl = _load_client()
        c = cl.Conn("127.0.0.1", d.port, fp)
        self.assertTrue(c.call("ping")["ok"])
        c.sock.close()
        self.assertEqual(d.versions, ["TLSv1.3"])


class UnitText(unittest.TestCase):
    def test_the_unit_follows_the_plan(self):
        u = mr.unit_text("/home/deck/Emulation/tools/launchers")
        for line in ("Type=notify", "Restart=always", "RestartSec=3", "StartLimitIntervalSec=0",
                     "WatchdogSec=60", "MemoryMax=256M", "UMask=0077", "WantedBy=default.target",
                     "ConditionPathExists=%E/mad-remote/tls.crt",
                     'ExecStart=/usr/bin/python3 "/home/deck/Emulation/tools/launchers/mad-remote-bridge.py"'):
            self.assertIn(line + "\n", u)
        self.assertIn("RestartSteps=6\nRestartMaxDelaySec=60\n", u)      # good only with RESTART_RESET=1 from the helper
        self.assertTrue(u.endswith("\n") and "\n\n\n" not in u)

    def test_odd_paths_are_quoted_and_relative_ones_refused(self):
        u = mr.unit_text('/home/de ck/100%/a"b$c')
        self.assertIn('ExecStart=/usr/bin/python3 "/home/de ck/100%%/a\\"b$$c/mad-remote-bridge.py"', u)
        self.assertNotIn("Documentation=", u)      # a path with a space cannot go there
        with self.assertRaises(mr.MadRemoteError):
            mr.unit_text("launchers")
        with self.assertRaises(mr.MadRemoteError):
            mr.unit_text("/a\nb")


class BackupRule(unittest.TestCase):
    """Backups here are INCLUSION lists, so the keys stay out as long as nothing names a parent of them."""

    KEYDIR = ".config/mad-remote"
    OFFDIR = "Downloads/_TMP/_TMP_mad-remote-off-20261213-120000"

    def _backup_items(self):
        text = (ROOT / "deck-backup.sh").read_text()
        items, inside = [], False
        for raw in text.splitlines():
            line = re.sub(r"\s#.*$", "", raw)
            if re.match(r"\s*(CORE_ITEMS|ESDE_ITEMS|EMU_ITEMS)(\+?=)\(", line):
                inside = True
            if inside or re.search(r"(CORE_ITEMS|EMU_ITEMS|ESDE_ITEMS)\+=\(", line):
                items += re.findall(r'"(\$(?:HOME|storageRoot)[^"]*)"', line)
            if inside and re.match(r"\s*\)\s*$", line):
                inside = False
        return items

    def test_no_backup_item_is_the_key_folder_or_a_parent_of_it(self):
        items = self._backup_items()
        self.assertGreater(len(items), 10)
        self.assertIn("$HOME/.config/EmuDeck", items)          # the parser really sees the arrays
        self.assertIn("$storageRoot", items)
        for it in items:
            rel = it[len("$HOME"):].strip("/") if it.startswith("$HOME") else None
            if rel is None:
                continue
            for target in (self.KEYDIR, self.OFFDIR):
                self.assertFalse(target == rel or target.startswith(rel + "/") or rel == "",
                                 "%s would back up %s" % (it, target))
            self.assertNotIn("mad-remote", it)

    def test_the_key_folder_cannot_sit_under_a_backed_up_root(self):
        home_emulation = Path.home() / "Emulation"
        with mock.patch.dict(os.environ, {"MAD_REMOTE_DIR": str(home_emulation / "storage" / "x")}):
            with mock.patch.object(mr.mad_paths, "data_root", return_value=home_emulation):
                with self.assertRaises(mr.MadRemoteError):
                    mr.config_dir()

    def test_granular_maps_refuse_the_key_paths(self):
        for sub in (".config/mad-remote", ".config/mad-remote/tls.key", ".config/mad-remote/keys.json",
                    self.OFFDIR + "/mad-remote/tls.key"):
            self.assertFalse(system_map.rel_allowed("system/" + sub), sub)
            self.assertFalse(emu_map.rel_allowed("emucfg/" + sub), sub)
            self.assertFalse(controllers_map.rel_allowed("controllers/" + sub, home=Path("/nonexistent")), sub)

    def test_the_system_group_lists_never_show_the_keys(self):
        home = Path(tempfile.mkdtemp(prefix="mad-remote-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        d = home / ".config" / "mad-remote"
        d.mkdir(parents=True)
        for n in ("tls.key", "tls.crt", "keys.json"):
            (d / n).write_text("x")
        (home / ".config" / "deck-cloud").mkdir()
        (home / ".config" / "deck-cloud" / "categories.conf").write_text("x")
        rels = [f["rel"] for g in system_map.list_groups(home) for f in g["files"]]
        self.assertIn("system/.config/deck-cloud/categories.conf", rels)       # the lister does see files
        self.assertFalse([r for r in rels if "mad-remote" in r])
        self.assertFalse([r for r in controllers_map.list_groups(home) if "mad-remote" in json.dumps(r)])

    def test_the_exclusion_is_written_down(self):
        self.assertIn("mad-remote", (ROOT / "lib" / "system_map.py").read_text())


class NewFiles(unittest.TestCase):
    FILES = (ROOT / "lib" / "mad_remote.py", ROOT / "tools" / "mad_remote_client.py", SPEC,
             Path(__file__), FIXTURE)

    def test_no_dashes_or_arrows(self):
        for p in self.FILES:
            text = p.read_text(encoding="utf-8")
            for ch in map(chr, (0x2014, 0x2013, 0x2192, 0x2190, 0x21D2)):
                self.assertNotIn(ch, text, "%s has U+%04X" % (p.name, ord(ch)))

    def test_lib_module_is_standard_library_only_and_python_3_11(self):
        tree = ast.parse((ROOT / "lib" / "mad_remote.py").read_text(), feature_version=(3, 11))
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    self.assertIn(a.name.split(".")[0], sys.stdlib_module_names, a.name)
            elif isinstance(n, ast.ImportFrom) and not n.level:
                self.assertIn(n.module.split(".")[0], sys.stdlib_module_names, n.module)
        self.assertNotIn("import gi", (ROOT / "lib" / "mad_remote.py").read_text())


if __name__ == "__main__":
    unittest.main()
