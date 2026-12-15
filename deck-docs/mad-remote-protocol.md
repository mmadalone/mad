# MAD Remote LAN protocol v1 (spec)

Written 2026-12-13 for the MAD Remote helper on the Deck and for the Remote's driver (step 1b), which must be
writable from this file alone. Test vectors: `tests/fixtures/mad-remote/protocol-v1.json`. The driver repo
keeps a byte-identical copy of both; a changed copy is a bug. Reference client: `tools/mad_remote_client.py`
(about 110 lines, Python 3.11, standard library, does not import `lib/`). Shared code on the Deck:
`lib/mad_remote.py`.

Where this file and the vectors disagree, the vectors are wrong or the spec is: stop and ask, do not guess.

## 0. What exists today

| Part | State |
|---|---|
| This spec, the vectors, `lib/mad_remote.py`, `tools/mad_remote_client.py` | Built (slice 2) |
| Listener, pairing, login, ticks, limits (`mad-remote-bridge.py`) | Built (slice 3); no real actions, `caps` is empty |
| `mad-remote-ctl.py` (`enable`, `pair`, `unpair`, `disable`, `status`, `doctor`, `restart`, `ensure`), the unit file written by `enable`, the line in `mad-drift-check.sh` | Built (slice 4); the Deck's `install.sh` and `deck-post-update.sh` do not call it yet (slice 9) |
| `lib/mad_remote_logind.py`: the login manager over Gio in one GLib thread, `mode`, `CanSuspend`, `CanPowerOff` | Built (slice 4) |
| Sleep, goodbye, `leaving`, delay locks | NOT built (slice 5) |
| Live `status` | NOT built (slice 6); section 9 is a plan, fields may still change |
| Shut down | NOT built (slice 7) |
| Screen switch | NOT built (slice 8) |
| The Remote's driver | NOT built (step 1b, own plan) |

Nothing listens on any port until `mad-remote-ctl.py enable` has installed the unit and a Remote is paired.
Everything below the table is what the later slices must do and what the driver may rely on.

## 1. Threat model

Defended: someone on the same Wi-Fi who listens or connects (guest, neighbour, infected device), a web page
that makes the browser connect to the port, a copied pairing line, a stolen or leaked Remote backup (revoke by
pairing again, section 3), a driver that logs too much.

NOT defended: any process running as the user `deck` on the Deck (it can read the key folder), and root.

## 2. Transport

- TCP, IPv4, port 17830, listener bound to 0.0.0.0, opened only while a client is paired or a pairing window
  is open (section 3). Nothing listens before the first pairing.
- Before any TLS the helper checks the peer address: only private, link-local and loopback addresses are
  served. Limits (section 5) are also applied before TLS. A refused peer is closed at once, with no byte and
  no goodbye. The client treats EOF or a reset during the handshake as "try again", in the rhythm of section
  10, rule 3.
- Then TLS 1.3 only (both ends set `minimum_version = TLSv1_3`; there is no older fallback). Server
  certificate: self-signed, P-256, subject `CN=mad-remote-bridge`, made once on the Deck with the openssl
  command line. No client certificate.
- The client trusts the PIN, not names or dates: `check_hostname` off, `verify_mode` CERT_NONE. After the
  handshake and BEFORE writing a single byte it takes the peer certificate in DER form
  (`ssl_object.getpeercert(True)`), computes `base64url(SHA-256(DER))` without padding (43 characters) and
  compares it, in constant time, with the pinned value. A missing or empty certificate, or a mismatch, is a
  pin failure: close, write nothing, show "wrong Deck or paired again". Never retry a pin failure silently.
- The Deck ends a connection without a TLS close_notify. After a goodbye or a closing error that is a normal
  end, not an error.
- Deadlines: one 3 s deadline covers TCP accept to the end of the login (handshake included); the Deck then
  closes without a goodbye. Client connect
  timeout 3 s. After a wake allow 10 s of retries (Wi-Fi took 1.4 and 4.4 s to come back). Both ends set
  `TCP_USER_TIMEOUT` to 5000 ms.
