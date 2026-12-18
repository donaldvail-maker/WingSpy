#!/usr/bin/env python3
"""ADS-B phone link: a small WebSocket endpoint that sends the planes the decoder hears to paired phones (the WingSpy
iPhone app). Receive only: a phone can look, never change anything on the Pi. Standard library only.

  ws://<pi>:8766/ws          home network, or the Pi's Tailscale address (the phone runs the Tailscale app)

Pairing works like MeshHop's phone app: the Pi shows a QR code (ADS-B screen: F2, or `sudo wingspy-pair` over SSH)
holding adsbterm://pair?code=..&lan=IP:PORT[&ts=TAILSCALE:PORT]&name=PI. The phone sends the one-time code and gets a
long-lived token (the Pi keeps only its SHA-256). Protocol in wingspy/PHONE-API.md.

Local control (pair codes, forget all phones, receiver location from the screen) goes through a Unix socket, never the network port, so nothing that
reaches port 8766 (for example a Tailscale proxy, which arrives as 127.0.0.1) can make a code."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wingspy_data  # noqa: E402

VERSION = "0.2.1"
PROTO = 1
PORT = int(os.environ.get("WINGSPY_LINK_PORT", "8766"))
DATA = os.environ.get("WINGSPY_LINK_DATA", "/var/lib/wingspy-link")
CTL = os.environ.get("WINGSPY_LINK_CTL", "/run/wingspy-link/ctl.sock")
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"       # no 0/O/1/I
CODE_TTL = 600
MAX_FRAME = 1 << 16                                    # phones send tiny requests
LOGIN_TIMEOUT, IDLE_TIMEOUT, PING_EVERY = 15, 60, 25
RATES = (1, 2, 5, 10)                                  # allowed push intervals, seconds


def log(*a):
    print("[wingspy-link %s]" % time.strftime("%H:%M:%S"), *a, flush=True)


# ---------- addresses for the QR code ----------
def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))                     # no packet is sent; just picks the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def tailscale_ip():
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "tailscale0"], capture_output=True, text=True,
                             timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    for part in out.split():
        if part.count(".") == 3 and "/" in part:
            return part.split("/")[0]
    return ""


def pair_url(code, port=PORT):
    from urllib.parse import urlencode
    q = {"code": code}
    lan, ts = lan_ip(), tailscale_ip()
    if lan:
        q["lan"] = "%s:%d" % (lan, port)
    if ts:
        q["ts"] = "%s:%d" % (ts, port)
    q["name"] = socket.gethostname()
    return "adsbterm://pair?" + urlencode(q)


# ---------- tokens ----------
class Tokens:
    def __init__(self, path):
        self.path = path
        self.codes = {}                  # code -> expiry (RAM only, single use)
        self.fails = []                  # times of failed logins / codes
        try:
            with open(path) as f:
                self.tokens = json.load(f)
        except (OSError, ValueError):
            self.tokens = {}

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.tokens, f, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def new_code(self, now=None):
        now = now or time.time()
        self.codes = {c: t for c, t in self.codes.items() if t > now}
        code = "".join(secrets.choice(CODE_CHARS) for _ in range(10))
        self.codes[code] = now + CODE_TTL
        return code

    def locked(self, now=None):
        now = now or time.time()
        self.fails = [t for t in self.fails if now - t < 60]
        return len(self.fails) >= 5

    def pair(self, code, name, now=None):
        """Token for a good code, else None (and the failure counts toward the lockout)."""
        now = now or time.time()
        exp = self.codes.pop((code or "").strip().upper(), None)
        if not exp or exp < now:
            self.fails.append(now)
            return None
        token = secrets.token_urlsafe(32)
        self.tokens[hashlib.sha256(token.encode()).hexdigest()] = {
            "name": str(name or "phone")[:40], "created": int(now), "last": int(now)}
        self.save()
        return token

    def check(self, token, now=None):
        """The phone's record for a good token, else None."""
        now = now or time.time()
        h = hashlib.sha256((token or "").encode()).hexdigest()
        for k, rec in self.tokens.items():
            if hmac.compare_digest(k, h):
                rec["last"] = int(now)
                return rec
        self.fails.append(now)
        return None

    def forget_all(self):
        n = len(self.tokens)
        self.tokens = {}
        self.save()
        return n


# ---------- WebSocket ----------
class Closed(Exception):
    pass


