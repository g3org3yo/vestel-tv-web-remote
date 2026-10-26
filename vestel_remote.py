#!/usr/bin/env python3
"""Vestel SmartCenter Web Remote.

A local web remote for smart TVs built on Vestel hardware (sold as Hitachi, Toshiba,
JVC, Telefunken, Finlux, Medion, Sharp, Bush, Alba, Regal, Blaupunkt, Procaster,
Panasonic entry models ...).

It speaks the TV's own unauthenticated LAN API:

    GET  http://<ip>:56790/dd.xml                  device description (brand, model, sw, MACs)
    POST http://<ip>:56789/apps/SmartCenter        commands: <remote><key code="1012"/></remote>
    WS   ws://<ip>:7681/                           live state: <tv_state value="..."/> ...

The browser cannot call those directly (no CORS headers, ISO-8859-1 bodies, and the
state stream contains non-UTF-8 bytes), so this process proxies everything and mirrors
the WebSocket with tolerant decoding on port 7682.

Run:  python vestel_remote.py --open
"""

from __future__ import annotations

import argparse
import http.client
import http.server
import json
import os
import socket
import socketserver
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from xml.etree import ElementTree

APP_NAME = "Vestel SmartCenter Web Remote"
APP_VERSION = "1.0.0"

DD_PORT_CANDIDATES = (56790, 56789, 8080)
CMD_PORT = 56789
WS_PORT = 7681
DEFAULT_HTTP_PORT = 8088
DEFAULT_BRIDGE_PORT = 7682

WOL_SECONDS = 30.0
WOL_INTERVAL = 1.5

HERE = Path(__file__).resolve().parent


def _config_dir() -> Path:
    """Keep state next to the program: portable, and nothing lands in the user's home."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return HERE


CONFIG_PATH = _config_dir() / ".vestel-tv-remote.json"


def asset(*parts: str) -> Path:
    """Path to a bundled file, also correct inside a PyInstaller one-file build."""
    base = Path(getattr(sys, "_MEIPASS", HERE))
    return base.joinpath(*parts)


# --------------------------------------------------------------------------- keys
# Standard SmartCenter key codes (confirmed on MB181 fw V.1.87.7.0 and widely reported
# for MB130/MB211). Names are what the web UI and the CLI use.
KEYS = {
    "power": 1012, "mute": 1013, "volume_up": 1016, "volume_down": 1017,
    "source": 1056, "back": 1010, "exit": 1037, "menu": 1048,
    "quick_menu": 1043, "apps": 1046, "ok": 1053, "up": 1020, "down": 1019,
    "left": 1021, "right": 1022, "info": 1018, "epg": 1047, "text": 1255,
    "subtitle": 1031, "language": 1015, "aspect_ratio": 1011, "favorites": 1040,
    "sleep_timer": 1042, "channel_up": 1032, "channel_down": 1033,
    "channel_previous": 1034, "play": 1025, "pause": 1049, "stop": 1024,
    "record": 1051, "rewind": 1027, "forward": 1028, "red": 1055,
    "green": 1054, "yellow": 1050, "blue": 1052, "netflix": 1064,
    "web_browser": 1065, "media_browser": 1057, "recordings": 1059,
    "settings": 1067,
    **{str(d): 1000 + d for d in range(10)},
}

# Keys whose meaning depends on the brand/firmware. Probed on the MB181; other sets
# may bind them differently, which is why the UI calls them "extra buttons".
EXTRA_KEYS = {
    "home": 1046,          # opens the portal / app drawer on the MB181
    "youtube": 1062,       # YouTube on the MB181 ("My Button 1" in vendor tables)
    "channel_type": 1063,  # channel network type dialog (digital/analog)
    "virtual_remote": 1072,  # draws the TV's own virtual-remote overlay
    "channel_list": 1045,
}

COMMANDS = (
    "tvstate", "volume", "program", "activechannellist", "getapplicationlist",
    "getlauncherapplist", "getportalurl", "specialportalapps", "timerlist",
    "recordlist", "closeallapps", "startfollowtv",
)


# --------------------------------------------------------------------------- state
class AppState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ip: str | None = None
        self.desc: dict | None = None
        self.lang = "en"
        self.devices: list[dict] = []
        self.scanned_at = 0.0

    # -- config -------------------------------------------------------------
    def load(self) -> None:
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - first run
            return
        self.ip = data.get("ip")
        self.lang = data.get("lang", "en")

    def save(self) -> None:
        try:
            CONFIG_PATH.write_text(
                json.dumps({"ip": self.ip, "lang": self.lang}, indent=2), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001
            pass


STATE = AppState()


# ----------------------------------------------------------------------- discovery
def _http_get(url: str, timeout: float = 3.0):
    req = urllib.request.Request(url, headers={"Accept": "application/xml"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, dict(resp.headers), resp.read(200_000).decode("utf-8", "replace")


def ssdp_hosts(timeout: float = 3.0) -> list[tuple[str, str, str]]:
    """SSDP M-SEARCH for DIAL. Returns [(ip, location, server_header), ...]."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\nMX: 2\r\n'
        "ST: urn:dial-multiscreen-org:service:dial:1\r\n\r\n"
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.settimeout(timeout)
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + timeout
        while time.time() < end:
            try:
                raw, addr = sock.recvfrom(8192)
            except socket.timeout:
                break
            text = raw.decode("utf-8", "replace")
            loc = re_search(r"LOCATION:\s*(\S+)", text)
            srv = re_search(r"SERVER:\s*(.+)", text)
            if not loc:
                continue
            key = (addr[0], loc)
            if key in seen:
                continue
            seen.add(key)
            found.append((addr[0], loc, srv))
    except Exception:  # noqa: BLE001
        pass
    finally:
        sock.close()
    return found


