#!/bin/sh
# ADS-B decoder for BandWagon: runs readsb in the background on the ADSBexchange dongle (1090 MHz), so planes are
# decoded whichever launcher app is on screen. Safe to run again.
#
#   sudo adsb/install.sh                     pick the dongle by itself (works when exactly one RTL-SDR is plugged in)
#   sudo adsb/install.sh --serial 00001090   use the dongle with this serial (see: adsb/install.sh --list)
#   sudo adsb/install.sh --lat 37.77 --lon -122.42   your location: better decoding, distance to each plane
#   sudo adsb/install.sh --gain 42.1         fixed gain in dB (default: auto)
#   adsb/install.sh --list                   show the RTL-SDR dongles that are plugged in
#   sudo adsb/install.sh --uninstall
#
# The chosen dongle's serial is written to /etc/sdrterm/reserved-dongles; the SDR Receiver app skips reserved dongles,
# so the two apps never fight over the ADS-B stick. Two dongles with the SAME serial can't be told apart: give the
# ADS-B one its own serial first (unplug the other, then: rtl_eeprom -s 00001090, and replug).
set -e
SRC=$(cd "$(dirname "$0")" && pwd)
RESERVED=/etc/sdrterm/reserved-dongles
CONF=/etc/default/adsb-readsb
UNIT=/etc/systemd/system/adsb-readsb.service
SERIAL="" LAT="" LON="" GAIN="auto" ACTION=install

while [ $# -gt 0 ]; do
    case "$1" in
        --serial) SERIAL="$2"; shift ;;
        --lat) LAT="$2"; shift ;;
        --lon) LON="$2"; shift ;;
        --gain) GAIN="$2"; shift ;;
        --list) ACTION=list ;;
        --uninstall) ACTION=uninstall ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

# "serial<TAB>model<TAB>usb path" for every RTL-SDR plugged in (same sysfs scan as the SDR app, no root needed)
list_dongles() {
    python3 - "$SRC" <<'PY'
import sys; sys.path.insert(0, sys.argv[1])
import dongle
for d in dongle.scan(reserved=()):
    print("%s\t%s\t%s" % (d.serial or "-", d.model, d.path))
PY
}

if [ "$ACTION" = list ]; then
    out=$(list_dongles)
    [ -n "$out" ] && echo "$out" || echo "no RTL-SDR dongle found"
    exit 0
fi

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }

if [ "$ACTION" = uninstall ]; then
    systemctl disable --now adsb-readsb adsb-link adsb-location.path 2>/dev/null || true
    rm -f "$UNIT" /etc/systemd/system/adsb-link.service /usr/local/bin/adsb-pair /usr/local/sbin/adsb-apply-location \
        /etc/systemd/system/adsb-location.service /etc/systemd/system/adsb-location.path
    rm -rf /opt/apps/adsb
    systemctl daemon-reload
    if [ -f "$CONF" ]; then
        old=$(sed -n 's/^ADSB_SERIAL="\(.*\)"/\1/p' "$CONF")
        [ -n "$old" ] && [ -f "$RESERVED" ] && sed -i "/^$old\$/d" "$RESERVED"
    fi
    echo "ADS-B decoder removed (settings kept in $CONF, readsb package left installed)."
    exit 0
fi

# 1. readsb: Debian's package is built WITHOUT RTL-SDR support ("SDR type 'rtlsdr' not recognized", seen on Pi OS
#    Trixie arm64), so build wiedehopf's readsb from source with RTLSDR=yes, pinned to a release. About 10 minutes on a
#    Pi Zero 2 W; skipped when that version is already installed.
READSB_TAG=v3.16.22
READSB=/usr/local/bin/readsb
DEBIAN_FRONTEND=noninteractive apt-get update -qq || true
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends rtl-sdr librtlsdr0 python3 curl ca-certificates
if dpkg -s readsb >/dev/null 2>&1; then          # the Debian build can't use the dongle; take it out of the way
    systemctl disable --now readsb 2>/dev/null || true
    DEBIAN_FRONTEND=noninteractive apt-get remove -y -qq readsb || true
