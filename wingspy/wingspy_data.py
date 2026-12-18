"""Reads what the ADS-B decoder (readsb) writes and turns it into a plain list of planes for the screen and the phone
link. No pygame here, so it is easy to test.  Units are aviation ones: feet, knots, nautical miles."""
import json
import math
import os

JSON_DIR = os.environ.get("WINGSPY_JSON_DIR", "/run/wingspy")
STALE_S = 60            # a plane not heard for this long is dropped
POS_STALE_S = 60        # a position older than this is not drawn
EMERGENCY = {"7500": "HIJACK", "7600": "RADIO FAIL", "7700": "EMERGENCY"}


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def distance_nm(lat1, lon1, lat2, lon2):
    r = 3440.065                                     # earth radius in nautical miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


class Plane:
    __slots__ = ("hex", "flight", "alt", "gs", "track", "vrate", "squawk", "lat", "lon", "seen", "rssi", "type",
                 "dist", "bearing", "ground")

    def label(self):
        return self.flight or self.hex.upper()

    def emergency(self):
        return EMERGENCY.get(self.squawk or "")

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


def parse_plane(a, home=None):
    """One entry of aircraft.json -> Plane, or None when it is stale or has no address."""
    if not a.get("hex") or a.get("seen", 0) > STALE_S:
        return None
    p = Plane()
    p.hex = a["hex"].lstrip("~")
    p.flight = (a.get("flight") or "").strip()
    alt = a.get("alt_baro", a.get("altitude"))
    p.ground = alt == "ground"
    p.alt = None if p.ground else (alt if isinstance(alt, (int, float)) else a.get("alt_geom"))
    p.gs = a.get("gs", a.get("speed"))
    p.track = a.get("track", a.get("true_heading", a.get("mag_heading")))
    p.vrate = a.get("baro_rate", a.get("geom_rate", a.get("vert_rate")))
    p.squawk = a.get("squawk")
    p.type = a.get("t") or a.get("category") or ""
    p.seen = a.get("seen", 0)
    p.rssi = a.get("rssi")
    if "lat" in a and "lon" in a and a.get("seen_pos", 0) <= POS_STALE_S:
        p.lat, p.lon = a["lat"], a["lon"]
    else:
        p.lat = p.lon = None
    p.dist = p.bearing = None
    if home and p.lat is not None:
        p.dist = distance_nm(home[0], home[1], p.lat, p.lon)
        p.bearing = bearing_deg(home[0], home[1], p.lat, p.lon)
    return p


def receiver_location(json_dir=None):
    """(lat, lon) the decoder was given with --lat/--lon, from receiver.json; None when it has none."""
    json_dir = json_dir or JSON_DIR
    r = _load(os.path.join(json_dir, "receiver.json")) or {}
    lat, lon = r.get("lat"), r.get("lon")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat or lon):
        return (lat, lon)
    return None


SORTS = ["distance", "altitude", "callsign", "recent"]


def sort_planes(planes, how):
    if how == "altitude":
        return sorted(planes, key=lambda p: (p.alt is None, -(p.alt or 0)))
    if how == "callsign":
        return sorted(planes, key=lambda p: p.label())
    if how == "recent":
        return sorted(planes, key=lambda p: p.seen)
    # distance: nearest first, planes without a position after them (most recently heard first)
    return sorted(planes, key=lambda p: (p.dist is None, p.dist if p.dist is not None else p.seen))


class Snapshot:
    """Everything one screen refresh needs."""

    def __init__(self, planes, home, messages, age, ok, error=""):
        self.planes, self.home, self.messages, self.age, self.ok, self.error = planes, home, messages, age, ok, error

    @property
    def with_pos(self):
        return sum(1 for p in self.planes if p.lat is not None)


def read(json_dir=None, home=None, now=None):
    json_dir = json_dir or JSON_DIR
    data = _load(os.path.join(json_dir, "aircraft.json"))
    home = home or receiver_location(json_dir)
    if data is None:
        return Snapshot([], home, 0, None, False, "no data from the decoder (is wingspy-readsb running?)")
    import time
    age = (now or time.time()) - data.get("now", now or time.time())
    planes = [p for p in (parse_plane(a, home) for a in data.get("aircraft", [])) if p]
    ok = age < 30
    return Snapshot(planes, home, data.get("messages", 0), age, ok, "" if ok else "decoder data is %.0f s old" % age)