def re_search(pattern: str, text: str) -> str:
    import re

    match = re.search(pattern, text, re.I)
    return match.group(1).strip() if match else ""


def describe(ip: str) -> dict | None:
    """Read the DIAL device description; None when this is not a usable Vestel set."""
    for port in DD_PORT_CANDIDATES:
        try:
            status, headers, body = _http_get(f"http://{ip}:{port}/dd.xml")
        except Exception:  # noqa: BLE001
            continue
        if status != 200 or "<device" not in body:
            continue
        flat: dict[str, str] = {}
        try:
            root = ElementTree.fromstring(body)
        except ElementTree.ParseError:
            root = None
        if root is not None:
            for element in root.iter():
                text = (element.text or "").strip()
                if text:
                    flat.setdefault(element.tag.split("}")[-1], text)
        app_url = headers.get("Application-URL") or f"http://{ip}:{CMD_PORT}/apps/"
        return {
            "ip": ip,
            "dd_port": port,
            "app_url": app_url,
            "friendly_name": flat.get("friendlyName", ""),
            "brand": flat.get("name") or flat.get("manufacturer", ""),
            "manufacturer": flat.get("manufacturer", ""),
            "model": flat.get("modelName", ""),
            "chassis": flat.get("tv_version", ""),
            "software": flat.get("software_version", ""),
            "mac": flat.get("mac", ""),
            "wifi_mac": flat.get("wifi_mac", ""),
            "eth_mac": flat.get("eth_mac", ""),
        }
    return None


def is_vestel(device: dict, server_header: str = "") -> bool:
    blob = " ".join(
        str(device.get(k, "")) for k in ("manufacturer", "chassis", "brand", "model")
    ).lower()
    return "vestel" in blob or "quick_ssdp" in server_header.lower()


def scan(timeout: float = 3.0, force: bool = False) -> list[dict]:
    """Discover Vestel TVs on the LAN (cached for 20 s unless forced)."""
    with STATE.lock:
        if not force and STATE.devices and time.time() - STATE.scanned_at < 20:
            return STATE.devices
    devices: list[dict] = []
    seen: set[str] = set()
    for ip, _location, server in ssdp_hosts(timeout):
        if ip in seen:
            continue
        info = describe(ip)
        if not info or not is_vestel(info, server):
            continue
        seen.add(ip)
        devices.append(info)
    # keep the remembered TV selectable even while it is asleep (SSDP silent)
    with STATE.lock:
        if not devices and STATE.ip and STATE.desc:
            devices = [STATE.desc]
        STATE.devices = devices
        STATE.scanned_at = time.time()
    return devices


