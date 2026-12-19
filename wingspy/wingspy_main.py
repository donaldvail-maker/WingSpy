#!/usr/bin/env python3
"""ADS-B screen for the BandWagon launcher: a radar of the planes around you and a table of everything heard, from the
background decoder (wingspy-readsb). Receive only. Light on purpose for the Pi Zero 2 W: it redraws once a second, or
when you press something, and sleeps in between.

Dashboard layout in the style of MeshTerm's: a button strip on the left, radar with trails, a card for the selected
(or nearest) plane, receiver stats with a 30 minute traffic graph, and the plane table.

Keys: Up/Down select a plane, PgUp/PgDn page, + and - radar range, F2 pair a phone (shows a QR code for the WingSpy
iPhone app), F3 set the receiver location, F4 change the sort, F5 show labels, Esc quit to the launcher. Mouse: click
a plane on the radar or a row in the table, wheel changes the range, the buttons on the left strip are clickable."""
import json
import math
import os
import signal
import sys
import time

import pygame

import wingspy_data

VERSION = "0.4.1"
SW, SH = 1280, 720
# Dashboard palette, same family as MeshTerm's dashboard (minimal skin)
BG, PANEL, EDGE, GRID = (27, 31, 44), (37, 42, 58), (56, 62, 82), (58, 70, 96)
FG, DIM, FAINT = (226, 230, 244), (150, 158, 184), (104, 112, 138)
ACCENT, GREEN, AMBER, PURPLE, PINK = (120, 200, 245), (160, 214, 110), (236, 184, 110), (186, 160, 236), (236, 138, 170)
SEL, WARN, BAD = (255, 214, 90), (236, 184, 110), (240, 90, 100)
RADAR_IN, RADAR_OUT = (22, 30, 44), (32, 40, 58)
RANGES = [5, 10, 25, 50, 100, 200, 300]                   # radar radius in nautical miles
RAIL = 92                                                  # left button strip
RADAR_P = pygame.Rect(104, 64, 572, 644)                   # radar panel
RCX, RCY, RR = 390, 384, 268                               # radar centre and radius in pixels
SEL_P = pygame.Rect(688, 64, 284, 236)                     # selected / nearest plane card
RX_P = pygame.Rect(984, 64, 284, 236)                      # receiver card
TAB_P = pygame.Rect(688, 312, 580, 396)                    # plane table
TX, TY, ROWH = TAB_P.x + 18, TAB_P.y + 70, 27             # table left, first row, row height
COLS = [("CALLSIGN", 0), ("ALT FT", 128), ("KT", 228), ("NM", 284), ("DIR", 352), ("V/S", 408), ("SQK", 482)]
ROWS = 11
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
FKEYS = [("F2", "Pair", pygame.K_F2), ("F3", "Location", pygame.K_F3), ("F4", "Sort", pygame.K_F4),
         ("F5", "Labels", pygame.K_F5), ("+", "Zoom in", pygame.K_EQUALS), ("-", "Zoom out", pygame.K_MINUS),
         ("Esc", "Launcher", pygame.K_ESCAPE)]
FONT_DIR = "/usr/share/fonts/truetype/dejavu"
# plane silhouette, nose up, unit size
PLANE_SHAPE = [(0, -1), (0.11, -0.78), (0.12, -0.25), (0.95, 0.18), (0.95, 0.32), (0.12, 0.12), (0.09, 0.62),
               (0.38, 0.82), (0.38, 0.93), (0, 0.84)]
PLANE_SHAPE = PLANE_SHAPE + [(-x, y) for x, y in reversed(PLANE_SHAPE[1:-1])]
TRAIL_N, TRAIL_S = 16, 8                                   # trail points kept per plane, seconds between points


def log(*a):
    print("[wingspy %s]" % time.strftime("%H:%M:%S"), *a, flush=True)


ALT_STOPS = [(0, (120, 222, 120)), (5000, (160, 214, 110)), (10000, (236, 200, 100)), (20000, (120, 200, 245)),
             (30000, (140, 150, 250)), (40000, (200, 150, 240))]


def alt_rgb(alt):
    """Colour for an altitude: green low, amber, blue, violet high (smooth between the stops)."""
    if alt <= ALT_STOPS[0][0]:
        return ALT_STOPS[0][1]
    for (a0, c0), (a1, c1) in zip(ALT_STOPS, ALT_STOPS[1:]):
        if alt <= a1:
            k = (alt - a0) / (a1 - a0)
            return tuple(int(c0[i] + (c1[i] - c0[i]) * k) for i in range(3))
    return ALT_STOPS[-1][1]


def alt_color(p):
    if p.emergency():
        return BAD
    if p.ground:
        return DIM
    if p.alt is None:
        return FG
    return alt_rgb(p.alt)


def fmt_alt(p):
    if p.ground:
        return "ground"
    return "-" if p.alt is None else "{:,}".format(int(p.alt))