- The same messages run without TLS on a local socket, `$XDG_RUNTIME_DIR/mad-remote/ctl.sock` (folder 0700,
  socket 0600, the peer's uid is checked). There the login needs no token (the uid is the credential). No
  secret is ever accepted on a clear channel. Only there: `pair_open` (opens a window of 300 s, makes an older
  code worthless, answers `code`, `fp`, `port`, `expires_s`, or `failed` if the port cannot be opened),
  `pair_close`, `refresh`, `restart`, and `status` with the helper's own state. On the LAN a logged-in client
  gets `unknown_method` for all of them except `status`, which answers `unsupported` until slice 6.

  Local methods (all answer `ok` with an object, or an error with a plain message):

  | Method | What it does |
  |---|---|
  | `status` | `{"status": {...}}`: `bridge.version`, `pid`, `started_at` (unix s), `code_hash` (16 hex, see below), `mode`, `can_suspend`, `can_poweroff`, `paired`, `damaged`, `listening`, `port`, `listen_error`, `window` (`null` or `left_s`, `used`, `wrong_codes`), `paired_from`, `paired_at`, `deck_addr`, `cert_ok`, `last_login`, `clients`. Fields may be added. |
  | `pair_open`, `pair_close` | As above. |
  | `refresh` | Looks at the stored client now, without waiting for the timer. An open LAN connection whose pairing was removed or replaced gets `bye` `unpaired`, and the port closes if nothing is paired and no window is open. `ctl unpair` moves `keys.json` away and then calls this. |
  | `restart` | Answers, then ends the helper about 0.1 s later, so that systemd starts it again (`Restart=always`). Answers `busy` while a pairing window is open and its code has not been used. Later slices add: while `leaving`, within 60 s of a wake. A helper that was not given a way to end itself answers `unsupported`. `ctl ensure` uses this. |

  `mode` is `game`, `desktop`, `none` or `unknown` (section 9). `can_suspend` and `can_poweroff` are the
  login manager's own answers to the helper (`yes`, `challenge`, `na`, `no`), or `null` if it did not answer. They
  can differ from what a shell over SSH is told ("challenge"), so `ctl doctor` shows the helper's.
  `code_hash` is the SHA-256 (first 16 hex characters) over the helper's own code files
  (`mr.CODE_FILES`), taken when it started. `ctl status` and `ctl ensure` compare it with the same hash of the
  files on disk: different means "code stale". `started_at` lets `ensure` notice a unit file written after the
  helper started.

## 3. Pairing

The Deck prints one line, the client keeps its own secret, the line carries only a one-time code.

```
MADR1:<ipv4>:<port>:<fp>:<code>:<check>
```

- `MADR1`: fixed, upper case. `ipv4`: dotted quad, no leading zeros. `port`: 1 to 65535, digits only, no sign,
  no leading zero.
- `fp`: 43 base64url characters, the certificate pin of section 2.
- `code`: 22 base64url characters (16 random bytes). One-time. After 5 wrong tries from one address it is void
  for that address.
- `check`: 8 lowercase hex characters, the first 8 of `SHA-256` over the ASCII text before the last colon.
  It catches typing and paste errors. It is not security.
- Base64url means `A-Z a-z 0-9 - _`, no padding. A line with anything else, surrounding whitespace aside, is
  refused. Parse errors name a reason word only (`bad_fields`, `bad_chars`, `bad_prefix`, `bad_address`,
  `bad_port`, `bad_fp`, `bad_code`, `bad_check`), never the line.

Flow:

1. On the Deck: `mad-remote-ctl.py pair`. It opens the listener for 300 s (`PAIR_WINDOW_S`) and prints the
   line, with the address of the interface that carries the default route (other addresses are named, not
   used). It stays in the foreground, pings the helper and looks at `status` every second, and ends with
   "paired from <address>" (the window's `used` turned true) or "expired" (the window is gone). Ctrl-C closes the
   window. It refuses to print into a pipe: a courtesy to keep the line out of logs, not a security claim.
2. The user pastes the line into the Remote's setup field (the Remote's web configurator is plain HTTP on the
   LAN, so the line crosses the Wi-Fi once in clear). That is acceptable only because the line holds nothing
   lasting: the code works once and dies in at most 5 minutes.
3. The driver parses the line, connects, checks the pin and creates its OWN token (32 random bytes, 43 base64url
   characters). It SAVES the new token before it sends anything, next to the old one, which it keeps until the
   new one has been accepted. Then it sends `pair` inside TLS with the code and the SHA-256 of the token as 64
   lowercase hex characters. The hash is taken over the token's 43 ASCII characters, not over the 32 bytes. The
   token itself never leaves the client during pairing. If no answer arrives within 10 s (a busy disk on the
   Deck), the driver aborts and first tries one login with the new token: if that works, the pairing worked.
4. The Deck checks the code (constant time), stores only the hash of the token, replaces any older hash,
   answers `ok`, and closes every LAN connection. The client then logs in with its token (section 4). If
   somebody used a sniffed line first, the real pairing fails visibly with `pair_used`, and the Deck's
   `ctl status` shows the address that paired.
5. Without a stored key the helper accepts only `pair`. If the window ends unused the listener closes, and a
   connection that still sends `pair` gets `pair_expired`.
6. `ctl unpair` forgets the client and closes the port: it moves `keys.json` to `~/Downloads/_TMP` (with a
   RECOVERY.txt) and tells the helper (`refresh`), which at once says `bye` `unpaired` to every open LAN
   connection and closes the listener. Pairing again is the revocation step: after it, an old Remote backup
   holding the old token is worthless.

The stored hash is replaced only by a successful `pair`. A wrong code answers `bad_code` and closes. After the
fifth wrong code from one address every further try from that address answers `pair_used`, as does any second use
of a good code. That holds until the window ends or a new one is opened; after the end every code answers
`pair_expired`. If the Deck cannot store the hash, `pair` answers `failed` and closes, and the code stays good.
When the stored pairing is removed or replaced, connections that logged in with it get `bye` `unpaired` (or
`paired`) and can do nothing more.

## 4. Messages

One JSON object per line, UTF-8 (the Deck sends ASCII only), ended by LF. This is MAD's existing envelope
(`deck-docs/mad-backend-protocol.md`), plus `tick` next to `ok`:

```jsonc
{"id": 7, "method": "ping", "params": {}}                          // client to Deck
{"id": 7, "ok": true,  "tick": "<22 chars>", "result": {...}}      // Deck to client, one per request
{"id": 7, "ok": false, "tick": "<22 chars>", "error": {"code": "expired", "message": "..."}}
{"event": "bye", "data": {"reason": "sleep"}}                      // pushed by the Deck, no id
```

- `id`: integer 0 to 2147483647 (not a boolean, not a float). Chosen by the client, echoed. Replies may
  interleave with events and arrive in any order: match by `id` only.
- `method`: 1 to 32 characters, `a-z` and `_`, starting with a letter. `params` may be missing or null;
  otherwise it must be an object. Unknown fields are ignored on both sides.
- Durations are relative (`_s`, `_ms`). There are no wall-clock timestamps anywhere.
- Size: a client line is at most 4096 bytes, the LF not counted (exactly 4096 passes, 4097 does not). A Deck
  line is at most 16384 bytes. Over the limit, invalid UTF-8, invalid JSON (including `NaN` and `Infinity`),
  a top level that is not an object, or a line ending in CR: the Deck sends `bye` with reason `bad_request`
  and closes. It never echoes what it received.
- A request that parses but has the wrong shape (missing or mistyped fields) gets `error.code`
  `bad_request`; the connection stays open after login and closes before it. If the `id` itself is missing or
  unusable there is nothing to answer to: the Deck sends `bye` with reason `bad_request` and closes. An unknown
  `method` gets `unknown_method`.
- Events go only to logged-in connections. Exceptions, both a `bye` before login: a line that cannot be
  answered (`bad_request`), and a login while the Deck is leaving (section 8).
- A second `login`, or a `pair` after the login, gets `bad_request`.

### login

```
{"id":1,"method":"login","params":{"proto":1,"token":"<43 chars>","client":"uc-mad/0.1.0"}}
{"id":1,"ok":true,"tick":"...","result":{"proto":1,"caps":["sleep","shutdown","screen"],"bridge":"1.0.0","status":{...}}}
```

- `proto`: an integer (not a boolean or a float). `token`: exactly 43 base64url characters, else
  `bad_request`. `client`: optional, at most 64 printable characters, for logs only.
- `result.proto` is the lower of the client's `proto` and the Deck's highest. A `proto` below the Deck's
  lowest (1) gets `bad_proto` with `error.supported: [1]` and the connection closes.
- A wrong token gets `auth_failed` and the connection closes. The check hashes the token and compares the
  hashes in constant time. After `auth_failed` the driver stops retrying until the user pairs again.
- `caps` names what this Deck can do; a name that is absent is not offered. `status` is read fresh.
- Before login, anything but `login` (and `pair`, section 3) gets `login_required`, or `not_paired` when
  nothing is paired; the connection closes. A driver that gets `not_paired` shows "pair again" and keeps
  trying slowly.

### Ticks (freshness)

A command that sits in a socket buffer across a sleep must not run late. So:

- The login reply and EVERY later reply, refusals included, carry a one-time `tick` (22 base64url
  characters, 16 random bytes) next to `ok`.
- `sleep`, `shutdown_prepare`, `shutdown_confirm` and `screen` must carry a tick in `params.tick`. A tick is
  valid if it was issued on THIS connection at most 3 s ago (Deck clock, CLOCK_BOOTTIME), and it works once.
  Anything else (missing, malformed, used, older, from another connection) answers `expired` and nothing
  happens. The Deck remembers the newest 16 ticks of a connection. The `expired` reply carries a new tick.
- So a client sends `ping` right before every action (also right before `shutdown_confirm`: the tick of the
  `prepare` reply is long dead) and uses the tick of the `ping` reply. It sends no action later than 3 s
  after the key press. After `expired` it may retry ONCE, and only inside those 3 s. It measures them with a
  clock that keeps counting while the Remote is suspended (`time.clock_gettime(time.CLOCK_BOOTTIME)`), not with
  `time.monotonic()` or the event loop's time.
- A client that times out aborts the connection (a reset), it does not close politely. In asyncio: set
  `SO_LINGER` (1,0) on `writer.get_extra_info("socket")`, then call `writer.transport.abort()`. `abort()` alone
  still delivers what the kernel has queued.

### Requests

| method | params | result |
|---|---|---|
| `login` | `proto`, `token`, `client?` | above |
| `pair` | `code`, `token_sha256` | `{}` then the connection closes (section 3) |
| `ping` | none | `{}`; the Deck answers it even while an action runs |
| `status` | none | `{"status": {...}}` (section 9) |
| `sleep` | `tick` | `{}` means accepted, not done. Then the goodbye (section 7) |
| `shutdown_prepare` | `tick` | `{"confirm":"Q7M2KX4D","expires_s":10,"warnings":["upload_running"]}` |
| `shutdown_confirm` | `tick`, `confirm` | `{}` means accepted, not done. Then the goodbye |
| `screen` | `tick`, `target`: `"tv"` or `"deck"` | `{"status": {...}}` |

- `confirm`: 1 to 16 letters or digits. It works once, only on the connection that prepared it, for 10 s
  (CLOCK_BOOTTIME), and dies with any sleep or wake. A wrong, used or late code answers `bad_confirm`. There
  is no cancel after `shutdown_confirm`: the Deck may stay on for up to about 40 s after the goodbye while
  ES-DE and Steam close.
- `warnings` only informs (a save upload running). The refusals are the error codes below.
- Client waits, counted from sending the line: 3 s for `login`, `ping`, `status`, `sleep` and
  `shutdown_confirm`, 5 s for `shutdown_prepare`, 8 s for `screen`, 10 s for `pair`. After `sleep` and
  `shutdown_confirm` the goodbye counts as the answer too. A time-out aborts the connection and the client
  reconnects.

## 5. Limits

Counted from accept, before TLS:

- At most 4 logged-in and 4 waiting (not yet logged in) connections, at most 2 waiting per address
  (a third drops the oldest one of that address). When the waiting pool is full, the address with the most waiting
  connections loses its oldest one; the address the paired client last used goes last of all. So idle
  sockets and a flood from other addresses do not keep the paired client out.
- A client that leaves more than 64 KiB of replies unread is cut without a goodbye.
- A fifth correct login drops the logged-in connection that has been silent longest (`bye` reason `dropped`).
- 45 s without a line from the client closes the connection (`bye` reason `timeout`). The client sends
  `ping` every 10 s and treats 3 s without an answer as lost.
- No request rate limit in v1.

## 6. Error codes

`error.code`, with a short plain `error.message` for people. Codes marked * also close the connection.

| code | meaning |
|---|---|
| `bad_request` | wrong shape or value |
| `unknown_method` | the Deck does not know the method (a newer client): degrade that feature |
| `auth_failed`* | wrong token |
| `bad_proto`* | `proto` too low; `error.supported` lists what works |
| `login_required`* | something before `login` |
| `not_paired`* | nothing is paired; only `pair` is accepted |
| `bad_code`* | wrong pairing code |
| `pair_used`* | the code was used or is void |
| `pair_expired`* | the pairing window ended |
| `expired` | tick missing, old, used or from another connection; nothing ran |
| `busy` | another action is running |
| `in_progress` | the Deck is `leaving` (section 8): sleep or shut down already under way |
| `blocked` | the system blocks it; `message` names the blocker |
| `not_allowed` | logind does not allow it (for example nobody is logged in) |
| `unsupported` | not available on this Deck |
| `wrong_mode` | Desktop Mode (for the actions that need Game Mode) |
| `switching` | mode is `none`, a session change is under way |
| `game_running` | a game is running; `message` names it |
| `game_just_ended` | a game ended less than 16 s ago |
| `job_running` | a MAD job is running (backup, restore) |
| `no_tv` | `screen` without a TV |
| `tv_settling` | the Deck woke, changed mode or started the helper under 60 s ago, so the TV state is not certain yet |
| `bad_confirm` | wrong, used or late confirm code |
| `failed` | it was tried and did not work; `message` says why |

A new code may appear without a new `proto`. A client treats an unknown code as `failed`.

## 7. Pushed messages and the goodbye

- Status change: `{"event":"status","data":{...}}`, the full status, at most 4 per second.
- Goodbye, sent before the connection ends:
  `{"event":"bye","data":{"reason":"sleep","origin":"remote","battery":80,"on_mains":true}}`
- In slice 3 the goodbyes carry `reason` alone. `origin`, `battery` and `on_mains` are optional for every reason.
- Reasons: `sleep`, `shutdown`, `reboot`, `stopping` (the helper is being stopped or restarted), `bad_request`,
  `timeout`, `dropped`, `paired` (a new client replaced this one), `unpaired`. `origin` is `remote` (asked
  through the helper) or `other` (power button, Steam, KDE).
- A client that sees an unknown reason treats the connection as lost without a goodbye. An event name it does not
  know is ignored.

## 8. The `leaving` state

When the Deck sleeps, shuts down or reboots (asked through the helper or from elsewhere) it enters `leaving`
BEFORE it sends the goodbye:

- Every action answers `in_progress`. A late `login` gets the same goodbye and closes. The local socket
  `status` still answers.
- It sends the goodbye, waits until the kernel has sent it (`TIOCOUTQ` is 0) or 300 ms, then aborts the
  transport. It never waits for a TLS close (measured: 30 s with a vanished client).
- It leaves `leaving` on the matching "false" signal from logind (`PrepareForSleep(false)`,
  `PrepareForShutdown(false)`), on an error, or after 20 s awake if logind has nothing pending. The 20 s rule
  does not apply while the helper itself is shutting down. On SIGTERM it says `stopping`, or nothing if a
  shut down is under way.
- A sleep asked through the helper is always announced before logind is called. A power-button or menu sleep
  is announced best effort (Wi-Fi drops 33 to 50 ms after the signal). After resume the client reconnects
  and logs in again; every old tick is dead.

## 9. Status object (plan, built in slice 6)

```
{"mode":"game","front":{"kind":"steam","appid":2980900,"name":"..."},
 "game_running":true,
 "screen":{"tv_detected":true,"showing":"tv","can_switch":false,"why_not":"game_running"},
 "power":{"battery":80,"on_mains":true},
 "last_action":{"what":"sleep","ok":false,"msg":"..."},
 "bridge":{"version":"1.0.0"}}
```

- `mode`: `game`, `desktop`, `none`, or `unknown` (logind does not answer). A driver treats any value it does
  not know as `unknown`.
- `front` (Game Mode only, else null): `kind` is `steam`, `esde`, `app` (a Steam shortcut, Kodi included),
  `none` or `unknown`. A refusal for an ES-DE game names the emulator, or says "a game from ES-DE".
- `screen.tv_detected`: a TV is plugged in, NOT that it is on. A TV that is switched off still counts, and the
  picture then goes to the dark TV (measured 2026-12-13). Never show it as "TV is on".
- `screen.showing`: `deck`, `tv`, `both`, `none`, `unknown`. Ages are "at the time of this message", never
  compared between messages.
- Network data (`net`) is reserved for step 1b, so that the driver can save the Deck's other addresses: only at
  login, only the interface that carries that
  connection, never right after a wake. It is not in 1a.
- Fields may be added without a new `proto`. A client ignores what it does not know.

## 10. Rules for the 1b driver (binding)

1. After the Remote wakes show "Checking", never an old state as fact.
2. Show "Asleep" or "Shut down" as fact only if the Remote heard the goodbye while it stayed awake. Otherwise
   say "not reachable, asleep or off" and, if known, "at 20:14, not confirmed".
3. Reconnect. When the Remote leaves standby, or the user presses a key or opens the page while there is no
   connection: try at once, whatever the last goodbye was, then every 0.5 s for 5 s (the Remote reports the end of
   standby before its Wi-Fi works). Also try at once, one time, after `timeout`, `dropped` or an end without a
   goodbye. Otherwise: first try 10 s after a goodbye, then every 5 s for a minute, then every 30 s, in every
   state. Never more than one try at a time; a new reason joins the one that is running. "Restarting" (after
   `stopping`) ends after 3 minutes. After `unpaired` go on as usual. Stop only after `auth_failed` or a pin
   failure, until the user pairs again.
4. An EOF or reset during the handshake is not an error: rule 3. A pin failure is an error and is not retried. If
   the connection is REFUSED, never say asleep or off: something at that address is awake. After two refusals in a
   row say "the Deck seems to be on, but MAD Remote does not answer there (not running, or not paired)".
5. Send `ping` right before every action, send no action later than 3 s after the key press, retry `expired`
   once inside that time (section 4, also for the clock). After a time-out abort the connection.
6. Send nothing that was composed before a reconnect. A key press younger than 3 s may be carried out after the
   reconnect, as a new request with a new `ping` and tick. Treat an unknown `mode` as `unknown`, an unknown error
   code as `failed`, an unknown bye reason as no goodbye.
7. The setup field that takes the pairing line must have an id that the UC library hides from logs
   (`token` or `password`); the driver never logs the pairing line, the token or the code. A driver test
   checks this.
8. Reconnect silently after `dropped` or `timeout`. The Deck may drop a client
   while a game compiles shaders; count how often it happens during the on-screen tests.
9. Never press or map the Remote's power and sleep keys for this entry.
10. The address in the pairing line is only where to look, not who the Deck is: pin and token are. The setup must
    let the user change the address alone, keeping pin and token. When the Deck has not answered for a while, the
    text also says that its address may have changed and that `ctl status` on the Deck shows the current one.

## 11. Test vectors (append-only)

`tests/fixtures/mad-remote/protocol-v1.json`. Never edit or remove a vector; add new ones with new ids.
Every vector has a hash in `frozen_sha256`, and a test fails when an old one changed or a new one has no hash.

- `throwaway_test_material`: a certificate made only for the vectors (labelled so), with the fingerprint made
  by openssl. Its private key was thrown away, so no key sits in the repo. A test that needs a fake Deck makes
  its own certificate with the command in `provenance.commands`.
- `token_hash`, `token_shape`: token to stored hash (hex), and valid and invalid token texts.
- `pairing_valid`, `pairing_invalid`: lines with their parts, and lines with the one reason they fail.
- `decode`: raw lines (`text`, `hex`, or `pad`: fill `@PAD@` so the line has exactly `total_bytes` bytes) and
  the result (`ok` or `reason`).
- `request`: parsed objects, the method and tick expected, or `reason` `bad_shape`.
- `conversation`: steps with `at_s` (seconds on a fake clock), `conn`, `send`, `expect`. `<tick:N>` is the
  tick of the reply to request id N on the same connection, `<tick:connK:N>` the one on connection K.
  `<code>` is the real pairing code, `<other code>` a wrong one. `raw_pad` sends a line of that many bytes.
  `paired`: a client is paired at the start, its token is `fixed_token_1`. `pairing_window`: a window is open at
  the start; with `paired` false one is always open, otherwise nothing would listen. `expect`: `ok`, `code`,
  `supported` (`error.supported`), `result_proto` (`result.proto`), `bye` (the reason of a goodbye that comes
  instead of a reply), `closed`, `has_tick`, `not_code` (anything but this code), `action_ran`, `note` (for people).
  The listener's tests replay them all. `sleep` stands for the
  test-only action slice 3 uses to prove the tick rule.

How the crypto values were made is written in the file (`provenance.commands`): the openssl command line
only, so the vectors check the code and not the other way round.
