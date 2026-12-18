#!/usr/bin/env python3
"""ADS-B screen for the BandWagon launcher: a radar of the planes around you and a table of everything heard, from the
background decoder (adsb-readsb). Receive only. Light on purpose for the Pi Zero 2 W: it redraws once a second, or
when you press something, and sleeps in between.

Keys: Up/Down select a plane, PgUp/PgDn page, + and - radar range, F2 pair a phone (shows a QR code for the WingSpy
iPhone app), F3 set the receiver location, F4 change the sort, F5 show labels, Esc quit to the launcher. Mouse: click
a plane on the radar or a row in the table, wheel changes the range, the function-key bar at the bottom is clickable."""
import math
import os
import signal
import sys
import time

import pygame

import adsb_data

VERSION = "0.2.2"
SW, SH = 1280, 720
BG, PANEL, GRID, FG, DIM = (10, 14, 22), (18, 24, 36), (40, 56, 80), (225, 232, 245), (125, 138, 160)
ACCENT, SEL, WARN, BAD = (90, 200, 250), (255, 214, 90), (240, 170, 90), (240, 80, 80)
RANGES = [5, 10, 25, 50, 100, 200, 300]                   # radar radius in nautical miles
RCX, RCY, RR = 340, 342, 252                              # radar centre and radius in pixels
TX, TY, ROWH = 690, 104, 26                                # table left, first row, row height
COLS = [("Callsign", 0), ("Alt ft", 120), ("Kt", 215), ("NM", 270), ("Dir", 330), ("V/S", 385), ("Sqk", 440),
        ("Hex", 500)]
ROWS = 19
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
FKEYS = [("F2", "Pair phone", pygame.K_F2), ("F3", "Location", pygame.K_F3), ("F4", "Sort", pygame.K_F4),
         ("F5", "Labels", pygame.K_F5), ("+/-", "Range", None), ("Esc", "Launcher", pygame.K_ESCAPE)]


def log(*a):
    print("[adsb %s]" % time.strftime("%H:%M:%S"), *a, flush=True)


def alt_color(p):
    if p.emergency():
        return BAD
    if p.ground:
        return DIM
    if p.alt is None:
        return FG
    if p.alt < 10000:
        return (120, 220, 140)
    if p.alt < 25000:
        return ACCENT
    return (200, 180, 255)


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


