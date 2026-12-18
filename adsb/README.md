# ADS-B for BandWagon

Two parts: the decoder and the screen app.

**Decoder.** `readsb` runs in the background on the ADSBexchange dongle and writes the
planes it hears to `/run/adsb/aircraft.json` (in RAM, once a second), whichever launcher app is on screen.

```
adsb/install.sh --list            # dongles plugged in
sudo adsb/install.sh              # one dongle plugged in: uses it
sudo adsb/install.sh --serial 00001090 --lat 37.77 --lon -122.42
adsb-status [--watch]             # running? how many planes?
```

The stick's serial goes in `/etc/sdrterm/reserved-dongles`; the SDR Receiver skips reserved dongles (`sdr/dongle.py`,
`sdr/rtlsdr.py`). Settings: `/etc/default/adsb-readsb`, then `sudo systemctl restart adsb-readsb`.
readsb is built from source (wiedehopf, pinned tag) because Debian's package has no RTL-SDR support; about 10 minutes on a Zero. Capped at 96 MB RAM for the Pi Zero 2 W.

**Screen app** (`/opt/apps/adsb`, "WingSpy" in the launcher menu, installed by the same script): a radar
of planes with a position and a table of everything heard (callsign, altitude, speed, distance, direction, climb,
squawk). Up/Down select, PgUp/PgDn page, +/- range (5-300 nm), F2 pair a phone, F3 location, F4 sort, F5 labels (the
function-key bar at the bottom is clickable too), click a plane or a row, Esc back to the
menu. Distances need the receiver location: press F3 to type it (or set it from the WingSpy app, or `--lat/--lon`);
without it the radar centres on the planes heard.
Redraws once a second. Try it without a Pi: `ADSB_JSON_DIR=<dir with aircraft.json> SDL_VIDEODRIVER=dummy
ADSB_SHOT=shot.png ADSB_AUTOQUIT=3 python3 adsb/adsb_main.py`.

Next: the phone link and the iOS app.