class Conn:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer

    async def send(self, obj):
        data = json.dumps(obj, separators=(",", ":")).encode()
        await self._frame(1, data)

    async def _frame(self, op, data):
        n = len(data)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += bytes([126]) + n.to_bytes(2, "big")
        else:
            head += bytes([127]) + n.to_bytes(8, "big")
        self.w.write(head + data)
        await asyncio.wait_for(self.w.drain(), 15)

    async def recv(self):
        """Next text message as a str. Answers pings; raises Closed on close or a bad frame."""
        parts = b""
        while True:
            h = await self.r.readexactly(2)
            fin, op, masked, n = h[0] & 0x80, h[0] & 0x0F, h[1] & 0x80, h[1] & 0x7F
            if n == 126:
                n = int.from_bytes(await self.r.readexactly(2), "big")
            elif n == 127:
                n = int.from_bytes(await self.r.readexactly(8), "big")
            if n > MAX_FRAME or len(parts) + n > MAX_FRAME:
                raise Closed("frame too large")
            mask = await self.r.readexactly(4) if masked else None
            data = await self.r.readexactly(n)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if op == 8:
                raise Closed("closed by phone")
            if op == 9:
                await self._frame(10, data)
                continue
            if op == 10:
                continue
            if op in (0, 1, 2):
                parts += data
                if fin:
                    return parts.decode("utf-8", "replace")
                continue
            raise Closed("bad opcode")

    async def ping(self):
        await self._frame(9, b"")

    def close(self):
        try:
            self.w.write(bytes([0x88, 0]))
        except Exception:
            pass
        self.w.close()


async def handshake(reader, writer):
    """Read the HTTP upgrade. Returns True when it was a WebSocket request for /ws (and answers 101)."""
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split()
    hdr = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdr[k.strip().lower()] = v.strip()
    path = parts[1].split("?")[0] if len(parts) > 1 else ""
    key = hdr.get("sec-websocket-key")
    if path != "/ws" or "websocket" not in hdr.get("upgrade", "").lower() or not key:
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        return False
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode())
    await writer.drain()
    return True


# ---------- the service ----------
def plane_row(p):
    d = {"hex": p.hex, "flight": p.flight, "alt": p.alt, "ground": p.ground, "gs": p.gs, "track": p.track,
         "vrate": p.vrate, "squawk": p.squawk, "lat": p.lat, "lon": p.lon, "seen": round(p.seen, 1),
         "type": p.type, "dist": None if p.dist is None else round(p.dist, 2),
         "bearing": None if p.bearing is None else round(p.bearing)}
    if p.emergency():
        d["emergency"] = p.emergency()
    return d


def snapshot_msg(snap, op="planes"):
    return {"op": op, "now": time.time(), "ok": snap.ok, "error": snap.error, "messages": snap.messages,
            "home": None if not snap.home else {"lat": snap.home[0], "lon": snap.home[1]},
            "planes": [plane_row(p) for p in snap.planes]}


