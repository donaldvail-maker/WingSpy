# ADS-B phone link for the WingSpy iPhone app (protocol 1)

`wingspy-link` (wingspy/wingspy_link.py) sends the planes the Pi hears to paired phones. It is receive-only: nothing a phone
sends can change the Pi, except its receiver location (below). Modelled on MeshHop's phone API (same pairing and framing), on its own port.

## Reaching it
- Home network: `ws://<pi-ip>:8766/ws`
- Away from home: `ws://<pi-tailscale-ip>:8766/ws` with the Tailscale app on the phone (WireGuard encrypts it).
  No Funnel: MeshHop's Funnel covers one port only.
- iOS: plain `ws://` needs `NSAllowsLocalNetworking` and `NSLocalNetworkUsageDescription`; a Tailscale 100.x
  address also counts as plain ws, so add an ATS exception for it (or allow arbitrary loads for that host).

## Pairing (once per phone)
1. On the Pi: ADS-B screen, key **F2** (or `sudo wingspy-pair` over SSH). QR code:
   `adsbterm://pair?code=<10 chars>&lan=<ip>:8766[&ts=<tailscale ip>:8766]&name=<pi hostname>`
   (`code` single use, 10 minutes, letters A-Z without I/O and digits 2-9).
2. Phone opens `ws://<lan>/ws` (or `ts`) and sends `{"op":"pair","code":"...","name":"Don's iPhone","id":1}`.
3. Pi answers `{"op":"paired","token":"<43 chars>","re":1}` and closes. Keep the token in the Keychain; the Pi
   stores only its SHA-256 (`/var/lib/wingspy-link/tokens.json`). `sudo wingspy-pair --forget` unpairs every phone.
4. Five bad codes or tokens within a minute lock logins for the rest of that minute.

## Every connection
Within 15 s send `{"op":"hello","token":"...","client":"ios","id":1}` ->
`{"op":"hello","ok":true,"proto":1,"version":"0.1.0","name":"test2w","decoder":true,"home":{"lat":..,"lon":..}|null,"rates":[1,2,5,10],"can_set_location":true,"re":1}`.
Bad token: `{"op":"error","error":"not paired"}` and the socket closes (show pairing). Other errors before login:
`log in first`, `too many tries, wait a minute`, `bad or expired pairing code`.

## Requests (reply echoes `op`, and `id` as `re`)
- `{"op":"planes"}` -> a snapshot (below)
- `{"op":"rate","s":2}` -> `{"ok":true,"s":2}`; push interval 1, 2, 5 or 10 s (default 1)
- `{"op":"pause","on":true}` -> stop pushes (e.g. app in background); `false` resumes
- `{"op":"set_location","lat":36.12,"lon":-119.98}` -> `{"ok":true,"lat":..,"lon":..,"pending":true}` or an
  `error` ("lat and lon must be numbers", "location out of range"). Rounded to 4 decimals. The Pi writes it to
  `/var/lib/wingspy-link/location.json`; a root unit (`wingspy-location.path`) puts it in `/etc/default/wingspy-readsb` and
  restarts the decoder, so `home` in the next snapshots changes within ~10 s. `hello` has `"can_set_location":true`.
- `{"op":"ping"}` -> `{"now":...}`; `{"op":"bye"}` -> `{"ok":true}`, then the Pi closes
- anything else -> `{"error":"unknown op"}`. Ignore unknown ops/fields: the protocol only grows.

## Pushes
Every `rate` seconds: `{"op":"event","type":"planes", ...snapshot}`. The Pi also pings every 25 s; no frame for
60 s from the phone closes the connection (URLSessionWebSocketTask answers pings itself; send `ping` if idle).

Snapshot: `{"now":unix,"ok":bool,"error":"text when not ok","messages":N,"home":{lat,lon}|null,"planes":[...]}`
Plane: `hex` (ICAO address, lowercase), `flight` (callsign or ""), `alt` (ft, null if unknown or on ground),
`ground` (bool), `gs` (kt), `track` (deg), `vrate` (ft/min), `squawk`, `lat`, `lon` (null without a recent
position), `seen` (s since last heard), `type`, `dist` (nm from home, null without home), `bearing` (deg),
`emergency` (only for squawk 7500/7600/7700: "HIJACK", "RADIO FAIL", "EMERGENCY"). Any value may be null.
