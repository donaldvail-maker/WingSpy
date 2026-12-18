<p align="center"><img src="docs/icon.png" alt="WingSpy" width="160"></p>

# WingSpy

ADS-B aircraft tracking for the Raspberry Pi: a radar and table on the Pi screen (`wingspy/`), a phone link on port 8766,
and the WingSpy iPhone app (`wingspy/ios/`). Runs as an app of the [Launcher](https://github.com/donaldvail-maker/Launcher).

See `wingspy/README.md` for install (`sudo wingspy/install.sh`), pairing and the phone API (`wingspy/PHONE-API.md`).
Tests: `python3 -m unittest discover -s tests`.

`wingspy/dongle.py` is a copy of BandWagon's `sdr/dongle.py` (USB dongle scan), so the installer does not need the SDR app.