class Link:
    def __init__(self, data_dir=DATA, json_dir=None):
        self.data_dir = data_dir
        self.tokens = Tokens(os.path.join(data_dir, "tokens.json"))
        self.json_dir = json_dir
        self.conns = set()

    def read(self):
        return wingspy_data.read(self.json_dir)

    def hello(self, rec):
        snap = self.read()
        return {"op": "hello", "ok": True, "proto": PROTO, "version": VERSION, "name": socket.gethostname(),
                "decoder": snap.ok, "home": None if not snap.home else {"lat": snap.home[0], "lon": snap.home[1]},
                "rates": list(RATES), "can_set_location": True}

    async def handle(self, reader, writer):
        peer = (writer.get_extra_info("peername") or ("?",))[0]
        log("connection from", peer)
        try:
            if not await handshake(reader, writer):
                log("not a /ws upgrade from", peer)
                writer.close()
                return
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        c = Conn(reader, writer)
        try:
            await self.session(c)
        except (Closed, asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError) as e:
            log("closed", peer, type(e).__name__, e)
        finally:
            self.conns.discard(c)
            c.close()

    async def session(self, c):
        # login: pair or hello within LOGIN_TIMEOUT
        raw = await asyncio.wait_for(c.recv(), LOGIN_TIMEOUT)
        try:
            req = json.loads(raw)
        except ValueError:
            await c.send({"op": "error", "error": "bad json"})
            return
        rid, op = req.get("id"), req.get("op")
        if self.tokens.locked():
            await c.send({"op": "error", "error": "too many tries, wait a minute", "re": rid})
            return
        if op == "pair":
            token = self.tokens.pair(req.get("code"), req.get("name"))
            if token:
                log("paired", repr(str(req.get("name"))[:40]))
                await c.send({"op": "paired", "token": token, "re": rid})
            else:
                log("pairing refused: bad or expired code")
                await c.send({"op": "error", "error": "bad or expired pairing code", "re": rid})
            return
        if op != "hello":
            await c.send({"op": "error", "error": "log in first", "re": rid})
            return
        rec = self.tokens.check(req.get("token"))
        if not rec:
            log("login refused: unknown token")
            await c.send({"op": "error", "error": "not paired", "re": rid})
            return
        self.tokens.save()                         # "last" seen time
        log("phone logged in:", rec["name"])
        rep = self.hello(rec)
        rep["re"] = rid
        await c.send(rep)
        self.conns.add(c)
        st = {"rate": 1, "paused": False, "name": rec.get("name", "phone")}
        pusher = asyncio.ensure_future(self.push(c, st))
        try:
            while True:
                raw = await asyncio.wait_for(c.recv(), IDLE_TIMEOUT)
                try:
                    req = json.loads(raw)
                except ValueError:
                    await c.send({"op": "error", "error": "bad json"})
                    continue
                await c.send(self.request(req, st))
                if req.get("op") == "bye":
                    return
        finally:
            pusher.cancel()

    def request(self, req, st):
        op, rid = req.get("op"), req.get("id")
        if op == "planes":
            rep = snapshot_msg(self.read())
        elif op == "rate":
            try:
                r = int(req.get("s", 1))
            except (TypeError, ValueError):
                r = 0
            if r not in RATES:
                rep = {"op": op, "error": "rate must be one of %s" % list(RATES)}
            else:
                st["rate"] = r
                rep = {"op": op, "ok": True, "s": r}
        elif op == "pause":
            st["paused"] = bool(req.get("on", True))
            rep = {"op": op, "ok": True, "on": st["paused"]}
        elif op == "set_location":
            rep = self.set_location(req, st)
        elif op == "ping":
            rep = {"op": op, "now": time.time()}
        elif op == "bye":
            rep = {"op": op, "ok": True}
        else:
            rep = {"op": op, "error": "unknown op"}
        rep["re"] = rid
        return rep

    def set_location(self, req, st):
        """Ask for a new receiver location. wingspy-link (user wingspy) only writes location.json; a root path unit
        (wingspy-location.path) applies it to the decoder's settings and restarts the decoder."""
        try:
            lat, lon = float(req.get("lat")), float(req.get("lon"))
        except (TypeError, ValueError):
            return {"op": "set_location", "error": "lat and lon must be numbers"}
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            return {"op": "set_location", "error": "location out of range"}
        lat, lon = round(lat, 4), round(lon, 4)          # about 10 m: plenty for distances
        path = os.path.join(self.data_dir, "location.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"lat": lat, "lon": lon, "requested": int(time.time()), "by": st.get("name", "phone")}, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        log("location set from", repr(st.get("name")))
        return {"op": "set_location", "ok": True, "lat": lat, "lon": lon, "pending": True}

    async def push(self, c, st):
        """Planes every st["rate"] seconds (unless paused), a ping every PING_EVERY seconds."""
        last_ping = time.time()
        try:
            while True:
                await asyncio.sleep(st["rate"])
                if not st["paused"]:
                    msg = snapshot_msg(self.read(), op="event")
                    msg["type"] = "planes"
                    await c.send(msg)
                if time.time() - last_ping > PING_EVERY:
                    await c.ping()
                    last_ping = time.time()
        except (asyncio.CancelledError, ConnectionError, asyncio.TimeoutError, OSError):
            pass

    # ---- local control (Unix socket) ----
    async def control(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            req = json.loads(line or b"{}")
            op = req.get("op")
            if op == "newcode":
                code = self.tokens.new_code()
                rep = {"ok": True, "code": code, "url": pair_url(code), "expires": CODE_TTL}
                log("pairing code made")
            elif op == "forget":
                n = self.tokens.forget_all()
                for c in list(self.conns):
                    c.close()
                rep = {"ok": True, "forgot": n}
                log("forgot", n, "phone(s)")
            elif op == "set_location":                  # from the screen app's Location card (F3)
                rep = self.set_location(req, {"name": "Pi screen"})
                rep["ok"] = bool(rep.get("ok"))
            elif op == "list":
                rep = {"ok": True, "phones": [{"name": r["name"], "created": r["created"], "last": r["last"]}
                                              for r in self.tokens.tokens.values()], "connected": len(self.conns)}
            else:
                rep = {"ok": False, "error": "unknown op"}
        except (ValueError, OSError, asyncio.TimeoutError) as e:
            rep = {"ok": False, "error": str(e)}
        writer.write((json.dumps(rep) + "\n").encode())
        try:
            await writer.drain()
        finally:
            writer.close()


def control_request(op, path=CTL, timeout=5, **extra):
    """Ask the running service over its Unix socket. Used by the ADS-B screen and wingspy-pair."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path)
        s.sendall((json.dumps(dict(extra, op=op)) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf or b"{}")
    finally:
        s.close()


async def serve(link, port=PORT, ctl=CTL):
    srv = await asyncio.start_server(link.handle, host="0.0.0.0", port=port, reuse_address=True)
    os.makedirs(os.path.dirname(ctl), exist_ok=True)
    if os.path.exists(ctl):
        os.unlink(ctl)
    csrv = await asyncio.start_unix_server(link.control, path=ctl)
    os.chmod(ctl, 0o660)                           # the screen app's group (bandwagon) may ask for pairing codes
    grp_name = os.environ.get("WINGSPY_LINK_CTL_GROUP", "")
    if grp_name:
        try:
            import grp
            os.chown(ctl, -1, grp.getgrnam(grp_name).gr_gid)
        except (KeyError, OSError) as e:
            log("control socket group %s: %s" % (grp_name, e))
    log("version", VERSION, "listening on port", port, "control", ctl)
    async with srv, csrv:
        await asyncio.gather(srv.serve_forever(), csrv.serve_forever())


def main():
    try:
        asyncio.run(serve(Link()))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