fi
if [ -x "$READSB" ] && [ "$(cat /usr/local/share/adsb-readsb-version 2>/dev/null)" = "$READSB_TAG" ]; then
    echo "readsb $READSB_TAG already built"
else
    echo "building readsb $READSB_TAG with RTL-SDR support (takes a while on a Pi Zero)..."
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends build-essential pkg-config \
        libusb-1.0-0-dev librtlsdr-dev libncurses-dev zlib1g-dev libzstd-dev
    B=$(mktemp -d)
    curl -fsSL "https://github.com/wiedehopf/readsb/archive/refs/tags/$READSB_TAG.tar.gz" | tar xz -C "$B" --strip-components=1
    nice make -C "$B" -j2 RTLSDR=yes readsb >"$B/build.log" 2>&1 || { tail -20 "$B/build.log"; echo "readsb build failed"; exit 1; }
    install -m 755 "$B/readsb" "$READSB"
    install -d /usr/local/share
    echo "$READSB_TAG" > /usr/local/share/adsb-readsb-version
    rm -rf "$B"
fi

# 2. which dongle
dongles=$(list_dongles)
if [ -z "$SERIAL" ] && [ -f "$CONF" ]; then
    SERIAL=$(sed -n 's/^ADSB_SERIAL="\(.*\)"/\1/p' "$CONF")      # keep the one chosen last time
fi
if [ -z "$SERIAL" ]; then
    n=$(printf '%s' "$dongles" | grep -c . || true)
    if [ "$n" = 1 ]; then
        SERIAL=$(printf '%s' "$dongles" | cut -f1)
    elif [ "$n" = 0 ]; then
        echo "No RTL-SDR dongle found. Plug in the ADSBexchange stick and run this again."; exit 1
    else
        echo "Several dongles are plugged in; choose the ADS-B one with --serial:"; echo "$dongles"; exit 1
    fi
fi
if [ "$SERIAL" = "-" ] || [ -z "$SERIAL" ]; then
    echo "That dongle reports no serial number. Give it one: rtl_eeprom -s 00001090 (only it plugged in), replug, run again."
    exit 1
fi
same=$(printf '%s\n' "$dongles" | cut -f1 | grep -cx "$SERIAL" || true)
if [ "$same" -gt 1 ]; then
    echo "Two dongles share serial $SERIAL, so readsb can't tell them apart."
    echo "Unplug the other one, run: rtl_eeprom -s 00001090   then replug both and run: sudo $0 --serial 00001090"
    exit 1
fi
[ "$same" = 0 ] && echo "note: dongle $SERIAL is not plugged in right now; readsb will pick it up when it is."

# 3. settings (edit $CONF and run: sudo systemctl restart adsb-readsb)
LOC=""
[ -f "$CONF" ] && LOC=$(sed -n 's/^ADSB_LOCATION="\(.*\)"/\1/p' "$CONF")    # keep a location set earlier (or from the app)
[ -n "$LAT" ] && [ -n "$LON" ] && LOC="--lat $LAT --lon $LON"
cat > "$CONF" <<CFG
# ADS-B decoder settings (adsb/install.sh). After editing: sudo systemctl restart adsb-readsb
ADSB_SERIAL="$SERIAL"
ADSB_GAIN="$GAIN"
ADSB_LOCATION="$LOC"
# planes as JSON for the ADS-B app and the phone link; network ports for other tools (SBS 30003, Beast 30005)
ADSB_EXTRA="--write-json /run/adsb --write-json-every 1 --net --net-sbs-port 30003 --net-bo-port 30005 --max-range 360 --quiet"
CFG

# 4. reserve the dongle so the SDR Receiver leaves it alone
install -d /etc/sdrterm
touch "$RESERVED"
grep -qx "$SERIAL" "$RESERVED" || echo "$SERIAL" >> "$RESERVED"