# ------------------------------------------------------------------------ TV access
_conn: http.client.HTTPConnection | None = None
_conn_ip: str | None = None
_conn_lock = threading.Lock()


def tv_ip() -> str | None:
    return STATE.ip


def ensure_device() -> str | None:
    """If nothing is configured yet, adopt the single TV found on the network.

    Saves the user from a "select a device first" dead end on a one-TV network while
    still refusing to guess when several sets answer.
    """
    if STATE.ip:
        return STATE.ip
    found = scan()
    if len(found) == 1:
        with STATE.lock:
            STATE.ip = found[0]["ip"]
            STATE.desc = found[0]
        STATE.save()
        print(f"  Auto-selected the only TV found: {STATE.ip} ({found[0].get('brand','')} "
              f"{found[0].get('model','')})", flush=True)
    return STATE.ip


def tv_reachable(timeout: float = 0.6) -> bool:
    """A closed command port means the TV is off/asleep — fail fast instead of hanging."""
    ip = tv_ip()
    if not ip:
        return False
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((ip, CMD_PORT))
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        sock.close()


def tv_post(xml: str, timeout: float = 3.0) -> bool:
    """POST one SmartCenter command, reusing a keep-alive connection."""
    global _conn, _conn_ip
    ip = tv_ip()
    if not ip:
        return False
    body = xml.encode("iso-8859-1", "replace")
    headers = {
        "application_name": "tv smart centre",
        "Content-Type": "text/plain; charset=ISO-8859-1",
    }
    with _conn_lock:
        # A keep-alive connection belongs to one TV; discard it after device changes.
        if _conn is not None and _conn_ip != ip:
            try:
                _conn.close()
            except Exception:  # noqa: BLE001
                pass
            _conn = None
            _conn_ip = None
        for _ in (1, 2):
            try:
                if _conn is None:
                    _conn = http.client.HTTPConnection(ip, CMD_PORT, timeout=timeout)
                    _conn_ip = ip
                _conn.request("POST", "/apps/SmartCenter", body=body, headers=headers)
                resp = _conn.getresponse()
                resp.read()
                return resp.status in (200, 201, 204)
            except Exception:  # noqa: BLE001 - stale socket or TV asleep
                try:
                    if _conn is not None:
                        _conn.close()
                except Exception:  # noqa: BLE001
                    pass
                _conn = None
                _conn_ip = None
        return False

def send_key(code: int) -> bool:
    if not tv_reachable():
        return False
    return tv_post(f"<?xml version='1.0' ?><remote><key code='{code}'/></remote>")


def send_command(command: str) -> bool:
    if not tv_reachable():
        return False
    return tv_post(f"<command>{command}</command>")


def send_text(text: str) -> bool:
    """Keyboard channel. NOTE: ignored by at least one MB181 firmware (see README)."""
    if not tv_reachable():
        return False
    ok = True
    for char in text:
        code = ord(char)
        if code > 255:
            continue
        ok &= tv_post(f"<?xml version='1.0' ?><keyboard><key value='{code}'/></keyboard>")
        time.sleep(0.12)
    return ok


def wol_burst(ip: str, seconds: float = WOL_SECONDS) -> bool:
    """Repeated magic packets — a single burst often does not wake a Vestel Wi-Fi set."""
    macs = set()
    desc = STATE.desc or {}
    for key in ("mac", "wifi_mac", "eth_mac"):
        value = (desc.get(key) or "").strip()
        if value:
            macs.add(value)
    broadcast = ".".join(ip.split(".")[:3] + ["255"])
    end = time.time() + seconds
    while time.time() < end:
        for mac in macs:
            try:
                payload = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "").replace("-", "")) * 16
            except ValueError:
                continue
            for dest in ("255.255.255.255", broadcast):
                for port in (9, 7):
                    try:
                        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        sock.sendto(payload, (dest, port))
                        sock.close()
                    except Exception:  # noqa: BLE001
                        pass
        if tv_reachable(0.5):
            return True
        time.sleep(WOL_INTERVAL)
    return False


