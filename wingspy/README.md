# ADS-B for BandWagon

Two parts: the decoder and the screen app.

**Decoder.** `readsb` runs on the ADSBexchange dongle only while the WingSpy app is open (`wingspy-start` starts
and stops it, and app.json's `stop` stops it before another app starts), so only the open app holds the dongle. It
writes the planes it hears to `/run/wingspy/aircraft.json` (in RAM, once a second). While another app is on screen
the decoder is off and the iPhone app sees no planes.

```
wingspy/install.sh --list            # dongles plugged in
sudo wingspy/install.sh              # one dongle plugged in: uses it
sudo wingspy/install.sh --serial 00001090 --lat 37.77 --lon -122.42
wingspy-status [--watch]             # running? how many planes?
```

The stick's serial goes in `/etc/bandwagon/reserved-dongles`; the SDR Receiver skips reserved dongles (`sdr/dongle.py`,
`sdr/rtlsdr.py`). Settings: `/etc/default/wingspy-readsb`, then `sudo systemctl restart wingspy-readsb`.
readsb is built from source (wiedehopf, pinned tag) because Debian's package has no RTL-SDR support; about 10 minutes on a Zero. Capped at 96 MB RAM for the Pi Zero 2 W.

**Screen app** (`/opt/apps/wingspy`, "WingSpy" in the launcher menu, installed by the same script): a radar
of planes with a position and a table of everything heard (callsign, altitude, speed, distance, direction, climb,
squawk). Up/Down select, PgUp/PgDn page, +/- range (5-300 nm), F2 pair a phone, F3 location, F4 sort, F5 labels (the
function-key bar at the bottom is clickable too), click a plane or a row, Esc back to the
menu. Distances need the receiver location: press F3 to type it (or set it from the WingSpy app, or `--lat/--lon`);
without it the radar centres on the planes heard.
Redraws once a second. Try it without a Pi: `WINGSPY_JSON_DIR=<dir with aircraft.json> SDL_VIDEODRIVER=dummy
WINGSPY_SHOT=shot.png WINGSPY_AUTOQUIT=3 python3 wingspy/wingspy_main.py`.

Next: the phone link and the iOS app.

## Updates

The Pi updates itself once a night (about 3:30 to 4:15 AM) from this repo's GitHub releases: `wingspy-update` downloads
the newest `wingspy-X.Y.Z.tar.gz`, checks its SHA-256, installs it with its own `install.sh` (dongle, location and
paired phones are kept), checks that the decoder and phone link run and planes data flows, and otherwise goes back
to the version before. `sudo wingspy-update --check` shows installed and available, `sudo wingspy-update` updates
now, `sudo wingspy-update --rollback` goes back one version. `enabled = no` in `/etc/wingspy/update.conf` turns it off.

Releasing: bump `VERSION` in `wingspy/wingspy_main.py` and push to main. The `release` GitHub Action publishes it
at about 5 PM Pacific (tests must pass); to publish now, run the action by hand (Actions > release > Run workflow).