class App:
    def __init__(self, scr):
        self.scr = scr
        self.f_big, self.f_mid, self.f_sm = (pygame.font.Font(None, n) for n in (44, 28, 22))
        self.range_i = RANGES.index(50)
        self.sort_i = 0
        self.sel = None                 # hex of the selected plane
        self.top = 0                    # first table row shown
        self.labels = True
        self.snap = None
        self.rows = []                  # planes in table order
        self.dots = []                  # (x, y, hex) of planes drawn on the radar, for clicks
        self.center = None
        self.pair = None                # (qr surface or None, url, error text, until) while the pairing card shows
        self.loc = None                 # {"text", "msg", "color", "close_at"} while the Location card shows
        self.fbar = []                  # (rect, key) of the function-key bar, for clicks

    # ---- data ----
    def refresh(self):
        self.snap = adsb_data.read()
        self.rows = adsb_data.sort_planes(self.snap.planes, adsb_data.SORTS[self.sort_i])
        pos = [p for p in self.snap.planes if p.lat is not None]
        if self.snap.home:
            self.center = self.snap.home
        elif pos:                       # no location given: centre on the planes heard
            self.center = (sum(p.lat for p in pos) / len(pos), sum(p.lon for p in pos) / len(pos))
        if self.sel and not any(p.hex == self.sel for p in self.rows):
            self.sel = None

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
            import adsb_link
            rep = adsb_link.control_request("newcode")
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
            import adsb_link
            rep = adsb_link.control_request("set_location", lat=lat, lon=lon)
            if not rep.get("ok"):
                raise OSError(rep.get("error", "not accepted"))
        except Exception as e:                                       # phone link service not running...
            log("set location:", e)
            st.update(msg="Could not save (is adsb-link running?): %s" % e, color=BAD)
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
            self.sort_i = (self.sort_i + 1) % len(adsb_data.SORTS)
            self.rows = adsb_data.sort_planes(self.rows, adsb_data.SORTS[self.sort_i])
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
            if x >= TX and y >= TY:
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
    def text(self, font, s, color, x, y, right=False):
        img = font.render(s, True, color)
        self.scr.blit(img, (x - img.get_width(), y) if right else (x, y))
        return img.get_width()

    def to_xy(self, lat, lon):
        rng = RANGES[self.range_i]
        clat, clon = self.center
        dy = (lat - clat) * 60.0                                       # nautical miles north
        dx = (lon - clon) * 60.0 * math.cos(math.radians(clat))       # nautical miles east
        return RCX + dx / rng * RR, RCY - dy / rng * RR

    def draw_header(self):
        s = self.snap
        self.text(self.f_big, "ADS-B", ACCENT, 24, 16)
        if s.ok:
            status = "%d planes   %d on radar   %s msgs" % (len(s.planes), s.with_pos, "{:,}".format(s.messages))
            self.text(self.f_mid, status, FG, 160, 24)
        else:
            self.text(self.f_mid, s.error, WARN, 160, 24)
        self.text(self.f_mid, time.strftime("%a %b %d  %H:%M"), DIM, SW - 24, 24, right=True)
        pygame.draw.line(self.scr, GRID, (0, 62), (SW, 62))

    def draw_radar(self):
        rng = RANGES[self.range_i]
        pygame.draw.circle(self.scr, PANEL, (RCX, RCY), RR)
        for frac in (0.25, 0.5, 0.75, 1.0):
            pygame.draw.circle(self.scr, GRID, (RCX, RCY), int(RR * frac), 1)
            ring = rng * frac
            self.text(self.f_sm, ("%g" % ring) + " nm", DIM, RCX + 4, RCY - int(RR * frac) + 2)
        pygame.draw.line(self.scr, GRID, (RCX - RR, RCY), (RCX + RR, RCY))
        pygame.draw.line(self.scr, GRID, (RCX, RCY - RR), (RCX, RCY + RR))
        for lbl, dx, dy in (("N", 0, -1), ("E", 1, 0), ("S", 0, 1), ("W", -1, 0)):
            self.text(self.f_mid, lbl, DIM, RCX + dx * (RR + 14) - 7, RCY + dy * (RR + 14) - 9)
        self.dots = []
        if not self.center:
            self.text(self.f_mid, "no positions yet", DIM, RCX - 80, RCY + 20)
            return
        pygame.draw.circle(self.scr, FG, (RCX, RCY), 3)
        if not self.snap.home:
            self.text(self.f_sm, "no receiver location set (F3 to set it): centred on the planes", WARN, RCX - RR + 10, RCY + RR - 4)
        clip = pygame.Rect(RCX - RR, RCY - RR, 2 * RR, 2 * RR)
        selected = None
        for p in self.snap.planes:
            if p.lat is None:
                continue
            x, y = self.to_xy(p.lat, p.lon)
            if math.hypot(x - RCX, y - RCY) > RR:
                continue
            self.dots.append((x, y, p.hex))
            if p.hex == self.sel:
                selected = (p, x, y)
                continue
            self.draw_plane(p, x, y, alt_color(p), clip)
        if selected:
            p, x, y = selected
            pygame.draw.circle(self.scr, SEL, (int(x), int(y)), 14, 2)
            self.draw_plane(p, x, y, SEL, clip, force_label=True)

    def draw_plane(self, p, x, y, color, clip, force_label=False):
        t = math.radians(p.track if p.track is not None else 0)
        pts = []
        for ang, r in ((0, 10), (2.5, 7), (math.pi, 3), (-2.5, 7)):
            a = t + ang
            pts.append((x + r * math.sin(a), y - r * math.cos(a)))
        if p.track is None:
            pygame.draw.circle(self.scr, color, (int(x), int(y)), 4)
        else:
            pygame.draw.polygon(self.scr, color, pts)
        if (self.labels or force_label) and clip.collidepoint(x + 12, y - 8):
            fl = "" if p.alt is None else " %d" % (p.alt // 100)
            self.text(self.f_sm, p.label() + fl, color, x + 12, y - 8)

    def draw_table(self):
        pygame.draw.rect(self.scr, PANEL, (TX - 12, 72, SW - TX, SH - 72 - 92))
        for name, dx in COLS:
            self.text(self.f_sm, name, DIM, TX + dx, 80)
        self.top = min(self.top, max(0, len(self.rows) - ROWS))
        for r, p in enumerate(self.rows[self.top:self.top + ROWS]):
            y = TY + r * ROWH
            if p.hex == self.sel:
                pygame.draw.rect(self.scr, (50, 46, 24), (TX - 8, y - 3, SW - TX - 8, ROWH))
            c = SEL if p.hex == self.sel else alt_color(p)
            cells = [p.label(), fmt_alt(p), "" if p.gs is None else "%d" % p.gs,
                     "" if p.dist is None else "%.1f" % p.dist, compass(p.bearing), fmt_vs(p), p.squawk or "",
                     p.hex.upper()]
            for (name, dx), v in zip(COLS, cells):
                self.text(self.f_mid if name == "Callsign" else self.f_sm, v, c, TX + dx, y + (0 if name == "Callsign" else 3))
        foot = "sorted by " + adsb_data.SORTS[self.sort_i]
        if len(self.rows) > ROWS:
            foot += "   %d-%d of %d" % (self.top + 1, min(self.top + ROWS, len(self.rows)), len(self.rows))
        self.text(self.f_sm, foot, DIM, SW - 24, TY + ROWS * ROWH + 4, right=True)
        if not self.rows:
            self.text(self.f_mid, "listening on 1090 MHz..." if self.snap.ok else "waiting for the decoder",
                      DIM, TX, TY + 10)

    def draw_details(self):
        y = SH - 84
        pygame.draw.line(self.scr, GRID, (0, y - 6), (SW, y - 6))
        p = next((q for q in self.rows if q.hex == self.sel), None)
        if p:
            parts = [p.label(), "alt " + fmt_alt(p) + " ft"]
            if p.gs is not None:
                parts.append("%d kt" % p.gs)
            if p.track is not None:
                parts.append("track %03d" % p.track)
            if p.vrate:
                parts.append("%+d ft/min" % p.vrate)
            if p.dist is not None:
                parts.append("%.1f nm %s" % (p.dist, compass(p.bearing)))
            if p.squawk:
                parts.append("squawk " + p.squawk)
            if p.type:
                parts.append(p.type)
            parts.append("heard %.0f s ago" % p.seen)
            self.text(self.f_mid, "   ".join(parts), SEL, 24, y)
            if p.emergency():
                self.text(self.f_mid, p.emergency(), BAD, SW - 24, y, right=True)
        else:
            self.text(self.f_mid, "Click a plane or use Up/Down for details", DIM, 24, y)
        self.draw_fbar()
        self.text(self.f_sm, "v" + VERSION, DIM, SW - 24, SH - 34, right=True)

    def draw_fbar(self):
        """Function-key bar like MeshTerm's: the key in bold, its label on a bar. Each entry is clickable."""
        x, y, self.fbar = 24, SH - 38, []
        for k, lab, code in FKEYS:
            if k == "+/-":
                lab = "Range %d nm" % RANGES[self.range_i]
            elif k == "F4":
                lab = "Sort: " + adsb_data.SORTS[self.sort_i]
            elif k == "F5":
                lab = "Labels " + ("on" if self.labels else "off")
            ki = self.f_mid.render(k, True, ACCENT)
            li = self.f_sm.render(lab, True, FG)
            r = pygame.Rect(x, y, ki.get_width() + li.get_width() + 26, 30)
            pygame.draw.rect(self.scr, PANEL, r, border_radius=6)
            pygame.draw.rect(self.scr, GRID, r, 1, border_radius=6)
            self.scr.blit(ki, (x + 8, y + 5))
            self.scr.blit(li, (x + 16 + ki.get_width(), y + 8))
            self.fbar.append((r, code))
            x = r.right + 10

    def draw_pairing(self):
        surf, url, err, until = self.pair
        if time.time() > until:
            self.pair = None
            return
        card = pygame.Rect(SW // 2 - 330, 80, 660, 560)
        pygame.draw.rect(self.scr, PANEL, card, border_radius=12)
        pygame.draw.rect(self.scr, ACCENT, card, 2, border_radius=12)
        self.text(self.f_big, "Pair a phone", FG, card.x + 24, card.y + 18)
        if surf:
            self.scr.blit(surf, (card.centerx - surf.get_width() // 2, card.y + 70))
            left = int(until - time.time())
            self.text(self.f_sm, "Scan with the WingSpy app on your iPhone. Single use, expires in %d:%02d."
                      % (left // 60, left % 60), DIM, card.x + 24, card.bottom - 56)
        else:
            self.text(self.f_mid, err[:60], WARN, card.x + 24, card.y + 90)
            if len(err) > 60:
                self.text(self.f_sm, err[60:150], WARN, card.x + 24, card.y + 124)
        self.text(self.f_sm, "Any key or click closes this", DIM, card.x + 24, card.bottom - 30)

    def draw_location(self):
        st = self.loc
        if st["close_at"] and time.time() > st["close_at"]:
            self.loc = None
            return
        card = pygame.Rect(SW // 2 - 330, 170, 660, 330)
        pygame.draw.rect(self.scr, PANEL, card, border_radius=12)
        pygame.draw.rect(self.scr, ACCENT, card, 2, border_radius=12)
        self.text(self.f_big, "Receiver location", FG, card.x + 24, card.y + 18)
        h = self.snap.home if self.snap else None
        self.text(self.f_sm, "Now: " + ("%.4f, %.4f" % h if h else "not set"), DIM, card.x + 24, card.y + 64)
        self.text(self.f_sm, "Latitude, longitude in degrees (south and west are negative):", DIM, card.x + 24, card.y + 96)
        box = pygame.Rect(card.x + 24, card.y + 122, card.w - 48, 48)
        pygame.draw.rect(self.scr, BG, box, border_radius=6)
        pygame.draw.rect(self.scr, SEL, box, 2, border_radius=6)
        w = self.text(self.f_big, st["text"], FG, box.x + 12, box.y + 10)
        if int(time.time() * 2) % 2 == 0:
            pygame.draw.line(self.scr, FG, (box.x + 14 + w, box.y + 10), (box.x + 14 + w, box.bottom - 10), 2)
        if st["msg"]:
            self.text(self.f_sm, st["msg"][:80], st["color"], card.x + 24, card.y + 184)
        save = pygame.Rect(card.right - 284, card.bottom - 72, 120, 44)
        cancel = pygame.Rect(card.right - 144, card.bottom - 72, 120, 44)
        for r, lbl, c in ((save, "Save", ACCENT), (cancel, "Cancel", DIM)):
            pygame.draw.rect(self.scr, c, r, 2, border_radius=8)
            img = self.f_mid.render(lbl, True, c)
            self.scr.blit(img, img.get_rect(center=r.center))
        st["rects"] = {"save": save, "cancel": cancel}
        self.text(self.f_sm, "Enter saves, Esc cancels", DIM, card.x + 24, card.bottom - 58)

    def draw(self):
        self.scr.fill(BG)
        self.draw_header()
        self.draw_radar()
        self.draw_table()
        self.draw_details()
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
        scr = pygame.display.set_mode((SW, SH), 0 if dummy else pygame.FULLSCREEN | pygame.SCALED)
    except pygame.error as e:
        log("display open failed:", e)
        return 2
    pygame.display.set_caption("ADS-B")
    pygame.mouse.set_visible(True)
    log("start version", VERSION, "display", scr.get_size(), pygame.display.get_driver())
    app = App(scr)
    t0 = time.time()
    autoquit = float(os.environ.get("ADSB_AUTOQUIT", "0") or 0)
    shot = os.environ.get("ADSB_SHOT", "")
    sel = os.environ.get("ADSB_SELECT", "")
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
                dirty = True
            elif e.type == pygame.MOUSEBUTTONDOWN:
                code = app.click(e.pos[0], e.pos[1], e.button)
                dirty = True
        if dirty and code is None:
            app.draw()
        if shot and time.time() - t0 > float(os.environ.get("ADSB_SHOT_AT", "1.5")):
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
