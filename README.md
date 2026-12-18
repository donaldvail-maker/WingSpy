<p align="center"><img src="docs/icon.png" alt="WingSpy" width="160"></p>

# WingSpy

ADS-B aircraft tracking for the Raspberry Pi: a radar and table on the Pi screen (`adsb/`), a phone link on port 8766,
and the WingSpy iPhone app (`adsb/ios/`). Runs as an app of the [Launcher](https://github.com/donaldvail-maker/Launcher).

See `adsb/README.md` for install (`sudo adsb/install.sh`), pairing and the phone API (`adsb/PHONE-API.md`).
Tests: `python3 -m unittest discover -s tests`.

`adsb/dongle.py` is a copy of BandWagon's `sdr/dongle.py` (USB dongle scan), so the installer does not need the SDR app.