def fmt_vs(p):
    if p.vrate is None or abs(p.vrate) < 300:
        return ""
    return ("+" if p.vrate > 0 else "-") + "%d" % (abs(p.vrate) // 100 * 100)


def compass(b):
    return "" if b is None else COMPASS[int((b + 22.5) // 45) % 8]


class SysStats:
    """CPU use per core, memory and disk of the Pi, from /proc and statvfs. Cheap: read once a second."""

    def __init__(self, proc="/proc", disk="/"):
        self.proc, self.disk = proc, disk
        self.prev = {}
        self.cores = []                 # 0..100 per core
        self.mem = None                 # (used MB, total MB)
        self.dsk = None                 # (used GB, total GB)

    def update(self):
        try:
            cores = []
            with open(os.path.join(self.proc, "stat")) as f:
                for ln in f:
                    if not ln.startswith("cpu") or ln.startswith("cpu "):
                        continue
                    p = ln.split()
                    v = [int(x) for x in p[1:9]]
                    idle, total = v[3] + v[4], sum(v)
                    last = self.prev.get(p[0])
                    self.prev[p[0]] = (idle, total)
                    if last and total > last[1]:
                        cores.append(100.0 * (1 - (idle - last[0]) / (total - last[1])))
                    else:
                        cores.append(0.0)
            self.cores = cores
        except (OSError, ValueError, IndexError):
            self.cores = []
        try:
            m = {}
            with open(os.path.join(self.proc, "meminfo")) as f:
                for ln in f:
                    k, v = ln.split(":", 1)
                    m[k] = int(v.split()[0])
            self.mem = ((m["MemTotal"] - m["MemAvailable"]) / 1024, m["MemTotal"] / 1024)
        except (OSError, ValueError, KeyError):
            self.mem = None
        try:
            st = os.statvfs(self.disk)
            tot = st.f_blocks * st.f_frsize / 1e9
            self.dsk = (tot - st.f_bavail * st.f_frsize / 1e9, tot)
        except OSError:
            self.dsk = None


def load_color(pct):
    return GREEN if pct < 60 else (AMBER if pct < 85 else BAD)


def settings_path():
    """Where the screen remembers its view (zoom, sort, labels): the launcher's per-app data folder."""
    d = os.environ.get("BANDWAGON_APP_DATA") or os.path.join(os.path.expanduser("~"), ".config", "wingspy")
    return os.path.join(d, "screen.json")


def load_settings():
    try:
        with open(settings_path()) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(v):
    """Written atomically so a power cut never leaves half a file."""
    path = settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(v, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as e:
        log("could not save settings:", e)


def load_font(bold, size):
    path = os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
    try:
        return pygame.font.Font(path, size)
    except (OSError, pygame.error):
        return pygame.font.Font(None, int(size * 1.35))


class App:
    def __init__(self, scr):
        self.scr = scr
        self.f = {n: load_font(b, s) for n, (b, s) in {
            "hero": (True, 46), "big": (True, 30), "title": (True, 24), "mid": (False, 19), "midb": (True, 19),
            "sm": (False, 15), "smb": (True, 15), "tiny": (False, 12), "tinyb": (True, 12)}.items()}
        self.f_big, self.f_mid, self.f_sm = self.f["big"], self.f["mid"], self.f["sm"]
        self.trails = {}                # hex -> list of (lat, lon), oldest first
        self.sys = SysStats()
        self.sys.update()
        self.trail_t = 0.0
        self.history = []               # (time, planes heard) every 30 s, last 30 minutes, for the sparkline
        self.msg_rate = None            # messages a second
        self.last_msgs = None
        self.max_range = 0.0            # farthest plane seen since the app started (nm)
        self.radar_bg = {}              # cached radar background per range
        self.base = None                # cached screen background (panels)
        self.glyphs = {}                # (font, text, colour) -> rendered text, reused between frames
        self.boxes = {}                 # (w, h, rgba, radius, border) -> translucent rounded box
        self.trail_layer = None         # one transparent layer for all trails, cleared each frame
        cfg = load_settings()
        self.range_i = RANGES.index(cfg["range_nm"]) if cfg.get("range_nm") in RANGES else RANGES.index(50)
        self.sort_i = wingspy_data.SORTS.index(cfg["sort"]) if cfg.get("sort") in wingspy_data.SORTS else 0
        self.sel = None                 # hex of the selected plane
        self.top = 0                    # first table row shown
        self.labels = cfg.get("labels", True) is not False
        self.saved = self.view_settings()
        self.snap = None
        self.rows = []                  # planes in table order
        self.dots = []                  # (x, y, hex) of planes drawn on the radar, for clicks
        self.center = None
        self.pair = None                # (qr surface or None, url, error text, until) while the pairing card shows
        self.loc = None                 # {"text", "msg", "color", "close_at"} while the Location card shows
        self.fbar = []                  # (rect, key) of the function-key bar, for clicks

    # ---- data ----
    def refresh(self):
        self.snap = wingspy_data.read()
        self.rows = wingspy_data.sort_planes(self.snap.planes, wingspy_data.SORTS[self.sort_i])
        pos = [p for p in self.snap.planes if p.lat is not None]
        if self.snap.home:
            self.center = self.snap.home
        elif pos:                       # no location given: centre on the planes heard
            self.center = (sum(p.lat for p in pos) / len(pos), sum(p.lon for p in pos) / len(pos))
        if self.sel and not any(p.hex == self.sel for p in self.rows):
            self.sel = None
        self.track_stats(time.time())
        self.sys.update()

    def track_stats(self, now):
        s = self.snap
        if self.last_msgs is not None and s.messages >= self.last_msgs[1] and now > self.last_msgs[0]:
            self.msg_rate = (s.messages - self.last_msgs[1]) / (now - self.last_msgs[0])
        self.last_msgs = (now, s.messages)
        if not self.history or now - self.history[-1][0] >= 30:
            self.history = [h for h in self.history if now - h[0] <= 1800] + [(now, len(s.planes))]
        for p in s.planes:
            if p.dist is not None and p.lat is not None:
                self.max_range = max(self.max_range, p.dist)
        if now - self.trail_t >= TRAIL_S:
            self.trail_t = now
            live = set()
            for p in s.planes:
                if p.lat is None:
                    continue
                live.add(p.hex)
                t = self.trails.setdefault(p.hex, [])
                if not t or t[-1] != (p.lat, p.lon):
                    t.append((p.lat, p.lon))
                    del t[:-TRAIL_N]
            for h in list(self.trails):
                if h not in live:
                    del self.trails[h]

    def view_settings(self):
        return {"range_nm": RANGES[self.range_i], "sort": wingspy_data.SORTS[self.sort_i], "labels": self.labels}

    def remember(self):
        """Save the view when it changed, so zoom, sort and labels come back after a restart or reboot."""
        v = self.view_settings()
        if v != self.saved:
            save_settings(v)
            self.saved = v

    # ---- input ----
    def select_step(self, d):
        if not self.rows:
            return
        hexes = [p.hex for p in self.rows]
        i = hexes.index(self.sel) + d if self.sel in hexes else 0
        i = min(max(i, 0), len(hexes) - 1)
        self.sel = hexes[i]
        if i < self.top:
            self.top = i
        elif i >= self.top + ROWS:
            self.top = i - ROWS + 1

    def start_pairing(self):
        try:
            import wingspy_link
            rep = wingspy_link.control_request("newcode")
            if not rep.get("ok"):
                raise OSError(rep.get("error", "no code"))
            url, err = rep["url"], ""
        except Exception as e:                                       # service not running, no permission...
            url, err = "", "phone link not available (%s)" % e
            log("pairing:", e)
        surf = None
        if url:
            try:
                import qrcode
                q = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
                q.add_data(url)
                q.make(fit=True)
                m = q.get_matrix()
                cell = max(3, 400 // len(m))
                surf = pygame.Surface((len(m) * cell, len(m) * cell))
                surf.fill((255, 255, 255))
                for y, row in enumerate(m):
                    for x, on in enumerate(row):
                        if on:
                            surf.fill((0, 0, 0), (x * cell, y * cell, cell, cell))
            except ImportError:
                err = "QR library missing (python3-qrcode); pairing link: " + url
        self.pair = (surf, url, err, time.time() + 600)

    # ---- receiver location (F3) ----
    def open_location(self):
        h = self.snap.home if self.snap else None
        self.loc = {"text": "%.4f, %.4f" % h if h else "", "msg": "", "color": DIM, "close_at": 0}

    def save_location(self):
        st = self.loc
        try:
            parts = st["text"].replace(",", " ").split()
            if len(parts) != 2:
                raise ValueError
            lat, lon = float(parts[0]), float(parts[1])
        except ValueError:
            st.update(msg="Type latitude, longitude, e.g. 36.7468, -119.7726", color=WARN)
            return
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            st.update(msg="Latitude -90..90, longitude -180..180", color=WARN)
            return
        try:
            import wingspy_link
            rep = wingspy_link.control_request("set_location", lat=lat, lon=lon)
            if not rep.get("ok"):
                raise OSError(rep.get("error", "not accepted"))
        except Exception as e:                                       # phone link service not running...
            log("set location:", e)
            st.update(msg="Could not save (is wingspy-link running?): %s" % e, color=BAD)
            return
        log("location set to %.4f, %.4f" % (lat, lon))
        st.update(msg="Saved %.4f, %.4f. The decoder restarts (a few seconds)." % (lat, lon), color=(120, 220, 140),
                  close_at=time.time() + 3)

    def location_key(self, k, ch):
        st = self.loc
        if k == pygame.K_ESCAPE:
            self.loc = None
        elif k in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.save_location()
        elif k == pygame.K_BACKSPACE:
            st["text"] = st["text"][:-1]
        elif ch and ch in "0123456789.,- " and len(st["text"]) < 40:
            st["text"] += ch

    def key(self, k, ch=""):
        fkey = k in (pygame.K_F2, pygame.K_F3, pygame.K_F4, pygame.K_F5)
        if self.loc:
            if not fkey:
                self.location_key(k, ch)                     # the box keeps its own Enter/Esc/typing
                return None
            self.loc = None                                  # a function key closes the box; F3 just toggles it
            if k == pygame.K_F3:
                return None
        if self.pair:                                                # any key closes the pairing card
            self.pair = None
            if not fkey or k == pygame.K_F2:
                return None
        if k == pygame.K_F2:
            self.start_pairing()
            return None
        if k == pygame.K_F3:
            self.open_location()
            return None
        if k in (pygame.K_ESCAPE, pygame.K_q):
            return 0
        if k == pygame.K_DOWN:
            self.select_step(1)
        elif k == pygame.K_UP:
            self.select_step(-1)
        elif k == pygame.K_PAGEDOWN:
            self.select_step(ROWS)
        elif k == pygame.K_PAGEUP:
            self.select_step(-ROWS)
        elif k in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS):
            self.range_i = max(self.range_i - 1, 0)              # + zooms in
        elif k in (pygame.K_MINUS, pygame.K_KP_MINUS):
            self.range_i = min(self.range_i + 1, len(RANGES) - 1)
        elif k == pygame.K_F4:
            self.sort_i = (self.sort_i + 1) % len(wingspy_data.SORTS)
            self.rows = wingspy_data.sort_planes(self.rows, wingspy_data.SORTS[self.sort_i])
            self.top = 0
        elif k == pygame.K_F5:
            self.labels = not self.labels
        return None

    def click(self, x, y, button):
        if button == 1:
            for r, k in self.fbar:
                if k is not None and r.collidepoint(x, y):
                    return self.key(k)
        if self.loc:
            r = self.loc.get("rects", {})
            if r.get("save") and r["save"].collidepoint(x, y):
                self.save_location()
            elif r.get("cancel") and r["cancel"].collidepoint(x, y):
                self.loc = None
            return
        if self.pair:
            self.pair = None
            return
        if button == 4:
            self.range_i = max(self.range_i - 1, 0)
        elif button == 5:
            self.range_i = min(self.range_i + 1, len(RANGES) - 1)
        elif button == 1:
            if TAB_P.collidepoint(x, y) and y >= TY:
                i = self.top + (y - TY) // ROWH
                if 0 <= i < len(self.rows) and (y - TY) // ROWH < ROWS:
                    self.sel = self.rows[i].hex
            else:
                near = [(math.hypot(px - x, py - y), h) for px, py, h in self.dots]
                if near and min(near)[0] < 24:
                    self.sel = min(near)[1]
                    hexes = [p.hex for p in self.rows]
                    if self.sel in hexes:
                        i = hexes.index(self.sel)
                        if not self.top <= i < self.top + ROWS:
                            self.top = max(0, i - ROWS // 2)

    # ---- drawing ----
    def render(self, font, s, color):
        """Rendered text from a cache: most labels are the same every second, and rendering is the costly part."""
        key = (font, s, color)
        img = self.glyphs.get(key)
        if img is None:
            if len(self.glyphs) > 800:
                self.glyphs.clear()
            img = self.glyphs[key] = font.render(s, True, color)
        return img

    def box(self, w, h, rgba, radius, border=None):
        """A translucent rounded box, made once per size and colour."""
        key = (w, h, rgba, radius, border)
        b = self.boxes.get(key)
        if b is None:
            if len(self.boxes) > 300:
                self.boxes.clear()
            b = self.boxes[key] = pygame.Surface((w, h), pygame.SRCALPHA)
            pygame.draw.rect(b, rgba, (0, 0, w, h), border_radius=radius)
            if border:
                pygame.draw.rect(b, border, (0, 0, w, h), 2, border_radius=radius)
        return b

    def text(self, font, s, color, x, y, right=False, center=False):
        img = self.render(font, s, color)
        if center:
            self.scr.blit(img, (x - img.get_width() // 2, y))
        else:
            self.scr.blit(img, (x - img.get_width(), y) if right else (x, y))
        return img.get_width()

    def to_xy(self, lat, lon):
        rng = RANGES[self.range_i]
        clat, clon = self.center
        dy = (lat - clat) * 60.0                                       # nautical miles north
        dx = (lon - clon) * 60.0 * math.cos(math.radians(clat))       # nautical miles east
        return RCX + dx / rng * RR, RCY - dy / rng * RR

    def panel(self, surf, r, title, color, right=""):
        pygame.draw.rect(surf, PANEL, r, border_radius=10)
        pygame.draw.rect(surf, EDGE, r, 1, border_radius=10)
        if title:
            surf.blit(self.f["smb"].render(title, True, color), (r.x + 16, r.y + 12))

    def background(self):
        """Window background with the empty panels: drawn once and reused every frame."""
        if self.base is None:
            b = pygame.Surface((SW, SH))
            b.fill(BG)
            pygame.draw.rect(b, (31, 35, 50), (0, 0, RAIL, SH))
            pygame.draw.line(b, EDGE, (RAIL - 1, 0), (RAIL - 1, SH))
            self.panel(b, RADAR_P, "RADAR", ACCENT)
            self.panel(b, SEL_P, "", AMBER)
            self.panel(b, RX_P, "RECEIVER", GREEN)
            self.panel(b, TAB_P, "PLANES", PURPLE)
            self.base = b
        self.scr.blit(self.base, (0, 0))

    def draw_rail(self):
        """Left strip like MeshTerm's dashboard: logo, then one button per function key. All clickable."""
        cx = RAIL // 2
        self.draw_icon_plane(cx, 30, 15, ACCENT, 0)
        self.text(self.f["tinyb"], "WingSpy", ACCENT, cx, 50, center=True)
        y, step, self.fbar = 76, 88, []
        mp = pygame.mouse.get_pos() if pygame.mouse.get_focused() else (-1, -1)
        for k, lab, code in FKEYS:
            if k == "F4":
                lab = wingspy_data.SORTS[self.sort_i].capitalize()
            elif k == "F5":
                lab = "Labels " + ("on" if self.labels else "off")
            r = pygame.Rect(8, y, RAIL - 16, step - 10)
            on = (k == "F2" and self.pair) or (k == "F3" and self.loc) or (k == "F5" and self.labels)
            if on or r.collidepoint(mp):
                self.scr.blit(self.box(r.w, r.h, (*ACCENT, 40 if on else 18), 14, (*ACCENT, 120) if on else None),
                              r.topleft)
            col = ACCENT if on else DIM
            self.rail_icon(k, r.centerx, r.y + 30, col)
            self.text(self.f["tiny"], lab, col, r.centerx, r.y + 52, center=True)
            self.text(self.f["tiny"], k, FAINT, r.right - 6, r.y + 4, right=True)
            self.fbar.append((r, code))
            y += step
        self.text(self.f["tiny"], "v" + VERSION, FAINT, cx, SH - 20, center=True)

    def rail_icon(self, k, x, y, c):
        d = pygame.draw
        if k == "F2":                                                   # QR code
            for ox, oy in ((-11, -11), (3, -11), (-11, 3)):
                d.rect(self.scr, c, (x + ox, y + oy, 9, 9), 2)
            d.rect(self.scr, c, (x + 4, y + 4, 3, 3))
            d.rect(self.scr, c, (x + 9, y + 9, 3, 3))
            d.rect(self.scr, c, (x + 4, y + 9, 3, 3))
        elif k == "F3":                                                 # map pin
            d.circle(self.scr, c, (x, y - 4), 8, 2)
            d.polygon(self.scr, c, [(x - 7, y), (x + 7, y), (x, y + 12)])
            d.circle(self.scr, c, (x, y - 4), 3)
        elif k == "F4":                                                 # sort bars
            for i, w in enumerate((22, 16, 10)):
                d.rect(self.scr, c, (x - 11, y - 9 + i * 8, w, 4), border_radius=2)
        elif k == "F5":                                                 # tag
            d.rect(self.scr, c, (x - 12, y - 7, 24, 14), 2, border_radius=4)
            d.line(self.scr, c, (x - 7, y), (x + 7, y), 2)
        elif k in ("+", "-"):                                           # magnifier
            d.circle(self.scr, c, (x - 3, y - 3), 9, 2)
            d.line(self.scr, c, (x + 4, y + 4), (x + 11, y + 11), 3)
            d.line(self.scr, c, (x - 7, y - 3), (x + 1, y - 3), 2)
            if k == "+":
                d.line(self.scr, c, (x - 3, y - 7), (x - 3, y + 1), 2)
        else:                                                           # back arrow
            d.line(self.scr, c, (x - 10, y), (x + 10, y), 3)
            d.polygon(self.scr, c, [(x - 12, y), (x - 4, y - 7), (x - 4, y + 7)])

    def pill(self, x, y, s, color, dot=True):
        img = self.render(self.f["tinyb"], s, color)
        w = img.get_width() + (30 if dot else 18)
        r = pygame.Rect(x, y, w, 22)
        self.scr.blit(self.box(r.w, r.h, (*color, 38), 11), r.topleft)
        if dot:
            pygame.draw.circle(self.scr, color, (x + 12, y + 11), 4)
        self.scr.blit(img, (x + (22 if dot else 9), y + 4))
        return r.right + 8

    def draw_header(self):
        s = self.snap
        x = RAIL + 16
        x += self.text(self.f["big"], "WingSpy", FG, x, 14) + 18
        if s.ok:
            x = self.pill(x, 22, "DECODER OK", GREEN)
        else:
            x = self.pill(x, 22, "NO DATA" if s.age is None else "DECODER STALE", BAD)
        x = self.pill(x, 22, "1090 MHz", DIM, dot=False)
        x = self.pill(x, 22, "LOCATION SET" if s.home else "NO LOCATION  F3", GREEN if s.home else AMBER)
        if not s.ok and s.error:
            self.text(self.f["sm"], s.error, WARN, x + 4, 25)
            x += self.f["sm"].size(s.error)[0] + 8
        t = time.localtime()
        clock = time.strftime("%I:%M %p", t).lstrip("0")
        w = self.text(self.f["big"], clock, FG, SW - 16, 14, right=True)
        w += 16 + self.text(self.f["midb"], time.strftime("%a %b %d", t).replace(" 0", " "), DIM, SW - 32 - w, 22,
                            right=True)
        self.draw_sys(x + 12, SW - 16 - w - 28)

    def draw_sys(self, left, right):
        """Pi load in the free space of the top bar: a bar per CPU core, then memory and disk. Leaves out what
        does not fit."""
        st, y = self.sys, 13
        parts = []
        if st.cores:
            parts.append(("cpu", 14 * len(st.cores) + 8))
        if st.mem:
            parts.append(("mem", 124))
        if st.dsk:
            parts.append(("dsk", 100))
        while parts and sum(w for _, w in parts) + 18 * (len(parts) - 1) > right - left:
            parts.pop()
        x = right - sum(w for _, w in parts) - 18 * max(0, len(parts) - 1)
        for kind, w in parts:
            if kind == "cpu":
                avg = sum(st.cores) / len(st.cores)
                self.text(self.f["tinyb"], "CPU", FAINT, x, y)
                self.text(self.f["tinyb"], "%d%%" % round(avg), load_color(avg), x + w, y, right=True)
                for i, pct in enumerate(st.cores):
                    bx = x + i * 14
                    pygame.draw.rect(self.scr, (48, 54, 72), (bx, y + 17, 10, 20), border_radius=2)
                    h = max(1, int(20 * min(100, pct) / 100))
                    pygame.draw.rect(self.scr, load_color(pct), (bx, y + 37 - h, 10, h), border_radius=2)
            else:
                used, tot = st.mem if kind == "mem" else st.dsk
                pct = 100 * used / tot if tot else 0
                lab = "RAM" if kind == "mem" else "DISK"
                val = ("%d/%d MB" % (used, tot)) if kind == "mem" else ("%.0f/%.0f GB" % (used, tot))
                self.text(self.f["tinyb"], lab, FAINT, x, y)
                self.text(self.f["tinyb"], val, FG, x + w, y, right=True)
                pygame.draw.rect(self.scr, (48, 54, 72), (x, y + 24, w, 8), border_radius=4)
                pygame.draw.rect(self.scr, load_color(pct), (x, y + 24, max(4, int(w * min(100, pct) / 100)), 8),
                                 border_radius=4)
            x += w + 18

    # ---- radar ----
    def radar_background(self):
        rng = RANGES[self.range_i]
        bg = self.radar_bg.get(rng)
        if bg is not None:
            return bg
        size = 2 * RR + 80
        o = size // 2
        bg = pygame.Surface((size, size), pygame.SRCALPHA)
        for i in range(RR, 0, -4):                                     # soft radial shading, darker in the middle
            k = i / RR
            c = tuple(int(RADAR_IN[j] + (RADAR_OUT[j] - RADAR_IN[j]) * k ** 2) for j in range(3))
            pygame.draw.circle(bg, c, (o, o), i)
        for frac in (0.25, 0.5, 0.75):
            n = int(2 * math.pi * RR * frac / 6)
            for a in range(0, n, 2):                                    # dotted inner rings
                t0 = 2 * math.pi * a / n
                p = (o + RR * frac * math.sin(t0), o - RR * frac * math.cos(t0))
                pygame.draw.circle(bg, GRID, (int(p[0]), int(p[1])), 1)
        pygame.draw.circle(bg, (78, 92, 124), (o, o), RR, 2)
        for deg in range(0, 360, 5):                                    # compass ticks on the rim
            t0 = math.radians(deg)
            ln = 10 if deg % 30 == 0 else (6 if deg % 10 == 0 else 3)
            a = (o + RR * math.sin(t0), o - RR * math.cos(t0))
            b = (o + (RR - ln) * math.sin(t0), o - (RR - ln) * math.cos(t0))
            pygame.draw.line(bg, (96, 110, 146) if deg % 30 == 0 else GRID, a, b, 2 if deg % 30 == 0 else 1)
        for deg in range(0, 360, 30):
            t0 = math.radians(deg)
            lbl = {0: "N", 90: "E", 180: "S", 270: "W"}.get(deg, "%03d" % deg)
            f = self.f["smb"] if len(lbl) == 1 else self.f["tiny"]
            img = f.render(lbl, True, FG if len(lbl) == 1 else FAINT)
            p = (o + (RR + 18) * math.sin(t0), o - (RR + 18) * math.cos(t0))
            bg.blit(img, img.get_rect(center=(int(p[0]), int(p[1]))))
        for frac in (0.25, 0.5, 0.75, 1.0):                             # range labels along the NE diagonal
            img = self.f["tiny"].render("%g nm" % (rng * frac), True, FAINT)
            p = (o + RR * frac * 0.7071 + 4, o - RR * frac * 0.7071 - 2)
            bg.blit(img, img.get_rect(bottomleft=(int(p[0]), int(p[1]))))
        self.radar_bg = {rng: bg}
        return bg

    def draw_radar(self):
        rng = RANGES[self.range_i]
        bg = self.radar_background()
        self.scr.blit(bg, (RCX - bg.get_width() // 2, RCY - bg.get_height() // 2))
        self.text(self.f["smb"], "%g nm" % rng, FG, RADAR_P.right - 16, RADAR_P.y + 12, right=True)
        self.text(self.f["tiny"], "+ / - zoom", FAINT, RADAR_P.right - 16 - self.f["smb"].size("%g nm" % rng)[0] - 10,
                  RADAR_P.y + 14, right=True)
        self.draw_legend()
        self.dots = []
        if not self.center:
            self.text(self.f_mid, "no positions yet", DIM, RCX, RCY + 24, center=True)
            return
        if self.snap.home:
            pygame.draw.circle(self.scr, (*ACCENT,), (RCX, RCY), 5)
            pygame.draw.circle(self.scr, ACCENT, (RCX, RCY), 10, 1)
        else:
            pygame.draw.circle(self.scr, FAINT, (RCX, RCY), 3)
            self.text(self.f["tiny"], "No receiver location: centred on the planes. F3 sets it.", AMBER, RCX,
                      RADAR_P.y + 38, center=True)
        planes = [p for p in self.snap.planes if p.lat is not None]
        drawn = []
        for p in planes:
            x, y = self.to_xy(p.lat, p.lon)
            if math.hypot(x - RCX, y - RCY) > RR - 4:
                continue
            drawn.append((p, x, y))
            self.dots.append((x, y, p.hex))
        if self.trail_layer is None:
            self.trail_layer = pygame.Surface((2 * RR, 2 * RR), pygame.SRCALPHA)
        trail = self.trail_layer                                         # all trails on one layer, faded
        trail.fill((0, 0, 0, 0))
        ox, oy = RCX - RR, RCY - RR
        for p, x, y in drawn:
            pts = [self.to_xy(*ll) for ll in self.trails.get(p.hex, [])] + [(x, y)]
            if len(pts) > 1:
                c = SEL if p.hex == self.sel else alt_color(p)
                n = len(pts)
                for i in range(n - 1):
                    a = int(40 + 150 * (i + 1) / n)
                    pygame.draw.line(trail, (*c, a), (pts[i][0] - ox, pts[i][1] - oy),
                                     (pts[i + 1][0] - ox, pts[i + 1][1] - oy), 2)
        self.scr.blit(trail, (ox, oy))
        selected = None
        for p, x, y in drawn:
            if p.hex == self.sel:
                selected = (p, x, y)
                continue
            self.draw_icon_plane(x, y, 10, alt_color(p), p.track)
        if self.labels:
            boxes = []
            if selected:                                                # keep the selected plane's tag clear
                p, x, y = selected
                w = self.f["tinyb"].size(p.label() + ("" if p.alt is None else "  000"))[0]
                boxes.append(pygame.Rect(int(x) + 12, int(y) - 22, w + 12, 18))
            for p, x, y in sorted(drawn, key=lambda d: d[0].dist if d[0].dist is not None else 999):
                if p.hex != self.sel:
                    self.draw_tag(p, x, y, alt_color(p), boxes)
        if selected:
            p, x, y = selected
            pygame.draw.circle(self.scr, SEL, (int(x), int(y)), 17, 2)
            self.draw_icon_plane(x, y, 12, SEL, p.track)
            self.draw_tag(p, x, y, SEL, [], force=True)

    def draw_icon_plane(self, x, y, size, color, track):
        if track is None and size < 14:
            pygame.draw.circle(self.scr, color, (int(x), int(y)), 4)
            return
        t = math.radians(track or 0)
        ct, st = math.cos(t), math.sin(t)
        pts = [(x + size * (px * ct - py * st), y + size * (px * st + py * ct)) for px, py in PLANE_SHAPE]
        pygame.draw.polygon(self.scr, color, pts)
        pygame.draw.polygon(self.scr, (15, 18, 28), pts, 1)

    def draw_tag(self, p, x, y, color, boxes, force=False):
        """Callsign and flight level on a small dark tag next to the plane; skipped when it would overlap another."""
        fl = "" if p.alt is None else "  %03d" % (p.alt // 100)
        img = self.render(self.f["tinyb"], p.label() + fl, color)
        r = pygame.Rect(int(x) + 12, int(y) - 22, img.get_width() + 12, 18)
        if not force:
            if math.hypot(r.right - RCX, r.centery - RCY) > RR - 6 or r.collidelist(boxes) >= 0:
                return
        boxes.append(r)
        self.scr.blit(self.box(r.w, r.h, (12, 15, 24, 200), 5), r.topleft)
        self.scr.blit(img, (r.x + 6, r.y + 2))

    def draw_legend(self):
        x0, y0, w = RADAR_P.x + 70, RADAR_P.bottom - 26, RADAR_P.w - 140
        self.text(self.f["tiny"], "ALT", FAINT, x0 - 10, y0 - 4, right=True)
        for i in range(w):
            c = alt_rgb(40000 * i / w)
            pygame.draw.line(self.scr, c, (x0 + i, y0), (x0 + i, y0 + 5))
        for a in (0, 10000, 20000, 30000, 40000):
            xx = x0 + int(w * a / 40000)
            self.text(self.f["tiny"], "%dk" % (a // 1000) if a else "0", FAINT, xx, y0 + 7, center=True)

    # ---- cards ----
    def focus_plane(self):
        p = next((q for q in self.rows if q.hex == self.sel), None)
        if p:
            return p, "SELECTED"
        near = [q for q in self.rows if q.dist is not None]
        if near:
            return min(near, key=lambda q: q.dist), "NEAREST"
        return (self.rows[0], "LATEST") if self.rows else (None, "SELECTED")

    def draw_selected(self):
        r = SEL_P
        p, title = self.focus_plane()
        self.text(self.f["smb"], title, AMBER, r.x + 16, r.y + 12)
        if not p:
            self.text(self.f_mid, "Click a plane or use Up/Down", DIM, r.x + 16, r.y + 60)
            return
        c = SEL if title == "SELECTED" else ACCENT
        self.text(self.f["tiny"], p.hex.upper() + ("  " + p.type if p.type else ""), FAINT, r.right - 16, r.y + 14, right=True)
        self.text(self.f["big"], p.label(), c, r.x + 16, r.y + 36)
        if p.emergency():
            self.text(self.f["smb"], p.emergency(), BAD, r.right - 16, r.y + 46, right=True)
        alt = "GROUND" if p.ground else ("-" if p.alt is None else "{:,}".format(int(p.alt)))
        w = self.text(self.f["hero"], alt, alt_color(p), r.x + 14, r.y + 72)
        if not p.ground and p.alt is not None:
            self.text(self.f["mid"], "ft", DIM, r.x + 20 + w, r.y + 96)
        vs = p.vrate or 0
        if abs(vs) >= 300:
            ax, ay = r.right - 30, r.y + 100
            d = -1 if vs > 0 else 1
            pygame.draw.polygon(self.scr, GREEN if vs > 0 else PINK, [(ax - 8, ay - 4 * d), (ax + 8, ay - 4 * d), (ax, ay + 8 * d)])
        rows = [("SPEED", "-" if p.gs is None else "%d kt" % p.gs),
                ("TRACK", "-" if p.track is None else "%03d°" % p.track),
                ("V/S", ("%+d" % (vs // 100 * 100)) + " fpm" if vs else "level"),
                ("RANGE", "-" if p.dist is None else "%.1f nm %s" % (p.dist, compass(p.bearing))),
                ("SQUAWK", p.squawk or "-"), ("HEARD", "%.0f s ago" % p.seen)]
        for i, (k, v) in enumerate(rows):
            x = r.x + 16 + (i % 2) * 136
            y = r.y + 128 + (i // 2) * 34
            self.text(self.f["tinyb"], k, FAINT, x, y)
            self.text(self.f["smb"], v, FG, x, y + 13)

    def draw_receiver(self):
        r, s = RX_P, self.snap
        self.text(self.f["tiny"], "since start", FAINT, r.right - 16, r.y + 14, right=True)
        w = self.text(self.f["hero"], str(len(s.planes)), GREEN, r.x + 14, r.y + 32)
        self.text(self.f["mid"], "planes", DIM, r.x + 22 + w, r.y + 44)
        self.text(self.f["sm"], "%d on radar" % s.with_pos, DIM, r.x + 22 + w, r.y + 66)
        g = pygame.Rect(r.x + 16, r.y + 98, r.w - 32, 40)              # plane count, last 30 minutes
        pygame.draw.rect(self.scr, (30, 34, 48), g, border_radius=6)
        h = self.history
        if len(h) > 1:
            top = max(5, max(v for _, v in h))
            t1 = h[-1][0]
            pts = [(g.right - 4 - (t1 - t) / 1800 * (g.w - 8), g.bottom - 4 - v / top * (g.h - 10)) for t, v in h]
            pygame.draw.polygon(self.scr, (52, 66, 54), [(pts[0][0], g.bottom - 2)] + pts + [(pts[-1][0], g.bottom - 2)])
            pygame.draw.lines(self.scr, GREEN, False, pts, 2)
        self.text(self.f["tiny"], "30 min", FAINT, g.x + 4, g.bottom + 2)
        self.text(self.f["tiny"], "now", FAINT, g.right - 4, g.bottom + 2, right=True)
        r8 = self.msg_rate
        rate = "-" if r8 is None else ("%.1f" % r8 if r8 < 10 else "{:,}".format(int(r8)))
        stats = [("MSG/S", rate), ("MAX RANGE", "%.0f nm" % self.max_range if self.max_range else "-"),
                 ("LOCATION", "%.3f, %.3f" % s.home if s.home else "not set")]
        for i, (k, v) in enumerate(stats):
            y = r.y + 164 + i * 22
            self.text(self.f["tinyb"], k, FAINT, r.x + 16, y + 2)
            self.text(self.f["smb"], v, FG if v not in ("-", "not set") else AMBER, r.right - 16, y, right=True)

    def draw_table(self):
        r = TAB_P
        n = len(self.rows)
        self.text(self.f["tiny"], "sorted by %s  (F4)" % wingspy_data.SORTS[self.sort_i], FAINT, r.right - 16, r.y + 14, right=True)
        for name, dx in COLS:
            self.text(self.f["tinyb"], name, FAINT, TX + dx + (14 if name == "CALLSIGN" else 0), r.y + 44)
        pygame.draw.line(self.scr, EDGE, (r.x + 12, r.y + 62), (r.right - 12, r.y + 62))
        self.top = min(self.top, max(0, n - ROWS))
        for i, p in enumerate(self.rows[self.top:self.top + ROWS]):
            y = TY + i * ROWH
            if p.hex == self.sel:
                pygame.draw.rect(self.scr, (70, 62, 34), (r.x + 8, y - 4, r.w - 16, ROWH - 2), border_radius=6)
            elif i % 2:
                pygame.draw.rect(self.scr, (41, 46, 63), (r.x + 8, y - 4, r.w - 16, ROWH - 2), border_radius=6)
            c = alt_color(p)
            pygame.draw.circle(self.scr, c, (TX + 4, y + 9), 5)
            tc = SEL if p.hex == self.sel else FG
            cells = [p.label(), fmt_alt(p), "" if p.gs is None else "%d" % p.gs,
                     "" if p.dist is None else "%.1f" % p.dist, compass(p.bearing), fmt_vs(p), p.squawk or ""]
            for (name, dx), v in zip(COLS, cells):
                if name == "CALLSIGN":
                    self.text(self.f["smb"], v, tc, TX + dx + 14, y)
                elif name == "ALT FT":
                    self.text(self.f["sm"], v, c if p.hex != self.sel else tc, TX + dx, y + 1)
                elif name == "V/S" and v:
                    self.text(self.f["sm"], v, GREEN if v[0] == "+" else PINK, TX + dx, y + 1)
                elif name == "SQK" and p.emergency():
                    self.text(self.f["smb"], v, BAD, TX + dx, y)
                else:
                    self.text(self.f["sm"], v, DIM if p.hex != self.sel else tc, TX + dx, y + 1)
        if n > ROWS:
            self.text(self.f["tiny"], "%d-%d of %d   PgUp/PgDn" % (self.top + 1, min(self.top + ROWS, n), n), FAINT,
                      r.right - 16, r.bottom - 22, right=True)
        if not self.rows:
            self.text(self.f_mid, "Listening on 1090 MHz..." if self.snap.ok else "Waiting for the decoder",
                      DIM, TX, TY + 10)

    # ---- overlays ----
    def card(self, r, title):
        self.scr.blit(self.box(SW, SH, (8, 10, 18, 150), 0), (0, 0))
        pygame.draw.rect(self.scr, PANEL, r, border_radius=14)
        pygame.draw.rect(self.scr, ACCENT, r, 2, border_radius=14)
        self.text(self.f["big"], title, FG, r.x + 24, r.y + 18)

    def draw_pairing(self):
        surf, url, err, until = self.pair
        if time.time() > until:
            self.pair = None
            return
        card = pygame.Rect(SW // 2 - 300, 70, 600, 580)
        self.card(card, "Pair a phone")
        if surf:
            q = pygame.Rect(0, 0, surf.get_width() + 24, surf.get_height() + 24)
            q.midtop = (card.centerx, card.y + 70)
            pygame.draw.rect(self.scr, (255, 255, 255), q, border_radius=10)
            self.scr.blit(surf, (q.x + 12, q.y + 12))
            left = int(until - time.time())
            self.text(self.f["sm"], "Scan with the WingSpy app on your iPhone.", FG, card.centerx, card.bottom - 76, center=True)
            self.text(self.f["sm"], "Single use, expires in %d:%02d." % (left // 60, left % 60), DIM, card.centerx,
                      card.bottom - 54, center=True)
        else:
            self.text(self.f_mid, err[:60], WARN, card.x + 24, card.y + 90)
            if len(err) > 60:
                self.text(self.f_sm, err[60:150], WARN, card.x + 24, card.y + 120)
        self.text(self.f["tiny"], "Any key or click closes this", FAINT, card.centerx, card.bottom - 26, center=True)

    def draw_location(self):
        st = self.loc
        if st["close_at"] and time.time() > st["close_at"]:
            self.loc = None
            return
        card = pygame.Rect(SW // 2 - 320, 180, 640, 320)
        self.card(card, "Receiver location")
        h = self.snap.home if self.snap else None
        self.text(self.f_sm, "Now: " + ("%.4f, %.4f" % h if h else "not set"), DIM, card.x + 24, card.y + 64)
        self.text(self.f_sm, "Latitude, longitude in degrees (south and west are negative):", DIM, card.x + 24, card.y + 92)
        box = pygame.Rect(card.x + 24, card.y + 118, card.w - 48, 50)
        pygame.draw.rect(self.scr, BG, box, border_radius=8)
        pygame.draw.rect(self.scr, SEL, box, 2, border_radius=8)
        w = self.text(self.f_big, st["text"], FG, box.x + 14, box.y + 8)
        if int(time.time() * 2) % 2 == 0:
            pygame.draw.line(self.scr, FG, (box.x + 18 + w, box.y + 10), (box.x + 18 + w, box.bottom - 10), 2)
        if st["msg"]:
            self.text(self.f_sm, st["msg"][:80], st["color"], card.x + 24, card.y + 182)
        save = pygame.Rect(card.right - 284, card.bottom - 70, 120, 44)
        cancel = pygame.Rect(card.right - 144, card.bottom - 70, 120, 44)
        pygame.draw.rect(self.scr, ACCENT, save, border_radius=10)
        img = self.f["midb"].render("Save", True, BG)
        self.scr.blit(img, img.get_rect(center=save.center))
        pygame.draw.rect(self.scr, DIM, cancel, 2, border_radius=10)
        img = self.f["midb"].render("Cancel", True, DIM)
        self.scr.blit(img, img.get_rect(center=cancel.center))
        st["rects"] = {"save": save, "cancel": cancel}
        self.text(self.f["tiny"], "Enter saves, Esc cancels", FAINT, card.x + 24, card.bottom - 54)

    def draw(self):
        self.background()
        self.draw_rail()
        self.draw_header()
        self.draw_radar()
        self.draw_selected()
        self.draw_receiver()
        self.draw_table()
        if self.pair:
            self.draw_pairing()
        if self.loc:
            self.draw_location()
        pygame.display.flip()


def main():
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    pygame.display.init()                 # display and fonts only: no audio mixer
    pygame.font.init()
    dummy = os.environ.get("SDL_VIDEODRIVER") == "dummy"
    try:
        # On a monitor that is already 1280x720 draw straight to it; scaling (SCALED) needs a GL context and a
        # texture upload every frame, which costs memory and CPU on a Pi Zero. WINGSPY_SCALED=1 forces scaling.
        native = False
        try:
            native = (SW, SH) in pygame.display.get_desktop_sizes()
        except (AttributeError, pygame.error):
            pass
        flags = 0 if dummy else (pygame.FULLSCREEN if native and os.environ.get("WINGSPY_SCALED") != "1"
                                 else pygame.FULLSCREEN | pygame.SCALED)
        scr = pygame.display.set_mode((SW, SH), flags)
    except pygame.error as e:
        log("display open failed:", e)
        return 2
    pygame.display.set_caption("ADS-B")
    pygame.mouse.set_visible(True)
    log("start version", VERSION, "display", scr.get_size(), pygame.display.get_driver())
    app = App(scr)
    t0 = time.time()
    autoquit = float(os.environ.get("WINGSPY_AUTOQUIT", "0") or 0)
    shot = os.environ.get("WINGSPY_SHOT", "")
    sel = os.environ.get("WINGSPY_SELECT", "")
    next_refresh = 0.0
    code = None
    while code is None and not stop["flag"]:
        now = time.time()
        dirty = False
        if now >= next_refresh:
            app.refresh()
            if sel and app.sel is None:
                app.sel = sel
            next_refresh = now + 1.0
            dirty = True
        ev = pygame.event.wait(int(max(10, (next_refresh - time.time()) * 1000)))
        evs = [ev] + pygame.event.get() if ev.type != pygame.NOEVENT else []
        for e in evs:
            if e.type == pygame.QUIT:
                code = 0
            elif e.type == pygame.KEYDOWN:
                code = app.key(e.key, e.unicode)
                app.remember()
                dirty = True
            elif e.type == pygame.MOUSEBUTTONDOWN:
                code = app.click(e.pos[0], e.pos[1], e.button)
                app.remember()
                dirty = True
        if dirty and code is None:
            app.draw()
        if shot and time.time() - t0 > float(os.environ.get("WINGSPY_SHOT_AT", "1.5")):
            pygame.image.save(scr, shot)
            log("screenshot saved")
            shot = ""
        if autoquit and time.time() - t0 > autoquit:
            code = 0
    log("exit", code or 0)
    pygame.quit()
    return code or 0


if __name__ == "__main__":
    sys.exit(main())
