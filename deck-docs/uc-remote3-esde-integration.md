# UC Remote 3 control of ES-DE on the Steam Deck: research cache

Per CLAUDE.md rule #2. Written 2026-12-08 from a read-only research workflow (8 agents) on the
question "how would we control our ES-DE fork from an Unfolded Circle Remote 3". Each section
keeps the sources and dates its agent cited. Code facts about our own fork/launchers are from
reading the code on 2026-12-08 (fork deck-patches d848526b8, launchers main ea2f7c0); re-check
them after later commits. Power, wake and display-switching facts go in their own section once
the dedicated power/display research is verified.

## Unfolded Circle integration platform (Remote 3)

### Unfolded Circle Remote: integration platform facts (cached 2026-12-08)

Sources: unfoldedcircle/core-api (clone 2026-12-01: doc/, integration-api/UCR-integration-asyncapi.yaml, core-api/README.md), unfoldedcircle/integration-python-library @ 0.8.0, unfoldedcircle/remote-ui (CHANGELOG.md, openspec/specs/media-player/spec.md, docs/adr/0014), unfoldedcircle/core-simulator CHANGELOG, PyPI ucapi-framework, Docker Hub unfoldedcircle/r2-pyinstaller. All accessed 2026-12-08.

#### Versions
- Firmware 2.14.0-beta = core 0.87.0 = REST Core-API 0.60.0 = WS Core-API 0.53.0 (core-api/core-api/README.md table). `/api/pub/version` field `api` is the REST Core-API version.
- Integration-API spec version is separate: 0.20.0-beta (UCR-integration-asyncapi.yaml info.version). ucapi treats web view support as Integration-API >= 0.18.0.
- driver.json `min_core_api` = "minimum required Core-API version in the remote"; install doc says it "is not yet used". UC examples use 0.20.0, the webview example 0.58.0.
- Media browsing/search: core 0.70.3-beta (2026-03-17), REST Core-API 0.45.1, firmware 2.9.0-beta, UI 0.71.0 (2026-03-18), ucapi 0.6.0.
- Number entity: firmware 2.13.0, UI 0.85.0. Web view entity: firmware 2.14.0, UI 0.86.0. Page backgrounds: UI 0.87.0/0.88.0. Hold-to-repeat on UI page buttons: UI 0.88.0. All after UI 0.84.0 (2026-10-14).
- MediaBrowser.qml is identical in remote-ui v0.84.0 and main (checked 2026-12-08).

#### media_player (doc/entities/entity_media_player.md)
- Features: on_off, toggle, volume, volume_up_down, mute_toggle, mute, unmute, play_pause, stop, next, previous, fast_forward, rewind, repeat, shuffle, seek, media_duration, media_position, media_title, media_artist, media_album, media_image_url, media_type, dpad, numpad, home, menu, context_menu, guide, info, color_buttons, channel_switcher, select_source, select_sound_mode, eject, open_close, audio_track, subtitle, record, settings, play_media, play_media_action, clear_playlist, browse_media, search_media, search_media_classes.
- simple_commands: `^[A-Z0-9\/_.:+#*°@%()?-]{1,20}$`.
- Media classes and content types both include `game`; classes include `directory`, `app`.
- Browse: msg `browse_media` {entity_id, media_id?, media_type?, stable_ids?, paging{limit=10, page=1}} -> `media_browse` {media: BrowseMediaItem (+ one level of items), pagination{count?, limit, page}}. Search: `search_media` {entity_id, query, filter.media_classes?, paging} -> `media_search`. Play: entity_command `play_media` {media_id, media_type, action?}.
- Item limits: media_id <= 255, title/subtitle/artist/album <= 255, thumbnail <= 32768 chars. Thumbnail = URL, `icon://uc:<name>`, or base64 PNG/JPG; preferred 480x480.
- Now-playing images: jpg/png, preferred 420x420 (large), 100x100, 60x60; URL or base64; byte limit undocumented.

#### Remote UI behaviour (remote-ui openspec/specs/media-player/spec.md, ADR 0014)
- UI fetches artwork itself: HTTP(S), redirects followed, 15 s timeout, TLS checks off, 3 attempts, memory-only cache (48 MiB), bitmaps scaled to max 1024 px, over 32 MP rejected.
- Browser asks 20 items per page, 10 s request timeout, error 500 closes the browser, 404 shows "No results". Album/playlist containers render as track lists without item thumbnails. Thumbnail URL goes through decodeURIComponent.
- Detail screen: dpad -> cursor_*, long OK -> context_menu, `home` feature makes HOME send home, `home`/`menu` make BACK send back.

#### remote entity (doc/entities/entity_remote.md)
- Options: simple_commands (<= 20 chars), button_mapping (short_press/long_press), user_interface pages (grid default 4x6, max 8x12). Commands: on, off, toggle, send_cmd(command, repeat, delay, hold), send_cmd_sequence. Default mapping/UI applied once at first configuration.

#### Custom integration on the Remote (doc/integration-driver/driver-installation.md)
- tar.gz <= 100 MB; driver.json in root; bin/driver (static aarch64 or PyInstaller onedir) or bin/driver.js; config/ and data/; no symlinks; max 10 integrations; driver_id must not start with `uc_`.
- Sandbox: bin read-only; writable + persistent only UC_CONFIG_HOME (= HOME) and UC_DATA_HOME; /tmp is RAM. No shell.
- Limits: aim < 100 MB RAM, throttled > 250 MB, killed > 350 MB; pool 1 GB and 200% CPU for all.
- Network: same network as the Remote, no bridge or firewall; no ports < 1024; ports 8000-9200 and 13333 forbidden; use > 10000 for extra server sockets. No authentication for on-Remote drivers.
- Install: web-configurator or `POST /api/intg/install` (`?update=true` from firmware 2.9.3).
- Builder: docker.io/unfoldedcircle/r2-pyinstaller:3.11.13-0.8.1 (2026-12-07), arm64.

#### External driver
- mDNS `_uc-integration._tcp`, instance = driver_id, TXT name/developer/ver (+ ver_api, ws_url, ws_path, wss, wss_port, pwd). Or register via Core REST `POST /api/intg/drivers` with driver_url. Token via `auth-token` header or auth message.
- Remote is the WS client; may disconnect in standby; sends enter_standby/exit_standby, then get_device_state and get_entity_states.

#### ucapi 0.8.0 (ucapi/api.py)
- Command handler exceptions are not caught (only TypeError): router task dies, connection closed ("WS: Exception in task", "Client removed"). Same in 0.7.0. browse/search/setup handler exceptions are caught (500 / setup abort).
- One request processed at a time per connection; queues of 100.
- Setup field types: number, text, textarea, password, checkbox, dropdown, label; reconfigure flag in setup_driver.

#### ucapi-framework (PyPI, JackJPowell)
- 1.10.0 (2026-12-01), needs ucapi >= 0.8.0, aiohttp, pyee; community project; no license declared.

## Batocera EmulationStation HTTP API (the reference design)

### Batocera EmulationStation HTTP API (port 1234)

Researched 2026-12-08 (read-only). Sources:
- Code: https://github.com/batocera-linux/batocera-emulationstation master 04a081d (2026-12-08): es-app/src/services/HttpServerThread.cpp, HttpApi.cpp, httplib.h; es-core/src/Window.cpp; es-app/src/FileData.cpp
- Wiki: https://wiki.batocera.org/es-webserver (documents the browser UI only, no REST list)
- PR #2305 power saver wake: https://github.com/batocera-linux/batocera-emulationstation/pull/2305
- vjt/ha-batocera README (security, launch-wait note): https://github.com/vjt/ha-batocera
- Release pins: https://github.com/batocera-linux/batocera.linux package/batocera/emulationstation/batocera-emulationstation/batocera-emulationstation.mk on tags batocera-44 and batocera-43.1

#### Server, binding, security
- Always started with ES (main.cpp:675), on its own thread; cpp-httplib listen(ip, 1234).
- ip is 127.0.0.1 unless the setting PublicWebAccess (default false) is on, then 0.0.0.0. Read once at start, so a change needs an ES restart. Menu: SYSTEM SETTINGS > FRONTEND DEVELOPER OPTIONS > ENABLE PUBLIC WEB API ACCESS.
- Every handler returns 403 '403 - Forbidden' when the peer is not 127.0.0.1 and PublicWebAccess is off (read live). No auth, no TLS, no CORS.
- /resources/{path} and the catch-all /{path} join the decoded URL path into a file path with no '..' check. Probably allows reading any file (not tested).

#### Threading
- Each connection goes to an httplib ThreadPool (2 base threads, up to max(8, cores-1); 2026-08 local backport). Handlers run concurrently.
- UI work uses Window::postToUiThread(lambda): a mutex-guarded vector that Window::update (processPostedFunctions) empties on the UI thread. Since PR #2305 (2026-11-28, NOT in Batocera 44) it also pushes an SDL event so an idle PowerSaver loop wakes up. Before that a /launch could wait minutes for the next input.
- Catalog reads walk SystemData/FileData on pool threads with NO lock.
- Games run as a blocking system() call on the UI thread, so posted actions (launch, input, messagebox, reloadgames) wait until the game exits and then run.
- /runningGame reads the static FileData::mRunningGame, set just before the emulator starts and cleared just after it exits.
- Routing: the first registered regex that fully matches wins. A handler that sets nothing returns 200 with an empty body.

#### Endpoints
| Endpoint | Input | Response | Effect |
|---|---|---|---|
| GET /caps | | 200 JSON {Version: batocera-version output, SortName: false} | runs a script on each call |
| GET /runningGame | | 200 game JSON, or 201 {"msg":"NO GAME RUNNING"} | |
| GET /isIdle | | 200 [ true ] or 201 [ false ] | false during a game, scraper, store install, hasher, updater |
| POST /launch | body: exact absolute ROM path (not trimmed) | 200 empty, found or NOT found | posts cancelScreenSaver + ViewController::launch; skips collections and group systems; may show prompts instead of launching |
| POST /input | body: input name (trimmed, any case) | 200 OK, or 400 unknown input | posts press + release via Window::input with the Keyboard InputConfig; tap only |
| GET /emukill | | 200 empty | runs batocera-es-swissknife --emukill |
| GET /quit | ?confirm=menu, ?confirm=switchscreen | 200 empty | SDL_QUIT, ES exits (confirm=menu builds the GUI off the UI thread) |
| GET /restart | | 200 empty | REBOOTS THE MACHINE (shutdown -r now after ES exits) |
| POST /notify | body: text | 200 empty, 400 if empty | toast, mutex-protected, about 10 s |
| POST /messagebox | body: text | 200 empty, 400 if empty | posts a GuiMsgBox |
| GET /reloadgames | | 200 empty | posts a full gamelist reload |
| GET /systems | | 200 JSON array (includes collections) | |
| GET /systems/{name} | ?localpaths=true | 200 system JSON, or 404 | name is case-insensitive |
| GET /systems/{name}/games | | 200 array of all games incl. hidden, or 404 | not in the source header comment |
| GET /systems/{name}/games/{id} | ?localpaths=true | 200 game JSON, or 404 | |
| POST /systems/{name}/games/{id} | JSON metadata | 200 if changed, else 404 | saves gamelist recovery |
| GET /systems/{name}/games/{id}/media/{key} | | 200 bytes (type by extension; mp4 comes back as text/plain), or 404 | key set but file missing gives 200 empty |
| POST /systems/{name}/games/{id}/media/{key} | bytes + Content-Type | 200, 400, 404 | writes media + metadata |
| GET /systems/{name}/logo | | 200 theme logo (system/logo/image), or 404 | |
| POST /addgames/{system} | partial gamelist.xml | 200 OK, 204, or 201 (then a full reload) | |
| POST /removegames/{system} | partial gamelist.xml | 200 OK, 204, 404 | DELETES THE ROM FILES |
| GET /resources/{path}, GET /{path}, GET /, /index.html | | files | see the traversal note |
| POST /storage/event; GET /romm_sync (?full=1; 200/409/503) | | | RomM sync since 2026-11-13 |
| Batocera build only, 2026-11-24 or later: /controlcenter, /runningGame/savestates[/load], /runningGame/achievements[/summary], /music family | | | |

#### Data shapes
- Game id = lowercase hex md5 of the absolute ROM path (FileData::getPath). Collection copies use the source path.
- Game JSON: id, path, name, systemName, plus every non-empty metadata key, defaults included (favorite/hidden/kidgame 'false', playcount '0', rating '0.000000', releasedate 'not-a-date-time'). The scraper id is written as scraperId. Media keys are /systems/<sys>/games/<id>/media/<key> URLs. ALL values are strings.
- System JSON: name, fullname, hardwareType, manufacturer, releaseYear (int), theme (written twice), extensions[], visible/collection/gamesystem/groupsystem as 'true'/'false' strings, int counts (totalGames, visibleGames, favoriteGames, playedGames, hiddenGames), mostPlayedGame, logo URL.
- Media keys: image, video, marquee, thumbnail (Box), fanart, titleshot, manual, magazine, map, bezel, cartridge, boxart (Alt BoxArt), boxback, wheel, mix.
- Stock Batocera 44 Keyboard input names: up, down, left, right, a (Esc, BACK), b (Return, OK), x, y, start, select, pageup, pagedown.

#### Versions and library
- Batocera 44 (2026-11-18) pins ES 04b2a9e6 (2026-11-11): has /input (2026-09-25) and launch-once (2026-10-03). It lacks PR #2305, RomM, control center, save states, achievements and music. Batocera 43.1 pins 2c29a330 (2026-05-18): no /input.
- The vendored httplib.h is a cpp-httplib master snapshot between v0.6.6 and v0.6.7 (June 2020), MIT, patched locally. Upstream master is 0.70.0 (MIT) and has ThreadPool(base, max) and ':id' path params (Context7 /yhirose/cpp-httplib).
- Size: HttpServerThread.cpp 1,134 lines, HttpApi.cpp 603 lines, httplib.h 5,713 lines.

#### License
- batocera-emulationstation: MIT (LICENSE.md 'Copyright (c) 2014 Alec Lofquist'; GitHub spdx MIT). The service files have no per-file headers.
- ES-DE (our fork): MIT. Adapting is allowed. Keep the MIT notice, credit the batocera-emulationstation contributors, and add licenses/ + CREDITS.md entries for the adapted code and for cpp-httplib.

#### ES-DE 3.5 mapping notes (our fork)
- No HTTP library and no UI-thread queue in Window. MadBackend's thread + queue + poll() pattern fits. rapidjson is already included.
- The main loop polls every frame, so it needs no wake event. Input is blocked while gamescope focus is elsewhere (Window::input returns early on mBlockInput).
- Launches block by default. RunInBackground / %RUNINBACKGROUND% (Steam) keeps ES-DE running, and game-end fires later via BackgroundGameEndWatch.
- Media are found by file name under <media>/<system>/<type>/: covers, 3dboxes, backcovers, fanart, marquees, miximages, physicalmedia, screenshots, titlescreens, custom, videos, manuals.
- Keyboard names: a = accept, b = back, back = select, leftshoulder/rightshoulder.
- Utils::Math::md5Hash(path, false) gives the same ids as Batocera.

## uc-intg-batocera driver (fattykidd) - structure and seams