# 5. the service: its own user, its own JSON folder in RAM (no SD card writes), small memory cap for the Pi Zero
id adsb >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin -G plugdev adsb
cat > "$UNIT" <<UNITEOF
[Unit]
Description=ADS-B decoder (readsb) on the ADSBexchange dongle
After=network.target

[Service]
User=adsb
SupplementaryGroups=plugdev
EnvironmentFile=$CONF
RuntimeDirectory=adsb
RuntimeDirectoryMode=0755
ExecStart=/bin/sh -c 'exec $READSB --device-type rtlsdr --device "\$ADSB_SERIAL" --gain "\$ADSB_GAIN" \$ADSB_LOCATION \$ADSB_EXTRA'
Restart=always
RestartSec=10
Nice=-5
MemoryMax=96M
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
UNITEOF

# kernel TV drivers grab RTL dongles first (same file the SDR installer writes; applies from the next boot)
[ -f /etc/modprobe.d/blacklist-rtl-sdr.conf ] || cat > /etc/modprobe.d/blacklist-rtl-sdr.conf <<'BL'
# BandWagon: let the apps own the RTL-SDR dongles (applies from the next boot)
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2832_sdr
blacklist r820t
BL

install -m 755 "$SRC/adsb-status" /usr/local/bin/adsb-status
# the screen app for the BandWagon launcher menu
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-pygame python3-qrcode
APP=/opt/apps/adsb
install -d "$APP"
install -m 644 "$SRC"/adsb_data.py "$SRC"/adsb_main.py "$SRC"/adsb_link.py "$SRC"/app.json "$APP"/
install -m 755 "$SRC"/adsb-start "$APP"/
install -m 755 "$SRC/adsb-pair" /usr/local/bin/adsb-pair

# the phone link: planes to paired phones on port 8766 (home network or Tailscale); pairing codes only through a
# local socket that the screen app's group (sdrterm) may use
getent group sdrterm >/dev/null && usermod -aG sdrterm adsb
cat > /etc/systemd/system/adsb-link.service <<LINKEOF
[Unit]
Description=ADS-B phone link (planes to the iPhone app, port 8766)
After=network.target adsb-readsb.service

[Service]
User=adsb
Environment=ADSB_LINK_CTL_GROUP=sdrterm
StateDirectory=adsb-link
StateDirectoryMode=0700
RuntimeDirectory=adsb-link
RuntimeDirectoryMode=0755
ExecStart=/usr/bin/python3 -u $APP/adsb_link.py
Restart=always
RestartSec=5
MemoryMax=48M
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
LINKEOF
[ -f /opt/sdrterm-launcher/launcher.py ] && python3 /opt/sdrterm-launcher/launcher.py --validate "$APP" || true
systemctl daemon-reload
systemctl enable --now adsb-readsb
# the WingSpy app can set the receiver location: adsb-link writes it to a file, this root unit applies it
install -m 755 "$SRC/adsb-apply-location" /usr/local/sbin/adsb-apply-location
cat > /etc/systemd/system/adsb-location.service <<LOCEOF
[Unit]
Description=Apply the receiver location sent from the WingSpy app

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/adsb-apply-location
LOCEOF
cat > /etc/systemd/system/adsb-location.path <<LOCEOF
[Unit]
Description=Watch for a receiver location sent from the WingSpy app

[Path]
PathChanged=/var/lib/adsb-link/location.json

[Install]
WantedBy=multi-user.target
LOCEOF
systemctl daemon-reload
systemctl enable --now adsb-location.path
systemctl enable adsb-link
systemctl restart adsb-link
sleep 3
systemctl --no-pager --lines=5 status adsb-readsb || true
echo
echo "ADS-B decoder installed on dongle $SERIAL, screen app in $APP (pick WingSpy in the launcher menu)."
echo "Check the decoder with: adsb-status"
echo "If it can't open the dongle, reboot once so the kernel TV drivers stay away."