# ------------------------------------------------------------------- state bridge
def start_bridge(port: int) -> None:
    """Mirror ws://<tv>:7681/ on <port> with tolerant UTF-8 decoding.

    The TV pushes legacy-codepage bytes (channel names), which makes a browser or a
    strict client drop the socket with 1007 "invalid frame payload data".
    """
    try:
        import asyncio

        import websockets
    except ImportError:
        print("  websockets not installed - live state disabled (pip install websockets)")
        return

    async def handler(client):
        ip = tv_ip()
        if not ip:
            return
        try:
            async with websockets.connect(f"ws://{ip}:{WS_PORT}/", open_timeout=5,
                                          max_size=None) as tv:
                while True:
                    try:
                        raw = await tv.recv(decode=False)
                    except Exception:  # noqa: BLE001
                        break
                    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw
                    try:
                        await client.send(text)
                    except Exception:  # noqa: BLE001
                        break
        except Exception:  # noqa: BLE001
            pass

    async def serve():
        for candidate in range(port, port + 6):
            try:
                server = await websockets.serve(handler, "", candidate, max_size=None)
            except OSError:
                continue
            STATE.bridge_port = candidate  # type: ignore[attr-defined]
            if candidate != port:
                print(f"  bridge port {port} busy - using {candidate}", flush=True)
            async with server:
                await asyncio.Future()
            return
        print(f"  state bridge could not bind any port in {port}-{port + 5}", flush=True)

    def run():
        try:
            asyncio.run(serve())
        except Exception as err:  # noqa: BLE001
            print(f"  state bridge failed on {port}: {err}")

    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------------- http server
class Handler(http.server.SimpleHTTPRequestHandler):
    server_version = "VestelRemote/" + APP_VERSION

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(asset("web")), **kwargs)

    # --- helpers ------------------------------------------------------------
    def _json(self, payload: dict, status: int = 200) -> None:
        blob = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(blob)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        try:
            return json.loads(raw) if raw else {}
        except Exception:  # noqa: BLE001
            return {}

    def _device(self) -> dict | None:
        if STATE.desc:
            return STATE.desc
        if STATE.ip:
            STATE.desc = describe(STATE.ip)
            return STATE.desc
        return None

    # --- routes -------------------------------------------------------------
    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self.path = "/index.html"
            return super().do_GET()
        if path == "/api/state":
            return self._json(self._state_payload())
        if path == "/api/scan":
            force = "refresh=1" in self.path
            return self._json({"ok": True, "devices": scan(force=force)})
        return super().do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._body()

        if path == "/api/select":
            ip = str(body.get("ip", "")).strip()
            info = describe(ip) if ip else None
            if not info:
                return self._json({"ok": False, "error": "tv_not_found", "ip": ip}, 404)
            with STATE.lock:
                STATE.ip = ip
                STATE.desc = info
            STATE.save()
            return self._json({"ok": True, "device": info})

        if path == "/api/lang":
            with STATE.lock:
                STATE.lang = "el" if body.get("lang") == "el" else "en"
            STATE.save()
            return self._json({"ok": True, "lang": STATE.lang})

        if path == "/api/key":
            ensure_device()
            try:
                code = int(body.get("code"))
            except Exception:  # noqa: BLE001
                return self._json({"ok": False, "error": "bad_code"}, 400)
            return self._act(send_key(code))

        if path == "/api/text":
            ensure_device()
            return self._act(send_text(str(body.get("text", ""))))

        if path == "/api/command":
            ensure_device()
            return self._act(send_command(str(body.get("cmd", "tvstate"))))

        if path == "/api/wol":
            ip = ensure_device()
            if not ip:
                return self._json({"ok": False, "error": "no_device"}, 400)
            if tv_reachable():
                return self._json({"ok": True, "note": "already_on"})
            threading.Thread(target=wol_burst, args=(ip,), daemon=True).start()
            return self._json({"ok": True, "note": "waking"})

        return self._json({"ok": False, "error": "not_found"}, 404)

    def _act(self, ok: bool):
        if ok:
            return self._json({"ok": True, "ip": tv_ip()})
        if not tv_ip():
            return self._json({"ok": False, "error": "no_device"}, 400)
        return self._json({"ok": False, "error": "tv_unreachable", "ip": tv_ip()}, 502)

    def _state_payload(self) -> dict:
        device = self._device()
        return {
            "ok": True,
            "app": {"name": APP_NAME, "version": APP_VERSION},
            "lang": STATE.lang,
            "device": device,
            "devices": STATE.devices,
            "reachable": tv_reachable(0.4),
            "keys": {**KEYS, **EXTRA_KEYS},
            "commands": list(COMMANDS),
            "bridge_port": STATE.bridge_port if hasattr(STATE, "bridge_port") else DEFAULT_BRIDGE_PORT,
        }

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {fmt % args}\n")


