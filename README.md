# Vestel TV Web Remote

[![release](https://img.shields.io/github/v/release/g3org3yo/vestel-tv-web-remote?label=download)](https://github.com/g3org3yo/vestel-tv-web-remote/releases/latest)

A tiny **local web remote** for smart TVs built on **Vestel** hardware — sold as Hitachi,
Toshiba, JVC, Telefunken, Finlux, Medion, Sharp, Bush, Alba, Regal, Blaupunkt, Procaster,
some entry-level Panasonic/Philips sets, and more.

No phone app, no cloud, no account: one Python file serves a remote-control page on your
own network and talks to the TV's built-in (unauthenticated) LAN API.

![Screenshot](docs/screenshot.png)

## Why

Android TV has ADB; Vestel's Vewd-based sets have **SmartCenter** — a DIAL service that
accepts key presses, text and named commands over plain HTTP, plus a WebSocket that
broadcasts what the TV is doing. This project wraps that in a UI anyone can use, adding
the pieces the raw protocol lacks:

- **Discovery** — finds Vestel TVs over SSDP instead of hardcoding an IP.
- **CORS/encoding proxy** — browsers cannot call the TV directly.
- **Tolerant state bridge** — the TV's WebSocket emits non-UTF-8 bytes that make browsers
  drop the connection with `1007 invalid frame payload data`; the bridge re-encodes it.
- **No hangs** — a 0.6 s liveness probe turns "TV is asleep" into a fast answer instead of
  a 6–12 s freeze, and the server is threaded so keys never queue behind each other.
- **Persistent Wake-on-LAN** — one magic packet usually does nothing on these sets.

## Tested on

| Device | Chassis | Firmware | Result |
|---|---|---|---|
| Hitachi (Vestel) | MB181 | V.1.87.7.0 | keys, state, discovery, WoL ✅ |

The protocol is shared across the MB130/MB181/MB211 families, so other Vestel-built sets
should work — reports welcome. Some buttons (see *Extra buttons*) are bound differently by
each brand.

## Requirements

- Python **3.9+**
- `websockets` (only for the live-state panel): `pip install -r requirements.txt`
- The TV and the computer on the **same network**

The TV needs its remote-control service enabled. On many sets that is the
**Virtual Remote** / **Smart Center** option; on others it simply listens on port 56789
whenever the TV is on.

## Run

**Windows:** double-click `run.bat`.

**Any OS:**

```bash
pip install -r requirements.txt
python vestel_remote.py --open
```

Then open <http://127.0.0.1:8088/> (or the LAN URL printed in the console, e.g.
`http://192.168.0.50:8088/`, to use your phone as the remote).

Useful flags:

```
--port 8088        web UI port
--bridge-port 7682 live-state WebSocket port
--ip 192.168.0.50  skip discovery and use this TV
--scan             list Vestel TVs found on the network and exit
--open             open the browser on start
```

### Standalone .exe (no Python needed)

```bash
pip install pyinstaller
python build_exe.py
```

`dist/vestel-remote.exe` is a single self-contained binary (the web UI is embedded).

## Using it

The selected TV, its address and the language are remembered in `.vestel-tv-remote.json`,
written **next to the program** (in the same folder as `vestel_remote.py` or the `.exe`),
so nothing is left behind in your home folder. Delete that file to start from scratch.

1. The app scans the network on start; pick your TV from the dropdown.
2. Press buttons — each action logs its round-trip time, so a slow network or a sleeping
   TV is visible immediately.
3. **Wake-on-LAN** sends repeated magic packets for 30 s: press it, then wait ~30 s.
4. Type on the TV's own keyboard with `← ↑ → ↓` / `Enter` / `Backspace` (see limitations).

Language: **English** by default, switch to **Ελληνικά** from the header; the choice is
remembered in the browser.

## Known limitations (read before filing a bug)

- **Text injection is not universal.** The SmartCenter keyboard channel
  (`<keyboard><key value="97"/></keyboard>`) answers `201` on at least one MB181 firmware
  and types nothing. The *Type with your keyboard* panel therefore drives the TV's own
  on-screen keyboard with the d-pad. The experimental text box is hidden under
  *Advanced*.
- **Extra buttons vary.** `1062` opens YouTube on one set, the virtual-remote overlay on
  another. Values in the UI are what was measured on an MB181.
- **Wake-on-LAN needs a burst**, and only works if the TV's `Networked Standby Mode`
  (`Settings → Network`, may appear as *Wake On*) is **On**. Some sets drop off the network
  completely in standby and cannot be woken at all.
- **The TV's smart stack flaps.** Ports occasionally close for a few seconds; the remote
  answers `tv_unreachable` in ~0.6 s instead of hanging.
- **`tv_state` is coarse.** It reports the source/context (`NOSIGNAL`, `OTHER`, `EPG`), not
  volume or which key was pressed. A key that emits no frame is not necessarily a failure.

## Security

The SmartCenter API is **unauthenticated**: any device on the same network can send key
presses, read the current source, or (on older models) do far worse. This project is for a
**trusted home LAN only**. Do not port-forward it, do not run it on public Wi-Fi, and turn
the TV's remote-control option off when you are done experimenting if you care about that.

## Protocol cheat-sheet

```
GET  http://<tv>:56790/dd.xml               -> brand, model, chassis, firmware, MACs
                                              header: Application-URL: http://<tv>:56789/apps/
POST http://<tv>:56789/apps/SmartCenter     headers:
       application_name: tv smart centre
       Content-Type: text/plain; charset=ISO-8859-1
     body examples:
       <?xml version='1.0' ?><remote><key code='1012'/></remote>
       <command>closeallapps</command>
       <?xml version='1.0' ?><keyboard><key value='65'/></keyboard>
WS   ws://<tv>:7681/                        -> <tv_state value='NOSIGNAL'/>  <launcher_updated/>
```

Key codes used by the UI are in `KEYS` / `EXTRA_KEYS` in `vestel_remote.py`.

## Credits

The protocol was reverse-engineered by the community, notably:

- [tiagoagueda/hass-vestel-tv](https://github.com/tiagoagueda/hass-vestel-tv) — Home Assistant integration
- [hyttysmyrkky/node-red-contrib-vestel-tv](https://github.com/hyttysmyrkky/node-red-contrib-vestel-tv) — key-code tables
- [SmolSoftBoi/vestel-tv-api](https://github.com/SmolSoftBoi/vestel-tv-api)

## License

MIT — see [LICENSE](LICENSE). Not affiliated with Vestel or any TV brand.