### uc-intg-batocera (fattykidd) driver map, read 2026-12-08

Source: local clone of https://github.com/fattykidd/uc-intg-batocera at HEAD 55a3055; GitHub API https://api.github.com/repos/fattykidd/uc-intg-batocera (+ /commits, /releases, /issues, /actions/runs), accessed 2026-12-08.

- MPL-2.0, v0.1.0 published 2026-12-05, repo created 2026-12-03, 27 commits, one author, 1 star, no tests, no lint CI. About 3,200 lines of Python in `intg-batocera/`. Based on JackJPowell/uc-intg-template.
- Deps: ucapi==0.8.0, ucapi-framework==1.10.0, pyee, aiomqtt, aiohttp, asyncssh, resvg-py, pillow. Python 3.14. min_core_api 0.22.0.
- Two backends behind `link.py` BoxLink (open/run/close/shutdown/launch/stop/toggle_pause/fetch_cover): `mqtt_link.py` (vjt's ha-batocera helper) and `es_link.py` (SSH, then curl to Batocera ES web API on localhost:1234).
- Hotkeys, menu keys and sleep bypass the link: `device.py` runs `hotkeygen --send <action>`, `curl -X POST localhost:1234/input -d <key>` and `pm-suspend` from `const.py` directly.
- SSH-only endpoints used: GET /caps, GET /runningGame (every 2 s), GET /systems, GET /systems/<s>/games (on connect, every 15 min, after each game), GET /systems/<s>/logo, GET /systems/<s>/games/<id>/media/{boxart,thumbnail,image}, POST /launch (body = rom path), POST /input (body = up/down/left/right/b/a/start/select/pageup/pagedown), GET /quit.
- Stop game: `batocera-es-swissknife --emukill` + restart of /etc/init.d/S*hotkeygen. Shutdown: touch /tmp/shutdown.please, /quit, wait for ES, `shutdown -P -h now`. Power on: Wake-on-LAN (UDP 9) using MAC/broadcast read over SSH earlier.
- SSH: password only, known_hosts=None, one connection + one lock for everything, 10 s per command.
- Entities: media_player (browse + play_media, d-pad, colour buttons, no search), remote (button map + 2 UI pages 'Game'/'Menus'), 4 sensors (game, system, session start, playtime today). 25 simple commands.
- Browse ids: root, favourites, recent, system:<name>, folder:<system>:<path>, game:<system>:<id>. Paging = in-memory slice. Covers via own aiohttp server (default port 9082) with a disk cache under $UC_CONFIG_HOME/covers (no eviction).
- Catalog is memory-only; re-read on every reconnect in SSH-only mode.
- Packaging: Docker (network_mode host, ports 9081 API / 9082 covers) and an aarch64 PyInstaller --onedir tarball built on ubuntu-22.04-arm (25.6 MB asset in v0.1.0).

### ucapi 0.8.0 / ucapi-framework 1.10.0 handler safety, read 2026-12-08

Source: local clones of unfoldedcircle/integration-python-library @ 0.8.0 (ucapi/api.py) and https://github.com/JackJPowell/ucapi-framework tag v1.10.0.

- ucapi 0.8.0 `_entity_command` (api.py:1218-1234) has no catch-all around the command handler (only `except TypeError`). It runs inside the per-connection router task, so an escaping exception still logs "WS: Exception in task" and closes the connection (api.py:337-359). Keep a last-resort catch in every handler.
- `browse` and `search` ARE wrapped in `except Exception` and answer SERVER_ERROR (api.py:1276-1283).
- ucapi-framework 1.10.0 adds no wrapper around cmd_handler.
- Framework lifecycle (driver.py:392-443): connect and exit_standby call device.connect(); enter_standby and disconnect call device.disconnect(). PersistentConnectionDevice reconnects with backoff 2 s doubling to a cap (default 30 s). A failed connect emits ERROR, whose handler sets entity STATE to UNAVAILABLE (driver.py:1571-1641).
- ucapi Paging: page 1-based, limit 1-1000 (default 10), `offset` property; Pagination(page, limit, count).

### Batocera EmulationStation web API, read 2026-12-08

Source: local sparse clone of batocera-linux/batocera-emulationstation (HEAD 04a081d), es-app/src/services/HttpServerThread.cpp and HttpApi.cpp.

- Listens on port 1234 (HttpServerThread.cpp:1128); callers other than 127.0.0.1 are refused unless the PublicWebAccess setting is on (152-154).
- POST /input looks the body up as a key name in the KEYBOARD InputConfig and injects press then release on the UI thread (905-930).
- Game id = MD5 hex of the game path (HttpApi.cpp:112-118).
- Other routes present: /quit, /restart, /emukill, /caps, /systems, /runningGame (+ /savestates, /achievements), /isIdle, /reloadgames, /messagebox, /notify, /launch, /music/*.

## Prior art and reusable pieces

### Remote-control prior art for ES-DE / Steam Deck / UC Remote 3 (read 2026-12-08)

#### ES-DE upstream
- No HTTP/remote API and no launch-game CLI option. Full CLI list: --display --resolution --screenoffset --screenrotate --fullscreen-padding --vsync --max-vram --anti-aliasing --no-splash --no-update-check --gamelist-only --ignore-gamelist --show-hidden-files --show-hidden-games --force-full/kiosk/kid --force-input-config --create-system-dirs --home --debug --version --help. Source: https://gitlab.com/es-de/emulationstation-de/-/raw/master/INSTALL.md (Command line options), 2026-12-08.
- ROADMAP.md has nothing about an API or remote control. Source: https://gitlab.com/es-de/emulationstation-de/-/raw/master/ROADMAP.md, 2026-12-08.
- Developer stance: "ES-DE does not manage emulators or games including any hotkeys for those" (#2075, 2026-04-16); command-line scraper declined: "I do not wish to spend development effort on doing this" (#1207). FAQ: "ES-DE acts strictly as a frontend". Sources: https://git.es-de.org/application/es-de-frontend/issues/2075 , /issues/1207 , FAQ.md line 70, 2026-12-08.
- Issue tracker/Kanban moved to Forgejo https://git.es-de.org/application/es-de-frontend (migrated from GitLab, org created 2026-11-11); GitLab master still mirrors (same HEAD 003f14403d on 2026-12-07). Master = 4.0.0 in development.

#### Batocera EmulationStation HTTP API (template for our fork)
- Source: https://github.com/batocera-linux/batocera-emulationstation es-app/src/services/HttpServerThread.cpp + HttpApi.cpp, MIT, read 2026-12-08.
- Port 1234, cpp-httplib. Listens on 127.0.0.1 unless setting PublicWebAccess (default false) is on, then 0.0.0.0; other callers get 403. No auth.
- GET /caps /quit(?confirm=menu) /restart /emukill /reloadgames /runningGame (201 + {"msg":"NO GAME RUNNING"} when idle) /isIdle /systems /systems/{s} /systems/{s}/logo /systems/{s}/games/{id} /systems/{s}/games/{id}/media/{type}.
- POST /launch (body = exact ROM path, launched on UI thread) /input (body = input name up/down/left/right/a/b/start/select/pageup/pagedown; press+release via keyboard InputConfig; added 2026-09-25 commit e52f86ac) /notify /messagebox /addgames /removegames.
- Forks: RetroBat master = full API incl. /input; KNULLI older (no /input); ROCKNIX, JELOS subset; EmuELEC extras (/config /cores /scrape /upload/core); RetroPie ES none.
- Batocera's bundled httplib.h is a patched 2020-era copy (no version macro, no header-count limit): do not copy it.

#### cpp-httplib
- v0.70.0 latest tag, MIT, single header, blocking I/O, HTTP/1.1 only. ThreadPool default base max(8, hw-1), up to 4x, idle 3 s; set via svr.new_task_queue. stop() from another thread. WebSocket server (svr.WebSocket) since about v0.35, one thread per connection plus a heartbeat thread. Sources: https://github.com/yhirose/cpp-httplib README + README-websocket.md (Context7 /yhirose/cpp-httplib), 2026-12-08.
- 2025-2026 server CVEs: CVE-2025-52887, CVE-2025-53629, CVE-2026-34441, CVE-2026-45372, CVE-2026-46527 (https://api.osv.dev/v1/vulns/<id>, 2026-12-08). Pin latest, keep loopback or authenticated.

#### RetroArch network commands
- Docs: https://docs.libretro.com/development/retroarch/network-control-interface/ (2026-12-08). network_cmd_enable (default false), network_cmd_port (default 55355), UDP. Menu: Settings, Network, Network Commands.
- GET_STATUS reply: "GET_STATUS PAUSED|PLAYING <system_id>,<basename>,crc32=<hex>" or "GET_STATUS CONTENTLESS".
- Useful commands (v1.22.2 command.h): PAUSE_TOGGLE SAVE_STATE LOAD_STATE LOAD_STATE_SLOT n STATE_SLOT_PLUS STATE_SLOT_MINUS QUIT CLOSE_CONTENT RESET SCREENSHOT FAST_FORWARD MENU_TOGGLE MENU_UP/DOWN/LEFT/RIGHT/A/B SHOW_MSG VERSION GET_CONFIG_PARAM.
- SECURITY: v1.22.2 (Deck flatpak version) binds ALL interfaces, no auth. network_cmd_bind_address exists only in master (unreleased); master comment: anyone on the network "can then send LOAD_CORE or WRITE_CORE_RAM".
- stdin_cmd_enable (default false): same commands on stdin, replies written to stdout (unless the input driver grabs stdin). UDS socket interface exists only in Lakka builds. Source: v1.22.2 input/input_driver.c:5112-5157, command.c, 2026-12-08.
- Unreleased (master CHANGES.md "Future"): HELP, LIST_PLAYLISTS, GET_PLAYLIST, PRESS, GET_INPUT, SAVE_STATE_SLOT N, built-in MCP server (port 55357, 127.0.0.1, default off).

#### Unfolded Circle side
- Community registry: https://raw.githubusercontent.com/JackJPowell/uc-intg-list/main/registry.json (133 entries, last_updated 2026-11-21). Gaming: PSN, Xbox, Steam (Steam Web API presence only). Nothing for ES-DE, RetroArch, Batocera, Steam Deck.
- fattykidd/uc-intg-batocera v0.1.0 (MPL-2.0, created 2026-12-03): media player + browser + remote entity; SSH mode curls localhost:1234 on the box (polls /runningGame every 2 s), menu keys via POST /input, in-game via "hotkeygen --send <action>"; MQTT mode via vjt/ha-batocera. https://github.com/fattykidd/uc-intg-batocera, 2026-12-08.
- vjt/ha-batocera (MIT, v0.10.1): HA integration + box daemon, retained MQTT topics under batocera/<device>/ (state, game, system, emulator, cover, screen, pausable, paused, network, catalog/index, catalog/system/<name> gzip), cmd/req/resp. HA media_player supports BROWSE_MEDIA, PLAY_MEDIA, SEARCH_MEDIA. https://github.com/vjt/ha-batocera docs/internals.md, 2026-12-08.
- UC official HA integration: media browsing/search/play for HA media_player since v0.16.0 (2026-03-06); v0.20.0 (2026-12-08) "Filter additional non-music sources for media browsing". https://github.com/unfoldedcircle/integration-home-assistant CHANGELOG.md.
- UC Remote BT HID peripheral (beta since fw 1.8.0): keyboard/consumer/system/mouse via BT-remote entity; 1 connection by default, no native key repeat, BT sleeps in standby, US layout only. https://github.com/unfoldedcircle/core-api/tree/main/doc/bt (clone 2026-12-01).
- kennymc-c/ucr2-integration-requests (GPL-3.0): HTTP/WoL/TCP from Remote buttons, can run on the Remote.

#### Other frontends / Deck
- Recalbox: events OUT only via MQTT topics Recalbox/EmulationStation/Event and EventJson (Mosquitto 1883, ws 18833) and /tmp/es_state.inf. https://wiki.recalbox.com/en/advanced-usage/scripts-on-emulationstation-events, 2026-12-08.
- Decky store (https://plugins.deckbrew.xyz/plugins, 118 plugins, 2026-12-08): no HTTP/MQTT/HA state plugin; KDE Connect plugin last version 2024-03-20.
- Steam CEF debugging: localhost:8080; LAN port 8081 when ~/.steam/steam/.cef-enable-remote-debugging exists ("everyone on your network can get full access"); window.SteamClient in SharedJSContext. https://wiki.deckbrew.xyz/plugin-dev/cef-debugging, 2026-12-08.

## Our own UC integration practice (Kodi/Broadlink forks)

### UC Remote 3 custom integration drivers: official facts (cached 2026-12-08)

Source: unfoldedcircle/core-api `doc/integration-driver/driver-installation.md` (https://github.com/unfoldedcircle/core-api/blob/main/doc/integration-driver/driver-installation.md, clone of 2026-12-01), read 2026-12-08
- Archive: .tar.gz or .tgz, 100 MB max. `driver.json` at the root. Binary at `bin/driver` (aarch64; the doc says statically linked), or Node `bin/driver.js`. Only `bin/`, `config/` and `data/` can be read at runtime. The root driver.json is copied into bin/ if bin/ has none. The working directory is bin/ and it is read-only.
- driver_id: at least 5 characters, starts with a lower-case letter, only [a-z0-9_-]. The `uc_` prefix is reserved for pre-installed drivers; custom drivers using it may be removed.
- Icon: `"icon": "custom:<file>"` with the file at the archive root, 90x90 PNG or JPG, 16 KB max. Or a built-in `uc:<name>`. `min_core_api` is not used yet.
- Limits: at most 10 custom integrations; sandboxed; no symlinks; executables only in bin/; no shell; uid/gid can change between restarts.
- Environment: UC_INTEGRATION_INTERFACE, UC_INTEGRATION_HTTP_PORT. UC_CONFIG_HOME (also HOME) and UC_DATA_HOME are writable and persistent. /tmp is RAM.
- Memory: aim for 100 MB or less; throttled above 250 MB, killed above 350 MB. All custom integrations share a 1 GB pool and 200% CPU. The Logdy log viewer uses about 170 MB of that pool.
- Network: same as the Remote. No ports below 1024. 8000-9200 and 13333 are not allowed (future filter). Use ports above 10000 for any extra server.
- Install: web-configurator Add new, Install custom; or `POST /api/intg/install` (multipart `file`, basic auth web-configurator:PIN). Update (firmware 2.9.3 or newer): the "Update existing driver" option, or `POST /api/intg/install?update=true`. Delete: first the instance (`DELETE /api/intg/instances/:intgId`), then the driver (`DELETE /api/intg/drivers/:driverId`).
- Logs: stdout and stderr are journaled; read them with `GET /api/system/logs/services` and `GET /api/system/logs?...`.
- Python: PyInstaller `--onedir` (`--onefile` costs about 100 MB more RAM); one process; log to stdout and stderr.

Source: integration AsyncAPI `integration-api/UCR-integration-asyncapi.yaml` v0.20.0-beta (core-api clone of 2026-12-01), read 2026-12-08
- `entity_available` adds or updates an entity. For a configured entity the Remote updates device_class, features and options, keeping the user's options. It needs a Remote that supports the webview entity type; older Remotes ignore it until the driver reconnects. `entity_removed` makes a configured entity UNAVAILABLE.
- Setup (API 0.19.0 and newer): no fixed timeouts. A session ends on STOP, a client abort, 5 min without renewal, a lost driver connection, or the on-battery budget (5, 10, 20 or 30 min depending on charge). The driver then gets `abort_driver_setup` (TIMEOUT, NONE or OTHER) and must release pairing windows, sessions and listeners. Older APIs use a 60 s progress watchdog, 3 min for user action and 5 min overall.

Source: ucapi (unfoldedcircle/integration-python-library) 0.8.0, released 2026-12-01 (https://github.com/unfoldedcircle/integration-python-library), read 2026-12-08
- requires-python 3.11 or newer. New: the webview entity (needs firmware 2.14.0 or newer), entity_available and entity_removed with `Entities.update(notify=...)`, the Number entity.
- An exception from `Entity.command()` or the cmd_handler is NOT caught (only TypeError, which makes ucapi call the handler again without websocket). It ends the connection's router task, then `WS: Exception in task`, then `WS: Client removed`. Exceptions from browse and search are caught and answered SERVER_ERROR (api.py:1151-1233, 1276-1283; entity.py:143-179).
- A connection's requests and events are handled one at a time: the router awaits each message (api.py:434-449, 608-609).
- The `ucapi.api` logger is set to DEBUG and logs each message as `[peer] ->: {json}` or `<-: {json}`, redacted by `sanitize_json_message`.

Source: Docker Hub unfoldedcircle/r2-pyinstaller (https://hub.docker.com/r/unfoldedcircle/r2-pyinstaller, API read 2026-12-08)
- An arm64-only build image with common libraries preinstalled. Mount the project at /workspace and run with `--user=$(id -u):$(id -g)`.
- Tags: 3.11.13-0.8.1 (2026-12-07, newest), 0.8.0, 0.7.0, 0.6.0, 0.5.0, 0.4.0 (2025-09-17). No Python newer than 3.11.13.

Source: UC integration-androidtv `.github/workflows/build.yml` (main branch, https://github.com/unfoldedcircle/integration-androidtv), read 2026-12-08
- The reference build:
  - `r2-pyinstaller:3.11.13-0.8.1` runs natively on `ubuntu-24.04-arm` with `--platform=linux/arm64/v8`;
  - `pip install -r requirements.txt && pyinstaller --clean --onedir --name intg-NAME src/driver.py`;
  - the output folder is renamed to `bin/` and the binary to `bin/driver`;
  - `version.txt` (git describe) at the root, a `sha256  <sum>` hash file, actions pinned by SHA;
  - driver_id is rewritten with jq so it does not clash with the pre-installed driver.

## Our ES-DE fork: facts that shape a remote API (from code)

### ES-DE fork internals for a remote-control API (recorded 2026-12-08)

Sources: fork repo `~/esde-build/ES-DE` branch deck-patches @ d848526b8 (ES-DE 3.5.0 base), read-only.

#### Official ES-DE docs (INSTALL.md in the 3.5.0 tree, section "Custom event scripts", line 2420; 2026-12-08)
- Scripts live in `~/ES-DE/scripts/<event>/`, run in lexicographic order, and ES-DE waits for each one, except `game-select` and `system-select` when "Run browsing events as non-blocking" is on (then they run in a separate thread).
- Documented events: startup, quit, reboot, poweroff, suspend, config-changed, settings-changed, controls-changed, theme-changed, game-start, game-end, screensaver-start (timer|manual), screensaver-end (cancel|game-jump|game-start), screensaver-game-select, mediaviewer-start, mediaviewer-end, scraper-start, scraper-end, game-select, system-select.
- game-start/game-end/game-select/screensaver-game-select args: ROM path, game name, system name, system full name. system-select args: system name, full name, system ROM path.
- game-select and system-select need "Browsing custom events" enabled. game-select fires once with blank parameters when fast scrolling starts.
- game-end for background launches fires "on application wakeup".

#### Fork code facts (2026-12-08)
- Main loop: `applicationLoop()` es-app/src/main.cpp:583-835. Unfocused (gamescope) = no render, 30 Hz tick, `Window::mBlockInput` set.
- No cross-thread dispatcher exists. `SDL_PushEvent` only posts SDL_QUIT. Pattern to copy: MadBackend reader thread -> mutex deque -> `poll()` on the UI thread (es-app/src/guis/mad/MadBackend.cpp:185-238).
- A normal launch blocks the main thread in `launchGameUnix()` (es-core/src/utils/PlatformUtil.cpp:249-296) until the emulator exits; only controller add/remove events are handled. `%RUNINBACKGROUND%` launches return at once (PlatformUtil.cpp:236-246).
- No "game running" flag for blocking launches; `Window::mGameLaunchedState` is background-only (FileData.cpp:2366-2371).
- game-start fired at FileData.cpp:2176, game-end at 2385 and ViewController.cpp:1330/1425/1470, game-switch-back at ViewController.cpp:1312. arg5 = custom collection name of the FileData that was launched.
- Programmatic launch precedent: `Screensaver::launchGame()` (es-app/src/Screensaver.cpp:217-249) -> `ViewController::triggerGameLaunch()` (ViewController.cpp:1030).
- Synthetic input precedent: `TouchNavigation::synthesizeInput(name)` (es-core/src/TouchNavigation.cpp:424-443), press+release through `Window::input()` using the DEVICE_TOUCH config (loaded unconditionally, InputManager.cpp:116-117).
- `InputSwapButtons` is applied in `InputConfig::getInputByName()` for all devices except the keyboard (InputConfig.cpp:143-156). `InputIgnoreKeyboard` is only checked in `parseEvent` (InputManager.cpp:459).
- UI state (main thread only): `ViewController::getState()`, `getGamelistView(sys)->getCursor()`, `Window::peekGui()==ViewController::getInstance()` (no GUI open), `getGuiStackSize()`, `isScreensaverActive()`, `getBlockInput()`.
- Media path = media dir + `<system>/<type>/<subfolders>/<rom stem>` + .png/.jpg/.webp (FileData.cpp:340-360); `getImagePath()` order: miximages, screenshots, titlescreens, covers.
- FileData is freed by `rescanROMDirectory()`, game delete (GamelistBase.cpp:635), collection edits (CollectionSystemsManager.cpp:112,1051,1140,1183). Lookup pattern by system + path: ViewController.cpp:1456-1464.
- No server code in the tree; HttpReq is a curl client. Header-only deps go in `external/<name>` + include list at CMakeLists.txt:439-444; build is `-std=c++17`.
- `Window::queueInfoPopup()` is an unsynchronised queue, main thread only (Window.h:164, Window.cpp:609-625).
- GamescopeFocus is polled on the main thread and exposes only focused/unfocused; the focused app id is read but not stored (GamescopeFocus.cpp:206-256).
- Shutdown order: main.cpp:1596-1637 (stop any new thread right after `applicationLoop()` returns).

#### cpp-httplib (https://github.com/yhirose/cpp-httplib, README + releases API, 2026-12-08)
- v0.70.0 published 2026-12-05. MIT. Single header (25,889 lines), C++11, blocking sockets, HTTP/1.1 only.
- Server features: thread pool (`CPPHTTPLIB_THREAD_POOL_COUNT`, default max(8, cores-1)), `svr.stop()`, `set_pre_routing_handler` (use for access control), exception handler (500 on a throwing route), Server-Sent Events, WebSocket, static mount points.
- Sockets are created with SOCK_CLOEXEC and accepted with accept4(SOCK_CLOEXEC) (httplib.h v0.70.0 lines 7845-7865, 8014-8015), so child processes do not inherit them.

#### PauseGames (local plugin files, 2026-12-08)
- `~/homebrew/settings/SDH-PauseGames/settings.json`: autoPause true, overlayPause true. `main.py:12,63-67` SIGSTOPs the app's whole process tree. An in-process API in ES-DE is frozen while a Steam game is in front.

## MAD launcher side: facts that shape a remote API (from code)

### RetroArch network control interface (remote control) - read 2026-12-08
Source: https://docs.libretro.com/development/retroarch/network-control-interface/ (accessed 2026-12-08)
- Enable with `network_cmd_enable = "true"`; port `network_cmd_port`, default 55355. UDP only.
- Send: `echo -n "QUIT" | nc -u -w1 127.0.0.1 55355` or `retroarch --command "COMMAND;HOST;PORT"`.
- Commands include PAUSE_TOGGLE, SAVE_STATE, LOAD_STATE, STATE_SLOT_PLUS, STATE_SLOT_MINUS, RESET, FAST_FORWARD, FAST_FORWARD_HOLD, SCREENSHOT, MENU_TOGGLE, MENU_UP/DOWN/LEFT/RIGHT/A/B, QUIT, CLOSE_CONTENT, MUTE, VOLUME_UP, VOLUME_DOWN, DISK_NEXT, DISK_PREV, SHOW_MSG, GET_STATUS, VERSION, LOAD_STATE_SLOT, SAVE_FILES, LOAD_FILES.
- GET_STATUS replies `GET_STATUS PAUSED|PLAYING <system_id>,<game_basename>,crc32=XXXXXXXX` or `GET_STATUS CONTENTLESS`.
- The page gives no security guidance.

Source: RetroArch v1.22.2 source, https://github.com/libretro/RetroArch/tree/v1.22.2 (accessed 2026-12-08)
- command.c `command_network_new` calls `socket_init(..., NULL, SOCKET_TYPE_DATAGRAM, AF_INET)`; libretro-common/net/net_socket.c sets `AI_PASSIVE` when server is NULL. The socket listens on ALL IPv4 interfaces, with no authentication.
- The Unix-socket command interface (abstract name `retroarch/cmd`) is built only for Lakka (`HAVE_LAKKA`, input/input_driver.c). The stdin interface needs `stdin_cmd_enable`, which does not help when ES-DE launches RetroArch.
- Command presses are "other source" presses and are not blocked by `input_enable_hotkey` (input/input_driver.c: "Do not block other source").
- `quit_press_twice` also gates RESET and CLOSE_CONTENT; the second press must arrive within QUIT_DELAY_USEC = 3 s (runloop.c). Command state is cleared every input poll and all queued datagrams are read in one poll, so two commands in the same frame count as ONE press. Space repeats by more than one frame.
- SIGINT/SIGTERM (frontend/drivers/platform_unix.c `frontend_unix_sighandler`): the first signal requests a normal shutdown (the video context reads the signal state); the second calls exit(1); the third calls abort(). Send one TERM only.
- This Deck (retroarch.cfg, 2026-12-08): network_cmd_enable false, port 55355, quit_press_twice true, input_driver udev, keyboard binds F2 save, F4 load, P pause, F8 screenshot, F6/F7 slot. Keyboard exit, menu, reset and fast-forward are unbound. The flatpak shares the host network.

### ES-DE custom events and launching (fork deck-patches, ES-DE 3.5.0 base) - read 2026-12-08
Source: local source ~/esde-build/ES-DE (es-core/src/Scripting.cpp, es-app/src/FileData.cpp, es-core/src/utils/PlatformUtil.cpp, es-core/src/utils/FileSystemUtil.cpp, es-app/src/main.cpp), read 2026-12-08
- fireEvent runs every file in ~/ES-DE/scripts/<event>/ in byte order and waits for each, except game-select and system-select when CustomEventScriptsBrowsingNonBlocking is on. Each argument is wrapped in double quotes unless it already starts with one.
- game-start and game-end args: $1 ROM path escaped by getEscapedPath (backslash before \ ' " ! $ ^ & * ( ) { } [ ] ? ; < >), $2 game name (not escaped), $3 system name, $4 system full name, $5 (fork only) the custom collection launched from, or empty.
- game-select args: $1 path, $2 name, $3 system, $4 full name. system-select args: $1 system, $2 full name, $3 root path (only with CustomEventScriptsBrowsing on).
- Linux foreground launch: `popen("<cmd> 2>&1 &")`, then ES-DE reads the pipe until EOF. No PID is kept, and only SDL controller add/remove events are handled meanwhile. %RUNINBACKGROUND% launches use system() and return at once.
- Power: suspend fires event `suspend`, then runs `systemctl suspend`; poweroff runs `shutdown --poweroff now`; reboot runs `shutdown --reboot now`.
- There is no command-line option or IPC to launch a game in a running instance.

### SteamOS power button - read 2026-12-08
- /usr/lib/hwsupport/steamos-powerbuttond (Valve binary) contains the strings `-ifrunning`, `steam://%s`, `shortpowerpress` and `longpowerpress`, so it hands power-button presses to the running Steam client (short press = suspend, long press = power menu). Community confirmation only: https://aur.archlinux.org/packages/steamos-powerbuttond and a 2022 r/linux_gaming thread (accessed 2026-12-08). Steam's handling is closed source. Not yet tested on this Deck.

### Prior art: Batocera hotkeygen - read 2026-12-08
Source: https://wiki.batocera.org/diy-arcade-controls and https://wiki.batocera.org/customize_hotkeys (accessed 2026-12-08)
- hotkeygen (Batocera v41 and later) maps hotkey actions to per-emulator key sequences called contexts. `hotkeygen --send <action>` triggers one from the command line; `--list` shows the active context. Defaults are in /etc/hotkeygen; user overrides go in /userdata/system/configs/hotkeygen.
- batocera.linux is LGPL-3.0-or-later with exceptions (COPYING on master, accessed 2026-12-08). The hotkeygen source file was not located.

### Cemu - read 2026-12-08
- Save states are not supported (https://docs.libretro.com/library/cemu/, accessed 2026-12-08).


## UC Remote 3 control of the Deck: power, wake, screen switch (synthesis 2026-12-08, read-only research, NOTHING tested live yet)

### Verdict table
| Capability | Status | Confidence |
|---|---|---|
| Power on from full shutdown over Wi-Fi | not possible | likely |
| Power off | needs the on-Deck bridge (user service) | likely |
| Suspend | needs the on-Deck bridge (user service) | likely |
| Wake from S3 over Wi-Fi (WoWLAN) | needs a live test | uncertain |
| On / asleep / off state | bridge + last announcement | likely |
| Picture to TV / to panel (Game Mode) | needs a live test | likely |
| TV power/input via Deck CEC | off today, unreliable | uncertain |

### Wi-Fi wake (WoWLAN), ath11k, kernel v7.2
Source: https://raw.githubusercontent.com/torvalds/linux/v7.2/drivers/net/wireless/ath/ath11k/core.c, wow.c, pci.c and net/wireless/sysfs.c, read 2026-12-08.
- Chip: QCNFA765 / WCN6855, driver name `qca2066 hw2.1`, `ath11k_pci` at `0000:03:00.0`, behind root port `0000:00:01.4` (ACPI GPP3, `/proc/acpi/wakeup`: S4, enabled). Wi-Fi MAC `<Wi-Fi MAC: cat /sys/class/net/wlan0/address>`.
- Today: `iw phy0 wowlan show` = disabled, PCI `power/wakeup` = disabled. NetworkManager disconnects Wi-Fi before sleep, the chip is powered down, firmware reloads at resume (`mhi mhi0: Requested to power ON`).
- CORRECTION of a tempting wrong conclusion: the Lenovo-only DMI table (`ath11k_pm_quirk_table`, core.c:931-1045) does NOT block WoWLAN on the Deck. `ath11k_core_continue_suspend_resume()` (core.c:1139-1153) returns 0 when the radio is still started, so `ath11k_core_suspend` / `suspend_late` (core.c:1254-1281) return before `actual_pm_policy` is looked at and before `ath11k_hif_power_down`. The table only decides what happens when the radio is already stopped (the no-WoWLAN case). wow.c has no reference to pm_policy.
- With WoWLAN triggers set, `wiphy_suspend` (net/wireless/sysfs.c) calls the driver's suspend op, `ath11k_wow_op_suspend` (wow.c:674). On failure it returns 1 and cfg80211 falls back to a normal suspend (`cfg80211_leave_all`).
- `ath11k_wow_op_set_wakeup` (wow.c) calls `device_set_wakeup_enable`, so the PCI wakeup flag follows the WoWLAN setting.
- `iw phy` lists WoWLAN triggers whenever the firmware has the WoW service (`ath11k_wow_init`); the list alone proves nothing.
- UNKNOWN until tested: whether the Deck OLED board keeps the chip powered and wake-wired in S3. Upstream commit text: WoWLAN suspend "works well in scenarios where WLAN power is sustained during suspend, however breaks in those where power is cut off" (https://lkml.iu.edu/hypermail/linux/kernel/2503.3/03252.html).
- Valve's kernel source was not read; only `strings` of the installed module (same 16 Lenovo entries, no module parameter for the policy).

### NetworkManager 1.58.0 (wpa_supplicant backend)
Source: https://raw.githubusercontent.com/NetworkManager/NetworkManager/1.58.0/src/core/nm-manager.c and src/core/devices/wifi/nm-device-wifi.c, read 2026-12-08.
- Default `wake-on-wlan` (0x1) = leave kernel setting alone and disconnect before sleep.
- With WoWLAN active NM skips the pre-sleep takedown ("Wake-on-LAN devices will be taken down post-suspend rather than pre-") and reconnects after resume.
- Temporary test (not run): `nmcli device modify wlan0 802-11-wireless.wake-on-wlan magic`; plan B `sudo iw phy0 wowlan enable magic-packet`.
- Persistent (not run): `nmcli connection modify <Wi-Fi profile UUID: nmcli -t -f UUID,DEVICE connection show --active> 802-11-wireless.wake-on-wlan magic` then `nmcli device reapply wlan0`. CORRECTION 2026-12-13: the value `default` does NOT switch an active setting off; undo = reconnect Wi-Fi or restart, then check `iw phy0 wowlan show`.
- `nmcli general permissions` for deck in the local session and in a user service: `settings.modify.system` = yes; over SSH = auth.
- `/usr/lib/rauc/atomic-update-keep.conf` line 20 keeps `/etc/NetworkManager/system-connections/*` across SteamOS updates. Still an /etc change (rule 6: ask first).
- `/usr/lib/systemd/system-sleep/modules-reload.sh` unloads `ath11k-pci` around sleep only if `/home/deck/.force-ath11k-reload` exists (it does not). Creating it would defeat WoWLAN.

### Suspend / power-off permissions
- logind `CanSuspend` / `CanPowerOff` / `CanReboot` = "yes" from the local session and from `systemd-run --user` (re-checked 2026-12-08 for CanSuspend); `Linger=yes`. Over SSH = "challenge". Checked in Desktop Mode only.
- Steam's own path: power key, `steamos-powerbuttond` runs `steam -ifrunning steam://shortpowerpress`, about 3 s later Steam runs `dbus-send ... org.freedesktop.login1.Manager.Suspend boolean:true` (journal: "suspend requested from client PID ... ('dbus-send') (unit user@1000.service)"). No steam:// URL for shutdown was found.
- Consequence: a remote suspend/power-off must be executed by a user service on the Deck, not by plain SSH.
- Prior art: go-hass-agent (https://github.com/joshuar/go-hass-agent) offers logind power buttons to Home Assistant over MQTT as a user service; ShadowBlip steam-powerbuttond (https://github.com/ShadowBlip/steam-powerbuttond).

### Power on from S5
- Nothing in `/proc/acpi/wakeup` is deeper than S4; WoWLAN needs running firmware. No Wi-Fi/LAN power-on.
- Community only, LCD only: BIOS "Auto boot on AC attach" (Setup Utility > Power) + smart plug (https://lemmy.world/post/4661390, https://github.com/TacticalLaptopBag/deck-switch). Not confirmed on OLED BIOS F7G0114.

### Fallback wake paths (all untested)
- Dock Ethernet: RTL8153 `0bda:8153` at USB `2-1.4`, `power/wakeup` = enabled (re-checked), MAC `<dock NIC MAC: cat /sys/class/net/enp4s0f3u1u4/address>`, interface `enp4s0f3u1u4` had NO-CARRIER on 2026-12-08. `ethtool` is not installed. Community (LCD era): works with JSAUX docks, not with Valve's dock (https://lemmy.dbzer0.com/comment/8428402).
- Bluetooth: Valve lets only controllers wake by default (SteamOS 3.6 notes via https://www.gamingonlinux.com/2024/05/steamos-36-preview-for-steam-deck-brings-numerous-big-new-features). UC Remote BLE keyboard mode is beta (https://unfoldedcircle.github.io/core-api/bt/index.html).
- Sleep drain without WoWLAN, one 61 h sample: about 0.56 % per hour. With WoWLAN: unmeasured.

### Screen switch internal <-> TV
Source: ValveSoftware/gamescope tag 3.16.30.1 (raw files read 2026-12-08); installed gamescope 3.16.30.1.
- Runtime switch = X root property on `:0`, `GAMESCOPE_DISPLAY_FORCE_INTERNAL`: read at src/steamcompmgr.cpp:7344-7346 (sets `g_bForceInternal`), atom interned at :9002; src/Backends/DRMBackend.cpp:1302 skips EXTERNAL connectors when set. Added 2022-09-07 (https://github.com/ValveSoftware/gamescope/commit/1c7a2db86d). Undocumented.
  - To panel: `DISPLAY=:0 xprop -root -f GAMESCOPE_DISPLAY_FORCE_INTERNAL 32c -set GAMESCOPE_DISPLAY_FORCE_INTERNAL 1`
  - To TV: `DISPLAY=:0 xprop -root -remove GAMESCOPE_DISPLAY_FORCE_INTERNAL`
  - State: `DISPLAY=:0 xprop -root GAMESCOPE_DISPLAY_IS_EXTERNAL GAMESCOPE_DISPLAY_FORCE_INTERNAL`
- `/usr/lib/steamos/gamescope-session` starts gamescope with `--xwayland-count 2` and `-O '*',eDP-1` (external wins by default; fixed at start).
- Not persistent (lost at session restart). Steam's client contains the atom name too; unknown whether it resets it.
- gamescopectl has no output-select command (`drm_sleep_*_screen` only blank a screen).
- Desktop Mode (Plasma 6.7.3, X11): `kscreen-doctor output.<name>.enable|disable`; names seen undocked: `eDP`, `DisplayPort-0`. Re-read names while docked before use.
- ES-DE fork: `SDL_WINDOWEVENT_SIZE_CHANGED` handled only under `__ANDROID__` (es-app/src/main.cpp:637, :1392), so no re-layout after a switch. `lib/deck_state.py` counts docked only when the external connector is connected AND enabled, so a forced panel reads handheld.

### CEC
- 2026-12-08: `steamosctl get-hdmi-cec-state` = disabled; no `/dev/cec*`; `HdmiCec2.WakeTv` = true (stored preference only); `WakeDeviceSupported` = false (needs Steam Machine EC hardware, steamos-manager v26.4.1 src/cec.rs).
- cecd 0.3.0 user service; `steamosctl hdmi-cec-make-active`; D-Bus `com.steampowered.CecDaemon1` Wake() / Standby(b).
- Earlier note (2026-05-15): dock passes CEC only partially, Philips TV unreliable. Let the Remote drive the TV.

### UC Remote side
- Custom integrations run on the Remote since firmware 1.9.0, same network as the Remote, no ports below 1024; UDP broadcast not documented (https://unfoldedcircle.github.io/core-api/integration-driver/driver-installation.html).
- Community `kennymc-c/ucr2-integration-requests` sends WoL by MAC and HTTP requests from the Remote (firmware 2.8.3+) (https://github.com/kennymc-c/ucr2-integration-requests).
- UC Home Assistant integration maps HA scripts / input_buttons to Remote buttons; HA has `wake_on_lan.send_magic_packet` (https://www.home-assistant.io/integrations/wake_on_lan).
- Addressing: avahi-daemon is not running on the Deck (no .local name) and the DHCP address changed .180 to .103 since June: use a DHCP reservation or have the bridge announce its address.

## Round 2 (2026-12-08..12): Steam layer, artwork, menu control, widgets

From a second read-only research round (5 agents) plus a design pass and two fact-checks. Fact-check corrections are folded in below each heading where they apply: Shift+Tab / Ctrl+Shift+Tab are NOT in Steam's UI code (only Ctrl+1 = STEAM_GUIDE, Ctrl+2 = STEAM_QUICK_MENU plus arrows/Enter/Escape/F-keys), and users report Ctrl+1/Ctrl+2 fail while a game runs; RetroArch's background key handling is UNKNOWN (x11_has_focus also returns true in true fullscreen); keyboard-reading RetroArch cores (MAME, MAME 2003-Plus, DOS, Amiga, C64) receive raw keys (MAME F2 = service mode).

### UC Remote UI: widgets, pages, web views, artwork rendering

#### UC Remote: widgets, artwork and web views (read 2026-12-08)

Sources (local clones, read 2026-12-08): https://github.com/unfoldedcircle/core-api (527c180: doc/ui-widgets.md, doc/entities/entity_webview.md, entity_remote.md, entity_media_player.md, entity_select.md, integration-api/UCR-integration-asyncapi.yaml, core-api/rest/UCR-core-openapi.yaml); https://github.com/unfoldedcircle/remote-ui (809d9c6: docs/webview.md, openspec/changes/web-view/design.md, src/qml/components/entities/activity/MediaComponent.qml, activity/deviceclass/Activity.qml, media_player/ImageLoader.qml, media_player/deviceclass/Streaming_box.qml, src/ui/entity/mediaPlayer.cpp, src/ui/imageDecoder.h, src/ui/mediaImageProvider.h); https://github.com/unfoldedcircle/integration-python-library (0.8.0, ucapi/webview.py, ucapi/entities.py); https://github.com/mmadalone/Madalones-Defolded-Circle-3 (f1efc86, CHANGELOG.md, docs/webview.md). Nothing below was tested on the Remote.

##### Pages and widgets
- Remote entity page defined by a driver: item types icon, text, numpad only. Applied once at first configuration, like the default button mapping. Later only simple_commands changes reach a configured entity.
- Activity page (user builds it in the web configurator): icon, text, numpad, media_player (media_player_id), sensor, select, slider, number, webview. Commands only on icon and text items; any command of an included entity.
- Widget history: media widget UI 0.49, sensor 0.63, select 0.69, slider and number 0.85, web view 0.86, page backgrounds 0.87/0.88, hold-to-repeat on remote page buttons 0.88. Installed custom UI v1.6.5 = UI 0.84.
- Grid default 4 x 6, max 8 x 12. Remote 3 screen 480 x 800.
- Page backgrounds must be user-uploaded resources; a driver cannot upload or change them.
- Runtime: attributes via entity_change (incl. select options list); definition via entity_available (ucapi 0.8.0 Entities.update(notify=True)); user overrides in options.user are kept.

##### Now-playing artwork
- Media widget (MediaComponent.qml): artwork + title + artist + progress + controls. Tap on art = play/pause, swipe = previous/next, long press = media browser. Fit by default; cropped when Settings > User interface > "Zoom media image" is on (Config.fillMediaArtwork). Under 260 px high the art takes the left third; text needs 240 px, controls 320 px.
- Media player full screen (Streaming_box.qml etc.): art 480 x 420 on Remote 3, PreserveAspectCrop, top-aligned. Profile tile: 100 x 100 fitted. Activity card on the profile page: 420 px high.
- Formats jpg and png. Preferred 420 x 420 / 100 x 100 / 60 x 60. UI downloads the URL itself: 15 s timeout, redirects, no TLS check; longer side scaled to 1024 px; over 32 MP rejected (UI 0.85+); 48 MiB memory cache. Refetch only when the media_image_url string changes, so use one URL per game.
- Recommended shape: one 8:7 canvas (for example 960 x 840 JPEG) with the cover fitted on a dark or blurred backdrop.
- Deck sources vary: ES-DE covers (sample 680 x 497), miximages 1280 x 960, marquees 600 x 240, screenshots 256 x 224; Steam librarycache header.jpg 460 x 215 (930 of 1238 apps), library_600x900.jpg (385 apps).

##### Web view entity
- Firmware 2.14.0 + UI 0.86. Engine: WPE WebKit in firmware library libucwebview.so.1, loaded at runtime; full JavaScript; touch to the page. No audio/video, WebRTC, downloads, PDF, pop-ups. Remote 3 has no pinch zoom.
- Driver must check get_supported_entity_types for "webview" before offering one; otherwise an old firmware rejects all available_entities. The driver never receives web view commands (open, reload, clear_cache, clear_data are executed by the UI).
- Options: url (http/https, 2048 chars), auth (none, basic, bearer, header; header added to every HTTP request to the origin, NOT to WebSocket handshakes), tls exception, cookies (max 20), user_agent, zoom 25..400, background_color, show_navigation, reload_interval (0 or 10..86400 s), buttons, device_api. User can override zoom, reload_interval, show_navigation, buttons, device_api.
- Widget: activity pages only, one per activity, min 3 x 3 cells, entity must be included; interactive true/false; loads when its page is shown; hardware buttons keep the activity mapping; no dialogs.
- Fullscreen: per button pass / function / key (DOM KeyboardEvent.key such as ArrowUp, Enter, Escape, MediaPlayPause). Defaults: d-pad arrows, OK Enter, BACK close, VOLUME zoom, CHANNEL page up/down, MENU ContextMenu, rest pass. HOME, POWER, VOICE fixed. Held buttons repeat keys.
- device_api: navigator.getBattery(), window.deviceHost (screen, powerSource, powerProfile; events suspend, resume{sleptMs}, screenchange), freeze/resume on document. Hidden pages: timers batched to 1 s, no painting.
- Cost (UC measurement): one open page adds about 110 to 170 MB; web process 160 to 260 MB, network process about 40 MB; heavy bundles about 2.5 s to first paint; low power mode about 10 s after last input.
- Server down: load error with reason and retry; driver can set the entity UNAVAILABLE.
- http://localhost pages load on the Remote (UC device tests use http://localhost/); drivers may listen on ports above 10000. Combination untested.

##### Custom UI fork status
- HEAD f1efc86 2026-12-08: "Unreleased" = merge of UC UI 0.88.0 into v1.6.6; brings web views, page backgrounds, slider/number widgets, hold-to-repeat. Checked by its author on a remote with firmware 2.14.0. Limits: a web view under the screensaver keeps running; idle screensaver opens over an open page.
- Screensaver themes: Matrix, Starfield, Minimal, Analog, TV Static. None shows now-playing data.

### RetroArch menu control by keyboard (1.22.2, this Deck)

#### RetroArch menu control by keyboard and by command interface - read 2026-12-08
(Not yet appended to deck-docs: this session was read-only. Append to ~/Emulation/tools/launchers/deck-docs/retroarch.md.)

Sources: RetroArch v1.22.2 source, https://github.com/libretro/RetroArch/tree/v1.22.2 (input/input_driver.c, menu/menu_driver.c, command.h, command.c, runloop.c, input/drivers/udev_input.c, input/input_keymaps.c, config.def.h, configuration.c) and master (command.h, command.c, configuration.c), all accessed 2026-12-08. Installed: flatpak org.libretro.RetroArch 1.22.2; latest upstream release is still v1.22.2 (GitHub releases API, 2026-12-08).

- Menu keyboard keys are HARD-CODED while the menu is open and menu_unified_controls is false (input_driver.c:6927-6975): Return=A (OK), Backspace=B (back), Delete=Y, /=X, Space=Start, Right Shift=Select, arrows=d-pad, PageUp=L, PageDown=R (page scroll), Home=L3, End=R3. Read from port 0, independent of input_player1_* binds. While the on-screen keyboard is shown: Left Ctrl=OK, Escape=Select.
- menu_swap_ok_cancel_buttons flips both that table and the menu's OK/Cancel (menu_driver.c:5294-5297), so Enter is always OK and Backspace always Back. Compiled default is true; this Deck has false.
- Player 1 keyboard binds also act in the menu (here: z = back, q/w = page, arrows).
- Menu toggle: hotkey RARCH_MENU_TOGGLE fires on key RELEASE (input_driver.c:5970-6003); runloop.c:5999-6020 opens the menu or, if alive with a running core, closes it. After a toggle the menu wants all input released first.
- Keyboard hotkeys fire without the pad modifier when input_enable_hotkey (keyboard) is nul and only the pad modifier is set (selective block, input_driver.c:5826-5922).
- While the pad hotkey modifier is held, menu actions are dropped (menu_driver.c:5817-5823).
- Game Focus on = keyboard hotkeys blocked except the Game Focus toggle (input_driver.c:5932-5936, 6010-6011).
- Config key names f13/f14/f15 exist (input_keymaps.c:186-188) and map to KEY_F13..KEY_F15 in rarch_key_map_linux (1337-1339).
- udev input driver: takes any ID_INPUT_KEY=1 device (udev_input.c:211-216, 3348-3358), hotplug via udev netlink monitor (4085-4088), key-down is recorded only while video_driver_has_focus() (616-621).
- Command interface (UDP and stdin share one table, command.h:441-548). Menu: MENU_TOGGLE, MENU_UP, MENU_DOWN, MENU_LEFT, MENU_RIGHT, MENU_A, MENU_B. No page scroll, Start, Select, X, Y. Each command = a one-poll press, not blocked by the hotkey modifier.
- GET_STATUS = "GET_STATUS PAUSED|PLAYING <system_id>,<basename>,crc32=<hex>" or "GET_STATUS CONTENTLESS" (command.c:1034-1072). PAUSED is RUNLOOP_FLAG_PAUSED only; the menu does not set it (runloop.c:5563-5569), so menu-open is NOT visible. No 1.22.2 command reports menu state.
- UDP binds all IPv4 interfaces in 1.22.2 (command.c:242, input_driver.c:5143-5148). network_cmd_bind_address is master-only (master configuration.c:2154, default empty = all). Master also has MENU <action> (answers with title, entries, selection), PRESS, GET_INPUT, HELP (master command.h:1217-1372).
- stdin interface: stdin_cmd_enable, refused if the input driver grabs stdin (input_driver.c:5116-5138).

This Deck (retroarch.cfg, 2026-12-08): input_menu_toggle = nul (pad btn 7, modifier btn 11), input_enable_hotkey = nul, menu_driver rgui, menu_unified_controls false, menu_swap_ok_cancel_buttons false, menu_pause_libretro true, menu_savestate_resume true, menu_scroll_delay 256, input_auto_game_focus 0, input_game_focus_toggle scroll_lock, input_player1_gun_start = enter, input_player1_gun_select = escape, config_save_on_exit false. Flatpak permissions: devices=all, /run/udev:ro, shared network.

MAD side (code read 2026-12-08):
- lib/ra_profiles.py HOTKEYS (48-55) + hotkey_lines (208-211): per-launch rail writes only _btn/_axis/_mbtn of enable_hotkey, rewind, hold_fast_forward, toggle_slowmotion, menu_toggle, exit_emulator. Bare keyboard keys are never written.
- Global bind change the MAD way: RPC retroarch.input_set (lib/madsrv/retroarch_cmds.py:246-272), refuses while RetroArch runs, calls retroarch_cfg.set_global_option (lib/retroarch_cfg.py:769-788; in place, atomic, one-time retroarch.cfg.mad-bak).
- Saved per-game overrides with input_menu_toggle = "nul" (mask a global keyboard menu key): config/Flycast/Blue Submarine No 6 - Tide and Time.cfg, config/Nestopia/Super Mario Bros. Definitive.cfg, config/Genesis Plus GX/Adventures of Batman and Robin, The (Europe).cfg. Stray config/fbneo_libretro.cfg (full copy, f1) is not loaded as an override.
- mad-emit-quit.py:100-115: uinput key hold 0.12 s, 0.5 s settle after device creation.

Recommended Remote key table for RetroArch (uinput keyboard, stateless): Menu = F13 (needs input_menu_toggle = "f13"), d-pad = arrows, OK = Enter, Back = Backspace, page = PageUp/PageDown, pause P, save F2, load F4, slot F6/F7, screenshot F8.

### Standalone emulators: menus and hotkeys reachable by a virtual keyboard

#### Standalone emulators: remote control by virtual keyboard (read-only research, 2026-12-08 to 2026-12-12)

Sources (local, read 2026-12-08..12): ~/ES-DE/custom_systems/es_systems.xml, bundled ~/esde-build/ES-DE/resources/systems/linux/es_systems.xml, ~/ES-DE/gamelists/*/gamelist.xml, emulator configs named below, ~/pcsx2x6-src (PCSX2 code base), ~/Emulation/tools/ikemen-go/external/script/debug.lua, Supermodel flatpak files/bin/Docs/README.txt and binary strings.
Web: PCSX2 master pcsx2/ImGui/ImGuiManager.cpp (2026-12-12); RPCS3 master rpcs3/Emu/RSX/Overlays/overlays.{h,cpp} and HomeMenu/overlay_home_menu*.cpp (2026-12-08), rpcs3qt/shortcut_settings.cpp and gs_frame.cpp (2026-12-12); Cemu main src/gui/wxgui/wxCemuConfig.cpp and input/HotkeySettings.cpp (2026-12-08); xemu master ui/xui/main.cc (2026-12-08); DCurrent/openbor engine/sdl/control.c and control.h (2026-12-12); lindbergh-loader docs/guide.md and docs/CONTROLS.md (2026-12-12); https://docs.mamedev.org/usingmame/defaultkeys.html (2026-12-12); https://github.com/GovanifY/pine (2026-12-12).

##### How keys arrive
- Proven: a uinput keyboard reaches a Qt game window in Game Mode (RPCS3 Alt+Esc via mad-emit-quit.py, confirmed on-device 2026-07-14).
- Window-focus readers (keys only while gamescope focuses the game window): PCSX2, pcsx2x6, RPCS3, Eden, Citron, Ryujinx, Cemu, Supermodel (InputSystem=sdl), Hypseus, Ikemen GO, OpenBOR (Wine), xemu, PPSSPP, Azahar, mGBA, melonDS, MAME, Flycast.
- Device-name readers (no focus needed; device must be named in the bindings): Dolphin hotkeys (Device = evdev/0/Unknown SindenLightgun, HotkeysRequireFocus=False, BackgroundInput=True); Lindbergh INPUT_MODE=2.
- Esc is NOT a safe universal Back: it quits Supermodel, Hypseus, MAME and Flycast; leaves fullscreen in Eden, Citron, Cemu and RPCS3; is Service/GunCon Select in pcsx2x6.

##### Coverage (visible entries, scan 2026-12-12)
PCSX2 67 | pcsx2x6 retail 6 + arcade 3 | Dolphin 65 (gc 3, wii 62) | RPCS3 11 | Cemu 12 | Eden 11 | Supermodel 20 (naomi per-game; 100 naomi games are RetroArch) | Hypseus 20 | OpenBOR 35 | Ikemen GO 22 | Lindbergh 26 tiles (13 games + 13 Test tiles). Total 298 in 12 systems.
0 games: xemu, DuckStation, PPSSPP, melonDS, Azahar, mGBA standalone, MAME standalone, Flycast standalone, Citron, Ryujinx. Model 2 not installed.

##### Per emulator (bound now / menu / verdict)
- PCSX2 v2.9.148: global [Hotkeys] = only ZoomIn/ZoomOut (PCSX2.ini:497-499); a missing key = unbound. The ImGui pause menu (Resume, Load/Save State, Screenshot, Change Disc, Settings, Close Game) is keyboard-navigable: arrows, Return/Space, Escape closes. Verdict: full menu control AFTER binding OpenPauseMenu etc. via MAD pcsx2hk. PINE (local socket $XDG_RUNTIME_DIR/pcsx2.sock, slot 28011: save/load slot, title, status) is off (EnablePINE=false).
- pcsx2x6 (both inis :521-543): F1 save, F3 load, F2/Shift+F2 slot, Space pause, Tab turbo, Period hold turbo, F8 screenshot, OpenPauseMenu X+Z, ShutdownVM Esc+Return. Keyboard keys double as Sinden gun/JVS inputs. Verdict: full menu control. MAD: x6a_hk/x6r_hk.
- Dolphin: no menu; F1-F8 load / Shift+F1-F8 save / F9 screenshot bound to the Sinden device only; pause/stop/reset are pad chords. MAD dolphin_hk is pad-only. Verdict: hotkeys only after bindings that name the remote's device.
- RPCS3 v0.0.43-20415: F10 Home menu (pad-only navigation), Ctrl+P pause, Ctrl+S savestate (kill + restart), Ctrl+Alt+1..4 load slot (reboot), F12 screenshot, Alt+Esc stop, Ctrl+R restart, Esc exit fullscreen. Verdict: hotkeys only. No MAD editor.
- Cemu 2.6: no <Hotkeys> in settings.xml; main-branch defaults Esc exit fullscreen, F11/Alt+Enter fullscreen, F12 screenshot; fast-forward/exit unbound; no pause, no save states. Verdict: hotkeys only (minimal).
- Eden/Citron: F4 pause, F5 stop, F6 restart, Ctrl+P screenshot, F10 docked, Ctrl+U frame limit, Ctrl+M mute, Esc exit fullscreen, Ctrl+Q exit; Eden also Ctrl+Z turbo. No save states. Verdict: hotkeys only. MAD: eden_hk/citron_hk.
- Ryujinx: F1 VSync, F2 mute, F4 UI, F5 pause, F8 screenshot. Verdict: hotkeys only. MAD: ryujinx_hk.
- Supermodel (defaults, no InputUI overrides): Esc exit, Alt+P pause, Alt+R reset, F5 save, F7 load, F6 slot, Alt+S screenshot, Alt+T frame limit, Alt+N clear NVRAM; ini KEY_F1 = Test A. ~/.supermodel/Saves missing. Verdict: hotkeys only.
- Hypseus (hypinput.ini): Esc/q quit, p pause, F12 screenshot, 0 reset, F2 test. Verdict: hotkeys only.
- OpenBOR (Proton): own menus incl. quit; P1 default keyboard = arrows, A/S/Z/X, D jump, F special, Return start, F12 screenshot, Esc. Verdict: full menu control (untested under Wine).
- Ikemen GO: EscOpensMenu=1; P1 keys arrows + z/x/c/a/s/d + Return; menu next Down/Right, previous Up/Left, accept a..z/s; F9 load, F10 save, Pause key, F12 screenshot; DEBUG keys live (AllowDebugKeys=1): F1-F5, Space, Ctrl combos. Verdict: full menu control.
- Lindbergh: no menu, pause or documented hotkeys. Verdict: nothing.
- 0-game emulators: xemu (F1/F2 ImGui menus, keyboard nav), DuckStation (Esc pause menu, F2/F8 save/load), PPSSPP (Esc pause menu, F2/F3 save/load), MAME (Tab menu, arrows, Enter, Esc; pause/save/load are pad-only in default.cfg), Flycast (Tab menu, F1/F2 states; keyboard movement in its menu unchecked), Azahar/mGBA/melonDS (hotkeys only).

### Now-playing artwork sources and card composition

#### Now-playing artwork: ES-DE media, Steam art, card composition (recorded 2026-12-12)

Measured read-only 2026-12-08 to 2026-12-12.

**Sources:**
- ES-DE fork ~/esde-build/ES-DE @ d848526b8 (es-app/src/FileData.cpp, FileData.h, SystemData.cpp, es-core/src/utils/FileSystemUtil.cpp)
- ~/ES-DE/settings/es_settings.xml
- launchers lib/es_gamelist.py @ ea2f7c0
- Steam client files on this Deck
- remote-ui v0.84.0 raw files from raw.githubusercontent.com/unfoldedcircle/remote-ui/v0.84.0/ (Streaming_box.qml, ImageLoader.qml, MediaComponent.qml, MediaBrowser.qml, resources/icons/icon-mapping.json)
- custom UI clone f1efc86
- ucapi-py 0.8.0 (5ffb556)
- unfoldedcircle/core-api docs (entity_media_player.md, entity_remote.md, entity_webview.md)
- https://github.com/boppreh/steamgrid README (accessed 2026-12-12)
- Kodi fork v1.21.2-patched @ 75fe38a

##### ES-DE media
- **Location.** MediaDirectory = /run/media/deck/1tbDeck/downloaded_media (SD card, es_settings.xml:141). ~/ES-DE/downloaded_media is a symlink to it.
- **Lookup rule** (FileData.cpp:340-360):
  - path = <media>/<system>/<type><subfolders>/<name>, using the first of .png, .jpg, .webp that exists (FileData.h:161);
  - name = getStem(ROM path): the last extension is removed, but a directory keeps its whole name (FileSystemUtil.cpp:613-630), so ace.daphne uses ace.daphne.png;
  - subfolders = the ROM's parent path minus the start path. The start path is ~/ROMs/<system>, unresolved (SystemData.cpp:978-989, 1138).
- **Path forms differ.** ES-DE logs use /home/deck/ROMs/...; RetroArch's history uses /run/media/deck/1tbDeck/ROMs/... Canonicalize both sides.
- **What the TV shows.** The general image chain is miximages, screenshots, titlescreens, covers (FileData.cpp:362-382). pixel-es-de uses it for md_image (theme.xml:208, 364).
- **MAD's helper differs.** lib/es_gamelist.media_for (253-289) is not the ES-DE rule: no subfolders, Path.stem strips a directory's extension, and a sorted glob prefers .jpg. Verified: daphne 'ace' gives covers/ace.jpg, while ES-DE shows ace.daphne.png (a different image). Its gamelist parsers are lru_cache'd for the process lifetime (36, 71, 114, 154).
- **Coverage** over 5,633 visible gamelist entries: cover 98 percent, miximage 98 percent, screenshot 99 percent, any image 99.6 percent.
  - No art: 9 of 26 lindbergh games and the MAD tool entries.
  - mugen has mix images only; snesh has 24 of 72 covers.
- **Sizes.**
  - Covers: about 588x680 PNG, about 590 KB. Landscape on snes, n64, segacd and gameandwatch; square on dreamcast, pcenginecd and amigacd32.
  - Miximages: 1280x960 PNG.
  - Screenshots: about 304x224.
- **Bad files.** 36 media files have the wrong extension for their content and 1 is empty: decode by content.
- **Speed.** A cold header scan of about 51,000 media files on the SD card took 4.5 minutes, so resolve per game and never scan at startup.

##### Steam art (local, no network)
- **librarycache** is ~/.local/share/Steam/appcache/librarycache/<appid>/, in one of two layouts:
  - flat: library_600x900.jpg, header.jpg, library_hero.jpg, logo.png;
  - <sha1>/ subfolders: library_capsule.jpg, library_header.jpg, library_hero.jpg, logo.png.
- **Index.** librarycache/assetcache.vdf (binary VDF, cache_version 2, undocumented) maps each appid to its files: 0f portrait, 1f hero, 2f logo, 3f header, 4f icon (<sha1>.jpg), 5f hero blur.
- **Sizes on the Deck.** Portrait 300x450, header 460x215, hero 1920x620, logo 640x360 PNG, icon 32x32.
- **Coverage.** All 103 installed games have portrait, header and hero; 100 have a logo. For owned but uninstalled games, only 481 of the 1,423 cached apps have a portrait.
- **Custom art** is in userdata/<id>/config/grid:
  - <id>p: portrait, 600x900;
  - <id>: wide, 920x430;
  - <id>_hero, <id>_logo, <id>_icon;
  - <id>.json: logo position.
  - 45 of these files have the wrong extension.
- **Shortcuts.** They have no librarycache art. Grid art is named by the unsigned 32-bit appid from shortcuts.vdf. steam://rungameid = (appid << 32) | 0x02000000, and the reaper's 'SteamLaunch AppId=' shows the 32-bit id. 97 of 98 shortcuts have a portrait.

##### Remote UI rendering (code)
- **Screen.** The Remote 3 screen is 480x800 (entity_remote.md:305).
- **Now-playing box.** On the Remote 3 the artwork box is width x (width - 60), cropped to fill and top-aligned for receiver, set_top_box, speaker and streaming_box. The tv class and the activity media widget fit the whole image (v0.84.0 Streaming_box.qml:279, ImageLoader.qml:61-62, MediaComponent.qml:107-108).
- **Browser.** Rows are 60x60, fitted. The coverflow (root page only) and the 260x260 header crop to squares. Thumbnails pass through decodeURIComponent.
- **Downloads** (custom UI mediaPlayer.cpp):
  - 15 s timeout, 3 tries, then the image is cleared;
  - the URL is logged on failure;
  - a new download only happens when the URL text changes (line 1006);
  - browse thumbnails (QML) have no transfer timeout.
- **Browse preview.** Since custom UI v1.4.9 the browse thumbnail is shown on the player after a browse launch and kept over an empty URL.
- **ucapi 0.8.0.** It does not drop unchanged attributes (entities.py:104-125). Browse thumbnails are limited to 32,768 characters (media_player.py:603).
- **Icons.** icon://uc: names in v0.84.0 include gamepad, joystick, game-console-handheld, steam and folder.
- **Page backgrounds** must be uploaded resources only (entity_remote.md:301-310), so they cannot show live art.

##### Composition without Pillow (measured 2026-12-08)
- **Packages.** All in the SteamOS image (install date 1986-04-28 is the image epoch): python-gobject 3.56.3, GdkPixbuf 2.44.7, python-cairo 1.29.0, Pango 1.58, librsvg 2.62.3. No Pillow, no numpy.
- **Sandbox.** GdkPixbuf decodes through glycin 2.1.5, in a sandboxed glycin-image-rs process (bwrap --unshare-all --seccomp). bwrap is not setuid, so the bridge's unit must allow user namespaces.
- **Timings.**
  - decode: 6-40 ms, up to 150 ms for large PNGs;
  - compose a card and save it as JPEG: 14-41 ms;
  - cairo/Pango no-art card: 25-80 ms;
  - blur by shrink-and-grow: 3-10 ms;
  - the GIL is released while scaling.
- **Transparency gotcha.** Images with transparency must be flattened before scale() into an opaque pixbuf; otherwise GdkPixbuf logs a CRITICAL and produces no output.
- **Sizes.**
  - 480x420 at quality 82: 46-71 KB;
  - 480x480 at quality 80: 46-75 KB; as base64 that is 63k-103k characters, too big for browse thumbnails;
  - 200x200 at quality 75: 10-16 KB.

##### Kodi fork rules for media_image_url (STYLE_GUIDE 8.2-8.3; patches 36, 38, 39, 43, 50)
- Leave it out on a temporary failure; send '' only when nothing is playing.
- Decide what changed by which item is playing, not by whether art was found.
- Read the image bytes to know the type.
- Clear the art in every no-player path, not only on stop.
- Use one retry task per item with backoff, outside any lock.
- Changed art needs a new URL.

### Steam layer: running game, ids, launch, quit, menus

#### Steam layer for MAD Remote (read 2026-12-12)

Deck state when read: Desktop Mode, Steam client 1794536281 (steamdeck_stable), SteamOS 3.9.5 build 20261023.100, Decky Loader v3.3.1. No gamescope was running, so the focus atoms were NOT re-read. For those, see the gamescope-focus.md recordings (2026-10-29/30).

##### Running game: process, scope, ids
Sources: ~/.local/share/Steam/logs/gameprocess_log.txt (entries 2026-11-21 to 12-06), `journalctl --user`, `strings` of ~/.local/share/Steam/steamrt64/{reaper,steam-launch-wrapper}. All read 2026-12-12.
- Launch line today: `.../steamrt64/steam-launch-wrapper --oom-score-adjust 900 -- .../steamrt64/reaper SteamLaunch AppId=<id> -- <command>`. steamrt64/reaper is byte-identical to ubuntu12_32/reaper.
- AppId is the Steam appid, or the 32-bit shortcut appid (ES-DE = 4278202385). Steam's log and its JavaScript use the 64-bit gameid for shortcuts: (appid32 << 32) | 0x02000000 (ES-DE = 18374739329277755392). All 98 shortcuts here have the top bit set.
- steam-launch-wrapper 0.20240918.0 creates one systemd USER scope per launch, named `app-steam-app<AppId>-<n>.scope` (journal: "Started app-steam-app4278202385-17965.scope."). Valve does not document this.
- The reaper imports only fork, wait, prctl and execvp, so it kills nothing. The Steam client tracks every PID ("AppID ... adding PID N as a tracked process").
- MAD code to reuse:
  - lib/steam_shortcuts.py: shortcuts.vdf parser, rungameid algebra, library_roots.
  - lib/proc_guard.py: steam_app_running().
  - steam-fetch-media.py: libcache_asset (flat and hashed layouts), grid_art, local_cover.

##### Library and artwork (scan 2026-12-12)
- 118 appmanifests in the internal library. 14 are tools (Proton 7-11, Experimental, Hotfix, Steam Linux Runtime 1-4, BattlEye and EAC runtimes, Steamworks Common Redistributables), which leaves 104 games.
- libraryfolders.vdf has 7 entries:
  - Not mounted: Data, SD, Games01, Games02 (42 apps listed between them).
  - Mounted but empty: Steamdeck/SteamLibrary (USB drive sda1, the folder does not exist) and 1tbDeck (SD card; steamapps holds only 'workshop').
- Steam art lives in appcache/librarycache/<appid>/ in one of two layouts:
  - flat: library_600x900.jpg (300x450), header.jpg (460x215), library_hero.jpg, logo.png;
  - hashed: <sha1>/library_capsule.jpg, library_header.jpg and so on.
  - All 104 games have a portrait: 87 flat, 17 hashed.
- Custom art: userdata/<user>/config/grid/<appid32>p.png (portrait), <appid32>.png (wide), _hero, _logo, _icon. Grid files with 64-bit names are legacy symlinks.
- ES-DE's steam system is curated: 74 Steam and 14 shortcut .sh files, made by steam-collection-gen.py.

##### Launching from a user service
Sources: /usr/bin/steam (steam-jupiter), /usr/lib/steam/bin_steam.sh, `strings` of steam-runtime-steam-remote, /usr/lib/systemd/user/steamos-powerbuttond.service, ~/.local/share/Steam/steamui/sp.js (file dated 2026-11-11). Read 2026-12-12.
- /usr/bin/steam forwards to a running Steam through ~/.steam/steam.pipe (steam-runtime-steam-remote). If Steam is not running, it STARTS Steam. Never call it from a service.
- Valve's power-button daemon is a USER service and runs `~/.steam/root/ubuntu12_32/steam -ifrunning steam://shortpowerpress`. Use the same -ifrunning form for `steam://rungameid/<id>`.
- Steam's UI switches the Game Mode screen to the game's page for launches started elsewhere. GameActions wraps each LaunchApp action; its OnGameActionStart calls MaybeNavigateToDetails, which calls Navigator.App(appid). Tools are skipped, and so are windows already on that page.
- Relaunching a running AppId gives 'Game already running' (gamescope-focus.md, 2026-10-30).
- The Play-button multi-game dialog only counts app_type Game (1). Shortcuts such as ES-DE (1073741824) do not count, and the dialog is not in the URL launch path.

##### Quit, menus and keyboard in Steam's UI (sp.js, client 1794536281)
- Steam's 'Exit game?' dialog ('Unsaved game data may be lost.') calls `SteamClient.Apps.TerminateApp(gameid, false)`. The same call aborts a launch and handles 'close other games and launch'.
- Gamepad UI keyboard map (KEYBOARD_SIMULATOR, module 71141):
  - Enter = A, Escape = B, arrows = d-pad.
  - F1 = Steam menu, F2 = Quick Access.
  - F3 and Backspace = SECONDARY, F4 = OPTIONS.
  - F6/F7 = L1/R1 (with Shift: triggers; with Ctrl: stick clicks).
  - F8 = SELECT, F9 = START.
  - Ctrl+1 to Ctrl+0 are alternative keys. Alt combos and keys typed in text fields are ignored.
- In-game hotkeys: Main Menu = Shift+Tab, Quick Access = Ctrl+Shift+Tab, changed in Settings > In Game. First shipped in the Steam Deck beta of June 2025. Sources (read 2026-12-12): https://www.gamingonlinux.com/2025/06/steam-deck-steamos-will-now-stop-bugging-you-to-install-updates-multiple-times/ and https://steamdeckhq.com/news/steam-deck-client-and-beta-get-new-updates/
  - The setting keys are gamescope_guide_hotkey and gamescope_qam_hotkey.
  - gamescope 3.16.30.1 has no hotkey code, so Steam itself handles them.
- steam:// handlers registered in JS: open/about, open/addnonsteamgame, open/changeemail, open/friends, open/musicplayer, open/systeminfo, checkforupdates. There are none for menus or for exiting a game.

##### Steam JavaScript API (community typings)
Source: https://github.com/SteamDeckHomebrew/decky-frontend-lib, files src/globals/steam-client/App.ts, src/modules/Router.ts and src/globals/stores/steamuistore/{index,menu}.ts (read 2026-12-12).
- TerminateApp(appId: string, param1: boolean).
- RunGame(appId: string, launchOptions: string, param2: number, launchSource), described as 'Focuses the game if already launched'. SDH-QuickLaunch calls RunGame(gameid, "", -1, 100).
- ELaunchSource: 100 _2ftLibraryDetails, 200 _10ft, 400 SteamURL_Launch.
- SteamAppOverview fields: appid, display_name, gameid, app_type. SteamUIStore has RunningApps and MainRunningApp.
- Menus and navigation, with win = SteamUIStore.GetFocusedWindowInstance():
  - win.Navigate(path), win.NavigateBack();
  - win.MenuStore.OpenMainMenu(), OpenQuickAccessMenu(tab), OpenSideMenu(n), CloseSideMenus();
  - SteamUIStore.OpenPowerMenu().
- Enums: SideMenu None 0, Main 1, QuickAccess 2. QuickAccessTab Notifications 0, Friends 3, Settings 4, Perf 5, Decky 999.
- PauseGames 1.0.3 patches TerminateApp so a paused app gets SIGCONT first (dist/index.js, resumeApp and beforePatch).

##### CEF debugger (Chrome DevTools Protocol)
- Steam's debugger listens on 127.0.0.1:8080 (steamwebhelper). Its target 'SharedJSContext' is https://steamloopback.host/index.html. The flag file is ~/.steam/steam/.cef-enable-remote-debugging.
- *:8081 is steam-web-debug-portforward.socket, which forwards to 127.0.0.1:8080 through systemd-socket-proxyd (system unit, enabled).
- Decky's injector reads http://localhost:8080/json, matches the titles SharedJSContext, 'Steam Shared Context presented by Valve(TM)', Steam and SP, and uses Runtime.evaluate. Source: decky-loader backend/decky_loader/injector.py (read 2026-12-12).

##### Decky plugins
Sources: https://github.com/SteamDeckHomebrew/wiki (plugin-dev/backend-frontend-communication.md, env-vars.md, getting-started.md, user-guide/plugin-safety.md) and decky-loader backend/decky_loader/plugin/sandboxed_plugin.py (read 2026-12-12).
- Decky runs as root from /etc/systemd/system/plugin_loader.service and listens on 127.0.0.1:1337.
- A plugin backend runs as deck unless plugin.json flags include "root". Decky sets HOME, USER and DECKY_*, but not XDG_RUNTIME_DIR (use /run/user/1000). _main() runs as an asyncio task.
- Frontend to backend: call() / callable() with JSON. Backend to frontend: `await emit(event, ...)` plus addEventListener. @decky/api also has fetchNoCors and toaster.
- Install outside the store: Decky Settings > Developer > Install Plugin from ZIP/URL. Decky does not support this. ~/homebrew/plugins is root-owned. There is no node or pnpm on the Deck.
- Prior art: RetroDECKY (https://github.com/Teppichseite/RetroDECKY, GPL-3.0).
  - Its backend runs http.server on localhost:47842 (/api/game-event, no auth), and ES-DE hooks POST to it.
  - Its frontend sends keys with SteamClient.Input.ControllerKeyboardSetKeyState.

##### RetroArch keys vs Steam keys (cross-check)
- RetroArch's udev driver reads every keyboard. Its keyboard binds include F2 save, F3 FPS, F4 load, F9 mute, Escape/Enter for P1 gun select/start, and arrows for the P1 d-pad (retroarch.cfg).
- Keyboard hotkeys are not blocked by the joypad-only input_enable_hotkey_btn. Source: RetroArch v1.22.2 input/input_driver.c (read 2026-12-12).

### Steam-on-Deck prior art (checked 2026-12-12, code read, nothing installed)

- Nothing existing does the whole job; the only UC integration for SteamOS (blackgold9/htpc-steam, MIT) is idle since 2026-09-29, never run on a Deck, root agent with no auth by default.
- Piston (White-Goblin/piston, BSD-3-Clause): reference for in-Steam calls SteamClient.Apps.RunGame(id,'',-1,100), SteamClient.Apps.TerminateApp(id,false), Navigation.OpenMainMenu / OpenQuickAccessMenu, System.SuspendPC / ShutdownPC, running and installed apps; art = grid art then librarycache.
- Couchside (emerytech/couchside, agent MIT): measured QAM = Guide then A; quit = SIGTERM to the reaper's process group (reaper pid alone did not stop the game); art in flat, nested and hashed librarycache layouts. Heavy root install.
- Boiler Room (rappo/boiler-room, MIT): no auth at all; HA media browser model. steamos-ha-decky (MIT): Steam's graceful power calls and on-screen pairing code.
- Screen switch: Dock Display (Kernien/dock-display, BSD-3, root): write off/detect to /sys/class/drm/<ext>/status + 'gamescopectl backend_set_dirty'. AV Switcher's 'gamescopectl drm_preferred_output' does NOT exist in gamescope 3.16.30.1 (strings check 2026-12-12).
- Risk: a report of a Deck going back to sleep ~2 s after a network wake when suspended outside Steam's path; test both sleep paths.

## Round 3 (2026-12-12): Bluetooth wake and Bluetooth keys from the Remote

Read-only research (3 agents + Fable synthesis). Verdict: Bluetooth wake is a TEST candidate (rank 2 after the power button), not a promise; Bluetooth keys are rejected as a control path (wake only). Key corrections: the SteamOS 'controllers only' category rule is inert on this build (no /etc/bluetooth/wake-policy.conf); in BLE the wake comes from the Remote's advertising, not a key press, so it may fire on every Remote wake.

### Synthesis

#### Bluetooth wake from the UC Remote 3: synthesis (2026-12-12, read-only, NOTHING paired or tested live)

Append to /home/deck/Emulation/tools/launchers/deck-docs/uc-remote3-esde-integration.md.

##### Re-verified on the Deck today (SteamOS 3.9.5 build 20261023.100, kernel 7.2.7-valve2-2-neptune-72, bluez 5.87-2.4, mem_sleep = deep)
- Steam toggle exists: ~/.local/share/Steam/steamui/sp.js renders `#Settings_Bluetooth_AllowWake` only when `wake_allowed_supported`, and calls `SetWakeAllowed({device, allowed})`. Strings: "Allow this device to wake %1$s" / "Allow this to wake your device". steamui.so has `CBluetoothManager_SetWakeAllowed_Request`, `WakeAllowed`, "Error: WakeAllowed not supported for device:%s".
- /etc/bluetooth holds only input.conf, main.conf, network.conf. No wake-policy.conf, so Valve's wake-policy plugin is inert (journal: `wake_policy_probe() Unable to load key file`, 2026-12-03 09:02 and 2026-12-08 20:48).
- main.conf: `ScanIntervalSuspend=2240`, `ScanWindowSuspend=224` (140 ms every 1.4 s), `KernelExperimental = 15c0a148-...` (LL privacy), `FastConnectable = true`.
- 12 known devices, all classic (AddressType public): 9 pads with WakeAllowed=true; phone, Google TV and Samsung TV have no WakeAllowed property. The Remote is not paired. No BLE device has ever been wake-allowed here.
- No Bluetooth wake on record: `Controller resume with wake event 0x0` on 2026-12-03 14:06, 12-06 03:25, 12-12 19:54; wakeup source `QCOM2066:00` active/event/wakeup counts all 0. Diagnostic for tests: 0x2 = woken by a Bluetooth device.
- `Opcode 0x0c05 failed: -12` + `Failed to set event filter` for one Wii Remote (seen 2026-12-08 22:47 in today's journal; earlier reports cite 2026-12-03 too). Classic filter table full; LE uses a separate accept list.
- logind: HandleSuspendKey=suspend, HandlePowerKey=ignore. /usr/lib/udev/hwdb.d/70-steamos-power-button.hwdb tags ANY input device with KEY_POWER, KEY_F16 or SW_LID as STEAMOS_POWER_BUTTON.
- MAD: quit-combo-watcher.py always watches joypad AND mouse nodes; keyboards only if the combo has a code below 0x100. controller-policy.local.toml: lindbergh and collection Pew-Pew-Pew!!! = [106, 108] (Right+Down), lindbergh-vf5 = [274] (BTN_MIDDLE), hold_sec 2.0.

##### Remote side (UC core-api clone, doc/bt, clone dated 2026-12-01)
- Default suspend: disable advertisements + controller sleep; default wakeup: RESTART. Other modes only via REST PATCH /api/cfg/bt. PUT /api/system/bt?power_mode exists (experimental).
- Profiles: default = keyboard + mouse, POWER_TOGGLE KEY_POWER, POWER_OFF SYSTEM_SLEEP, POWER_ON SYSTEM_WAKE_UP. "Apple TV HD & 4K" = keyboard only (mouse false), system command SYSTEM_WAKE_UP only, but SETTINGS_MENU = CONSUMER_POWER.
- One connection by default; no key repeat or hold; US layout; entity UNAVAILABLE when not connected; pairing not in backups; doc still says beta.
- Advertising type on reconnect: not documented (no 'directed' anywhere in doc/bt).
- Integrations cannot use Bluetooth (UC, feature-and-bug-tracker issue 543, per earlier report).

##### Conclusions
- Bluetooth wake was NOT in the plan; it is now a phase 0 test, not a plan item.
- The wake trigger is the Remote's advertising, not a key. Outcomes: A no wake; B wakes on every Remote wake (and maybe bounces after Off); C on-demand only. C is least likely without gating the Remote's Bluetooth.
- Unresolved conflict: kernel logic (undirected advertising from a wake-allowed bonded device should wake) versus Steam-Deck-Waker author (only high-duty directed advertising woke his Deck; WakeAllowed reset at reboot). Neither confirmed on this unit.
- Verdict: Bluetooth for wake only, never control. Mouse-less profile before pairing. Only SYSTEM_WAKE_UP is ever sent. Bluetooth step last in the On sequence.
- First test needs no pairing: sleep the Deck, wake it with an already paired DualSense, expect wake event 0x2.

### Remote side (UC BLE HID peripheral)

#### UC Remote 3 Bluetooth HID peripheral: details for a Deck wake (researched 2026-12-12, read-only)

Sources: local clone refs/uc-core-api (HEAD 527c180, 2026-12-01) doc/bt/*, core-api/rest/UCR-core-openapi.yaml, core-api/websocket/UCR-core-asyncapi.yaml; https://unfoldedcircle.github.io/core-api/bt/index.html (2026-12-12); https://github.com/unfoldedcircle/feature-and-bug-tracker issues 65, 543, 550, 556, 606, 667 (GitHub API, 2026-12-12); https://unfolded.community topics 2154, 2571, 5827, 3431 (2026-12-12).

- Status: docs still say "currently a beta feature released in the v1.8.0 beta firmware"; doc/bt unchanged since 2025-08-29. Roadmap issue #65 closed "completed" 2026-12-09 without comment. Status on firmware 2.14.0 not confirmed.
- Enable/pair: Bluetooth switch on the Remote (Settings > Wifi & Bluetooth). Web configurator: Entities > Bluetooth > add (or POST /api/remotes kind BT, bt.dev_profile_id). Pairing mode per entity (PUT /api/remotes/{id}/bt/pairing?enabled=, no timeout). Only passkey-entry bonding: host shows a passkey, typed in on the Remote side (web configurator; the on-device UI has no pairing screen). Preview flag "Just Works" exists and lowers security. Forget: DELETE /api/remotes/{id}/bt/pairing.
- Hosts: 1 BLE connection by default; more via preview flag "Multiple Bluetooth LE connections" + peripheral_connections in /api/cfg/bt (not reliable with all hosts). BLE only, no classic Bluetooth keyboard.
- Entity: internal integration uc_bt.main, ordinary remote entity. Simple command names from the device profile (default.json: 158 keyboard, 158 consumer, 3 system). Default button mapping: CURSOR_* = arrows, CURSOR_ENTER = KEY_RETURN, BACK = CONSUMER_AC_BACK, POWER_ON = SYSTEM_WAKE_UP, POWER_OFF = SYSTEM_SLEEP, POWER_TOGGLE = KEY_POWER. Custom profiles: POST /api/resources/BtDeviceProfile (max 64 KB).
- Commands: remote.send_cmd {command}: KEY_*/KEYPAD_*/CONSUMER_*/SYSTEM_* names, up to 6 keys with '+', modifiers LSHIFT LALT LCTRL LGUI RSHIFT RALT RCTRL RGUI (e.g. LCTRL+KEY_1), MOUSE_BTN_1..3, MOUSE_X_#, MOUSE_Y_#, MOUSE_WHEEL_#, hex 0xNN (keyboard) / 0xNNNN (consumer), short ASCII text. remote.send_key {key, gui}. repeat/delay/hold ignored. REST: PUT /api/entities/<id>/command.
- System control usages (generic desktop page): SYSTEM_POWER_DOWN 0x81, SYSTEM_SLEEP 0x82, SYSTEM_WAKE_UP 0x83, menu/d-pad 0x84-0x93. Also KEY_POWER (0x66) and CONSUMER_POWER (0x0030).
- Integrations: "BT cannot be used by integrations" (zehnm, issue #543, 2025-07-29). Integration-API has no Bluetooth message. Only activities, button maps, UI pages and the Core REST/WS API can send BT keys.
- Remote standby: default suspend actions = disable advertisements + controller sleep; default wakeup = RESTART. Host must reconnect after every Remote wake. Other modes only via REST PATCH /api/cfg/bt {suspend_actions, wakeup_actions} with NONE, DISCONNECT, RESTART, SLEEP, ENABLE, ENABLE_ADVERTISEMENTS (doc/bt/suspend_behaviour.md; fields not in the published CfgBt schema). Restart needed after a cfg change. PUT /api/system/bt?power_mode=On|Off|Sleep exists.
- Timing (UC, 2024-06-17, awake hosts): about 2 s from Remote wake to connected and ready (100-200 ms wake, 600 ms firmware load, 300 ms buffer, 350 ms security manager + advertising, 100-300 ms central connects). The central (host) always initiates the connection.
- Advertising type on reconnect (directed, duty, duration): NOT documented. Stack is BTstack (hog_keyboard.c in logs). One user: the Remote shows up in host scan lists on every Remote wake (issue #550).
- Power-on by Bluetooth per UC: LG TV and Samsung M7 cannot be powered on; Apple TV wakes on any CONSUMER_ key and SYSTEM_WAKE_UP; Android TV / Chromecast / onn wake on SYSTEM_WAKE_UP or KEY_POWER. HTPC user: works "except wake up from it's sleep mode" (forum t/2154 post 9). No Steam Deck or Linux wake report found.
- Limits: no native key repeat; US layout only; entity state only UNAVAILABLE/UNKNOWN; pairing not in backups; open bugs #667, #606, #556 (link dead after long Remote sleep, re-pair needed; reconnect pop-ups).
- Activity readiness check (core API 0.52+, UI 0.88): reason BT_NOT_CONNECTED for steps on a BT remote; UI text "Bluetooth not connected".
- Implication for the Deck (reasoning, untested): a key cannot reach a sleeping Deck before the Deck connects, so a wake would come from the Remote's advertising hitting the Deck's suspended scan; the Remote advertises on every Remote wake by default, so spurious Deck wakes are possible. Test both before adopting.
- State on 2026-12-12: Remote not paired with the Deck (bluetoothctl devices: 11 devices, no Remote); no record of the user using the Remote's Bluetooth.

### Deck side (BlueZ WakeAllowed, Steam toggle, suspend scan)

#### Bluetooth wake of the Deck OLED from S3, and the UC Remote as a BLE keyboard (researched 2026-12-12, read-only, NOTHING tested live)

State: SteamOS 3.9.5 (20261023.100), kernel 7.2.7-valve2-2-neptune-72, bluez 5.87-2.4, steamos-manager 26.4.1-2, Steam client 1792618285. Bluetooth = QCA2066 on UART (hci_uart_qca, ACPI QCOM2066, /sys/devices/platform/AMDI0020:04/.../serial0/serial0-0).

##### Who decides which device may wake
- BlueZ `org.bluez.Device1.WakeAllowed` (doc/org.bluez.Device.rst, tag 5.87; `bluetoothctl wake <dev> on|off`). The property exists only for devices with an HID profile: profiles/input/hog.c:153 (BLE HoG) and profiles/input/device.c:1562 (classic) call `device_set_wake_support(true)`. Default once bonded = true (src/device.c:1623-1647). Stored in /var/lib/bluetooth/<adapter>/<dev>/info as `[General] WakeAllowed` (src/device.c:581-585, 4487-4490).
- Steam: Settings, Bluetooth toggle "Allow this device to wake %1$s" (`#Settings_Bluetooth_AllowWake`), shown only if `wake_allowed_supported`; calls `BluetoothManager.SetWakeAllowed#1`, handled by `CSystemBluetoothControllerLinux` in steamui.so, which sets the BlueZ property. No automatic reset found in steamui/sp.js.
- Valve's category policy = bluetoothd plugin `wake-policy` (Valve patches 0019/0020 in the bluez source package, https://steamdeck-packages.steamos.cloud/archlinux-mirror/sources/holo-3.9/bluez-5.87-2.4.src.tar.gz, upstream RFC by F. Danis 2024-04-26). It reads `/etc/bluetooth/wake-policy.conf` `[WakeAllowed]` with one key per classic major class (true, false or a list of minor classes). ON THIS DECK THE FILE IS NOT SHIPPED, so the plugin is a no-op; journal at each bluetoothd start: `plugins/wake-policy.c:wake_policy_probe() Unable to load key file from /etc/bluetooth/wake-policy.conf`.
- Even when active the plugin: (a) skips devices whose WakeAllowed is already stored, (b) judges by classic Class of Device only; BLE devices have class 0 and always pass, (c) with patch 0020 allows the whole Peripheral class, keyboards included.
- SteamOS 3.6 preview notes (https://www.gamingonlinux.com/2024/05/steamos-36-preview-for-steam-deck-brings-numerous-big-new-features, 2026-12-12): "Added mechanism to configure which Bluetooth device categories are allowed to wake the system from suspend"; "By default, controllers are the only devices that can wake the system from sleep".

##### Kernel mechanism (upstream v7.2 sources, checked against the running modules with objdump)
- `hdev->wakeup` = `hci_uart_wakeup`, always true (drivers/bluetooth/hci_serdev.c:235-241, 356-357). `qca_wakeup` is not installed because the serdev controller's parent is not wakeup-capable (hci_qca.c:2040-2041). So `/sys/.../serial0/power/wakeup = disabled` does NOT mean Bluetooth wake is off.
- `hci_suspend_sync` (net/bluetooth/hci_sync.c:6387-6449): disconnect everything, then classic event filters for wake-flagged devices (6313-6346, HCI Set Event Filter 0x0c05 + page scan), then LE passive scan.
- LE: only devices with HCI_CONN_FLAG_REMOTE_WAKEUP stay in the accept list during suspend (2562-2568); scan uses accept-list policy (3192-3210) and the suspend window/interval (3226-3228). The advertising report is the wake event (hci_event.c hci_store_wake_reason).
- Valve's main.conf: `ScanIntervalSuspend=2240`, `ScanWindowSuspend=224` = 140 ms window every 1400 ms. Also `KernelExperimental = 15c0a148-...` (LL privacy), `FastConnectable = true`.
- mgmt Set Device Flags creates the LE connection parameters entry if missing (mgmt.c:5301-5314), so the wake flag is accepted for LE.
- bluetoothd logs `Controller resume with wake event 0x%x` after resume: 0x0 = not a Bluetooth wake.

##### This Deck
- 11 known devices, all classic: 9 gamepads with WakeAllowed=true, phone and TV audio without the property. No BLE device has ever been wake-allowed here.
- Resumes 2026-12-03, 12-06, 12-12: all `wake event 0x0`. Wakeup source `QCOM2066:00` counters all 0.
- `Bluetooth: hci0: Opcode 0x0c05 failed: -12` + `Failed to set event filter for ..:43:fd` at 3 of 3 suspends with log lines (2026-12-03 10:34, 14:25; 2026-12-08 22:47). -12 = HCI status 0x07 Memory Capacity Exceeded (net/bluetooth/lib.c). 9 wake-flagged classic devices, 1 refused: the chip's classic wake filter table holds 8 (inferred). The loser is fixed by list order. LE uses a separate list.

##### Prior art notes
- Steam Deck BLE Waker (https://github.com/DxKoster/Steam-Deck-Waker, 2026-12-12): ESP32 NimBLE HID keyboard; wake button sends high-duty DIRECTED advertising to the bonded peer (`esp_hid_ble_gap_adv_start_directed`, conn_mode DIR, high_duty_cycle 1); author says undirected advertising does not wake a sleeping Deck and that SteamOS resets WakeAllowed to false on each reboot; workaround = user service `busctl set-property org.bluez /org/bluez/hci0/dev_<addr> org.bluez.Device1 WakeAllowed b true` every 30 s (works as user deck, no sudo). Wake takes about 9 s. SteamOS version and Deck model not stated. Neither claim is confirmed by this build's code.
- UC Remote Bluetooth peripheral (core-api doc/bt/suspend_behaviour.md, TODO.md): Bluetooth controller sleeps with the Remote; default wake action = RESTART (re-advertise so the host reconnects); behaviour configurable only via REST Core-API (suspend_actions / wakeup_actions: DISABLE_ADVERTISEMENTS, SLEEP, RESTART, DISCONNECT, ENABLE, ENABLE_ADVERTISEMENTS, NONE); 1 connection by default; no key repeat.

##### Open
- Does undirected advertising from the bonded Remote wake the OLED, and does merely waking the Remote wake the Deck (spurious wake risk)?
- Does WakeAllowed survive a reboot for a BLE device on 3.9.5?
- LE accept list size and the board's host-wake path need root to read.

### Fit with MAD (quit combo, router, guards)

#### Bluetooth wake and the Remote's Bluetooth keyboard (read-only research, 2026-12-12)
Nothing paired, nothing changed, nothing tested live. Sources read 2026-12-12 unless noted.

##### Deck side (SteamOS 3.9.5, bluez 5.87-2.4, kernel 7.2.7-valve2)
- hci0 is a QCA2066 on UART serial0 (AMDI0020:04). Wakeup source `QCOM2066:00` sits on serial0-0 (/sys/class/wakeup). serial0 power/wakeup reads `disabled` while awake, yet the kernel programs Bluetooth wake filters at every suspend (journal). Valve's wake path therefore differs from upstream `qca_wakeup()`; the mechanism was not read.
- /etc/bluetooth/main.conf [LE]: `ScanIntervalSuspend=2240`, `ScanWindowSuspend=224` (140 ms every 1.4 s, "passive scanning supporting wake from suspend"). `KernelExperimental` enables LL privacy.
- Linux v7.2 `hci_suspend_sync()` (net/bluetooth/hci_sync.c):
  - drops every link (reason Power Off);
  - then sets BR/EDR event filters plus an LE passive scan;
  - during suspend, only devices with the remote-wakeup flag (BlueZ `WakeAllowed`) are in the LE accept list.
- Wake reason: the first Bluetooth event while suspended is stored as the wake reason (hci_event.c `hci_store_wake_reason`). Codes (mgmt.h:1160-1162): 0x2 = remote wake, 0x1 = unexpected, 0x0 = non-Bluetooth.
- bluetoothd logs `Controller resume with wake event 0xN` at every resume (BlueZ src/adapter.c:9609). Read it with `journalctl -u bluetooth | grep "wake event"`. The resumes on 2026-12-03, 12-06 and 12-12 were all 0x0.
- Valve wake-policy plugin:
  - Source: bluez patches 0019 and 0020 (Collabora, 2024-04-24), in holo-3.9 bluez-5.87-2.4.src.tar.gz.
  - It is built in, but /etc/bluetooth/wake-policy.conf is not shipped: bluetoothd logs "Unable to load key file", and the plugin does nothing.
  - BlueZ's default therefore applies: bonded HID and HoG devices get WakeAllowed=true.
  - A value set over D-Bus is stored in the device info file (BlueZ src/device.c:582, 1798-1834, 4484-4493).
  - Who enforces Valve's "controllers only" default on this build is unverified (probably the Steam client). The Steam-Deck-Waker author reports a reset to false after every reboot.
- Steam toggle: Settings > Bluetooth > device > "Allow this device to wake %1$s". It is shown when `wake_allowed_supported` is true and calls `BluetoothManager.SetWakeAllowed` (steamui/sp.js and localization).
- Paired on 2026-12-12: 9 classic HID pads, all `WakeAllowed=true`; no BLE device. One Wii Remote fails `Opcode 0x0c05 failed: -12` (event-filter table full) at every suspend, so it cannot wake the Deck. LE uses a separate accept list.
- Key handlers:
  - logind: HandlePowerKey=ignore, HandleSuspendKey=suspend, HandleHibernateKey=hibernate. Every ID_INPUT_KEY node is tagged power-switch. In Desktop Mode, PowerDevil blocks these keys (systemd-inhibit).
  - steamos-powerbuttond: its hwdb (/usr/lib/udev/hwdb.d/70-steamos-power-button.hwdb) tags ANY device with KEY_POWER, KEY_F16 or SW_LID as `STEAMOS_POWER_BUTTON`. The daemon scans at start, on SIGHUP, or when a watched device hangs up. A short KEY_POWER becomes `steam://shortpowerpress`, which sleeps the Deck.
- HID to Linux (hid-input.c v7.2):
  - System Control: 0x81 KEY_POWER, 0x82 KEY_SLEEP, 0x83 KEY_WAKEUP, 0x90-0x93 hat axes.
  - Consumer: 0x30 KEY_POWER, 0x32 and 0x34 KEY_SLEEP, unknown codes KEY_UNKNOWN.
  - Keyboard: 0x66 KEY_POWER, 0x68-0x73 F13-F24.
  - hid-generic sets INPUT_PER_APP. System and Consumer Control merge into the keyboard node only when that node exists.
- udev input_id (systemd v261): a node without ABS_X/ABS_Y but with 2 or more axes in ABS_RX..ABS_PRESSURE (hats count) is tagged ID_INPUT_JOYSTICK, unless it has 4 or more well-known keyboard keys.
- RetroArch 1.22.2 (here `input_joypad_driver = "udev"`):
  - The udev joypad driver takes every ID_INPUT_JOYSTICK device (udev_joypad.c:506, 621).
  - The udev input driver compacts its device list on unplug and rebuilds mouse indices (udev_input.c:3311-3325, 3384-3418).
- XKB here (symbols/inet):
  - KEY_WAKEUP = XF86WakeUp; F13 = XF86Tools; F14-F18 = XF86Launch5-9; F19 = F19; F20 = XF86AudioMicMute; F21-F23 = touchpad toggles; F24 = F24.
  - Desktop layout: es.

##### Remote side (core-api docs clone 2026-12-01; GitHub issues read 2026-12-12)
- BT entity limits (doc/bt/TODO.md, README.md):
  - state is UNAVAILABLE when not connected, UNKNOWN when connected;
  - no key repeat: holding a button sends separate presses; repeat, delay and hold are ignored;
  - one connection by default, more under Settings > Development > Preview features;
  - pairing data is not in backups; US layout only.
- Suspend behaviour (doc/bt/suspend_behaviour.md): by default advertisements are disabled and Bluetooth sleeps; at wakeup Bluetooth restarts and advertises so hosts reconnect.
- UC developer (issue #65, 2024-06-17): the BT controller is fully off in standby; about 2 s from Remote wake to ready, including starting advertising; the host starts the connection. https://github.com/unfoldedcircle/feature-and-bug-tracker/issues/65#issuecomment-2174278075
- Integrations cannot use Bluetooth (UC developer, issue #543, 2025-07-29). The Integration API has no message to command another entity.
- Sequences (UCR-core-openapi.yaml SequenceErrorPolicy and ReadinessReasonCode):
  - a step whose target is UNAVAILABLE is blocked;
  - the default policy continue_transition aborts at a failing own step;
  - macros run under abort; ignore_all continues.
- Profiles:
  - default: keyboard + mouse; POWER_TOGGLE KEY_POWER, POWER_OFF SYSTEM_SLEEP, POWER_ON SYSTEM_WAKE_UP;
  - "Apple TV HD & 4K": mouse off, only SYSTEM_WAKE_UP as system command, but SETTINGS_MENU = CONSUMER_POWER;
  - custom profiles: POST /api/resources/BtDeviceProfile (doc/bt/profiles/upload.md).
- UC does not document what the Remote advertises after a host disconnect, or on a key press while disconnected.
- Open beta issues: #667 (no reconnect after a long Remote sleep) and #408 (lost pairing).

##### MAD side
- quit-combo-watcher reads keyboards only when the combo contains a key code below 0x100. Combo codes must be held on one device for hold_sec. Lindbergh and the Pew-Pew-Pew!!! collection use KEY_RIGHT+KEY_DOWN held 2.0 s (controller-policy.local.toml). The Remote cannot hold keys, so any virtual keyboard must tap and never hold.
- lib/devices.py `is_joypad` needs a BTN_* gamepad key plus an abs axis, so Remote nodes are never MAD pads. Nothing in MAD grabs keyboards. InputPlumber is disabled.
- RetroArch keyboard hotkeys are always live (`input_enable_hotkey = "nul"`). Enter = P1 gun start, Escape = P1 gun select.

##### Prior art
- DxKoster/Steam-Deck-Waker (MIT, commit d9af59c, 2026-06-15):
  - an ESP32 BLE keyboard sends high-duty directed advertising on demand;
  - it reports that a sleeping Deck ignores undirected advertising;
  - wake takes about 9 s; a user service re-asserts WakeAllowed every 30 s;
  - a one-sided bond causes reconnect storms that can wake the Deck.
- finewolf BT Wake Control (Decky, MIT): toggles WakeAllowed per device over D-Bus.
- steve133t decky-wake-on-controller (GPL): root sudoers rules, a system-sleep hook and `btmgmt add-device`; heavier than needed here.

## Round 4 (2026-12-13): facts for step 0 and step 1a

Read-only on the Deck (OLED, SteamOS 3.9.5 build 20261023.100, gamescope 3.16.30.1, systemd 261, NetworkManager 1.58.0, Python 3.14.6). Plan: ~/Documents/claude-research/mad-remote-20261212/PLAN-step0-and-1a.md. Full evidence next to it (wf7-8_*.json).

### Sleep
- Order measured from the journal (0 = logind "will suspend now"): NetworkManager reacts at +1 ms, Wi-Fi is cut at +33 to +50 ms, programs are frozen at +350 to +465 ms. A goodbye for a power-button sleep is a race; for a sleep we start ourselves: announce first, then call Suspend.
- logind delay locks last 5 s at most. Any user may take one; Suspend and PowerOff without a password need an active local session. From a service of the user manager both answer yes, over plain SSH `challenge`.
- 148 sleeps since 23 June 2026: 10 woke again within 5 s. 25 of 25 sleeps started outside Steam woke up.
- The temporary Wi-Fi wake setting (`nmcli device modify wlan0 802-11-wireless.wake-on-wlan magic`) is lost at every wake and has to be set again before each sleep.
- A sleeping Deck on battery runs empty after days (seen 6 to 8 December). Asleep and off look the same from the network.

### Power-off and Steam
- Since the Steam client of 20 November 2026 (64-bit), leaving Game Mode KILLS Steam after 0.08 s instead of closing it (3 of 3 times; journal 2026-12-08 20:48:43). Cause: the stop command of steam-launcher.service hits an outer wrapper. A cloud save that is still uploading is cut off. Re-read `systemctl --user cat steam-launcher.service` after each SteamOS update.
- `steam://exit` exists in the installed client (calls StartShutdown). Never run here yet. Always use ~/.steam/root/ubuntu12_32/steam -ifrunning ...; plain `steam` is Valve's start-up script.
- ES-DE drops a quit request while an emulator runs (es-core/src/utils/PlatformUtil.cpp 288 to 293). Frozen by PauseGames it needs SIGCONT after SIGTERM.
- Three Steam sessions under 60 s in a row make SteamOS rebuild ~/.steam (/usr/lib/steamos/steam-short-session-tracker).
- Neither the SteamOS updater nor the BIOS updater holds a logind lock. Readable: system bus com.steampowered.Atomupd1 UpdateStatus (0 = idle).

### Libraries and transport
- aiohttp 3.13.5 in the image belongs only to jupiter-legacy-support and has 31 known advisories (PyPI JSON, 2026-12-13). Not used. python-gobject is held by flatpak, ibus and others.
- Gio: take a lock descriptor with UnixFDList.steal_fds(); get() leaves a second copy open and the lock stays held.
- asyncio TLS: StreamWriter.close() waits up to 30 s for a vanished peer; use transport.abort() after the kernel queue is empty.
- No firewall is active. Port 17830 is free and below the outgoing port range.

### What is in front, what runs
- GAMESCOPE_FOCUSED_APP = app with input, GAMESCOPE_FOCUSED_APP_GFX = app whose picture is in front. xprop returns 0 also for missing values ("not found.", "no such atom on any window.").
- lib/deck_state.py reports docked whenever the Deck's own panel is dark, also with no TV. Use connector status only.
- The save upload after a game carries "ryujinx/games" on its command line, so a match on words in the command line reports Ryujinx as running.

### The Remote (firmware 2.14.0)
- Bluetooth slot free on 2026-12-13 (GET /api/remotes?kind=BT is empty). Web configurator texts: "Add new Bluetooth device", "Enable pairing", "You don't have any Bluetooth remotes yet.".
- PATCH /api/cfg/network {"bt_enabled": true|false} switches Bluetooth; scope configuration:write exists. Idea for the Wake button: keep it off, switch it on for a few seconds.
- Only the built-in profile "Apple TV HD & 4K" has no mouse. "Menu" on its Numbers page sends a power key.

### SteamOS 3.9.8
- Stable since 2026-12-09 (https://www.steamdeck.com/en/news, read 2026-12-13): frame pacing, gamescope and rendering fixes. Nothing about sleep, Bluetooth, Wi-Fi or how Steam is stopped.