class ThreadedServer(socketserver.ThreadingTCPServer):
    # On Windows SO_REUSEADDR lets a second copy bind the same port silently, so a stale
    # process keeps answering and every fix looks like it did nothing.
    allow_reuse_address = False
    daemon_threads = True


# ------------------------------------------------------------------------------ cli
def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ips.append(sock.getsockname()[0])
        sock.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if addr not in ips and not addr.startswith("127."):
                ips.append(addr)
    except Exception:  # noqa: BLE001
        pass
    return ips


def main() -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT, help="web UI port")
    parser.add_argument("--bridge-port", type=int, default=DEFAULT_BRIDGE_PORT,
                        help="live-state WebSocket port")
    parser.add_argument("--ip", help="TV address (skips discovery)")
    parser.add_argument("--scan", action="store_true", help="print discovered TVs and exit")
    parser.add_argument("--open", action="store_true", help="open the browser on start")
    args = parser.parse_args()

    STATE.load()
    STATE.bridge_port = args.bridge_port  # type: ignore[attr-defined]
    if not STATE.ip:
        ensure_device()

    if args.scan:
        devices = scan(force=True)
        if not devices:
            print("No Vestel TV found on this network.")
            return 1
        for dev in devices:
            print(f"{dev['ip']:15} {dev.get('brand','?'):10} {dev.get('model','?'):8} "
                  f"{dev.get('software','?'):12} {dev.get('mac','')}")
        return 0

    if args.ip:
        info = describe(args.ip)
        if not info:
            print(f"No DIAL description at {args.ip} - wrong address, or the TV is off.")
            return 1
        STATE.ip, STATE.desc = args.ip, info
        STATE.save()

    httpd = None
    chosen_port = args.port
    for candidate in range(args.port, args.port + 6):
        try:
            httpd = ThreadedServer(("", candidate), Handler)
            chosen_port = candidate
            break
        except OSError:
            continue
    if httpd is None:
        print(f"\n  Cannot open any port in {args.port}-{args.port + 5}.")
        print("  Another copy of the remote is probably running - close that window first.")
        return 1
    if chosen_port != args.port:
        print(f"\n  Port {args.port} is busy (another copy running?) - using {chosen_port} instead.")

    start_bridge(args.bridge_port)

    url = f"http://127.0.0.1:{chosen_port}/"
    print("=" * 62)
    print(f"  {APP_NAME}  v{APP_VERSION}")
    print("=" * 62)
    print(f"  This PC:        {url}")
    for ip in local_ips():
        print(f"  Phone / LAN:    http://{ip}:{chosen_port}/")
    if STATE.ip:
        print(f"  TV:             {STATE.ip}")
    else:
        print("  TV:             not selected yet - use Discover in the web UI")
    print(f"  Live state:     ws://127.0.0.1:{args.bridge_port}/")
    print("-" * 62)
    print("  Keep this window open. Ctrl+C or closing it stops the remote.")
    print("=" * 62, flush=True)

    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
